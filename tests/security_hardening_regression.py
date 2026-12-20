"""Security regression suite. Temporary DBs and stubbed Telegram/broker I/O only."""
import importlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
from contextlib import closing,contextmanager
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
PKG='_security_regression'
pkg=types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
modules={name:importlib.import_module(PKG+'.services.'+name) for name in
         ('broker_policy','security_mfa','safe_sql','option_observations','option_models','execution_journal')}
policy,mfa,safe,observations,models,journal=[modules[x] for x in modules]
HAS_PASSWORD_LIB=importlib.util.find_spec('werkzeug') is not None


class DatabaseCase(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=str(Path(self.temp.name)/'app.db')
        with sqlite3.connect(self.path) as c:
            c.executescript('''CREATE TABLE options(symbol TEXT,expiration TEXT,type TEXT,strike REAL,oi INTEGER,
                volume INTEGER,price REAL,date TEXT,fetch_ts TEXT);
                INSERT INTO options VALUES('ABC','2027-01-15','call',100,100,10,5,'2026-12-18','2026-12-18 15:00:00');
                INSERT INTO options VALUES('ABC','2027-01-15','call',100,70,12,6,'2026-12-18','2026-12-18 16:00:00');
                INSERT INTO options VALUES('ABC','2027-01-15','call',100,60,13,7,'2026-12-18','2026-12-18 16:00:00');
                CREATE TABLE schwab_config(access_token TEXT); INSERT INTO schwab_config VALUES('TEST_SECRET');
                CREATE TABLE app_settings(key TEXT PRIMARY KEY,value TEXT);
                INSERT INTO app_settings VALUES('telegram_bot_token','TEST_BOT_TOKEN');
                INSERT INTO app_settings VALUES('telegram_chat_id','TEST_OWNER_CHAT');''')
        policy.initialize(self.path)
        observations.initialize(self.path)


class SQLTests(DatabaseCase):
    def test_market_data_select_works(self):
        result=safe.query('SELECT symbol,oi FROM options_daily_latest',self.path)
        self.assertEqual(result['rows'],[['ABC',60]])

    def test_raw_deletes_drop_attach_and_security_reads_denied(self):
        for sql in ("DELETE FROM options","DROP TABLE options","ATTACH DATABASE ':memory:' AS extra",
                    'SELECT access_token FROM schwab_config','SELECT value FROM app_settings',
                    'SELECT * FROM broker_owner_security','SELECT * FROM sqlite_master',
                    "SELECT symbol FROM options UNION SELECT access_token FROM schwab_config",
                    "SELECT load_extension('/tmp/nope')",'PRAGMA writable_schema=ON'):
            with self.subTest(sql=sql):self.assertIn('error',safe.query(sql,self.path))
        with sqlite3.connect(self.path) as c:self.assertEqual(c.execute('SELECT count(*) FROM options').fetchone()[0],3)

    def test_result_limit_and_recursion_deadline(self):
        result=safe.query('WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<1200) SELECT x FROM n',self.path)
        self.assertEqual(len(result['rows']),1000)
        self.assertTrue(result['truncated'])
        started=time.monotonic()
        result=safe.query('WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n) SELECT sum(x) FROM n',self.path)
        self.assertIn('error',result)
        self.assertLess(time.monotonic()-started,3)

    def test_delete_grammar_requires_explicit_table_clear(self):
        with self.assertRaises(ValueError):safe.delete_payload('DELETE FROM options')
        with self.assertRaises(ValueError):safe.delete_payload('DELETE FROM broker_owner_security',True)
        with self.assertRaises(ValueError):safe.delete_payload('DELETE FROM options; DROP TABLE options',True)
        self.assertEqual(safe.delete_payload('DELETE FROM options',True)['confirm_all'],True)

    def test_daily_and_capture_views_preserve_raw_rows_and_decreases(self):
        with sqlite3.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT oi,volume,price FROM options_daily_latest').fetchall(),[(60,13,7.)])
            self.assertEqual(c.execute('SELECT oi FROM options_capture_latest ORDER BY fetch_ts').fetchall(),[(100,),(60,)])
            self.assertEqual(c.execute('SELECT count(*) FROM options').fetchone()[0],3)

    def test_distinct_expirations_and_days_are_not_collapsed(self):
        with sqlite3.connect(self.path) as c:
            c.execute("INSERT INTO options VALUES('ABC','2027-02-19','put',100,20,1,1,'2026-12-18','2026-12-18 16:00:00')")
            c.execute("INSERT INTO options VALUES('ABC','2027-01-15','call',100,40,1,1,'2026-12-17','2026-12-17 16:00:00')")
            self.assertEqual(c.execute('SELECT sum(oi) FROM options_daily_latest').fetchone()[0],120)


class ModelTests(unittest.TestCase):
    def test_exact_expiration_intrinsic_and_zero_premiums(self):
        self.assertEqual(models.calendar_price(100,100,0,30,True),0.)
        self.assertEqual(models.trading_price(90,100,0,30,False),10.)
        self.assertEqual(models.calendar_price(90,100,-1,30,True),0.)
        self.assertEqual(models.calendar_delta(100,100,0,30,True),.5)
        self.assertEqual(models.gex_gamma(100,100,0,30),0.)

    def test_fractional_day_not_floored(self):
        short=models.calendar_price(100,100,.05,30,True)
        day=models.calendar_price(100,100,1,30,True)
        self.assertGreater(short,0.)
        self.assertLess(short,day)
        self.assertGreater(models.gex_gamma(100,100,.05,30),models.gex_gamma(100,100,1,30))
        self.assertAlmostEqual(models.remaining_calendar_days('2026-12-18T16:00:00-05:00','2026-12-18T14:00:00-05:00'),2/24)

    def test_invalid_inputs_not_fabricated(self):
        for values in ((100,100,1,None,True),(100,100,1,float('nan'),True),(0,100,1,30,True)):
            with self.assertRaises((ValueError,TypeError)):models.calendar_price(*values)
        with self.assertRaises(ValueError):models.remaining_calendar_days('2026-12-18T16:00:00','2026-12-18T14:00:00')


class DataModeTests(unittest.TestCase):
    def test_disabled_broker_and_tastytrade_order_transports_fail_closed(self):
        with patch.object(policy,'enabled',return_value=False):
            for url in ('https://api.schwabapi.com/marketdata/v1/quotes','https://api.icicidirect.com/breezeapi/api/v1/quotes'):
                with self.assertRaises(PermissionError):policy.check_transport('GET',url)
        policy.check_transport('GET','https://api.tastytrade.com/market-data/Equity/SPY')
        policy.check_transport('POST','https://api.tastytrade.com/oauth/token')
        with self.assertRaises(PermissionError):policy.check_transport('POST','https://api.tastytrade.com/accounts/example/orders')
        with self.assertRaises(PermissionError):policy.check_transport('GET','https://query1.finance.yahoo.com/v8/finance/chart/SPY')

    def test_tastytrade_history_adapter_labels_daily_bars_and_preserves_ohlc(self):
        market=importlib.import_module(PKG+'.services.tasty_market')
        import pandas as pd
        stamp=int(pd.Timestamp('2026-12-18T00:00:00Z').timestamp()*1000)
        candle=types.SimpleNamespace(time=stamp,open=100.,high=102.,low=99.,close=101.,volume=5000)
        fake=types.SimpleNamespace(get_candles=lambda *a,**k:[candle])
        market._CACHE.clear()
        with patch.object(market,'_feed',return_value=fake):
            frame=market.history('ABC',start='2026-12-17',interval='1d')
        self.assertEqual(str(frame.index[0].date()),'2026-12-18')
        self.assertEqual(frame.Close.iloc[0],101.)
        self.assertEqual(frame.attrs['source'],'tastytrade')

    def test_no_legacy_flag_can_enable_new_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            path=str(Path(folder)/'legacy.db')
            with sqlite3.connect(path) as c:
                c.execute('CREATE TABLE icici_config(live_trading_enabled INTEGER)')
                c.execute('INSERT INTO icici_config VALUES(1)')
            policy.initialize(path)
            self.assertFalse(policy.enabled('icici',live=True,path=path))
            with sqlite3.connect(path) as c:self.assertEqual(c.execute('SELECT live_trading_enabled FROM icici_config').fetchone()[0],0)


@unittest.skipUnless(HAS_PASSWORD_LIB,'Werkzeug installed by CI')
class OwnerApprovalTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.password='TEST owner passphrase 123!'
        policy.set_password(self.password,self.path)
        self.messages=[]

    def approve(self,operation,payload):
        challenge=mfa.request_code(operation,payload,self.password,self.path,
            sender=lambda token,chat,message:self.messages.append(message) or True)
        code=re.search(r'Code: (\d{6})',self.messages[-1])[1]
        self.assertNotIn(code,json.dumps(challenge))
        return challenge['challenge_id'],code

    def permissions(self,broker='schwab',live=False):
        return dict(broker=broker,enabled=True,live_enabled=live,revision=policy.state(self.path)['brokers'][broker]['revision'])

    def test_first_run_disabled_and_hash_never_exposed(self):
        self.assertFalse(policy.enabled('schwab',path=self.path))
        self.assertFalse(policy.enabled('icici',live=True,path=self.path))
        public=json.dumps(policy.state(self.path))
        for secret in (self.password,'password_hash','TEST_BOT_TOKEN','TEST_OWNER_CHAT'):self.assertNotIn(secret,public)
        with sqlite3.connect(self.path) as c:self.assertNotEqual(c.execute('SELECT password_hash FROM broker_owner_security').fetchone()[0],self.password)

    def test_enable_requires_password_plus_correct_bound_code(self):
        with self.assertRaises(PermissionError):policy.change('schwab',True,password=self.password,path=self.path)
        payload=self.permissions(live=True);ident,code=self.approve('broker_permissions',payload)
        with self.assertRaises(PermissionError):policy.change('icici',True,True,self.password,self.path,ident,code)
        policy.change('schwab',True,True,self.password,self.path,ident,code)
        self.assertTrue(policy.enabled('schwab',True,self.path))
        with self.assertRaises(PermissionError):policy.change('schwab',True,True,self.password,self.path,ident,code)
        policy.change('schwab',False,path=self.path)
        self.assertFalse(policy.enabled('schwab',path=self.path))

    def test_permission_revision_invalidates_pending_approval(self):
        payload=self.permissions();ident,code=self.approve('broker_permissions',payload)
        policy.change('schwab',False,path=self.path)
        with self.assertRaises(PermissionError):policy.change('schwab',True,False,self.password,self.path,ident,code)

    def test_telegram_destination_change_cannot_redirect_approval(self):
        with sqlite3.connect(self.path) as c:c.execute("UPDATE app_settings SET value='ATTACKER_CHAT' WHERE key='telegram_chat_id'")
        with self.assertRaises(PermissionError):self.approve('broker_permissions',self.permissions())
        self.assertEqual(self.messages,[])

    def test_mfa_expiry_delivery_failure_and_throttling(self):
        payload=self.permissions();ident,code=self.approve('broker_permissions',payload)
        with self.assertRaises(PermissionError):self.approve('broker_permissions',payload)
        with sqlite3.connect(self.path) as c:c.execute("UPDATE security_challenges SET expires='2000-01-01T00:00:00+00:00'")
        with self.assertRaises(PermissionError):mfa.consume(ident,code,'broker_permissions',payload,self.path)

    def test_wrong_code_attempt_limit_and_single_use_race(self):
        payload=self.permissions();ident,code=self.approve('broker_permissions',payload)
        def consume(_):
            try:mfa.consume(ident,code,'broker_permissions',payload,self.path);return True
            except PermissionError:return False
        with ThreadPoolExecutor(max_workers=2) as pool:self.assertEqual(sum(pool.map(consume,range(2))),1)

    def test_exact_delete_one_time_and_audit_atomicity(self):
        payload=safe.delete_payload("DELETE FROM options WHERE symbol='ABC'")
        ident,code=self.approve('sql_delete',payload)
        with self.assertRaises(PermissionError):safe.delete('DELETE FROM options',self.password,ident,code,self.path,True)
        result=safe.delete(payload['query'],self.password,ident,code,self.path)
        self.assertEqual(result['deleted_rows'],3)
        with self.assertRaises(PermissionError):safe.delete(payload['query'],self.password,ident,code,self.path)
        with sqlite3.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM options').fetchone()[0],0)
            self.assertEqual(c.execute("SELECT count(*) FROM broker_access_audit WHERE action LIKE 'approved_delete:%'").fetchone()[0],1)
            self.assertEqual(c.execute('SELECT access_token FROM schwab_config').fetchone()[0],'TEST_SECRET')

    def test_wrong_codes_lock_challenge_and_failed_delivery_never_authorizes(self):
        payload=self.permissions();ident,code=self.approve('broker_permissions',payload)
        wrong='999999' if code!='999999' else '000000'
        for _ in range(5):
            with self.assertRaises(PermissionError):mfa.consume(ident,wrong,'broker_permissions',payload,self.path)
        with self.assertRaises(PermissionError):mfa.consume(ident,code,'broker_permissions',payload,self.path)
        with sqlite3.connect(self.path) as c:c.execute("UPDATE security_challenges SET created='2000-01-01T00:00:00+00:00'")
        with self.assertRaises(PermissionError):mfa.request_code('broker_permissions',payload,self.password,self.path,sender=lambda *a:False)
        with sqlite3.connect(self.path) as c:self.assertEqual(c.execute('SELECT delivered FROM security_challenges ORDER BY created DESC LIMIT 1').fetchone()[0],0)

    def test_password_reset_revokes_approvals_and_keeps_brokers_disabled(self):
        payload=self.permissions();ident,code=self.approve('broker_permissions',payload)
        policy.set_password('Another TEST passphrase!',self.path)
        with self.assertRaises(PermissionError):mfa.consume(ident,code,'broker_permissions',payload,self.path)
        self.assertFalse(policy.enabled('schwab',path=self.path))


class WriteLockTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=str(Path(self.temp.name)/'locks.db')
        self.original=sqlite3.connect
        self.old_config=sys.modules.get(PKG+'.config')
        env=patch.dict(os.environ,{'OIAPP_DB_PATH':self.path});env.start();self.addCleanup(env.stop)
        spec=importlib.util.spec_from_file_location(PKG+'.config',ROOT/'oiapp/config.py')
        self.cfg=importlib.util.module_from_spec(spec);sys.modules[PKG+'.config']=self.cfg;spec.loader.exec_module(self.cfg)
        self.addCleanup(self.restore)
        with sqlite3.connect(self.path) as c:c.execute('CREATE TABLE rows(value INTEGER UNIQUE)');c.execute('INSERT INTO rows VALUES(1)')

    def restore(self):
        sqlite3.connect=self.original
        if self.old_config is None:sys.modules.pop(PKG+'.config',None)
        else:sys.modules[PKG+'.config']=self.old_config

    def assert_another_thread_can_write(self,value=2):
        errors=[]
        def work():
            try:
                with sqlite3.connect(self.path,timeout=.2) as c:c.execute('INSERT INTO rows VALUES(?)',(value,))
            except Exception as exc:errors.append(str(exc))
        t=threading.Thread(target=work,daemon=True);t.start();t.join(1)
        self.assertFalse(t.is_alive(),'Writer lock leaked to another thread')
        self.assertEqual(errors,[])

    def test_failed_connection_and_cursor_statements_release_locks(self):
        for cursor_api in (False,True):
            with closing(sqlite3.connect(self.path)) as c:
                execute=c.cursor().execute if cursor_api else c.execute
                with self.assertRaises(sqlite3.IntegrityError):execute('/* comment */ INSERT INTO rows VALUES(1)')
                self.assertFalse(c.in_transaction)
                self.assert_another_thread_can_write(2 if cursor_api else 3)

    def test_executemany_and_script_failures_roll_back_entire_transaction(self):
        for action in ('many','script'):
            with closing(sqlite3.connect(self.path)) as c:
                with self.assertRaises(sqlite3.IntegrityError):
                    if action=='many':c.cursor().executemany('INSERT INTO rows VALUES(?)',[(9,),(1,)])
                    else:c.executescript('BEGIN; INSERT INTO rows VALUES(9); INSERT INTO rows VALUES(1);')
                self.assertFalse(c.in_transaction)
                self.assertIsNone(c.execute('SELECT value FROM rows WHERE value=9').fetchone())
                self.assert_another_thread_can_write(5 if action=='many' else 6)

    def test_deferred_commit_failure_releases_writer(self):
        with closing(sqlite3.connect(self.path)) as c:
            c.execute('PRAGMA foreign_keys=ON')
            c.executescript('CREATE TABLE parent(id INTEGER PRIMARY KEY); CREATE TABLE child(parent_id INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED);')
            c.execute('INSERT INTO child VALUES(99)')
            with self.assertRaises(sqlite3.IntegrityError):c.commit()
            self.assertFalse(c.in_transaction)
            self.assert_another_thread_can_write()

    def test_health_probe_detects_application_and_native_writer_block(self):
        health=importlib.import_module(PKG+'.services.database_health')
        with closing(sqlite3.connect(self.path)) as c:
            c.execute('BEGIN IMMEDIATE')
            with ThreadPoolExecutor(max_workers=1) as pool:self.assertFalse(pool.submit(health.check,self.path).result()['ok'])
            c.rollback()
        self.assertTrue(health.check(self.path)['ok'])
        with closing(self.cfg._SQLITE_CONNECT(self.path)) as c:
            c.execute('BEGIN IMMEDIATE')
            self.assertFalse(health.check(self.path)['ok'])
            c.rollback()


class ExecutionTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.raw_connection=policy.connection
        connector=patch.object(policy,'connection',lambda path=None:self.raw_connection(path or self.path));connector.start();self.addCleanup(connector.stop)
        require=patch.object(policy,'require',lambda *a,**k:None);require.start();self.addCleanup(require.stop)
        db=types.ModuleType(PKG+'.db');db.DB_PATH=self.path
        self.modules_patch=patch.dict(sys.modules,{PKG+'.db':db});self.modules_patch.start();self.addCleanup(self.modules_patch.stop)
        self.submitted=[]
        journal.initialize()

    def run_partial(self,broker):
        positions=importlib.import_module(PKG+'.services.'+broker+'_positions')
        positions.DB_PATH=self.path
        if broker=='schwab':
            trading=importlib.import_module(PKG+'.services.schwab_trading')
            trading.is_live_trading_enabled=lambda:True
            trading.get_quote=lambda *a,**k:{'ok':True,'ltp':2.}
            def place(*args,**kwargs):
                self.submitted.append(args)
                # Durable position and submission intent exist BEFORE this mock broker call.
                with policy.connection() as c:
                    self.assertEqual(c.execute("SELECT count(*) FROM schwab_auto_positions WHERE status='OPENING'").fetchone()[0],1)
                    self.assertGreater(c.execute("SELECT count(*) FROM execution_submissions WHERE status='SUBMISSION_PENDING'").fetchone()[0],0)
                return {'ok':True,'order_id':'order-1'} if len(self.submitted)==1 else {'ok':False,'error':'fixture leg rejection'}
            trading.place_option_order=place
            trading.poll_order_fill=lambda *a,**k:{'filled':True,'status':'FILLED','average_price':2.}
            legs=[dict(leg_index=0,instrument_type='option',side='LONG',right='call',strike_price=100,expiry_date='2027-01-15',quantity=1),
                  dict(leg_index=1,instrument_type='option',side='SHORT',right='call',strike_price=105,expiry_date='2027-01-15',quantity=1)]
            return positions,lambda:positions.open_position('fixture','ABC',legs,100,50)
        breeze=importlib.import_module(PKG+'.services.icici_breeze')
        breeze.is_live_trading_enabled=lambda:True
        breeze.get_quote=lambda *a,**k:{'ok':True,'ltp':2.}
        @journal.submission('icici')
        def place(**kwargs):
            self.submitted.append(kwargs)
            return {'ok':True,'order_id':'order-1'} if len(self.submitted)==1 else {'ok':False,'error':'fixture leg rejection'}
        breeze.place_order=place
        breeze.poll_order_fill=lambda *a,**k:{'filled':True,'status':'FILLED','average_price':2.}
        legs=[dict(leg_index=0,side='LONG',right='call',strike_price=100,quantity=1),dict(leg_index=1,side='SHORT',right='call',strike_price=105,quantity=1)]
        return positions,lambda:positions.open_position('fixture','ABC','2027-01-15',legs,100,50)

    def test_half_fill_persists_and_blocks_next_open_schwab(self):
        positions,open_position=self.run_partial('schwab')
        result=open_position()
        self.assertFalse(result['ok'])
        self.assertIsNotNone(result['position_id'])
        with policy.connection() as c:
            self.assertEqual(c.execute('SELECT status FROM schwab_auto_positions').fetchone()[0],'RECOVERY_REQUIRED')
            self.assertEqual(c.execute('SELECT status FROM execution_submissions ORDER BY rowid LIMIT 1').fetchone()[0],'FILLED')
        again=open_position()
        self.assertIn('reconciliation',again['error'])
        self.assertEqual(len(self.submitted),2)

    def test_half_fill_persists_and_blocks_next_open_icici(self):
        positions,open_position=self.run_partial('icici')
        result=open_position()
        self.assertFalse(result['ok'])
        with policy.connection() as c:
            self.assertEqual(c.execute('SELECT status FROM icici_auto_positions').fetchone()[0],'RECOVERY_REQUIRED')
            self.assertEqual(c.execute('SELECT count(*) FROM execution_submissions').fetchone()[0],2)
        self.assertFalse(open_position()['ok'])
        self.assertEqual(len(self.submitted),2)

    def test_position_persistence_failure_sends_no_order(self):
        positions,open_position=self.run_partial('schwab')
        with patch.object(positions,'reserve_position',side_effect=sqlite3.OperationalError('fixture disk write failure')):
            with self.assertRaises(sqlite3.OperationalError):open_position()
        self.assertEqual(self.submitted,[])


@unittest.skipUnless(importlib.util.find_spec('flask'),'Flask installed by CI')
class RouteTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.original=policy.connection
        p=patch.object(policy,'connection',lambda path=None:self.original(path or self.path));p.start();self.addCleanup(p.stop)
        from flask import Flask
        routes=importlib.import_module(PKG+'.services.security_routes')
        self.routes=routes
        app=Flask(__name__);app.testing=True;app.register_blueprint(routes.security_bp);routes.install_request_guards(app)
        @app.get('/schwab/access_token_reveal')
        def reveal():return 'TEST_SECRET'
        @app.post('/api/schwab-auto/orders/test')
        def order():return 'should not run'
        self.client=app.test_client()

    def test_disabled_routes_and_reveal_blocked(self):
        self.assertEqual(self.client.get('/schwab/access_token_reveal').status_code,403)
        self.assertEqual(self.client.post('/api/schwab-auto/orders/test').status_code,403)
        result=self.client.get('/connections/api/security/status')
        self.assertEqual(result.status_code,200)
        self.assertFalse(result.json['password_configured'])

    def test_no_http_password_bootstrap_and_cross_origin_changes_denied(self):
        self.assertEqual(self.client.post('/connections/api/security/setup',json={'password':'attacker'}).status_code,404)
        self.assertEqual(self.client.post('/connections/api/security/execute',json={},headers={'Origin':'https://untrusted.invalid'}).status_code,403)


@unittest.skipUnless(importlib.util.find_spec('pandas_market_calendars'),'Exchange calendar installed by CI')
class ExpiryCalendarTests(unittest.TestCase):
    def test_early_close_has_only_actual_remaining_time(self):
        self.assertAlmostEqual(models.equity_days_remaining('2026-11-27','2026-11-27T12:00:00-05:00'),1/24)
        self.assertEqual(models.equity_days_remaining('2026-11-27','2026-11-27T14:00:00-05:00'),0.)


if __name__=='__main__':unittest.main(verbosity=2)

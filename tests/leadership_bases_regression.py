"""Independent base lifecycle and optional quote validation, without providers."""
from contextlib import closing
from copy import deepcopy
import importlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[1];PKG='_leaders_test'
for name,path in [('',ROOT/'oiapp'),('.services',ROOT/'oiapp/services'),('.scanners',ROOT/'oiapp/scanners')]:
    m=types.ModuleType(PKG+name);m.__path__=[str(path)];sys.modules[m.__name__]=m
conf=types.ModuleType(PKG+'.config');conf.DB_PATH='unused';sys.modules[conf.__name__]=conf
engine=importlib.import_module(PKG+'.services.leadership_bases.engine')
service=importlib.import_module(PKG+'.services.leadership_bases.service')
verticals=importlib.import_module(PKG+'.services.leadership_bases.verticals')
outbox=importlib.import_module(PKG+'.services.alert_outbox')


def fixture():
    close=np.r_[np.linspace(70,80,260),np.linspace(80,116,40),np.linspace(116,119,30),119.2]
    n=len(close);spread=np.r_[np.ones(300),np.linspace(3,.3,30),.3]
    f=pd.DataFrame(dict(Open=close-.2,High=close+spread,Low=close-spread,Close=close,
        Volume=np.r_[np.full(300,2e6),np.linspace(2e6,5e5,30),6e5]),index=pd.date_range(end='2026-12-28 21:00Z',periods=n,freq='B'))
    market=f.copy();market.Close=np.linspace(110,90,n);market.Open=market.Close+.1;market.High=market.Close+.5;market.Low=market.Close-.5
    return f,market


def extra():return dict(sector=dict(etf='XLK'),sector_applicable=True,growth=dict(status='Unavailable'),
    market_regime=dict(state='Bullish',bar_close='2026-12-28T21:00:00+00:00'),sector_regime=dict(state='Bullish',bar_close='2026-12-28T21:00:00+00:00'))


def append(f,values):
    x=f.copy();x.loc[f.index[-1]+pd.offsets.BDay()]=values;return x


def lifecycle():
    f,m=fixture();c=engine.config(dict(direction='bull'));r=engine.analyze(f,m,m,c,extras=extra())
    trigger=r['base']['trigger'];f2=append(f,[trigger-.3,trigger+1.5,trigger-.5,trigger+1,4e6]);m2=append(m,[90,90.5,89.5,90,2e6])
    t=engine.analyze(f2,m2,m2,c,r,extra());f3=append(f2,[trigger+.1,trigger+1.8,trigger-.1,trigger+1.3,2e6]);m3=append(m2,[90,90.5,89.5,90,2e6])
    ret=engine.analyze(f3,m3,m3,c,t,extra());return c,(f,m,r),(f2,m2,t),(f3,m3,ret)


class EngineTests(unittest.TestCase):
    def test_defaults_and_invalid_inputs(self):
        self.assertFalse(engine.config()['option_check']);self.assertFalse(engine.config()['option_refresh'])
        for c in [dict(timeframe='1m'),dict(option_check=1),dict(base_bars=5),dict(symbols=['/ES']),dict(impulse_pct=float('nan')),dict(max_dte=10,min_dte=40),dict(unknown=True)]:
            with self.subTest(c=c),self.assertRaises(ValueError):engine.config(c)
    def test_frozen_lifecycle_and_first_retest(self):
        c,(f,m,r),(f2,m2,t),(f3,m3,ret)=lifecycle()
        self.assertIn('growth',r['disabled_checks']);self.assertEqual(r['state'],'Ready');self.assertTrue(r['baseline']);self.assertTrue(all(r['checks'].values()),r['checks'])
        self.assertEqual(t['state'],'Triggered');self.assertFalse(t['baseline']);self.assertEqual(t['base']['id'],r['base']['id'])
        self.assertEqual(t['base']['trigger'],r['base']['trigger']);self.assertEqual(ret['state'],'Retest');self.assertEqual(ret['event'],'Retest')
        inv=ret['base']['invalidation'];f4=append(f3,[inv+.1,inv+.2,inv-1.5,inv-1,3e6]);m4=append(m3,[90,90.5,89.5,90,2e6])
        fail=engine.analyze(f4,m4,m4,c,ret,extra());self.assertEqual(fail['state'],'Invalidated')
    def test_bearish_candidate_and_prefix_causality(self):
        f,m=fixture();bear=f.copy();bear.Open=250-f.Open;bear.Close=250-f.Close;bear.High=250-f.Low;bear.Low=250-f.High
        bench=m.copy();bench.Open=250-m.Open;bench.Close=250-m.Close;bench.High=250-m.Low;bench.Low=250-m.High
        r=engine.analyze(bear,bench,bench,dict(direction='bear'),extras=extra());self.assertEqual(r['state'],'Ready',r['checks'])
        future=append(f,[120,121,119,120.5,1e6]);before=engine.analyze(f,m,m,{},extras=extra())
        self.assertEqual(engine.analyze(future.loc[:f.index[-1]],m,m,{},extras=extra()),before)
    def test_gap_is_baseline_missing_sector_and_growth_fail_closed(self):
        c,(f,m,r),(f2,m2,t),_=lifecycle();old=dict(r,bar_close=f.index[-5].isoformat())
        gap=engine.analyze(f2,m2,m2,c,old,extra());self.assertTrue(gap['baseline'])
        missing=engine.analyze(f,m,None,c,extras=extra());self.assertFalse(missing['checks']['sector_relative_strength'])
        missing=engine.analyze(f,m,m,dict(c,require_growth=True),extras=extra());self.assertFalse(missing['checks']['growth'])
        bad=f.copy();bad.Volume=0
        with self.assertRaises(ValueError):engine.analyze(bad,m,m,c)
        flat=f.copy();flat[['Open','High','Low','Close']]=100
        with self.assertRaises(ValueError):engine.analyze(flat,m,m,c)


NOW=pd.Timestamp('2026-12-29 15:00Z')
def quote_fixture(side='bull'):
    sign=1 if side=='bull' else -1;short=95 if sign==1 else 105
    row=dict(symbol='TEST',side=side,state='Retest',checks={k:True for k in ['market_relative_strength','sector_relative_strength','liquid','growth']},
        alignment=True,base=dict(invalidation=96 if sign==1 else 104,atr=1.))
    def leg(strike,bid,ask):return dict(expiration='2027-02-05',type='P' if sign==1 else 'C',standard=True,multiplier=100,
        quote_time=NOW.isoformat(),strike=strike,bid=bid,ask=ask,delta=-.25 if sign==1 else .25,oi=500)
    q=dict(symbol='TEST',underlying_price=100.,underlying_quote_time=NOW.isoformat(),source='fixture',contracts=[leg(short,2.5,2.6),leg(short-sign*5,.4,.5)])
    earnings=dict(date='2027-03-01',confirmed=True,checked_at=NOW.isoformat());c=engine.config(dict(profile='credit_vertical',option_check=True))
    return row,c,q,earnings


class OptionTests(unittest.TestCase):
    def test_off_requires_no_option_earnings_or_session_data(self):
        r,c,q,e=quote_fixture();c['option_check']=False
        v=verticals.select(r,c,None,{},NOW,False);self.assertEqual(v['status'],'Underlying-only idea');self.assertIsNone(v['candidate']);self.assertEqual(v['reasons'],[])
    def test_conservative_spread_math_and_bear_mirror(self):
        for side in ('bull','bear'):
            r,c,q,e=quote_fixture(side);v=verticals.select(r,c,q,e,NOW,True);self.assertEqual(v['status'],'Qualified quote candidate',v)
            candidate=v['candidate'];self.assertEqual(candidate['credit'],2);self.assertEqual(candidate['max_loss'],300);self.assertEqual(candidate['max_profit'],200)
            self.assertEqual(candidate['dte'],38);self.assertEqual(candidate['breakeven'],93 if side=='bull' else 107)
            c['risk_budget']=299;self.assertIsNone(verticals.select(r,c,q,e,NOW,True)['candidate'])
    def test_stale_quotes_missing_earnings_liquidity_adjustment_and_closed_session(self):
        for mode in ('stale','future','earnings','oi','adjusted','spot','window','closed','alignment','earnings_before_expiry'):
            r,c,q,e=quote_fixture();opened=True
            if mode=='stale':q['contracts'][0]['quote_time']=(NOW-pd.Timedelta(minutes=10)).isoformat()
            if mode=='future':q['underlying_quote_time']=(NOW+pd.Timedelta(minutes=10)).isoformat()
            if mode=='earnings':e={}
            if mode=='oi':q['contracts'][0]['oi']=0
            if mode=='adjusted':q['contracts'][0]['standard']=False
            if mode=='spot':q['underlying_price']=95
            if mode=='window':c.update(min_dte=40,max_dte=45)
            if mode=='closed':opened=False
            if mode=='alignment':r['alignment']=False
            if mode=='earnings_before_expiry':e['date']='2027-01-05'
            with self.subTest(mode=mode):self.assertIsNone(verticals.select(r,c,q,e,NOW,opened)['candidate'])


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.db=str(Path(self.temp.name)/'leaders.db');conf.DB_PATH=self.db;outbox.DB_PATH=self.db;outbox._table_ready=False
        with sqlite3.connect(self.db) as c:c.executescript("CREATE TABLE watchlists(id INTEGER PRIMARY KEY,name TEXT);CREATE TABLE watchlist_symbols(watchlist_id INTEGER,symbol TEXT);INSERT INTO watchlists VALUES(1,'Options Watchlist');INSERT INTO watchlist_symbols VALUES(1,'TEST');")
        self.c,self.first,self.second,self.third=lifecycle();self.c.update(profile='credit_vertical',option_check=False)
        self.src=dict(id=8,kind='leadership_bases',label='Leaders',watchlist_id='1',query_text=json.dumps(self.c),enabled=1,refresh_before_run=True,run_session='always',candle_session='regular')
        self.master=dict(enabled=True,ai_gate_enabled=False);self.sn=types.SimpleNamespace(get_config=lambda:self.master,get_source=lambda sid:self.src,list_sources=lambda:[self.src])
        self.patch=patch.object(service,'notifier',return_value=self.sn);self.patch.start();service.install();self.loads=[]
    def tearDown(self):self.patch.stop();self.temp.cleanup()
    def run_frame(self,stage,dry=False,option_loader=None):
        f,m,_=stage
        def loader(symbol,c,now,tf):self.loads.append((symbol,tf,service.alert_source_policy.current().copy()));return f if symbol=='TEST' else m
        meta=dict(extra(),earnings=dict(not_applicable=True))
        with patch.object(service.data,'expected',return_value=f.index[-1]):
            return service.run(self.src,dry_run=dry,scheduled=not dry,loader=loader,metadata_loader=lambda *a:meta,
                option_loader=option_loader or (lambda *a,**k: (_ for _ in ()).throw(AssertionError('Option IO disabled'))),
                clock=lambda:f.index[-1]+pd.Timedelta(seconds=10),open_check=lambda n:True)
    def count(self,table):
        with sqlite3.connect(self.db) as c:return c.execute('SELECT count(*) FROM '+table).fetchone()[0]
    def test_baseline_then_frozen_trigger_atomic_dedup_and_off_makes_no_option_calls(self):
        one=self.run_frame(self.first);self.assertTrue(one['ok'],one);self.assertEqual(one['queued'],0);self.assertEqual(self.count('lb_events'),0)
        two=self.run_frame(self.second);self.assertTrue(two['ok'],two);self.assertEqual(two['queued'],1);self.assertEqual(two['option_calls'],0)
        self.assertEqual(two['rows'][0]['vertical']['status'],'Underlying-only idea');self.assertEqual(self.count('alert_outbox'),1)
        prior=len(self.loads);again=self.run_frame(self.second);self.assertEqual(again['cached'],1);self.assertEqual(len(self.loads),prior);self.assertEqual(self.count('lb_observations'),2)
        self.run_frame(self.third);self.assertEqual(self.count('alert_outbox'),2)
    def test_preview_never_writes_events_and_refresh_scope_is_honored(self):
        self.src['refresh_before_run']=False;result=self.run_frame(self.first,dry=True)
        self.assertTrue(result['ok'],result);self.assertEqual(self.count('lb_rows'),0);self.assertEqual(self.count('alert_outbox'),0)
        self.assertTrue(all(not p[2]['refresh_before_run'] for p in self.loads));self.assertEqual(service.alert_source_policy.current(),{})
    def test_source_off_master_off_and_option_only_edit_preserves_frozen_price_policy(self):
        self.src['enabled']=False;self.assertTrue(self.run_frame(self.first)['paused']);self.assertEqual(self.loads,[])
        self.src['enabled']=True;self.master['enabled']=False;self.assertTrue(self.run_frame(self.first)['paused'])
        self.master['enabled']=True;self.run_frame(self.first);self.run_frame(self.second)
        before=service.policy(self.src,self.c,True);self.c['option_check']=True;self.src['query_text']=json.dumps(self.c)
        self.assertEqual(service.policy(self.src,self.c,True),before)
        result=self.run_frame(self.second,option_loader=lambda *a,**k:None);self.assertEqual(result['rows'][0]['state'],'Triggered');self.assertEqual(result['queued'],0)
    def test_delivery_suppresses_disabled_changed_and_superseded_notifications(self):
        self.run_frame(self.first);self.run_frame(self.second)
        with sqlite3.connect(self.db) as con:p=json.loads(con.execute('SELECT payload_json FROM alert_outbox').fetchone()[0])
        with patch.object(service,'market_now',return_value=self.second[0].index[-1]+pd.Timedelta(seconds=20)):
            self.assertTrue(service.delivery_allowed(p));self.src['enabled']=False;self.assertFalse(service.delivery_allowed(p));self.src['enabled']=True
            original=self.src['query_text'];self.src['query_text']=json.dumps(dict(self.c,alert_stages=[]));self.assertFalse(service.delivery_allowed(p));self.src['query_text']=original
            self.src['refresh_before_run']=False;self.assertTrue(service.delivery_allowed(p))
            self.run_frame(self.third);self.assertFalse(service.delivery_allowed(p))
    def test_native_source_integration_and_page_default(self):
        source=(ROOT/'oiapp/scanners/signal_notifier.py').read_text();self.assertIn('elif kind == "leadership_bases"',source)
        html=(ROOT/'templates/leadership_bases.html').read_text();self.assertIn('id="lb-option-check">',html)
        self.assertIn('data-tab="leadership-bases"',(ROOT/'templates/index.html').read_text())

    def test_rotate_bounded_universe_and_share_benchmark_fetches(self):
        names=['S'+str(i) for i in range(45)]
        with sqlite3.connect(self.db) as con:
            con.execute('DELETE FROM watchlist_symbols');con.executemany('INSERT INTO watchlist_symbols VALUES(1,?)',[(s,) for s in names])
        result=self.run_frame(self.first);self.assertEqual(result['scanned'],40);self.assertFalse(result['coverage_complete']);self.assertTrue(result['ok'])
        self.assertEqual(result['remaining'],5);self.assertEqual(sum(s=='SPY' for s,t,p in self.loads),1)
        again=self.run_frame(self.first);self.assertTrue(again['ok']);self.assertEqual(self.count('lb_rows'),45)

    def test_option_fetch_off_refresh_on_and_no_repeat_alert_on_same_bar(self):
        self.run_frame(self.first);self.run_frame(self.second);self.run_frame(self.third)
        self.c.update(option_check=True,option_refresh=True,market_gate=False);self.src['query_text']=json.dumps(self.c);calls=[]
        def quotes(symbol,c,now,path,refresh):
            calls.append(refresh);r,_,q,e=quote_fixture();q['symbol']=symbol;q['underlying_price']=130;q['underlying_quote_time']=now.isoformat()
            inv=self.third[2]['base']['invalidation'];short=int(inv)-1
            for i,leg in enumerate(q['contracts']):leg.update(quote_time=now.isoformat(),strike=short-i*5,expiration=str((now+pd.Timedelta(days=38)).date()))
            return q
        result=self.run_frame(self.third,option_loader=quotes);self.assertEqual(calls,[True]);self.assertEqual(result['option_calls'],1)
        self.assertEqual(result['rows'][0]['vertical']['status'],'Qualified quote candidate',result)
        count=self.count('alert_outbox');self.run_frame(self.third,option_loader=quotes);self.assertEqual(self.count('alert_outbox'),count)
        self.src['refresh_before_run']=False;self.run_frame(self.third,option_loader=quotes);self.assertFalse(calls[-1])

    def test_failed_refresh_revokes_price_and_option_candidate_delivery(self):
        self.run_frame(self.first);self.run_frame(self.second)
        with patch.object(service.data,'expected',side_effect=ValueError('Missing fresh history')):
            result=service.run(self.src,scheduled=True,clock=lambda:NOW)
        self.assertFalse(result['ok']);self.assertIn('Missing fresh history',result['errors'][0]['error'])
        with sqlite3.connect(self.db) as con:r=json.loads(con.execute('SELECT body FROM lb_rows').fetchone()[0])
        self.assertTrue(r['data_error']);self.assertNotIn('vertical',r)

    def test_final_candle_grace_has_no_effect_on_other_sources(self):
        left=pd.Timestamp('2026-12-29 14:30Z');right=pd.Timestamp('2026-12-29 21:00Z')
        with patch.object(service.alert_source_policy,'windows',return_value=[(left,right)]):
            self.assertTrue(service.alert_source_policy.session_open(dict(kind='leadership_bases',run_session='regular'),right+pd.Timedelta(minutes=19)))
            self.assertFalse(service.alert_source_policy.session_open(dict(kind='leadership_bases',run_session='regular'),right+pd.Timedelta(minutes=20)))
            self.assertFalse(service.alert_source_policy.session_open(dict(kind='scanner_query',run_session='regular'),right+pd.Timedelta(seconds=1)))

    def test_flask_routes_saved_defaults_errors_and_preview_isolation(self):
        try:from flask import Flask
        except ImportError:self.skipTest('Flask runs in CI')
        routes=importlib.import_module(PKG+'.scanners.leadership_bases');app=Flask('leaders',template_folder=str(ROOT/'templates'));app.register_blueprint(routes.bp)
        client=app.test_client();self.assertEqual(client.get('/leadership-bases/').status_code,200)
        state=client.get('/leadership-bases/api/state?source_id=new').get_json();self.assertFalse(state['config']['option_check'])
        self.assertEqual(client.post('/leadership-bases/api/settings',json=dict(config=dict(option_check=1))).status_code,400)
        with patch.object(service,'run',return_value=dict(ok=True,preview=True,rows=[])) as mocked:
            response=client.post('/leadership-bases/api/preview',json=dict(config=dict(symbols=['TEST'])))
            self.assertEqual(response.status_code,200);self.assertTrue(mocked.call_args.kwargs['dry_run'])
        self.assertEqual(self.count('alert_outbox'),0)


if __name__=='__main__':unittest.main()

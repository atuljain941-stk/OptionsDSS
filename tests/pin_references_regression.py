"""Opening references remain frozen; volume/flow never masquerade as live OI."""
import importlib
import ast
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta
from types import ModuleType
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
PKG='_pin_references_test'
pkg=ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
a=importlib.import_module(PKG+'.services.pin_references')
archive=importlib.import_module(PKG+'.services.strike_snapshots')
engine=importlib.import_module(PKG+'.services.gex_engine')
ET=ZoneInfo('America/New_York')


def stamp(t):return datetime.fromisoformat('2026-12-24T'+t).replace(tzinfo=ET)


def snapshot(time='09:30',oi=100,volume=10):
    return dict(symbol='SPY',expiry='2026-12-24',spot=100,slot=stamp(time).isoformat(),
                started_at=stamp(time).isoformat(),captured_at=(stamp(time)+timedelta(seconds=10)).isoformat(),
                strikes=list(range(90,111)),rows=[dict(strike=k,type=side,oi=oi+(50 if side=='call' and k==100 else 0),
                  day_volume=volume+(100 if side=='put' and k==101 else 0),iv=.25,contract_multiplier=100)
                  for k in range(90,111) for side in ('call','put')])


class PinTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=str(Path(self.temp.name)/'archive.db')
        archive.install(self.path,start_worker=False)
        self.days=patch.object(engine,'equity_days_remaining',return_value=.2);self.days.start()

    def tearDown(self):self.days.stop();self.temp.cleanup()

    def save(self,p):
        with sqlite3.connect(self.path) as con:
            con.execute('INSERT INTO strike_snapshots VALUES(?,?,?,?,?,?,?,?)',
                        ('SPY',p['slot'],'2026-12-24',p['slot'],p['captured_at'],'OBSERVED',json.dumps(p),None))

    def test_oi_metrics_match_canonical_gex_definitions(self):
        p=snapshot();actual=a.calculate(p)['oi']
        rows=[dict(r,multiplier=r['contract_multiplier'],expiration=p['expiry']) for r in p['rows']]
        canonical=engine.compute(rows,100,asof=stamp('09:31'))
        self.assertEqual(actual['max_pain'],canonical['max_pain'])
        self.assertEqual(actual['pin'],canonical['pin_strike'])

    def test_volume_changes_never_alter_oi_metrics(self):
        old=snapshot();new=snapshot(volume=1000)
        new['rows'][4]['day_volume']=100000
        self.assertEqual(a.calculate(old)['oi'],a.calculate(new)['oi'])
        self.assertNotEqual(a.calculate(old)['activity'],a.calculate(new)['activity'])

    def test_missing_or_zero_volume_does_not_create_proxy(self):
        p=snapshot()
        p['rows'][0]['day_volume']=None
        self.assertEqual(a.calculate(p)['activity']['quality'],'INCOMPLETE_WEIGHTS')
        for r in p['rows']:r['day_volume']=0
        self.assertIsNone(a.calculate(p)['activity']['max_pain'])
        self.assertIsNotNone(a.calculate(p)['oi']['max_pain'])

    def test_opening_is_frozen_while_latest_changes(self):
        first=snapshot();self.save(first)
        before=a.read(self.path,'SPY',first['expiry'],stamp('09:45'))['opening']
        later=snapshot('10:00',oi=1000,volume=10000);self.save(later)
        after=a.read(self.path,'SPY',first['expiry'],stamp('10:15'))
        self.assertEqual(before,after['opening'])
        self.assertEqual(after['latest']['slot'],later['slot'])
        self.assertEqual(len(after['history']),2)

    def test_late_start_does_not_fabricate_930_reference(self):
        p=snapshot('10:00');self.save(p)
        result=a.read(self.path,'SPY',p['expiry'],stamp('10:15'))
        self.assertIsNone(result['opening']);self.assertIsNotNone(result['latest'])

    def test_expiry_day_and_future_observations_are_isolated(self):
        p=snapshot();self.save(p)
        self.assertIsNone(a.read(self.path,'SPY','2026-12-25',stamp('10:15'))['latest'])
        self.assertIsNone(a.read(self.path,'SPY',p['expiry'],stamp('09:30'))['latest'])
        self.assertIsNone(a.read(self.path,'SPY',p['expiry'],stamp('10:15')+timedelta(days=1))['latest'])

    def test_stale_latest_remains_timestamped_but_identified(self):
        p=snapshot();self.save(p)
        result=a.read(self.path,'SPY',p['expiry'],stamp('10:30'))
        self.assertTrue(result['stale']);self.assertIsNotNone(result['opening'])

    def test_no_database_returns_unavailable_without_creating_tables(self):
        path=str(Path(self.temp.name)/'empty.db')
        self.assertIsNone(a.read(path,'SPY','2026-12-24',stamp('10:00'))['opening'])
        with sqlite3.connect(path) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM sqlite_master').fetchone()[0],0)

    def test_observed_flow_is_separate_and_never_added_to_oi(self):
        p=snapshot('10:00')
        state=dict(expiry=p['expiry'],status='collecting',last=stamp('10:00').timestamp(),
                   strike_rows={'A':dict(strike=101,volume=100,classified_volume=90,delta=100000),
                                'B':dict(strike=100,volume=100,classified_volume=90,delta=-20000)})
        with sqlite3.connect(self.path) as con:
            con.execute('CREATE TABLE delta_flow_checkpoint(symbol TEXT,day TEXT,payload TEXT)')
            con.execute('INSERT INTO delta_flow_checkpoint VALUES(?,?,?)',('SPY','2026-12-24',json.dumps(state)))
        before=a.calculate(p)
        flow=a.checkpoint_flow(self.path,'SPY',p)
        self.assertEqual(flow['focus'],101);self.assertEqual(flow['bias'],'positive')
        self.assertEqual(flow['coverage'],.9);self.assertEqual(before,a.calculate(p))
        state['gap']=True
        with sqlite3.connect(self.path) as con:con.execute('UPDATE delta_flow_checkpoint SET payload=?',(json.dumps(state),))
        self.assertIsNone(a.checkpoint_flow(self.path,'SPY',p)['focus'])

    def test_missing_collector_never_creates_flow(self):
        self.assertEqual(a.checkpoint_flow(self.path,'SPY',snapshot())['status'],'UNAVAILABLE')

    def test_persisted_metrics_are_reused_without_recalculation(self):
        p=snapshot();p['pin_metrics']=a.calculate(p);self.save(p)
        with patch.object(a,'calculate',side_effect=AssertionError('Must use saved metrics')):
            self.assertEqual(a.read(self.path,'SPY',p['expiry'],stamp('10:00'))['opening']['oi'],p['pin_metrics']['oi'])

    def test_overnight_oi_supplies_opening_without_930_collection(self):
        p=snapshot('10:00');self.save(p)
        old='2026-12-23T17:00:00-05:00'
        with sqlite3.connect(self.path) as con:
            con.execute('CREATE TABLE options(symbol TEXT,expiration TEXT,fetch_ts TEXT,strike REAL,type TEXT,oi REAL,iv REAL,underlying REAL,data_source TEXT)')
            con.executemany('INSERT INTO options VALUES(?,?,?,?,?,?,?,?,?)',
                            [('SPY',p['expiry'],old,r['strike'],r['type'],r['oi'],r['iv'],100,'tastytrade') for r in p['rows']])
            con.execute('INSERT INTO options VALUES(?,?,?,?,?,?,?,?,?)',('SPY',p['expiry'],stamp('10:00').isoformat(),105,'call',999999,.3,105,'tastytrade'))
        result=a.read(self.path,'SPY',p['expiry'],stamp('10:15'))
        self.assertEqual(result['opening']['reference_kind'],'overnight_oi')
        self.assertEqual(result['opening']['captured_at'],old)
        self.assertIsNotNone(result['opening']['oi']['max_pain'])
        self.assertIsNotNone(result['opening']['oi']['pin'])
        self.assertFalse(result['opening']['oi_asof_verified'])
        self.assertEqual(result['opening'],a.read(self.path,'SPY',p['expiry'],stamp('11:00'))['opening'])

    def test_production_read_api_returns_saved_references_and_validates_expiry(self):
        try:
            from flask import Flask,Blueprint,jsonify,request
        except ImportError:self.skipTest('Flask installed in CI')
        tree=ast.parse((ROOT/'oiapp/scanners/gex_pine_export.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='pin_references_api')
        bp=Blueprint('pins',__name__)
        ns=dict(__package__=PKG+'.scanners',gex_pine_bp=bp,jsonify=jsonify,request=request,
                datetime=datetime,_MARKET_OVERVIEW_SYMBOLS=('SPY','QQQ','IWM'))
        exec(compile(ast.Module(body=[node],type_ignores=[]),'pin_api','exec'),ns)
        app=Flask(__name__);app.register_blueprint(bp,url_prefix='/gex')
        config=ModuleType(PKG+'.config');config.DB_PATH=self.path
        with patch.dict(sys.modules,{config.__name__:config}),app.test_client() as client:
            self.assertEqual(client.get('/gex/pin-references?expiry=bad').status_code,400)
            response=client.get('/gex/pin-references?expiry=2026-12-24')
            self.assertEqual(response.status_code,200)
            self.assertEqual(len(response.get_json()['results']),3)
            self.assertIn('no-store',response.headers['Cache-Control'])


if __name__=='__main__':unittest.main(verbosity=2)

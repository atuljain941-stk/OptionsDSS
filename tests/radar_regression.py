"""Run in a fresh process from repo root: python -m unittest discover -s tests -p radar_regression.py"""
import os
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from datetime import datetime, timedelta
import pandas as pd

tmp = tempfile.TemporaryDirectory()
os.environ["OIAPP_DB_PATH"] = tmp.name + "/test.db"
from oiapp.services import momentum_radar as r, unified_scheduler
from oiapp.services import radar_engine as e
from oiapp.scanners import scanner_builder as sb

NOW = datetime(2026,12,18,10,0,10,tzinfo=r.ET)
DAY = "2026-12-18"
SESSION = [DAY,"2026-12-17","2026-12-16"]
ITEM = dict(symbol="ABC",sector="XLK",levels=[98,102],atr=2,weekly=1,daily=1)


def candles(sign=1, failed=False):
    idx = pd.date_range("2026-12-18 09:30",periods=31,freq="min",tz=r.ET)
    f = pd.DataFrame(dict(Open=99.9,Close=99.95,High=99.96,Low=99.89,Volume=100.),index=idx)
    f.iloc[26:28] = [99.95,99.9,99.96,99.88,100]
    f.iloc[28:30] = [99.9,100,100.01,99.89,300]
    f.iloc[-1] = [101,102,103,100,5000]
    if sign<0:
        f[["Close","Open","Low","High"]] = 200-f[["Close","Open","High","Low"]].values
    d = list(e.bars(f,NOW))
    d[2] = d[1].head(1).copy()
    d[2].index -= pd.Timedelta(days=1)
    if failed:
        d[2]["Open"] = 101 if sign>0 else 99
        d[1] = d[1].head(1).copy()
        d[1]["High" if sign>0 else "Low"] = 100-sign*.03
    return d


def tape(s=1):
    key = "call:101.0" if s>0 else "put:99.0"
    return dict(spot=100,qualified=True,delta=s*20000,
                quotes={key:dict(ask=1.,bid=.98,timestamp=NOW.timestamp())})


class Radar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert str(r.DB_PATH).startswith(tmp.name)
        with patch.object(unified_scheduler,"register"):
            r.install()
            r.install()
        with r.db() as c:
            c.executescript("""
            CREATE TABLE scanner_definitions(id,query_text,benchmark);
            CREATE TABLE watchlist_symbols(symbol,watchlist_id);
            INSERT INTO watchlist_symbols VALUES('ABC',1),('OTHER',2);
            CREATE TABLE options(symbol,expiration,fetch_ts,type,strike,oi,gamma,delta);
            """)
            c.execute("INSERT INTO scanner_definitions VALUES(1,?,'SPY')",
                      (sb.BUILTIN_SCANNER_QUERY_MAP["momentum radar - daily discovery"],))
            for day,oi in zip(SESSION[1:],[500,200]):
                for kind,k,v in [('call',101,250),('put',99,oi)]:
                    c.execute("INSERT INTO options VALUES('ABC','2026-12-24',?,?,?,?,0.1,0.4)",
                              (day+" 16:00",kind,k,v))

    def test_both_sides(self):
        for s in (1,-1):
            for failed in (True,False):
                p = e.signal(ITEM,candles(s,failed),0,0,2)
                self.assertEqual(p["sign"],s)
                self.assertEqual("CHoCH" in p["setup"],failed)
                self.assertIsNone(p["pop"])
                q = e.contract(p,tape(s),[100+s],"2026-12-24",NOW,2)
                self.assertGreater(q["estimate"],0)
                self.assertIn("invalid",e.message(q))

    def test_reject(self):
        d = candles()
        self.assertEqual(d[0].Close.iloc[-1],100)
        for item,m in [(dict(ITEM,levels=[100.1]),0),(ITEM,-.01)]:
            with self.assertRaises(ValueError):
                e.signal(item,d,m,0,2)
        p = e.signal(ITEM,d,0,0,2)
        for bad in [dict(delta=-1),dict(qualified=False),dict(spot=101),dict(quotes={})]:
            with self.assertRaises(ValueError):
                e.contract(p,dict(tape(),**bad),[101],"2026-12-24",NOW,2)
        with self.assertRaises(ValueError):
            e.support(p,dict(fetch_ts="2026-12-10"),SESSION[1],DAY,2)
        d[0].iloc[-1,4] = 1
        with self.assertRaisesRegex(ValueError,"Volume"):
            e.signal(ITEM,d,0,0,2)

    def test_cycle(self):
        with r.db() as c:
            with self.assertRaises(ValueError):
                r.selection(c,dict(query=1,watchlist=3))
        idx = pd.bdate_range(end=SESSION[1],periods=600)
        f = pd.DataFrame(dict(Open=95.,High=96.,Low=94.,Close=95.,Volume=100.),index=idx)
        f.iloc[-1] = [95,102,94,100,500]
        snapshot = sb._prepare_snapshot(f,f,"1d")
        schedule = pd.DataFrame(dict(market_open=[NOW.replace(hour=9,minute=30,second=0)]*3,
                                     market_close=[NOW.replace(hour=16)]*3),index=pd.to_datetime(SESSION[::-1]))
        cfg = dict(r.DEFAULT,query=1,watchlist=1,enabled=True,telegram=True)
        with patch.object(r,"schedule_for",return_value=schedule), patch.object(sb,"_scan_timeframe_snapshot",return_value=(snapshot,None)) as scan, \
             patch.object(sb,"_symbol_sector",return_value="Technology"),patch.object(sb,"_enrich_scan_flow"),patch.object(sb,"_enrich_scan_metadata"):
            r.run(NOW)
            scan.assert_not_called()
            r.configure(cfg)
            r.job_registry.set_global_pause(False)
            r.run(NOW.replace(hour=8,minute=29))
            scan.assert_not_called()
            r.run(NOW.replace(hour=8,minute=30))
            with r.db() as c:
                day = r.json.loads(c.execute("SELECT body FROM radar_days").fetchone()[0])
            self.assertEqual(len(day["items"]),1,day)
            self.assertEqual(scan.call_count,1)
            r.run(NOW.replace(hour=9,minute=31))
            r.run(NOW.replace(hour=17))
            data = {k:candles() for k in ("ABC","SPY","XLK")}
            validator = MagicMock(return_value={"ABC":tape()})
            with patch.object(r,"live",return_value=data), patch.dict(sys.modules,{"oiapp.services.mrt_live":MagicMock(validate=validator), "oiapp.services.delta_flow_live":MagicMock(recent_net=lambda *a:None)}),patch.object(r,"datetime",wraps=datetime) as dt:
                dt.now.return_value = NOW
                r.run(NOW)
                r.run(NOW+timedelta(seconds=35))
                validator.assert_called_once()
            with r.db() as c:
                states = r.json.loads(c.execute("SELECT body FROM radar_frames").fetchone()[0])
                self.assertEqual(states["ABC"]["state"],"Active",states)
                r.record(c,DAY,NOW+timedelta(minutes=2),states,True)
                self.assertEqual(c.execute("SELECT COUNT(*) FROM alert_outbox").fetchone()[0],1)
                self.assertEqual(c.execute("SELECT COUNT(*) FROM radar_frames").fetchone()[0],2)
                c.execute("UPDATE alert_outbox SET payload_json=?", (r.json.dumps(dict(expires=9999999999)),))
            with patch.object(r.alert_outbox,"_dispatch",return_value=(True,None)) as send:
                for _ in range(2):
                    r.alert_outbox.process_due_alerts()
                send.assert_called_once()

    def test_no_overlap(self):
        with patch.object(r.job_registry,"is_enabled",return_value=True),patch.object(r,"run") as work:
            lock = r._SQLITE_CONNECT(str(r.DB_PATH)+".radar-lock")
            try:
                lock.execute("BEGIN IMMEDIATE")
                r.tick()
                work.assert_not_called()
            finally:
                lock.close()
            r.tick()
            work.assert_called_once()

    def test_opening_and_incomplete(self):
        opening = NOW.replace(hour=9,minute=32)
        idx = pd.date_range("2026-12-18 09:30",periods=3,freq="min",tz=r.ET)
        f = pd.DataFrame(dict(Open=100,Close=101,Low=99,High=102,Volume=100),index=idx)
        self.assertEqual(e.bars(f,opening)[0].Volume.tolist(),[200])
        for stamp in (opening-timedelta(seconds=15), opening+timedelta(minutes=2)):
            with self.assertRaises(ValueError):
                e.bars(f,stamp)
        with self.assertRaises(ValueError):
            e.bars(f.drop(idx[1]),opening)

    def test_oi_gamma(self):
        p = e.signal(ITEM,candles(),0,0,2)
        saved = dict(fetch_ts=SESSION[1],prior_fetch=SESSION[2],put_gamma_wall=99,
                     call_gamma_wall=101,rows=[dict(kind="c",strike=101,oi_change=-100)])
        e.support(p,saved,SESSION[1],DAY,2)
        self.assertEqual((p["target"],p["unwind"]),(101,100))
        for bad in [dict(rows=[]),dict(call_gamma_wall=100.1),dict(put_gamma_wall=101),
                    dict(rows=[dict(kind="p",strike=99,oi_change=-200)])]:
            with self.assertRaises(ValueError):
                e.support(p,dict(saved,**bad),SESSION[1],DAY,2)

    def test_expired_outbox(self):
        with r.db() as c:
            oid = r.alert_outbox.enqueue_in_transaction(c,"expired",r.KEY,dict(expires=0))
        with patch.object(r.alert_outbox,"_dispatch") as dispatch:
            r.alert_outbox.process_due_alerts()
            dispatch.assert_not_called()
        with r.db() as c:
            self.assertEqual(c.execute("SELECT status FROM alert_outbox WHERE id=?",(oid,)).fetchone()[0],"failed")

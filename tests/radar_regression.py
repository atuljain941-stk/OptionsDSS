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
                quotes={key:dict(ask=1.,bid=.98,timestamp=NOW.timestamp(),
                                 day_volume=100,delta=s*.4,greek_time=NOW.timestamp())})


class Radar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert str(r.DB_PATH).startswith(tmp.name)
        with patch.object(unified_scheduler,"register"):
            r.install()
            r.install()
        with r.db() as c:
            c.executescript("""
            CREATE TABLE scanner_definitions(id,query_text,benchmark,name);
            INSERT INTO scanner_definitions VALUES(2,'close > 99','SPY','Above 99'),(3,'close < 10','SPY','Below 10');
            CREATE TABLE watchlist_symbols(symbol,watchlist_id);
            INSERT INTO watchlist_symbols VALUES('ABC',1),('OTHER',2);
            CREATE TABLE options(symbol,expiration,fetch_ts,type,strike,oi,gamma,delta,bid,ask,volume,price,date);
            """)
            c.execute("INSERT INTO scanner_definitions VALUES(1,?,'SPY','Momentum')",
                      (sb.BUILTIN_SCANNER_QUERY_MAP["momentum radar - daily discovery"],))
            for day,oi in zip(SESSION[1:],[6000,5000]):
                for kind,k,v in [('call',101,6000),('put',99,oi),('call',102,5000),('put',98,5000)]:
                    c.execute("INSERT INTO options VALUES('ABC','2026-12-24',?,?,?,?,0.1,?,.98,1,1500,NULL,NULL)",
                              (day+" 16:00",kind,k,v,.4 if kind=="call" else -.4))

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
        cfg = dict(r.DEFAULT,queries=[1,2,3,2],watchlist=1,enabled=True,telegram=True)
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
            self.assertEqual(day["scanner_counts"],{"Momentum":1,"Above 99":1,"Below 10":0})
            self.assertEqual(day["items"][0]["scanners"],["Momentum","Above 99"])
            self.assertEqual(day["items"][0]["liquidity"]["qualified"]["2026-12-24"]["c"],[101,102])
            for threshold,expected in ((999999,0),(20000,1)):
                r.configure(dict(cfg,total_oi=threshold))
                r.run(NOW.replace(hour=9,minute=0))
                with r.db() as c:
                    saved = r.json.loads(c.execute("SELECT body FROM radar_days").fetchone()[0])
                    self.assertEqual(len(saved["items"]),expected)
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

    def test_saved_both_sides_and_no_double_counting(self):
        from oiapp.services.radar_liquidity import assess,DEFAULTS
        rows = [("2026-12-24","2026-12-17T16:00",kind,k,6000,1500,.98,1,d)
                for kind,d,ks in [("call",.4,[101,102]),("put",-.4,[99,98])] for k in ks]
        good,reason = assess(rows+rows,100,DEFAULTS)
        self.assertIsNone(reason)
        self.assertEqual((good["volume"],good["oi"],good["calls"],good["puts"]),(6000,24000,2,2))
        for col,value in [(0,"2026-12-28"),(3,96),(4,499),(5,99),(6,None),(6,.80),(8,-.22),(8,.35)]:
            bad = list(rows[-1])
            bad[col] = value
            self.assertIsNone(assess(rows[:-1]+[bad],100,DEFAULTS)[0],(col,value))
        stale = [(row[0],"2026-12-17T11:00",*row[2:]) for row in rows]
        self.assertIsNone(assess(rows[:3]+stale,100,DEFAULTS)[0])
        self.assertIsNone(assess(rows,100,dict(DEFAULTS,total_volume=6100))[0])
        self.assertIsNone(assess(rows,100,dict(DEFAULTS,total_oi=25000))[0])

    def test_saved_only_before_cap(self):
        matches = [dict(ITEM,symbol="THIN"+str(i),rank=100,close=100) for i in range(26)]
        matches.append(dict(ITEM,rank=1,close=100))
        with r.db() as c:
            picked,rejected = r.liquidity.screen(c,matches,SESSION[1],DAY,r.DEFAULT)
            self.assertEqual([p["symbol"] for p in picked],["ABC"])
            self.assertEqual(sum(rejected.values()),26)
            for cfg in [dict(r.DEFAULT,dte_min=7),dict(r.DEFAULT,dte_max=5)]:
                self.assertFalse(r.liquidity.screen(c,matches,SESSION[1],DAY,cfg)[0])
            self.assertFalse(r.liquidity.screen(c,matches,"2026-12-15",DAY,r.DEFAULT)[0])

    def test_live_liquidity_fail_closed(self):
        for s in (1,-1):
            p = e.signal(ITEM,candles(s),0,0,2)
            for field,value in [("delta",None),("delta",s*.51),("day_volume",49),("day_volume",None),
                                ("bid",.94),("timestamp",NOW.timestamp()-16),("greek_time",NOW.timestamp()-16)]:
                data = tape(s)
                next(iter(data["quotes"].values()))[field] = value
                with self.assertRaisesRegex(ValueError,"No liquid"):
                    e.contract(p,data,[100+s],"2026-12-24",NOW,2)

    def test_thresholds(self):
        self.assertEqual(r.liquidity.policy({"quote_age":"10"})["quote_age"],10)
        for cfg in [dict(delta_min=.6),dict(per_side=1.5),dict(dte_max=1),dict(live_spread="nan")]:
            with self.assertRaises(ValueError):
                r.liquidity.policy(cfg)

    def test_volume_provenance(self):
        from types import SimpleNamespace
        from oiapp.services.delta_flow import session_volume
        event = SimpleNamespace(time=NOW.timestamp()*1000,day_volume=550,size=1)
        self.assertEqual(session_volume(event,NOW),550)
        self.assertIsNone(session_volume(event,NOW+timedelta(days=1)))
        del event.day_volume
        self.assertIsNone(session_volume(event,NOW))

    def test_feed_to_store_and_live_quote(self):
        import asyncio
        from types import SimpleNamespace as Obj
        from oiapp.services.tastytrade_feed import feed
        from oiapp.services.tastytrade_options_backfill import _write_chain_rows
        from oiapp.services import mrt_live
        expiry = datetime.today().date()+timedelta(days=5)
        now = int(datetime.now().timestamp()*1000)
        events = {
            "Quote":Obj(event_symbol="opt",bid_price=.98,ask_price=1,bid_time=now,ask_time=now),
            "Greeks":Obj(event_symbol="opt",delta=.4,gamma=.1,time=now),
            "Trade":Obj(event_symbol="opt",day_volume=1324,size=3,time=now),
            "Summary":Obj(event_symbol="opt",open_interest=700),
        }

        class Stream:
            def __init__(self,session):
                self.sent=set()

            async def __aenter__(self):
                return self

            async def __aexit__(self,*args):
                pass

            async def subscribe(self,*args):
                pass

            async def listen(self,kind):
                yield events[kind]

            async def get_event(self,kind):
                if kind in self.sent or kind not in events:
                    await asyncio.sleep(10)
                self.sent.add(kind)
                return events[kind]

        async def chain(session,symbol):
            return {expiry:[Obj(option_type=Obj(value="C"),strike_price=101,shares_per_contract=100,
                                streamer_symbol="opt")]}
        sdk = {"tastytrade":Obj(DXLinkStreamer=Stream),
               "tastytrade.dxfeed":Obj(TimeAndSale="tape",**{k:k for k in events}),
               "tastytrade.instruments":Obj(get_option_chain=chain)}
        with patch.dict(sys.modules,sdk),patch.object(feed,"_ensure_session",return_value=None), \
             patch.object(feed,"_run_coro",side_effect=lambda coro,**kw:asyncio.run(coro)):
            batch = feed.get_multi_expiry_chain_snapshot("TEST",expiries=[str(expiry)],include_liquidity=True)
            self.assertTrue(batch["ok"],batch)
            rows = batch["by_expiry"][str(expiry)]
            self.assertEqual(_write_chain_rows("TEST",str(expiry),rows),1)
            with r.db() as c:
                row = c.execute("SELECT volume,bid,ask,delta,type FROM options WHERE symbol='TEST'").fetchone()
                self.assertEqual(row,(1324,.98,1,.4,"call"))
            live = asyncio.run(mrt_live.collect(None,[("TEST",str(expiry),[101])],seconds=.05,liquidity=True))
            q = live["TEST"]["quotes"]["call:101.0"]
            self.assertEqual((q["day_volume"],q["delta"],q["bid"],q["ask"]),(1324,.4,.98,1))

    def test_manual_while_paused_and_preview(self):
        import threading
        idx = pd.to_datetime(["2026-12-21","2026-12-22","2026-12-23","2026-12-24"])
        openings = [datetime.combine(d.date(),NOW.time(),r.ET).replace(hour=9,minute=30) for d in idx]
        calendar = pd.DataFrame(dict(market_open=openings,market_close=[d.replace(hour=16) for d in openings]),index=idx)
        stamp = openings[2]+timedelta(minutes=21)
        r.configure(dict(r.DEFAULT,query=1,watchlist=1,enabled=False,telegram=True))
        with r.db() as c:
            cfg = r.settings(c)
            self.assertEqual(cfg["queries"],[1])
            old = c.execute("SELECT COUNT(*) FROM alert_outbox").fetchone()[0]
        done = threading.Event()
        def fake_scan(*args,**kwargs):
            self.assertTrue(kwargs["manual"])
            return dict(scanned=1,errors=0,matches=1,items=[ITEM],liquidity_policy=r.liquidity.policy(cfg))
        original = r.manual_run
        def started(*args):
            try:
                original(*args)
            finally:
                done.set()
        with patch.object(r,"datetime",wraps=datetime) as dt,patch.object(r,"schedule_for",return_value=calendar), \
                patch.object(r,"discover",side_effect=fake_scan),patch.object(r,"manual_run",side_effect=started), \
                patch.object(r,"evaluate",return_value={"ABC":{"state":"Volume"}}) as evaluate:
            dt.now.return_value=stamp
            r.start_manual()
            self.assertTrue(done.wait(5))
            evaluate.assert_called_once()
            with r.db() as c:
                self.assertEqual(r.manual_status(c)["state"],"done")
                self.assertEqual(c.execute("SELECT COUNT(*) FROM radar_frames WHERE day='2026-12-23'").fetchone()[0],1)
                self.assertEqual(old,c.execute("SELECT COUNT(*) FROM alert_outbox").fetchone()[0])
                self.assertFalse(r.settings(c)["enabled"])
            dt.now.return_value=stamp.replace(hour=17)
            original(cfg,dt.now.return_value)
            evaluate.assert_called_once()
            with r.db() as c:
                self.assertEqual(r.manual_status(c)["day"],"2026-12-24")
                self.assertFalse(c.execute("SELECT 1 FROM radar_days WHERE day='2026-12-24'").fetchone())

    def test_recommendations(self):
        for s,action in ((1,"BUY CALL"),(-1,"BUY PUT")):
            p = e.signal(ITEM,candles(s),0,0,2)
            q = e.contract(p,tape(s),[100+s],"2026-12-24",NOW,2)
            states = {"ABC":dict(q,state="Active")}
            result = r.recommendations([dict(ITEM,symbol="XYZ"),ITEM],states,True)
            self.assertEqual([x["action"] for x in result],[action,"WAIT"])
            self.assertEqual(result[0]["trade"]["option"],q["option"])
            stale = r.recommendations([ITEM],states,False)[0]
            self.assertEqual(stale["action"],"WAIT")
            self.assertNotIn("trade",stale)

    def test_reject_bad_scanner_selection(self):
        for ids in ([],[999],[1,999]):
            with self.assertRaises(ValueError):
                r.configure(dict(r.DEFAULT,queries=ids,watchlist=1,enabled=True))

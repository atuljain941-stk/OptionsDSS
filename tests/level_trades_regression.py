"""Run in a fresh process with python -m unittest discover -s tests -p level_trades_regression.py."""
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch, MagicMock
import pandas as pd

tmp=tempfile.TemporaryDirectory()
os.environ["OIAPP_DB_PATH"]=tmp.name+"/levels.db"
from oiapp.services import level_trades as lt, mrt_positioning as mp
from oiapp.scanners import mrt_scanner as scan, signal_notifier as sn

DAYS=["2026-12-16","2026-12-17","2026-12-18"]
EXP="2027-01-15"
ZONE=dict(lo=100.,hi=100.,strength=60,sources=["Week low"],reactions=2)
CFG=lt.rules({})


def candles(sign=1,trend=False):
    idx=pd.bdate_range(end=DAYS[-1],periods=40)
    f=pd.DataFrame(dict(Open=100.1,High=100.25,Low=100.05,Close=100.15,Volume=100.),index=idx)
    f.iloc[-2]=[100.15,100.17,99.97,100.02,100]
    if trend:
        f.iloc[-2]=[99.9,100.05,99.8,99.95,100]
    f.iloc[-1]=[100.05,100.4,100.01,100.35,160]
    if sign<0:
        f[["Close","Open","Low","High"]]=200-f[["Close","Open","High","Low"]].values
    return f


def evidence():
    return dict(pair=DAYS[-2:],same_source=True,windows={"1":dict(
        support=dict(state="build",change=200),opposite=dict(state="unwind",change=-120))})


class TestLevels(unittest.TestCase):
    def test_structure_and_mirroring(self):
        for sign in (1,-1):
            for trend in (True,False):
                frame=candles(sign,trend)
                t=dict(spot=100+.35*sign,atr=1,bias="bullish" if sign==1 else "bearish",
                       ema13=100+sign*3,ema50=100+sign*5)
                p=dict(rows=[],put_gamma_wall=100,call_gamma_wall=100,fetch_ts=DAYS[-1])
                target=dict(ZONE,lo=100+3*sign,hi=100+3*sign)
                with patch.object(lt,"levels",return_value=[ZONE,target]):
                    reason=lt.evaluate(t,frame,frame,p,evidence(),DAYS,CFG,trend)
                    self.assertIsNone(reason,t)
                    self.assertGreater(t["underlying_rr"],2)
                    self.assertEqual(t["level_plan"]["state"],("Breakout" if sign>0 else "Breakdown") if trend else "Failed break")
                    self.assertEqual(t["fresh_oi"]["put" if sign>0 else "call"]["change"],200)
                    frame.iloc[-1,4]=20
                    self.assertIn("volume",lt.evaluate(t,frame,frame,p,evidence(),DAYS,CFG,trend))
                    frame.iloc[-1,4]=160
                    target.update(lo=100+.6*sign,hi=100+.6*sign)
                    self.assertIn("room",lt.evaluate(t,frame,frame,p,evidence(),DAYS,CFG,trend))

    def test_no_lookahead(self):
        f=candles()
        levels=lt.levels(f,1,DAYS[-1])
        self.assertTrue(levels)
        f.iloc[-1,1]=300
        self.assertEqual(levels,lt.levels(f,1,DAYS[-1]))

    def test_oi_veto(self):
        for a,b in [("stable","stable"),("unwind","stable"),("build","build"),("mixed","unwind")]:
            ev=evidence()
            ev["windows"]["1"]["support"]["state"]=a
            ev["windows"]["1"]["opposite"]["state"]=b
            self.assertFalse(lt.positioning_check(ev,"bullish",DAYS)["confirmed"])
        for ev in [dict(evidence(),pair=DAYS[::2]),dict(evidence(),same_source=False),dict(evidence(),windows={})]:
            self.assertFalse(lt.positioning_check(ev,"bullish",DAYS)["confirmed"])

    def test_matching(self):
        c=sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.execute("CREATE TABLE options(symbol,expiration,date,fetch_ts,type,strike,oi,gamma,delta,data_source)")
        for i,d in enumerate(DAYS):
            for side,n in (("p",1000+i*200),("c",2000-i*300)):
                c.execute("INSERT INTO options VALUES('SPY',?,?,?,?,100,?,.1,.4,'feed')",(EXP,d,d,side,n))
        def read():
            return mp.evidence(c,"SPY",EXP,100,"bullish",[ZONE],1)
        self.assertTrue(lt.positioning_check(read(),"bullish",DAYS)["confirmed"])
        c.execute("UPDATE options SET data_source='other' WHERE date=?",(DAYS[-1],))
        self.assertFalse(lt.positioning_check(read(),"bullish",DAYS)["confirmed"])

    def test_schedule_utc_and_et(self):
        source=dict(kind="mrt_scanner",query_text='{"level_schedule":true}',schedule_kind="time",
                    schedule_times=["10:35","14:35"],last_run_at="2026-12-18 15:36:00")
        calendar=pd.DataFrame({"x":[1,2,3]},index=pd.to_datetime(DAYS))
        with patch("oiapp.services.mrt_bars.schedule_for",return_value=calendar):
            self.assertFalse(sn._source_due(source,datetime(2026,12,18,16,tzinfo=timezone.utc)))
            self.assertTrue(sn._source_due(source,datetime(2026,12,18,20,tzinfo=timezone.utc)))
            self.assertFalse(sn._source_due(source,datetime(2026,12,19,20,tzinfo=timezone.utc)))

    def test_modes(self):
        from oiapp.services import momentum_engine
        c=sqlite3.connect(os.environ["OIAPP_DB_PATH"])
        c.executescript("""
        CREATE TABLE watchlist_symbols(watchlist_id INTEGER,symbol TEXT);
        INSERT INTO watchlist_symbols VALUES(1,'SPY');
        CREATE TABLE options(symbol,expiration,date,fetch_ts,type,strike,oi);
        INSERT INTO options VALUES('SPY','2027-01-15','2026-12-18','2026-12-18','call',100,9000);
        """)
        c.close()
        f=candles().reindex(pd.bdate_range(end=DAYS[-1],periods=600)).bfill()
        common=dict(bias="bullish",spot=100.3,ema13=100,ema50=99,rsidiff90=21,stretch=1,ema_gap=1,atr=1)
        for mode,count in [("mrt",1),("momentum",1),("both",2)]:
            req=MagicMock()
            req.get_json.return_value=dict(watchlist=1,mode=mode,tf="4h",entry_tf="1h")
            with patch.object(scan.scan_prices,"prepare",return_value=["SPY"]),patch.object(scan.scan_prices,"quote",return_value={"price":100.3}),patch.object(scan,"request",req),patch.object(scan,"jsonify",side_effect=lambda **x:x), \
                 patch.object(scan,"datetime") as dt,patch.object(lt,"session_days",return_value=DAYS), \
                 patch.object(scan,"history",return_value=f) as hist,patch.object(scan,"analyze"), \
                 patch.object(scan,"near_zones",return_value=[ZONE]),patch.object(scan,"technical",return_value=dict(common,stretch_evidence={"rsi":"bullish"})), \
                 patch.object(momentum_engine,"detect",return_value=dict(common,level=100,setup="trend")):
                dt.now.return_value=datetime(2026,12,18,12)
                result=scan.scan()
                self.assertEqual(len(result["results"]),count,result)
                self.assertEqual(hist.call_args_list[0].args,("SPY","4h"))
                self.assertEqual(result["scanned"],1)

    def test_technical_cache(self):
        from oiapp.services import mrt_engine, momentum_engine, technical_access
        from oiapp.scanners import scanner_builder as sb
        idx=pd.date_range(end="2026-12-18 10:00",periods=600,freq="4h",tz=lt.ET)
        prices=pd.Series([100+i*.03+(-1)**i*.1 for i in range(600)],index=idx)
        frame=pd.DataFrame(dict(Open=prices-.1,Close=prices,High=prices+.2,Low=prices-.2,Volume=100))
        technical_access._cache.clear()
        with patch.object(sb,"_prepare_snapshot",wraps=sb._prepare_snapshot) as snapshot:
            reversal=mrt_engine.technical(frame,"4h",gap=.1,filters=["gap"])
            trend=momentum_engine.detect(frame,dict(tf="4h",setups=["trend"],trend_indicators=["gap"],gap=.1))
            self.assertEqual(reversal["bias"],"bearish")
            self.assertEqual(trend["bias"],"bullish")
            self.assertEqual(snapshot.call_count,1)

    def test_notifier_preview_and_delivery(self):
        from oiapp.services import telegram_alerts
        import flask
        row=dict(symbol="SPY",expiry=EXP,bias="bullish",trade_class="momentum",entry_confirmed=True,
                 setup_tf="4h",entry_tf="1h",confluence=dict(qualified=True,score=85),
                 fresh_oi=lt.positioning_check(evidence(),"bullish",DAYS),entry=100.3,stop=99.8,
                 tp1=102,underlying_rr=3.4,level_plan=dict(zone=ZONE,state="Breakout"),
                 trades=[dict(short=99,long=98,strategy="bull put",pop=.67,credit=.5,rr=1,max_loss=50)])
        app=MagicMock()
        response=app.make_response.return_value
        response.status_code=200
        response.get_json.return_value=dict(results=[row],scanned=1)
        src=dict(id=9,kind="mrt_scanner",watchlist_id=1,query_text='{"mode":"both","tf":"4h"}')
        with patch.object(flask,"current_app",app),patch.object(scan,"scan"), \
             patch.object(telegram_alerts,"telegram_configured",return_value=True), \
             patch.object(telegram_alerts,"send_telegram_message",return_value={"ok":True}) as send, \
             patch.object(sn,"_log_alert"),patch.object(sn,"_mark_source_run"),patch.object(sn,"_conn") as conn:
            conn.return_value.execute.return_value.fetchone.return_value=None
            result=sn.run_source(src)
            self.assertTrue(result["preview"],result)
            send.assert_not_called()
            result=sn.run_source(src,scheduled=True)
            self.assertEqual(result["sent"],1,result)
            self.assertIn("Momentum SPY bullish 4h/1h",send.call_args.args[0])
            self.assertIn("Put OI +200",send.call_args.args[0])
            conn.return_value.execute.return_value.fetchone.return_value=(1,)
            sn.run_source(src,scheduled=True)
            send.assert_called_once()

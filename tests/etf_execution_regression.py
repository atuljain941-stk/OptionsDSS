"""Run independently with python -m unittest discover -s tests -p etf_execution_regression.py."""
from datetime import timedelta
from unittest.mock import patch,MagicMock
import unittest
import sys
import pandas as pd
from radar_regression import r, tmp, NOW, SESSION, ITEM, candles, tape, unified_scheduler
from oiapp.services import etf_execution as etf


def item(sym="SPY"):
    return dict(ITEM,symbol=sym,sources={"1d high":99.96,"20d high":102.,"20d low":98.})


class Execution(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert str(r.DB_PATH).startswith(tmp.name)
        with patch.object(unified_scheduler,"register"):
            r.install()
        r.job_registry.set_global_pause(False)

    def test_both_sides_and_late_entry(self):
        for direction in (1,-1):
            i=item()
            if direction<0:
                i["sources"]["1d low"]=100.04
                del i["sources"]["1d high"]
            row,plan=etf.assess(i,candles(direction),0,2)
            self.assertEqual(plan["sign"],direction)
            self.assertEqual(row["setup"],"Breakout continuation")
            i["sources"]["barrier"]=100+.1*direction
            row,plan=etf.assess(i,candles(direction),0,2)
            self.assertIsNone(plan)
            self.assertNotEqual(row["state"],"Entry")

    def test_preparation_and_cancel(self):
        for state in ("Watch","Armed"):
            example=dict(symbol="SPY",state=state,anchor=99,sign=-1,setup="Rejection",trigger=98,invalid=101,reason="Near high")
            self.assertIn("no entry",etf.notice(example,{})[1])
        self.assertEqual(etf.notice(dict(symbol="SPY",state="Wait",reason="Failed"),example)[0],"Cancel")

    def test_tracking(self):
        track=etf.tracking(dict(spot=100,stop=99,first=101,target=102,sign=1,option="Call"),NOW)
        bars=pd.DataFrame({"High":[103,101.25,102.5],"Low":[96,100,100]},index=pd.date_range(NOW.replace(second=0),periods=3,freq="2min"))
        first=etf.follow(dict(tracking=track),bars.iloc[:2])
        self.assertTrue(first["t1"])
        self.assertFalse(first.get("done"))
        self.assertEqual(etf.follow(dict(tracking=first),bars)["status"],"T2 touched")
        bars.iloc[1,1]=98
        self.assertIn("unknown",etf.follow(dict(tracking=track),bars)["status"])
        bars.iloc[1,0]=100.5
        self.assertEqual(etf.follow(dict(tracking=track),bars)["status"],"Invalidation touched")

    def test_shared_batch(self):
        r._BAR_CACHE.clear()
        with patch.object(r,"_live_batch",side_effect=lambda names,now:{s:1 for s in names}) as get:
            r.live({"SPY"},NOW)
            r.live(set(etf.SYMBOLS),NOW)
            self.assertEqual(get.call_args.args[0],{"QQQ","IWM"})
            r.live(set(etf.SYMBOLS),NOW)
            self.assertEqual(get.call_count,2)
        r._BAR_CACHE.clear()

    def test_evaluation_and_live_gates(self):
        flow,live=MagicMock(),MagicMock()
        flow.recent_net.return_value=100
        live.validate.return_value={s:tape() for s in etf.SYMBOLS}
        cfg=dict(r.DEFAULT)
        p=dict(fetch_ts=SESSION[1],prior_fetch=SESSION[2],put_gamma_wall=99,call_gamma_wall=102,
               rows=[dict(kind="c",strike=101,oi_change=-100,oi=2000)])
        eligible={"2026-12-24":{"c":[101],"p":[99]}}
        with patch.dict(sys.modules,{"oiapp.services.delta_flow_live":flow,"oiapp.services.mrt_live":live}), \
             patch.object(etf,"context",side_effect=lambda s,d:item(s)),patch.object(r,"live",return_value={s:candles() for s in etf.SYMBOLS}), \
             patch.object(r.liquidity,"screen",return_value=([dict(liquidity={"qualified":eligible})],{})),patch.object(r,"positioning",return_value=p), \
             patch.object(etf,"datetime",wraps=type(NOW)) as clock:
            clock.now.return_value=NOW
            run=lambda:etf.evaluate(NOW,SESSION,NOW+timedelta(hours=5),cfg,{})
            rows=run()
            self.assertEqual([r["state"] for r in rows.values()],["Entry"]*3,str(rows)[:350])
            self.assertEqual(live.validate.call_count,1)
            self.assertEqual(rows["SPY"]["expires"],NOW.timestamp()+30)
            flow.recent_net.return_value=-100
            self.assertEqual(run()["QQQ"]["state"],"Wait")
            self.assertEqual(live.validate.call_count,1)
            flow.recent_net.return_value=None
            clock.now.return_value=NOW+timedelta(seconds=65)
            self.assertEqual(run()["SPY"]["reason"],"Late confirmation")
            p["prior_fetch"]=None
            self.assertEqual(run()["SPY"]["state"],"Wait")
            self.assertEqual(live.validate.call_count,2)

    def test_storage_expiry_and_dedup(self):
        etf.configure(dict(enabled=True,telegram=True))
        row=dict(state="Watch",reason="Approach",anchor=100,expires=NOW.timestamp()+90)
        with r.db() as c:
            cfg=etf.preferences(c)
            with patch.object(etf.alert_outbox,"datetime",wraps=type(NOW)) as clock:
                clock.now.return_value=NOW
                for n in (0,0,2):
                    etf.record(c,NOW+timedelta(minutes=n),{"SPY":row},cfg)
        self.assertEqual(len(etf.view(NOW)["alerts"]),1)
        self.assertEqual(etf.view(NOW+timedelta(minutes=3))["rows"][0]["state"],"Waiting")
        with patch.object(etf.alert_outbox,"datetime",wraps=type(NOW)) as dt,patch.object(etf.alert_outbox,"_dispatch") as send:
            dt.now.return_value=NOW+timedelta(minutes=3)
            etf.alert_outbox.process_due_alerts(source=etf.KEY)
            send.assert_not_called()
        self.assertEqual(etf.view(NOW)["alerts"][0]["status"],"failed")
        etf.configure(dict(enabled=False,telegram=False))
        with patch.object(r,"live") as live:
            etf.tick()
            live.assert_not_called()

    def test_tick_once_and_retry(self):
        etf.configure(dict(enabled=True,telegram=False))
        now=NOW+timedelta(hours=1)
        cal=pd.DataFrame({"market_close":[now.replace(hour=16)]*3},index=pd.to_datetime(SESSION[::-1]))
        with patch.object(etf,"datetime",wraps=type(NOW)) as clock,patch.object(etf,"schedule_for",return_value=cal), \
             patch.object(r,"live",side_effect=[{},dict.fromkeys(etf.SYMBOLS)]),patch.object(etf,"evaluate",return_value={}) as check:
            clock.now.return_value=now
            etf.tick()
            check.assert_not_called()
            etf.tick()
            etf.tick()
            check.assert_called_once()
        etf.configure(dict(enabled=False,telegram=False))

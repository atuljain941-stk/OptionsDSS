"""Run independently via unittest discovery with this filename."""
import json
import unittest
from datetime import timedelta
from unittest.mock import patch
from types import SimpleNamespace
import pandas as pd
from radar_regression import tmp, r, NOW, SESSION, unified_scheduler
from oiapp.services import etf_execution as etf, etf_pullback as pb


def frame(idx,price=99):
    return pd.DataFrame(dict(Open=float(price),High=price+.1,Low=price-.1,Close=float(price),Volume=100.),index=idx)


def inputs():
    dates=pd.bdate_range(end=SESSION[0],periods=18)
    opens=dates.tz_localize(pb.ET)+pd.Timedelta(hours=9,minutes=30)
    cal=pd.DataFrame(dict(market_open=opens.tz_convert("UTC"),market_close=opens.tz_convert("UTC")+pd.Timedelta(minutes=390)),index=dates)
    q=pd.concat([frame(pd.date_range(t,periods=26,freq="15min")) for t in opens[:-1]])
    q.iloc[-3]=[101.,102.,100.,101.25,100]
    q.iloc[-6]=[98.,98.2,97.,97.75,100]
    pre=frame(pd.date_range(opens[-1]-pd.Timedelta(minutes=330),periods=22,freq="15min"),99.5)
    pre.iloc[-1]=[99.5,100,99.,99.9,100]
    seed=pb.seed(pd.concat([q,pre]),*SESSION[:2],cal)
    b=frame(pd.date_range(opens[-1],periods=12,freq="2min"),100.1)
    b.iloc[3]=[99.7,99.95,99.62,99.9,200]
    b.iloc[6]=[100.12,100.2,100.07,100.18,200]
    b.iloc[7]=[100.18,100.23,100.13,100.19,200]
    b.iloc[8]=[100.19,100.2,100.08,100.12,60]
    b.iloc[9]=[100.12,100.15,100.03,100.08,60]
    b.iloc[10]=[100.08,100.16,100.05,100.14,55]
    b.iloc[11]=[100.14,100.32,100.11,100.3,450]
    opening=frame([opens[-1]],100.1)
    opening.iloc[0]=[99.7,100.23,99.62,100.18,1500]
    warm=frame(pd.date_range(opens[-2],periods=195,freq="2min"),100.1)
    return pd.concat([warm,b]),opening,seed,cal


ITEM=dict(symbol="SPY",atr=2,levels=[97.,102.,104.],daily=1,weekly=1,
          sources={"1d high":102.,"1d low":97.})


def tr(s=1):
    return dict(sign=s,spot=100,stop=100-s,first=100+s,target=100+2*s,
                levels=[100+s*2,100+s*4],status="Original")


def candle(**kw):
    return SimpleNamespace(**dict(dict(High=102.5,Low=101.3,Open=101.5,Close=102.3,ema13=101,
                                      slow=100,rv=2,floor=100.5,ceiling=103),**kw))


class Pullbacks(unittest.TestCase):
    def test_zones_and_early_gate(self):
        b,q,base,cal=inputs()
        self.assertEqual(base[0],dict(pdh=[101.25,102],pdl=[97.,97.75],pmh=100,pml=99))
        frames=pb.features(b,q,base)
        self.assertEqual(pb.assess(ITEM,(frames[0].head(202),*frames[1:]),0,2)[0]["state"],"Wait")
        row,plan=pb.assess(ITEM,frames,0,2)
        self.assertIsNotNone(plan,row)
        self.assertEqual(plan["target"],101.25)
        self.assertEqual(plan["sign"],1)
        json.dumps([plan,row],allow_nan=False)
        b.iloc[-1]=[100.1,100.15,100.04,100.11,80]
        row,plan=pb.assess(ITEM,pb.features(b,q,base),0,2)
        self.assertEqual(row["state"],"Armed")
        self.assertIsNone(plan)

    def test_mirrored_retest(self):
        b,q,(zones,hist),cal=inputs()
        for f in (b,q,hist):
            f[["Open","High","Low","Close"]]=200-f[["Open","Low","High","Close"]].values
        zones=dict(pmh=101,pml=100,pdh=[102.25,103],pdl=[98,98.75])
        row,plan=pb.assess(ITEM,pb.features(b,q,(zones,hist)),0,2)
        self.assertEqual(plan["sign"],-1)
        self.assertEqual(plan["target"],98.75)

    def test_filters(self):
        b,q,base,_=inputs()
        frames=pb.features(b,q,base)
        self.assertIsNone(pb.assess(ITEM,frames,-.1,2)[1])
        self.assertIsNone(pb.assess(dict(ITEM,levels=[100.35]),frames,0,2)[1])
        b.iloc[-1,4]=5
        self.assertIsNone(pb.assess(ITEM,pb.features(b,q,base),0,2)[1])
        b.iloc[-3,4]=1000
        self.assertIn("contraction",pb.assess(ITEM,pb.features(b,q,base),0,2)[0]["reason"])

    def test_flag_and_failure(self):
        b,q,(z,hist),_=inputs()
        z["pmh"]=99.8
        b.iloc[-9,2]=99.55
        row,plan=pb.assess(ITEM,pb.features(b,q,(z,hist)),0,2)
        self.assertEqual(row["setup"],"Bull flag",row)
        self.assertTrue(plan)
        b,q,(z,hist),_=inputs()
        z.update(pml=100,pmh=103,pdh=[105,106])
        q.index=q.index+pd.Timedelta(minutes=15)
        early=frame(q.index-pd.Timedelta(minutes=15),99.8)
        q=pd.concat([early,q])
        warm,b=b.iloc[:-12],b.iloc[-12:].copy()
        b.index+=pd.Timedelta(minutes=16)
        b=pd.concat([warm,frame(pd.date_range(early.index[0],periods=8,freq="2min"),99.8),b])
        row,plan=pb.assess(ITEM,pb.features(b,q,(z,hist)),0,2)
        self.assertEqual(row["setup"],"Failed PM break",row)
        self.assertTrue(plan)

    def test_runner(self):
        long=tr()
        pb.manage(long,candle(Close=101.8,rv=.5))
        self.assertIn("Hold",long["status"])
        pb.manage(long,candle())
        self.assertEqual(long["target"],104)
        self.assertEqual(long["trail"],100.5)
        pb.manage(long,candle(Low=100.4))
        self.assertTrue(long["done"])
        self.assertEqual(long["exit"],100.5)
        short=tr(-1)
        pb.manage(short,candle(High=98.6,Low=97.5,Close=97.7,ema13=99,slow=100,ceiling=99.5))
        self.assertEqual(short["target"],96)
        self.assertEqual(short["trail"],99.5)

    def test_warning_and_invalidation(self):
        t=tr()
        pb.manage(t,candle(High=100.8,Low=99.7,Close=100.4,ema13=100.5))
        self.assertTrue(t["caution"])
        self.assertFalse(t.get("done"))
        pb.manage(t,candle(High=100.7,Low=99.3,Close=99.4,ema13=100.5,floor=99.6))
        self.assertTrue(t["done"])
        self.assertIn("reclaim",t["status"])
        t=tr()
        pb.manage(t,candle(High=103,Low=98))
        self.assertTrue(t["ambiguous"])

    def test_replay_and_no_future_leak(self):
        b,q,base,cal=inputs()
        start=b.index[-12]
        warm=frame(pd.date_range(start-pd.Timedelta(days=1),periods=195,freq="2min"),100.1)
        tail=frame(pd.date_range(start+pd.Timedelta(minutes=24),periods=183,freq="2min"),100.35)
        tail.iloc[1]=[100.4,101.5,100.4,101.4,300]
        tail.iloc[2]=[101.4,102.3,101.35,102.2,500]
        bars=pd.concat([b,tail])
        hours=frame([warm.index[0]])
        data=bars,q,hours,0
        result=pb.compare(ITEM,data,bars,base,2,SESSION[0],cal.iloc[-1])
        json.dumps(result,allow_nan=False)
        self.assertEqual(result["summary"][1]["trades"],1,result["events"][:3])
        self.assertEqual(result["summary"][2]["trades"],1)
        self.assertEqual(result["summary"][1]["wins"],1)
        self.assertTrue(any("Continuation" in x["status"] for x in result["events"]))
        self.assertEqual([x["time"] for x in result["events"] if x.get("entry") and x["mode"]!="Classic"],["09:54"]*2)
        with self.assertRaises(ValueError):
            pb.compare(ITEM,data,bars.iloc[:-1],base,2,SESSION[0],cal.iloc[-1])

    def test_mode_persistence(self):
        assert str(r.DB_PATH).startswith(tmp.name)
        with patch.object(unified_scheduler,"register"):
            r.install()
        etf.configure(dict(enabled=False,telegram=False,mode="pullback"))
        self.assertEqual(etf.view(NOW)["mode"],"pullback")
        with self.assertRaises(ValueError):
            etf.configure(dict(enabled=True,telegram=True,mode="other"))

    def test_stages_through_live_contract(self):
        import sys
        from unittest.mock import MagicMock
        from radar_regression import tape
        bars,q,base,cal=inputs()
        data={}
        flow,live=MagicMock(),MagicMock()
        flow.recent_net.return_value=100
        stamp=NOW.replace(hour=9,minute=54)
        quote=tape()
        quote["spot"]=100.3
        quote["quotes"]["call:101.0"].update(timestamp=stamp.timestamp(),greek_time=stamp.timestamp())
        live.validate.return_value={"SPY":quote}
        oi=dict(fetch_ts=SESSION[1],prior_fetch=SESSION[2],put_gamma_wall=99,call_gamma_wall=102,
                rows=[dict(kind="c",strike=101,oi_change=-100,oi=2000)])
        pool={"2026-12-24":{"c":[101],"p":[99]}}
        with patch.dict(sys.modules,{"oiapp.services.delta_flow_live":flow,"oiapp.services.mrt_live":live}), \
             patch.object(r,"live",return_value=data),patch.object(etf,"context",return_value=ITEM), \
             patch.object(pb,"seeds",return_value={"SPY":base}),patch.object(r,"positioning",return_value=oi), \
             patch.object(r.liquidity,"screen",return_value=([dict(liquidity=dict(qualified=pool))],{})), \
             patch.object(etf,"datetime",wraps=type(NOW)) as clock:
            prior={}
            for n,stage in [(8,"Watch"),(11,"Armed"),(12,"Entry")]:
                now=stamp-timedelta(minutes=2*(12-n))
                clock.now.return_value=now
                data["SPY"]=(bars.head(n+195),q,None,0)
                rows=etf.evaluate(now,SESSION,cal.iloc[-1].market_close,dict(r.DEFAULT,mode="pullback"),prior)
                self.assertEqual(rows["SPY"]["state"],stage,str(rows)[:400])
                token,message=etf.notice(rows["SPY"],prior.get("SPY",{}))
                self.assertEqual(token,stage if n==12 else None)
                if n<12:
                    live.validate.assert_not_called()
                    self.assertIsNone(message)
                prior=rows
            json.dumps(rows,allow_nan=False)
            self.assertEqual(live.validate.call_count,1)
            extra=frame(pd.date_range(bars.index[-1]+timedelta(minutes=2),periods=2,freq="2min"),100.4)
            extra.iloc[-1]=[100.5,101.6,100.42,101.5,500]
            data["SPY"]=(pd.concat([bars,extra]),q,None,0)
            rows=etf.evaluate(stamp+timedelta(minutes=4),SESSION,cal.iloc[-1].market_close,dict(r.DEFAULT,mode="pullback"),prior)
            self.assertEqual(rows["SPY"]["tracking"]["target"],102)
            self.assertEqual(etf.notice(rows["SPY"],prior["SPY"]),(None,None))
            self.assertEqual(live.validate.call_count,1)

    def test_replay_download_path(self):
        from unittest.mock import MagicMock
        b,q,base,cal=inputs()
        minutes=pd.concat([frame(pd.date_range(t,periods=390,freq="min"),100) for t in cal.market_open.iloc[-2:]])
        pre=frame(pd.date_range(b.index[-12]-pd.Timedelta(minutes=330),periods=22,freq="15min"),99.5)
        batch=MagicMock()
        batch.download.side_effect=[{"SPY":minutes},{"SPY":pd.concat([base[1],pre])}]
        with patch.object(pb,"yf",batch),patch.object(pb,"schedule_for",return_value=cal), \
             patch.object(etf,"context",return_value=ITEM),patch.object(r,"settings",return_value=r.DEFAULT), \
             patch.object(r.alert_outbox,"enqueue_in_transaction") as notify:
            result=pb.replay("SPY",SESSION[0],NOW.replace(hour=17))
            self.assertEqual(len(result["summary"]),3)
            self.assertEqual(batch.download.call_count,2)
            notify.assert_not_called()
            with self.assertRaises(ValueError):
                pb.replay("SPY",SESSION[0],NOW)

    def test_missing_premarket_and_history_cache(self):
        from unittest.mock import MagicMock
        b,q,base,cal=inputs()
        start=b.index[-12]
        pm=frame(pd.date_range(start-pd.Timedelta(minutes=330),periods=22,freq="15min"),99.5)
        with self.assertRaisesRegex(ValueError,"Premarket"):
            pb.seed(pd.concat([base[1],pm.iloc[1:]]),*SESSION[:2],cal)
        feed=MagicMock()
        feed.download.return_value={s:pd.concat([base[1],pm]) for s in etf.SYMBOLS}
        with patch.object(pb,"yf",feed),patch.object(pb,"schedule_for",return_value=cal),patch.object(pb,"_seed",{}):
            for _ in range(2):
                self.assertEqual(len(pb.seeds(etf.SYMBOLS,*SESSION[:2])),3)
            self.assertEqual(feed.download.call_count,1)

    def test_no_stop_on_wick_and_reclaim(self):
        t=tr()
        pb.manage(t,candle(High=100.9,Low=99.5,Close=100.75,ema13=100.5))
        self.assertFalse(t.get("caution"))
        pb.manage(t,candle(High=100.8,Low=99.5,Close=100.4,ema13=100.5))
        pb.manage(t,candle(High=100.9,Low=100,Close=100.8,ema13=100.5))
        self.assertIn("reclaimed",t["status"])
        self.assertFalse(t.get("done"))

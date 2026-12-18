"""Isolated execution tests with synthetic DXLink events and no broker access."""
import asyncio
import sys
import unittest
from datetime import timedelta
from types import SimpleNamespace as Obj
from unittest.mock import patch,MagicMock,AsyncMock
import pandas as pd

from radar_regression import NOW,SESSION,r,tmp,unified_scheduler,candles,tape
from oiapp.services import etf_execution as etf, execution_futures as futures


def instrument(root,active=True):
    return Obj(symbol=root+"H7",product_code=root[1:],streamer_symbol=root+"H27:XCME",
               tick_size=futures.ROOTS[root][1],active=True,active_month=active,
               is_tradeable=True,is_closing_only=False,stops_trading_at=NOW+timedelta(days=80))


class Futures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert str(r.DB_PATH).startswith(tmp.name)
        with patch.object(unified_scheduler,"register"):
            r.install()
        r.job_registry.set_global_pause(False)

    def test_symbols(self):
        self.assertEqual(etf.view(NOW)["symbols"],list(etf.SYMBOLS))
        cfg=dict(enabled=True,telegram=False,symbols=[" nq=f ","aapl","/m2k"])
        etf.configure(cfg)
        self.assertEqual([i["symbol"] for i in etf.view(NOW)["rows"]],["/NQ","AAPL","/M2K"])
        self.assertEqual(etf.universe(["/NQ","AAPL","/M2K"]),{"SPY","QQQ","IWM","AAPL"})
        for bad in [[],["/ES","es=f"],["a","b","c","d"],["/BAD"],["<script>"],"SPY"]:
            with self.assertRaises(ValueError):
                etf.configure(dict(cfg,symbols=bad))
        self.assertEqual(etf.view(NOW)["symbols"][0],"/NQ")
        etf.configure(dict(cfg,symbols=list(etf.SYMBOLS)))

    def test_contracts(self):
        for root in futures.ROOTS:
            expired=instrument(root)
            expired.stops_trading_at=NOW
            self.assertFalse(futures.contracts([expired,instrument(root,False)],[root],NOW))
            self.assertEqual(futures.contracts([instrument(root)],[root],NOW)[root][0],root+"H7")

    def test_snapshot(self):
        async def run():
            streamer=AsyncMock()
            def event(sym,price):
                return Obj(event_symbol=sym,time=round(NOW.timestamp()*1000),snapshot_end=True,
                           open=price,low=price,close=price,high=price,volume=30)
            streamer.get_event.side_effect=[event('X{=5m}',9),event('XY{=1m}',8),event('X{=m}',3),event('Y{=1m}',4)]
            result=await futures.snapshot(streamer,{'/ES':'X','/NQ':'Y'},'1m',NOW-timedelta(minutes=2))
            self.assertEqual(result['/ES'].Close.iloc[0],3)
            self.assertEqual(result['/NQ'].Close.iloc[0],4)
            self.assertEqual(streamer.subscribe_candle.await_count,1)
            self.assertEqual(streamer.unsubscribe_candle.await_count,2)
        with patch.dict(sys.modules,{"tastytrade.dxfeed":MagicMock()}):
            asyncio.run(run())

    def test_warm(self):
        async def run():
            instruments=MagicMock()
            instruments.Future.get=AsyncMock(return_value=[instrument('/ES'),instrument('/NQ')])
            idx=pd.date_range(NOW.replace(second=0),periods=2,freq="min")
            async def pull(streamer,names,interval,start):
                return {s:pd.DataFrame(dict(Open=1.,High=2.,Low=1.,Close=2.,Volume=10.),index=idx) for s in names}
            cache={}
            with patch.dict(sys.modules,{"tastytrade.instruments":instruments}),patch.object(futures,'snapshot',side_effect=pull) as read,patch.object(futures.feed,'_ensure_streamer_async',new=AsyncMock()):
                for _ in range(2):
                    result=await futures.collect(None,['/ES','/NQ'],NOW,cache,False)
                self.assertEqual(instruments.Future.get.await_count,1)
                self.assertEqual([x.args[2] for x in read.call_args_list],['1d','15m','1m','1m'])
                self.assertEqual(len(result['/ES']['1m']),2)
        asyncio.run(run())

    def test_execution(self):
        cfg=dict(r.DEFAULT,symbols=['/ES'])
        plan=dict(symbol='/ES',setup='Continuation',sign=1,entry=5000.,stop=4980.12,target=5100.,
                  bar=(NOW.replace(second=0)-timedelta(minutes=2)).isoformat(),level=4990)
        pos=dict(fetch_ts=SESSION[1],prior_fetch=SESSION[2],put_gamma_wall=99,call_gamma_wall=102,
                 rows=[dict(kind="c",strike=101,oi_change=-100,oi=2000)])
        eligible={"2026-12-24":{"c":[101],"p":[99]}}
        flow,live=MagicMock(),MagicMock()
        live.validate.return_value={"SPY":tape()}
        flow.recent_net.return_value=100
        spy=candles()
        spy[0].iloc[-1,spy[0].columns.get_loc("Close")]=100.
        idx=pd.date_range(NOW.replace(hour=9,minute=30,second=0),periods=30,freq="min")
        f=pd.DataFrame(dict(Open=5000.,High=5001.,Low=4999.,Close=5000.,Volume=10.),index=idx)
        snapshots={'/ES':{'contract':'/ESH7','1m':f}}
        with patch.dict(sys.modules,{"oiapp.services.delta_flow_live":flow,"oiapp.services.mrt_live":live}),patch.object(etf,'assess',return_value=(dict(sign=1),plan)),patch.object(etf,'context',return_value=dict(symbol='/ES')),patch.object(r,'live',side_effect=lambda *args:dict(SPY=spy)) as bars,patch.object(futures,'load',return_value=snapshots),patch.object(r.liquidity,'screen',return_value=([dict(liquidity=dict(qualified=eligible))],{})),patch.object(r,'positioning',return_value=pos),patch.object(etf,'datetime',wraps=type(NOW)) as clock:
            clock.now.return_value=NOW
            run=lambda:etf.evaluate(NOW,SESSION,NOW+timedelta(hours=4),cfg,{})['/ES']
            row=run()
            self.assertEqual(row['state'],'Entry',row)
            self.assertEqual(row['trade']['stop'],4980.)
            self.assertEqual(row['trade']['spot'],5000.)
            self.assertEqual(bars.call_args.args[0],{'SPY'})
            msg=etf.notice(dict(row,symbol='/ES'),{})[1]
            self.assertIn('/ESH7',msg)
            self.assertIn('SPY proxy',msg)
            self.assertNotIn('ask',msg)
            snapshots['/ES']['1m']=f.head(20)
            self.assertEqual(run()['state'],'Wait')
            self.assertEqual(live.validate.call_count,1)

    def test_replay(self):
        from etf_pullback_regression import inputs,frame
        pb=etf.pullback
        b,q,base,cal=inputs()
        minutes=pd.concat([frame(pd.date_range(t,periods=390,freq="min"),100) for t in cal.market_open.iloc[-2:]])
        pre=frame(pd.date_range(b.index[-12]-pd.Timedelta(minutes=330),periods=22,freq="15min"),99.5)
        daily=frame(pd.bdate_range(end=SESSION[0],periods=110),100)
        daily.iloc[-1,1]=900
        snap={'contract':'/ESH7','1m':minutes,'15m':pd.concat([base[1],pre]),'1d':daily}
        etf.configure(dict(enabled=False,telegram=False,symbols=['/ES']))
        self.addCleanup(etf.configure,dict(enabled=False,telegram=False,symbols=list(etf.SYMBOLS)))
        with patch.object(pb,'yf') as yahoo,patch.object(pb,'schedule_for',return_value=cal),patch.object(futures,'load',return_value={'/ES':snap}),patch.object(r.alert_outbox,'enqueue_in_transaction') as notify:
            yahoo.download.return_value={'SPY':minutes}
            self.assertLess(etf.context('/ES',SESSION[1],daily=daily)['sources']['1d high'],110)
            result=pb.replay('/ES',SESSION[0],NOW.replace(hour=17))
            self.assertEqual(result['contract'],'/ESH7')
            self.assertEqual(len(result['summary']),3)
            self.assertEqual(yahoo.download.call_args.args[0],['SPY'])
            notify.assert_not_called()

    def test_concurrent_chart_and_monitor(self):
        async def run():
            events=asyncio.Queue()
            stream=Obj(get_event=lambda cls:events.get())
            feed=futures.feed
            async with feed.candle_reader(stream,['SPY'],'1m') as chart,feed.candle_reader(stream,['/ES:X','/NQ:X'],'1m') as monitor,feed.candle_reader(stream,['SPY'],'15m') as other:
                for symbol in ['/ES:X{=m}','SPY{=15m,tho=true}','SPY{=1m}','/NQ:X{=1m}']:
                    events.put_nowait(Obj(event_symbol=symbol))
                self.assertEqual((await chart()).event_symbol,'SPY{=1m}')
                self.assertEqual((await other()).event_symbol,'SPY{=15m,tho=true}')
                self.assertEqual((await monitor()).event_symbol,'/ES:X{=m}')
                self.assertEqual((await monitor()).event_symbol,'/NQ:X{=1m}')
                self.assertEqual(len(feed._candle_reader_tasks),1)
            self.assertFalse(feed._candle_reader_tasks)
            self.assertFalse(feed._candle_routes)
        with patch.dict(sys.modules,{"tastytrade.dxfeed":MagicMock()}):
            asyncio.run(asyncio.wait_for(run(),1))

    def test_gold_bitcoin_slots(self):
        for pair in (["mgc!","mbt!"],["MGC1!","MBT1!"],["/MGC","/MBT"]):
            self.assertEqual(etf.selections(pair),["/MGC","/MBT"])
        with self.assertRaises(ValueError):
            etf.selections(["MGC!","/MGC"])
        self.assertEqual(etf.universe(["/MGC","/MBT"]),{"GLD","IBIT"})
        self.assertEqual(etf.universe(["/MGC","/MBT","/MES"]),{"GLD","IBIT","SPY"})
        self.addCleanup(etf.configure,dict(enabled=False,telegram=False,symbols=list(etf.SYMBOLS)))
        etf.configure(dict(enabled=True,telegram=False,symbols=["mgc!","MBT1!"]))
        self.assertEqual([(x["symbol"],x["proxy"]) for x in etf.view(NOW)["rows"]],[("/MGC","GLD"),("/MBT","IBIT")])

    def test_alternative_ticks(self):
        for sym,proxy,price,step in [("/MGC","GLD",3000,.1),("/MBT","IBIT",90000,5)]:
            self.assertEqual(futures.benchmark(sym),proxy)
            for sign in (-1,1):
                plan=dict(symbol=sym,sign=sign,entry=price,stop=price-sign*step*1.5)
                gate=dict(target=price+sign*step*6.2,build=100,unwind=0,walls=[1,2],delta=sign)
                trade=etf.future_trade(plan,gate,1,2)
                self.assertAlmostEqual(trade["stop"],price-sign*step*2)
                self.assertAlmostEqual(trade["target"],price+sign*step*6)
                self.assertEqual(trade["proxy"],proxy)

    def test_alternative_live_references(self):
        idx=pd.date_range(NOW.replace(hour=9,minute=30,second=0),periods=30,freq="min")
        f=pd.DataFrame(dict(Open=5000.,High=5001.,Low=4999.,Close=5000.,Volume=10.),index=idx)
        symbols=["/MGC","/MBT"]
        snapshots={s:{"contract":s+"H7","1m":f} for s in symbols}
        data={k:(*candles()[:3],v) for k,v in [("GLD",.02),("IBIT",-.03)]}
        with patch.dict(sys.modules,{"oiapp.services.delta_flow_live":MagicMock(),"oiapp.services.mrt_live":MagicMock()}),patch.object(etf,"assess",side_effect=lambda *args:(dict(state="Wait"),None)) as assess,patch.object(etf,"context",return_value={}),patch.object(r,"live",return_value=data),patch.object(futures,"load",return_value=snapshots):
            rows=etf.evaluate(NOW,SESSION,NOW+timedelta(hours=4),dict(r.DEFAULT,symbols=symbols),{})
            self.assertEqual([x.args[2] for x in assess.call_args_list],[.02,-.03])
            self.assertEqual([rows[s]["benchmark"] for s in symbols],["GLD","IBIT"])

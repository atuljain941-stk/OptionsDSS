"""Run via unittest discovery in a fresh process."""
import unittest
from unittest.mock import patch
import pandas as pd
import numpy as np
from radar_regression import NOW, DAY, SESSION, r, tmp, unified_scheduler
from oiapp.services import execution_rsi as metrics, etf_execution as etf
from oiapp.scanners.scanner_builder import _rsi, _ema


def frame(opens,minutes,count):
    idx=pd.DatetimeIndex([o+pd.Timedelta(minutes=i*minutes) for o in opens for i in range(count)])
    x=100+np.sin(np.arange(len(idx))/5)
    return pd.DataFrame(dict(Open=x,High=x+1,Low=x-1,Close=x,Volume=500),index=idx)


class Cards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert str(r.DB_PATH).startswith(tmp.name)
        with patch.object(unified_scheduler,'register'):
            r.install()
        r.job_registry.set_global_pause(False)
        dates=pd.bdate_range(end=DAY,periods=300)
        opens=dates.tz_localize(r.ET)+pd.Timedelta(hours=9,minutes=30)
        cls.cal=pd.DataFrame(dict(market_open=opens.tz_convert('UTC'),market_close=opens.tz_convert('UTC')+pd.Timedelta(minutes=390)),index=dates)
        cls.stock=frame(opens[:-1],60,7)
        cls.future=frame(opens[:-1],30,13)
        cls.quarter=frame(opens[-28:-1],15,26)
        cls.frames=(frame(opens[-5:],2,195),frame(opens[-1:],15,26),frame(opens[-1:],60,7),0)
        cls.inputs={'SPY':(cls.frames,{}),'/ES':(cls.frames,{'contract':'/ESH7','stream':'/ESH27:XCME','15m':cls.quarter})}

    def setUp(self):
        with r.db() as c:
            assert str(r.DB_PATH).startswith(tmp.name)
            c.execute("DELETE FROM etf_decisions")
        metrics._cache.clear()
        for mock in [patch.object(metrics,'schedule_for',return_value=self.cal),
                     patch.object(metrics.pullback,'seeds'),patch.object(metrics.pullback,'prior_quarters',return_value=self.quarter),
                     patch('oiapp.services.market_data_access.history',return_value=self.stock),
                     patch.object(metrics,'fetch',side_effect=AssertionError('unexpected download'))]:
            mock.start()
            self.addCleanup(mock.stop)

    def build(self,now):
        with patch.object(metrics.futures,'card_history',return_value={'/ES':self.future}):
            return metrics.build(self.inputs,DAY,SESSION[1],now)

    def test_boundaries(self):
        now=NOW.replace(hour=13,minute=29)
        values=self.build(now)
        for sym in self.inputs:
            self.assertEqual(list(values[sym]),list(metrics.WIDTHS))
            self.assertEqual([v["bar"][11:16] for v in values[sym].values()],['13:28','13:15','12:30','11:30','16:00'])
            self.assertEqual(values[sym]['4h']['bar'][:10],SESSION[1])
        updated=self.build(now.replace(minute=30))
        self.assertTrue(all(v["bar"][11:16]=='13:30' for v in updated["SPY"].values()))
        closes=self.frames[0].Close.loc[:now.replace(minute=28)]
        rsi=_rsi(closes,14)
        self.assertEqual(updated['SPY']['2m']['value'],round((rsi-_ema(rsi,90)).iloc[-1],2))

    def test_reuse(self):
        self.build(NOW)
        with patch.object(metrics,'diff',wraps=metrics.diff) as calc,patch.object(metrics.futures,'card_history') as snapshot:
            self.build(NOW)
            calc.assert_not_called()
            self.build(NOW.replace(minute=2))
            self.assertEqual(calc.call_count,2)
            snapshot.assert_not_called()

    def test_insufficient_history(self):
        self.assertIsNone(metrics.diff(self.frames[0].Close.tail(500)))
        self.assertIsNotNone(metrics.diff(self.frames[0].Close.tail(501)))
        for s,data in self.build(NOW).items():
            self.assertEqual(data['2m']['bar'][11:16],'10:00')

    def test_storage(self):
        etf.configure(dict(enabled=True,telegram=False,symbols=['SPY','/ES']))
        rows={s:dict(state="Wait",rsidiff90=v,expires=NOW.timestamp()+20) for s,v in self.build(NOW).items()}
        with r.db() as c:
            etf.record(c,NOW,rows,etf.preferences(c))
        with patch.object(metrics,'build') as calc:
            for row in etf.view(NOW)["rows"]:
                self.assertEqual(len(row["rsidiff90"]),5)
            calc.assert_not_called()

    def test_scheduled_card(self):
        now=NOW.replace(hour=11,minute=30)
        etf.configure(dict(enabled=True,telegram=False,symbols=["SPY"]))
        def evaluate(stamp,sessions,close,cfg,prior):
            cfg["card_inputs"]["SPY"]=self.inputs["SPY"]
            return {"SPY":dict(state="Watch",expires=now.timestamp()+60)}
        with patch.object(etf,'datetime',wraps=type(now)) as clock,patch.object(etf,'schedule_for',return_value=self.cal),patch.object(r,'live',return_value={'SPY':1}),patch.object(etf,'evaluate',side_effect=evaluate):
            clock.now.return_value=now
            etf.tick()
            row=etf.view(now)['rows'][0]
            self.assertEqual(row['state'],'Watch')
            self.assertEqual(row['rsidiff90']['2h']['bar'][11:16],'11:30')
            self.assertEqual(len(row['rsidiff90']),5)

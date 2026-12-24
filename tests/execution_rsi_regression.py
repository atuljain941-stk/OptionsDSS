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
        cls.five=frame(opens[-15:],5,78)
        cls.frames=(frame(opens[-5:],2,195),frame(opens[-1:],15,26),frame(opens[-1:],60,7),0)
        cls.inputs={'SPY':(cls.frames,{}),'/ES':(cls.frames,{'contract':'/ESH7','stream':'/ESH27:XCME','15m':cls.quarter})}

    def setUp(self):
        with r.db() as c:
            assert str(r.DB_PATH).startswith(tmp.name)
            c.execute("DELETE FROM etf_decisions")
        metrics._cache.clear()
        metrics._published={}
        metrics._display_cache=None
        for mock in [patch.object(metrics,'schedule_for',return_value=self.cal),
                     patch.object(metrics.pullback,'seeds'),patch.object(metrics.pullback,'prior_quarters',return_value=self.quarter),
                     patch('oiapp.services.market_data_access.history',return_value=self.stock),
                     patch.object(metrics,'fetch',side_effect=lambda names,tf,period:{name:self.five for name in names} if tf=='5m' else (_ for _ in ()).throw(AssertionError('unexpected download')))]:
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
            self.assertEqual([v["bar"][11:16] for v in values[sym].values()],['13:28','13:25','13:15','12:30','11:30','16:00'])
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

    def test_signed_price_distance_and_scale_invariance(self):
        index=pd.date_range('2026-01-01',periods=650,freq='h',tz=r.ET)
        for sign in (1,-1):
            close=pd.Series(1000+sign*np.arange(650)*.1,index=index)
            bars=pd.DataFrame(dict(Open=close,High=close+1,Low=close-1,Close=close))
            self.assertAlmostEqual(metrics.price_distance(bars),sign*.3,places=2)
            self.assertEqual(metrics.price_distance(bars),metrics.price_distance(bars*10))
        flat=pd.DataFrame({k:100. for k in ['Open','High','Low','Close']},index=index)
        self.assertIsNone(metrics.price_distance(flat))

    def test_native_five_minute_data_is_reused_until_next_close(self):
        with patch.object(metrics,'fetch',side_effect=lambda names,tf,period:{name:self.five for name in names} if tf=='5m' else {}) as native:
            self.build(NOW)
            self.build(NOW.replace(minute=2))
            calls=[call for call in native.call_args_list if call.args[1]=='5m']
            self.assertEqual(len(calls),1)

    def test_display_fetch_is_deferred_until_after_alert_delivery(self):
        self.build(NOW)
        for entry in metrics._cache.values():
            entry['retry']=float('inf')
            entry['five_retry']=0
        self.assertFalse(metrics.warm(self.inputs,DAY))

    def test_overview_refresh_works_with_monitor_and_global_scheduler_off(self):
        r.job_registry.set_global_pause(True)
        self.addCleanup(r.job_registry.set_global_pause,False)
        frames={s:self.frames for s in ('SPY','QQQ','IWM')}
        raw={s:self.frames[0] for s in frames}
        day,previous,at,targets=metrics.display_context(NOW)
        with patch.object(metrics.radar,'live',return_value=frames) as live,patch.object(metrics.radar,'minute_batch',return_value=raw),patch.object(metrics.radar.engine,'bars',return_value=self.frames):
            result=metrics.refresh_display(day,previous,at,targets)
            self.assertEqual([row['symbol'] for row in result['rows']],['SPY','QQQ','IWM'])
            self.assertTrue(all(len(row['rsidiff90'])==6 for row in result['rows']))
            self.assertTrue(all('price_atr' in row['rsidiff90']['15m'] for row in result['rows']))
            live.assert_called_once()
        with patch.object(metrics.radar,'live',side_effect=AssertionError('Fresh shared cache must not fetch')):
            again=metrics.refresh_display(day,previous,at,targets)
        self.assertEqual(result,again)

    def test_one_view_does_not_evict_another_views_same_day_history(self):
        self.build(NOW)
        key=(DAY,'SPY',None)
        before=metrics._cache[key]
        metrics.build({'QQQ':(self.frames,{})},DAY,SESSION[1],NOW)
        self.assertIs(metrics._cache[key],before)

    def test_display_marks_an_old_reading_stale_at_the_next_close(self):
        self.build(NOW)
        _,_,_,targets=metrics.display_context(NOW.replace(minute=2))
        row=next(row for row in metrics.cached_display(DAY,targets) if row['symbol']=='SPY')
        self.assertTrue(row['rsidiff90']['2m']['stale'])
        self.assertFalse(row['rsidiff90']['5m']['stale'])

    def test_storage(self):
        etf.configure(dict(enabled=True,telegram=False,symbols=['SPY','/ES']))
        rows={s:dict(state="Wait",rsidiff90=v,expires=NOW.timestamp()+20) for s,v in self.build(NOW).items()}
        with r.db() as c:
            etf.record(c,NOW,rows,etf.preferences(c))
        with patch.object(metrics,'build') as calc:
            for row in etf.view(NOW)["rows"]:
                self.assertEqual(len(row["rsidiff90"]),6)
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
            self.assertEqual(len(row['rsidiff90']),6)


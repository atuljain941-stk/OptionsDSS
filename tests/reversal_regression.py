"""Run in a fresh process with unittest discovery."""
import unittest
from unittest.mock import patch
from radar_regression import NOW, DAY, r, tmp, unified_scheduler
from oiapp.services import reversal_monitor as m
import pandas as pd

dates=pd.bdate_range(end=DAY,periods=70)
opens=dates.tz_localize(m.ET)+pd.Timedelta(hours=9,minutes=30)
cal=pd.DataFrame(dict(market_open=opens.tz_convert("UTC"),market_close=opens.tz_convert("UTC")+pd.Timedelta(minutes=390)),index=dates)
cfg=dict(m.DEFAULT,watchlist=1,minimum=3)
at=opens[-1]
item=dict(symbol='ABC',sign=1,added=at.isoformat())

def frame(idx):
    return pd.DataFrame(dict(Open=100.,High=100.02,Low=99.98,Close=100.,Volume=100.),index=idx)

class Reversal(unittest.TestCase):
    def test_pairs(self):
        for stretch,entry in [('1w',240),('1d',60),('4h',15),('1h',5),('15m',1),('15m',2)]:
            m.config(dict(cfg,stretch=stretch,entry=entry))
        for changes in [dict(stretch='15m'),dict(use_rsi=False,use_price=False),dict(rr=1)]:
            with self.assertRaises(ValueError):
                m.config(dict(cfg,**changes))

    def test_filters(self):
        stats={s:{at:(100,*v)} for s,v in zip('ABCDE',[(21,2.1,1.6),(-21,-2.1,-1.6),(21,2.1,-2),(20,3,2),(22,2,2)])}
        items=[]
        for _ in range(2):
            m.add(items,stats,dict(cfg,use_gap=True),at,at)
        self.assertEqual([(i['symbol'],i['sign']) for i in items],[('A',-1),('B',1)])
        items=[]
        m.add(items,stats,dict(cfg,use_rsi=False,use_price=False,use_gap=True),at,at)
        self.assertEqual(len(items),5)

    def test_units(self):
        f=frame(pd.date_range(end=at,periods=550,freq='h'))
        f.iloc[-1]=[100,110,99,109,200]
        _,_,price,gap=m.indicators(f,dict(cfg,price_unit='pct',gap_unit='pct'))[at]
        self.assertAlmostEqual(price,100*(109/(100+9/7)-1))
        self.assertAlmostEqual(gap,100*((100+9/7)/(100+18/51)-1))
        self.assertGreater(m.indicators(f,cfg)[at][2],2)

    def test_structure(self):
        f=frame(pd.date_range(end=at+pd.Timedelta(minutes=30),periods=70,freq='min'))
        f.iloc[-13,1]=102.5
        f.iloc[-7,1]=100.2
        f.iloc[-10,2]=99.9
        f.iloc[-4,2]=99.8
        f.iloc[-2]=[100,100.24,99.98,100.,100]
        f.iloc[-1]=[100,100.26,99.98,100.25,300]
        for sign in (1,-1):
            if sign<0:
                f[['Open','High','Low','Close']]=200-f[['Open','Low','High','Close']].values
            b=m.crosses(f)
            self.assertEqual(list(b.choch.tail(2)),[0,sign])
            args=(dict(item,sign=sign),b,1,b.index[-1],NOW,cfg)
            row,plan=m.signal(*args)
            self.assertTrue(plan,row)
            self.assertGreater(row['rr'],3)
            b.loc[b.index[-2],"cross"]=sign
            b.loc[b.index[-1],"cross"]=0
            self.assertTrue(m.signal(*args)[1])
            self.assertIsNone(m.signal(*args,strict=False)[1])
            b.loc[b.index[-1],"cross"]=sign
            b['choch']=0
            self.assertIsNone(m.signal(*args)[1])
            self.assertTrue(m.signal(*args,strict=False)[1])

    def test_replay(self):
        def source(step,n):
            return {'ABC':pd.concat([frame(pd.date_range(o,periods=390//step,freq=f'{step}min')) for o in opens[-n:]])}
        minutes=source(1,2)
        self.assertEqual(len(m.candles(minutes['ABC'],cal,60,1,cal.market_close.iloc[-1])),12)
        result=m.compare([item],cal,DAY,cfg,minutes,source(15,12),{})
        self.assertEqual(len(result['summary']),10)
        self.assertTrue(all(x['coverage']==1 and not x['trades'] for x in result['summary']))

    def test_exit(self):
        f=frame(pd.date_range(at,periods=3,freq='min'))
        plan=dict(item,stop=99.6,target=102,level=99.9)
        f.iloc[0,2]=99
        f.iloc[-1,1]=103
        self.assertEqual(m.outcome(plan,f,at,cfg)['r'],5)
        f.iloc[-1,2]=99
        self.assertIsNone(m.outcome(plan,f,at,cfg)['r'])
        f.iloc[-1,0]=99
        self.assertEqual(m.outcome(plan,f,at,cfg)['result'],'Gap stop')

    def test_schedule(self):
        assert str(r.DB_PATH).startswith(tmp.name)
        with patch.object(unified_scheduler,'register'):
            r.install()
            r.install()
        with r.db() as c:
            c.executescript("CREATE TABLE watchlist_symbols(symbol,watchlist_id); INSERT INTO watchlist_symbols VALUES('ABC',1);")
        r.job_registry.set_global_pause(False)
        m.save(cfg)
        self.assertIsNone(m.run(NOW))
        stats={'ABC':{cal.market_close.iloc[-2]:(100,-21,-3,-1)}}
        row=dict(state='cross',bar=NOW.isoformat(),crossed=True,price=100)
        with patch.object(m,'calendar',return_value=cal),patch.object(m,'screening',return_value=stats) as screen,patch.object(m,'decision',side_effect=lambda *a:{'ABC':row.copy()}):
            self.assertEqual(len(m.run(NOW,True)['items']),1)
            m.save(dict(cfg,enabled=True,telegram=True,cross_alert=True))
            m.run(NOW)
            m.run(NOW)
            m.run(NOW+pd.Timedelta(minutes=15))
            self.assertEqual(screen.call_count,2)
        with r.db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM reversal_events').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM alert_outbox').fetchone()[0],0)

    def test_option_and_stop(self):
        import sys
        from unittest.mock import MagicMock
        from radar_regression import tape,SESSION
        expiry='2026-12-24'
        matched=[dict(liquidity=dict(qualified={expiry:dict(c=[101])}))]
        pos=dict(fetch_ts=DAY,prior_fetch=SESSION[1],put_gamma_wall=97,call_gamma_wall=103,
                 rows=[dict(kind='c',strike=101,oi=6000,oi_change=-100)])
        plan=dict(item,entry=100,stop=99.6,target=102,level=99.9,setup='test')
        rows={'ABC':dict(bar=NOW.isoformat(),state='cross')}
        live=MagicMock()
        live.validate.return_value={'ABC':tape()}
        with patch.dict(sys.modules,{'oiapp.services.mrt_live':live}),patch.object(r.liquidity,'screen',return_value=(matched,{})),patch.object(r,'positioning',return_value=pos),patch.object(m,'datetime',wraps=m.datetime) as clock:
            clock.now.return_value=NOW
            m.confirm({'ABC':(item,plan)},rows,NOW,SESSION,dict(r.DEFAULT,minimum=3,stop_pct=.6),cal.market_close.iloc[-1])
        self.assertIn('trade',rows['ABC'],rows)
        f=frame(pd.date_range(NOW.replace(second=0),periods=2,freq='min'))
        f.iloc[0,2]=99
        with patch.object(r,'minute_batch',return_value={'ABC':f}):
            self.assertFalse(m.stops(rows,cal,NOW+pd.Timedelta(minutes=2)))
            f.iloc[1,2]=99
            self.assertEqual(m.stops(rows,cal,NOW+pd.Timedelta(minutes=2))['ABC']['resolved'],'Stop touched')

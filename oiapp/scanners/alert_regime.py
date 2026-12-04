"""Historical regime proxies, strictly before the alert session."""
import datetime as dt
from bisect import bisect_left
from .alert_diagnostics import number

class Regimes:
    def __init__(self,con,first,backfill=False):
        self.con=con
        self.first=(first-dt.timedelta(days=800)).isoformat()
        self.cache={}
        self.backfill=backfill
        self.errors={}
        self.origin={}
        self.con.execute("CREATE TABLE IF NOT EXISTS alert_regime_history(symbol TEXT, date TEXT, close REAL, PRIMARY KEY(symbol,date))")
        self.con.commit()
    def series(self,symbol):
        if symbol not in self.cache:
            rows={}
            for r in self.con.execute("SELECT date,close FROM price_cache WHERE symbol=? AND date>=? ORDER BY date",(symbol,self.first)):
                v=number(r[1])
                if v is not None and v>0:rows[str(r[0])[:10]]=v
            self.origin[symbol]="price_cache"
            if symbol in ("SPY","QQQ","IWM","XLB","XLC","XLE","XLF","XLI","XLK","XLP","XLRE","XLU","XLV","XLY"):
                extra={str(r[0]):float(r[1]) for r in self.con.execute("SELECT date,close FROM alert_regime_history WHERE symbol=? AND date>=?",(symbol,self.first))}
                if extra:
                    rows.update(extra);self.origin[symbol]="cached benchmark backfill + local cache"
                if self.backfill:
                    try:
                        import yfinance as yf
                        end=(dt.datetime.now(dt.timezone.utc).date()+dt.timedelta(days=1)).isoformat()
                        frame=yf.Ticker(symbol).history(start=self.first,end=end,interval="1d",auto_adjust=False,timeout=20)
                        fetched={}
                        for stamp,row in frame.iterrows():
                            v=number(row.get("Close"))
                            if v is not None and v>0:fetched[stamp.date().isoformat()]=v
                        if not fetched:raise ValueError("No daily history returned")
                        self.con.executemany("INSERT OR REPLACE INTO alert_regime_history VALUES(?,?,?)",[(symbol,d,v) for d,v in fetched.items()])
                        self.con.commit()
                        rows.update(fetched);self.origin[symbol]="Yahoo historical unadjusted closes + local cache"
                    except Exception as e:self.errors[symbol]=str(e)
            self.cache[symbol]=(sorted(rows),rows)
        return self.cache[symbol]
    @staticmethod
    def trend(values):
        if len(values)<50:return "Unknown"
        def ema(n):
            x=sum(values[:n])/n
            for v in values[n:]:x+=(v-x)*2/(n+1)
            return x
        a,b=ema(13),ema(50)
        return "Bullish" if values[-1]>a>b else "Bearish" if values[-1]<a<b else "Transition"
    def context(self,symbol,day):
        dates,rows=self.series(symbol)
        prior=dates[:bisect_left(dates,day)]
        if not prior:return {"daily":"Unknown","weekly":"Unknown","bars":0,"reason":"No prior cached bars","origin":self.origin.get(symbol),"fetch_error":self.errors.get(symbol)}
        d=dt.date.fromisoformat(day)
        monday=(d-dt.timedelta(days=d.weekday())).isoformat()
        weeks={}
        for k in prior:
            if k>=monday:break
            x=dt.date.fromisoformat(k)
            weeks[x-dt.timedelta(days=x.weekday())]=rows[k]
        vals=[rows[k] for k in prior]
        stale=(d-dt.date.fromisoformat(prior[-1])).days>7
        return {"daily":self.trend(vals) if not stale else "Unknown","weekly":self.trend(list(weeks.values())) if not stale else "Unknown","asof":prior[-1],"bars":len(vals),"weekly_bars":len(weeks),"origin":self.origin.get(symbol),"fetch_error":self.errors.get(symbol),"reason":"Stale history" if stale else "Fewer than 50 prior daily bars" if len(vals)<50 else None,"return20":100*(vals[-1]/vals[-21]-1) if len(vals)>=21 and not stale else None}
    def alert(self,symbol,day,sector=None):
        benchmarks={s:self.context(s,day) for s in ("SPY","QQQ","IWM")}
        stock=self.context(symbol,day)
        spy=benchmarks["SPY"]
        daily=[v["daily"] for v in benchmarks.values()]
        known=[v for v in daily if v!="Unknown"]
        regime="Unknown" if len(known)<2 else "Bullish" if known.count("Bullish")>=2 else "Bearish" if known.count("Bearish")>=2 else "Mixed"
        out={"market_daily":regime,"market_coverage":len(known),"market_proxy":known[0] if len(known)==1 else None,"market_weekly":spy["weekly"],"stock_daily":stock["daily"],"stock_weekly":stock["weekly"],"benchmark_context":benchmarks,"regime_method":"Prior completed daily closes and prior calendar weeks; cached or historical benchmark backfill"}
        if stock.get("return20") is not None and spy.get("return20") is not None:out["rs20_spy"]=stock["return20"]-spy["return20"]
        if sector:
            sec=self.context(sector,day);out["sector_daily"]=sec["daily"];out["sector_weekly"]=sec["weekly"]
            if stock.get("return20") is not None and sec.get("return20") is not None:out["rs20_sector"]=stock["return20"]-sec["return20"]
        else:out["sector_daily"]="Unknown"
        return out

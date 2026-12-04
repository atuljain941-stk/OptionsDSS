"""Historical regime proxies, strictly before the alert session."""
import datetime as dt
from bisect import bisect_left
from .alert_diagnostics import number

class Regimes:
    def __init__(self,con,first):
        self.con=con
        self.first=(first-dt.timedelta(days=800)).isoformat()
        self.cache={}
    def series(self,symbol):
        if symbol not in self.cache:
            rows={}
            for r in self.con.execute("SELECT date,close FROM price_cache WHERE symbol=? AND date>=? ORDER BY date",(symbol,self.first)):
                v=number(r[1])
                if v is not None and v>0:rows[str(r[0])[:10]]=v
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
        if not prior:return {"daily":"Unknown","weekly":"Unknown"}
        d=dt.date.fromisoformat(day)
        monday=(d-dt.timedelta(days=d.weekday())).isoformat()
        weeks={}
        for k in prior:
            if k>=monday:break
            x=dt.date.fromisoformat(k)
            weeks[x-dt.timedelta(days=x.weekday())]=rows[k]
        vals=[rows[k] for k in prior]
        stale=(d-dt.date.fromisoformat(prior[-1])).days>7
        return {"daily":self.trend(vals) if not stale else "Unknown","weekly":self.trend(list(weeks.values())) if not stale else "Unknown","asof":prior[-1],"return20":100*(vals[-1]/vals[-21]-1) if len(vals)>=21 and not stale else None}
    def alert(self,symbol,day,sector=None):
        benchmarks={s:self.context(s,day) for s in ("SPY","QQQ","IWM")}
        stock=self.context(symbol,day)
        spy=benchmarks["SPY"]
        daily=[v["daily"] for v in benchmarks.values()]
        regime="Unknown" if "Unknown" in daily else "Bullish" if daily.count("Bullish")>=2 else "Bearish" if daily.count("Bearish")>=2 else "Mixed"
        out={"market_daily":regime,"market_weekly":spy["weekly"],"stock_daily":stock["daily"],"stock_weekly":stock["weekly"],"benchmark_context":benchmarks,"regime_method":"Prior completed daily closes and prior calendar weeks; cached data only"}
        if stock.get("return20") is not None and spy.get("return20") is not None:out["rs20_spy"]=stock["return20"]-spy["return20"]
        if sector:
            sec=self.context(sector,day);out["sector_daily"]=sec["daily"];out["sector_weekly"]=sec["weekly"]
            if stock.get("return20") is not None and sec.get("return20") is not None:out["rs20_sector"]=stock["return20"]-sec["return20"]
        else:out["sector_daily"]="Unknown"
        return out

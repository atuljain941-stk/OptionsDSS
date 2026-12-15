"""Read-only dashboard: no scans, provider calls, or scheduler jobs."""
import json
import math
from contextlib import closing
from datetime import datetime, timedelta
from flask import Blueprint, jsonify, render_template, request
from ..services.market_data_access import connection
from ..services.delta_flow import ET

bp=Blueprint("command_center",__name__,url_prefix="/command-center")
SECTORS={"XLK":"Technology","XLF":"Financials","XLV":"Health care","XLY":"Discretionary","XLP":"Staples","XLE":"Energy","XLI":"Industrials","XLB":"Materials","XLRE":"Real estate","XLU":"Utilities","XLC":"Communication"}
MARKETS=["SPY","QQQ","IWM","^VIX","^TNX","DX-Y.NYB","CL=F"]

@bp.route("/")
def page():
    return render_template("command_center.html")

@bp.route("/api/snapshot")
def snapshot():
    today=datetime.now(ET).date()
    errors={}
    with closing(connection()) as con:
        con.row_factory=__import__("sqlite3").Row
        def query(name,sql,args=()):
            try: return [dict(r) for r in con.execute(sql,args)]
            except Exception as exc:
                errors[name]=type(exc).__name__
                return []
        lists=query("watchlists","SELECT id,name FROM watchlists ORDER BY name")
        wid=request.args.get("watchlist",type=int)
        if wid is None and lists: wid=lists[0]["id"]
        members=query("members","SELECT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol",(wid,))
        symbols=[r["symbol"] for r in members][:500]
        def price(sym):
            rows=query("prices","SELECT date,close FROM price_cache WHERE symbol=? AND date<? ORDER BY date DESC LIMIT 21",(sym,today.isoformat()))
            def ret(n):
                if len(rows)<=n: return None
                a,b=rows[0]["close"],rows[n]["close"]
                return round((a/b-1)*100,2) if a is not None and b else None
            return dict(symbol=sym,as_of=rows[0]["date"] if rows else None,close=rows[0]["close"] if rows else None,d1=ret(1),d5=ret(5),d20=ret(20))
        markets=[price(s) for s in MARKETS]
        sectors=[dict(price(s),name=n) for s,n in SECTORS.items()]
        spy=markets[0]
        for s in sectors:
            s["relative5"]=round(s["d5"]-spy["d5"],2) if s["d5"] is not None and spy["d5"] is not None and s["as_of"]==spy["as_of"] else None
        sectors.sort(key=lambda x:x["relative5"] if x["relative5"] is not None else -999,reverse=True)
        planrows=query("plan","SELECT plan_date,payload_json,updated_at FROM premarket_plans WHERE plan_date=?",(today.isoformat(),))
        plan=None
        if planrows:
            try: plan=dict(json.loads(planrows[0]["payload_json"]),updated_at=planrows[0]["updated_at"])
            except (ValueError,TypeError): errors["plan"]="Invalid saved payload"
        earnings=[]; focus=[]; saved=[]
        if symbols:
            ph=",".join("?" for _ in symbols)
            earnings=query("earnings",f"""SELECT symbol,next_earn_date,last_earn_date,last_surprise_pct,earn_reaction_pct,fetch_date FROM earnings_calendar WHERE symbol IN ({ph}) AND (next_earn_date BETWEEN ? AND ? OR last_earn_date BETWEEN ? AND ?) ORDER BY next_earn_date""",(*symbols,today.isoformat(),(today+timedelta(days=7)).isoformat(),(today-timedelta(days=3)).isoformat(),today.isoformat()))
            tech=query("technical",f"""SELECT t.symbol,t.date,t.close,t.ema13,t.ema50,t.rsidiff90,t.rsidiff90_trusted,t.macd_hist FROM technical_snapshot t WHERE t.symbol IN ({ph}) AND t.timeframe='1d' AND t.date=(SELECT MAX(z.date) FROM technical_snapshot z WHERE z.symbol=t.symbol AND z.timeframe=t.timeframe AND z.date<?)""",(*symbols,today.isoformat()))
            for t in tech:
                c,e,f,r=t["close"],t["ema13"],t["ema50"],t["rsidiff90"]
                if not t["rsidiff90_trusted"] or any(v is None or not math.isfinite(v) for v in (c,e,f,r)): continue
                if (today-__import__("datetime").date.fromisoformat(t["date"][:10])).days>5: continue
                if abs(r)>=20: label="Extended / reversal watch"
                elif c>e>f and r>=10: label="Bullish momentum watch"
                elif c<e<f and r<=-10: label="Bearish momentum watch"
                else: continue
                focus.append(dict(t,label=label))
            focus.sort(key=lambda x:abs(x["rsidiff90"]),reverse=True)
            saved=query("saved earnings",f"""SELECT h.symbol,h.created_at,h.payload FROM earnings_intelligence_history h WHERE h.symbol IN ({ph}) AND h.id=(SELECT MAX(z.id) FROM earnings_intelligence_history z WHERE z.symbol=h.symbol) ORDER BY h.created_at DESC LIMIT 12""",symbols)
            for x in saved:
                try:
                    p=json.loads(x.pop("payload"));x.update(bias=p.get("bias"),status=p.get("trade_status"))
                except (ValueError,TypeError): x.pop("payload",None)
    return jsonify(date=today.isoformat(),generated_at=datetime.now(ET).isoformat(),watchlists=lists,watchlist=wid,member_count=len(members),truncated=len(members)>500,markets=markets,sectors=sectors,plan=plan,earnings=earnings,focus=focus[:15],saved=saved,errors=errors)

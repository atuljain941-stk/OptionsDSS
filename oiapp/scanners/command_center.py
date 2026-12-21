"""Saved dashboard plus on-demand market quotes. No background scans."""
import json
import math
import threading
from contextlib import closing
from datetime import datetime, timedelta
from flask import Blueprint, jsonify, render_template, request
from ..services.market_data_access import connection
from ..services.delta_flow import ET
from ..services.command_quotes import MARKETS, cache

bp=Blueprint("command_center",__name__,url_prefix="/command-center")
SECTORS={"XLK":"Technology","XLF":"Financials","XLV":"Health care","XLY":"Discretionary","XLP":"Staples","XLE":"Energy","XLI":"Industrials","XLB":"Materials","XLRE":"Real estate","XLU":"Utilities","XLC":"Communication"}


@bp.get("/api/quotes")
def market_quotes():
    return jsonify(cache.read()), 200, {"Cache-Control":"no-store"}


@bp.route("/")
def page():
    return render_template("command_center.html")

_macro_lock=threading.Lock()
@bp.route("/api/refresh-macro",methods=["POST"])
def refresh_macro():
    if not _macro_lock.acquire(blocking=False):
        return jsonify(started=False,status="Already running")
    def work():
        try:
            from ..services.yf_session import safe_history
            from ..db import _connect as write_connection
            for symbol in MARKETS[3:]:
                try:
                    frame=safe_history(symbol,period="3mo",interval="1d",retries=0)
                    if frame is None or frame.empty: continue
                    rows=[(symbol,str(i)[:10],float(r["Close"])) for i,r in frame.iterrows() if math.isfinite(float(r["Close"]))]
                    with closing(write_connection()) as con:
                        con.execute("CREATE TABLE IF NOT EXISTS command_macro_prices(symbol TEXT,date TEXT,close REAL,PRIMARY KEY(symbol,date))")
                        con.executemany("INSERT OR REPLACE INTO command_macro_prices VALUES (?,?,?)",rows)
                        con.commit()
                except Exception as exc:
                    print(f"[command macro] {symbol}: {exc}")
        finally:
            _macro_lock.release()
    threading.Thread(target=work,daemon=True,name="command-macro-refresh").start()
    return jsonify(started=True)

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
        lists=query("watchlists","SELECT id,name,is_default FROM watchlists ORDER BY name")
        wid=request.args.get("watchlist",type=int)
        default_id=next((w["id"] for w in lists if w["is_default"]), lists[0]["id"] if lists else None)
        if wid not in {w["id"] for w in lists}: wid=default_id
        members=query("members","SELECT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol",(wid,))
        symbols=[r["symbol"] for r in members][:500]
        def price(sym):
            rows=query("prices","SELECT date,close FROM price_cache WHERE symbol=? AND date<? ORDER BY date DESC LIMIT 21",(sym,today.isoformat()))
            if sym in MARKETS[3:] and not rows:
                exists=con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='command_macro_prices'").fetchone()
                if exists: rows=query("macro prices","SELECT date,close FROM command_macro_prices WHERE symbol=? AND date<? ORDER BY date DESC LIMIT 21",(sym,today.isoformat()))
            def ret(n):
                if len(rows)<=n: return None
                a,b=rows[0]["close"],rows[n]["close"]
                return round((a/b-1)*100,2) if a is not None and b else None
            return dict(symbol=sym,as_of=rows[0]["date"] if rows else None,close=rows[0]["close"] if rows else None,d1=ret(1),d5=ret(5),d20=ret(20),prior5=round((rows[5]["close"]/rows[10]["close"]-1)*100,2) if len(rows)>10 and rows[5]["close"] is not None and rows[10]["close"] else None, sessions=[x["date"] for x in rows[:11]])
        markets=[price(s) for s in MARKETS]
        sectors=[dict(price(s),name=n) for s,n in SECTORS.items()]
        spy=markets[0]
        for s in sectors:
            s["relative5"]=round(s["d5"]-spy["d5"],2) if s["d5"] is not None and spy["d5"] is not None and s["as_of"]==spy["as_of"] else None
        for sec in sectors:
            sec["rotation"]="Unconfirmed"
            if sec["sessions"]!=spy["sessions"] or len(sec["sessions"])<11: continue
            if any(sec[k] is None for k in ("d5","prior5")) or spy["prior5"] is None or sec["relative5"] is None: continue
            prev=sec["prior5"]-spy["prior5"]
            now=sec["relative5"]
            sec["rotation_shift"]=round(now-prev,2)
            if now>0 and sec["d5"]>0 and (prev<=0 or sec["prior5"]<=0): sec["rotation"]="Bullish turn"
            elif now<0 and sec["d5"]<0 and (prev>=0 or sec["prior5"]>=0): sec["rotation"]="Bearish turn"
            elif now>0 and sec["d5"]>0: sec["rotation"]="Bullish leadership"
            elif now<0 and sec["d5"]<0: sec["rotation"]="Bearish leadership"
            else: sec["rotation"]="Mixed"
        sectors.sort(key=lambda x:x["relative5"] if x["relative5"] is not None else -999,reverse=True)
        from ..services.sector_service import classify_rotation
        # Shared sector-page classification, using only saved, date-matched inputs.
        for sec in sectors:
            indicator=query("sector indicators", "SELECT date,rsidiff90,rsidiff90_trusted,macd_hist FROM technical_snapshot WHERE symbol=? AND timeframe='1d' AND date<? ORDER BY date DESC LIMIT 1",(sec["symbol"],today.isoformat()))
            t=indicator[0] if indicator else {}
            diff=t.get("rsidiff90") if t.get("rsidiff90_trusted") and str(t.get("date",""))[:10]==sec["as_of"] else None
            sec.update(classify_rotation(sec["d5"],diff,"BEARISH" if (t.get("macd_hist") or 0)<0 else "BULLISH"))
            sec["rsi_diff"]=diff
            sec["leaders"]=[]
        # Rank positive outperformers against their own ETF on identical six closes.
        # The selected watchlist is the universe; never fetch a provider on page load.
        sector_members=query("rotation membership", "SELECT DISTINCT w.symbol,s.sector FROM watchlist_symbols w JOIN sector_cache s ON s.symbol=w.symbol WHERE w.watchlist_id=?",(wid,))
        aliases={"Financial Services":"Financials","Consumer Cyclical":"Consumer Discretionary","Consumer Defensive":"Consumer Staples","Basic Materials":"Materials","Health care":"Healthcare","Real estate":"Real Estate","Discretionary":"Consumer Discretionary","Staples":"Consumer Staples","Communication":"Communication Services"}
        sector_names={"XLK":"Technology","XLF":"Financials","XLV":"Healthcare","XLY":"Consumer Discretionary","XLP":"Consumer Staples","XLE":"Energy","XLI":"Industrials","XLB":"Materials","XLRE":"Real Estate","XLU":"Utilities","XLC":"Communication Services"}
        by_name={sector_names[x["symbol"]]:x for x in sectors}
        for member in sector_members:
            sec=by_name.get(aliases.get(member["sector"],member["sector"]))
            if sec is None or member["symbol"] in SECTORS or sec["d5"] is None: continue
            stock=price(member["symbol"])
            if len(stock["sessions"])<6 or stock["sessions"][:6]!=sec["sessions"][:6] or stock["d5"] is None: continue
            relative=round(stock["d5"]-sec["d5"],2)
            if stock["d5"]>0 and relative>0:
                sec["leaders"].append(dict(symbol=member["symbol"],return5=stock["d5"],relative5=relative,as_of=stock["as_of"]))
        for sec in sectors: sec["leaders"]=sorted(sec["leaders"],key=lambda x:(-x["relative5"],x["symbol"]))[:3]
        planrows=query("plan","SELECT plan_date,payload_json,updated_at FROM premarket_plans WHERE plan_date=?",(today.isoformat(),))
        plan=None
        if planrows:
            try: plan=dict(json.loads(planrows[0]["payload_json"]),updated_at=planrows[0]["updated_at"])
            except (ValueError,TypeError): errors["plan"]="Invalid saved payload"
        earnings=[]; focus=[]; saved=[]
        if symbols:
            ph=",".join("?" for _ in symbols)
            earnings=query("earnings","""SELECT e.symbol,next_earn_date,last_earn_date,last_surprise_pct,earn_reaction_pct,fetch_date FROM earnings_calendar e JOIN watchlist_symbols w ON w.symbol=e.symbol WHERE w.watchlist_id=? AND (next_earn_date BETWEEN ? AND ? OR last_earn_date BETWEEN ? AND ?) ORDER BY next_earn_date""",(wid,today.isoformat(),(today+timedelta(days=7)).isoformat(),(today-timedelta(days=7)).isoformat(),today.isoformat()))
            tech=query("technical",f"""SELECT t.symbol,t.date,t.close,t.ema13,t.ema50,t.rsidiff90,t.rsidiff90_trusted,t.macd_hist FROM technical_snapshot t WHERE t.symbol IN ({ph}) AND t.timeframe='1d' AND t.date=(SELECT MAX(z.date) FROM technical_snapshot z WHERE z.symbol=t.symbol AND z.timeframe=t.timeframe AND z.date<?)""",(*symbols,today.isoformat()))
            mapping={"Technology":"XLK","Financial Services":"XLF","Healthcare":"XLV","Consumer Cyclical":"XLY","Consumer Defensive":"XLP","Energy":"XLE","Industrials":"XLI","Basic Materials":"XLB","Real Estate":"XLRE","Utilities":"XLU","Communication Services":"XLC"}
            mapping.update({name:etf for etf,name in SECTORS.items()})
            sector_rows=query("sector membership",f"SELECT symbol,sector FROM sector_cache WHERE symbol IN ({ph})",symbols)
            membership={x["symbol"]:mapping.get(x["sector"]) for x in sector_rows}
            by_etf={x["symbol"]:x for x in sectors}
            for t in tech:
                c,e,f,r=t["close"],t["ema13"],t["ema50"],t["rsidiff90"]
                if not t["rsidiff90_trusted"] or any(v is None or not math.isfinite(v) for v in (c,e,f,r)): continue
                if (today-__import__("datetime").date.fromisoformat(t["date"][:10])).days>5: continue
                sec=by_etf.get(membership.get(t["symbol"]))
                if sec and sec["rotation"] in ("Bullish turn","Bearish turn","Bullish leadership","Bearish leadership"):
                    p=price(t["symbol"])
                    sign=1 if sec["rotation"].startswith("Bullish") else -1
                    if p["sessions"]==sec["sessions"]==spy["sessions"] and p["d5"] is not None and p["as_of"]==t["date"][:10]:
                        rs_sector=p["d5"]-sec["d5"]
                        rs_market=p["d5"]-spy["d5"]
                        if sign*rs_sector>0 and sign*rs_market>0 and sign*p["d5"]>0 and sign*(c-e)>0 and sign*r>0:
                            focus.append(dict(t,label=sec["rotation"]+" / "+("strong stock" if sign>0 else "weak stock"),sector=sec["symbol"],rs_sector=round(rs_sector,2),rs_market=round(rs_market,2),rotation_rank=2 if sec["rotation"].endswith("turn") else 1,extended=abs(r)>=20))
                            continue
                if abs(r)>=20: label="Extended / reversal watch"
                elif c>e>f and r>=10: label="Bullish momentum watch"
                elif c<e<f and r<=-10: label="Bearish momentum watch"
                else: continue
                focus.append(dict(t,label=label))
            focus.sort(key=lambda x:(x.get("rotation_rank",0),not x.get("extended",False),abs(x.get("rs_sector",0))+abs(x.get("rs_market",0)),abs(x["rsidiff90"])),reverse=True)
        # Previous completed trading session, using the cached SPY session date.
        previous_session=spy.get("as_of")
        previous_earnings=[]
        if members and previous_session:
            previous_earnings=query("previous earnings","SELECT e.symbol,e.last_earn_date,e.last_eps_actual,e.last_eps_estimate,e.last_surprise_pct,e.quarterly_metrics FROM earnings_calendar e JOIN watchlist_symbols w ON w.symbol=e.symbol WHERE w.watchlist_id=? AND e.last_earn_date=? ORDER BY e.symbol",(wid,previous_session))
            for item in previous_earnings:
                try: quarters=json.loads(item.pop("quarterly_metrics") or "[]")
                except (ValueError,TypeError): quarters=[]
                item["quarters"]=quarters
                def growth(key):
                    if len(quarters)<5: return None
                    a,b=quarters[0].get(key),quarters[4].get(key)
                    return (a-b)/abs(b)*100 if a is not None and b else None
                def bounded(v,scale):
                    return round(max(-100,min(100,v*scale))) if v is not None and math.isfinite(v) else None
                growth_values=[v for v in (growth("revenue"),growth("eps")) if v is not None]
                margin=None
                if len(quarters)>=5:
                    a,b=quarters[0].get("op_margin"),quarters[4].get("op_margin")
                    if a is not None and b is not None: margin=a-b
                item["dimensions"]=[None,bounded(sum(growth_values)/len(growth_values),4) if growth_values else None,None,bounded(item["last_surprise_pct"],5),bounded(margin,10),None]
                item["coverage"]=sum(w for w,v in zip((25,20,20,15,10,10),item["dimensions"]) if v is not None)
                # Do not publish a composite until the full six-axis model is populated.
                item["score"]=None
                item["outlook"]="Incomplete data"
                history=query("earnings quality","SELECT report_date,payload FROM earnings_quality_history WHERE symbol=? AND report_date<=? ORDER BY report_date DESC LIMIT 8",(item["symbol"],previous_session))
                if history and history[0]["report_date"]==previous_session:
                    try:
                        item.update(json.loads(history[0]["payload"]))
                        item["history"]=[dict(report_date=h["report_date"],**json.loads(h["payload"])) for h in history]
                        if len(history)>1:
                            prior=item["history"][1]
                            item["previous_dimensions"]=prior.get("dimensions")
                            if item["score"] is not None and prior.get("score") is not None and prior.get("version")==item.get("version"):
                                item["delta"]=item["score"]-prior["score"]
                    except (ValueError,TypeError,KeyError): errors["earnings quality"]="Invalid saved payload"
        past_earnings=[]; upcoming_earnings=[]
        start=(today-timedelta(days=7)).isoformat(); end=(today+timedelta(days=7)).isoformat()
        for event in earnings:
            last=str(event.get("last_earn_date") or "")[:10]
            upcoming=str(event.get("next_earn_date") or "")[:10]
            if start<=last<=today.isoformat(): past_earnings.append(dict(event,event_date=last))
            if today.isoformat()<=upcoming<=end: upcoming_earnings.append(dict(event,event_date=upcoming))
        past_earnings.sort(key=lambda x:(x["event_date"],x["symbol"]),reverse=True)
        upcoming_earnings.sort(key=lambda x:(x["event_date"],x["symbol"]))
    return jsonify(default_watchlist=default_id,past_earnings=past_earnings,upcoming_earnings=upcoming_earnings,earnings_window=dict(start=start,end=end),price_basis="completed_session_close",price_basis_label="Completed session closes; not live quotes",previous_session=previous_session,previous_earnings=previous_earnings,date=today.isoformat(),generated_at=datetime.now(ET).isoformat(),watchlists=lists,watchlist=wid,member_count=len(members),truncated=len(members)>500,markets=markets,sectors=sectors,plan=plan,earnings=earnings,focus=focus[:15],saved=saved,errors=errors)


@bp.get("/api/oi-levels")
def oi_levels():
    from ..services.command_oi import overview
    horizon = request.args.get("dte","7")
    mode = request.args.get("mode","latest")
    if horizon not in ("0","7","30") or mode not in ("latest","prior"):
        return jsonify(error="Invalid OI comparison"),400
    with closing(connection()) as con:
        con.execute("BEGIN")
        return jsonify(overview(con,datetime.now(ET),int(horizon),mode))


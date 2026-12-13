"""Run from repo root: python -m scripts.precompute_options_analytics --watchlist 1"""
import argparse
from collections import defaultdict
from datetime import date,timedelta
from oiapp.scanners import oi_buildup_scanner as scan
from oiapp.services import analytics_cache as ac

def compute(watchlist, days=30):
    con=scan._connect()
    try:
        ac.install_revision_tracking(con)
        ac.prune_derived_history()
        symbols=scan._watchlist_symbols(con,watchlist)
        if not symbols: raise ValueError("Empty watchlist")
        cutoff=(date.today()-timedelta(days=max(days+2,32)+4)).isoformat()
        iv_cutoff=(date.today()-timedelta(days=420)).isoformat()
        for offset in range(0,len(symbols),8):
            batch=symbols[offset:offset+8]
            sources={sym:ac.source_version(con,sym) for sym in batch}
            cached_oi=ac.read("oi",batch,cutoff,con)
            missing_oi=[sym for sym in batch if sym not in cached_oi]
            cached_flow=ac.read("flow_no_skew_v1",batch,cutoff,con)
            missing_flow=[sym for sym in batch if sym not in cached_flow]
            cached_iv=ac.read("iv",batch,iv_cutoff,con)
            missing_iv=[sym for sym in batch if sym not in cached_iv]
            oi=defaultdict(list)
            daily_rows=ac.daily_oi_rows(con,missing_oi,cutoff,compute=True)
            for row in (daily_rows if daily_rows is not None else scan._raw_oi_summary(con,missing_oi,cutoff)):
                oi[row["symbol"]].append(dict(row))
            prices=scan._load_price_cache(con,missing_flow,cutoff) if missing_flow else {}
            flow=scan._load_flow_snapshots(con,missing_flow,cutoff,prices) if missing_flow else {}
            iv=scan._load_option_iv_rank_contexts(con,missing_iv,iv_cutoff,compute=True) if missing_iv else {}
            for kind,values,start in (("oi",oi,cutoff),("flow_no_skew_v1",flow,cutoff),("iv",iv,iv_cutoff)):
                if values: ac.write(kind,values,start,sources,con)
            from oiapp.services.positioning_access import precompute
            for sym in batch:
                expiries=con.execute("SELECT DISTINCT expiration FROM options WHERE symbol=? AND expiration BETWEEN ? AND ? ORDER BY expiration",(sym,date.today().isoformat(),(date.today()+timedelta(days=45)).isoformat())).fetchall()
                for exp in expiries:
                    try:
                        precompute(con,sym,exp[0])
                        from oiapp.services.daily_expiry_access import daily_expiry_rows
                        daily_expiry_rows(con,sym,exp[0],compute=True)
                    except ValueError as exc:
                        print(f"Positioning skipped {sym} {exp[0]}: {exc}",flush=True)
            from oiapp.services.uae_access import cached_context, TIMEFRAMES
            for sym in batch:
                for tf in TIMEFRAMES:
                    try:
                        cached_context(con,sym,tf,compute=True)
                    except Exception as exc:
                        print(f"UAE skipped {sym} {tf}: {exc}",flush=True)
            print(f"Computed {min(offset+8,len(symbols))}/{len(symbols)} symbols",flush=True)
    finally:
        con.close()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--watchlist",type=int,required=True)
    parser.add_argument("--days",type=int,default=30)
    args=parser.parse_args()
    compute(args.watchlist,args.days)

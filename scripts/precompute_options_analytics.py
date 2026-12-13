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
        symbols=scan._watchlist_symbols(con,watchlist)
        if not symbols: raise ValueError("Empty watchlist")
        cutoff=(date.today()-timedelta(days=max(days+2,32)+4)).isoformat()
        iv_cutoff=(date.today()-timedelta(days=420)).isoformat()
        for offset in range(0,len(symbols),8):
            batch=symbols[offset:offset+8]
            sources={sym:ac.source_version(con,sym) for sym in batch}
            oi=defaultdict(list)
            for row in scan._raw_oi_summary(con,batch,cutoff):
                oi[row["symbol"]].append(dict(row))
            prices=scan._load_price_cache(con,batch,cutoff)
            flow=scan._load_flow_snapshots(con,batch,cutoff,prices)
            iv=scan._load_option_iv_rank_contexts(con,batch,iv_cutoff)
            for kind,values,start in (("oi",oi,cutoff),("flow",flow,cutoff),("iv",iv,iv_cutoff)):
                ac.write(kind,values,start,sources,con)
            from oiapp.services.positioning_access import precompute
            for sym in batch:
                expiries=con.execute("SELECT DISTINCT expiration FROM options WHERE symbol=? AND expiration BETWEEN ? AND ? ORDER BY expiration",(sym,date.today().isoformat(),(date.today()+timedelta(days=45)).isoformat())).fetchall()
                for exp in expiries:
                    try:
                        precompute(con,sym,exp[0])
                    except ValueError as exc:
                        print(f"Positioning skipped {sym} {exp[0]}: {exc}",flush=True)
            print(f"Computed {min(offset+8,len(symbols))}/{len(symbols)} symbols",flush=True)
    finally:
        con.close()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--watchlist",type=int,required=True)
    parser.add_argument("--days",type=int,default=30)
    args=parser.parse_args()
    compute(args.watchlist,args.days)

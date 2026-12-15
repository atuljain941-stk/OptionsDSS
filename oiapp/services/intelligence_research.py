"""Offline research. All model predictions remain shadow predictions."""
import math,json
from collections import defaultdict
from statistics import mean

def corr(a,b):
    if len(a)<10:return None
    x,y=mean(a),mean(b)
    den=math.sqrt(sum((v-x)**2 for v in a)*sum((v-y)**2 for v in b))
    return sum((u-x)*(v-y) for u,v in zip(a,b))/den if den else None

def discover(rows):
    out=[]
    for key in ("coverage","aligned","rolls","stress"):
        for symbol in ("ALL","SPY","QQQ","IWM"):
            group=[r for r in rows if symbol=="ALL" or r["symbol"]==symbol]
            out.append(dict(feature=key,symbol=symbol,n=len(group),correlation=corr([float(r[key]) for r in group],[int(r["correct"]) for r in group])))
    return out

def lead_lag(con):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='positioning_autopilot_checks'").fetchone():return []
    from datetime import datetime
    groups=defaultdict(list)
    for day,symbol,stamp,raw in con.execute("SELECT day,symbol,captured,payload FROM positioning_autopilot_checks ORDER BY day,symbol,captured"):
        p=json.loads(raw)
        if p.get("qualified") and p.get("price_move") is not None and p.get("net_15m") is not None:
            groups[day,symbol].append((datetime.fromisoformat(stamp).timestamp(),p["price_move"],p["net_15m"]))
    out=[]
    for lo,hi in ((5,20),(20,60),(60,120)):
        x=[];y=[];days=set()
        for (day,symbol),g in groups.items():
            for i,(t,p,f) in enumerate(g):
                later=next((v for v in g[i+1:] if lo*60<=v[0]-t<hi*60),None)
                if later:
                    x.append(f);y.append(later[1]-p);days.add(day)
        out.append(dict(lag_minutes=[lo,hi],n=len(x),days=len(days),correlation=corr(x,y),note="Irregular checkpoint intervals; exploratory, not causal"))
    return out

def models(rows):
    try:
        from sklearn.ensemble import HistGradientBoostingClassifier,RandomForestClassifier
    except ImportError:return {"status":"Install scikit-learn to enable shadow models"}
    days=sorted({r["day"] for r in rows})
    if len(days)<30:return {"status":"Awaiting 30 completed sessions"}
    def features(r):return [r["coverage"],int(r["aligned"]),r["rolls"],r["stress"],int(r["bias"]=="bullish")]+[int(r["symbol"]==s) for s in ("SPY","QQQ","IWM")]
    results={}
    for name,factory in (("gradient boosting",lambda:HistGradientBoostingClassifier(max_iter=40,max_leaf_nodes=7,random_state=42)),("random forest",lambda:RandomForestClassifier(n_estimators=60,max_depth=3,min_samples_leaf=10,n_jobs=1,random_state=42))):
        scores=[]
        for i in range(20,len(days),5):
            train=[r for r in rows if r["day"]<days[i]]
            test=[r for r in rows if r["day"] in days[i:i+5]]
            if len({r["correct"] for r in train})<2:continue
            m=factory();m.fit([features(r) for r in train],[int(r["correct"]) for r in train])
            for r,p in zip(test,m.predict_proba([features(r) for r in test])[:,1]):
                scores.append(dict(day=r["day"],symbol=r["symbol"],probability=float(p),correct=r["correct"]))
        chosen=[r for r in scores if r["probability"]>=.6]
        results[name]=dict(n=len(scores),selected=len(chosen),accuracy=mean(r["correct"] for r in chosen) if chosen else None,baseline=mean(r["correct"] for r in scores) if scores else None,brier=mean((r["probability"]-r["correct"])**2 for r in scores) if scores else None,days=len({r["day"] for r in scores}),predictions=scores)
    return {"status":"shadow only","models":results}

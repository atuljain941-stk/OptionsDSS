"""Observed flow metrics; missing minutes remain unknown."""
from datetime import datetime
from .delta_flow import ema


def enrich(rows, interval, state):
    stats = state.get("minute_notional", {})
    quality = state.get("minute_quality", {})
    cumulative = [0.,0.]
    segment = []
    for row in rows:
        t = int(datetime.fromisoformat(row["time"]).timestamp())
        keys = [str(k) for k in range(t,t+interval*60,60)]
        items = [stats[k] for k in keys if k in stats]
        counts = [quality[k] for k in keys if k in quality]
        seen = sum(v[0] for v in counts)
        row["classification_coverage"] = sum(v[1] for v in counts)/seen if seen else None
        if not items or row.get("call") is None or row.get("put") is None:
            segment = []
            continue
        p = sum(v["provider"] for v in items)
        m = sum(v["model"] for v in items)
        absolute = sum(v["absolute"] for v in items)
        cumulative[0] += p
        cumulative[1] += m
        row.update(provider_net=cumulative[0], model_net=cumulative[1],
                   bar_net=p+m, imbalance=100*(p+m)/absolute if absolute else None,
                   largest_trade=max(v["largest"] for v in items),
                   large_count=sum(v["large_count"] for v in items))
        segment.append(row["call"]+row["put"])
        row["flow_ema5"] = ema(segment,5)[-1]
        row["flow_ema13"] = ema(segment,13)[-1]
    state["flow_metrics"] = {"provider_net":cumulative[0],"model_net":cumulative[1],
                             "tracked_minutes":len(stats),
                             "large_count":sum(v["large_count"] for v in stats.values())}

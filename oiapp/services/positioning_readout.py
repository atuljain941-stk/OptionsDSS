"""Deterministic positioning readout from the same saved chain as the charts."""
from collections import defaultdict


def analyze(snapshots, expiries, now, before, summary, coverage, spot_sources):
    spot = summary.get("spot")
    levels = {m: defaultdict(float) for m in ("oi","gamma","delta")}
    changes = defaultdict(float)
    matched = 0
    current_count = 0
    prior_count = 0
    for exp in expiries:
        current = snapshots[exp,now]
        old = snapshots.get((exp,before),{})
        current_count += sum(c.get("oi") is not None for c in current.values())
        prior_count += sum(c.get("oi") is not None for c in old.values())
        for key, cell in current.items():
            for metric, values in levels.items():
                if cell.get(metric) is not None:
                    values[key] += abs(cell[metric])
            previous = old.get(key,{}).get("oi")
            if cell.get("oi") is not None and previous is not None:
                changes[key] += cell["oi"] - previous
                matched += 1
    def ranked(values, side, sign=1, limit=2, location=None):
        items = [(k,v) for (s,k),v in values.items() if s==side and v*sign>0
                 and (location is None or (spot and (k<=spot if location=="below" else k>=spot)))]
        return [{"strike":k,"value":v} for k,v in sorted(items,key=lambda x:x[1]*sign,reverse=True)[:limit]]
    walls = {m: {s: ranked(v,s) for s in ("c","p")} for m,v in levels.items()}
    nearby = {"put_below":ranked(levels["oi"],"p",location="below",limit=1),
              "call_above":ranked(levels["oi"],"c",location="above",limit=1)}
    additions = {s:ranked(changes,s) for s in ("c","p")}
    reductions = {s:ranked(changes,s,-1) for s in ("c","p")}
    net_change = {s:sum(v for (side,k),v in changes.items() if side==s) if matched else None for s in ("c","p")}
    flip = summary.get("gamma_flip")
    complete = all(coverage[m]["total"] and coverage[m]["available"]==coverage[m]["total"] for m in ("gamma","delta"))
    approximate = bool(spot_sources.get("prior_close_reference") or spot_sources.get("nearby_saved_quote") or any(v.get("model") for v in coverage.values()))
    net_g = summary.get("net_gamma")
    if net_g is None:
        regime = "Gamma regime unavailable"
    elif net_g < 0:
        regime = "Negative gamma proxy — expansion risk if dealer-sign assumption holds"
    elif net_g > 0:
        regime = "Positive gamma proxy — possible dampening if dealer-sign assumption holds"
    else:
        regime = "Balanced gamma proxy"
    flip_context = ("Above" if spot>flip else "Below" if spot<flip else "At")+" modeled gamma flip" if spot and flip else "Gamma flip unavailable"
    lower = nearby["put_below"][0]["strike"] if nearby["put_below"] else None
    upper = nearby["call_above"][0]["strike"] if nearby["call_above"] else None
    scenarios = []
    if upper is not None:
        scenarios.append(f"Upside: acceptance above {upper:g} with positive price/flow confirmation; call OI alone is not resistance.")
    if lower is not None:
        scenarios.append(f"Downside: acceptance below {lower:g} with negative price/flow confirmation; put OI alone is not support.")
    if lower is not None and upper is not None and lower<upper:
        scenarios.append(f"Range: {lower:g}–{upper:g} is an OI concentration zone, not a forecast; require stable price and volatility.")
    return {"bias":"Unconfirmed — OI and exposure do not identify opening buyer/seller",
            "regime":regime,"flip_context":flip_context,
            "confidence":"Partial Greeks" if not complete else "Estimated/reference inputs" if approximate else "Complete stored inputs",
            "walls":walls,"nearby":nearby,"additions":additions,"reductions":reductions,
            "net_change":net_change,"matched_contracts":matched,"current_contracts":current_count,"prior_contracts":prior_count,
            "scenarios":scenarios,
            "note":"Latest saved chain per expiry; changes compare only contracts present in both snapshots. Exposure is a call-positive/put-negative proxy, not signed trade flow or observed dealer inventory. No POP or directional probability inferred."}

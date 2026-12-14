"""Replay recorded snapshots without using future candles for signal decisions."""
from datetime import datetime
from .delta_flow_signals import assess
from .delta_flow_confluence import confluence


def replay(frames, interval):
    """Each frame must be an immutable contemporaneous API snapshot with captured_at.
    Later frames supply outcomes only. Close-to-close returns, not option P/L.
    """
    ordered=sorted(frames,key=lambda f:datetime.fromisoformat(f["captured_at"]).timestamp())
    signals=[]
    seen=set()
    for frame in ordered:
        now=datetime.fromisoformat(frame["captured_at"]).timestamp()
        state=frame["state"]
        rows=[r for r in frame["rows"] if datetime.fromisoformat(r["time"]).timestamp()+interval*60<=now]
        a=confluence(assess(rows,interval,state,now),rows,interval,state,now)
        if not a.get("confirmed") or not rows:
            continue
        key=(state.get("symbol"),state.get("expiry"),a.get("time"),a["direction"])
        if key in seen:
            continue
        seen.add(key)
        entry=rows[-1]["price"]
        if entry is None or entry<=0:
            continue
        sign=1 if a["direction"]=="bullish" else -1
        outcomes={}
        for minutes in (5,15,30):
            target=now+minutes*60
            candidates=[]
            for later in ordered:
                captured=datetime.fromisoformat(later["captured_at"]).timestamp()
                if captured<target or captured>target+interval*60+60 or later["state"].get("symbol")!=state.get("symbol") or later["state"].get("expiry")!=state.get("expiry") or later["state"].get("day")!=state.get("day"):
                    continue
                for r in later["rows"]:
                    end=datetime.fromisoformat(r["time"]).timestamp()+interval*60
                    if target<=end<=min(captured,target+interval*60) and r.get("price") is not None:
                        candidates.append((end,r["price"]))
            outcomes[str(minutes)]=sign*(min(candidates)[1]-entry)/entry*100 if candidates else None
        signals.append({"time":a["time"],"direction":a["direction"],"entry_close":entry,"forward_return_pct":outcomes})
    return signals

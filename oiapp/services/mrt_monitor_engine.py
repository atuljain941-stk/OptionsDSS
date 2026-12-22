"""Incremental stretch readings and causal price-action reversal detection.

No providers, database, orders, options, risk gates or background threads.
All candle indices denote close times. Swings become usable two bars later.
"""
from copy import deepcopy
import math

from .indicator_engines import TechnicalSeriesEngine

MINUTES = {"2m": 2, "5m": 5, "15m": 15, "30m": 30, "1h": 60,
           "2h": 120, "4h": 240, "8h": 480, "1d": 1440, "1w": 10080}
MAPPING = {"15m": "5m", "30m": "5m", "1h": "5m", "2h": "15m",
           "4h": "15m", "8h": "30m", "1d": "1h", "1w": "4h"}
TERMINAL = {"ENTRY TRIGGER", "EXPIRED", "INVALIDATED"}


def readings(bars, previous=None):
    """Seed once with the established engine's math; then update only new bars."""
    if bars.empty:
        raise ValueError("No completed candles")
    state = deepcopy(previous) if previous else None
    if not state:
        if len(bars) < 501:
            raise ValueError(f"Warming up: {len(bars)}/501 completed candles")
        close = bars.Close.astype(float)
        delta = close.diff()
        rsi = TechnicalSeriesEngine._rsi(close, 14)
        prev = close.shift()
        tr = __import__("pandas").concat([bars.High-bars.Low, (bars.High-prev).abs(),
                                         (bars.Low-prev).abs()], axis=1).max(axis=1)
        state = dict(last=bars.index[-1].isoformat(), count=len(bars), close=float(close.iloc[-1]),
                     fast=float(TechnicalSeriesEngine._ema(close, 13).iloc[-1]),
                     slow=float(TechnicalSeriesEngine._ema(close, 50).iloc[-1]),
                     gain=float(delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean().iloc[-1]),
                     loss=float((-delta).clip(lower=0).ewm(alpha=1/14, adjust=False).mean().iloc[-1]),
                     rsi=float(rsi.iloc[-1]), rsi90=float(TechnicalSeriesEngine._ema(rsi, 90).iloc[-1]),
                     atr=float(tr.ewm(alpha=1/14, adjust=False).mean().iloc[-1]))
    else:
        for b in bars.loc[bars.index > state["last"]].itertuples():
            x = float(b.Close)
            change = x-state["close"]
            state["gain"] += (max(change, 0)-state["gain"])/14
            state["loss"] += (max(-change, 0)-state["loss"])/14
            state["rsi"] = 100-100/(1+state["gain"]/(state["loss"] or 1e-9))
            state["rsi90"] += 2/91*(state["rsi"]-state["rsi90"])
            state["fast"] += 2/14*(x-state["fast"])
            state["slow"] += 2/51*(x-state["slow"])
            tr = max(b.High-b.Low, abs(b.High-state["close"]), abs(b.Low-state["close"]))
            state["atr"] += (tr-state["atr"])/14
            state.update(close=x, last=b.Index.isoformat(), count=state["count"]+1)
    a = state["atr"]
    snapshot = dict(bar=state["last"], price=state["close"], diff=state["rsi"]-state["rsi90"],
                    rsi14=state["rsi"], rsi_ema90=state["rsi90"],
                    price_atr=(state["close"]-state["fast"])/a if a else 0.,
                    gap_atr=(state["fast"]-state["slow"])/a if a else 0.,
                    price_pct=100*(state["close"]/state["fast"]-1),
                    gap_pct=100*(state["fast"]/state["slow"]-1))
    if not all(math.isfinite(v) for k, v in snapshot.items() if k != "bar"):
        raise ValueError("Invalid indicator reading")
    return state, snapshot


def developing_reading(state, candle):
    """Preview one unconfirmed candle from the closed state; never persist it."""
    if not candle:
        return None
    import pandas as pd
    b = pd.DataFrame([{k: candle[k] for k in ("Open", "High", "Low", "Close")}],
                     index=pd.DatetimeIndex([candle["bar"]]))
    if b.index[-1] <= pd.Timestamp(state["last"]):
        return None
    return readings(b, state)[1]


def direction(snapshot, cfg):
    """RSI is mandatory. Optional signed EMA distances use either/both logic."""
    d = snapshot["diff"]
    side = 1 if d <= -cfg["diff"] else -1 if d >= cfg["diff"] else 0
    if not side:
        return 0
    checks = []
    for name in ("price", "gap"):
        if cfg["use_"+name]:
            checks.append(-side*snapshot[name+"_"+cfg["unit"]] >= cfg[name+"_min"])
    if checks and not (all(checks) if cfg["stretch_mode"] == "both" else any(checks)):
        return 0
    return side


def candidate(symbol, tf, entry, snapshot, count, contract):
    return dict(symbol=symbol, tf=tf, entry_tf=entry, sign=snapshot["sign"], contract=contract,
                created=snapshot["bar"], source_count=count, original_diff=snapshot["diff"],
                state="WATCHING", last=None, level=None, swings_high=[], swings_low=[],
                source_bar=snapshot["bar"])


def advance(saved, bars):
    """Replay only unseen closes. Returns durable transitions, never order advice."""
    p = deepcopy(saved)
    if p["state"] in TERMINAL:
        return p, []
    events = []
    high, low = p["swings_high"], p["swings_low"]
    side = p["sign"]
    # Transform bearish prices into bullish coordinates to guarantee symmetry.
    values = [(b.Index.isoformat(), side*b.High if side > 0 else side*b.Low,
               side*b.Low if side > 0 else side*b.High, side*b.Close)
              for b in bars.itertuples()]
    for i, (stamp, hi, lo, close) in enumerate(values):
        if p["last"] and stamp <= p["last"]:
            continue
        p["last"] = stamp
        previous_close = p.get("previous_close")
        p["previous_close"] = close
        pivot_high = pivot_low = None
        if i >= 4:
            t, h, l, _ = values[i-2]
            if h > max(v[1] for v in values[i-4:i-2]) and h >= max(v[1] for v in values[i-1:i+1]):
                pivot_high = [t, h]
                high.append(pivot_high)
            if l < min(v[2] for v in values[i-4:i-2]) and l <= min(v[2] for v in values[i-1:i+1]):
                pivot_low = [t, l]
                low.append(pivot_low)
        del high[:-4]
        del low[:-4]
        if stamp <= p["created"]:
            if low:
                p["edge"] = min(low[-1][1], lo)
            continue
        p["edge"] = min(p.get("edge", lo), lo)
        event = None
        if p["state"] == "WATCHING":
            if len(high) >= 2 and high[-1][1] < high[-2][1]:
                p["level"] = high[-1][1]*side
            if (p["level"] is not None and previous_close is not None
                    and previous_close <= side*p["level"] < close):
                p.update(state="REVERSAL CONFIRMED", broken=stamp, base=p["edge"],
                         impulse=hi, trigger=None)
                event = "REVERSAL CONFIRMED"
        else:
            if close <= p["base"]:
                p["state"] = "INVALIDATED"
                event = "INVALIDATED"
            elif p["state"] == "REVERSAL CONFIRMED":
                # A swing confirmed after the break must actually occur after it.
                if pivot_low and pivot_low[0] > p["broken"] and pivot_low[1] > p["base"]:
                    impulse = max((v[1] for v in values if p["broken"] <= v[0] <= pivot_low[0]),
                                  default=p["impulse"])
                    p.update(state="RETEST HOLDING", pullback=pivot_low[1], trigger=impulse*side)
                    event = "RETEST HOLDING"
                else:
                    p["impulse"] = max(p["impulse"], hi)
            if p["state"] == "RETEST HOLDING":
                if close < p["pullback"]:
                    p.update(state="REVERSAL CONFIRMED", trigger=None)
                elif close > side*p["trigger"]:
                    p["state"] = "ENTRY TRIGGER"
                    event = "ENTRY TRIGGER"
        if event:
            events.append(dict(event=event, bar=stamp, price=close*side,
                               level=p.get("trigger") if event == "ENTRY TRIGGER" else p.get("level")))
        if p["state"] in TERMINAL:
            break
    return p, events

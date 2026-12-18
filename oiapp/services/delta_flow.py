"""Pure transaction-flow calculations; no startup jobs or database writes."""
import math
from datetime import datetime
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def number(value):
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None


def classify(side, price, bid, ask):
    """Provider aggressor or exact quote edge; inside spread stays unknown."""
    side = str(getattr(side, "value", side)).upper().split(".")[-1]
    if side in ("BUY", "SELL"):
        return (1 if side == "BUY" else -1), "provider"
    p, b, a = map(number, (price, bid, ask))
    if None in (p, b, a) or not 0 <= b < a or not b <= p <= a:
        return None, "unknown"
    if p == a:
        return 1, "quote_edge"
    if p == b:
        return -1, "quote_edge"
    return None, "midpoint" if p == (a+b)/2 else "unknown"


def signed_delta(sign, size, multiplier, delta, spot, kind):
    size, multiplier, delta, spot = map(number, (size, multiplier, delta, spot))
    if sign not in (-1, 1) or None in (size, multiplier, delta, spot):
        return None
    if min(size, multiplier, spot) <= 0:
        return None
    if kind == "call" and not 0 <= delta <= 1:
        return None
    if kind == "put" and not -1 <= delta <= 0:
        return None
    if kind not in ("call", "put"):
        return None
    return sign * size * multiplier * delta * spot


def session_date(timestamp):
    return datetime.fromtimestamp(timestamp, ET).date().isoformat()


def point_in_time(samples, timestamp, max_age):
    """Samples are (epoch seconds, value); never use a future observation."""
    eligible = [s for s in samples if 0 <= timestamp-s[0] <= max_age]
    return max(eligible, key=lambda s: s[0])[1] if eligible else None


def ema(values, period):
    result, last = [], None
    alpha = 2 / (period+1)
    for value in values:
        value = number(value)
        if value is None:
            result.append(None)
            continue
        last = value if last is None else alpha*value+(1-alpha)*last
        result.append(last)
    return result


def session_volume(event, now):
    """Only a cumulative Trade volume from the requested ET session qualifies."""
    stamp = number(getattr(event, "time", None))
    if stamp and stamp > 1e12:
        stamp /= 1000
    if not stamp or not 0 < stamp <= now.timestamp() or session_date(stamp) != str(now.date()):
        return None
    volume = number(getattr(event, "day_volume", None))
    return volume if volume is not None and volume >= 0 else None

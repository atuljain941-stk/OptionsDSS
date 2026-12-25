# Configurable mother/inside range and closed-candle breaks

Both timeframes are parameters. Default: weekly mother/inside setup and hourly
confirmation. The mother must be strong: its **high minus low** is at least
**1.5 times the mean high-low range of the 60 setup candles BEFORE it**.
The mother is excluded from that average. An exact 1.5x qualifies. Missing
baseline history or a zero average cannot qualify; no partial average is used.

## Queries

```text
MotherRange("bull_break", "1w", "1h", 52, 1, 1.5, 60)
MotherRange("bear_break", "1w", "1h", 52, 1, 1.5, 60)
```

Signature:

```text
MotherRange(field[, setupTF="1w", triggerTF="1h", maxBars=52, minInside=1, strength=1.5, avgBars=60])
```

| Parameter | Meaning |
| --- | --- |
| setupTF | Timeframe of mother, inside candles and strength baseline |
| triggerTF | Lower timeframe whose completed close confirms the break |
| maxBars | Maximum mother age in setup candles, 1–520; 52 weeks only when setupTF=1w |
| minInside | Minimum consecutive inside setup candles, 1–maxBars |
| strength | Minimum mother range / prior average range; default 1.5 |
| avgBars | Setup candles before the mother in the average, 1–520; default 60 |

Supported timeframes: `5m`, `15m`, `1h`, `2h`, `4h`, `1d`, `1w`, `1m`
(monthly), `3m` (quarterly). triggerTF must be lower than setupTF.

Daily setup / hourly trigger:

```text
MotherRange("bull_break", "1d", "1h", 52, 1, 1.5, 60)
```

Four-hour setup / 15-minute trigger, requiring at least two inside candles:

```text
MotherRange("bear_break", "4h", "15m", 52, 2, 1.5, 60)
```

Short form `MotherRange("bull_break", "1w", "1h")` uses all remaining
settings' defaults. Legacy numeric `MotherRange("bull_break", 52, 1)` still
uses weekly/hourly timeframes and now also applies the required 1.5x/60 filter.
Existing preset names remain stable for saved notifier references.

## Pattern and confirmation

Only a strong candle can begin a mother range. Retain that original strong
mother while each subsequent completed setup candle stays strictly below its
high and above its low. Later inside candles may expand beyond earlier inside
candles. An equal boundary or breach resets the mother; the replacement must
also meet the strength filter before it can be a new mother.

The MOST RECENT completed inside setup candle supplies the trigger high/low,
not the mother's boundaries. A mother at 120/80 followed by inside candles at
112/90 then 115/85 keeps mother 120/80 and alerts on 115/85.

Bullish requires prior trigger close <= inside high and latest completed
trigger close > that SAME inside high; bearish is the mirror. Wicks, equal
closes, and remaining outside on later candles do not qualify. Context is
frozen for the containing setup bucket, including its final trigger candle;
this avoids Friday/period-close rollover and future data. Shift/Lookback step
completed triggerTF candles and replay their corresponding setup context.
Gaps cannot count as consecutive setup candles or baseline observations.

## Results and in-app help

Two built-in queries are seeded with result columns when Scanner Builder
initializes. No Signal Notifier source is created or enabled. Both in-app
function references document the parameters, fields and copyable examples.
Result fields include mother high/low, latest inside high/low, inside count,
mother range, prior average range, mother/average multiple, setup/trigger TF,
confirmation close/time, candle labels, event ID and input status.

All fields are cached once per symbol/settings/replay offset. The function
uses only supplied OHLC snapshots and does no provider IO, database writes,
OI collection, indicator computation or order execution.

## Signal Notifier

Select the two preset queries or save custom timeframe variants. Choose your
watchlist and bullish/bearish labels. Set **Refresh before run ON**, a
**60-second scan interval**, the desired regular/extended run window, and
matching candle session. The app/notifier must run; no browser page must stay
open. A successful scan after a close can alert within the polling interval
plus provider/processing latency; this is not an exchange push guarantee.
The existing one-alert-per-symbol-per-day suppression still applies across
sources. New event IDs do not change that policy.

Intraday candles follow the configured source session. Daily, weekly, monthly
and quarterly setup candles use US-equity regular sessions. The NYSE calendar
handles holidays, early closes and DST. Intraday native grids are anchored to
the session open; mismatched, missing or stale latest trigger buckets fail
closed. Final shortened session buckets count at their actual close. These
are equity/ETF sessions, not overnight futures sessions.

With refresh-before-run, requested 5m/15m frames use fresh native candles via
the existing market-data adapter, cached once per symbol/timeframe in that
prepared scan item. They are never synthesized from hourly or monthly data.
No global cache purge, new background collector or scheduled job is added.

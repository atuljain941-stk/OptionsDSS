# Trend pullback scanner

`TrendPullback` detects continuation from a recent higher low (bull) or lower high (bear). `EarlyWMReversal` remains the initial W/M reversal detector.

## Queries

```text
TrendPullback("bull")
TrendPullback("bear")
```

These inherit Scanner Builder's selected timeframe. Save separate scanners/Signal Notifier sources for each watchlist and timeframe. Existing source refresh/session/candle-close controls apply; adding this primitive does not enable alerts or collectors.

Full signature:

```text
TrendPullback(side, timeframe, lookback, maxSwingAge, recentBars, pivotBars, minSwingATR)
TrendPullback("bull", "selected", 60, 2, 1, 1, 0.5)
TrendPullback("bear", "1h", 60, 2, 1, 1, 0.5)
```

Defaults: bull, selected timeframe, 60-bar structure window, maximum swing age 2, signal window 1, pivot confirmation 1, minimum leg size 0.5 times local average true range. Set the last argument to 0 to disable the noise filter.

## Structure and entry

Bull requires three successively higher swing lows and two rising intervening swing highs. Bear requires three lower swing highs and two falling intervening swing lows. This distinguishes a developing trend from the initial W/M reversal.

The latest swing candle's high (bull) or low (bear) is frozen as the trigger. The first completed close strictly beyond it qualifies while the swing remains intact and recent. A wick alone does not qualify. A given pivot triggers once; a subsequent qualifying pullback can produce another signal.

Pivots require unique extremes with `pivotBars` completed candles on both sides. Simultaneous high/low outside-bar pivots are skipped because OHLC does not establish intrabar order. No future candles are read, and signals are never backdated to the pivot.

## The two age settings

- `maxSwingAge=2`: the actual higher-low/lower-high candle must be no more than two completed bars old at evaluation. This includes pivot-confirmation delay; it must be at least `pivotBars`.
- `recentBars=1`: confirmation must occur on the latest completed candle. Use 2 to include the previous completed candle, subject to the swing-age limit.
- `lookback=60`: how far back to find the trend structure, not the alert age.

For example, permit a swing up to five bars old but a turn within the last two bars:

```text
TrendPullback("bull", "selected", 60, 5, 2)
```

## Inspection and history

```text
TrendPullbackInfo("swing_age", "bull")
TrendPullbackInfo("trigger_level", "bull")
TrendPullbackInfo("status", "bear")
```

Other fields include `previous_swing`, `older_swing`, `swing_price`, `swing_time`, `confirmed_at`, `confirmation_age`, `trend_extreme`, `previous_trend_extreme`, `entry`, `signal_time`, `signal_age`, `event_id`, and `data_status`. Match reasons include structure, trigger, swing age and signal time.

The primitive supports price-only historical replay and Shift. Selected timeframe follows the backtest entry timeframe; explicit timeframes override it. Warmup includes structure, recency and pivot-confirmation needs. Candle completion follows the existing session/calendar handling. Missing or invalid data does not create a signal.

Only existing OHLC candles are used, with an optional local true-range filter. There are no new network fetches, stored raw streams, or scheduled jobs.

Verification: `python tests/trend_pullback_regression.py` plus the existing early W/M and scanner timeframe regressions. Tests use synthetic candles, not live brokerage data.

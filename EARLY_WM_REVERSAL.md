# Early second-bottom / second-top reversal turn

```
EarlyWMReversal("bull", "selected", 60, 1)
EarlyWMReversal("bear", "2m", 60, 1)
```

This is the turn from the **second bottom/top itself**, not an additional pullback after a completed W/M. It deliberately does not wait for the full neckline breakout.

Bullish sequence: an initial downswing makes the first low strictly below the preceding confirmed swing low; a rebound forms the intervening high (neckline); the second low is strictly higher than the first. Once that second low is a confirmed pivot, the earliest eligible completed close above the **second-low candle's high** creates the signal. Bearish is the mirror: first high above the preceding confirmed swing high, intervening low, strictly lower second high, and a close below the **second-high candle's low**. The first rebound may already break the previous swing; that does not exclude the setup.

Pivots are unique high/low fractals using `pivotBars` closed candles on each side. They are only usable after the right-side confirmation candles close. Outside bars that would establish both high and low pivots are skipped because their intrabar order is unknown. Consecutive same-kind pivots retain the more extreme point. The prior lower-low/higher-high requirement filters routine continuation pullbacks after the initial reversal. The detector examines the latest causal alternating structure within its bounded lookback; it is not an exhaustive fit of every possible W/M.

The frozen trigger cannot roll forward to chase price. A wick through it is insufficient. A breach of the second pivot before the entry or an expired wait cancels the setup. The signal is dated at the actual confirmation candle close; it is never backdated to the pivot. Each second-pivot setup is consumed once. This is an early price turn and can fail or remain a bounce; it is not proof that a sustained trend has begun.

Positional arguments:

| Argument | Default | Meaning |
|---|---|---|
| side | bull | bull/bear; bullish/long and bearish/short aliases accepted |
| timeframe | selected | Scanner Builder dropdown; an explicit timeframe overrides it |
| lookback | 60 | Maximum initial-structure window, 10–500 candles |
| recentBars | 1 | Search signals on the latest N completed candles, 1–100; 1 is a fresh close |
| pivotBars | 1 | Fractal candles per side, 1–5; larger values delay confirmation |
| minSwingATR | 0.5 | Each structure leg must span this multiple of 14-bar mean true range measured at the second pivot; 0 disables the OHLC noise filter; maximum 5 |
| maxWait | 5 | Eligible completed candles starting with pivot confirmation, 1–20 |

Only four arguments are normally needed. Example with advanced defaults written explicitly:

```
EarlyWMReversal("bull", "selected", 60, 1, 1, 0.5, 5)
```

`EarlyWMReversalInfo(field, ...same settings...)` exposes `first_pivot`, `second_pivot`, `second_pivot_time`, `neckline`, `trigger_level`, `entry`, `signal_time`, `signal_age`, `before_neckline`, `event_id`, `status`, `data_status`, `timeframe`, `direction`, `atr_at_pivot` and `engine_version`. Repeated fields reuse the same per-context result. `before_neckline` indicates whether entry precedes a full neckline break. No stop, target or RR is imposed.

The built-in catalog includes **Early W Higher-Low Turn** and **Early M Lower-High Turn**. Load one in Scanner Builder, select the watchlist/timeframe, Save/Update, and link the saved scanner to a Signal Notifier source. Existing source timing, master switches, Telegram settings and deduplication apply; this primitive enables no jobs or sends by itself. Match reasons include the two pivot prices, frozen trigger, close, neckline and event time for alert commentary. Larger recentBars intentionally find older signals; use 1 for fresh-close alerts.

Only already-loaded OHLC is used. No price/volume provider calls or OI, GEX, RSI, MACD or EMA calculations are added. The small optional true-range calculation is local OHLC arithmetic. Existing price-action completed-candle/calendar rules apply. Historical replay is causal and requests a bounded setup/recent-window warmup; missing history can still make a symbol unavailable.

Tests: `python tests/early_wm_regression.py` covers mirrors, early-before-neckline entry, strict higher/lower pivots, wick/equality rejection, invalidation, frozen levels, expiry, no repeat, recent-window/Shift, pivot delay, prefix causality, forming bars, native completion, all timeframe routes, price-only replay and alert explanations.

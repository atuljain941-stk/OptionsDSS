# Weekly / Daily bias → 1H sweep + CISD

This is a price-action screen, not a measured win probability. It identifies
setups matching the specified framework; profitability needs forward testing.
The new `MTFSweepCISD` Scanner Builder function is required. Older app versions
do not support this name. No scheduler, alerts or orders are enabled by this change.

## Paste into Scanner Builder

Both aligned directions, fresh confirmations only (price-only; weekly context is derived from Daily history):

```text
MTFSweepCISD("match", 20, 5, 0, 0, 0, 0.05)
```

Bullish only:

```text
MTFSweepCISD("match", 20, 5, 0, 0, 0, 0.05)
AND MTFSweepCISD("direction") = "Bullish"
```

Bearish only:

```text
MTFSweepCISD("match", 20, 5, 0, 0, 0, 0.05)
AND MTFSweepCISD("direction") = "Bearish"
```

Require an MSS/structure break confirmed by the CISD close:

```text
MTFSweepCISD("match", 20, 5, 0, 1, 0, 0.05)
```

Allow a Daily direction opposed to Weekly, with a counter-trend warning:

```text
MTFSweepCISD("match", 20, 5, 0, 0, 1, 0.05)
```

New alignment alert condition (preparation only):

```text
MTFSweepCISD("new_alignment")
```

Aligned liquidity raid awaiting CISD:

```text
MTFSweepCISD("aligned") AND MTFSweepCISD("pending_sweep")
```

Choose the built-in **MTF Weekly-Daily Sweep CISD - Aligned** scanner and its
**Weekly-Daily Sweep CISD** column template. Variants for MSS, counter-trend,
new alignment and sweep watch are included. Counter-trend/MSS recipes use
matching settings in their result columns. When customizing settings, use
the same settings for every result-column expression; the columns are evaluated
independently and cannot infer parameters from a different expression.

## Parameters

```text
MTFSweepCISD(field, lookback, sweepWindow, signalAge, requireBOS, allowCountertrend, bufferPct)
```

| Parameter | Default | Meaning |
| --- | --- | --- |
| `field` | Required | Output to filter/display; see below. |
| `lookback` | 20 | Prior completed Daily/1H bars used for range and swing references; allowed 5–100. |
| `sweepWindow` | 5 | Maximum completed 1H bars from a liquidity raid to CISD; allowed 1–20. |
| `signalAge` | 0 | Maximum age of the CISD in completed 1H bars. Zero means the latest completed candle only. |
| `requireBOS` | 0 | 1 requires a break of a pre-sweep confirmed swing by the CISD close. |
| `allowCountertrend` | 0 | 1 permits Weekly/Daily opposition. Neutral Weekly remains excluded. |
| `bufferPct` | 0.05 | Percent beyond the sweep extreme for invalidation; 0.05 means five basis points. Must be >0 and <=2. |

These are positional numeric arguments, not named-argument syntax. `Shift`
or `Lookback` around this function advances through completed **1H** evaluations,
and reconstructs Daily/Weekly context at each earlier evaluation time.

## Exact interpretation

The older candle is A and the newer completed candle is B, on both Weekly
and Daily:

| Pattern | Conditions |
| --- | --- |
| Bullish continuation | A and B bullish; B close > A high. |
| Bullish reversal | A bearish, B bullish; B close > A low. |
| Bearish continuation | A and B bearish; B close < A low. |
| Bearish reversal | A bullish, B bearish; B close < A high. |

Dojis, equal boundary closes and unmatched patterns are Neutral. Daily can
therefore be Neutral too; it is never forced into a directional label. These
reversal rules intentionally allow closes inside the older candle's range.

Weekly bars are derived from completed Daily candles and held back until the
exchange's last session close for the week, including holiday/early-close
weeks. The 1H trigger uses regular-session, session-aligned completed candles.
The final session slot can be shorter than one hour. Missing/stale/misaligned
input candles fail the entry filter rather than being filled with invented OHLC.

A raid strictly exceeds a prior high or low; touching is insufficient. Eligible
references are the prior day's high/low, recent Daily/1H range extremes, and
confirmed 1H swing pivots. Current candles are excluded from reference windows.
A pivot needs two completed candles on each side and must be confirmed before
the sweep. Prefer a prior-day reference, then a confirmed swing, when several
levels are swept together.

For a long, freeze the open of the first bearish candle in the contiguous
bearish delivery run into the low raid. Reverse this for shorts. A doji ends
a delivery run. A reversal-bodied raid can use the immediately preceding
opposing run. A new raid replaces an unconfirmed anchor. CISD requires an
actual close crossing that frozen open; a wick, touch, or a later close already
beyond it does not trigger again. The sweep candle itself may confirm when its
wick raids liquidity and its close crosses the preceding delivery-run open.

Bias alignment must already be known at the CISD close. Later Daily/Weekly
candles cannot retroactively qualify an earlier entry. The invalidation uses
the extreme of the delivery/sweep sequence through confirmation, plus the
configured buffer. Later stop/target touches resolve that signal; both on one
bar are labeled ambiguous. This is an observation, not position management.

The target is the nearest known opposing reference ahead of the confirmation
close. If none exists, target/RR remain unavailable. `rr` uses the CISD close;
`current_rr` uses the latest completed 1H close, **not a live executable quote**.
Both are underlying-price ratios, not option-spread RR. Low/unknown RR never
suppresses an otherwise qualified confirmation. There is no calibrated POP.

## Result columns and chart references

Use `MTFSweepCISD("field")` for any of these fields, or repeat the full settings. Run from cached Daily/1H history and refresh missing price history separately; missing history does not become a signal:

| Fields | Meaning |
| --- | --- |
| `weekly_bias`, `daily_bias` | Bullish / Bearish / Neutral. |
| `weekly_pattern`, `daily_pattern` | The exact matched two-candle pattern. |
| `alignment`, `aligned`, `direction`, `warning` | Context and counter-trend warning. |
| `cisd_triggered`, `cisd_direction`, `status`, `trigger_time` | Confirmation direction/time and current observation state. |
| `sweep_level`, `sweep_kind`, `sweep_extreme` | Liquidity reference and sweep extreme. |
| `cisd_level`, `delivery_start` | Frozen first delivery-candle open and its start. |
| `entry`, `invalidation`, `target`, `target_kind` | Entry reference, structural invalidation and known opposing target. |
| `rr`, `current_rr`, `rr_warning`, `signal_age` | Advisory underlying RR and bar age. |
| `structure_break`, `structure_level` | Optional pre-sweep swing confirmation. |
| `weekly_high`, `weekly_low`, `daily_high`, `daily_low` | Latest completed HTF reference levels for a chart consumer. |
| `new_alignment`, `alignment_event_id`, `event_id` | Stable event conditions/identities. |
| `last_completed_close`, `last_completed_at`, `data_status` | Price-reference timing and coverage health. |

The scanner returns these levels; it does not add a TradingView/Pine indicator
or automatically plot them onto the app's chart. Exported levels can feed an
indicator/chart overlay. Select the saved scans in Signal Notifier to configure
opt-in interval alerts. Its existing delivery/deduplication policy still applies;
event IDs are exposed for integrations and do not themselves send alerts.

## Verification

Run `python tests/mtf_sweep_cisd_regression.py`. The synthetic tests cover exact
bias rules, bullish/bearish symmetry, wick/touch rejection, first-open anchors,
counter-trend filters, causal MSS, forming candles, historical context, signal
age, invalidation, low-RR retention, query parsing, result columns and per-symbol
memoization. Tests do not connect to brokers or start background scans.

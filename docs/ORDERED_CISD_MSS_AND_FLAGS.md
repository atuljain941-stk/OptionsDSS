# Ordered CISD then MSS and corrected pole/flag primitives

Open Scanner Builder after pulling `fix/tastytrade-summary-collection` and
restarting the app. New presets are seeded when Scanner Builder initializes:

- CISD then MSS - Bullish 1H
- CISD then MSS - Bearish 1H
- CISD Only - Bullish 1H
- CISD Only - Bearish 1H
- Bull Flag Breakout - Maximum 50 Percent
- Bear Flag Breakdown - Maximum 50 Percent

Existing custom result columns are preserved. Scanning uses existing OHLC
snapshots and the price-only execution path. No new provider requests inside
the pattern engine, scheduler, orders, credentials, or database rebuilds.

## CISD strictly followed by MSS

```text
CISDThenMSS("bull", "1h", 20, 5, 0, 2, true)
```

```text
CISDThenMSS("bear", "4h", 20, 5, 0, 2, true)
```

Either direction on one timeframe:

```text
CISDThenMSS("bull", "15m", 20, 5) OR CISDThenMSS("bear", "15m", 20, 5)
```

Arguments, in order:

| Argument | Default | Meaning |
|---|---|---|
| side | `"bull"` | `bull`/`bullish`/`long` or `bear`/`bearish`/`short` |
| timeframe | `"1h"` | One of the scanner-supported timeframes below |
| lookback | 20 | Maximum age of delivery anchor and confirmed structure pivot, 5–500 bars |
| maxWait | 5 | MSS must close 1 through this many bars AFTER CISD, 1–100 |
| signalAge | 0 | Accept MSS within this many completed bars of the latest completed bar, 0–100 |
| pivotBars | 2 | Strict pivot needs this many lower highs / higher lows on each side, 1–10 |
| requireMSS | true | `true` waits for later MSS; `false` confirms CISD alone. `1`/`0` also accepted. |

MSS need not be the very next candle. With maxWait=5 it can occur on any
of the first through fifth completed candles after CISD. To allow ten,
set maxWait to 10.

CISD only, on any supported timeframe:

```text
CISDThenMSS("bull", "1h", 20, 5, 0, 2, false)
CISDThenMSS("bear", "4h", 20, 5, 0, 2, false)
```

In CISD-only mode no confirmed pivot or MSS is required; maxWait and
pivotBars do not filter the CISD signal. `signalAge` counts from CISD,
entry is its close, and `mss_time` stays empty. The same frozen wick
invalidation applies. A new valid CISD supersedes the previous CISD-only
event. Match and info expressions must use the same requireMSS setting.

For bullish CISD, a completed close must cross above the OPEN of the first
bearish candle in an opposing delivery run. Bearish CISD mirrors that rule.
A doji ends a consecutive run. A run beginning outside loaded data cannot
supply a known anchor. This primitive does not require a liquidity sweep,
Weekly/Daily bias, volume condition, or RR threshold.

At CISD, freeze the most recent causally confirmed swing high (bull) or low
(bear). A pivot is eligible only when its right-side confirmation candles
have already closed. A structure level already closed through after that
pivot, or reached on the CISD close itself, cannot qualify as a later MSS.
There must then be a strictly LATER completed close crossing the frozen
level. Wicks and equality do not qualify. Levels discovered later cannot
retroactively create a sequence.

Invalidation is the wick low from delivery start through CISD (bull), or
the wick high (bear). A touch/breach cancels the sequence, including when
the same candle also closes through MSS. The frozen level never moves.
A pending sequence times out after maxWait; pending sequences are not
overwritten by another CISD. A completed sequence can be superseded by a
new valid CISD. Signal age counts from MSS; a subsequent stop breach
invalidates a previously confirmed signal. There is no target/exit model.

The earlier `MTFSweepCISD` function keeps its distinct W/D -> 1H contract:
its optional structure check is by the CISD trigger, not this strict
later-MSS sequence. Both remain available.

### Result columns

Use the seeded presets, or add individual expressions with identical settings:

```text
CISDThenMSSInfo("cisd_level", "bull", "1h", 20, 5, 0, 2)
CISDThenMSSInfo("structure_level", "bull", "1h", 20, 5, 0, 2)
CISDThenMSSInfo("mss_time", "bull", "1h", 20, 5, 0, 2)
```

Fields: `match`, `status`, `direction`, `cisd_level`, `structure_level`,
`invalidation`, `cisd_time`, `mss_time`, `entry`, `signal_age`, `event_id`,
`last_completed_at`, `data_status`, `engine_version`. Entry is the underlying
MSS close (or CISD close in CISD-only mode), not an option fill. Times are timezone-qualified completion times.
Query and result columns reuse one calculation per symbol/settings/shift.
Event IDs identify side and sequence; combine with symbol/timeframe when
deduplicating across a watchlist. No learning or success probability is inferred.

## Corrected bullish and bearish flags

```text
IsBullFlag(8, 10, 5, 50, "1d")
```

```text
IsBearFlag(8, 10, 5, 50, "1d")
```

Defaults remain `(15, 10, 8, 50, "1d")`. Underscore aliases still work.
Settings are minimum directional pole percentage, pole bars (2–500), flag
bars (2–100), maximum retracement percentage (>0 and <=50), timeframe.
Limits above 50 are explicit validation errors; stricter limits are allowed.

The chronological windows are **pole -> flag -> separate signal candle**.
Pole percentage is first OPEN to last CLOSE. Pole range is highest HIGH
minus lowest LOW over the pole window. Flag retracement includes all wicks:

- Bull: flag low >= pole high - range * limit/100.
- Bear: flag high <= pole low + range * limit/100.

An actual pullback/rebound is required. The signal candle's opposite wick
must also respect the same limit. Exactly 50% is allowed. Bull requires a
completed CLOSE strictly above flag HIGH; bear requires one strictly below
flag LOW. The breakout candle is excluded from the flag window, fixing the
previous impossible self-comparison. First-open pole measurement and wick
checks intentionally change the old close-only semantics.

These are bounded fixed-window screens, not fitted parallel trend channels
or variable-length pole/flag searches. An upward 100 -> 120 range has a 110
50% floor; a downward 120 -> 100 range has a 110 ceiling. RR is not a filter.

## Timeframes, completion, and operating limits

Supported: `5m`, `15m`, `1h`, `2h`, `4h`, `1d`, `1w`, `1m`, `3m`.
In this app **1m means monthly and 3m means quarterly**, not minute bars.
Change the literal timeframe in the query; there is no forced W/D alignment.

Both primitives filter native snapshots to completed bars with the existing
NYSE calendar. Intraday bucket starts are closed at start+duration or session
close, whichever is earlier; this handles early closes and the app's native
2H/4H resampling labels. Daily closes use session close; Weekly, Monthly and
Quarterly closes use the last scheduled session in their labelled period.
Shift/Lookback count completed bars for these functions. No manual offset is
needed to avoid the newest forming candle. Native historical buckets are
consumed as supplied; missing source constituents cannot be reconstructed.

Completion assumes regular-session US equity data and the scanner's native
bar labels. It is not an exchange-agnostic calendar implementation. Data
status validates completed OHLC/timestamps, not provider freshness or full
session/constituent coverage. Check `last_completed_at` against expected
session activity; an old cache can produce a match relative to its last bar.
Duplicate, unordered, missing or malformed OHLC inputs fail closed.

Sequence replay is bounded to at least 500 bars, enlarged for requested
settings. Events outside that retained history are not recovered. Tests
use synthetic prices and temporary databases, not live quotes or a deployed
instance. No measured profitability or calibrated win probability is claimed.

Run `python tests/price_action_patterns_regression.py` for focused checks;
the GitHub regression workflow also runs all existing seven suites, Python
compile and JavaScript syntax checks. Scan-run persistence remains the
existing Scanner Builder save/run mechanism.

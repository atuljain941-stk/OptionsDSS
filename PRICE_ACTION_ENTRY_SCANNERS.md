# Six price-action entry scanners

These are closed-candle setup -> lower-timeframe confirmation queries for
Scanner Builder / Signal Notifier. They use OHLC only. No OI, GEX, volume,
indicator, AI gate or automatic RR target/stop is required by these primitives.
A lower-timeframe invalidation can improve the planned entry geometry; it does
not establish a positive expectancy or guarantee a better realized return.

## Copyable queries

| Pattern | Bullish | Bearish |
| --- | --- | --- |
| Failed break, reclaim, structure confirmation | `PriceActionEntry("match", "reclaim", "bull", "15m", "2m")` | `PriceActionEntry("match", "reclaim", "bear", "15m", "2m")` |
| Breakout, first retest, confirmation | `PriceActionEntry("match", "break_retest", "bull", "15m", "2m")` | `PriceActionEntry("match", "break_retest", "bear", "15m", "2m")` |
| Strong impulse, inside consolidation, break/retest | `PriceActionEntry("match", "impulse_inside", "bull", "15m", "2m")` | `PriceActionEntry("match", "impulse_inside", "bear", "15m", "2m")` |

Six corresponding built-in presets beginning with **PA** are seeded when
Scanner Builder initializes. All have explicit setup and entry timeframes and
result columns. Custom result-column edits are preserved on reseeding.
No Signal Notifier source is created/enabled automatically.

Change the timeframe pair, for example:

```text
PriceActionEntry("match", "reclaim", "bull", "1d", "1h")
PriceActionEntry("match", "break_retest", "bear", "4h", "15m")
PriceActionEntry("match", "impulse_inside", "bull", "1w", "1h")
```

Supported: 2m, 5m, 15m, 1h, 2h, 4h, 1d, 1w, 1m (monthly), 3m (quarterly).
Entry TF must be strictly lower than setup TF. 2m/5m/15m prices are native
candles through the existing market-data adapter, never interpolated from
coarser candles. Use **Refresh before run ON** for current source data.

## What confirms

Bearish rules are the exact price-mirrored versions of these bullish rules.

### Failed breakdown / reclaim

A completed setup candle trades strictly below the prior `levelBars` setup lows
and closes back above that frozen support. After the setup is available, entry
candles must form a three-bar pivot low: the middle low is below both neighbors,
but above the setup's sweep low and within `retestPct` of support. A completed
entry close must then cross above the pre-pivot entry candle's high and support.
That crossing may occur on the pivot's confirming right-hand candle or later.
The setup extreme cannot have been lost. The confirmed pivot low is structural
invalidation. An initial wick below support is not an entry.

### Breakout / first retest

A completed setup candle closes above the prior `levelBars` setup highs. After
that close, the first entry candle overlapping the tolerance zone and closing
at/above the level freezes its high and low. A LATER entry candle must close
through that retest high. Losing the level by more than the tolerance or
undercutting the first retest low invalidates this sequence. The first retest
low is structural invalidation. A breakout or retest by itself is not a signal.

### Impulse / inside / entry break and retest

A directional setup mother has range >= `strength` times the mean high-low
range of the previous `avgBars` setup candles, excluding the mother. Its body
is at least 50% of range and close is in its directional outer quarter. Keep
that original strong mother across at least `minInside` strictly inside setup
candles; the consolidation's wick retracement must be <= `maxRetracePct` of
the mother's range. Later inside candles may expand relative to earlier ones.

The MOST RECENT completed inside candle supplies the entry level. An entry
close must cross it, a LATER entry candle must retest/hold it, and a STILL LATER
close must break the retest extreme. New setup candles supersede an unbroken
inside reference; after its first entry break the reference is frozen. The
retest extreme supplies invalidation. A mother boundary still ahead of entry
is an obstacle, not evidence that the whole mother range has been cleared.

## Parameters

```text
PriceActionEntry(field[, pattern="reclaim", side="bull", setupTF="15m", entryTF="2m",
                 levelBars=20, maxWait=12, retestPct=0.10, strength=1.5,
                 avgBars=60, minInside=1, maxRetracePct=50])
```

| Parameter | Meaning |
| --- | --- |
| field | `match` for the alert query; output fields below for columns |
| pattern | `reclaim`, `break_retest`, `impulse_inside` |
| side | `bull` or `bear` |
| setupTF / entryTF | Higher setup and lower confirmation candles |
| levelBars | Prior setup candles defining support/resistance; maximum mother age for impulse (2–520) |
| maxWait | Completed entry candles after setup availability allowed for confirmation (3–200) |
| retestPct | Price-zone tolerance in PERCENT: 0.10 is 0.10%, not 10% (0–5) |
| strength / avgBars | Impulse mother range >=1.5x prior-60 setup average range by default; positive strength, 1–520 average bars |
| minInside | Required inside setup candles for impulse (1–levelBars) |
| maxRetracePct | Maximum impulse-consolidation wick retracement, default 50% (>0–100) |

Reclaim and breakout–retest ignore the impulse-only strength/inside settings.
There is no hidden minimum RR, target projection or option recommendation.

## Confirmation and data rules

- A setup must be COMPLETED before entry bars are eligible. An entry bar that
  started before setup completion cannot be used as a fully informed child,
  including non-divisible pairs such as 15m/2m.
- `match` is true only at the first confirming entry close. Staying beyond a
  level does not repeat the event. Past confirmation remains identifiable by
  timestamp/event ID and nonzero age, but `match` becomes false.
- Wicks, equality at the confirmation extreme, forming candles, stale latest
  entry/setup data and gaps in the sequence cannot confirm. A failed first
  retest cannot move its original invalidation to rescue the setup.
- `Shift`/`Lookback` step CLOSED ENTRY candles, not setup candles or days, and
  replay only setups that were available at that historical close.
- Intraday grids follow the source's regular/extended candle setting. Daily
  and coarser use regular NYSE sessions. Holidays, early closes, final short
  session buckets and DST use the existing calendar. Overnight futures
  sessions are not supported by this equity/ETF calendar.
- Native candles are shared across source runs by completed candle, with a
  bounded memory cache and one provider fetch per symbol/TF/session at a time.
  Warm updates fetch only the session tail; missing new candles fail closed.
- Frames and pattern outputs are cached per query context/settings/offset.
  No new background job, persistent subscription or minute-bar research
  storage is added.

## Output and Signal Notifier

The presets show pattern, side, status, setup/entry TF, frozen setup level,
entry close, structural invalidation, next observed price level, advisory
room/risk, setup/retest/confirmation times, mother levels/range multiple,
inside count, signal age, event identity and input status.

`next_level` is the nearest OBSERVED completed setup high/low ahead of entry;
`room_r` is distance to it divided by structural risk. Either can be absent.
They are not a forecast target, win probability or expected option P&L. No
RR filter is applied unless you explicitly add a comparison to your query.
Both fields reuse only information available by that confirmation time.

For each source choose a preset/custom query, watchlist, appropriate direction
label, refresh-before-run ON, matching candle session and run window, and a
60-second polling interval. The app/notifier must be running; browser pages
need not stay open. Alerts can follow the first successful eligible poll after
a candle close, plus provider/processing latency; they are not exchange push
notifications. The final session-close candle needs a run window permitting
that post-close poll (for example extended run window with regular candles).

Existing notifier logging/outbox and one-alert-per-symbol-per-day suppression
remain in place, including suppression across other sources. A separate event
ID per pattern does NOT change that policy. No live message is sent by tests
or by opening Scanner Builder.

A weekly bullish recovery above last week's close/high toward an older high
is a distinct reference-level variation: these presets do not silently equate
it with a prior-20-bar reclaim/breakout or a strong-mother inside pattern.

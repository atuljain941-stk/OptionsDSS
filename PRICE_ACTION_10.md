# Price Action 10

Dedicated page: `/price-action-10/`, also linked under Tools → Price Action 10. This is an explicit, rules-based approximation of the requested ten discretionary concepts plus the app StrongCandle swing-break setup, not a claim that qualitative chart reading has one uniquely correct algorithm. Thresholds are declared defaults; no win-rate or profitability claim is made.

## Use the page

1. Choose symbols or a populated watchlist (up to 300), a signal timeframe and session. Select any of the ten setups.
2. Preview first. A preview fetches current completed candles but creates no paper plans, trade events or Telegram notifications.
3. Name and save a monitor. Check Monitor enabled and Telegram lifecycle alerts when you want scheduled monitoring. The existing Signal Notifier global switch must be on and Telegram configured. Multiple monitors may use different watchlists/timeframes.
4. The first scheduled reading establishes a baseline. Subsequent new completed candles can arm a conditional plan. Opening this page never starts a scan.
5. Use Chart & rules for completed candles and frozen entry/stop/target levels. Alert history links each lifecycle event to its outbox status and delivery error.

## State transitions

```mermaid
stateDiagram-v2
    [*] --> Watch
    Watch --> Pending: Eligible signal and risk capacity
    Pending --> Active: Next candle crosses trigger
    Pending --> Cancelled: No trigger, invalidation or poor gap entry
    Active --> Active: Target 1, scale 50 percent
    Active --> Exited: Stop, Target 2 or holding limit
    Cancelled --> Watch
    Exited --> Watch
```

An entry/exit event is an underlying-price paper observation made after a candle closes. It is not a streaming execution alert or a broker order. The estimated fill is trigger price or a worse gap opening. If the entry and stop can both have traded in one candle, the log marks the uncertainty and takes the conservative stop-first result. An immediate exit message includes the paper entry, so a superseded entry notification may be suppressed. No actual positions are opened, resized or closed.

## Shared discretionary and systematic rules

### Signal

Original ten setups: directional real body ≥60% of bar range; close within outer 25% in its direction. Both are configurable. The additional swing-break setup uses the existing app StrongCandle move/volume definition instead.

### Context

EMA20 slope over five intervals >0.25 ATR plus ≥65% of the last 20 closes above EMA20 and efficiency >0.30 defines uptrend; mirror for downtrend. Range: efficiency ≤0.35 and mean adjacent overlap ≥45%. Otherwise mixed. Three same-direction bars with ≥60% bodies and price ≥2 ATR from EMA20 flag a climax.

### Pivots

A confirmed swing exceeds/falls below two bars on BOTH sides. Historical trend lines use only pivots already confirmed before the signal.

### Trigger

Only the immediately following completed candle may trigger: signal high + max(one tick, 0.02 ATR) for longs; signal low minus buffer for shorts. Levels freeze at signal time. Untriggered next-bar setups cancel.

### Stop

Structural invalidation plus buffer is defined before sizing. Stops stay fixed; a gap through an active stop uses the worse opening price in the paper record.

### Targets

T1 is one initial R or a closer known magnet; scale out 50%. T2 is the setup’s structural/measured target. Planned weighted reward = 50% × T1 R + 50% × T2 R and must be ≥1.5R by default. No target is extended just to pass this filter.

### Size

Default proposed risk is 0.5% of entered account equity; maximum selectable per-trade risk is 1%. Reference shares = floor(min(risk budget / stop distance, equity / entry)). No account value means manual sizing. This does not calculate option or futures contract size.

### Limits

Pending and active paper plans reserve risk against a default 2% per-monitor cap. After net closed-paper results reach −3R in an ET day, no new plans arm that day. One paper plan per symbol/monitor; overlapping matches remain visible. These limits do not see outside trades or other monitors.

### Exit

Keep the original stop after scaling. Exit remainder at T2 or the configured completed-bar holding limit (default 20). OHLC entry+stop or stop+target ambiguity is resolved stop-first and labelled. Costs and option P&L are not modelled.

### Gex

Off ignores gamma; Advisory annotates; Strict requires fresh, qualified, supportive model agreement. Neutral is |net/gross| ≤5% by default. Missing/stale GEX is UNKNOWN, never neutral. OI walls are concentrations, not visible resting orders. The +calls/−puts model does not measure dealer inventory or a calibrated success probability.

### Timing

Alerts are completed-bar observations, including trigger/exit crossings seen inside that bar. They are not immediate intrabar execution notices. Preview never arms plans or sends Telegram. First saved-monitor reading establishes a baseline.

## 60-second checklist

1. Trend, range, mixed or climax?
2. Where are prior highs/lows, channel edges, selected 20-bar EMAs and qualified gamma magnets?
3. Is this a signal awaiting a trigger, or did the next candle actually trigger?
4. Where is structural invalidation, and does the real target justify the risk?

## The original ten setups and additional swing break

### 1. Major Trend Reversal

**Discretionary:** After a falling market breaks its declining trend line, look for a controlled second test of the low and clear buying response.

**Quantitative:** Two descending confirmed swing highs define the line. After a known swing low, a completed rally must close above that line and rise at least 1 ATR. A later strong bull signal retests within ±0.75 ATR of that low, at least four bars later.

**Stop:** Below the signal/retest low across the latest three candles.

**Target:** Highest rebound high after the trend-line break.

**Invalidation:** Retest structure fails, next candle never triggers, or target room is insufficient.

**Gamma:** Strict: entry within 0.75 ATR of put wall and above gamma flip.

**Failure:** The first bounce can be a bear-market pullback. Require the line break before the retest; skip a weak or excessively deep second test.

### 2. Final Flag

**Discretionary:** A late bull trend pauses near its upper extreme, attempts one more breakout, then loses that breakout.

**Quantitative:** Before a seven-bar pause, uptrend context and ≥2 ATR 20-bar rise. Pause width ≤3 ATR, with ≥28% bear bars. The preceding candle pokes above the pause; current strong bear closes back below the pause high.

**Stop:** Above the poke/signal high.

**Target:** Pause high minus twice pause height.

**Invalidation:** Upside acceptance resumes or short trigger never fires next bar.

**Gamma:** Strict: positive gamma and entry below/within 0.75 ATR of a call wall.

**Failure:** An ordinary bull flag may continue. Do not fade merely because the pause is late; require the failed poke and bear signal.

### 3. Breakout

**Discretionary:** Demand a strong close through meaningful resistance, then actual follow-through.

**Quantitative:** Strong bull signal closes beyond the prior 20-bar high with full range ≥1.2 ATR.

**Stop:** Below breakout bar low or 0.1 ATR inside the broken level, whichever is farther away, plus buffer.

**Target:** Prior range high plus its full 20-bar height.

**Invalidation:** Returns through the structural stop, no next-bar follow-through, or opening gap ruins R.

**Gamma:** Strict: negative gamma.

**Failure:** A wick or thin gap is not acceptance. Signal must close beyond the level; treat positive gamma as adverse agreement.

### 4. High 2 / Low 2 Flag

**Discretionary:** Buy the second attempt to resume a bull trend after a two-legged pullback; mirror for Low 2 shorts.

**Quantitative:** A prior trend extreme 4–15 bars ago follows aligned trend context. First countertrend attempt breaks the previous bar high (Low 2 mirror: low), then a deeper pullback occurs. Current strong signal lies within 0.35 ATR of that second leg.

**Stop:** Beyond the entire pullback.

**Target:** Prior extreme plus half the pullback height in trend direction.

**Invalidation:** Pullback expands through its origin-side stop or second attempt fails to trigger.

**Gamma:** Strict: within 0.75 ATR of gamma flip, with entry on the trend side.

**Failure:** Do not count every adjacent higher high as another attempt. A failed first rally and renewed pullback are required.

### 5. Wedge

**Discretionary:** Three rising pushes begin to exhaust; wait for actual bear rejection of the last push.

**Quantitative:** Two already-confirmed rising highs plus current/recent third high, spanning ≥8 bars. Third advance ≤1.25 times the preceding advance, with rising intervening lows; strong bear signal.

**Stop:** Above the third push high.

**Target:** Third high minus twice the wedge height to its intervening base.

**Invalidation:** A fresh push exceeds the stop or no short trigger occurs.

**Gamma:** Strict: positive gamma and entry below/within 0.75 ATR of a call wall.

**Failure:** Three pushes alone are not a short signal. Negative gamma can extend the sequence; require rejection and keep the stop structural.

### 6. Channel

**Discretionary:** In a broad rising channel, buy a clear response at the lower edge rather than its centre.

**Quantitative:** Two rising confirmed lows and highs form positive slopes within 50% of one another. Projected channel width ≥1 ATR. Signal low lies between 0.5 ATR below and 0.35 ATR above its lower line; strong bull close.

**Stop:** Below signal low/lower channel line minus 0.2 ATR, then buffer.

**Target:** Projected upper channel line frozen at signal time.

**Invalidation:** Lower edge breaks or available channel width cannot meet weighted R.

**Gamma:** Strict: positive gamma.

**Failure:** A narrow channel offers poor reward. Skip middle/upper-edge entries and channels whose two slopes disagree.

### 7. Measured Move

**Discretionary:** A bearish impulse rebounds only partially, stalls, and resumes down.

**Quantitative:** Confirmed high → confirmed low spans ≥2 ATR. A subsequent confirmed rebound high retraces 25–75% of the leg. Current strong bear closes below the previous close.

**Stop:** Above rebound/signal high.

**Target:** Rebound high minus the full first-leg distance.

**Invalidation:** Rebound clears its high or the next-bar short trigger fails.

**Gamma:** Strict: negative gamma; a put wall before the projection becomes a scale-out magnet.

**Failure:** A rebound can become a reversal. Reject deep retracements and projections with inadequate room.

### 8. Trading Range Reversal

**Discretionary:** Fade a failed support break only at the lower edge of an established range.

**Quantitative:** Prior 20 bars: efficiency ≤0.35, average adjacent overlap ≥45%, range height ≥2 ATR. Strong bull signal sweeps below range low and closes back inside its lower half.

**Stop:** Below the false-break low.

**Target:** Range high minus 0.1 ATR.

**Invalidation:** Lower range acceptance resumes or the long trigger does not fire.

**Gamma:** Strict: positive gamma with entry contained between qualified put and call walls.

**Failure:** Ranges can break. Never buy solely because price is low; require the sweep, reclaim and trigger.

### 9. Opening Reversal

**Discretionary:** An opening rally reaches yesterday’s high and is rejected with decisive selling.

**Quantitative:** Regular-session 2m/5m/15m only. Within the first 90 minutes, morning rise ≥0.5 ATR; signal high tests prior completed day high, then a strong bear closes below it. Trigger candle must also close by 11:00 ET.

**Stop:** Above morning extreme.

**Target:** Opening price minus the opening upward leg.

**Invalidation:** Opening window expires, a new high invalidates the stop, or no next-bar trigger.

**Gamma:** Strict: entry within 0.75 ATR of call wall.

**Failure:** Avoid treating extended-hours peaks or the current incomplete daily candle as yesterday’s high. Large signal timeframes cannot resolve this entry window.

### 10. Magnets

**Discretionary:** A prior high breaks, becomes support, and produces a fresh bull signal toward the next magnet.

**Quantitative:** A confirmed swing high 4–35 bars old is closed above before the signal. Signal low retests within ±0.35 ATR and closes back above it. Measure the preceding breakout impulse from its local origin.

**Stop:** Below the retest signal.

**Target:** Retest low plus that breakout-impulse distance; nearer magnets may reduce T1.

**Invalidation:** Retest fails or no next-bar trigger.

**Gamma:** Strict: entry within 0.75 ATR of a qualified wall or gamma flip.

**Failure:** A line is not automatically support. Require breakout first, then retest and response; skip when a nearby magnet destroys blended R.

### 11. Strong Candle · Swing Level Break

**Discretionary:** An exceptional directional candle closes through the last confirmed swing high or low, rather than just probing it with a wick.

**Quantitative:** Use the app StrongCandle exactly: absolute close-to-close percentage move ≥2 × EMA(abs(close-to-close percentage move),60), and volume / EMA(volume,20) >1. The existing EMA baselines include the signal candle. Search the most recent confirmed swing high (bull) or low (bear) whose pivot is within X calendar days; default X=20. The pivot requires two closed bars on each side before the signal. Previous close must be on the unbroken side and signal close beyond the level. No arbitrary range/EMA level is substituted.

**Stop:** Beyond the strong candle low/high or 0.1 ATR back inside the broken swing level, whichever is farther, then buffer.

**Target:** Project the last known swing high–low span from the broken level; nearer observed magnets can reduce T1.

**Invalidation:** No confirmed swing in X days, missing strength/volume data, no true close-cross, failed next-bar trigger, or insufficient reward/risk.

**Gamma:** Strict: negative gamma, for either bullish or bearish continuation.

**Failure:** A large-looking bar alone is not the app StrongCandle condition. Do not replace the latest confirmed swing with an older convenient one. Missing volume cannot confirm this extra setup. Intraday X is bounded to 30 calendar days; daily/weekly X to 365.

## Monitoring, data and operational limits

- Saved sources use kind `pa10` in Signal Notifier. Both the scanner page and Signal Notifier supply native editors. Signal Notifier exposes all 11 setups, watchlist or symbols, timeframes, swing window and risk controls beside the standard source scheduling, refresh and session controls; manual source tests are previews. No other scanner or source is enabled by this change.
- Scheduled checks use the saved Signal Notifier interval or Eastern schedule (one-minute checks recommended), subject to other work. Unchanged completed candles are not re-evaluated. When Refresh before run is ON, required candle streams are fetched from the provider before any actual condition evaluation, bypassing prior-run cache TTLs. Repeated reads within that run can share the fetched stream. OFF performs no hidden provider refresh: it requires cached evidence received after the expected candle close, otherwise evaluation fails with a data error. The scanner editor preserves common scheduling, refresh and run-window settings. PA10 regular/extended run windows include five minutes after exchange close to evaluate the final completed candle, including early closes. A source uses a cross-process lease, at most four concurrent symbol reads, at most 40 symbols per bounded pass and a rotating cursor. Large universes can take several passes. The page reports checked/total coverage and data errors; it does not promise every symbol every minute. Use smaller watchlists for fast intraday timeframes.
- Prices use the existing Tastytrade candle reader and configured Yahoo fallback. Recent OHLC is aligned to exchange sessions and checked against the latest 100 expected completed closes. The extra StrongCandle scan requests up to 500 warmup candles and the configured X-calendar-day window; missing longer-window history withholds that extra setup while valid original setups remain available. Intraday X is bounded to 30 calendar days; daily/weekly X to 365. A genuine recent swing is required; an older convenient level is never substituted. The app StrongCandle series are shared directly with Scanner Builder, preserving its existing 60/20 EMA formulas. Incomplete/stale data suppresses new signals and revokes stale pending delivery. An active paper plan whose previous candle is no longer in the available history is flagged for reconciliation, never given a fabricated exit.
- Optional volume aggregates exactly the same source slots as OHLC. Missing volume remains unknown and blocks an enabled relative-volume filter. Existing callers retain their previous OHLC-only output by default.
- Higher-timeframe alignment is optional and requires an actual higher timeframe. The 5m/60m EMA20 magnet option fetches those frames explicitly; otherwise only already-requested EMA frames are reused. Daily/weekly stock candles use their regular-session close. Supported futures use their exchange calendars. Opening reversal is regular-session 2m/5m/15m only.
- Gamma is evaluated at the signal observation, stored with its timestamp/expiry and frozen in the plan. It is not retroactively assigned to old historical bars. Qualified inputs must be at most 120 seconds old, have valid positive gross exposure and a current/future expiry. Default Advisory mode annotates; Strict requires the documented supportive relationship. With refresh off, only already-cached canonical inputs are considered. With refresh on, the app refreshes only matching candidates for a known saved/listed expiry; unsupported or unverifiable input stays unknown.
- Stops/targets remain fixed after the signal; a projected channel target is frozen rather than moving away later. T1 may be reduced by a nearer observed magnet, and inadequate weighted R blocks the plan instead of inventing a more distant target.
- The account field is a user-entered sizing reference. Whole reference shares are capped by both stop risk and cash equity. Futures and options quantities remain manual; a stock move does not determine option premium loss, delta, expiry risk, margin or contract count. Risk limits see this monitor’s paper ledger, not actual brokerage positions or other monitors. Paper R excludes transaction costs and slippage beyond the specified gap/ambiguity assumptions.
- Settings that alter the trading framework/universe are blocked while that monitor has pending/active paper plans; create another monitor instead. Pausing and notification toggles remain available. If a symbol is removed from the watchlist, an already-pending/active plan remains tracked through its exit; no new plan arms for that removed symbol.
- Event IDs include monitor, symbol, policy, plan, event kind and candle timestamp. Events, row state and outbox insertion commit atomically. Failed writes do not consume a signal. Notifications expire after a timeframe-aware 5–30 minute window and recheck the source/global/Telegram switches and framework policy before atomic dispatch. The optional existing AI gate affects setup/entry notifications; scale-outs and exits are not vetoed by a new-entry AI decision.
- Schema changes only add `pa10_rows`, `pa10_events` and `pa10_runtime`. Per-symbol state stores only the latest 40-candle chart and current plan; lifecycle summaries are retained in the event log. Existing trade/research data is preserved.

## Validation

`python tests/price_action10_regression.py` covers all ten detectors and the Low 2 mirror, two-sided causal pivots, timeframe/session restrictions, frozen triggers, gap rejection, conservative ambiguous bars, scaling, target/time exits, volume unknowns, risk limits, persistent dedupe, atomic rollback, passive previews, baseline behavior and delivery gates. Chromium checks use the production page/JS and synthetic engine outputs at desktop/mobile sizes. These checks establish software behavior, not a tradable statistical edge. No live broker orders or Telegram send are performed by the fixtures.

## Background reading

- [Brooks: ten price-action concepts](https://www.brookstradingcourse.com/price-action/10-best-price-action-trading-patterns/)
- [Cboe: gamma hedging and the limits of positioning estimates](https://www.cboe.com/insights/posts/volatility-insights-evaluating-the-market-impact-of-spx-0-dte-options)

## Shared refresh contract

Signal Notifier refresh ON means fetch required price/candle inputs first, build the query’s requested indicators from those inputs, then evaluate. Failed refreshes exclude affected symbols or block dependent context; prior-run caches do not replace failed fetches. This covers saved queries, dashboard tiles, trade/pattern/MRT/EMA-context and earnings sources. Native short-timeframe reads force a new provider request per source run, with duplicate reads shared only within that run. Stream capture sources such as CVD consume their own live feed rather than unrelated OHLC downloads. Regular/extended candle selection still applies, and candle-close conditions exclude forming bars.


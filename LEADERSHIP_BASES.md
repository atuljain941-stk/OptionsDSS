# Leadership & Bases

Independent discovery of emerging leaders/laggards while the market corrects,
followed by observable breakout/retest confirmation. This adds a separate
`/leadership-bases/` page and `leadership_bases` Signal Notifier source. Existing
EMA Context, MRT, custom primitives and Price Action 10 rules are unchanged.

## Configure

Open **Tools → Leadership & Bases**, or the link in Signal Notifier's Add source
dialog. Create one named monitor per watchlist/symbol universe and timeframe.
Choices: daily (default), 4h or weekly; bullish, bearish or both. Select regular
or extended candles for 4h; standard daily/weekly candles use the regular close.
Save settings and explicitly enable the monitor and Signal Notifier global
switch. New monitors default OFF. The app must run; the page need not stay open.
No broker orders are placed. Preview cannot save lifecycle events or enqueue
Telegram. Opening/polling the page only reads stored observations.

Each monitor has the shared fetch-before-run switch, run window and interval.
Refresh ON fetches required OHLCV before evaluating a newly completed candle,
then calculates only this framework's EMA13/50, ATR14, relative price ratios,
base and volume statistics. Refresh OFF uses validated stored candles. Failed,
incomplete or stale completed history produces explicit symbol errors and the
existing notifier job-failure route. It cannot qualify a fresh entry.
Unchanged completed bars reuse stored calculations; candidate option review is
separate. Regular/extended run windows include 20 minutes after exchange close
to process final candles, including early closes. Other source windows retain
their existing behavior.

Use one-minute checks for candle-close discovery. At most 40 symbols, four
workers and a bounded submission/wait budget run per pass; the cursor rotates
through the watchlist. Coverage and remaining symbols appear on screen.
Expected rotation is not reported as a data-provider failure. Large lists can
take multiple passes: this is not a zero-latency alert guarantee. A fixed-time
source configured through the shared source API checks only one pass per time.
Source/global switches are rechecked before further work and before delivery.

## Price/volume rules

All inputs are completed, exchange-aligned candles with 320-bar context. This
warm-up deliberately excludes short-history listings; weekly mode needs about
six years. Missing volume/benchmark/required sector data remains unavailable.
These are configurable research heuristics, not proven probabilities.

| Component | Default rule |
| --- | --- |
| Prior impulse | Signed return from start of preceding 40 bars to start of 30-bar base ≥20% |
| Market relative performance | Stock/SPY ratio return over 20 and 60 setup bars ≥2% for bull; ≤−2% for bear |
| Relative extreme | Bull ratio within 3% of 61-bar high; bear within 3% of low |
| Sector | Same 20/60-bar relative return tests against mapped sector ETF; required by default |
| Absolute trend | Bull close ≥ EMA50 with nonnegative five-bar EMA50 slope; bearish mirror |
| Controlled base | Prior 30-bar high/low depth `(high-low)/low` ≤30% |
| Range contraction | Last five base bars' range / first five range ≤0.7 |
| Volume dry-up | Last five base bars' mean volume / first ten mean ≤0.85 |
| Structure | Bull last-five low ≥ first-five low; bear last-five high ≤ first-five high |
| Demand/supply proxy | Prior 20 up-close volume / down-close volume ≥1.1; mirror for bears |
| Liquidity | Price ≥$5 and mean 20-day dollar volume ≥$10m |
| Quality | Optional: stored revenue/earnings growth ≥20%/25%; bears ≤−20%/−25% |

Sector mapping reads the existing cache. SPY/QQQ/IWM and mapped sector ETFs do
not compare with themselves as their sector benchmark. Unknown stock sectors
fail the enabled sector gate. SPY and sector **daily** EMA13/50 regimes and
their completed dates are included in observations and alerts. Outperformance
alone is insufficient: a falling stock can outperform a falling index.

Growth is optional, cached and dated; missing/stale is unknown, never invented.
Growth values are percentages, with a default maximum age of 120 days. This is
not quarterly growth acceleration or an earnings-surprise model. Small/negative
EPS bases need review. Product/business narratives are manually entered notes
with optional HTTPS sources. Volume is a pressure proxy, not evidence of a
specific institution's activity or ownership. No external news/story model is
called by a scan.

## Frozen levels and lifecycle

`No setup → Developing → Ready → Triggered → Retest → Invalidated/Expired`

Developing requires prior impulse and acceptable base depth; missing further
checks are visible. Ready requires every enabled check, a close inside the base
and within 3% of its directional edge. Freeze base high/low, ATR, structural
invalidation, measured-move reference and an identity at that point.

Bull trigger = base high +0.05 ATR; initial invalidation = last-five base low
−0.05 ATR. Bear rules mirror. A completed directional candle must cross the
frozen trigger on ≥1.3× prior-20 average volume, while relative-strength,
liquidity and enabled quality gates still pass. It becomes Triggered; intrabar
touch alone is insufficient. The first later candle within ten candles that
touches the trigger within 0.3 frozen ATR and closes directionally back beyond
it becomes Retest. Its wick plus buffer becomes the new underlying invalidation.
The measured-move reference is one base height beyond its edge, not a guaranteed
target or an options payoff estimate. Close beyond invalidation ends the setup;
age >25 bars ends it (post-trigger age starts at the trigger).

First reads, changed price settings and gaps of more than one completed candle
establish a baseline without retroactive entry alerts. Frozen levels can remain
visible through downtime; a skipped transition is not presented as a newly
observed entry. Changing only the option profile/checks preserves price levels.
Default transition alerts: Ready, Triggered, Retest, Invalidated. Expired is
optional. Events are unique per source/base/policy/stage; repeated polling does
not resend them. Entry events older than one hour are not queued. Removing a
symbol suppresses new entries; already triggered observations remain tracked
for invalidation/expiry. All levels concern the underlying, not option stops.

## Optional 30–45 DTE credit-vertical profile

Select **credit vertical** for bull-put / bear-call direction and the editable
DTE window. **Option-data checks default OFF for each monitor.** OFF never calls
the option adapter, requires no earnings/quotes and cannot block a price-based
alert. It shows an **Underlying-only idea** with structural levels and spread
direction; no strikes, credit, liquidity or spread-risk claim is invented.

When checks are ON, actual spread qualification is separate from underlying
state alerts. Optional candidate quote refresh also requires the common price
refresh switch ON. Otherwise only a sufficiently recent cached quote snapshot
can qualify. Review defaults to the first confirmed retest; breakout or retest
is selectable. Candidate-only fetching is limited to two symbols/pass and two
known expiries/symbol with ten strikes either side. Expiry metadata must already
exist in the option cache; missing metadata gives an actionable error.

Qualification requires:

- Regular exchange session, still-valid structural levels and passing current
  relative/liquidity/quality checks. Daily SPY/sector alignment is ON by default.
- A fresh positive live underlying quote, timestamp and matching symbol.
- Same-expiry standard 100-share contracts, 30–45 **calendar** DTE by default;
  recent bid/ask timestamps (≤120 seconds), noncrossed quotes, ≥100 OI/leg and
  bid/ask spread ≤30% of midpoint.
- Short absolute delta 0.10–0.35, out of the money and beyond invalidation by
  0.25 ATR; protective long farther away; width ≤$10.
- A confirmed earnings date, recently checked within seven days, beyond expiry
  for stocks. Unknown/unconfirmed earnings cannot qualify a quoted spread.
  Known supported ETFs are exempt from company earnings.
- Conservative credit = short bid − long ask; max gain = credit×100;
  max loss = (width−credit)×100, fees excluded; credit/max-loss ≥0.6 by default.
  Optional reference risk budget caps whole contracts, never sizes an order.

Qualified quotes produce at most one additional alert per frozen base. They
expire after two minutes; the outbox rechecks switches, source policy, state,
membership, regular session and both underlying/leg quote freshness. A quote
candidate is not a fill or POP. Missing option data does not suppress the
separate underlying state alert. Delivery status is visible on the page.

Credit verticals can express a medium-term bullish/bearish thesis, but capped
profit will not capture the full upside of a long-term runner. Gap risk,
assignment, expiration mechanics, fees, concentration and exit management still
matter. No automatic exits, rolls or order placement are implemented here.

## Storage and validation

Additive `lb_*` SQLite tables store current source/symbol state, compact
source/symbol/bar/policy observations, transitions, one latest quote snapshot per
symbol and sourced manual notes. No existing trading/research tables are reset.
No tick or trade stream is collected. Export up to 5,000 latest observations as
JSON for later research. Observations are not a point-in-time fundamentals
backtest, survivorship-free universe study or historical option-P&L test.

Regression fixtures cover causal bull/bear detection, frozen lifecycle, gap
baselines, missing data, optional checks OFF/no IO, quote math/quality/earnings,
source/master switches, refresh propagation, bounded rotation, shared benchmark
reads, atomic deduplication and delivery cancellation. Flask route and Chromium
desktop/mobile checks run in CI without broker access or Telegram delivery.

Primary background references:

- Fidelity: relative-strength comparison is the stock/benchmark ratio:
  https://www.fidelity.com/learning-center/trading-investing/technical-analysis/technical-indicator-guide/relative-strength-comparison
- OIC: bull put spread credit, limited profit/loss and assignment risks:
  https://www.optionseducation.org/strategies/all-strategies/bull-put-spread-credit-put-spread

The numerical thresholds above are this implementation's hypotheses, not
validated findings from those sources. Forward-test and compare regimes before
using results as an investment edge.

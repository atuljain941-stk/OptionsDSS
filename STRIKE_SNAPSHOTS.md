# 30-minute strike research snapshots

On the GEX Market Overview / Delta Flow page, expand **30-minute strike snapshots**.
The recorder is **on by default**. Its own persisted switch can pause it without
enabling/disabling any scanner, global scheduler, page refresh or flow collector.
The app must be running. Pull/restart to install this feature; it cannot collect
while the user's computer/app is stopped.

## Scope and schedule

- SPY, QQQ and IWM; nearest listed unexpired option expiry for each symbol.
- ATM plus 10 listed strikes below and above: at most 21 strikes / 42 call-put
  contracts per symbol per observation. Short/incomplete chains are flagged.
- NYSE regular-session open baseline, every 30 minutes, and session close.
  Holidays, DST and early closes follow the exchange calendar.
- One serial worker, separate from the global scheduler. Three-minute start
  grace at each boundary; actual start/finish timestamps are always retained.
  The three symbols are collected sequentially, not at an identical instant.
- Unique database claims prevent duplicate captures from reloads, restarts or
  multiple app processes. Failed/interrupted captures remain visible.
- Missed intervals are not reconstructed. Turning on or restarting mid-interval
  waits for the next eligible boundary.

## Stored data

Additive SQLite tables in the existing `oiapp.config.DB_PATH`:
`strike_snapshot_settings` and `strike_snapshots`. No existing table is replaced,
no stored research observations are automatically purged.

Each snapshot retains symbol, expiry, scheduled/actual capture timestamps,
selection spot, ATM, selected strike set, source and quality warnings.
Contract rows retain available OI and OI source, session cumulative volume,
bid/ask and quote timestamps, IV, delta/gamma/theta/vega, multiplier and contract
identifier. Missing fields remain null. Provider OI clearing dates are not
available in this feed path: `oi_asof=null`, `oi_asof_verified=false` explicitly.
Repeated OI observations are not labelled as intraday position changes.

`day_volume` is provider session-validated cumulative volume. It is compared only
with the same strike/type/expiry in an earlier same-day observation. The record
retains the prior slot and capture time; a delta spanning a missed slot is not
claimed to represent exactly 30 minutes. New strikes and volume resets/corrections
have null deltas and explicit quality labels. The short subscription's trade
size is retained separately as `capture_trade_size`, never as interval volume.

## Compact underlying price context

No one-minute candles and no raw session bar history are stored.

Each snapshot contains a current validated quote with source/as-of, percentage
change from the preceding same-day snapshot quote, distance from VWAP, completed
session high/low/volume, and the latest completed native 30-minute OHLCV bar.
The latter includes its own start/end so a missing capture does not conceal a gap.

Session VWAP is calculated only if the complete set of completed regular-session
30-minute bars is available. Provider bar VWAPs are volume-weighted when present;
otherwise the field is explicitly marked `30m_HLC3_volume_weighted_approximation`.
This approximation may differ from a trade-based TradingView VWAP. As-of and
coverage are stored; gaps, duplicates and zero total volume produce null VWAP.
The quote can be newer than the latest completed 30-minute VWAP observation.

Prices/candles use the existing Tastytrade-first, optional Yahoo fallback policy.
Source/freshness are preserved; delayed/unverified quotes are not promoted to
current prices. Option data always comes from Tastytrade. Available price
summaries survive an unavailable option chain; quality remains partial.

## Inspect and export

History is visible in the page panel, with the most recent 12 symbol observations.
Choose a date and **Export day JSON** for all observations on that date, including
full contract rows and compact underlying context:

`GET /gex/strike-snapshots?day=YYYY-MM-DD&download=1`

An optional `symbol=SPY` / `QQQ` / `IWM` filters the export. The normal GET returns
compact status/history only. POST `{ "enabled": false }` persists the switch.

This release collects observations for later research; it does not fit patterns,
generate entry alerts, execute orders, or infer institutional ownership.

## Opening OI references and evolving activity proxies

Delta Flow has separate default-on checkboxes for **Opening OI max pain / pin**
and **Activity proxies (30m)**, on both the all-ETF and individual charts.

The fixed opening map prefers one exact saved OI snapshot at or before 09:30 ET
for the same expiry, with source/as-of shown. A missing 09:30 collector capture
does not prevent this. The pre-open pin uses that snapshot's saved underlying
price and IV at its source timestamp; it is explicitly a pre-open model, not an
observed 09:30 gamma calculation. Missing spot/IV leaves the pin unavailable
while max pain can still be shown. If no prior OI exists, an actual saved 09:30
research snapshot is used; later snapshots are never relabelled as 09:30.

The evolving pair uses session cumulative contract volume in place of OI:
a hypothetical payout minimum (**volume MP proxy**) and the largest absolute
net gamma concentration (**volume pin proxy**), using the same +call/-put model
convention. Volume is never added to OI. Values update from saved half-hour
snapshots, and stale/missing data or moving strike-window coverage is labelled.
All calculations apply only to the stored selected strike window. These are
activity measures, not live OI, dealer positions, or guaranteed price magnets.

Available already-collected flow is recorded separately as the strike with the
largest absolute classified net dollar-delta, its total directional bias,
coverage and activation time. No flow collector is automatically started. Gaps,
corrections, stale events and less than 70% classified-volume coverage suppress
the flow focus. This evidence does not rewrite the OI or volume-based levels.

New snapshots persist the metrics and flow evidence for later research.
Existing stored contract snapshots can be calculated without fetching data or
reconstructing missing observations. The chart API is
`GET /gex/pin-references?expiry=YYYY-MM-DD`. Lines begin only when their input
observation was available, preventing a later activity proxy from appearing to
have been known at the open.

## Market Overview volume chart

Each SPY/QQQ/IWM overview card includes a session-volume-by-strike chart below
gamma. Calls appear above zero in blue; puts are mirrored below zero in red.
The vertical units are contracts, with positive contract counts in hover titles.
Gamma-mode controls do not change volume. Both charts use the same selected
expiry and existing bounded chain observation, with no additional provider fetch.

The overview retains the provider's session-validated cumulative `day_volume`
separately from the short capture's trade size. Saved OI and saved volume are
never substituted for missing current-session volume. Missing sides remain null,
known zero remains zero, and incomplete coverage is labelled. Overview totals
and put/call ratios use the same cumulative observations as the new chart.

## Compact Market Overview cards

The default card shows six shared Trading Command Center RSIDiff90 readings
(2m, 5m, 15m, 1h, 2h, 4h), followed immediately by signed
`(Close - EMA13) / Wilder ATR14` for 15m, 1h, 2h and 4h. It uses the existing Trading Command Center calculation engine and cache.
`/gex/shared-indicators` refreshes that shared display cache on demand in one
bounded background task, independently of trading-monitor and scheduler
switches. No trade evaluation, alerts, scanner job or Delta Flow collector is
started. Missing or stale readings remain dashes.
The shared post-alert display pipeline adds native 5m history only for the
previously missing 5m field, cached by completed bucket; the other five RSI
readings retain their original formulas and inputs. ATR distances reuse its
existing OHLC history without additional candle requests. TCC displays all six
RSI timeframes too. Both screens show the exact same shared RSI values.

Only the top two scored call OI walls and top two put OI walls, balance pin,
max pain and gamma flip remain as default text metrics, alongside gamma and
volume charts. Commentary, scores, regime, other metrics and next-expiry
interpretation live in a native details panel, collapsed on first load.
An intentionally opened panel remains open across ordinary chart refreshes.
Live Delta Flow collectors stay opt-in; the separate half-hour research
recorder remains on by default as requested.

## On-screen refresh interval

Both indicator rows refresh with Market Overview's selected **Auto refresh**
interval (or its inherited Global refresh interval). **Lag between tabs** only
staggers view requests. **Refresh live view** also refreshes the indicator rows.
Trading Command Center need not be open or its execution monitor enabled.
The app must be running, and automatic display refresh requires a non-Off
interval. No recurring indicator schedule is installed by this page.

Each page request reads published values immediately and admits at most one
shared refresh task. Completed-candle targets prevent unnecessary price reads
and recalculation within an unchanged candle. Initial warm-up can be polled
briefly; recurring updates follow the screen interval. TCC and the overview
serialize access to the same calculation cache, keep each other's same-day
history, and reuse the same minute-price/historical inputs. No one-minute
history is added to research storage. Out-of-session requests use the last
regular session, including exchange holidays and early closes.

Values change only when a new completed candle is available. A 15-second
display refresh does not turn the 4h reading into a 15-second indicator.

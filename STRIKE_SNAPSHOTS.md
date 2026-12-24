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

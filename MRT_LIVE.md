# MRT Live

Open **MRT Live** in the application navigation (or `/mrt-live/`). This opt-in
monitor is independent of the older Radar reversal/option monitor.

1. Open Settings, add symbols or import an existing saved watchlist, and select
   setup timeframes. Import copies the list; later source-list edits need another
   import. Per-symbol switches preserve disabled symbols in the monitor list.
2. Start with the default **1H → 5M**, RSIDiff90 ±20. Optional signed close–EMA13
   and EMA13–EMA50 stretch filters support ATR or percent, either/both.
   Choose **Stock / ETF hours → Extended hours (pre + post)** or **Regular hours
   only** to match the chart. Extended hours is the default. The optional
   **Show developing RSI preview** displays the current unconfirmed reading
   separately from the completed-candle value. Hover RSI values to see RSI14
   and EMA90(RSI14); candle close times are shown in New York time.
3. Save, then enable Monitoring on this page. Enable Telegram separately if
   desired. Leave the global background-process pause ON: MRT Live runs from its
   own saved switch, and other paused jobs remain paused.
4. Leave the backend running. Closing the browser does not stop monitoring.

## Signals

The setup timeframe supplies overextension. Only active candidates request
lower-timeframe candles. A confirmed lower high followed by a close above it
produces a bullish **REVERSAL CONFIRMED**. After a confirmed higher-low pullback,
a close through its impulse high produces **ENTRY TRIGGER**. Bearish rules are
symmetrical. Swings use two completed candles on each side and become available
only after the second right-hand candle closes. A wick does not confirm a break.

Candidates survive RSI normalization. Their default lifetime is eight completed
setup candles. A continuous stretch is one episode; a new episode needs
normalization first. A close through the reversal's base invalidates its pending
entry. This is internal pattern lifecycle logic, not a suggested stop or exit.

There are no options/OI/GEX dependencies, cross requirements, volume gates,
RR gates, stops, targets, sizing or trade management. Higher-timeframe
support/resistance analysis remains a manual chart check in this minimal version.

## Data and performance

Uses the existing Tastytrade connection and candle router. Snapshots share cached
base candles per contract/interval; warm snapshots request only recent deltas.
Confirmed setup indicators update incrementally only when their completed candle changes.
Developing previews use a temporary copy of that state and never create candidates,
advance reversal states or generate alerts. Turn previews OFF to avoid snapshot
refreshes between setup closes. With previews ON, cached snapshots refresh at the
monitor interval, capped between 15 and 60 seconds; these are not tick-by-tick quotes.
Entry candles are requested only when a candidate has a new completed entry bar.
A round-robin job in the existing bounded scheduler has a 10-second soft work
budget (a started pair may take up to another bounded provider timeout). It never
fans an entire watchlist into the interactive pool. The UI shows coverage and
overdue checks. Large universes or slow feeds increase monitoring latency; the
configured interval is a minimum spacing, not a guaranteed delivery cadence.

Index futures default to the installed `CME Globex Equity` calendar, MGC/GC to
`CMEGlobex_Gold`, MBT/BTC to `CME Globex Crypto`, stocks/ETFs to their selected
NYSE regular or extended session. Extended stock hours use calendar pre/post
boundaries, typically 04:00–20:00 New York time; holidays/DST follow the calendar.
Calendar overrides are available per future. Calendar-library schedules and
provider entitlements must match the traded product; unavailable calendars or
incomplete/misaligned candles suppress detection with a visible status. No
approximate weekday-hours fallback is used. Intraday buckets anchor to the selected
session open and include an explicitly shortened final bucket. 1H/2H/4H/8H candles
aggregate aligned 30-minute source bars instead of assuming native hourly candles
start at 09:30. 8H is futures-only. Standard daily/weekly stock candles retain
regular-session closes even when extended intraday hours are selected.

501 completed candles are required for initial RSI warm-up. Higher timeframes,
especially weekly, can need years of history; insufficient history is displayed.
Roots resolve to verified active contracts at least hourly. A contract change
invalidates the old candidate and re-seeds indicators. No cross-contract level
comparisons are made. Incremental data-gap and correction handling re-seeds
bounded history without rewriting emitted historical alerts.
History caches and saved indicator states are separated by session/alignment
policy. Changing sessions re-seeds readings and retires incompatible pending
candidates; historical records and market data are preserved. If the provider
cannot supply a complete candle, the status identifies the last and expected
close timestamps rather than silently showing a stale number.

## Persistence and delivery

Five additive `mrt_live_*` tables store configuration, readings, setups, events and
health; the existing application outbox and scheduled-job state are reused. No
existing market-data table is deleted or rebuilt. An OS-released SQLite sidecar
lock prevents simultaneous monitor ticks across processes without holding an
application-DB write lock during network I/O. Saved settings use revisions to
reject stale browser writes.

Monitoring starts OFF on first installation and restores its saved state.
Its page switch controls only MRT Live, independently of the global pause. The
existing bounded dispatcher and cross-process lock still prevent duplicate work;
no extra polling thread or browser-dependent worker is started. Turning Monitoring
OFF stops new MRT work and suppresses queued delivery; an in-flight provider read
may finish, but its results are discarded if the saved settings changed.
Disabling Telegram keeps on-screen logging and cancels queued notifications;
reenabling does not replay the quiet period. Notifications are atomically claimed,
deduplicated and expire 120 seconds after the event candle. Recovery transitions
outside that window are historical records. An uncertain delivery remains visible
for reconciliation; automatic retries are intentionally avoided to prevent
duplicate actionable messages. Monitoring is observational; no orders are placed.

## Verification

`python tests/mrt_live_regression.py` covers indicator parity/incremental updates,
causal bullish/bearish structure, replay-prefix parity, persistence, disable and
deduplication behavior, candle integrity and exchange sessions. The dedicated
MRT Live GitHub workflow additionally exercises the production Flask routes and
JavaScript in real Chromium, checks saved switches/symbols and desktop/mobile
overflow, and uploads screenshots. Fixtures are synthetic and use a temporary DB;
passing them does not establish strategy profitability or verify live credentials.

The regression suite also checks mixed microsecond/nanosecond candle and calendar
timestamps, including pandas 3 constructor defaults. Browser checks cover both
master switches across reloads, expanded settings, the opportunity table, alert
history/filtering, desktop/mobile page widths, and page-controlled MRT operation
with other background jobs paused. See the current PR's checks
and screenshot artifacts for results on the published commit. No live broker
credentials are used by these tests.

To compare with TradingView, match symbol/contract, timeframe, regular versus
extended session, and candle window. Compare TradingView's live reading with the
**developing** preview and its preceding completed candle with **closed**. A
different provider, adjustment policy, snapshot age or indicator definition can
still produce differences; these tests do not assert live TradingView parity.

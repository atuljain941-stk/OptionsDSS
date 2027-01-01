# Automatic journal structure warnings

Open directional option trades are monitored automatically. No scanner query, watchlist, per-trade rule or Signal Notifier source needs to be created. EMA13 and HLLH are available as journal and quick-trade entry reasons; these reasons are labels, not requirements for monitoring.

The existing **Signal Notifier global switch** controls these alerts. Keep the app running and Telegram connected. The journal page does not need to stay open. Existing P&L/health toggles and scanner-source intervals do not control this monitor. Enabling the global switch retains its existing effect on any other already-enabled sources; this change does not enable those sources.

| Remaining calendar DTE in Eastern Time | Candle timeframe |
|---|---|
| 16 or more | Daily |
| 8–15 inclusive | 4h |
| 0–7 inclusive | 1h |

DTE is recalculated on every pass. Expired and closed trades are excluded. PS/CB (and explicit long-call/short-put aliases) are bullish and warn on a lower high. CS/PB (and explicit long-put/short-call aliases) are bearish and warn on a higher low. Neutral/ambiguous structures such as IC and Custom are skipped rather than assigning an invented direction; missing/invalid expiry on an otherwise directional trade is reported as an error.

## Confirmation

A swing high exceeds the highs of two candles on each side. A swing low is below the lows of two candles on each side. Both right-hand candles must be completed. Compare that newly confirmed pivot with the most recent prior confirmed pivot of the same kind within the latest 60 completed candles:

- Bullish position: new confirmed swing high is lower than the previous swing high.
- Bearish position: new confirmed swing low is higher than the previous swing low.

Equal highs/lows do not qualify. A break of the swing candle or an EMA crossover is not required. A warning identifies the trade, direction/type, remaining DTE, timeframe, previous/new swing prices, underlying close and confirmation time. It asks for position review and does not place or close trades.

## Sessions, freshness and load

Stock/ETF candles use the regular US session; 4h/1h candles are anchored to the exchange session, including its shorter final candle. Supported futures roots use their existing exchange calendars. Only completed, valid OHLC is considered. Completion observes the existing five-second provider grace period. Missing candles in the last 60 expected session candles or stale latest candles suppress signals and surface a diagnostic.

The existing bounded Tastytrade candle reader and configured Yahoo fallback are reused. Only underlying candles are needed: no option-chain, OI or indicator calculation is triggered. The history request is bounded to approximately 80 bars, then shared delta reads; other callers retain their existing warmup defaults. One in-flight worker processes at most eight distinct symbol/timeframe groups per pass, with a rotating cursor and 45-second soft batch budget. Each provider request retains its own existing timeout. Multiple trades sharing a group reuse the same snapshot.

The worker is offered a pass on the existing roughly 30-second notifier tick. Alerts follow the second confirmation close once fresh data is available; provider latency, a large journal or an already-busy notifier loop can delay checks. This is not a streaming/tick guarantee.

## Persistence and delivery

A new trade or DTE-driven timeframe change records a baseline without sending a historical warning. Subsequent newly confirmed swings can alert independently for each trade, including several different swings in one day. Durable event IDs, a SQLite worker lease, candle watermarks and atomic event/outbox persistence prevent repeats across polls or restarts. A failed write does not consume the signal. There is no backlog of raw price data stored by this monitor.

Signals older than ten minutes are observed without sending a stale warning. Pending notifications expire after ten minutes and recheck the global switch, open position identity, timeframe and latest candle before Telegram dispatch. A trade closed/changed before delivery is suppressed. Delivery is atomically claimed to prevent concurrent duplicate sends; an uncertain interrupted send remains visible for reconciliation.

Only additive tables are created: `journal_structure_state`, `journal_structure_events`, `journal_structure_runtime`. Existing trades and research history are preserved. New events reference the existing `alert_outbox` delivery record.

The open-trades panel shows the rule, global pause, last check and data errors. `GET /journal/structure-alerts` returns per-trade state and recent notification delivery status without fetching prices. Provider failures enter the existing deduplicated job-failure alert path.

Verification: `python tests/journal_structure_regression.py`, existing MRT candle tests, and `python tests/visual/check_journal_structure.py --out visual-results` in Chromium CI. All fixtures are synthetic; no live trade, broker request or Telegram send is required by tests.

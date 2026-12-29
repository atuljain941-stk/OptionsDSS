# EMA Context and first touches

Open **Level Trades → EMA Context · First touches**. Use **New monitor** to save any number of independent named sources. Each source has its own watchlist (up to 60 symbols), candle timeframe, direction, regular/extended intraday session, context thresholds, monitoring switch and Telegram switch. Daily is the default. Available candle sizes: 2m, 5m, 15m, 30m, 1h, 2h, 4h, 8h, 1d, 1w. Exchange-session anchoring applies; daily/weekly use official regular-session candles.

For example, save “Daily Options” on Options Watchlist at 1d, then “4H Pullbacks” on the same or another watchlist at 4h. Both appear as separate sources in Signal Notifier. Enable its existing master switch for automatic scanning. Saving this page does not enable other jobs or the master switch. Opening the page only reads saved state; **Preview** never sends Telegram.

## Minimum EMA gap

Each monitor saves its own **Minimum EMA gap (%)**. Enter `0.5` for 0.5%, `0.25` for 0.25%, or `0` to disable (the backward-compatible default). At the selected candle close, the gap is `abs(EMA13 - EMA50) / EMA50 * 100`. Bullish and bearish entry alerts require a gap at least this value in addition to their existing conditions. The filter applies to all entry contexts; context and watch commentary remain visible when the gap is too small. The results and Telegram commentary show the measured gap and minimum. Changing the threshold establishes a fresh baseline and invalidates old queued alerts. A first touch filtered out for insufficient gap is still consumed; a later touch is not relabelled first.

## Candle-close decisions

All setup and confirmation conditions use the selected timeframe. No lower-timeframe entry is required. Continuation defaults to the first actual price intersection with EMA13 or EMA50 after a known EMA13/EMA50 cross, excluding the cross candle. Each EMA is tracked independently. A confirming close must hold on the trend side, in the favorable half of the candle, after approaching from that side. An unconfirmed first touch is consumed, rather than relabelling a later touch as first. Calendar coverage since the cross must be complete. Unknown crosses or missing candles do not qualify as first touches.

Consolidation requires a break of the prior range with EMA alignment. Reversal describes recovery after an adverse move or stretch; entry alerts require EMA alignment. RSI14 and MACD describe momentum, not extra mandatory filters. Overstretch and repeated crossover whipsaws withhold entry alerts. Thresholds are editable. These classifications are descriptive, without a claimed probability or option return.

## Monitoring and delivery

Sources use the existing Signal Notifier runner and durable outbox. One-minute polling checks only newly completed candles (five-second completion buffer); unchanged candles reuse saved readings. A 45-second scan budget and persistent round-robin cursor bound each source. Coverage/errors are visible under scan details. Alerts may arrive after the close due to polling, provider response and delivery latency.

First scheduled reading, engine-policy change or futures-contract change establishes a baseline; historical signals are not replayed on enable. Signal identity includes source, symbol/contract, timeframe, session, direction and close timestamp, so independent monitors can alert on the same symbol. Delivery rechecks switches, current settings, universe membership, expiry and signal validity. Telegram-off signals remain in screen history. Master-off pauses automatic work. The existing optional AI gate is respected. Underlying close is a reference, not an option fill.

## Stored market context and morning note

Alerts append SPY and the symbol's mapped sector ETF daily regime, using the latest completed daily candle at the signal time. These snapshots are persisted and reused across monitors. Unavailable sector mapping/data is labelled explicitly; broad-market ETFs/futures have no sector assignment. Market/sector alignment informs commentary without blocking otherwise valid signals.

The existing premarket commentary includes improving/weakening sectors versus SPY and up to six daily watch candidates from configured EMA monitor universes. Its default schedule is 09:30 America/New_York; existing saved schedule overrides remain respected. It uses prior-close information, never opening-bar inference. Daily regime snapshots and morning briefs are additive SQLite tables. No independent Telegram morning job is created and no live Delta Flow collectors are enabled.

## Validation

`python tests/ema_context_regression.py` checks bullish/bearish causality, first-touch history, missing data, source isolation, stored regimes, durable dedupe and dispatch guards. `python tests/visual/check_ema_context.py --out visual-results` exercises the actual page and JS against synthetic APIs in Chromium, including independent monitors and mobile layout. No test sends Telegram or uses live credentials.

## Overstretch → CISD on Level Trades

The Level Trades navigation now includes **Overstretch → CISD**. It uses the same independent saved monitor/watchlist controls and Signal Notifier outbox. Choose the framework, a **daily or weekly setup candle**, and a separate **1H or 4H confirmation candle**. Two monitors can use the same watchlist with different setup/confirmation pairs. Defaults: RSIDiff90 magnitude 20, signed close/EMA13 distance at least 1.5 ATR, and a five-setup-candle watch window. A 501-completed-candle warm-up and complete calendar coverage are required. Bullish candidates require negative RSI/EMA stretch; bearish candidates require positive stretch. The existing minimum EMA gap setting also applies.

Stretch is a watch condition. CISD requires a completed close through the opening price of the opposing delivery sequence, using the existing causal CISD primitive. Default alerts occur on the fresh confirmation close. **Require a later MSS after CISD** is optional and stricter: it waits for a later close through a structure level that was already confirmed/frozen when CISD occurred. The setup must have been known before the confirmation candle, with no future pivot or forming-bar lookahead. No EMA13/EMA50 crossover is required for this countertrend framework. A daily pullback is not labelled a guaranteed weekly trend reversal. Resistance/support remains chart-review context, not an automatically verified filter.

Only stretched candidates load lower-timeframe history. The unchanged higher-timeframe stretch reading is reused while new lower closes are checked. Opening the tab and previews never send. First scheduled read/configuration changes establish a baseline. New closed-candle alerts retain SPY/sector context and optional **already-stored, fresh, direct-symbol** CVD; no CVD provider requests occur during entry scans, and CVD availability never gates a CISD alert. Index futures CVD is never substituted for a stock's CVD.

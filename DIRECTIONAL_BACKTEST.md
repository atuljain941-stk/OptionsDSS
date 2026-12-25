# Main Backtest: Candle-close directional test

Open the main **Backtest** page and select **Candle-close test**. The existing
Replay Lab, legacy spread backtest, OI Walls and API Tester remain available.
No backtest starts on page load. A manual run uses one bounded worker with
progress/status and cancellation; it does not enable a notifier or scheduler.

## Example

- Scanner: a saved/built-in scanner, or custom query
- Query: `CrossAbove(ema13, ema50)`
- Universe: a watchlist, or `SPY,QQQ,IWM`
- Entry dates: 2026-01-01 through 2026-04-01, inclusive
- Entry/evaluation timeframe: 1h
- Strategy direction: Bullish (explicit; never inferred from the query)
- Holding period: 5 calendar days or 5 trading sessions
- Stayed-favorable rule: every subsequent close, or every candle high/low

Unqualified indicators use the selected entry timeframe. Explicit timeframe
arguments in a query override it. Entry is the matched candle's close, not the
daily close. The range controls new entries; outcomes may extend beyond its
end date. Each true query bar is a separate signal; use crossing predicates
or disable overlapping trades if you do not want repeated entries while a
condition remains true. With overlap off, another entry requires the previous
holding window to have ended.

## Two independent outcome scores

**Ending price** wins when the exit is strictly above entry for bullish or
strictly below for bearish. A flat ending is reported separately and is not a
win. **Stayed favorable** checks only subsequent candles, through the exit:

- Close mode: no completed close moves to the unfavorable side of entry.
- High/low mode: no low moves below a bullish entry / no high above a bearish
  entry. The first breach is reported as a candle interval, not a known tick.
- Touches are allowed by default for path checks; uncheck to count equality
  as a breach. The touch setting does not change the strict ending-price rule.

The entry candle's earlier wicks are EXCLUDED. An ending winner can fail the
path test. Results include requested maturity, expected/actual exit time and
price, first breach interval, directional return, MFE, MAE and data status.
MFE/MAE are favorable/adverse excursions of the underlying after entry, not
option returns or optimized stops/targets.

## Time and coverage

Times use America/New_York and the NYSE regular-session calendar. 1h/2h/4h
buckets start at 09:30 ET and include the final shortened session bucket.
Higher aggregates require every constituent candle; no filling or interpolation.
Daily/weekly/monthly/quarterly candles require complete constituent sessions.

Both holding modes preserve the entry's Eastern clock time across DST.
Calendar mode adds calendar dates; trading mode advances by NYSE sessions,
excluding holidays/weekends. If that date closes early, maturity clamps to its
session close. Exit uses the first EXPECTED completed entry-timeframe candle
at or after maturity. A weekend/holiday maturity therefore rolls to an actual
subsequent expected close. Both timestamps are shown in results.

Missing exit data means incomplete horizon, not an exit at another convenient
observed bar. If the exit exists but intervening candles are missing, ending
price can be scored while path survival and excursions remain unknown.
Each score uses its OWN known-result denominator. No missing future bar is a
win, and entries stop at the requested end date. No trades are force-closed at
the last available price. Coverage, skipped contexts and errors are visible;
partial-universe results are labelled.

## Historical data and supported queries

Local history is the default and cache files are opened read-only. Reads reuse
`price_cache`, market-data `market_bars` daily rows, `intraday_price_cache`
hourly rows and timestamped `intraday_2m_price_cache` rows where available.
Legacy timezone-free hourly cache labels are Eastern; aware labels retain
absolute time. Optional historical provider fill uses the existing market-data
adapter, respects retention limits, and does not persist or replace cache data.
Old intraday periods require genuinely retained local history.

Signals use only complete candles available at each simulated timestamp.
Causal indicator series are prepared once and sliced at each timeframe's
cutoff. RSI90 maturity is preserved; unrequested indicator factories are not
computed. Price-action helpers receive the historical as-of clock. Warm-up
history precedes entries and does not create earlier trades. Large price
 discontinuities require verified split-adjusted history before replay.

Saved/custom PRICE-ONLY expressions supported by the existing price replay
allowlist can be tested. Queries requiring present-day OI, earnings, sector,
fundamentals or other unavailable point-in-time data are rejected explicitly;
the engine never silently substitutes today's values. Watchlists use current
membership, not a reconstructed historical constituent universe.

## Limits and exports

The UI exposes maximum symbols (up to 500), evaluations (up to 500,000), and a
manual runtime limit (up to 900 seconds). One replay runs at a time; no unbounded
job queue. Exceeding a runtime/evaluation/trade cap fails the run explicitly
rather than publishing truncated win rates. Up to three job results are kept
in process memory, with no new database tables. CSV and JSON exports include
the underlying outcomes. Browser pagination does not truncate exported trades.

This is an underlying directional test, not historical option P&L, a fill/slippage
simulation, a survivorship-free study, or a claim of profitable expectancy.

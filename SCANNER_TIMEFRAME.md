# Scanner Builder query timeframe

Select **Query timeframe** beside Watchlist and Benchmark in **Query & Run**, then Run on watchlist or Validate. Changing the dropdown does not start work automatically or rewrite the query.

`CrossAbove(ema13, ema50)` follows the selection. This also applies to raw OHLC, Shift/priorDay, nested saved `scan()` expressions and unqualified result-column expressions. Explicit `close[1d]`, `ema13("1h")`, and function timeframe arguments retain their meanings. Existing explicit daily result columns remain daily.

CISD supports a dynamic timeframe placeholder so its other positional settings remain configurable:

```
CISDThenMSS("bull", "selected", 20, 5, 0, 2, false)
CISDThenMSS("bear", "selected", 20, 5, 0, 2, false)
```

Arguments: side, timeframe, lookback, maximum wait, signal age, pivot bars, require later MSS. `false` means CISD only; `true` requires the subsequent MSS. Use positional values, not `requiremss=false` inside the call. A quoted fixed timeframe still overrides the dropdown. For backward compatibility, omitted CISD timeframe retains its pre-existing 1h default; use `"selected"` to opt in.

Save/Update stores the selection on the scanner definition; Load restores it. Run saved evaluates the saved query using the currently selected dropdown timeframe. Last executed query caching also stores the selection. Saving is explicit: running at another timeframe does not change the definition's stored timeframe.

Signal Notifier **Scanner Query** sources linked to a saved scanner use that scanner's stored timeframe. Separate saved scanner definitions can hold the same query at 1h and 4h. Unlinked/custom sources keep their previous daily default. Referenced `scan()` expressions inherit the caller's timeframe; they do not switch to a referenced definition's saved timeframe. Backtest entry/evaluation timeframe continues to control replay independently.

The schema change only adds `default_timeframe` (default `1d`) to scanner definitions. No market history is deleted or rebuilt. Selected timeframe is included in optimizer learning scope, and adaptive and legacy evaluation use identical defaults. Price freshness and candle/session handling retain the existing data-source rules; the dropdown does not grant access to missing intraday history or change session settings.

Validation: `python tests/scanner_timeframe_regression.py`; Chromium `python tests/visual/check_scanner_timeframe.py --out visual-results` (synthetic provider APIs).

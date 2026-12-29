# Three-candle reversal primitive

```
ThreeCandleReversal("bull", "selected", 1)
ThreeCandleReversal("bear", "1h", 5)
```

Arguments are positional: direction, timeframe, recent completed rejection-candle count.

- Direction: `bull` or `bear` (bullish/long and bearish/short aliases also accepted).
- Timeframe: any Scanner Builder timeframe; `selected` or omitted follows the Query timeframe dropdown. Explicit `1h`, `4h`, `1d`, etc. overrides it.
- Lookback: 1–500; `1` means the latest completed candle must complete the pattern. `5` means the rejection candle may be any of the latest five completed candles, ages 0 through 4. Each candidate still requires its own two preceding candles. Default 1.

Bullish conditions match the expanded query:
1. First candle is bearish, with body at least 60% of its high–low range.
2. Middle candle's body is at most 30% of its range; its range is at most 75% of the first range. Its colour does not matter.
3. Last candle is bullish, with body at least 60% of its range, and closes strictly above the first candle's body midpoint.

Bearish is the exact directional mirror. Zero-range, malformed, non-finite or missing OHLC does not qualify. All three candles must be completed. This is pattern detection, not a break of the rejection candle's high/low, a support/resistance test, or a guarantee of reversal. No indicator, volume, OI or GEX dependency is added.

For a watchlist alert on a newly completed pattern, use lookback 1 and the existing Signal Notifier source/session/candle-close schedule. Larger lookbacks intentionally remain true while a recent pattern stays in the window; normal source alert deduplication still applies. Saving/Updating the scanner stores its selected timeframe for linked saved-scanner sources. The primitive does not enable monitoring or Telegram itself.

`Shift(ThreeCandleReversal("bull", "selected", 1), 1)` checks the previous completed candle. Historical replay uses point-in-time completed data and only lookback + 2 warmup candles for this primitive, plus any other query requirements. Existing price-action completion/calendar rules apply; this does not add a new session or exchange model.

The function appears in primitive search/autocomplete and is accepted on the price-only scanner/backtest path. It uses already-loaded OHLC and performs no provider fetch or database write.

Validation: `python tests/three_candle_reversal_regression.py` tests exact expanded-query equivalence, mirrored signals, each filter, recent-window boundaries, forming-candle exclusion, Shift, all supported timeframe routes, invalid inputs, price-only routing and minimal backtest warmup.

# Tastytrade CVD validation and aggregate capture

Open **Level Trades → CVD feed check**. Choose up to six futures, crypto pairs (e.g. BTC/USD) or traded stocks, 5m/15m/30m aggregates (15m default), and a stock session. **Validate & store aggregates now** explicitly tests the deployment's saved Tastytrade connection. Opening or refreshing the page reads saved results only. Save an enabled capture to use the existing Signal Notifier runner/master switch; nothing starts implicitly and Delta Flow collectors are not enabled.

## What was established from the feed/SDK

The existing `Trade` buffer is a last-trade/quote classifier, not evidence of a complete aggressor tape. dxFeed documents this distinction. The current Python TimeAndSale model declares integer size, which is unsuitable for assuming fractional crypto precision. This implementation does not use that buffer or infer delta from candle direction.

The SDK's native Candle model exposes Decimal `volume`, `bid_volume` and `ask_volume`. Capture uses those provider aggregates through the existing shared, routed candle connection. Official instrument metadata resolves a specific active futures contract or the equity/crypto streamer symbol. Futures roots are resolved before data capture; contract rolls remain separate. Crypto is provider/venue-specific, not an all-exchange or spot/perpetual composite.

References:
- https://docs.dxfeed.com/dxfeed/api/com/dxfeed/event/market/TimeAndSale.html
- https://docs.dxfeed.com/dxfeed/api/com/dxfeed/event/candle/Candle.html
- https://github.com/tastyware/tastytrade/blob/master/tastytrade/dxfeed/timeandsale.py
- https://github.com/tastyware/tastytrade/blob/master/tastytrade/dxfeed/candle.py
- https://developer.tastytrade.com/docs/concepts/streaming/

## Runtime support gate

A symbol produces a numeric CVD only when every expected completed aggregate from the selected anchor is available, belongs to the resolved streamer, has finite nonnegative total/bid/ask volumes, and bid + ask reconciles with total volume (small numerical tolerance). Missing fields, holes, removals, incomplete transactions/snapshots, invalid prices or zero observed volume withhold CVD. Crypto additionally requires observed fractional volume before its precision path qualifies. Forming and future bars are excluded. No missing volume is silently filled with zero and no other provider is substituted.

The method is explicitly labelled **provider bid/ask aggregate CVD**, not an independently audited exchange-aggressor tape. These consistency checks cannot prove that a provider supplied every market print or that its trade-side classification is perfect. The development workspace lacks the installed broker SDK/live credentials, so live entitlement/field availability must be established by the in-app check. Unsupported symbols remain unavailable rather than displaying synthetic CVD.

## Storage and refresh

Only completed aggregated rows are persisted: total/buy/sell volumes, delta, CVD, close and timestamps, plus validation/contract/session metadata. No TimeAndSale or Trade prints are stored. Repeated/corrected aggregate timestamps replace previous rows; they are never added twice. Each refresh rechecks the current session to pick up historical revisions. Scheduled captures reuse the same completed interval; manual validation can force a new check. Resolution is cached for at most an hour and never beyond a futures contract's expiry.

Anchors are the futures exchange session, UTC day for crypto, or selected regular/extended stock session. Session totals require complete coverage. A new contract/anchor cannot inherit the old cumulative sum. Unsupported exchange-break schedules fail closed. Fetches have per-request and per-run budgets. A failed refresh revokes the current supported status while preserving historical aggregates. Stored history is additive; existing application tables are not rebuilt or purged.

## Reversal use

CVD is optional evidence, not a trigger or a required gate for Overstretch → CISD. The scanner reads only a fresh, validated direct-symbol result whose bar closes no later than the confirmation candle; it never fetches CVD during a stock scan. Price structure remains the trigger. A rising or falling CVD number alone is not labelled absorption, divergence or a reversal, and ES/NQ flow does not stand in for an individual stock's executions.

## Tests

`python tests/stretch_cvd_regression.py` covers causal CISD/mirrored bullish-bearish behavior, later MSS, missing/forming history, native fractional aggregates, deduplication/replacement, missing fields, unreconciled volume, wrong symbols, stale/future context, persistence/revocation and provider-call caching. Chromium checks exercise both pages with synthetic APIs; no test contacts brokers or sends Telegram.

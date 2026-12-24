# Market data connection and price fallback

Open **Connections → Market data**, `/connections/market-data`, or the existing
`/realtime/setup` link. No connection test or collector starts just by opening it.

1. Paste the production OAuth application's **Client Secret** and the refresh
   token obtained from **Create Grant**. Client ID is not needed.
2. **Test without saving** checks OAuth and a SPY quote directly against the
   production API; it bypasses cached SDK credentials and does not save inputs.
3. **Save & reconnect** stores both credentials using the existing app settings,
   reloads the feed's in-memory credentials and retires the old candle socket.
4. **Test saved Tastytrade connection** checks OAuth, a SPY quote and native
   15-minute DXLink candles. Yahoo cannot make this test pass. Results include
   HTTP status, safe error descriptions and provider timestamps; secrets/access
   tokens are never included in the diagnostic response.

Saved settings take precedence over environment variables. Production and sandbox
credentials are separate; these tests deliberately use production only. If a fresh
matching production grant still returns `invalid_grant / Invalid JWT` on the direct
test, contact Tastytrade API support with the error and test time, without sending
credentials. Regenerating a client secret invalidates its previous grants.

The personal-grant/refresh-token flow does not use a browser callback. A previous
setup example used `http://localhost:8000`; changing its port to the app's `5050`
does not repair `invalid_grant`. A future authorization-code integration would
need a real callback handler and an exactly matching registered redirect URI.

## Automatic Yahoo price fallback

Each Signal Notifier source has its own saved **Fetch live prices and refresh
query indicators before each run** switch. On requests fresh candles before
query evaluation. Off uses stored candles, suppresses provider price/candle
fetches and does not queue automatic backfills; unavailable history is skipped.
The source's regular/extended candle setting and run window remain independent.

Scanner query indicators are calculated on demand using the existing formulas.
An EMA13/EMA50 query does not eagerly calculate RSI, MACD or other EMA periods.
RSIDiff90 calculates RSI14 and its EMA90 dependency and retains its maturity
requirement. Partial query snapshots never enter the shared full-snapshot caches.
Conviction is computed only when its source threshold requests it; explicitly
selected trade/scoring filters and result expressions can require extra data.

The page's switch is saved as `yahoo_price_fallback` in the existing settings table.
It defaults on for this requested fallback. It does not enable any scheduler or
scanner. Turning it off clears relevant in-memory price caches and recalibrates
MRT's provider policy.

Tastytrade is tried first. If prices/candles are unavailable, eligible equity/index
symbols can use Yahoo price history through the native yfinance history client.
Yahoo requests are limited to scoped read-only chart/cookie endpoints; options,
OI, Greeks, order execution and trade streams are never supplied by this fallback.
Exact futures contracts are not replaced by Yahoo continuous contracts or ETFs.

Fallback quotes carry `source=yfinance`, their original timestamp and
`freshness=delayed_or_unverified`. They are never labelled verified live ticks.
Realtime charts show a fallback warning; delayed prices are not stamped onto a
forming candle as though received live. MRT shows the provider in its monitor,
retains completed-candle/coverage checks, reseeds on provider changes and rejects
setup/entry histories from different providers. Insufficient warmup remains an
error. Yahoo intraday retention may therefore prevent some timeframe combinations.

Calls use bounded concurrency, short positive/negative caches and per-request
network timeouts. Invalid OAuth grants have a 60-second retry cooldown across the
shared feed; saving new credentials clears it immediately. Signal Notifier's
refresh-before-run policy bypasses positive adapter/fallback history caches while
retaining short failure backoff. Scanner outputs include `price_providers`.

Scanner refreshes prioritize SPY and custom benchmarks before the watchlist.
One shared two-worker pool services downloads across overlapping requests. The
scan's deadline is inherited by the adapter and worker contexts: completed
symbols are retained, expired work is not queued, and outstanding provider calls
keep their worker slots until they finish. A blocked symbol cannot force an
executor shutdown wait on the request thread. Partial coverage is shown on the
notifier source row; unavailable symbols never fall back to stale price records.

## Validation

`python tests/market_data_connection_regression.py` covers credential reload,
provider failover, source/session/timestamp preservation, transport restrictions,
error redaction, per-symbol failures, direct OAuth probes and Flask routes. CI also
runs existing safety/data/scanner/MRT suites and
`tests/visual/check_market_data_connection.py` in Chromium using fixture APIs.
No live account credentials are embedded in these tests.

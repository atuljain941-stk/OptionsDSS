# Scanner Builder error details

Run, Run saved and Validate share a persistent error-details panel immediately below Query & Run. A failed run shows the actual returned message in the status line and panel, HTTP status, scan stage, exception type and reference ID when supplied. It clears prior result/CSV rows so they cannot be mistaken for the failed query's output. Successful retries clear the error panel.

HTTP 200 with symbol errors, timeout symbols or result-column errors is displayed as **incomplete / partial coverage**, including when some symbols matched. It is not labelled simply successful validation. The panel lists the affected symbol or column, stage, timeframe and expression when known, and the returned cause. Server-returned detail limits are disclosed; missing rows are not fabricated.

Possible fixes are suggestions based on evidence in the error: check function signatures for parsing errors, refresh/backfill requested histories for missing candles, check authorization for invalid grants, reduce the universe/check connectivity for timeouts, and update/restart for known Windows source-decoding failures. These do not claim to diagnose an unavailable provider or replace sufficient warmup history.

The API preserves per-symbol evaluator exceptions in its error list instead of only attaching them to rejected rows. The evaluator records the deepest failing function expression and its explicit/inherited timeframe. Result-column runtime exceptions are returned too. Price-refresh failures preserve provider-specific symbol reasons. No stale data is accepted as part of this diagnostics change.

Unexpected request failures return structured JSON rather than relying on Flask's generic HTML 500 page. Each request receives a reference ID; unexpected failures log that ID, stage, exception type and server traceback. Tracebacks are not returned to the browser. The reference is also printed with the scan's existing attribution line. Authentication-like token values are redacted from displayed/copied diagnostic text.

If a proxy, process crash or older server returns HTML, empty/malformed JSON, a network error or a browser timeout, the client reports that response/transport problem and HTTP status where available instead of losing it in a JSON decoding exception. It does not display raw HTML responses. Copy error details copies the bounded report, not broker credentials or the full watchlist/query payload.

This does not change query syntax, EMA/ATR/crossing logic, timeframe selection, alert schedules or provider fallback policy. The user's weekly EMA13/EMA50 + 4-hour ATR crossing formula is covered by a parser/evaluator test. Its live failure is not inferred from a screenshot saying only “Error”; rerun it after updating to reveal the actual failing stage and cause.

Validation tests use synthetic OHLC, mocked requests and temporary state. Browser coverage checks parser errors, HTML HTTP 500, JSON exceptions during Validate, partial-symbol errors, retry clearing and desktop/mobile rendering. No broker request, Telegram message or automatic scan is initiated by opening the diagnostics script.

# Tastytrade-only data and owner-protected operations

This change addresses the five reported findings without deleting or replacing
existing data. Deploy/restart is required for the new policy to affect a running
installation. No broker account is connected, disabled remotely or flattened by
the development process.

## First-time setup without a lockout

1. Start the updated app using the existing `OIAPP_DB_PATH`. Schwab and ICICI
   initialize **disabled**, even when old credentials or old live flags exist.
   A missing owner password never enables either broker and does not stop the
   Tastytrade data feed. The migration turns pre-existing legacy live flags off.
2. Configure the existing Telegram bot and destination in the app's Telegram
   settings. Use a destination you control. No development test code is sent.
3. On the machine running the app, use the same Python environment and run:

   ```powershell
   python scripts/configure_broker_access.py --db "T:\ajain33\data\options_data.db"
   ```

   Use your actual DB path if different. The explicit path must already exist;
   this avoids silently creating a second database after a typo. Enter the
   passphrase twice when prompted. It is never passed on the command line,
   printed, returned by HTTP or stored as plaintext. The database stores a
   Werkzeug password hash in `broker_owner_security`. Setup enrolls a fingerprint of the
   current Telegram bot/destination and leaves both brokers disabled.
4. Open **Connections → Owner broker controls** to inspect the policy. There is
   no default password and no HTTP endpoint that lets the first visitor claim
   the installation. If Telegram was not configured at step 3, configure it and
   rerun the local setup command. The same command provides local recovery if
   the password is forgotten; it disables both brokers and revokes pending MFA.

Changing Telegram's bot or destination invalidates MFA enrollment. Re-enroll
locally after an intended change. Codes are delivered using the enrolled
configuration captured for that request; an HTTP settings change cannot
redirect an outstanding approval.

## Deleting data safely

SQL Viewer remains available at `/sqlviewer/sqlviewer`.

- Inspection uses a real SQLite read-only connection and an authorizer allowing
  specific market-data tables and functions. Broker credentials, settings,
  password hashes, MFA challenges, SQLite schema inspection, attachments,
  extensions and arbitrary writes are unavailable. Queries are bounded by time,
  row count, result size and expression limits.
- To delete, write `DELETE FROM approved_table WHERE ...`, enter your owner
  password and request a Telegram code. The Telegram message shows the exact
  operation. Enter that code and approve the deletion.
- Clearing a whole table requires the explicit whole-table confirmation box.
  Only DELETE is permitted; DROP/ALTER/UPDATE/INSERT are not substitutes.
- The code is valid for five minutes, one exact normalized statement and one
  execution. Five wrong attempts lock the challenge. Password failures are
  rate limited separately. Code requests are limited to one per minute.
- Changing the query or confirmation invalidates the approval. Concurrent workers
  cannot consume a code twice. Deletion and its audit record commit together;
  a failed attempt consumes the approval but cannot authorize a different query.
- SQL results are rendered as text, not HTML. Raw observations are kept until
  you explicitly perform an approved deletion. The daily/capture views are
  read-only; clear the underlying `options` table when that is the intended task.

## Broker enablement and live trading

Default data provider is Tastytrade. Tastytrade order submissions are blocked;
its connection is used for data only. Existing quote/history callers use the
Tastytrade adapter, while direct Yahoo requests and automatic Schwab/CME
fallbacks are removed or denied. Provider fields that Tastytrade does not supply
here, such as verified issuer/analyst history, remain unavailable rather than
coming silently from another feed. Historical rows already on disk are retained.
Daily candle labels use the provider candle's UTC date; intraday candles retain
actual timezone-aware timestamps. Corporate-action verification remains
necessary for discontinuous histories.

Schwab and ICICI require password plus Telegram approval to enable access.
Live trading is a **separate permission** with another approval. A broker-access
approval cannot turn on live trading, and an approval for one broker cannot
turn on the other. Permission revisions prevent a pending approval from
re-enabling access after it was disabled. Disabling remains available without
MFA so access can be shut off promptly. Legacy toggle APIs cannot bypass the
owner policy, and credential-reveal routes remain blocked.

The guards apply at application routes, broker helpers, SDK client access and
shared HTTP clients. A disabled ICICI status check does not restore a saved
session. Broker strategy/position-monitor ticks return a skipped status while
the broker is disabled. These controls do not replace host security or normal
application/network access controls; a person who controls the database file or
application process remains an administrator.

## Partial fills and uncertain submissions

A position in `OPENING` state and an execution batch are persisted **before**
the first live leg. Each submission is recorded before the broker call, its
order ID is saved before proceeding, and confirmed fill data is recorded before
the next leg. A timeout, exception, rejected later leg or uncertain native
combo leaves a `RECOVERY_REQUIRED` record, including known orders/fills. New
openings on that broker are blocked. Unconfirmed simultaneous live mode is
disabled. If the initial database write fails, no broker submission occurs.

There is no blind automatic flattening: a timed-out order may still fill, and
an inferred offset can create extra exposure. Review the broker's orders/fills,
cancel pending orders and resolve exposure there. Disable broker access, then
use the MFA-protected recovery confirmation in Connections after explicitly
confirming the affected exposure is flat. The app records that owner attestation
and closes the corresponding recovery record. It sends no closing order as part
of this confirmation. Existing broker positions are not closed by disabling the
integration. Archived execution records are unavailable through generic SQL.

## Database writes and health

Connection and cursor execute/executemany/executescript paths abort a failed
transaction, release the Python writer lock, and propagate the failure. Commit
failure also rolls back; writer-lock acquisition has a bounded timeout. A failed
statement aborts the **whole transaction**, so callers must retry the unit of
work, not assume earlier uncommitted statements survived.

`/healthz` checks actual SQLite read/write readiness with bounded
`BEGIN IMMEDIATE`/rollback probes and returns HTTP 503 when the write path is
blocked/unavailable. A probe creates no permanent table or application row.
`/healthz/fast` remains process liveness. Transient legitimate writer activity
can temporarily make readiness busy; that is distinct from a dead process.

## OI and expiration calculations

The additive `options_daily_latest` view selects the newest observation for
`(symbol, expiration, type, strike, date)`, ordered by saved fetch timestamp with
row ID as a tie-break. OI can decrease; the view does not choose MAX(OI).
`options_capture_latest` similarly removes duplicate contracts within an exact
capture while preserving separate intraday captures. Raw observations remain
unchanged. Daily aggregation, PCR, large-OI change, weekly pin, strike walls,
near-price OI, canonical weekly reads and saved GEX capture reads use these
canonical sources. Summing across different contracts/expirations still works.

Calendar/GEX models use calendar-day fractions (365-day basis); the legacy `trading_price` API retains its explicit 252 trading-day basis.

Shared price/delta/gamma models no longer clamp fractional/zero time to one day
or invent a fallback premium on invalid inputs. At expiration they return
intrinsic value, boundary delta (ATM convention 0.5/-0.5) and zero modeled gamma.
Standard US equity GEX/strategy paths use the exchange session close, including
early closes, to retain remaining same-day time. Other settlement conventions
must use their actual contract timestamps. These remain simplified scenario
models, not executable prices or evidence of profitable trades.

## Validation and rollout

Run `python tests/security_hardening_regression.py` and
`python tests/earnings_swing_regression.py`. Tests use temporary databases and
stub Telegram/broker submission functions; no production deletion, OTP or order
is performed. CI installs Flask/Werkzeug and the exchange calendar so the MFA
and route tests run as well as the standard-library database tests.

Review, back up the existing database, stop the old process, pull the existing
work branch and restart normally. Confirm Connections shows both brokers off,
then perform the local password/Telegram enrollment above. Do not test by
submitting an actual live order. Live authenticated data/SDK interoperability
still needs an operator check against the configured Tastytrade account.

Rollback should keep broker access disabled and preserve all `broker_owner_security`,
`broker_access*`, `security_challenges` and `execution_*` records. Reverting to
old live-by-default code restores the original risks; do not restart old trading
workers without separately disabling them. No migration drops/rebuilds tables.

References: [SQLite authorizers and transaction APIs](https://docs.python.org/3.12/library/sqlite3.html),
[Werkzeug password utilities](https://werkzeug.palletsprojects.com/en/stable/utils/),
[Tastytrade market data](https://developer.tastytrade.com/docs/concepts/market-data/) and
[streaming fields](https://developer.tastytrade.com/docs/guides/stream-market-data/).

# Earnings continuation: implementation and operating guide

Current policy: Tastytrade-only data, with Schwab and ICICI disabled until owner password plus Telegram approval. See [security and data-mode setup](SECURITY_AND_DATA_MODE.md).

Confirmed setups are never removed because reward:risk is low. `advisory_rr`
produces a warning only. Stops remain tied to observed earnings structure.
Confirmation, current executable entry eligibility, notification delivery,
hypothetical research outcomes and actual holdings are separate records.

This is a forward-collection and decision-support baseline, not a validated
profitable strategy. There is no order placement. No production deployment or
external test alert is part of this change.

## What is implemented

| Area | Behavior |
| --- | --- |
| Navigation | `/earnings-swing/`, linked from Signal Notifier; watchlist selection, strategy JSON, disabled schedule creation, previews, expandable evidence, position recording and full JSONL export |
| Earnings evidence | Append-only verified event/revision import. Actual release, original passage/source URLs, information changes, publication/availability/server-receipt timestamps retained. Server receipt cannot be backdated. Date-only existing calendar is not promoted to verified event evidence. |
| Price confirmation | Separate bullish/bearish models; two or more completed closes beyond earnings boundary, configurable ATR buffer, retest/depth/contraction context, structural failure and time expiry. A crossed level alone does not confirm. |
| Price references | Pre-release close, reaction OHLC and gap, developing/completed earnings-week ranges, pre-event swing obstacles, explicitly estimated regular-session daily-volume event VWAP. In-session release day is excluded from VWAP estimate. |
| Sessions | Existing NYSE calendar dependency, UTC persistence/New York display semantics, holidays/DST/early closes. H4 anchor 09:30 ET; 13:30–16:00 final shortened bar retained only when complete. |
| Context | Since-pre-release-close/20/60-session stock-versus-sector/index and sector-versus-index relative returns, absolute return/volatility, weak/strong market-session behavior, daily RVOL and same-completed-bucket H4 RVOL when supported. Current sector mapping is explicitly not a historical mapping. |
| Options | Existing Tastytrade feed reused with provider quote timestamps, at most five live chain attempts per scan by default, only after price confirmation; least-recently-attempted candidates rotate first. Provider quote timestamps, undelayed response, standard deliverables and 100 multiplier required. Fresh normalized chain imports also supported. |
| Economics | Shares reference benchmark, ATM/moderately ITM call/put, debit vertical. Observed ask buys/bid sells plus configured slippage/fees. Contractual risk versus planned exit/gap-scenario loss; fast/slow target, sideways, failure, adverse gap and IV expansion scenarios. Pre-expiration values are explicitly approximate and distinct from expiration maximum payoff. |
| Flow/IV | Ordinary OI stays daily context, never evidence of buying/writing/covering. Licensed observed open/close imports retain coverage/methodology/facts. Observed-flow-required variant fails closed without fresh entitled observations. Comparable-delta IV skew and term context shown where supported. |
| Persistence | Every scanned symbol/direction, including failed-data decisions, retained on recorded runs. Original confirmation snapshot/entry/stop/target/horizon stay fixed. Source revisions cannot silently create a fresh lifecycle for the same event/rules/source. |
| Scheduling | Existing Signal Notifier type `earnings_swing`; new sources disabled even if a create request says enabled. Global and source switches both required. No scan on page view or automatic new schedule on restart. Interval or explicit ET time slots; time misfires older than 15 minutes skipped. |
| Concurrency | Global persistent scan lease, owner-checked renew/release, serial watchlists, bounded symbol/chain limits, zero-pending-queue manual worker. No monitoring or learning on HTTP request threads. |
| Notifications | Atomic producer record/outbox insertion and state/eligibility dedupe; atomic delivery claim across workers; recheck global/source/Telegram flags immediately before dispatch. Confirmed entries expire from the outbox after 15 minutes. No external alert during manual tests. |
| Positions/risk | User-confirmed actual fills or separately labeled hypothetical holdings; position revisions have an append-only audit ledger. Recorded actual open max-loss, symbol/sector/catalyst counts and aggregate budget gate new entry eligibility without hiding the signal. |
| Outcomes | Confirmed setup and separately labeled unconfirmed-reference underlying H4 target-before-invalidation at 1R/2R/3R, time/structural/gap exits, MFE/MAE, intrabar ambiguity. Gaps use opening price when it crosses the invalidation; no assumed stop-price guarantee. |
| Adaptation | Separate after-18:00-ET worker, only when an enabled earnings source allows `auto_learn`. Evaluates immutable entry-time features. Fixed ranking challengers, chronological horizon purges, date-cluster bootstrap, champion comparison and sealed final block. Cannot change RR policy, stops, confirmation, sizing or order behavior. |

## Exact setup

1. Install the repository's existing requirements in the application environment.
   Set `OIAPP_DB_PATH` to the existing database path before starting the app.
   Run the normal backup process; this migration never replaces the database.
2. Start the application normally. Startup creates only the `es_*` schema below;
   it does not enable a scanner. Open Signal Notifier → **Earnings continuation**.
3. Select a saved watchlist. Include liquid US symbols with completed daily and
   hourly bars available through the existing collectors. Supply explicit
   `sector_overrides` such as `{"AAPL":"XLK"}` if current sector lookup is missing.
4. Import an actual, sourced event. Use issuer investor-relations material or a
   licensed provider. Verify the release time, original passage and information
   direction; a static analyst Buy/Hold/Sell label is insufficient.
5. For automatic options pricing, configure the existing Tastytrade connection. No new credential store is added. Missing/delayed data, quote times,
   Greeks or standard-contract metadata leave the confirmed signal visible and
   option execution eligibility unavailable. `live_quotes:false` disables these
   requests. `max_live_chains` bounds requests per run (default 5, maximum 10).
Quote freshness defaults to 180 seconds; flow freshness has a separate `max_flow_age_sec` default of 900 seconds, without relaxing quote freshness.
6. Set strategy JSON and click **Run dry-run preview**. This queues a bounded
   background preview and never sends an alert or records a hypothetical fill.
   Dry-run broker collection does not persist a new chain snapshot.
7. Click **Save disabled schedule**. In Signal Notifier explicitly enable that
   source and the global switch. For Telegram also save `telegram:true` in this
   strategy configuration and use the existing Telegram connection. No new
   Telegram subscription or channel is created.
8. Leave `auto_learn:true` for post-close outcome collection/ranking research,
   or turn it off. Updates are once per ET date after 18:00; no implicit job is
   created for a disabled source. Manual **Update outcomes** and **Evaluate
   ranking challenger** buttons run on the same bounded maintenance worker.
9. Record any real fills explicitly, or continue hypothetical observation.
   Reconcile externally held positions before using portfolio limits. Position `max_loss` is the entire position dollar risk, including quantity and fees, rather than per-contract risk. Exports
   include all recorded decisions, evidence, outcomes and learning trials.

Minimal verified-event JSON (values below are **fictional fixture inputs**, not
an actual issuer release or a trade recommendation):

```json
{
  "symbol": "ABC",
  "event_time": "2026-12-14T16:10:00-05:00",
  "available_at": "2026-12-14T16:11:00-05:00",
  "source": "FICTIONAL issuer example",
  "source_url": "https://issuer.example/original-release",
  "source_passage": "FICTIONAL TEST ONLY: forward guidance increased.",
  "verified": true,
  "information": "improving",
  "changes": []
}
```

Endpoint contracts:

| Endpoint | Purpose |
| --- | --- |
| `GET /earnings-swing/status` | Saved watchlists, lifecycle rows, source states, recent jobs, evidence and research status; no provider calls |
| `POST /earnings-swing/events` | Event JSON above; changes, if supplied, each require `passage`, original `source_url`, and timezone-aware `published_at` |
| `POST /earnings-swing/snapshots` | Verified chain/flow input, always append-only |
| `POST /earnings-swing/schedule` | `watchlist_id`, `label`, `interval_sec`, `config`; returns disabled notifier source |
| `POST /earnings-swing/jobs` | `action:preview/outcomes/learn`; preview also needs `watchlist_id` and `config`; returns queued job ID |
| `GET /earnings-swing/jobs/<id>` | Durable worker status/result/error |
| `GET /earnings-swing/history/<lifecycle_id>` | Recorded evaluations, notifications and position snapshots |
| `POST /earnings-swing/positions` | Fill/position record. `kind`, `status`, `lifecycle_id`, `instrument`, `entry_price`, `quantity`, `max_loss`, `fees`, `source`; actual records also require `user_confirmed:true`. Reuse returned `position_id` to close/update. |
| `GET /earnings-swing/export.jsonl` | Stream complete audit data |

A chain import requires `symbol`, `kind:"chain"`, `verified:true`, `source`,
`source_url`, `event_time`, `available_at`, `underlying_price`,
`underlying_quote_time`, and `contracts`. Each contract requires `type` (`CALL`
or `PUT`), `expiration` (`YYYY-MM-DD`), `strike`, `bid`, `ask`, `iv` (decimal:
0.30 means 30%), actual `delta`, `oi`, timezone-aware provider `quote_time`,
`standard:true`, and `multiplier:100`. Do not substitute download time for quote
time. Historical research sees only records whose availability and server
receipt precede the simulated decision.

A flow import uses `kind:"flow"`, the same provenance/knowledge times,
`status:"OBSERVED FLOW"`, `coverage`, `methodology`, and `observations` containing
provider contract IDs plus nonnegative `buy_open`, `sell_open`, `buy_close`,
`sell_close`. The engine records these observations without asserting that
customer flow reveals unhedged directional intent. Daily OI gate inputs need
explicit `daily_oi_observations` with distinct `session` values, nonnegative `call_oi`/`put_oi` contract counts and verified
`available_at` times; repeated same-day chain snapshots do not qualify.

## Learning semantics and limits

The baseline never emits a heuristic POP. Probability and demonstrated net
expectancy remain **Unvalidated**. All option scenarios are unweighted and EV
is unavailable. The learning target is **hypothetical underlying gross R**,
not net option performance or realized portfolio return.

The ranking model chooses only from five predeclared weights on since-event
and 20-session market-relative returns. At least 100 training date clusters,
50 later validation dates and 50 further sealed final-test dates are required,
plus purged gaps longer than overlapping holding periods. Validation compares
the candidate chosen on training data with the incumbent using a paired
moving-block bootstrap over dates, with blocks spanning the holding horizon to retain serial dependence. Promotion requires the lower 95% improvement bound to be
positive. Repeated sources for the same symbol/event/direction are deduplicated.
The cohort is consumed once; subsequent trials require new chronological data.
Every trial and active model version is persisted. The final block stays
sealed and is not used to choose or promote a policy.

This intentionally narrow adaptation can fail to improve actual results. It
cannot fix survivorship bias, missing delisted names, execution differences,
changing regimes, unavailable analyst history or absent historical options
quotes. A deployment evaluation of sealed tests and actual net option outcomes
is still required before making any profitability assertion.

## Data-source audit and unavailable work

The page provides a capability matrix with official links; individual decisions
retain actual bar freshness and quote provenance. Official public material was
checked on 2026-12-19. No new subscriptions were purchased.

- [SEC APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)
  supply filings/company facts, not pre-release analyst consensus; filing
  acceptance is not assumed to be the earnings-release timestamp.
- [Schwab API product](https://developer.schwab.com/products/trader-api--individual)
  and [market-data specification](https://developer.schwab.com/products/trader-api--individual/details/specifications/Market%20Data%20Production):
  existing secure OAuth reused. Account entitlements and returned metadata
  must be verified at runtime; authenticated contract/schema pages may require login.
- [Cboe open/close](https://datashop.cboe.com/cboe-options-open-close-volume-summary)
  and [NYSE open/close](https://www.nyse.com/data-products/catalog/open-close-volume-summary)
  are venue-specific licensed products. Imports are supported; subscription
  acquisition and proprietary raw-file parsers are not implemented.
- [OCC open interest](https://www.theocc.com/market-data/market-data-reports/volume-and-open-interest/open-interest)
  is daily context; the public page advertises 24 months of availability.
- [NYSE calendar package documentation](https://pandas-market-calendars.readthedocs.io/en/stable/usage.html)
  covers schedules and early closes; the engine has no calendar guess fallback.
- [Historical option intervals](https://datashop.cboe.com/option-quote-intervals)
  require product-specific history/terms. Underlying bars alone do not establish
  historical option returns.

Unavailable or deliberately unevaluated in this baseline: automatic licensed
analyst consensus/revision ingestion, verified historical benchmark mappings,
precise trade-level event VWAP, separate extended-hours extremes, full
corporate-action-adjusted option identifier history, American exercise/dividend
valuation, credit-vertical strategy variants, failed-breakout/reversal models,
complete A–F strategy ablation backtests, survivorship-controlled history,
portfolio mark-to-market drawdown/tail/exposure/turnover attribution, dynamic
correlation models, and calibrated real-world probabilities. These are not
represented by fabricated values. Credit/reversal strategies are not enabled.

A collector outage records a material failure and leaves confirmations visible
with explicit data limitations. Existing price collectors must be enabled
separately; adding a schedule does not turn unrelated background jobs on.
The current live chain collector is bounded per scan, but account-wide rate
limits shared with unrelated pages still apply.

## Migration, rollback and recovery

The version-1 additive migration creates `es_migrations`, `es_events`,
`es_market_snapshots`, `es_runs`, `es_leases`, `es_evaluations`, `es_lifecycle`,
`es_notifications`, `es_positions`, `es_position_events`, `es_provider_attempts`, `es_outcomes`,
`es_rejected_outcomes`, `es_learning_runs`, `es_models` and their indexes. It does not drop, reset,
rebuild or backfill existing application tables. JSON1-capable SQLite is needed
for outcome/research queries.

Rollback: disable the earnings sources first, export history if desired, and
revert the feature code. Leave `es_*` tables in place so no history is lost.
The existing notifier source table remains compatible with older code; keep
these sources disabled while older code is running.

Leases expire after worker crashes; old owners cannot release a new owner's
lease. A process killed during a queued/manual job leaves its durable status
visible; it does not silently replay it. Re-run the requested preview after
its lease expires. Interrupted broker sends can have uncertain delivery:
`sending`/`failed` outbox rows are retained for manual reconciliation and are
not blindly retried, because Telegram lacks an exactly-once delivery key.
The existing broker helper retries one authentication refresh; future enabled
scans retry market-data failures at their saved interval.

## Validation

Run `python tests/earnings_swing_regression.py`. Tests use temporary databases
and explicit fixtures, never the live database or external alerts. The suite
covers calendar/session mapping, lookahead, completed bars, symmetric price
rules, RR advisories, quote freshness/payoff differences, provenance gates,
additive migration/data preservation, concurrent lease takeover, frozen
features/levels, event revisions, portfolio limits, actual notifier CRUD/run
semantics, outbox concurrency and disabled-channel suppression.

The GitHub workflow also installs Flask and the calendar dependency to exercise
the page/API, position ledger/export and real exchange-calendar checks. A full
production application startup and live authenticated provider smoke test are
separate deployment checks; passing fixture tests does not establish them.

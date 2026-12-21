# Trading-data correctness review

Scope: recommendation data, GEX, OI, IV, observation collection and research.
Direct order execution is outside this pass. Existing broker-off and MFA
protections remain in force. Changes require deployment/restart; development
does not connect to the operator's database or enable any collector/schedule.

## Corrected behavior

| Finding | Result |
| --- | --- |
| Tracker reuses a prior session/expiry | Baseline identity includes the ET session and selected expiry; either change forces recapture. |
| Net GEX not persisted | Trend ticks save the actual net value, engine identity and input evidence. |
| Flat/misread IV | Daily readers retain contract IV. Decimal IV stays decimal even above 300%. Observed ATM IV supplies explicitly disclosed missing-strike fallbacks. Missing IV cannot silently qualify a proxy model. |
| Inconsistent gamma models | GEX Plan/tracker, Analysis and Pine/Overview use one marked-to-market model. Stored provider gamma from a different spot/time cannot override it. |
| Full-day 0DTE floor | Fractional calendar time to the exchange close, including early closes, drives the model. Expired options contribute no gamma. Theta examples use the same 365-day convention. |
| Fabricated gamma flip | A balanced/zero curve has no identifiable flip. Flip-dependent plans stay unavailable instead of substituting spot plus 0.5%. |
| Multiple snapshots/sources inflate OI | Canonical views select one preferred source per symbol/expiry/date and the latest contract observation within it. Tastytrade takes precedence over the compatibility adapter and legacy sources. |
| Bridge writer removes broker Greeks | Its DELETE affects only its own `tastytrade_adapter` capture. Empty failed captures do not clear data; other sources remain intact. |
| Zero OI treated as absent | A reported zero is retained and wins over an older positive fallback. Missing/invalid OI remains unknown. |
| Misleading daily OI changes | Compare the adjacent saved dates. Identical OI is zero change; do not search further back for a larger change. Missing comparable contracts are labeled unavailable. Dates and comparison coverage remain disclosed. |
| All-expiry view drops most expiries | Read the latest eligible observation for each expiry, with expiry capture timestamps exposed. ISO/space timestamps are ordered by time, not lexical format. |
| Host clock changes US session dates | Main GEX selection, capture, plan, IV and tracker paths use ET. New captures carry explicit offsets. Legacy naive captures are interpreted as ET; verify historic host conventions before historical research. |
| Daily close labeled live spot | The chart cache requests a fresh Tastytrade quote and rejects stale/unverified timestamps. Saved-price fallbacks are labeled. Quote age and price field are exposed. |
| Realized volatility labeled IV rank | Shared IV context uses observed near-ATM option IV at a comparable tenor nearest 30 DTE within 15–60 DTE. It requires 60 observed dates and uses at most 252. Realized-volatility ratios/percentiles have separate fields. Premium-strategy ranking is withheld when actual IV rank is unavailable. |
| Old summaries survive the fix | Derived analytics cache version 3 reads canonical observations and ignores prior-version OI/IV totals. Raw data is preserved. |
| RR suppresses confirmed flow | Both confluence and the opportunity journal retain otherwise qualified confirmations when room/RR is low or unknown. RR remains visible as an advisory. Stale, corrected or incomplete data still prevents Ready. |
| Fixed flow strike window | Recenter after a three-listed-strike move and record subscription coverage changes. Uneven full-session coverage is disclosed and full-session confirmations remain unqualified. |
| Weekly IWM silently omitted | The bounded capacity is nine collectors for three ETFs × today/next/weekly. The opt-in scheduler reports failures instead of silently dropping the ninth request. Identical next/weekly expiries remain deduplicated. |
| Future snapshot used at the open | Intraday backtests select only same-expiry GEX/IV snapshots captured by each bar's decision time. Missing earlier context means no entry. Close-based decisions use the completed 2-minute bar end, not its start. |
| Optimistic modeled P/L | Apply explicit per-leg half-spread and fees to both sides, plus a minimum-credit gate. Results are model scenarios, not historical bid/ask fills. |
| Accuracy-only policy selection | Report descriptive Wilson intervals, one equally weighted return observation per session, paired session-return bounds, minimum sessions/edge and a six-comparison adjustment. Promotion remains locked. R expectancy and option net expectancy stay unavailable without the necessary verified outcomes. |
| Dispersed evidence | Additive `signal_events` records connect GEX plans/trend ticks and flow decisions to as-of timestamps, model versions, input hashes and saved inputs. Existing journals remain intact. |

## Interpreting the result

GEX uses the conventional +call/-put OI sign scenario. It is **not observed
dealer inventory** or a calibrated probability. Provider/saved strike-window
coverage is disclosed; an OK computational snapshot does not establish
full-chain coverage. Standard equity settlement and a 100-share multiplier
are assumed unless the caller supplies contract-specific values. Do not apply
those assumptions to adjusted contracts, futures options or AM settlement
without verifying contract terms.

Pine and the Overview share the canonical single-expiry input and cache with
the Day Plan; single-expiry intraday Analysis uses that input too. Saved-IV
mode intentionally retains saved IV while revaluing at current spot/time.
The trend tracker's morning IV/OI baseline is intentionally frozen. Comparisons
must match valuation time, expiry, spot, IV mode and input hash.

Largest **gamma-exposure strikes** and **scored OI support/resistance** are
different measures. API metadata identifies the method. Neither a wall nor a
gamma flip guarantees a price reaction. Confidence/POP fields in the legacy
GEX plan remain uncalibrated heuristic/model scenarios; they are not measured
win probabilities or executable option prices.

New `signal_events` data and retained snapshots consume disk over time.
Include them in normal backups. Old erroneous historical rows/summaries are
not rewritten into apparently correct observations; re-run research after
deployment and compare model versions.

## Validation and rollout

Run:

```text
python tests/data_quality_regression.py
python tests/security_hardening_regression.py
python tests/earnings_swing_regression.py
```

The new deterministic suite covers model units and flip boundaries, skew/IV
normalization, fractional expiry and early closes, source selection, zero versus
missing OI, per-expiry capture times, adjacent-day comparisons, derived-cache
versioning, writer isolation, ET date rollover, low-RR confirmations, session
statistics, as-of backtest contexts, modeled costs, collector capacity and
window selection, and Flask Analysis/Pine routes. Fixtures are synthetic;
databases are temporary and feed/order/Telegram I/O is stubbed.

Back up the existing database, deploy the existing work branch and restart.
The view upgrade is transactional; no raw table is dropped/rebuilt. Confirm
Connections still shows Schwab/ICICI off, then verify one live Tastytrade
symbol's quote timestamp, listed expiry, ATM IV and OI against the provider.
Compare Day Plan, Overview and intraday Analysis using the same expiry/input
signature. Confirm both invalid/missing inputs and low-RR confirmations display
the intended status before relying on the output.

## Remaining research/features, not claimed complete

The report's proposed flow-adjusted GEX, vanna/charm exposure, inferred
inside-spread classifications, dynamic large-print thresholds, cross-expiry
hedging totals, dedicated intraday Telegram alerts and option-fill paper
trading are separate features. Observed signed flow cannot simply be added to
OI GEX and presented as actual dealer positions: trade aggressor does not
identify opening versus closing inventory or the counterparty. Those features
need explicit assumptions and forward validation.

This pass does not revise the execution-only EMA5 short backtest or auto-order
risk features. Existing legacy tools outside the main GEX/IV paths still need
a broader timestamp and probability-label audit. Full production-app startup,
authenticated SDK streaming/recentering behavior, live entitlements, corporate
action adjustments and economic profitability cannot be verified from the
isolated development fixtures. Research promotion remains disabled.

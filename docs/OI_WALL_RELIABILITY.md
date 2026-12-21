# Monday OI wall reliability research

Open `/oi-reliability/`, also linked from Trading Center research shortcuts.
Select the default or another watchlist, edit 1–50 symbols, choose dates and
an ET cutoff (04:00–09:30), then Run & save study. A run supports at most two
years and 1,000 symbol/weeks. Split larger universes into multiple studies.
Only Monday week labels within the range are included; a holiday Monday uses
the first exchange session. Incomplete weeks are pending, not losses/wins.

The manual worker uses one background thread with no queue accumulation and
no automatic scans or provider calls. Existing source tables are read only,
inside a consistent read transaction. A new additive `oi_wall_research_runs`
table stores settings, version, as-of timestamp, status, full frozen OI/OHLC
evidence, exclusions and results. Saved results survive restart. An interrupted
run is marked interrupted in the API response; it is never silently resumed.
Open saved runs from the page or export JSON for later analysis.

## What is measured

Raw `options` and `weekly_option_history` observations are inspected, never
the daily-latest views or current-wall helper. Select the latest available
same-week expiration at the cutoff and one coherent capture/source. Source-
tagged Tastytrade observations and timestamped archives are used; unknown
legacy options rows and date-only captures are excluded. Archive rows without
provider metadata are marked `archive_unspecified`, never asserted to be
Tastytrade. A mixed-provider/partial capture is not stitched into a fake chain.
Historical overwritten captures cannot be recovered by this tool.

Freeze the unique maximum-OI put strike and call strike over all captured
strikes for that expiration. Duplicate contract rows are not summed. Tied
maxima or walls not bracketing the prior completed close are excluded. The
reference is the prior session close, not Monday's future opening price.
There is no implicit switch to nearest outside-price walls. Default maximum
capture age is 96 hours to accommodate Friday-to-Monday; configurable 1–120.
Capture time does not establish the clearing OI publication's business date.
Same-week expirations may include monthly contracts; settlement convention
and option P/L are not inferred from underlying closing prices.

Evaluate cash-session OHLC through the last exchange session on/before expiry.
Every required daily bar must exist and be valid. Put held means minimum low
>= put wall; call held means maximum high <= call wall. An exact touch holds.
Expiry-side closes, range containment, maximum breach percentage, first breach
day and expiry reclaim are separate fields. Observation includes opening gaps.
Daily OHLC cannot order intraday events or establish post-touch bounce entries.

## Interpreting trust

The page explicitly separates insufficient evidence, weak/inconsistent
containment, historical support only, and unverified archive provenance.
`trusted_for_trading` is always false: containment alone does not validate an
options strategy or establish dealer intent. At least 30 evaluated weeks,
10 chronological holdout weeks, a 75% lower descriptive containment bound and
75% holdout containment are required even for the historical-support label.
These thresholds are disclosed heuristics, not optimized/calibrated POP.

Intervals bootstrap whole weeks (2,000 deterministic resamples), retaining
cross-symbol correlation. The last chronological third is held out for
reporting without tuning. Untouched walls and touch-conditioned nonbreaches
are shown separately. The centered equal-width control is a descriptive
comparison, NOT a distance/volatility/earnings-adjusted counterfactual. A wide
range can look accurate without predictive value. Full trading validation
still needs matched controls and real option premiums, exits, fills and costs.
Corporate actions/adjustment and full listed-chain coverage remain unverified.

## Validation and deployment

`python tests/oi_reliability_regression.py` covers point-in-time selection,
future capture exclusion, coherent captures, deduplication, frozen evidence,
path versus expiry outcomes, exact touches, missing sessions, stale/date-only
captures, ties, non-bracketing walls, holiday sessions, pending expiry,
week-cluster counts, persistence, manual jobs, routes and template JS syntax.
The existing regression workflow runs this and every existing suite.

Pull the tastytrade branch, restart the app, and open Trading Center's research
link. No production database/feed is mounted in the development environment;
actual coverage and observed reliability must be measured on your instance.
No source tables are rebuilt or deleted, no trading/scheduling is activated.

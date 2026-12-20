# Validation record

Local environment, 2026-12-19:

- `python tests/earnings_swing_regression.py`: 51 tests, 47 passed, 4 skipped.
- Skips: three Flask page/API/position/export tests and one installed NYSE
  calendar test, because Flask and pandas_market_calendars are absent in this
  execution environment. Attempted dependency installation returned no matching
  distribution; no fabricated runtime check substituted for these skips.
- Python compile checks passed for new engine/routes and modified
  app factory, notifier and outbox.
- JavaScript syntax checks passed for the new page and modified notifier UI.
- `git diff --check` passed.
- All test databases are temporary. No live database was accessed or rebuilt.
- All notification tests use an in-memory dispatch stub; no external test alerts.

The added GitHub workflow installs the missing dependencies and runs the same
suite, including the previously skipped route and real-calendar tests. Its
actual status is available in the pull request checks; local success does not
imply a successful live authenticated provider or full-application smoke test.

See [the operating guide](EARNINGS_SWING.md) for setup, evidence limitations,
migration/rollback and deployment checks; see [the labeled fixture output](EARNINGS_SWING_DRY_RUN.md)
for the RR advisory behavior.

Initial GitHub CI run [50576074105](https://github.com/atuljain941-stk/OptionsDSS/actions/runs/50576074105) passed all original 49 tests, including Flask and the installed NYSE calendar, with no skips. A subsequent refinement adds quote-budget rotation and scenario-bound tests; check the latest commit run for its final result.

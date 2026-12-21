# In-app function help and primitive-guide coverage

The same enriched `FUNCTION_CATALOG` now supplies both Scanner Builder's
function help and `/scanner-primitives-guide/`. The guide continues to use
the lightweight `/scanner-builder/api/function_catalog` endpoint, which does
not open a saved-scanner database. There is no separate list to synchronize.

## Coverage audit

- 260 unique functions were registered before this update; 248 lacked explicit
  example metadata. One case-only duplicate was also present in the raw list.
- All functions referenced by built-in scanner queries and their result columns
  were registered, but result-column-only calls were missing from guide examples.
- 37 other implemented public functions lacked catalog entries. They are now
  registered with examples and return types, bringing the unique count to 297.
- All 297 functions now have at least one parser-valid example. Examples come
  from curated help, parsed built-in queries/result columns, or no-argument
  calls where the existing signature gives defaults for the parameters.
- 98 verified spelling aliases from evaluator dispatch are now searchable
  through canonical entries. The guide does not duplicate rows for aliases.

Newly documented functions include ATR, SectorName/SectorETF, ConfluenceRatio,
NecklineLevel, ten cached corporate-event functions, inverted/developing cup
helpers, four legacy strength-handle helpers, six swing-body/date functions,
and nine UAE marker age/date variants. No trading calculations are changed.

## New price-action help

`CISDThenMSS` and `CISDThenMSSInfo` show all seven settings, including the
last `requireMSS` true/false parameter. Help explicitly explains that MSS
can occur on ANY later candle within `maxWait`, not necessarily the next
candle. With false, no MSS or confirmed pivot is required; signal age counts
from CISD and MSS time stays empty. Examples cover both directions,
different timeframes, a ten-candle MSS window and CISD-only mode.

The Info function has a typed reference for every engine field, including
timestamps, levels, status, invalidation, age, event identity and data health.
MTFSweepCISD also has complete parameter/field references and examples. It
retains its distinct structure-BY-CISD behavior; help explicitly distinguishes
it from the strict later-MSS sequence.

Both flag entries explain separate pole/flag/signal windows, wick-based
retracement as a fraction of pole high-low range, the inclusive 50% maximum,
and strict completed-close breakouts. Examples include a tighter 40% limit.
The app's 1m and 3m labels mean monthly and quarterly, respectively.

## Display and insertion

Both help views display multiple examples and parameter explanations. The
guide also shows return types, field references and aliases, and can search
their contents. It now uses metadata examples before supplementary built-in
scanner matches, so functions used only in result columns are covered.
Column-expression insertion uses the function call extracted from a real
example instead of a display signature containing optional brackets/default
assignments. Numeric calls stay numeric even when the example is a boolean
comparison such as SlopePct(...) > 2. Ordinary
autocomplete still opens a function call for interactive parameter entry.

Examples requiring a user watchlist identify the watchlist name as replaceable.
Strings are HTML-escaped in both displays, including examples, parameters and
field descriptions. These are usage examples, not claims of calibrated win
probability or signals on a particular watchlist.

## Validation

Run `python tests/scanner_help_regression.py`. It checks catalog uniqueness,
parser-valid examples and their registered function calls, built-in query and
column coverage, new-entry dispatch support, aliases, complete engine field
references, and the database-free catalog route. It serves the actual guide
template through Flask and runs both real template renderers with Node/DOM
fixtures, checking parameters, fields, search, insertion and HTML escaping.
Both inline scripts receive JavaScript syntax checks. No external market-data
or browser service is needed; these checks do not constitute a live-feed test.

The existing GitHub regression workflow runs this suite alongside the other
eight suites and the Python/JavaScript checks. After pulling the branch,
restart the app and reload Scanner Builder and the primitive guide.

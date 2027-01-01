# My custom primitives

Open Scanner Builder → **My custom primitives**. Give your function a unique name, parameter declaration, description and query body. Validate checks syntax and composition without running a scanner, reading market data or sending alerts. Save persists the definition in the existing database's additive `scanner_custom_primitives` table. It becomes available in the primitive picker, autocomplete and parameter help. No Python change or app restart is needed for later definition edits.

Example name: `StrongSRBreak`

Parameters:

```text
side="bear", tf="selected", bars=1, pivot=10
```

Body (also supplied as the editor's starter example):

```text
lookback(
    StrongCandle()
    AND (
        (side = "bear" AND close < open
         AND close < Shift(SupportLower(pivot), 1)
         AND Shift(close, 1) >= Shift(SupportLower(pivot), 1))
        OR
        (side = "bull" AND close > open
         AND close > Shift(ResistanceUpper(pivot), 1)
         AND Shift(close, 1) <= Shift(ResistanceUpper(pivot), 1))
    ), bars
)
```

Calls:

```text
StrongSRBreak()
StrongSRBreak("bull", "4h", 3, 10)
StrongSRBreak(side="bear", tf="1h", bars=3)
StrongSRBreak(bars=2) AND ema13 < ema50
```

`bars` means a signal in the latest N evaluation candles, including the latest one. `pivot` is existing S/R pivot sensitivity, **not a configurable S/R history window**; the existing S/R engine still uses 290 candles and dynamically selects zones. This is a composition of the current functions, not a new level-generation algorithm or fixed historical level archive. `StrongCandle()` retains the app's existing movement/relative-volume calculation. A lookback greater than one can keep a condition true across multiple checks; existing notifier deduplication and source policies still apply.

## Parameters and timeframes

- Positional and named arguments are supported; positional arguments come first. Omitted optional arguments use their defaults. Required parameters precede optional ones. No arguments means use all defaults.
- Defaults are quoted strings, finite numbers within ±10000, or `true`/`false` (also `True`/`False`). Integer defaults require integer arguments. Defaulted parameters require matching literal types. Required parameters can accept expressions, for example `MyDouble(source, tf="selected")` with body `source * 2` and call `MyDouble(close + 1, "1h")`.
- Name one optional parameter `tf` or `timeframe`, with default `"selected"`, to inherit Scanner Builder's dropdown, a saved scanner's timeframe in Signal Notifier, or the backtest's entry/evaluation timeframe. Omit the argument or pass `"selected"`; passing a quoted supported timeframe overrides the whole primitive body. Unqualified prices, indicators and functions inside the body follow that scope. Explicit inner timeframes retain their normal override behavior. Nested primitives inherit the surrounding scope unless explicitly overridden.
- Use unqualified `close`, `open`, etc. in the body; symbolic brackets such as `close[tf]` are not supported. Existing literal brackets such as `close[1h]` remain supported. Parameters substitute identifier nodes, never quoted text or Python code.
- Custom primitives can call other custom primitives. Saved scanner `scan()` references are intentionally excluded from their bodies to keep composition and cycle validation bounded. Existing queries can call custom primitives alongside `scan()` references.
- Both boolean conditions and numeric expressions are supported. Custom primitives work in query filters and result columns. Signal Notifier uses the same parser and retains refresh-before-evaluation/session policies. Directional backtests accept them when their expanded expression uses the existing supported historical price-only functions; current OI/fundamental predicates remain rejected.

## Persistence and limits

Saving an edit applies to **every caller on its next compilation/run**, including enabled alerts. An in-progress query holds its expanded nodes. Existing backtests rerun with current definitions, not an archived historical version. Each definition has a revision; stale edit/delete requests fail rather than overwrite a newer revision. Expanded nodes retain the primitive name/revision for explanations. No scanner, source, trade, research snapshot or existing table is deleted or rebuilt.

Built-ins cannot be overridden. Definitions are limited to 200, 16 parameters, a 12,000-character body, bounded composition depth and 6,000 expanded node visits. Circular references and incompatible edits that break another saved primitive are rejected. Delete checks custom-primitive and saved-scanner dependencies; update those callers first. Ad hoc queries, dashboards and alert-source text may also refer to a name, so update those before deleting it. A missing or unknown primitive fails parsing; it cannot silently become a pass-through function.

Saving a primitive does not create or enable a scanner, schedule, Telegram source or trade. Configure the calling query in Signal Notifier when you want monitoring and alerts.

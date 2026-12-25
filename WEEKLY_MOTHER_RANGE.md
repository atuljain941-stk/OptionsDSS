# Weekly mother range and hourly inside-week breaks

The weekly mother candle may be several weeks back. While every following
completed week stays strictly below its high and above its low, the original
mother is retained. Later inside weeks may expand beyond earlier inside weeks.
An equal boundary or breach resets the mother. Default: at least one inside
week; use `minInside=2` to require multiple inside weeks.

The entry reference is **the most recent completed inside week's high/low**,
not the mother range. For example, a mother at 120/80 and inside weeks at
112/90 then 115/85 retains mother 120/80 and triggers on 115/85.

## Scanner Builder

Two built-in queries are added and seeded with result columns when Scanner
Builder initializes. No Signal Notifier source is created or enabled.

**Weekly Mother Range - Bullish 1H Inside Break**

```text
MotherRange("bull_break", 52, 1)
```

**Weekly Mother Range - Bearish 1H Inside Break**

```text
MotherRange("bear_break", 52, 1)
```

The function is `MotherRange(field[, maxWeeks=52, minInside=1])`.
`maxWeeks` bounds the mother's age (1–520); `minInside` is 1–maxWeeks.
Use `MotherRange("active", 52, 2)` for a multi-inside-week preparation scan.

Available fields: `active`, `mother_high`, `mother_low`, `inside_high`,
`inside_low`, `inside_count`, `mother_time`, `inside_time`, `bull_break`,
`bear_break`, `signal_close`, `signal_time`, `event_id`, `data_status`.
Result columns show the mother and inside levels, inside-week count, hourly
close and confirmation timestamp, week labels, event identity and data status.
Both in-app function references provide copyable examples and field help.

Bullish requires previous completed 1H close <= inside high and latest
completed 1H close > that SAME inside high; bearish is the mirror. A wick,
equal close, or remaining outside on later candles does not qualify.
The setup uses only weeks before the hourly candle's week. It stays frozen
through Friday's final close, avoiding rollover into the just-completed week.
`Shift`/`Lookback` step completed hourly candles and replay their weekly context.

## Signal Notifier

Add two sources selecting the built-in queries, choose your watchlist, and
set bullish/bearish direction labels respectively. Set **Refresh before run
ON** and the interval to **60 seconds**, with the desired regular/extended
run window and matching candle session. The app/notifier must be running;
no browser page needs to remain open.

Weekly context uses US equity regular sessions. Hourly candles use the source's
regular-session grid (09:30 ET) or explicit extended-session grid. Holiday,
early-close and DST handling use the existing NYSE calendar. Mismatched or
missing latest hourly buckets fail closed; stale data cannot trigger a break.
This function is for US-equity/ETF sessions, not overnight futures sessions.
The regular session's final shortened hourly bucket also counts at its actual
close, consistent with the application's existing completed-candle convention.

The first successful scan after the close can alert (normally within the scan
interval plus provider/processing latency). This is polling, not an exchange
push guarantee. The notifier's existing one-alert-per-symbol-per-day policy
still applies across sources; the new event ID does not override it. A daily
duplicate may therefore be suppressed even when the opposite query matches.
No alert, OI subscription, collector, scheduler or order execution starts from
using this function. All calculation reuses the query's OHLC snapshots and is
cached once per symbol/settings/replay offset, with no provider IO inside it.

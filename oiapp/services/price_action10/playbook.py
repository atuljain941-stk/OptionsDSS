"""Original implementation rules; configurable heuristics, not claimed win rates."""
COMMON=dict(
    signal='Original ten setups: directional real body ≥60% of bar range; close within outer 25% in its direction. Both are configurable. The additional swing-break setup uses the existing app StrongCandle move/volume definition instead.',
    context='EMA20 slope over five intervals >0.25 ATR plus ≥65% of the last 20 closes above EMA20 and efficiency >0.30 defines uptrend; mirror for downtrend. Range: efficiency ≤0.35 and mean adjacent overlap ≥45%. Otherwise mixed. Three same-direction bars with ≥60% bodies and price ≥2 ATR from EMA20 flag a climax.',
    pivots='A confirmed swing exceeds/falls below two bars on BOTH sides. Historical trend lines use only pivots already confirmed before the signal.',
    trigger='Only the immediately following completed candle may trigger: signal high + max(one tick, 0.02 ATR) for longs; signal low minus buffer for shorts. Levels freeze at signal time. Untriggered next-bar setups cancel.',
    stop='Structural invalidation plus buffer is defined before sizing. Stops stay fixed; a gap through an active stop uses the worse opening price in the paper record.',
    targets='T1 is one initial R or a closer known magnet; scale out 50%. T2 is the setup’s structural/measured target. Planned weighted reward = 50% × T1 R + 50% × T2 R and must be ≥1.5R by default. No target is extended just to pass this filter.',
    size='Default proposed risk is 0.5% of entered account equity; maximum selectable per-trade risk is 1%. Reference shares = floor(min(risk budget / stop distance, equity / entry)). No account value means manual sizing. This does not calculate option or futures contract size.',
    limits='Pending and active paper plans reserve risk against a default 2% per-monitor cap. After net closed-paper results reach −3R in an ET day, no new plans arm that day. One paper plan per symbol/monitor; overlapping matches remain visible. These limits do not see outside trades or other monitors.',
    exit='Keep the original stop after scaling. Exit remainder at T2 or the configured completed-bar holding limit (default 20). OHLC entry+stop or stop+target ambiguity is resolved stop-first and labelled. Costs and option P&L are not modelled.',
    gex='Off ignores gamma; Advisory annotates; Strict requires fresh, qualified, supportive model agreement. Neutral is |net/gross| ≤5% by default. Missing/stale GEX is UNKNOWN, never neutral. OI walls are concentrations, not visible resting orders. The +calls/−puts model does not measure dealer inventory or a calibrated success probability.',
    timing='Alerts are completed-bar observations, including trigger/exit crossings seen inside that bar. They are not immediate intrabar execution notices. Preview never arms plans or sends Telegram. First saved-monitor reading establishes a baseline.',
    checklist=['Trend, range, mixed or climax?','Where are prior highs/lows, channel edges, selected 20-bar EMAs and qualified gamma magnets?','Is this a signal awaiting a trigger, or did the next candle actually trigger?','Where is structural invalidation, and does the real target justify the risk?'])

RULES=[
 dict(id=1,discretionary='After a falling market breaks its declining trend line, look for a controlled second test of the low and clear buying response.',
      quantitative='Two descending confirmed swing highs define the line. After a known swing low, a completed rally must close above that line and rise at least 1 ATR. A later strong bull signal retests within ±0.75 ATR of that low, at least four bars later.',
      stop='Below the signal/retest low across the latest three candles.',target='Highest rebound high after the trend-line break.',invalidation='Retest structure fails, next candle never triggers, or target room is insufficient.',
      gamma='Strict: entry within 0.75 ATR of put wall and above gamma flip.',failure='The first bounce can be a bear-market pullback. Require the line break before the retest; skip a weak or excessively deep second test.'),
 dict(id=2,discretionary='A late bull trend pauses near its upper extreme, attempts one more breakout, then loses that breakout.',
      quantitative='Before a seven-bar pause, uptrend context and ≥2 ATR 20-bar rise. Pause width ≤3 ATR, with ≥28% bear bars. The preceding candle pokes above the pause; current strong bear closes back below the pause high.',
      stop='Above the poke/signal high.',target='Pause high minus twice pause height.',invalidation='Upside acceptance resumes or short trigger never fires next bar.',gamma='Strict: positive gamma and entry below/within 0.75 ATR of a call wall.',failure='An ordinary bull flag may continue. Do not fade merely because the pause is late; require the failed poke and bear signal.'),
 dict(id=3,discretionary='Demand a strong close through meaningful resistance, then actual follow-through.',
      quantitative='Strong bull signal closes beyond the prior 20-bar high with full range ≥1.2 ATR.',stop='Below breakout bar low or 0.1 ATR inside the broken level, whichever is farther away, plus buffer.',
      target='Prior range high plus its full 20-bar height.',invalidation='Returns through the structural stop, no next-bar follow-through, or opening gap ruins R.',gamma='Strict: negative gamma.',failure='A wick or thin gap is not acceptance. Signal must close beyond the level; treat positive gamma as adverse agreement.'),
 dict(id=4,discretionary='Buy the second attempt to resume a bull trend after a two-legged pullback; mirror for Low 2 shorts.',
      quantitative='A prior trend extreme 4–15 bars ago follows aligned trend context. First countertrend attempt breaks the previous bar high (Low 2 mirror: low), then a deeper pullback occurs. Current strong signal lies within 0.35 ATR of that second leg.',
      stop='Beyond the entire pullback.',target='Prior extreme plus half the pullback height in trend direction.',invalidation='Pullback expands through its origin-side stop or second attempt fails to trigger.',gamma='Strict: within 0.75 ATR of gamma flip, with entry on the trend side.',failure='Do not count every adjacent higher high as another attempt. A failed first rally and renewed pullback are required.'),
 dict(id=5,discretionary='Three rising pushes begin to exhaust; wait for actual bear rejection of the last push.',
      quantitative='Two already-confirmed rising highs plus current/recent third high, spanning ≥8 bars. Third advance ≤1.25 times the preceding advance, with rising intervening lows; strong bear signal.',
      stop='Above the third push high.',target='Third high minus twice the wedge height to its intervening base.',invalidation='A fresh push exceeds the stop or no short trigger occurs.',gamma='Strict: positive gamma and entry below/within 0.75 ATR of a call wall.',failure='Three pushes alone are not a short signal. Negative gamma can extend the sequence; require rejection and keep the stop structural.'),
 dict(id=6,discretionary='In a broad rising channel, buy a clear response at the lower edge rather than its centre.',
      quantitative='Two rising confirmed lows and highs form positive slopes within 50% of one another. Projected channel width ≥1 ATR. Signal low lies between 0.5 ATR below and 0.35 ATR above its lower line; strong bull close.',
      stop='Below signal low/lower channel line minus 0.2 ATR, then buffer.',target='Projected upper channel line frozen at signal time.',invalidation='Lower edge breaks or available channel width cannot meet weighted R.',gamma='Strict: positive gamma.',failure='A narrow channel offers poor reward. Skip middle/upper-edge entries and channels whose two slopes disagree.'),
 dict(id=7,discretionary='A bearish impulse rebounds only partially, stalls, and resumes down.',
      quantitative='Confirmed high → confirmed low spans ≥2 ATR. A subsequent confirmed rebound high retraces 25–75% of the leg. Current strong bear closes below the previous close.',
      stop='Above rebound/signal high.',target='Rebound high minus the full first-leg distance.',invalidation='Rebound clears its high or the next-bar short trigger fails.',gamma='Strict: negative gamma; a put wall before the projection becomes a scale-out magnet.',failure='A rebound can become a reversal. Reject deep retracements and projections with inadequate room.'),
 dict(id=8,discretionary='Fade a failed support break only at the lower edge of an established range.',
      quantitative='Prior 20 bars: efficiency ≤0.35, average adjacent overlap ≥45%, range height ≥2 ATR. Strong bull signal sweeps below range low and closes back inside its lower half.',
      stop='Below the false-break low.',target='Range high minus 0.1 ATR.',invalidation='Lower range acceptance resumes or the long trigger does not fire.',gamma='Strict: positive gamma with entry contained between qualified put and call walls.',failure='Ranges can break. Never buy solely because price is low; require the sweep, reclaim and trigger.'),
 dict(id=9,discretionary='An opening rally reaches yesterday’s high and is rejected with decisive selling.',
      quantitative='Regular-session 2m/5m/15m only. Within the first 90 minutes, morning rise ≥0.5 ATR; signal high tests prior completed day high, then a strong bear closes below it. Trigger candle must also close by 11:00 ET.',
      stop='Above morning extreme.',target='Opening price minus the opening upward leg.',invalidation='Opening window expires, a new high invalidates the stop, or no next-bar trigger.',gamma='Strict: entry within 0.75 ATR of call wall.',failure='Avoid treating extended-hours peaks or the current incomplete daily candle as yesterday’s high. Large signal timeframes cannot resolve this entry window.'),
 dict(id=10,discretionary='A prior high breaks, becomes support, and produces a fresh bull signal toward the next magnet.',
      quantitative='A confirmed swing high 4–35 bars old is closed above before the signal. Signal low retests within ±0.35 ATR and closes back above it. Measure the preceding breakout impulse from its local origin.',
      stop='Below the retest signal.',target='Retest low plus that breakout-impulse distance; nearer magnets may reduce T1.',invalidation='Retest fails or no next-bar trigger.',gamma='Strict: entry within 0.75 ATR of a qualified wall or gamma flip.',failure='A line is not automatically support. Require breakout first, then retest and response; skip when a nearby magnet destroys blended R.')]


RULES.append(dict(id=11,
    discretionary='An exceptional directional candle closes through the last confirmed swing high or low, rather than just probing it with a wick.',
    quantitative='Use the app StrongCandle exactly: absolute close-to-close percentage move ≥2 × EMA(abs(close-to-close percentage move),60), and volume / EMA(volume,20) >1. The existing EMA baselines include the signal candle. Search the most recent confirmed swing high (bull) or low (bear) whose pivot is within X calendar days; default X=20. The pivot requires two closed bars on each side before the signal. Previous close must be on the unbroken side and signal close beyond the level. No arbitrary range/EMA level is substituted.',
    stop='Beyond the strong candle low/high or 0.1 ATR back inside the broken swing level, whichever is farther, then buffer.',
    target='Project the last known swing high–low span from the broken level; nearer observed magnets can reduce T1.',
    invalidation='No confirmed swing in X days, missing strength/volume data, no true close-cross, failed next-bar trigger, or insufficient reward/risk.',
    gamma='Strict: negative gamma, for either bullish or bearish continuation.',
    failure='A large-looking bar alone is not the app StrongCandle condition. Do not replace the latest confirmed swing with an older convenient one. Missing volume cannot confirm this extra setup. Intraday X is bounded to 30 calendar days; daily/weekly X to 365.'))


def document():
    from .engine import NAMES
    return dict(common=COMMON,setups=[dict(r,name=NAMES[r['id']]) for r in RULES],references=[
        dict(title='Brooks: ten price-action concepts',url='https://www.brookstradingcourse.com/price-action/10-best-price-action-trading-patterns/'),
        dict(title='Cboe: gamma hedging and the limits of positioning estimates',url='https://www.cboe.com/insights/posts/volatility-insights-evaluating-the-market-impact-of-spx-0-dte-options')])

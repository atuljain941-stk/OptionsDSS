"""Shared, read-only help metadata for autocomplete and the primitive guide.

Examples outside the curated entries come from parsed built-in queries and
result columns. Do not guess executable arguments from display signatures.
"""
from copy import deepcopy


TIMEFRAME_HELP = ('Supported: 2m, 5m, 15m, 1h, 2h, 4h, 1d, 1w, 1m (monthly), '
                  '3m (quarterly). Completion assumes regular-session NYSE equities; '
                  'check last_completed_at for stale cached data.')


# Verified spelling aliases from the evaluator dispatch; no duplicate guide rows.
SPELLING_ALIASES = {
    "bosbearish": [
        "bos_bearish"
    ],
    "bosbullish": [
        "bos_bullish"
    ],
    "bouncefromswinglowatr": [
        "bounce_from_swing_low_atr"
    ],
    "bouncefromswinglowpct": [
        "bounce_from_swing_low_pct"
    ],
    "bounceoffswinghigh": [
        "bounce_off_swing_high"
    ],
    "bounceoffswinglow": [
        "bounce_off_swing_low"
    ],
    "chochbearish": [
        "choch_bearish"
    ],
    "chochbullish": [
        "choch_bullish"
    ],
    "convictionbreakdown": [
        "conviction_breakdown"
    ],
    "convictionscore": [
        "conviction_score"
    ],
    "earningsscore": [
        "earnings_score"
    ],
    "flowbias": [
        "flow_bias"
    ],
    "flowscore": [
        "flow_score"
    ],
    "higherlowconfirmed": [
        "higher_low_confirmed"
    ],
    "isbearflag": [
        "is_bear_flag"
    ],
    "isbullflag": [
        "is_bull_flag"
    ],
    "iscupandhandle": [
        "is_cup_and_handle"
    ],
    "isheadandshoulders": [
        "is_head_and_shoulders"
    ],
    "isinverseheadandshoulders": [
        "is_inverse_head_and_shoulders"
    ],
    "isuaeregime": [
        "is_uae_regime"
    ],
    "ivchange": [
        "iv_change"
    ],
    "ivrank": [
        "iv_rank"
    ],
    "lastswinghigh": [
        "last_swing_high"
    ],
    "lastswinghighage": [
        "last_swing_high_age"
    ],
    "lastswinghighbodyhigh": [
        "last_swing_high_body_high"
    ],
    "lastswinghighbodylow": [
        "last_swing_high_body_low"
    ],
    "lastswinghighclose": [
        "last_swing_high_close"
    ],
    "lastswinghighdate": [
        "last_swing_high_date"
    ],
    "lastswinghighlow": [
        "last_swing_high_low"
    ],
    "lastswinghighopen": [
        "last_swing_high_open"
    ],
    "lastswinglow": [
        "last_swing_low"
    ],
    "lastswinglowage": [
        "last_swing_low_age"
    ],
    "lastswinglowbodyhigh": [
        "last_swing_low_body_high"
    ],
    "lastswinglowbodylow": [
        "last_swing_low_body_low"
    ],
    "lastswinglowclose": [
        "last_swing_low_close"
    ],
    "lastswinglowdate": [
        "last_swing_low_date"
    ],
    "lastswinglowhigh": [
        "last_swing_low_high"
    ],
    "lastswinglowopen": [
        "last_swing_low_open"
    ],
    "lowerhighconfirmed": [
        "lower_high_confirmed"
    ],
    "mansfieldrs": [
        "mansfield_rs"
    ],
    "necklinelevel": [
        "neckline_level"
    ],
    "pcrshift": [
        "pcr_shift"
    ],
    "pinbaratresistance": [
        "pin_bar_at_resistance"
    ],
    "pinbaratsupport": [
        "pin_bar_at_support"
    ],
    "pullbackfromswinghighatr": [
        "pullback_from_swing_high_atr"
    ],
    "pullbackfromswinghighpct": [
        "pullback_from_swing_high_pct"
    ],
    "retracementpct": [
        "retracement_pct"
    ],
    "rsrank": [
        "rs_rank"
    ],
    "rsidiff": [
        "rsi_diff"
    ],
    "sectoretf": [
        "sector_etf"
    ],
    "sectorname": [
        "sector_name"
    ],
    "sectorrs": [
        "sector_rs"
    ],
    "sectorstrength": [
        "sector_strength"
    ],
    "squeezeon": [
        "squeeze_on"
    ],
    "strongbearbar": [
        "strong_bear_bar"
    ],
    "strongbullbar": [
        "strong_bull_bar"
    ],
    "strongcandle": [
        "strong_candle"
    ],
    "uaeadx": [
        "uae_adx"
    ],
    "uaeadxrising": [
        "uae_adx_rising"
    ],
    "uaebear": [
        "uae_bear"
    ],
    "uaebull": [
        "uae_bull"
    ],
    "uaecircle": [
        "uae_circle"
    ],
    "uaecircleage": [
        "uae_circle_age"
    ],
    "uaecircledate": [
        "uae_circle_date"
    ],
    "uaeconfluence": [
        "uae_confluence"
    ],
    "uaediamond": [
        "uae_diamond"
    ],
    "uaediamondage": [
        "uae_diamond_age"
    ],
    "uaediamonddate": [
        "uae_diamond_date"
    ],
    "uaefadearrow": [
        "uae_fade_arrow"
    ],
    "uaefadearrowage": [
        "uae_fade_arrow_age"
    ],
    "uaefadearrowdate": [
        "uae_fade_arrow_date"
    ],
    "uaehighertfaligned": [
        "uae_higher_tf_aligned"
    ],
    "uaehist": [
        "uae_hist"
    ],
    "uaehistgrowing": [
        "uae_hist_growing"
    ],
    "uaehistthreshold": [
        "uae_hist_threshold"
    ],
    "uaelastmarker": [
        "uae_last_marker"
    ],
    "uaelastmarkerage": [
        "uae_last_marker_age"
    ],
    "uaemacd": [
        "uae_macd"
    ],
    "uaemrtarrow": [
        "uae_mrt_arrow"
    ],
    "uaemrtarrowage": [
        "uae_mrt_arrow_age"
    ],
    "uaemrtarrowdate": [
        "uae_mrt_arrow_date"
    ],
    "uaemultitfaligned": [
        "uae_multi_tf_aligned"
    ],
    "uaeregime": [
        "uae_regime"
    ],
    "uaeregimescore": [
        "uae_regime_score"
    ],
    "uaersidiff": [
        "uae_rsi_diff"
    ],
    "uaesideways": [
        "uae_sideways"
    ],
    "uaesignal": [
        "uae_signal"
    ],
    "uaesolidtriangle": [
        "uae_solid_triangle"
    ],
    "uaesolidtriangleage": [
        "uae_solid_triangle_age"
    ],
    "uaesolidtriangledate": [
        "uae_solid_triangle_date"
    ],
    "uaestronghist": [
        "uae_strong_hist"
    ],
    "uaetrendtriangle": [
        "uae_trend_triangle"
    ],
    "uaetrendtriangleage": [
        "uae_trend_triangle_age"
    ],
    "uaetrendtriangledate": [
        "uae_trend_triangle_date"
    ],
    "uaetrending": [
        "uae_trending"
    ],
    "uaeweakbear": [
        "uae_weak_bear"
    ],
    "uaeweakbull": [
        "uae_weak_bull"
    ],
    "uaeweaktriangle": [
        "uae_weak_triangle"
    ]
}

def parameter(name, description, default=None, optional=True):
    return dict(name=name, description=description, default=default, optional=optional)


SEQUENCE_PARAMETERS = [
    parameter('side', 'bull/bullish/long or bear/bearish/short.', 'bull'),
    parameter('timeframe', TIMEFRAME_HELP, '1h'),
    parameter('lookback', 'Maximum delivery-anchor and structure-pivot age, 5–500 bars.', 20),
    parameter('maxWait', 'MSS may close on ANY of candles 1 through maxWait after CISD, not just the next candle. Range 1–100; ignored as a filter when requireMSS=false.', 5),
    parameter('signalAge', 'Maximum completed bars since MSS; since CISD instead when requireMSS=false. Range 0–100. Zero means the latest completed candle.', 0),
    parameter('pivotBars', 'Strict swing confirmation candles on EACH side, 1–10. Pivot must be confirmed by CISD; no pivot is required in CISD-only mode.', 2),
    parameter('requireMSS', 'true/1 waits for a strictly LATER MSS close. false/0 confirms CISD alone without requiring any pivot or structure break.', True),
]

SEQUENCE_FIELDS = [
    ('match', 'boolean', 'Confirmation matching signalAge and not invalidated.'),
    ('status', 'text', 'Pending, confirmed, timed out, expired, invalidated or unavailable.'),
    ('direction', 'text', 'Bullish or Bearish.'),
    ('cisd_level', 'price', 'Frozen first opposing delivery-run OPEN crossed by a completed close.'),
    ('structure_level', 'price', 'Swing frozen at CISD; can be missing in CISD-only mode.'),
    ('invalidation', 'price', 'Frozen delivery-through-CISD wick extreme; a touch invalidates.'),
    ('cisd_time', 'text', 'Timezone-qualified CISD candle completion time.'),
    ('mss_time', 'text', 'Later MSS completion time; empty when requireMSS=false.'),
    ('entry', 'price', 'Underlying MSS close, or CISD close in CISD-only mode; not an option fill.'),
    ('signal_age', 'integer', 'Completed bars since the selected confirmation event.'),
    ('event_id', 'text', 'Sequence identity; combine with symbol/timeframe across watchlists.'),
    ('last_completed_at', 'text', 'Latest completed input time; inspect freshness separately.'),
    ('data_status', 'text', 'OHLC/completion diagnostics, not a provider-freshness guarantee.'),
    ('engine_version', 'text', 'Version of the price-action calculation.'),
]


def field_metadata(rows):
    return [dict(name=name, return_type=kind, description=description) for name, kind, description in rows]


def _extra(name, args, description, example, kind='number', category='Price Action / Candles', aliases=()):
    return dict(name=name, signature=f'{name}({args})', description=description,
                help=description, examples=[example], return_type=kind,
                format='raw' if kind=='boolean' else 'text' if kind=='text' else 'number',
                unit='true/false' if kind=='boolean' else 'label' if kind=='text' else 'value',
                category=category, aliases=list(aliases))


def additional_functions():
    """Implemented public functions missing from the old help registry."""
    entries = [
        _extra('ATR', '[period=14[, timeframe=1d]]', 'Raw Wilder-smoothed average true range in price units; missing OHLC returns unknown.', 'ATR(14, "1d")', 'price', 'Technical Indicators'),
        _extra('SectorName', '', 'Sector name from cached fundamentals; unknown if unavailable.', 'SectorName()', 'text', 'Relative Strength / Sector', ['sector_name']),
        _extra('SectorETF', '', 'Sector ETF code, using the same lookup as Sector().', 'SectorETF()', 'text', 'Relative Strength / Sector', ['sector_etf']),
        _extra('ConfluenceRatio', '', 'Agreeing Candle Context dimensions divided by total, rounded to two decimals. Unknown if the underlying score is unavailable.', 'ConfluenceRatio() >= 0.7'),
        _extra('NecklineLevel', '[shoulderTolerancePct=8[, lookback=30[, left=2[, right=2[, timeframe=1d]]]]]', 'Detected bearish head-and-shoulders neckline price; does not require a neckline breakdown. Unknown if no pattern exists.', 'NecklineLevel(8, 30, 2, 2, "1d")', 'price', aliases=['neckline_level']),
    ]
    corporate = [
        ('InsiderNetDollars', 'Net insider transaction dollars from the cached corporate-events snapshot; not a prediction.', 'InsiderNetDollars() > 1000000', 'number'),
        ('InsiderDollarsBought', 'Cached insider dollars bought.', 'InsiderDollarsBought()', 'number'),
        ('InsiderDollarsSold', 'Cached insider dollars sold.', 'InsiderDollarsSold()', 'number'),
        ('InsiderTransactionCount', 'Cached insider transaction count.', 'InsiderTransactionCount()', 'integer'),
        ('DebtChangePct', 'Cached debt percentage change, in percentage points: -5 means a 5% decrease.', 'DebtChangePct() < -5', 'percent'),
        ('DebtChangeDollars', 'Cached debt change in dollars.', 'DebtChangeDollars()', 'number'),
        ('DebtValue', 'Latest cached debt value in dollars.', 'DebtValue()', 'number'),
        ('VolumePctOfAvg', 'Cached volume as percent of average; 150 means 150% of average.', 'VolumePctOfAvg() > 150', 'percent'),
        ('MaterialEventCount', 'Count in cached material-events JSON; zero when absent or malformed.', 'MaterialEventCount() > 0', 'integer'),
        ('HasMaterialEvent', 'Whether cached material-events JSON contains events; false when absent or malformed.', 'HasMaterialEvent()', 'boolean'),
    ]
    for name, description, example, kind in corporate:
        entries.append(_extra(name, '', description + ' Reads the existing Corporate Events snapshot; no event refresh is triggered.', example, kind, 'Fundamentals'))
    for name in ('IsInvertedCupAndHandle', 'CupHandleDeveloping', 'InvertedCupHandleDeveloping'):
        developing = 'Developing' in name
        entries.append(_extra(name, '[cupLookback=60[, handleBars=10[, handleMaxPct=35[, rimTolerancePct=3[, timeframe=1d]]]]]',
            ('Bearish mirror. ' if 'Inverted' in name else 'Bullish cup/handle. ') +
            ('Detected pattern awaiting breakout.' if developing else 'Detected pattern with confirmed breakdown.') +
            ' Fixed-window geometric heuristic; native-bar semantics, not the completed-only ordered-CISD engine.',
            f'{name}(60, 10, 35, 3, "1d")', 'boolean'))
    for name in ('StrengthHandleDeveloping', 'StrengthHandleBreakout', 'InvertedStrengthHandleDeveloping', 'InvertedStrengthHandleBreakout'):
        entries.append(_extra(name, '[X=20[, Y=10[, Z=40[, timeframe=1d]]]]',
            ('Bearish' if 'Inverted' in name else 'Bullish') + ' legacy strong-candle handle helper. X is anchor lookback, Y maximum anchor age, Z maximum body retracement percent. Uses fixed A=20 and legacy strong-candle defaults. Missing anchor returns unknown.',
            f'{name}(20, 10, 40, "1d")', 'boolean'))
    for side in ('High', 'Low'):
        for suffix, kind, description in (
            ('BodyHigh', 'price', 'Higher of pivot candle open and close.'),
            ('BodyLow', 'price', 'Lower of pivot candle open and close.'),
            ('Date', 'text', 'Date label of the confirmed pivot candle.')):
            name = f'LastSwing{side}{suffix}'
            entries.append(_extra(name, '[lookback=60[, left=2[, right=2[, timeframe=1d]]]]',
                f'Most recent confirmed swing {side.lower()}: {description}', f'{name}(60, 2, 2, "1d")', kind))
    for family, suffix in (('FadeArrow','Date'),('MRTArrow','Age'),('MRTArrow','Date'),
                           ('Diamond','Age'),('Diamond','Date'),('Circle','Age'),('Circle','Date'),
                           ('SolidTriangle','Age'),('SolidTriangle','Date')):
        name=f'UAE{family}{suffix}'
        entries.append(_extra(name, '[side=bull[, timeframe=1d[, bars=20[, mode=confirmed]]]]',
            ('Date label' if suffix=='Date' else 'Bars ago') + f' for the most recent UAE {family} marker in the requested window. Missing marker returns unknown. Confirmed HTF mode by default.',
            f'{name}("bull", "1w", 20)', 'text' if suffix=='Date' else 'integer', 'UAE Framework'))
    return entries


def enrich(catalog, sources, parse, render):
    """Mutate shared metadata once at module load; no database/provider IO."""
    # Merge case-only duplicates so both pages show one canonical reference.
    unique = {}
    for entry in catalog:
        key = entry['name'].lower()
        if key not in unique:
            unique[key] = entry
        else:
            first = unique[key]
            first.update({k:v for k,v in entry.items() if v and not first.get(k)})
    catalog[:] = unique.values()
    by_name = {entry['name'].lower(): entry for entry in catalog}
    for entry in additional_functions():
        if entry['name'].lower() not in by_name:
            catalog.append(entry); by_name[entry['name'].lower()] = entry
    sequence_help = ('CISD crosses the first opposing delivery-run open. With requireMSS=true, freeze a confirmed, '
        'not-previously-broken swing at CISD and wait for a STRICTLY LATER close through it. '
        'MSS can occur on any later candle within maxWait. Same-candle CISD/MSS and wick-only breaks do not qualify. '
        'requireMSS=false confirms CISD alone, with no pivot/MSS requirement. Invalidation takes precedence; '
        'RR never filters these confirmations. ' + TIMEFRAME_HELP)
    for name in ('cisdthenmss', 'cisdthenmssinfo'):
        entry=by_name[name]
        entry.update(category='Price Action / Ordered CISD and Flags', help=sequence_help,
                     parameters=deepcopy(SEQUENCE_PARAMETERS))
        if name=='cisdthenmssinfo':
            entry['parameters'].insert(0, parameter('field', 'Select a field from the return-field reference below.', optional=False))
            entry['fields']=field_metadata(SEQUENCE_FIELDS)
            entry['examples']=[
                'CISDThenMSSInfo("cisd_level", "bull", "1h", 20, 5, 0, 2, true)',
                'CISDThenMSSInfo("mss_time", "bear", "4h", 20, 10, 0, 2, true)',
                'CISDThenMSSInfo("status", "bull", "15m", 20, 5, 0, 2, false)',
            ]
        else:
            entry['examples']=[
                'CISDThenMSS("bull", "1h", 20, 5, 0, 2, true)',
                'CISDThenMSS("bear", "4h", 20, 10, 0, 2, true)',
                'CISDThenMSS("bull", "15m", 20, 5, 0, 2, false)',
                'CISDThenMSS("bear", "1d", 20, 5, 2, 2, false)',
            ]
    for name, bull in (('isbullflag',True),('isbearflag',False)):
        entry=by_name[name]
        entry.update(category='Price Action / Ordered CISD and Flags', aliases=['is_bull_flag' if bull else 'is_bear_flag'],
            help=('Completed candles only. Separate pole -> flag -> signal windows; the breakout candle is excluded from the flag. '
                  'Pole move uses first open to last close; pole range uses highest high minus lowest low. '
                  'Flag wicks and the signal opposite wick must respect the retracement limit. Exactly 50% is allowed; above 50 is rejected. '
                  + ('Bull flag low >= pole high - range*limit/100; signal CLOSE > flag high. '
                     if bull else 'Bear flag high <= pole low + range*limit/100; signal CLOSE < flag low. ')
                  + 'Fixed windows, not fitted flag channels. ' + TIMEFRAME_HELP),
            parameters=[parameter('polePct','Minimum net directional pole percentage; must be positive.',15),
                        parameter('poleBars','Number of pole candles, 2–500.',10),
                        parameter('flagBars','Number of flag candles before the separate signal, 2–100.',8),
                        parameter('flagMaxRetracePct','Maximum wick retracement as percent of pole high-low range: greater than zero and at most 50.',50),
                        parameter('timeframe',TIMEFRAME_HELP,'1d')],
            examples=[f'{entry["name"]}(8, 10, 5, 50, "1d")',f'{entry["name"]}(8, 10, 5, 40, "1d")'])
    mtf=by_name['mtfsweepcisd']
    mtf.update(category='Price Action / Ordered CISD and Flags',
        help=mtf['description']+' requireBOS=1 checks structure BY the CISD trigger, not a later MSS. For strict CISD THEN MSS use CISDThenMSS. Low or unknown RR remains advisory. '+TIMEFRAME_HELP,
        examples=['MTFSweepCISD("match", 20, 5, 0, 0, 0, 0.05)',
                  'MTFSweepCISD("match", 20, 5, 0, 1, 0, 0.05)',
                  'MTFSweepCISD("rr", 20, 5, 0, 0, 0, 0.05)'])
    mtf['parameters']=[
        parameter('field','Output field from the field reference below.',optional=False),
        parameter('lookback','Liquidity/confirmed swing reference lookback, 5–100.',20),
        parameter('sweepWindow','Maximum completed 1H bars from sweep to CISD, 1–20.',5),
        parameter('signalAge','Maximum completed 1H bars since CISD, 0–20.',0),
        parameter('requireBOS','0/1: require structure to have broken BY the CISD close. For a strictly later MSS, use CISDThenMSS.',0),
        parameter('allowCountertrend','0/1: allow opposing directional Weekly/Daily biases with warning. Neutral Weekly remains excluded.',0),
        parameter('bufferPct','Percent buffer beyond sweep extreme for invalidation, greater than zero and at most 2.',0.05),
    ]
    mtf_types={
        'boolean': ('match','aligned','new_alignment','cisd_triggered','pending_sweep','structure_break'),
        'price': ('weekly_high','weekly_low','daily_high','daily_low','entry','invalidation','target',
                  'cisd_level','sweep_level','sweep_extreme','structure_level','last_completed_close'),
        'number': ('rr','current_rr'), 'integer': ('signal_age',),
        'text': ('weekly_bias','daily_bias','weekly_pattern','daily_pattern','alignment','alignment_event_id',
                 'direction','warning','data_status','cisd_direction','status','target_kind','rr_warning',
                 'sweep_kind','delivery_start','trigger_time','event_id','last_completed_at','engine_version'),
    }
    descriptions={
        'rr':'Underlying target/risk at CISD; advisory, can be missing, never a match filter.',
        'current_rr':'Underlying target/risk at latest completed 1H close; advisory, not option RR.',
        'structure_break':'Structure break by CISD close; does not mean MSS occurred after CISD.',
        'trigger_time':'Timezone-qualified CISD completion time.',
        'delivery_start':'First opposing delivery-run candle label.',
        'match':'Confirmation satisfying the selected bias, age and optional structure conditions.',
        'signal_age':'Completed 1H bars since the CISD trigger.',
        'entry':'Underlying CISD close, not an option fill.',
        'data_status':'Input completion, alignment and history diagnostics.',
    }
    mtf['fields']=field_metadata([(name,kind,descriptions.get(name,name.replace('_',' ').capitalize()+'.'))
                                 for kind,names in mtf_types.items() for name in names])

    from .mother_range import FIELDS as mother_fields
    mother=by_name['motherrange']
    mother.update(category='Price Action / Mother and Inside Bars',
        help=('MotherRange uses configurable setupTF and lower triggerTF. A mother must have high-low range '
              '>= strength times the mean high-low range of avgBars completed setup candles BEFORE it; '
              'the mother itself is excluded. Defaults: 1w, 1h, 1.5x and 60. Insufficient baseline or zero '
              'average cannot qualify. Keep the original strong mother while subsequent setup candles '
              'stay STRICTLY inside it; they may expand relative to each other. Boundary equality or a '
              'breach resets the mother. The MOST RECENT inside high/low supplies the breakout level. '
              'Only completed trigger closes qualify, with the prior trigger close on the inside side. '
              'Setup context is frozen for the containing setup bucket, including its final trigger close. '
              'Shift/Lookback step completed triggerTF candles. Intraday candles use the notifier session; '
              'daily and coarser candles use regular sessions. Missing/misaligned/stale data fails closed. '
              'No provider IO or automatic alert-source startup. Legacy numeric (field, maxWeeks, minInside) '
              'calls still select weekly/hourly defaults and apply the strength requirement.'),
        examples=['MotherRange("bull_break", "1w", "1h", 52, 1, 1.5, 60)',
                  'MotherRange("bear_break", "1w", "1h", 52, 1, 1.5, 60)',
                  'MotherRange("bull_break", "1d", "1h", 52, 1, 1.5, 60)',
                  'MotherRange("bear_break", "4h", "15m", 52, 2, 1.5, 60)',
                  'MotherRange("mother_range_multiple", "1w", "1h")',
                  'MotherRange("inside_high", "1w", "1h")'],
        parameters=[parameter('field','Output field; see fields below.',optional=False),
                    parameter('setupTF','Mother/inside timeframe: 15m, 1h, 2h, 4h, 1d, 1w, 1m or 3m. Must exceed triggerTF.','1w'),
                    parameter('triggerTF','Lower confirmation timeframe: 2m, 5m, 15m, 1h, 2h, 4h, 1d, 1w or 1m.','1h'),
                    parameter('maxBars','Maximum mother age in setup candles, 1–520; not elapsed weeks unless setupTF=1w.',52),
                    parameter('minInside','Minimum consecutive inside setup candles, 1–maxBars.',1),
                    parameter('strength','Minimum mother high-low / prior average high-low; positive.',1.5),
                    parameter('avgBars','Prior setup candles in the average, excluding the mother; 1–520.',60)],
        fields=field_metadata([(name,kind,description) for name,(kind,description) in mother_fields.items()]))

    from .price_action_entry import FIELDS as pa_fields
    pa=by_name['priceactionentry']
    pa.update(category='Price Action / MTF Entries',
        help=('Pure-price MTF sequences with a completed setup candle and STRICTLY LATER, fully available entry bars. '
              'reclaim: setup sweeps prior levelBars low/high and closes back inside; entry waits for a confirmed '
              'three-bar higher-low/lower-high near that level, then a close through its preceding entry-bar structure. '
              'break_retest: setup closes beyond prior levelBars high/low; FIRST entry retest holds the level and '
              'a LATER candle closes through the frozen retest extreme. '
              'impulse_inside: directional mother range >=strength times previous avgBars average range, excluding '
              'mother. Its directional body is >=50% of range and close is in the directional outer quarter; '
              'subsequent inside setup candles remain within maxRetracePct of its extreme. Entry crosses '
              'the latest inside level, retests on a LATER bar, then confirms on a STILL LATER close. '
              'Setup levels stay frozen for each sequence. Expiry counts entry candles. Equality and wicks do not '
              'confirm; invalidation or missing data suppresses the event. match is true only on the confirming '
              'entry close; event ID stays stable. Shift/Lookback replays entry candles without future setup data. '
              'Intraday source sessions follow notifier settings; daily and coarser use regular NYSE sessions. '
              'room_r is advisory distance to an observed price obstacle, not predicted return or a mandatory '
              'filter. No automatic stop, target, execution, alert-source enablement or new background job.'),
        examples=['PriceActionEntry("match", "reclaim", "bull", "15m", "2m")',
                  'PriceActionEntry("match", "reclaim", "bear", "1d", "1h")',
                  'PriceActionEntry("match", "break_retest", "bull", "1h", "5m")',
                  'PriceActionEntry("match", "break_retest", "bear", "15m", "2m")',
                  'PriceActionEntry("match", "impulse_inside", "bull", "1w", "1h")',
                  'PriceActionEntry("invalidation", "impulse_inside", "bear", "4h", "15m")'],
        parameters=[parameter('field','Output field; see fields below.',optional=False),
                    parameter('pattern','reclaim, break_retest or impulse_inside.','reclaim'),
                    parameter('side','bull or bear.','bull'),
                    parameter('setupTF','Higher setup/reference timeframe.','15m'),
                    parameter('entryTF','Lower confirmation timeframe; native 2m supported.','2m'),
                    parameter('levelBars','Prior setup bars defining reference levels; max mother age for impulse, 2–520.',20),
                    parameter('maxWait','Entry candles allowed after setup availability, 3–200.',12),
                    parameter('retestPct','Level proximity zone in PERCENT, 0–5; 0.10 means 0.10%.',0.10),
                    parameter('strength','Impulse mother range / prior average range, positive.',1.5),
                    parameter('avgBars','Prior setup ranges averaged for impulse strength, 1–520.',60),
                    parameter('minInside','Inside setup candles for impulse, 1–levelBars.',1),
                    parameter('maxRetracePct','Maximum impulse wick retracement, >0 to 100%; 50% default.',50)],
        fields=field_metadata([(name,kind,description) for name,(kind,description) in pa_fields.items()]))

    def visit(node):
        if hasattr(node,'args') and hasattr(node,'name'):
            entry=by_name.get(node.name.lower())
            if entry is not None:
                example=render(node)
                examples=entry.setdefault('examples',[])
                if example not in examples and len(examples)<6: examples.append(example)
            for arg in node.args: visit(arg)
        elif hasattr(node,'left') and hasattr(node,'right'):
            visit(node.left); visit(node.right)
        elif hasattr(node,'expr'): visit(node.expr)
    for text in sources:
        try: root=parse(text)
        except ValueError: continue  # Existing unparseable sources never break help.
        visit(root)
    examples_with_arguments = {
        'expand': 'expand("CISD then MSS - Bullish 1H")',
        'priorday': 'priorDay(close, 1)',
        'trendlinebreak': 'TrendlineBreak("resistance", 20, 0.3, "1d")',
        'watchlistbreadth': 'WatchlistBreadth("Options Watchlist", 20)',
        'watchlistadvancedecline': 'WatchlistAdvanceDecline("Options Watchlist")',
        'avgabschangepct': 'AvgAbsChangePct(20, "1d")',
        'emaabschangepct': 'EMAAbsChangePct(20, "1d")',
        'notbetween': 'NotBetween(rsi14, 30, 70)',
        'min': 'Min(open, close)', 'max': 'Max(open, close)',
        'stddev': 'stddev(close, 20, "1d")',
        'crossover': 'CrossOver(close, ema13, "1d")',
        'crossunder': 'CrossUnder(close, ema13, "1d")',
        'retracementpct': 'RetracementPct("bullish", 60, 2, 2, "1d")',
        'strongcandlepullback': 'StrongCandlePullback("bull", 20, 10, 40, 20, "1d")',
        'strongcandlepullbackpct': 'StrongCandlePullbackPct("bull", 20, 10, 40, 20, "1d")',
        'strongcandlepullbackbreakout': 'StrongCandlePullbackBreakout("bull", 20, 10, 40, 20, "1d")',
        'strongcandlelevel': 'StrongCandleLevel("bull", "mid", 20, "1d")',
        'nearstrongcandlelevel': 'NearStrongCandleLevel("bull", "mid", 20, 0.75, "1d")',
        'secondleglevel': 'SecondLegLevel("up", "neckline", 45, "1d")',
        'isuaeregime': 'IsUAERegime("bull", "1d")',
        'uaemultitfaligned': 'UAEMultiTFAligned("bull", "1h")',
        'rsidiff': 'RSIDiff(90, "1d")',
        'touchcount': 'TouchCount(ema13, 0.01, 20, "1d")',
        'breakoutage': 'BreakoutAge(ema13, "above", 20, "1d")',
        'volumeatlevel': 'VolumeAtLevel(ema13, 0.01, 60, "1d")',
        'patternbreakout': 'PatternBreakout("W", 60, "1d", 2)',
    }
    for suffix in ('Age','High','Low','Open','Close','ChangePct','AvgAbsChangePct','MoveMultiple'):
        examples_with_arguments[('StrongCandle'+suffix).lower()]=f'StrongCandle{suffix}("bull", 20, "1d")'
    for suffix in ('First','Second','MatchPct','SwingPct','Age'):
        examples_with_arguments[('SecondLeg'+suffix).lower()]=f'SecondLeg{suffix}("up", 45, "1d")'
    for name in ('UAESolidTriangle','UAEWeakTriangle','UAEMRTArrow','UAECircle'):
        examples_with_arguments[name.lower()]=f'{name}("bull", "1d")'
    for name in ('Resistance','Support','ResistanceLower','InsideResistanceZone','InsideSupportZone'):
        examples_with_arguments[name.lower()]=f'{name}(20, "1d")'
    for name in ('WPattern','WPatternStrength','MPattern','MPatternStrength'):
        examples_with_arguments[name.lower()]=f'{name}(60, "1d", 2)'
    for entry in catalog:
        name=entry['name']; key=name.lower()
        if entry.get('examples'): continue
        if key in examples_with_arguments:
            entry['examples']=[examples_with_arguments[key]]
            if key.startswith('watchlist'):
                entry['example_note']='Replace Options Watchlist with your own saved watchlist name or ID.'
            continue
        # A signature whose initial, unbracketed parameters all have defaults
        # can be called without arguments. Never invent values for required args.
        prefix=entry['signature'].split('(',1)[1].split(')',1)[0].split('[',1)[0].strip(' ,')
        if not prefix or all('=' in part for part in prefix.split(',')):
            example=f'{name}()'
            parse(example)
            entry['examples']=[example]
    # Case/underscore aliases remain searchable without duplicate guide rows.
    for entry in catalog:
        entry.setdefault('examples', [])
        entry.setdefault('aliases', [])
        entry['aliases']=sorted(set(entry['aliases']+SPELLING_ALIASES.get(entry['name'].lower(),[])))
        entry.setdefault('help',entry.get('description',''))
        # A filter example such as SlopePct(...) > 2 must insert only its
        # function call into a numeric result column, not the boolean filter.
        def matching_call(node):
            if hasattr(node,'args') and hasattr(node,'name'):
                if node.name.lower()==entry['name'].lower(): return node
                for arg in node.args:
                    match=matching_call(arg)
                    if match is not None: return match
            elif hasattr(node,'left') and hasattr(node,'right'):
                return matching_call(node.left) or matching_call(node.right)
            elif hasattr(node,'expr'): return matching_call(node.expr)
            return None
        for example in entry['examples']:
            root=parse(example)
            call=matching_call(root)
            if call is not None:
                entry['insert_text']=example if call is root else render(call)
                break


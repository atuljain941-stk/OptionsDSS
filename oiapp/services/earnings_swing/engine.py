"""Pure, versioned, symmetric continuation rules. RR is always advisory."""
import math
from datetime import timedelta
import pandas as pd
from . import VERSION
from .calendar import instant, iso, reaction, around, expected_end, horizon_end, is_open

DEFAULT = dict(confirmation_tf='4h', holding_sessions=10, max_event_sessions=40,
               boundary='reaction', acceptance_bars=2, buffer_atr=0.05,
               max_pullback_atr=2.0, retest_atr=0.35, require_retest=False,
               advisory_rr=1.5, min_dte=30, max_dte=90, max_quote_age_sec=180, max_flow_age_sec=900,
               min_oi=100, max_spread_pct=0.15, fee_per_contract=0.65,
               option_slippage=0.02, variant='baseline', max_symbols=100,
               benchmark='SPY', sector_overrides={}, sessions='regular',
               telegram=False, auto_learn=True, live_quotes=True, max_live_chains=5, risk_budget=500., portfolio_risk_limit=2500.,
               max_sector_positions=3, max_symbol_positions=1, max_catalyst_positions=4)


def policy(body):
    if not isinstance(body, dict):
        raise ValueError('Strategy configuration must be an object')
    unknown = set(body)-set(DEFAULT)
    if unknown:
        raise ValueError('Unknown strategy fields: '+', '.join(sorted(unknown)))
    cfg = dict(DEFAULT, **body)
    for key, low, high in [('holding_sessions',5,20),('max_event_sessions',5,120),
                           ('acceptance_bars',2,5),('min_dte',7,365),('max_dte',7,365),
                           ('max_quote_age_sec',10,1800),('max_flow_age_sec',10,3600),('min_oi',1,1000000),('max_symbols',1,300),
                           ('max_sector_positions',1,100),('max_symbol_positions',1,10),('max_catalyst_positions',1,100),('max_live_chains',0,10)]:
        value = float(cfg[key])
        if not math.isfinite(value) or value != int(value) or not low <= value <= high:
            raise ValueError('Invalid '+key)
        cfg[key] = int(value)
    for key, low, high in [('buffer_atr',0,1),('max_pullback_atr',0.1,10),('retest_atr',0,2),
                           ('advisory_rr',0,20),('max_spread_pct',0.001,1),('fee_per_contract',0,20),
                           ('option_slippage',0,2),('risk_budget',1,1e7),('portfolio_risk_limit',1,1e8)]:
        cfg[key] = float(cfg[key])
        if not math.isfinite(cfg[key]) or not low <= cfg[key] <= high:
            raise ValueError('Invalid '+key)
    for key in ('require_retest','telegram','auto_learn','live_quotes'):
        if type(cfg[key]) is not bool:
            raise ValueError(key+' must be true or false')
    if cfg['min_dte'] > cfg['max_dte']:
        raise ValueError('Minimum DTE exceeds maximum DTE')
    if cfg['confirmation_tf'] not in ('1d','4h') or cfg['boundary'] not in ('reaction','week'):
        raise ValueError('Invalid timeframe or earnings boundary')
    if cfg['variant'] not in ('baseline','daily_oi','observed_flow_required') or cfg['sessions'] != 'regular':
        raise ValueError('Unsupported variant or operating session')
    if not isinstance(cfg['sector_overrides'], dict):
        raise ValueError('sector_overrides must map stock symbols to sector ETFs')
    return cfg


def relative_strength(stock, bench, start=None, count=None):
    paired = pd.concat([stock.Close.rename('s'), bench.Close.rename('b')], axis=1).dropna()
    if start is not None:
        paired = paired.loc[paired.index >= pd.Timestamp(start)]
    if count:
        if len(paired) < count+1:
            return None
        paired = paired.tail(count+1)
    if len(paired) < 2:
        return None
    return float((paired.s.iloc[-1]/paired.s.iloc[0]-1)-(paired.b.iloc[-1]/paired.b.iloc[0]-1))


def levels(daily, event, now):
    day, classification = reaction(event['event_time'])
    schedule = around(now, 500, 30)
    reaction_session = schedule.loc[day:day]
    if reaction_session.empty:
        raise ValueError('Reaction session outside available history')
    close = reaction_session.iloc[0].market_close
    before = daily.loc[daily.index < reaction_session.iloc[0].market_open]
    if before.empty:
        raise ValueError('Pre-release close unavailable')
    response = daily.loc[daily.index == close]
    if response.empty:
        raise ValueError('First reaction session is incomplete or missing')
    first = response.iloc[0]
    label = pd.Timestamp(day)
    monday = label-pd.Timedelta(days=label.weekday())
    week_sessions = schedule.loc[monday:monday+pd.Timedelta(days=4)]
    week = daily.loc[(daily.index >= week_sessions.iloc[0].market_open) &
                     (daily.index <= week_sessions.iloc[-1].market_close)]
    weekly_complete = bool(pd.Timestamp(instant(now)) >= week_sessions.iloc[-1].market_close and len(week)==len(week_sessions))
    # Daily typical-price VWAP is explicitly an approximation, not traded VWAP.
    anchor = daily.loc[daily.index >= close]
    if classification == 'in-session':
        anchor = anchor.loc[anchor.index > close]
    volume = anchor.Volume.sum()
    vwap = float((((anchor.High+anchor.Low+anchor.Close)/3)*anchor.Volume).sum()/volume) if volume > 0 else None
    return dict(reaction_session=day, release_session=classification,
                pre_close=float(before.Close.iloc[-1]), pre_close_at=iso(before.index[-1]), reaction_open=float(first.Open),
                reaction_high=float(first.High), reaction_low=float(first.Low), reaction_close=float(first.Close),
                gap=float(first.Open/before.Close.iloc[-1]-1),
                developing_week_high=float(week.High.max()), developing_week_low=float(week.Low.min()),
                completed_week_high=float(week.High.max()) if weekly_complete else None,
                completed_week_low=float(week.Low.min()) if weekly_complete else None,
                event_vwap_estimate=vwap, vwap_policy='Regular-session daily typical price x volume; in-session release day excluded; estimated',
                pre_swing_high=float(before.High.tail(20).max()), pre_swing_low=float(before.Low.tail(20).min()))


def evaluate(symbol, direction, event, daily, confirmation, sector, market, cfg, now, flow=None):
    sign = 1 if direction == 'Bullish' else -1
    row = dict(symbol=symbol, direction=direction, state='WATCHING', blockers=[], warnings=[],
               rules_version=VERSION, holding_sessions=cfg['holding_sessions'], evidence='Unvalidated',
               probability=None, planned_rr=None, execution_status='Signal only', instruments=[],
               flow=flow or {'status':'UNAVAILABLE'}, evaluated_at=iso(now))
    if not event:
        row['blockers'].append('Verified release timestamp and sourced information unavailable')
        return row
    if event.get('verified') is not True:
        row['blockers'].append('Release evidence requires verification')
    if instant(event['available_at']) > instant(now) or instant(event['received_at']) > instant(now):
        row['blockers'].append('Evidence not available at decision time')
    info_matches = event.get('information') == ('improving' if sign == 1 else 'deteriorating')
    row['information'] = event.get('information')
    row['information_changes'] = event.get('changes', [])
    if not info_matches:
        row['blockers'].append('Information direction is mixed, unavailable, or conflicts with trade')
    if daily is None or len(daily) < 61 or confirmation is None or len(confirmation) < 3:
        row['blockers'].append('Insufficient completed daily/confirmation history')
        return row
    if daily.index[-1] > pd.Timestamp(instant(now)) or confirmation.index[-1] > pd.Timestamp(instant(now)):
        raise ValueError('Future or incomplete bars supplied')
    discontinuity = daily.Open/daily.Close.shift(1)
    if ((discontinuity > 1.45) | (discontinuity < .69)).tail(120).any():
        row['blockers'].append('Corporate-action discontinuity requires verified adjusted history')
    row['bar_end'] = iso(confirmation.index[-1])
    fresh = confirmation.index[-1] == pd.Timestamp(expected_end(now, cfg['confirmation_tf']))
    fresh_daily = daily.index[-1] == pd.Timestamp(expected_end(now, '1d'))
    row['freshness'] = dict(completed_bar_end=row['bar_end'], fresh=bool(fresh and fresh_daily))
    if not fresh or not fresh_daily:
        row['blockers'].append('Missing latest completed exchange-session bar')
    try:
        reference = levels(daily, event, now)
    except ValueError as exc:
        row['blockers'].append(str(exc))
        return row
    row['levels'] = reference
    day = reference['reaction_session']
    count = len(daily.loc[daily.index >= pd.Timestamp(day, tz='America/New_York')])
    row['earnings_age'] = count
    if count > cfg['max_event_sessions']:
        row['state'] = 'EXPIRED'
        return row
    prior = daily.Close.shift(1)
    atr = pd.concat([daily.High-daily.Low, (daily.High-prior).abs(), (daily.Low-prior).abs()], axis=1).max(axis=1).tail(14).mean()
    if not math.isfinite(atr) or atr <= 0:
        row['blockers'].append('ATR unavailable')
        return row
    rs = {}
    for name, a, b in [('stock_sector',daily,sector),('stock_market',daily,market),('sector_market',sector,market)]:
        rs[name] = {window: relative_strength(a,b,start=reference['pre_close_at'] if window=='event' else None,
                                            count=None if window=='event' else int(window))
                    if a is not None and b is not None else None for window in ('event','20','60')}
    row['rs'] = rs
    row['absolute_context'] = dict(stock_20_session_return=float(daily.Close.iloc[-1]/daily.Close.iloc[-21]-1),
        annualized_60_session_volatility=float(daily.Close.pct_change().tail(60).std()*math.sqrt(252)),atr=float(atr))
    paired = pd.concat([daily.Close.pct_change().rename('stock'),market.Close.pct_change().rename('market')],axis=1).dropna().tail(60) if market is not None else pd.DataFrame()
    row['market_session_behavior'] = {}
    if not paired.empty:
        for name,mask in [('weak',paired.market<0),('strong',paired.market>0)]:
            part = paired.loc[mask]
            row['market_session_behavior'][name] = dict(sessions=len(part),mean_excess_return=float((part.stock-part.market).mean()) if len(part)>=10 else None)
    rv = None
    if len(confirmation)>20:
        local = confirmation.index.tz_convert('America/New_York')
        latest = local[-1]
        same_bucket = confirmation.loc[(local.hour==latest.hour)&(local.minute==latest.minute)].iloc[:-1].tail(20)
        if len(same_bucket)>=10 and same_bucket.Volume.mean()>0:
            rv = float(confirmation.Volume.iloc[-1]/same_bucket.Volume.mean())
    row['confirmation_bucket_rvol'] = rv
    row['context_note'] = 'Dependent price/RS/volume features; not independent probability confirmations'
    if any(b is None or b.empty or b.index[-1]!=daily.index[-1] for b in (sector,market)):
        row['blockers'].append('Sector or index history is missing/stale at latest daily close')
    if any(rs[k]['event'] is None or sign*rs[k]['event'] <= 0 for k in ('stock_sector','stock_market')):
        row['blockers'].append('Since-event strength versus sector/index does not confirm')
    key = ('reaction_high' if sign==1 else 'reaction_low') if cfg['boundary']=='reaction' else ('completed_week_high' if sign==1 else 'completed_week_low')
    boundary = reference[key]
    if boundary is None:
        row['blockers'].append('Earnings-week range is provisional; completed weekly boundary unavailable')
        return row
    trigger = boundary+sign*cfg['buffer_atr']*atr
    entry = float(confirmation.Close.iloc[-1])
    post = confirmation.loc[confirmation.index > pd.Timestamp(daily.loc[daily.index.strftime('%Y-%m-%d')==day].index[0])]
    tail = post.tail(cfg['acceptance_bars'])
    accepted = len(tail)==cfg['acceptance_bars'] and bool((sign*(tail.Close-trigger)>0).all())
    opposite = reference['reaction_low' if sign==1 else 'reaction_high']
    invalidation = opposite-sign*cfg['buffer_atr']*atr
    # Stop follows observed earnings structure, never altered to improve R/R.
    risk = sign*(entry-invalidation)
    obstacle = reference['pre_swing_high' if sign==1 else 'pre_swing_low']
    target = obstacle if sign*(obstacle-entry)>0 else boundary+sign*max(reference['reaction_high']-reference['reaction_low'],atr)*2
    reward = sign*(target-entry)
    rr = reward/risk if risk > 0 else None
    row.update(trigger_level=float(trigger),entry=entry, invalidation=float(invalidation), target=float(target), underlying_r=float(risk),
               underlying_rr=float(rr) if rr is not None else None, trigger=f'{cfg["acceptance_bars"]} completed {cfg["confirmation_tf"]} closes beyond {trigger:.2f}',
               exit_at=iso(horizon_end(now,cfg['holding_sessions'])), price_response='accepting' if accepted else 'undecided',
               daily_rvol=float(daily.Volume.iloc[-1]/daily.Volume.iloc[-21:-1].mean()) if daily.Volume.iloc[-21:-1].mean()>0 else None)
    if rr is None or rr < cfg['advisory_rr']:
        row['warnings'].append('R/R below advisory threshold; confirmed setup remains visible')
    if reward <= 0:
        row['warnings'].append('Projected target already passed; remaining reward is nonpositive')
    if cfg['variant']=='observed_flow_required' and (not flow or flow.get('status')!='OBSERVED FLOW' or not flow.get('fresh')):
        row['blockers'].append('Observed opening/closing flow required and unavailable/stale')
    if cfg['variant']=='daily_oi' and (not flow or not flow.get('daily_oi_available')):
        row['blockers'].append('Distinct dated daily OI observations unavailable')
    recent = post.tail(5)
    pullback = float(recent.High.max()-entry) if sign==1 else float(entry-recent.Low.min())
    retested = bool(((recent.Low-boundary).abs() <= cfg['retest_atr']*atr).any()) if sign==1 else bool(((recent.High-boundary).abs() <= cfg['retest_atr']*atr).any())
    row['structure'] = dict(acceptance=accepted, retested=retested, pullback_atr=pullback/atr,
                            contraction=float((daily.High-daily.Low).tail(3).mean()/(daily.High-daily.Low).tail(20).mean()))
    if sign*(entry-invalidation) <= 0:
        row['state'] = 'INVALIDATED'
        row['price_response'] = 'rejecting'
    elif accepted and pullback <= cfg['max_pullback_atr']*atr and (retested or not cfg['require_retest']) and not row['blockers']:
        row['state'] = 'CONFIRMED'
    elif info_matches:
        row['state'] = 'PREPARING'
    if not is_open(now):
        row['warnings'].append('Market closed; executable entry pricing unavailable')
    row['warnings'].extend(['Stops cannot guarantee fills through gaps; stop-limit orders may not fill',
                            'Daily and four-hour thesis; no two-minute exit rule',
                            'No calibrated probability or demonstrated options expectancy'])
    return row

"""Observed executable entry premiums; explicitly modeled, unweighted exits."""
import math
from datetime import datetime, time, timedelta
from .calendar import instant, iso, ET, is_open


def european_estimate(spot, strike, days, iv, call):
    if min(spot,strike,iv) <= 0 or not all(math.isfinite(x) for x in (spot,strike,days,iv)):
        raise ValueError('Invalid option model inputs')
    if days <= 0:
        return max(0., (spot-strike) if call else (strike-spot))
    t = days/365.
    d1 = (math.log(spot/strike)+.5*iv*iv*t)/(iv*math.sqrt(t))
    d2 = d1-iv*math.sqrt(t)
    cdf = lambda x: .5*(1+math.erf(x/math.sqrt(2)))
    return spot*cdf(d1)-strike*cdf(d2) if call else strike*cdf(-d2)-spot*cdf(-d1)


def build(row, contracts, cfg, now):
    if row.get('underlying_r',0) <= 0:
        return []
    sign = 1 if row['direction']=='Bullish' else -1
    entry, target, stop = (row[k] for k in ('entry','target','invalidation'))
    r = row['underlying_r']
    share_risk = entry if sign==1 else None  # short shares have unbounded gap loss
    shares = dict(structure='Shares benchmark', entry=entry, planned_loss_per_share=r,
                  max_loss_per_share=share_risk, gap_stress_per_share=abs(entry*.15),
                  planned_rr=row.get('underlying_rr'), benchmark_only=True,
                  note='Underlying reference close; no executable shares quote or short-borrow assumption')
    result = [shares]
    if not contracts or not is_open(now):
        return result
    eligible = []
    for contract in contracts:
        try:
            c = dict(contract)
            if c['type'] != ('CALL' if sign==1 else 'PUT') or c.get('standard') is not True or c.get('multiplier') != 100:
                continue
            quote_time = instant(c['quote_time'])
            if not 0 <= (instant(now)-quote_time).total_seconds() <= cfg['max_quote_age_sec']:
                continue
            expiry = datetime.combine(datetime.fromisoformat(c['expiration']).date(),time(16),ET)
            dte = (expiry.date()-instant(now).astimezone(ET).date()).days
            if not cfg['min_dte'] <= dte <= cfg['max_dte'] or instant(expiry) <= instant(row['exit_at']):
                continue
            for key in ('bid','ask','strike','iv','delta','oi'):
                c[key] = float(c[key])
                if not math.isfinite(c[key]):
                    raise ValueError('Nonfinite quote')
            mid = (c['bid']+c['ask'])/2
            if c['bid'] <= 0 or c['ask'] < c['bid'] or (c['ask']-c['bid'])/mid > cfg['max_spread_pct'] or c['oi'] < cfg['min_oi']:
                continue
            if c['strike'] <= 0 or not .01 <= c['iv'] <= 5 or not 0 <= sign*c['delta'] <= 1:
                continue
            c.update(dte=dte,expiry_at=iso(expiry))
            eligible.append(c)
        except (KeyError,ValueError,TypeError,OverflowError):
            continue
    longs = sorted([x for x in eligible if .45 <= abs(x['delta']) <= .8],
                   key=lambda x:(abs(abs(x['delta'])-.6),abs(x['dte']-60),x['ask']-x['bid']))[:4]
    for long in longs:
        shorts = sorted([x for x in eligible if x['expiration']==long['expiration'] and sign*(x['strike']-long['strike'])>0],
                        key=lambda x:abs(x['strike']-target))[:1]
        for short in [None]+shorts:
            debit = long['ask']+cfg['option_slippage']-(max(0,short['bid']-cfg['option_slippage']) if short else 0)
            width = abs(short['strike']-long['strike']) if short else None
            if debit <= 0 or (width is not None and debit >= width):
                continue
            legs = 2 if short else 1
            fee = cfg['fee_per_contract']*legs
            max_loss = debit*100+fee*2
            max_gain = (width-debit)*100-fee*2 if width else (None if sign==1 else (long['strike']-debit)*100-fee*2)
            quote_width = long['ask']-long['bid']+((short['ask']-short['bid']) if short else 0)
            exit_friction = quote_width/2+cfg['option_slippage']*legs
            horizon = (instant(row['exit_at'])-instant(now)).total_seconds()/86400
            fast_days = min(2.,horizon)
            stress_spot = max(.01,entry*(1-sign*.15))
            specifications = [('fast_target',target,fast_days,1.),('slow_target',target,horizon,.8),
                              ('sideways',entry,horizon,.8),('failure',stop,horizon,1.2),
                              ('adverse_gap',stress_spot,1.,1.4),('iv_expansion',entry,horizon,1.3)]
            scenarios = []
            for label,spot,elapsed,iv_factor in specifications:
                days = max(0,(instant(long['expiry_at'])-instant(now)).total_seconds()/86400-elapsed)
                estimate = european_estimate(spot,long['strike'],days,long['iv']*iv_factor,sign==1)
                if short:
                    estimate -= european_estimate(spot,short['strike'],days,short['iv']*iv_factor,sign==1)
                bounded_estimate = min(width,max(0,estimate)) if width is not None else max(0,estimate)
                exit_value = max(0,bounded_estimate-exit_friction)
                pnl = (exit_value-debit)*100-fee*2
                scenarios.append(dict(name=label,stock=spot,elapsed_days=elapsed,iv_multiplier=iv_factor,
                                      estimated_pnl=round(pnl,2),probability=None,model_bound_applied=bounded_estimate!=estimate))
            loss = max(0,-next(x['estimated_pnl'] for x in scenarios if x['name']=='failure'))
            gain = next(x['estimated_pnl'] for x in scenarios if x['name']=='slow_target')
            planned = gain/loss if loss>0 else None
            units = int(cfg['risk_budget']//max_loss)
            result.append(dict(structure='Debit vertical' if short else 'Long call' if sign==1 else 'Long put',
                               expiration=long['expiration'], long_strike=long['strike'], short_strike=short['strike'] if short else None,
                               entry_debit=round(debit,4), contractual_max_loss=round(debit*100,2), max_loss=round(max_loss,2), max_expiration_gain=max_gain,
                               expiration_rr=max_gain/max_loss if max_gain is not None else None,
                               planned_exit_loss=loss, gap_stress_loss=max(0,-next(x['estimated_pnl'] for x in scenarios if x['name']=='adverse_gap')),
                               planned_rr=planned, round_trip_fees=fee*2, exit_friction_per_share=exit_friction,
                               budget_contracts=units, budget_risk=round(units*max_loss,2),
                               scenarios=scenarios, expected_value=None, quotes=[long]+([short] if short else []),
                               model='European zero-rate, zero-dividend scenario approximation; American exercise/dividend risk not modeled',
                               warnings=['Unweighted scenarios; target-touch value before expiration differs from max payoff',
                                         'Corporate actions, dividends, borrow and scheduled events require review']))
    return result


def surface(contracts,now,max_age):
    """Comparable-delta observed IV context; no inferred forecast probabilities."""
    groups = {}
    for c in contracts:
        try:
            age = (instant(now)-instant(c['quote_time'])).total_seconds()
            if not 0<=age<=max_age or not 0<float(c['iv'])<=5 or not math.isfinite(float(c['delta'])) or abs(float(c['delta']))>1:
                continue
            groups.setdefault(c['expiration'],[]).append(c)
        except (KeyError,ValueError,TypeError):
            continue
    rows = []
    for expiration,chain in sorted(groups.items()):
        def nearest(kind,delta):
            eligible = [c for c in chain if c['type']==kind and abs(abs(float(c['delta']))-delta)<=.1]
            return min(eligible,key=lambda c:abs(abs(float(c['delta']))-delta)) if eligible else None
        call,put,atm = nearest('CALL',.25),nearest('PUT',.25),nearest('CALL',.5)
        rows.append(dict(expiration=expiration,call_25d_iv=float(call['iv']) if call else None,
                         put_25d_iv=float(put['iv']) if put else None,atm_call_iv=float(atm['iv']) if atm else None,
                         put_minus_call_25d_iv=float(put['iv'])-float(call['iv']) if put and call else None))
    return dict(expiries=rows,note='Observed comparable-delta IV context; no cheapness or real-world probability claim')

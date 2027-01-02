"""Conservative credit-vertical candidates from verified standard live quotes."""
import math
import pandas as pd


def age(value,now):
    try:
        t=pd.Timestamp(value)
        return (pd.Timestamp(now)-t).total_seconds() if t.tzinfo is not None else float('inf')
    except (ValueError,TypeError):return float('inf')


def select(row,c,snapshot,earnings,now,market_open):
    sign=1 if row['side']=='bull' else -1
    if not c['option_check']:
        return dict(status='Underlying-only idea',strategy='Bull put credit spread' if sign==1 else 'Bear call credit spread',dte=f"{c['min_dte']}–{c['max_dte']} calendar days",candidate=None,reasons=[],note='Option checks disabled: direction and underlying levels only; strikes, credit, liquidity and spread risk have not been validated.')
    reasons=[];sign=1 if row['side']=='bull' else -1;base=row.get('base') or {}
    stages=('Retest',) if c['option_entry']=='retest' else ('Triggered','Retest')
    if row['state'] not in stages:reasons.append('Waiting for '+('first confirmed retest' if c['option_entry']=='retest' else 'confirmed breakout or retest'))
    if not all(row.get('checks',{}).get(k,False) for k in ('market_relative_strength','sector_relative_strength','liquid','growth')):reasons.append('Underlying leadership/liquidity/quality gates no longer pass')
    if c['market_gate'] and not row.get('alignment'):reasons.append('Daily SPY/sector regime is mixed, opposing or unavailable')
    if not market_open:reasons.append('Option review waits for the regular exchange session')
    if not base:reasons.append('No frozen structural invalidation')
    result=dict(status='Review pending',strategy='Bull put credit spread' if sign==1 else 'Bear call credit spread',
        dte=f"{c['min_dte']}–{c['max_dte']} calendar days",reasons=reasons,candidate=None,
        note='Quote-based research candidate; not a fill or a calibrated POP. Risk excludes fees; assignment/expiration require management.')
    if not snapshot or snapshot.get('symbol')!=row.get('symbol'):
        reasons.append('Fresh standard-option quotes unavailable; enable candidate quote refresh or refresh the option cache')
        return result
    if not 0<=age(snapshot.get('underlying_quote_time'),now)<=c['quote_age_sec']:
        reasons.append('Underlying quote is stale, future-dated or lacks a verified timestamp')
    try:spot=float(snapshot.get('underlying_price'));valid_spot=math.isfinite(spot) and spot>0
    except (ValueError,TypeError):spot=0;valid_spot=False
    if not valid_spot:reasons.append('Underlying quote price unavailable')
    if base and sign*(spot-base['invalidation'])<=0:reasons.append('Live underlying quote violates structural invalidation')
    if not earnings.get('not_applicable'):
        if not earnings.get('confirmed') or not 0<=age(earnings.get('checked_at'),now)<=c['earnings_age_days']*86400:
            reasons.append('A recent confirmed next-earnings date is required')
        if not earnings.get('date'):reasons.append('Next earnings unknown')
    if reasons:return result
    today=pd.Timestamp(now).tz_convert('America/New_York').date();contracts=[]
    for q in snapshot.get('contracts',[]):
        try:
            expiry=pd.Timestamp(q['expiration']).date();dte=(expiry-today).days
            if not c['min_dte']<=dte<=c['max_dte']:continue
            if not earnings.get('not_applicable') and pd.Timestamp(earnings['date']).date()<=expiry:continue
            if q.get('standard') is not True or q.get('multiplier')!=100:continue
            if str(q.get('type','')).upper() not in (('P','PUT') if sign==1 else ('C','CALL')):continue
            if not 0<=age(q.get('quote_time'),now)<=c['quote_age_sec']:continue
            bid,ask,strike,delta,oi=[float(q[k]) for k in ('bid','ask','strike','delta','oi')]
            if not all(math.isfinite(v) for v in (bid,ask,strike,delta,oi)) or not 0<=bid<=ask or strike<=0 or ask<=0:continue
            if oi<c['min_oi'] or (ask-bid)/((ask+bid)/2)>c['max_quote_spread']:continue
            contracts.append(dict(q,expiration=str(expiry),dte=dte,bid=bid,ask=ask,strike=strike,delta=delta))
        except (ValueError,TypeError,KeyError):continue
    candidates=[];boundary=base['invalidation']-sign*c['strike_buffer_atr']*base['atr']
    for short in contracts:
        if not c['min_delta']<=abs(short['delta'])<=c['max_delta']:continue
        if sign*(short['strike']-boundary)>0 or sign*(spot-short['strike'])<=0:continue
        for long in contracts:
            if short['expiration']!=long['expiration'] or sign*(short['strike']-long['strike'])<=0:continue
            width=abs(short['strike']-long['strike']);credit=short['bid']-long['ask']
            if not 0<width<=c['max_width'] or not 0<credit<width:continue
            loss=(width-credit)*100;reward=credit*100;ratio=reward/loss
            if ratio<c['min_credit_risk']:continue
            quantity=int(c['risk_budget']//loss) if c['risk_budget'] else None
            if quantity==0:continue
            candidates.append(dict(expiration=short['expiration'],dte=short['dte'],short_strike=short['strike'],long_strike=long['strike'],
                width=width,credit=round(credit,4),max_profit=round(reward,2),max_loss=round(loss,2),credit_risk=round(ratio,3),
                breakeven=round(short['strike']-sign*credit,4),reference_contracts=quantity,underlying=spot,
                quote_time=min(short['quote_time'],long['quote_time']),underlying_quote_time=snapshot['underlying_quote_time'],source=snapshot.get('source','verified adapter'),
                pricing='Short bid minus long ask; indicative, excludes fees and execution uncertainty'))
    if not candidates:
        reasons.append('No same-expiry standard vertical passes DTE, earnings, structural strike, delta, liquidity, credit/risk and budget checks')
        return result
    candidates.sort(key=lambda x:(-x['credit_risk'],abs(x['dte']-(c['min_dte']+c['max_dte'])/2),x['max_loss']))
    result.update(status='Qualified quote candidate',candidate=candidates[0]);return result

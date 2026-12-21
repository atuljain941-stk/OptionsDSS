"""One marked-to-market GEX model for plans, charts, exports and research.

OI sign convention (+calls/-puts) is a scenario, not observed dealer inventory.
Stored IV is decimal; an explicitly named iv_pct field can supply percent IV.
Provider Greeks are never mixed with Greeks revalued at another spot/time.
"""
import hashlib
import json
import math
from .option_models import gex_gamma, equity_days_remaining

VERSION = 'gex-model-v2'


def number(value, default=None):
    try:
        value = float(value)
        return value if math.isfinite(value) else default
    except (ValueError, TypeError):
        return default


def iv_percent(row):
    value = number(row.get('iv_pct'))
    if value is not None and value > 0:
        return value
    value = number(row.get('iv'))
    return value * 100 if value is not None and value > 0 else None


def atm_iv(rows, spot, fallback=None):
    usable = [(r, iv_percent(r)) for r in rows if number(r.get('strike')) is not None and iv_percent(r)]
    if not usable or not number(spot):
        return number(fallback)
    strike = min((float(r['strike']) for r, _ in usable), key=lambda k: abs(k-spot))
    selected = [(iv, max(1., number(r.get('oi'), 0))) for r, iv in usable if float(r['strike']) == strike]
    return sum(iv*w for iv, w in selected)/sum(w for _, w in selected)


def prepare(rows, days=None, asof=None, fallback_iv=None):
    result, skipped, filled_iv = [], 0, 0
    for raw in rows:
        row = dict(raw)
        side = str(row.get('type', '')).lower()[:1]
        k, oi = number(row.get('strike')), number(row.get('oi'))
        if side not in ('c', 'p') or k is None or k <= 0 or oi is None or oi < 0:
            skipped += 1
            continue
        iv = iv_percent(row)
        if iv is None:
            iv = number(fallback_iv)
            filled_iv += 1
        if iv is None or iv <= 0:
            skipped += 1
            continue
        try:
            t = equity_days_remaining(row['expiration'], asof) if row.get('expiration') else number(days)
        except (ValueError, TypeError):
            skipped += 1
            continue
        if t is None or t <= 0:
            skipped += 1
            continue
        multiplier = number(row.get('multiplier'), 100.)
        if multiplier <= 0:
            skipped += 1
            continue
        result.append(dict(strike=k, oi=oi, side=side, days=t, iv=iv, multiplier=multiplier))
    return result, skipped, filled_iv


def at_price(prepared, spot):
    return sum((1 if r['side']=='c' else -1)*gex_gamma(spot,r['strike'],r['days'],r['iv'])*r['oi']*r['multiplier']*spot*spot*.01 for r in prepared)


def compute(rows, spot, days=None, fallback_iv=None, asof=None):
    from .market_clock import market_now
    asof = asof or market_now()
    spot = number(spot)
    if spot is None or spot <= 0:
        raise ValueError('A positive finite spot is required')
    # Missing strike IV may use observed chain ATM IV. A caller-supplied proxy
    # is explicitly downgraded and cannot qualify an otherwise empty chain.
    observed_iv = atm_iv(rows, spot)
    prepared, skipped, filled = prepare(rows, days, asof, observed_iv or fallback_iv)
    buckets = {}
    for r in prepared:
        exposure = gex_gamma(spot,r['strike'],r['days'],r['iv'])*r['oi']*r['multiplier']*spot*spot*.01
        b = buckets.setdefault(r['strike'], {'call':0., 'put':0.})
        b['call' if r['side']=='c' else 'put'] += exposure
    call = sum(b['call'] for b in buckets.values())
    put = sum(b['put'] for b in buckets.values())
    gross, net = call+put, call-put
    signed = {k:b['call']-b['put'] for k,b in sorted(buckets.items())}
    # Bracket each sign change, refine it, and choose the crossing nearest spot.
    # An identically zero/underflow curve has no identifiable flip.
    roots, prev = [], None
    grid = sorted(set([spot]+[spot*(.8+i*.002) for i in range(201)]))
    for price in grid if prepared and gross > 0 else []:
        value = at_price(prepared, price)
        if prev and value*prev[1] < 0:
            lo, hi, flo = prev[0], price, prev[1]
            for _ in range(24):
                mid = (lo+hi)/2
                fm = at_price(prepared, mid)
                if flo*fm <= 0: hi = mid
                else: lo, flo = mid, fm
            roots.append((lo+hi)/2)
        elif value == 0 and prev and abs(prev[1]) > max(1e-8, gross*1e-12):
            # Verify that the next side really changes sign below; do not
            # manufacture a flip from balanced chains or numerical underflow.
            step = max(.0001, price*1e-5)
            if at_price(prepared, price-step)*at_price(prepared, price+step) < 0:
                roots.append(price)
        prev = price, value
    strikes = sorted(buckets)
    pain_rows=[]
    for r in rows:
        k,oi=number(r.get('strike')),number(r.get('oi'))
        side=str(r.get('type','')).lower()[:1]
        multiplier=number(r.get('multiplier'),100.)
        if k is not None and k>0 and oi is not None and oi>=0 and side in ('c','p') and multiplier>0:
            pain_rows.append(dict(strike=k,oi=oi,side=side,multiplier=multiplier))
    pain_strikes=sorted({r['strike'] for r in pain_rows})
    max_pain = min(pain_strikes, key=lambda settle:sum(r['oi']*r['multiplier']*max(0.,settle-r['strike'] if r['side']=='c' else r['strike']-settle) for r in pain_rows)) if pain_strikes else None
    concentration = sum(sorted(map(abs,signed.values()),reverse=True)[:3])/gross*100 if gross else 0.
    normalized = {'rows':prepared, 'spot':spot, 'version':VERSION}
    digest = hashlib.sha256(json.dumps(normalized,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    quality = 'UNAVAILABLE' if not gross else 'IV_PROXY' if observed_iv is None else 'PARTIAL' if skipped or filled else 'OK'
    return dict(total_gex=round(net,2), gross_gex=round(gross,2), gex_ratio=round(net/gross,4) if gross else 0.,
        call_gex=round(call,2), put_gex=round(put,2), gex_by_strike=signed,
        gex_per_strike={str(k):round(v,2) for k,v in signed.items()},
        gamma_by_strike=[dict(strike=k,**b) for k,b in sorted(buckets.items())],
        gamma_flip=round(min(roots,key=lambda p:abs(p-spot)),2) if roots else None,
        pin_strike=max(strikes,key=lambda k:abs(signed[k])) if strikes and any(signed.values()) else None,
        max_pain=max_pain, regime='UNQUALIFIED' if quality!='OK' else 'POSITIVE_GAMMA' if net>0 else 'NEGATIVE_GAMMA' if net<0 else 'BALANCED_GAMMA',
        net_gex_share_pct=round(abs(net)/gross*100,1) if gross else 0.,
        call_gex_share_pct=round(call/gross*100,1) if gross else 0., put_gex_share_pct=round(put/gross*100,1) if gross else 0.,
        top_three_concentration_pct=round(concentration,1), regime_strength=round(concentration,1),
        regime_strength_label='Top-3 strike GEX concentration', engine_version=VERSION, input_hash=digest,
        input_parameters=normalized, model_quality=quality, included_contracts=len(prepared), skipped_contracts=skipped, atm_fallback_contracts=filled,
        iv_atm=observed_iv, assumption='Model exposure: +calls/-puts, standard 100 multiplier unless supplied; not dealer inventory')

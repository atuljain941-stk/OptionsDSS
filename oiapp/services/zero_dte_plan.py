"""0DTE session plan: overnight futures, gamma levels, first-hour checks, playbook.

Pure calculations on observed inputs; no provider, database or order access.
Structural walls are fixed at the opening price so that a break or a roll can be
measured against them. Exposure uses the shared +calls/-puts GEX scenario, which
is a model assumption and not observed dealer inventory. Check thresholds are
explicit rules of thumb; none is a calibrated probability.
"""
from datetime import datetime, time, timedelta
import math
from statistics import median

import pandas as pd

from .gex_engine import compute, iv_percent, number
from .market_clock import ET

BAR = timedelta(minutes=5)
RANGE_MINUTES = 30        # 09:30-10:00 opening balance
FIRST_HOUR_MINUTES = 60   # playbook triggers are allowed after 10:30
LAST_ENTRY_MINUTES = 45   # no fresh trigger this close to expiry
EMPTY = pd.DataFrame(columns=['Open', 'High', 'Low', 'Close', 'Volume', 'Delta'], index=pd.DatetimeIndex([], tz=ET), dtype=float)


def fmt(value, digits=2):
    return '—' if value is None else f'{value:,.{digits}f}'


def rounded(value, digits=2):
    return None if value is None else round(float(value), digits)


def completed(bars, now):
    """Only closed five-minute candles can confirm anything."""
    if bars is None or bars.empty:
        return EMPTY
    return bars.loc[bars.index+BAR <= pd.Timestamp(now)]


def between(bars, start, end):
    return bars.loc[(bars.index >= pd.Timestamp(start)) & (bars.index < pd.Timestamp(end))]


def globex_start(opened):
    day = opened.astimezone(ET).date()-timedelta(days=1)
    return datetime.combine(day, time(18), tzinfo=ET)


# ── 1. Overnight futures ─────────────────────────────────────────────────

def overnight(bars, sessions, opened, now, settlement=None):
    """Globex range from 18:00 ET until the open, against the prior cash session.

    sessions: completed cash sessions (open, close), oldest first.
    """
    result = dict(available=False, note='No futures candles for this session yet.')
    bars = completed(bars, now)
    if bars.empty or not sessions:
        return result
    prior_open, prior_close = sessions[-1]
    prior = between(bars, prior_open, prior_close)
    begin, end = globex_start(opened), min(now, opened)
    night = between(bars, begin, end)
    if not prior.empty:
        result.update(prior_rth_close=float(prior.Close.iloc[-1]), prior_rth_high=float(prior.High.max()),
                      prior_rth_low=float(prior.Low.min()), prior_session=prior_open.astimezone(ET).date().isoformat())
    if night.empty:
        result['note'] = 'Globex has not traded for this session yet (opens 18:00 ET the evening before).'
        return result
    high, low, last = float(night.High.max()), float(night.Low.min()), float(night.Close.iloc[-1])
    volume = float(night.Volume.sum())
    # Compare with the same elapsed part of earlier overnight sessions.
    usual = []
    for start, _ in sessions:
        left = globex_start(start)
        part = between(bars, left, left+(end-begin))
        if not part.empty and part.index[0] <= pd.Timestamp(left)+timedelta(minutes=30):
            usual.append(float(part.Volume.sum()))
    typical = median(usual) if len(usual) >= 3 else None
    close = result.get('prior_rth_close')
    delta = night.Delta.sum() if night.Delta.notna().mean() >= .8 else None
    result.update(available=True, note=None, high=high, low=low, last=last, volume=volume,
                  relative_volume=rounded(volume/typical) if typical else None,
                  range_position_pct=rounded((last-low)/(high-low)*100, 0) if high > low else None,
                  settlement=settlement, delta=rounded(delta, 0),
                  change=rounded(last-close) if close else None,
                  change_pct=rounded((last/close-1)*100, 3) if close else None,
                  change_vs_settlement=rounded(last-settlement) if settlement else None,
                  asof=(night.index[-1]+BAR).isoformat())
    if close:
        result['location'] = ('above the prior cash high' if last > result['prior_rth_high'] else
                              'below the prior cash low' if last < result['prior_rth_low'] else 'inside the prior cash range')
    return result


def oi_read(oi, bars, sessions, now):
    """Classify the last published OI change against that session's price move.

    CME publishes OI once a day, so overnight positioning is unknown until the
    next report. The published change is never attributed to tonight's move.
    """
    oi = oi or {}
    if oi.get('change') is None:
        return dict(available=False, label='Unavailable', note=oi.get('note') or 'No comparable futures OI saved.')
    closes = []
    for start, end in sessions[-2:]:
        part = between(completed(bars, now), start, end)
        if not part.empty:
            closes.append(float(part.Close.iloc[-1]))
    move = closes[1]-closes[0] if len(closes) == 2 else None
    label = 'Price move for that session unavailable' if move is None else 'No net change'
    if move and oi['change']:
        label = {(True, True): 'New longs added', (True, False): 'Short covering',
                 (False, True): 'New shorts added', (False, False): 'Long liquidation'}[(move > 0, oi['change'] > 0)]
    return dict(oi, available=True, label=label, price_change=rounded(move),
                note=(oi.get('note') or '')+' Last published report, not tonight: overnight OI is only known after the next CME report.')


# ── Gamma structure ──────────────────────────────────────────────────────

def expected_move(spot, iv, days):
    return spot*iv/100*math.sqrt(days/365) if spot and iv and days and days > 0 else None


def structure(rows, anchor, opened, closed, iv=None):
    """Walls valued at the open, on their own side of the opening price."""
    days = (closed-opened).total_seconds()/86400
    model = compute(rows, anchor, days, iv, asof=opened)
    em = expected_move(anchor, model.get('iv_atm') or iv, days)
    strikes = model['gamma_by_strike']
    open_interest = {}
    for row in rows:
        side = 'call' if str(row.get('type', '')).lower().startswith('c') else 'put'
        open_interest[(float(row['strike']), side)] = number(row.get('oi'), 0)

    def ranked(side):
        sign = 1 if side == 'call' else -1
        total = sum(r[side] for r in strikes)
        usable = [r for r in strikes if r[side] > 0 and sign*(r['strike']-anchor) >= 0]
        # The at-the-money strike always has the most 0DTE gamma; it is a
        # pivot, so prefer a strike at least a quarter expected move away.
        away = [r for r in usable if sign*(r['strike']-anchor) >= .25*(em or 0)]
        # Unless the strike beside the open clearly dominates its side.
        if away and max(r[side] for r in away) < max(r[side] for r in usable)/3:
            away = usable
        found = sorted(away or usable, key=lambda r: (-r[side], abs(r['strike']-anchor)))[:3]
        return [dict(strike=r['strike'], gex=r[side], share_pct=rounded(r[side]/total*100, 1),
                     oi=open_interest.get((r['strike'], side))) for r in found]

    def largest_oi(side):
        sign = 1 if side == 'call' else -1
        found = [(v, k) for (k, s), v in open_interest.items() if s == side and v and sign*(k-anchor) >= 0]
        return max(found)[1] if found else None

    calls, puts = ranked('call'), ranked('put')
    return dict(anchor=anchor, expected_move=em, iv_atm=model.get('iv_atm'), quality=model['model_quality'],
                call_wall=calls[0]['strike'] if calls else None, put_wall=puts[0]['strike'] if puts else None,
                calls=calls, puts=puts, largest_call_oi=largest_oi('call'), largest_put_oi=largest_oi('put'),
                gamma_flip=model['gamma_flip'], max_pain=model['max_pain'], pin=model['pin_strike'],
                net_gex=model['total_gex'], gex_ratio=model['gex_ratio'])


def regime(model, spot, em):
    """Positive, negative or transition; the last has no hedging edge."""
    if model.get('quality') == 'UNAVAILABLE' or not spot:
        return dict(state='UNKNOWN', label='Gamma regime unavailable', text='No usable option chain for this expiry.')
    flip, ratio = model.get('gamma_flip'), model.get('gex_ratio') or 0
    near = flip is not None and em and abs(spot-flip) < .15*em
    state = 'TRANSITION' if near or abs(ratio) < .05 else 'POSITIVE' if ratio > 0 else 'NEGATIVE'
    text = dict(POSITIVE='Modelled dealer hedging sells rallies and buys dips, which dampens moves. Bias: mean reversion between the walls.',
                NEGATIVE='Modelled dealer hedging sells weakness and buys strength, which amplifies moves. Bias: follow confirmed breaks.',
                TRANSITION='Price sits on the gamma flip or net gamma is close to zero. Hedging gives no edge until price moves away.')[state]
    return dict(state=state, label={'POSITIVE': 'Positive gamma', 'NEGATIVE': 'Negative gamma', 'TRANSITION': 'Transition zone'}[state],
                text=text, net_gex=model.get('net_gex'), gex_ratio=ratio, gamma_flip=flip,
                flip_distance=rounded(spot-flip) if flip is not None else None)


def converter(etf_bars, futures_bars, now, start):
    """Futures/ETF price ratio from candles with identical timestamps."""
    left, right = completed(etf_bars, now), completed(futures_bars, now)
    joined = pd.concat([left.Close.rename('e'), right.Close.rename('f')], axis=1, join='inner').dropna()
    joined = joined.loc[joined.index >= pd.Timestamp(start)].tail(6)
    if joined.empty:
        return None
    return dict(ratio=float((joined.f/joined.e).median()), asof=(joined.index[-1]+BAR).isoformat(), samples=len(joined))


# ── 2. Live tape ─────────────────────────────────────────────────────────

def tape(bars, opened, closed, now, sessions=()):
    """Opening balance, session VWAP, CVD and same-time relative volume."""
    history = completed(bars, now)
    live = between(history, opened, closed)
    out = dict(available=not live.empty, bars=len(live), last=None, closes=[], ib_high=None, ib_low=None, ib_complete=False,
               vwap=None, vwap_state=None, cvd=None, cvd_ratio=None, price_change_30m=None, relative_volume=None, frame=live)
    if live.empty:
        return out
    balance = between(live, opened, opened+timedelta(minutes=RANGE_MINUTES))
    if not balance.empty:
        out.update(ib_high=float(balance.High.max()), ib_low=float(balance.Low.min()),
                   ib_complete=len(balance) == RANGE_MINUTES//5)
    live = live.copy()
    weight = live.Volume.cumsum()
    live['Vwap'] = ((live.High+live.Low+live.Close)/3*live.Volume).cumsum()/weight.where(weight > 0)
    recent = live.tail(3)
    above, below = (recent.Close > recent.Vwap).all(), (recent.Close < recent.Vwap).all()
    if len(recent) == 3 and recent.Vwap.notna().all():
        out['vwap_state'] = 'ABOVE' if above else 'BELOW' if below else 'ROTATING'
    if live.Delta.notna().mean() >= .8:
        live['Cvd'] = live.Delta.fillna(0).cumsum()
        last = live.tail(6)
        traded = float(last.Volume.sum())
        out.update(cvd=float(live.Cvd.iloc[-1]), cvd_ratio=float(last.Delta.fillna(0).sum())/traded if traded else None)
    window = live.tail(6)
    out['price_change_30m'] = float(window.Close.iloc[-1]-window.Open.iloc[0])
    ratios = []
    for stamp, row in live.tail(3).iterrows():
        offset = stamp-pd.Timestamp(opened)
        earlier = [float(history.Volume.loc[at]) for start, _ in sessions if (at := pd.Timestamp(start)+offset) in history.index]
        if len(earlier) >= 3 and median(earlier) > 0:
            ratios.append(float(row.Volume)/median(earlier))
    out.update(last=float(live.Close.iloc[-1]), closes=[float(v) for v in live.Close.tail(2)],
               vwap=rounded(live.Vwap.iloc[-1]) if pd.notna(live.Vwap.iloc[-1]) else None,
               relative_volume=rounded(sum(ratios)/len(ratios)) if ratios else None, frame=live)
    return out


def wall_test(view, wall, side, tolerance):
    """UNTESTED, TESTING, REJECTED or ACCEPTED from completed candles only."""
    if wall is None or not view['available']:
        return None
    sign = 1 if side == 'call' else -1
    closes = view['closes']
    if len(closes) == 2 and all(sign*(c-wall) > 0 for c in closes):
        return 'ACCEPTED'
    recent = view['frame'].tail(6)
    touched = (recent.High >= wall-tolerance).any() if side == 'call' else (recent.Low <= wall+tolerance).any()
    if not touched:
        return 'UNTESTED'
    return 'REJECTED' if sign*(wall-closes[-1]) > tolerance else 'TESTING'


def wall_flow(rows, volume, wall, side, spot, em):
    """Session volume against static OI: is a new strike replacing the wall?

    Volume has no direction and includes closing trades, so this shows activity
    moving, not confirmed new positions.
    """
    sign = 1 if side == 'call' else -1
    known = {r['strike']: r[side] for r in volume or [] if r.get(side) is not None}
    if wall is None or not known or sum(known.values()) <= 0:
        return dict(status='UNKNOWN', text='No session volume for this side yet.')
    oi = {float(r['strike']): number(r.get('oi'), 0) for r in rows if str(r.get('type', '')).lower().startswith(side[0])}

    def item(strike):
        base = oi.get(strike)
        return dict(strike=strike, volume=known[strike], oi=base, ratio=rounded(known[strike]/base) if base else None)
    at_wall = item(wall) if wall in known else dict(strike=wall, volume=None, oi=oi.get(wall), ratio=None)
    if at_wall['volume'] is None:
        return dict(status='UNKNOWN', wall=at_wall, text='No session volume at the wall strike.')

    def busiest(strikes):
        found = max(strikes, key=lambda k: known[k], default=None)
        return item(found) if found is not None else None
    beyond = busiest([k for k in known if sign*(k-wall) > 0])
    gap = .25*(em or 0)
    inside = busiest([k for k in known if sign*(wall-k) > 0 and sign*(k-spot) > gap])
    strong = lambda x, times, ratio: x and x['volume'] >= times*max(at_wall['volume'], 1) and (x['ratio'] or 0) >= ratio
    name, away = side.capitalize(), 'higher' if side == 'call' else 'lower'
    if strong(beyond, 1.25, 1):
        status, text = 'ROLLING', f"{name} activity is moving {away}: {fmt(beyond['strike'])} trades {fmt(beyond['volume'], 0)} against {fmt(at_wall['volume'], 0)} at the wall."
    elif strong(inside, 2, 2):
        status, text = 'CLOSER', f"A closer {side} strike is taking over at {fmt(inside['strike'])}: {fmt(inside['volume'], 0)} traded, {fmt(inside['ratio'], 1)}x its OI."
    else:
        status, text = 'HOLDING', f"{name} wall {fmt(wall)} still leads: {fmt(at_wall['volume'], 0)} traded, {fmt(at_wall['ratio'], 1)}x its OI."
    return dict(status=status, text=text, wall=at_wall, beyond=beyond, inside=inside)


def skew(rows, spot, em):
    """Put IV minus call IV half an expected move from spot, in vol points."""
    if not spot or not em:
        return None
    def near(side, target):
        found = [(abs(float(r['strike'])-target), iv_percent(r)) for r in rows
                 if str(r.get('type', '')).lower().startswith(side) and number(r.get('strike')) and iv_percent(r)]
        return min(found) if found else None
    put, call = near('p', spot-.5*em), near('c', spot+.5*em)
    atm = [v[1] for v in (near('p', spot), near('c', spot)) if v]
    if not put or not call or max(put[0], call[0]) > em or not atm:
        return None
    return dict(skew=put[1]-call[1], atm_iv=sum(atm)/len(atm))


def checks(view, futures, levels, em, tolerance, flow, iv_now, iv_open, live_regime, names, now, opened):
    """One row per confirmation rule: what each outcome means and where we are."""
    etf, fut = names
    call, put, flip = levels['call_wall'], levels['put_wall'], levels['gamma_flip']
    rows = []

    def add(key, name, holds, breaks, lean, reading):
        rows.append(dict(key=key, name=name, range_rule=holds, break_rule=breaks, lean=lean, reading=reading))

    ib = view['ib_high'] is not None
    lean, reading = 'PENDING', 'Waiting for the 9:30–10:00 range.'
    if ib and view['ib_complete']:
        lean = 'UP' if view['last'] > view['ib_high'] else 'DOWN' if view['last'] < view['ib_low'] else 'RANGE'
        reading = f"Range {fmt(view['ib_low'])}–{fmt(view['ib_high'])}, last close {fmt(view['last'])}."
    elif ib:
        reading = f"Building: {fmt(view['ib_low'])}–{fmt(view['ib_high'])} so far."
    add('balance', 'Opening balance (9:30–10:00)', 'After 10:00, 5m closes stay inside the range.',
        'A 5m close outside the range in the direction of the break.', lean, reading)

    lean, reading = 'PENDING', 'Needs three completed 5m candles.'
    if view['vwap_state']:
        same = not futures['vwap_state'] or futures['vwap_state'] == view['vwap_state']
        lean = 'RANGE' if view['vwap_state'] == 'ROTATING' else 'NEUTRAL' if not same else 'UP' if view['vwap_state'] == 'ABOVE' else 'DOWN'
        reading = f"{etf} {view['vwap_state'].lower()} VWAP {fmt(view['vwap'])}; " + (
            f"{fut} {futures['vwap_state'].lower()} its VWAP {fmt(futures['vwap'])}." if futures['vwap_state'] else f'{fut} VWAP unavailable.')
        if not same:
            reading += ' They disagree, so there is no confirmation.'
    add('vwap', 'Session VWAP', 'Price keeps crossing VWAP.',
        f'Three 5m closes on one side of VWAP in both {etf} and {fut}.', lean, reading)

    for side, wall, out in (('call', call, 'UP'), ('put', put, 'DOWN')):
        state = wall_test(view, wall, side, tolerance)
        over = 'above' if side == 'call' else 'below'
        lean = {None: 'PENDING', 'UNTESTED': 'NEUTRAL', 'TESTING': 'NEUTRAL', 'REJECTED': 'RANGE', 'ACCEPTED': out}[state]
        reading = {None: 'No cash candles yet.' if wall is not None else 'Wall unavailable.', 'UNTESTED': f'Not tested in the last 30 minutes ({fmt(wall)}).',
                   'TESTING': f'Testing {fmt(wall)} now.', 'REJECTED': f'Tagged {fmt(wall)} and closed back inside.',
                   'ACCEPTED': f'Two 5m closes {over} {fmt(wall)}.'}[state]
        add(side+'_wall', f'{side.capitalize()} wall {fmt(wall)}', 'Price tags the wall and a 5m candle closes back inside.',
            f'Two 5m closes in a row {over} the wall.', lean, reading)

    lean, reading = 'PENDING', 'Waiting for cash trading.'
    if view['available']:
        state = live_regime['state']
        lean = 'RANGE' if state == 'POSITIVE' else 'NEUTRAL'
        if state == 'NEGATIVE' and view['vwap_state'] in ('ABOVE', 'BELOW'):
            lean = 'UP' if view['vwap_state'] == 'ABOVE' else 'DOWN'
        reading = f"{live_regime['label']} at {fmt(view['last'])}; flip {fmt(flip)}."
    add('flip', f'Gamma flip {fmt(flip)}', 'Price holds where modelled net gamma is positive.',
        'Price holds where net gamma is negative; VWAP gives the direction.', lean, reading)

    states = {side: flow[side]['status'] for side in ('call', 'put')}
    lean = ('PENDING' if 'UNKNOWN' in states.values() else
            'NEUTRAL' if states['call'] == states['put'] == 'ROLLING' else 'UP' if states['call'] == 'ROLLING' else
            'DOWN' if states['put'] == 'ROLLING' else 'RANGE')
    add('flow', '0DTE volume against OI', 'Wall strikes keep the most volume, or closer strikes build on both sides.',
        'A strike beyond the wall trades 1.25x the volume at the wall and at least its own OI: the wall is rolling.',
        lean, flow['call']['text']+' '+flow['put']['text'])

    lean, reading = 'PENDING', 'Needs the 9:30 strike snapshot and live option IV.'
    if iv_now and iv_open and view['available']:
        vol, tilt = iv_now['atm_iv']-iv_open['atm_iv'], iv_now['skew']-iv_open['skew']
        lean = ('DOWN' if vol >= 1.5 and tilt >= 1 else 'UP' if vol >= 1.5 and tilt <= -1 else
                'RANGE' if vol <= .5 and abs(tilt) < 1 else 'NEUTRAL')
        reading = f'Since the first snapshot: ATM IV {vol:+.1f}, put-minus-call skew {tilt:+.1f} vol points.'
    add('skew', 'IV and skew', 'ATM IV flat or falling with stable skew.',
        'ATM IV up 1.5+ points: with put skew up 1+ it favours down, with put skew down 1+ it favours up.', lean, reading)

    lean, reading = 'PENDING', f'No buy/sell volume split from the {fut} feed yet.'
    if futures['cvd_ratio'] is not None and futures['bars'] >= 3:
        share, move = futures['cvd_ratio'], futures['price_change_30m']
        size = .1*(em or 0)*levels.get('ratio', 1)
        up, down = share >= .05, share <= -.05
        rising, falling = move > size, move < -size
        lean = 'UP' if up and rising else 'DOWN' if down and falling else 'RANGE'
        detail = ('confirms the move' if lean != 'RANGE' else 'but price is not following: absorption' if up and not rising or down and not falling else 'no aggressive side')
        reading = f'30m CVD {share*100:+.1f}% of volume with {fut} {move:+.2f}; {detail}.'
    add('cvd', f'{fut} cumulative delta', 'CVD pushes at a wall but price stalls (absorption), or CVD is flat.',
        'CVD and price make new session extremes together.', lean, reading)

    lean, reading = 'PENDING', 'Needs three earlier sessions for a same-time comparison.'
    pace = futures['relative_volume']
    if pace is not None:
        direction = rows[0]['lean']
        lean = direction if pace >= 1.5 and direction in ('UP', 'DOWN') else 'RANGE' if pace < .8 else 'NEUTRAL'
        reading = f'Last 15m at {pace:.2f}x normal volume for this time of day.'
    add('volume', f'{fut} volume', 'Under 0.8x normal: breaks are likely to fail.',
        'At least 1.5x normal on the candles that leave the opening range.', lean, reading)
    return rows


def thesis(opening, night, em, ratio):
    """Overnight thesis from the regime at the open and the futures direction."""
    state = opening['state']
    change = night.get('change')
    limit = .15*(em or 0)*(ratio or 1)
    drift = 0 if change is None or abs(change) <= limit else 1 if change > 0 else -1
    if state == 'POSITIVE':
        return dict(kind='RANGE', text='Fade the walls back toward the pin while the walls hold.')
    if state == 'NEGATIVE':
        return (dict(kind='UP', text='Upside continuation: futures are up overnight and hedging amplifies.') if drift > 0 else
                dict(kind='DOWN', text='Downside continuation: futures are down overnight and hedging amplifies.') if drift < 0 else
                dict(kind='EXPANSION', text='Expansion in either direction: follow the first confirmed break.'))
    return dict(kind='NONE', text='No overnight edge: wait for price to leave the gamma flip.' if state == 'TRANSITION' else 'No thesis without a usable option chain.')


def verdict(kind, rows, ready):
    lean = {r['key']: r['lean'] for r in rows}
    votes = {k: sum(v == k for v in lean.values()) for k in ('UP', 'DOWN', 'RANGE')}
    def broke(side):
        other = votes['DOWN' if side == 'UP' else 'UP']
        return lean['balance'] == lean['vwap'] == side and votes[side] >= 3 and votes[side] > other
    # The far wall counts too: a down break through the put wall ends an up thesis.
    accepted = 'UP' if lean['call_wall'] == 'UP' else 'DOWN' if lean['put_wall'] == 'DOWN' else None
    leader = 'UP' if broke('UP') else 'DOWN' if broke('DOWN') else 'RANGE' if votes['RANGE'] >= 3 and votes['RANGE'] > max(votes['UP'], votes['DOWN']) else None
    if not ready:
        status = 'WAITING'
    elif kind == 'RANGE':
        status = 'INVALIDATED' if accepted or leader in ('UP', 'DOWN') else 'CONFIRMED' if leader == 'RANGE' else 'MIXED'
    elif kind in ('UP', 'DOWN'):
        against = 'DOWN' if kind == 'UP' else 'UP'
        status = 'INVALIDATED' if accepted == against or lean['balance'] == lean['vwap'] == against else 'CONFIRMED' if leader == kind else 'MIXED'
    elif kind == 'EXPANSION':
        status = 'CONFIRMED' if leader in ('UP', 'DOWN') else 'MIXED'
    else:
        status = 'NO_THESIS'
    return dict(status=status, votes=votes, leader=leader)


# ── 3. Playbook ──────────────────────────────────────────────────────────

def playbook(view, futures, levels, rows, live_regime, flow, em, tolerance, clock, qualified):
    lean = {r['key']: r['lean'] for r in rows}
    call, put, flip, pin = levels['call_wall'], levels['put_wall'], levels['gamma_flip'], levels['pin']
    last, state = view['last'], live_regime['state']
    minutes, remaining = clock['elapsed'], clock['remaining']
    closes = view['closes']
    beyond = lambda level, sign: None if level is None or len(closes) < 2 else all(sign*(c-level) > 0 for c in closes)
    known = lambda value, test: None if value in (None, 'PENDING', 'UNKNOWN') else test(value)
    setups = []

    def targets(start, sign, *values):
        found = sorted({round(v, 2) for v in values if v is not None and sign*(v-start) >= max(tolerance, .2*(em or 0))}, key=lambda v: sign*v)
        return found[:2]

    def add(key, name, family, trigger, conditions, action, goals, stop, stop_text, hedge, broken):
        met = [c['met'] for c in conditions]
        if trigger is None or not view['available']:
            status, note = 'WAIT', 'Level unavailable.' if trigger is None else 'Waiting for cash trading.'
        elif remaining <= LAST_ENTRY_MINUTES:
            status, note = 'CLOSED', 'Too close to expiry for a new entry.'
        elif broken:
            status, note = 'INVALID', stop_text
        elif all(m is True for m in met):
            status = 'TRIGGERED' if minutes >= FIRST_HOUR_MINUTES and qualified else 'ARMED'
            note = ('All conditions met on completed candles.' if status == 'TRIGGERED' else
                    'Conditions met, but option inputs are unverified.' if not qualified else 'Conditions met; entries start at 10:30 ET.')
        elif met[0]:
            status = 'ARMED'
            missing = sum(m is None for m in met)
            note = f'{sum(m is True for m in met)} of {len(met)} conditions met' + (f'; {missing} without data.' if missing else '.')
        else:
            status, note = 'WAIT', 'Price is not at the trigger.'
        setups.append(dict(key=key, name=name, family=family, trigger=rounded(trigger), conditions=conditions, action=action, targets=goals,
                           invalidation=rounded(stop), invalidation_text=stop_text, hedge_text=hedge, status=status, note=note))

    cond = lambda text, met: dict(text=text, met=None if met is None else bool(met))
    vwap = view['vwap']
    positive = None if state == 'UNKNOWN' else state == 'POSITIVE'
    for side, wall, sign, name in (('call', call, -1, 'Fade the call wall'), ('put', put, 1, 'Fade the put wall')):
        test = wall_test(view, wall, side, tolerance)
        push, over = ('UP', 'above') if side == 'call' else ('DOWN', 'below')
        add('fade_'+side, name, 'Mean reversion', wall, [
            cond(f'Price tags {fmt(wall)} and a 5m candle closes back inside', known(test, lambda s: s == 'REJECTED')),
            cond('Modelled net gamma is still positive at this price', positive),
            cond(f'Futures CVD does not confirm the push {over} the wall', known(lean['cvd'], lambda v: v != push)),
            cond(f'{side.capitalize()} volume is not rolling {"higher" if side == "call" else "lower"}', known(flow[side]['status'], lambda s: s != 'ROLLING')),
        ], ('Bear call spread with the short strike at or above the wall.' if side == 'call' else 'Bull put spread with the short strike at or below the wall.'),
            targets(wall, sign, vwap, pin, levels['max_pain']) if wall is not None else [], wall,
            f'Two 5m closes {over} {fmt(wall)}.',
            (f'Above {fmt(wall)} the wall stops absorbing. If call activity rolls higher, hedging chases the rally against this trade.' if side == 'call' else
             f'Below the flip at {fmt(flip)} modelled hedging sells into weakness, against this trade.' if flip is not None else
             'No gamma flip was found in this strike window, so use the wall break as the only exit.'),
            test == 'ACCEPTED')

    breakout = None if call is None else max(call, view['ib_high'] or call)
    add('breakout', 'Call-wall breakout', 'Breakout', breakout, [
        cond(f'Two 5m closes above {fmt(breakout)}', beyond(breakout, 1)),
        cond('Futures CVD and price rise together', known(lean['cvd'], lambda v: v == 'UP')),
        cond('Call volume rolls to a higher strike', known(flow['call']['status'], lambda s: s == 'ROLLING')),
        cond('Futures volume is at least 1.5x normal', None if futures['relative_volume'] is None else futures['relative_volume'] >= 1.5),
    ], 'Call debit vertical, bought near the money and sold at the first target.',
        targets(breakout, 1, *(c['strike'] for c in levels['calls']), breakout+.5*(em or 0), breakout+(em or 0)) if breakout is not None else [],
        breakout, f'A 5m close back below {fmt(breakout)}.',
        f'Back under {fmt(call)} in positive gamma, hedging sells rallies again and pulls price to the pin.', False)

    base = flip if flip is not None else put
    down = None if base is None else min(base, view['ib_low'] or base)
    add('breakdown', 'Gamma-flip breakdown' if flip is not None else 'Put-wall breakdown', 'Breakout', down, [
        cond(f'Two 5m closes below {fmt(down)}', beyond(down, -1)),
        cond('Modelled net gamma is negative at this price', None if state == 'UNKNOWN' else state == 'NEGATIVE'),
        cond('Futures CVD and price fall together', known(lean['cvd'], lambda v: v == 'DOWN')),
        cond('Futures volume is at least 1.5x normal', None if futures['relative_volume'] is None else futures['relative_volume'] >= 1.5),
    ], 'Put debit vertical, bought near the money and sold at the first target.',
        targets(down, -1, *(p['strike'] for p in levels['puts']), down-.5*(em or 0), down-(em or 0)) if down is not None else [],
        down, f'A 5m close back above {fmt(down)}.',
        f'Above {fmt(flip)} modelled hedging buys dips again, against this trade.' if flip is not None else 'No gamma flip was found in this strike window.', False)

    if flip is not None and levels['anchor'] < flip:
        add('reclaim', 'Gamma-flip reclaim', 'Breakout', flip, [
            cond(f'Two 5m closes above {fmt(flip)}', beyond(flip, 1)),
            cond('Price is above session VWAP', None if vwap is None else last > vwap),
            cond('Futures CVD is not falling with price', known(lean['cvd'], lambda v: v != 'DOWN')),
        ], 'Call debit vertical toward the call wall; expect slower movement once gamma turns positive.',
            targets(flip, 1, pin, call), flip, f'A 5m close back below {fmt(flip)}.',
            f'Below {fmt(flip)} hedging amplifies declines again, against this trade.', False)
    return setups


# ── Assembly ─────────────────────────────────────────────────────────────

def phase(now, opened, closed, night):
    if now >= closed:
        return 'CLOSED', 'Session closed'
    if now >= opened+timedelta(minutes=FIRST_HOUR_MINUTES):
        return 'INTRADAY', 'Intraday monitoring'
    if now >= opened+timedelta(minutes=RANGE_MINUTES):
        return 'FIRST_HOUR', 'First-hour confirmation'
    if now >= opened:
        return 'OPENING', 'Opening range forming'
    return ('PREMARKET', 'Pre-market plan') if night['available'] else ('PLANNING', 'Next-session plan')


def build(data):
    """Assemble one ETF's plan from the loader's observed inputs."""
    now, opened, closed = data['now'], data['opened'], data['closed']
    sessions = data['sessions']
    names = data['symbol'], data['root'].lstrip('/')
    bars, futures_bars = data.get('bars'), data.get('futures_bars')
    night = overnight(futures_bars, sessions, opened, now, data.get('settlement'))
    view = tape(bars, opened, closed, now, sessions)
    futures = tape(futures_bars, opened, closed, now, sessions)
    spot = data['spot']
    anchor = float(view['frame'].Open.iloc[0]) if view['available'] else spot
    rows = data['rows']
    levels = structure(rows, anchor, opened, closed, data.get('iv_atm'))
    em = levels['expected_move']
    convert = converter(bars, futures_bars, now, sessions[-1][0]) if sessions else None
    ratio = convert['ratio'] if convert else None
    levels['ratio'] = ratio or 1
    tolerance = max(.0003*anchor, .08*(em or 0))

    # Before the open value gamma at the open; afterwards at the current time.
    asof = min(max(now, opened), closed-timedelta(minutes=1))
    price = view['last'] if now >= closed and view['last'] else spot
    current = compute(rows, price, None, data.get('iv_atm'), asof=asof)
    current_em = expected_move(price, current.get('iv_atm') or data.get('iv_atm'), (closed-asof).total_seconds()/86400)
    opening_regime = regime(levels, anchor, em)
    live_regime = regime(dict(quality=current['model_quality'], gamma_flip=current['gamma_flip'], gex_ratio=current['gex_ratio'],
                              net_gex=current['total_gex']), price, current_em)
    flow = {side: wall_flow(rows, data.get('volume'), levels[side+'_wall'], side, price, current_em) for side in ('call', 'put')}
    iv_now = skew(data.get('live_rows') or [], price, current_em)
    base = data.get('baseline')
    iv_open = None
    if base:
        left = max(60, (closed-base['at']).total_seconds())/86400
        iv_open = skew(base['rows'], base['spot'], expected_move(base['spot'], levels['iv_atm'], left))
    matrix = lambda v, f, at, model: checks(v, f, levels, em, tolerance, flow, iv_now, iv_open, model, names, at, opened)
    live = matrix(view, futures, now, live_regime)
    plan = thesis(opening_regime, night, em, ratio)
    decision = verdict(plan['kind'], live, view['ib_complete'])
    end = opened+timedelta(minutes=FIRST_HOUR_MINUTES)
    first_hour = None
    if now >= end and view['available']:
        # Candle evidence can be rebuilt at 10:30; option volume and IV cannot.
        early, early_futures = (tape(b, opened, closed, end, sessions) for b in (bars, futures_bars))
        if early['available']:
            blank = {side: dict(status='UNKNOWN', text='') for side in ('call', 'put')}
            model = compute(rows, early['last'], None, data.get('iv_atm'), asof=end)
            state = regime(dict(quality=model['model_quality'], gamma_flip=model['gamma_flip'], gex_ratio=model['gex_ratio']), early['last'], em)
            first_hour = verdict(plan['kind'], checks(early, early_futures, levels, em, tolerance, blank, None, None, state, names, end, opened), early['ib_complete'])
    clock = dict(elapsed=(now-opened).total_seconds()/60, remaining=(closed-now).total_seconds()/60)
    qualified = data.get('quality') == 'OK' and levels['quality'] == 'OK' and data['expiry'] == opened.astimezone(ET).date().isoformat()
    setups = playbook(view, futures, levels, live, live_regime, flow, em, tolerance, clock, qualified)
    to_future = lambda v: rounded(v*ratio) if v is not None and ratio else None
    for item in setups:
        item.update(trigger_futures=to_future(item['trigger']), invalidation_futures=to_future(item['invalidation']),
                    targets=[dict(price=v, futures=to_future(v)) for v in item['targets']])
    code, label = phase(now, opened, closed, night)
    index = index_levels(data.get('index'), futures_bars, sessions, opened, closed, now)

    table = []
    for key, name in (('call_wall', 'Call wall (resistance)'), ('gamma_flip', 'Gamma flip'), ('pin', 'Gamma pin'),
                      ('max_pain', '0DTE max pain'), ('put_wall', 'Put wall (support)')):
        table.append(dict(key=key, name=name, price=rounded(levels[key]), futures=to_future(levels[key]),
                          index=(index or {}).get(key), index_futures=(index or {}).get(key+'_futures'),
                          distance=rounded(levels[key]-price) if levels[key] is not None else None))
    series = view['frame']
    if now < opened and bars is not None:
        series = between(completed(bars, now), globex_start(opened), opened)
    cvd = futures['frame']
    return dict(symbol=names[0], root=names[1], contract=data.get('contract'), session=opened.astimezone(ET).date().isoformat(),
        expiry=data['expiry'], is_zero_dte=data['expiry'] == opened.astimezone(ET).date().isoformat(), phase=code, phase_label=label, asof=now.isoformat(),
        open_et=opened.astimezone(ET).strftime('%H:%M'), close_et=closed.astimezone(ET).strftime('%H:%M'),
        spot=rounded(price), futures_price=rounded(futures['last'] or night.get('last')), ratio=ratio, ratio_asof=(convert or {}).get('asof'),
        overnight=night, open_interest=oi_read(data.get('oi'), futures_bars, sessions, now), levels=table,
        walls=dict(calls=levels['calls'], puts=levels['puts'], largest_call_oi=levels['largest_call_oi'], largest_put_oi=levels['largest_put_oi']),
        index=index, expected_move=rounded(em), remaining_move=rounded(current_em) if now < closed else None, iv_atm=rounded(levels['iv_atm'], 1),
        regime=live_regime, opening_regime=opening_regime, thesis=plan, verdict=decision, first_hour=first_hour, checks=live, playbook=setups, flow=flow,
        option_delta_15m=data.get('option_delta'), oi_asof=data.get('oi_asof'), qualified=qualified, quality=data.get('quality'), warnings=data.get('warnings') or [],
        ib=dict(high=view['ib_high'], low=view['ib_low'], complete=view['ib_complete']), vwap=view['vwap'],
        candles=[[t.astimezone(ET).strftime('%Y-%m-%dT%H:%M'), *[rounded(r[c]) for c in ('Open', 'High', 'Low', 'Close')],
                  rounded(r['Vwap']) if 'Vwap' in series and pd.notna(r['Vwap']) else None] for t, r in series.iterrows()],
        cvd=[[t.astimezone(ET).strftime('%Y-%m-%dT%H:%M'), round(v)] for t, v in cvd.Cvd.items()] if 'Cvd' in cvd else [])


def index_levels(index, futures_bars, sessions, opened, closed, now):
    """SPX walls, shifted to futures by the last matched cash-hours basis."""
    if not index:
        return None
    if index.get('error') or not index.get('rows'):
        return dict(symbol=index['symbol'], error=index.get('error') or 'No option rows')
    left, right = completed(index.get('bars'), now), completed(futures_bars, now)
    joined = pd.concat([left.Close.rename('i'), right.Close.rename('f')], axis=1, join='inner').dropna().tail(6)
    basis = float((joined.f-joined.i).median()) if len(joined) else None
    price = index.get('spot')
    # The cash index does not trade overnight: use futures minus basis instead.
    if basis is not None and not right.empty and now < opened:
        price = float(right.Close.iloc[-1])-basis
    live = between(left, opened, closed)
    anchor = float(live.Open.iloc[0]) if not live.empty else price
    if not anchor:
        return dict(symbol=index['symbol'], error='Index price unavailable')
    model = structure(index['rows'], anchor, opened, closed)
    out = dict(symbol=index['symbol'], basis=rounded(basis), basis_asof=(joined.index[-1]+BAR).isoformat() if len(joined) else None,
               regime=regime(model, anchor, model['expected_move']), quality=model['quality'], spot=rounded(price))
    for key in ('call_wall', 'put_wall', 'gamma_flip', 'max_pain', 'pin'):
        out[key] = rounded(model[key])
        out[key+'_futures'] = rounded(model[key]+basis) if model[key] is not None and basis is not None else None
    return out

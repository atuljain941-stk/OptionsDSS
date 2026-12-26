"""One plain read of the session: how GEX moved, which trades moved it, did price agree.

GEX here has two parts. The start is last night's open interest (+calls/-puts), fixed
for the day and revalued at the current price and time. On top of it goes every 0DTE trade whose
buyer or seller side was observed today: a customer buying a call or a put leaves
the dealer shorter gamma, a customer selling either leaves the dealer longer. Whether
a trade opened or closed a position does not matter for that change.

The call and put walls are fixed from the same open interest at the opening price,
so a break stays visible, and are judged by price first and by the trades at the strike.

Index futures never create a read. They confirm it or hold its trade back, and the
verdict is saved so that readings with and without futures can be compared.

Pure calculations plus one additive table. Thresholds are rules of thumb, so every
reading is saved with what price did in the next 30 minutes. No rate is shown until
there are enough separate readings to support one.
"""
from contextlib import closing
from datetime import datetime
from functools import lru_cache
import json
import math
import sqlite3

from .delta_flow import ET
from . import gex_flow_futures as futures_view
from .gex_engine import atm_iv, iv_percent, number
from .option_models import equity_days_remaining, gex_gamma

VERSION = 'gex-flow-read-v1'
SYMBOLS = ('SPY', 'QQQ', 'IWM')
WINDOW = 30             # minutes compared for flow and price
SLOT = 300              # one saved reading every five minutes
MIN_TRADES = 50         # trades with a known side in the window
MIN_SHARE = .5          # share of all trades in the window with a known side
MIN_MINUTES = 24        # minutes of the window that must have trades
FLOW_EDGE = .15         # net / total customer delta that counts as one-sided
GAMMA_EDGE = .10        # net / total customer gamma that counts as one-sided
MOVE_EDGE = .50         # share of the option-implied 30-minute move that counts as a move
MIN_SAMPLE, MIN_DAYS = 30, 10

DIRECTION = {'DOWN_FAST': 'DOWN', 'DOWN_SLOW': 'DOWN', 'UP_FAST': 'UP', 'UP_SLOW': 'UP', 'RANGE': 'RANGE',
             'CALL_WALL_HELD': 'DOWN', 'PUT_WALL_HELD': 'UP'}
NAMES = dict(DOWN_FAST='Down, hedging adds to it', DOWN_SLOW='Down, hedging slows it', UP_FAST='Up, hedging adds to it', UP_SLOW='Up, hedging slows it',
             CALL_WALL_HELD='Turned back at the call wall', PUT_WALL_HELD='Bounced at the put wall', RANGE='Range', UNCONFIRMED='Option flow without price', PRICE_ONLY='Price without option flow', AGAINST='Price against option flow', MIXED='No clear direction')


def opening(close):
    return datetime.fromtimestamp(close, ET).replace(hour=9, minute=30).timestamp()


def clock(epoch):
    return datetime.fromtimestamp(epoch, ET).strftime('%-I:%M %p') if epoch else None


# ── GEX now ──────────────────────────────────────────────────────────────

def exposure(rows, traded, spot, expiry, at):
    """Modelled GEX from open interest, and the same after today's observed trades.

    traded: {(strike, 'call'|'put'): customer contracts bought minus sold}.
    """
    asof = datetime.fromtimestamp(at, ET)
    days = equity_days_remaining(expiry, asof)
    level = atm_iv(rows, spot)
    if days <= 0 or not level:
        return None
    base, iv = {}, {}
    for r in rows:
        strike, oi, side = number(r.get('strike')), number(r.get('oi')), str(r.get('type', '')).lower()[:1]
        if strike and oi is not None and oi >= 0 and side in ('c', 'p'):
            key = strike, 'call' if side == 'c' else 'put'
            base[key] = base.get(key, 0)+(oi if side == 'c' else -oi)
            iv[key] = iv_percent(r) or level
    if not any(base.values()):
        return None

    def unit(key, price):
        return gex_gamma(price, key[0], days, iv.get(key, level))*100*price*price*.01
    book = {k: base.get(k, 0)-traded.get(k, 0) for k in base.keys() | traded.keys()}
    unit_now = {k: unit(k, spot) for k in book}

    def flip(positions):
        """Sign change nearest to spot, searched where 0DTE gamma can matter."""
        reach = max(.01, 3*level/100*math.sqrt(days/365))
        prices = [spot*(1-reach+reach*i/30) for i in range(61)]
        total = lambda p: sum(v*unit(k, p) for k, v in positions.items() if v)
        values, found = [total(p) for p in prices], []
        for a, b, x, y in zip(prices, prices[1:], values, values[1:]):
            if x*y < 0:
                found.append(a+(b-a)*abs(x)/(abs(x)+abs(y)))
        return round(min(found, key=lambda p: abs(p-spot)), 2) if found else None
    return dict(gex_oi=sum(v*unit_now[k] for k, v in base.items()), gex=sum(v*unit_now[k] for k, v in book.items()),
                gross=sum(abs(v)*unit_now[k] for k, v in book.items()), flip_oi=flip(base), flip=flip(book), unit=unit_now, iv=level,
                move_30m=spot*level/100*math.sqrt(WINDOW/525600), move_left=spot*level/100*math.sqrt(days/365))


# ── What traded, and what price did ──────────────────────────────────────

def day_base(points):
    return next((p['base'] for p in reversed(points) if p.get('base')), None)


def cumulative(strike_rows):
    """{'strike|kind': [bought, sold, all volume]} from the collector's running totals."""
    out = {}
    for r in strike_rows.values():
        v = out.setdefault(f"{float(r['strike']):g}|{r['kind']}", [0, 0, 0])
        for i, name in enumerate(('buy', 'sell', 'volume')):
            v[i] += r[name]
    return out


def split(key):
    strike, kind = key.split('|')
    return float(strike), kind


def activity(now, before, unit):
    """Per contract over the window, largest effect on GEX first."""
    out = []
    for key, value in now.items():
        bought, sold, volume = (max(0, a-b) for a, b in zip(value, before.get(key, (0, 0, 0))))
        if not volume:
            continue
        strike, kind = split(key)
        known, net = bought+sold, bought-sold
        label = 'Side unknown' if known < MIN_SHARE*volume else 'Two-way' if abs(net) < FLOW_EDGE*known else f"{kind.title()} {'buying' if net > 0 else 'selling'}"
        out.append(dict(strike=strike, kind=kind, bought=bought, sold=sold, unknown=max(0, volume-known), net=net, label=label,
                        gex_effect=-net*unit.get((strike, kind), 0), gamma_traded=known*unit.get((strike, kind), 0)))
    return sorted(out, key=lambda r: (-abs(r['gex_effect']), r['strike']))


def window(state, at):
    """Price, customer delta and data coverage over the last completed minutes."""
    start = at-60*WINDOW
    bars = {int(t): v for t, v in state['bars'].items()}
    prices = sorted((t+60, v[0]) for t, v in bars.items() if v[0] and t+60 <= at)
    minute = lambda name: [v for t, v in (state.get(name) or {}).items() if start <= int(t) < at]
    quality = minute('minute_quality')
    seen, known = sum(q[0] for q in quality), sum(q[1] for q in quality)
    inside = [v for t, v in bars.items() if start <= t < at]
    before = [p for t, p in prices if start-180 <= t <= start]
    return dict(path=[(t, p) for t, p in prices if start < t <= at], price=prices[-1][1] if prices and prices[-1][0] >= at-180 else None, price_before=before[-1] if before else None,
                average=sum(p for _, p in prices)/len(prices) if prices else None,
                delta=sum(v[1]+v[2] for v in inside), delta_total=sum(v['absolute'] for v in minute('minute_notional')),
                seen=seen, known=known, share=known/seen if seen else 0, minutes=sum(q[0] > 0 for q in quality))


# ── Call and put walls ───────────────────────────────────────────────────

def choose_walls(rows, price, state, level):
    """Largest open-interest gamma on each side of price, valued as at the open."""
    from .zero_dte_plan import structure
    closed = datetime.fromtimestamp(state['session_close_epoch'], ET)
    model = structure(rows, price, closed.replace(hour=9, minute=30), closed, level)
    return dict(call=model['call_wall'], put=model['put_wall'])


def hold_line(up, wall, average):
    """The level a move must keep: a broken wall or the session average, whichever is nearer price."""
    if wall and wall['status'] == 'BROKEN':
        return (max if up else min)(wall['strike'], average)
    return average


def wall_read(side, strike, view, rows, totals, oi, edge):
    """How price behaved at the wall, and whether trades there build or drain it."""
    if strike is None:
        return None
    above = 1 if side == 'call' else -1
    gap = lambda p: above*(strike-p)              # positive while the wall is intact
    path, spot = view['path'], view['price']
    touched = any(gap(p) <= edge for _, p in path)
    # Ten minutes of closes beyond the wall, not one print, is a break.
    broken = len(path) >= 10 and all(gap(p) < 0 for _, p in path[-10:]) and gap(spot) < -edge/2
    status = 'BROKEN' if broken else 'TESTING' if gap(spot) <= edge else 'HELD' if touched else 'AWAY'
    recent = next((r for r in rows if r['strike'] == strike and r['kind'] == side), None)
    bought, sold, _ = totals.get(f'{strike:g}|{side}', (0, 0, 0))
    label, change = recent['label'] if recent else 'No trades', -(bought-sold)/oi*100 if oi else None
    flow = 'BUILDING' if label.endswith('selling') else 'DRAINING' if label.endswith('buying') else 'UNCLEAR'
    name = f'{side} wall'
    lead = {'BROKEN': f"Price has stayed {'above' if above > 0 else 'below'} the {name} for ten minutes.", 'TESTING': f'Price is at the {name} now.',
            'HELD': f'Price reached the {name} and turned back.', 'AWAY': f'Price has not reached the {name} in the last {WINDOW} minutes.'}[status]
    then = {'BUILDING': f'{side.title()}s there are being sold, which strengthens it.', 'DRAINING': f'{side.title()}s there are being bought, which weakens it.',
            'UNCLEAR': 'Trades there show no clear buyer or seller.'}[flow]
    return dict(side=side, strike=strike, distance=round(strike-spot, 2), status=status, flow=flow, oi=oi, net_today=bought-sold,
                change_pct=change and round(change, 1), text=lead+' '+then)


# ── The read ─────────────────────────────────────────────────────────────

def money(value):
    size = abs(value)
    text = f'{size/1e9:.2f}B' if size >= 1e9 else f'{size/1e6:.0f}M'
    return ('−' if value < 0 else '+')+'$'+text


def driver(rows, direction):
    """The trade type that contributed most in the direction of the flow."""
    net = {k: sum(-r['gex_effect'] for r in rows if r['kind'] == k) for k in ('call', 'put')}
    down = {'put buying': net['put'], 'call selling': -net['call']}
    up = {'call buying': net['call'], 'put selling': -net['put']}
    options = down if direction == 'DOWN' else up
    return max(options, key=options.get)


def interpret(view, gex, rows, started, at, walls=None):
    """Map price, observed flow and GEX to one state. Direction needs price and flow to agree."""
    hold = lambda state, headline, why, change='': dict(state=state, direction=None, headline=headline, why=[why], meaning='No trade direction from this panel yet.', change=change)
    ready = max(started, at-60*WINDOW)+60*WINDOW
    if view['price_before'] is None and at < ready+120:
        return hold('WARMUP', f'First read at about {clock(ready+120)} ET', f'It compares the last {WINDOW} minutes, and recording started at {clock(started)} ET.')
    if gex is None:
        return hold('NO_DATA', 'No read: option chain unavailable', 'GEX cannot be valued without open interest and implied volatility.')
    if view['price'] is None or view['price_before'] is None:
        return hold('NO_DATA', 'No read: price has gaps', f'The last {WINDOW} minutes are missing price data.')
    if view['known'] < MIN_TRADES or view['share'] < MIN_SHARE or view['minutes'] < MIN_MINUTES:
        return hold('NO_DATA', 'No read: too few trades show who was buying',
                    f"Buyer or seller is known for {view['share']:.0%} of {view['seen']:,} trades, across {view['minutes']} of the last {WINDOW} minutes.",
                    f'It needs at least {MIN_SHARE:.0%}, {MIN_TRADES} trades and {MIN_MINUTES} minutes.')

    spot, average = view['price'], view['average']
    move, edge = spot-view['price_before'], MOVE_EDGE*gex['move_30m']
    price = 'UP' if move > edge and spot > average else 'DOWN' if move < -edge and spot < average else 'FLAT'
    tilt = view['delta']/view['delta_total'] if view['delta_total'] else 0
    flow = 'UP' if tilt > FLOW_EDGE else 'DOWN' if tilt < -FLOW_EDGE else 'NONE'
    traded = sum(r['gamma_traded'] for r in rows)
    change = sum(r['gex_effect'] for r in rows)/traded if traded else 0
    trend = 'RISING' if change > GAMMA_EDGE else 'FALLING' if change < -GAMMA_EDGE else 'STEADY'
    ratio = gex['gex']/gex['gross'] if gex['gross'] else 0
    near = gex['flip'] is not None and abs(spot-gex['flip']) < .15*gex['move_left']
    gamma = 'NEUTRAL' if abs(ratio) < .05 or near else 'LONG' if ratio > 0 else 'SHORT'
    fast = gamma == 'SHORT' or gamma == 'NEUTRAL' and trend == 'FALLING'
    side = flow if flow != 'NONE' else 'DOWN'
    lead, words = driver(rows, side), dict(UP='rising', DOWN='falling', FLAT='flat')

    why = [f"Price is {words[price]}: {move:+.2f} in {WINDOW} minutes, {'above' if spot > average else 'below'} its average since recording began ({average:.2f}).",
           {'NONE': 'Option flow is two-sided: no clear lean from buyers or sellers.',
            'UP': f'Option flow leans up, led by {lead}.', 'DOWN': f'Option flow leans down, led by {lead}.'}[flow],
           {'RISING': 'Recent trades are raising GEX: options are being sold to dealers.', 'FALLING': 'Recent trades are lowering GEX: options are being bought from dealers.',
            'STEADY': 'Recent trades are not changing GEX much.'}[trend]+' '+
           {'SHORT': 'GEX is negative, so hedging adds to moves.', 'LONG': 'GEX is positive, so hedging slows moves.',
            'NEUTRAL': f"Price is close to the gamma flip ({gex['flip']:.2f}), so hedging can switch sides." if near else 'GEX is close to zero, so hedging gives no edge.'}[gamma]]
    walls = walls or {}
    call, put = walls.get('call'), walls.get('put')
    ahead = call if price == 'UP' else put if price == 'DOWN' else None
    why += [w['text'] for w in (call, put) if w and w['status'] != 'AWAY']
    low, high = (pick([average, *(p for _, p in view['path'])]) for pick in (min, max))
    if high-low < 2*edge:                         # too tight to be a useful trigger
        low, high = (low+high)/2-edge, (low+high)/2+edge
    if price != 'FLAT' and price == flow:
        state, word = f"{price}_{'FAST' if fast else 'SLOW'}", price.title()
        side_word = 'above' if price == 'DOWN' else 'below'
        headline = f"{word}, and hedging is adding to it" if fast else f"{word}, but hedging is slowing it"
        meaning = f"Favour {'breaks lower' if price == 'DOWN' else 'breaks higher'} and avoid fading the move." if fast else 'Expect a slower move with pullbacks. Take profits sooner and do not chase.'
        ends = f'Price back {side_word} {average:.2f}, or option flow turning the other way.'
        if ahead and ahead['status'] == 'BROKEN':
            headline = f"{word} through the {ahead['side']} wall at {ahead['strike']:g}"+(', and hedging is adding to it' if fast else ', but hedging is slowing it')
            ends = f"Price back {side_word} {hold_line(price == 'UP', ahead, average):.2f}, or option flow turning the other way."
        elif ahead and ahead['status'] == 'TESTING':
            meaning = f"Price is at the {ahead['side']} wall ({ahead['strike']:g}). Wait for ten minutes {'below' if price == 'DOWN' else 'above'} it before following the move."
    elif any(w and w['status'] == 'HELD' and w['flow'] != 'DRAINING' for w in (call, put)) and gamma != 'SHORT' and price == 'FLAT':
        wall = next(w for w in (call, put) if w and w['status'] == 'HELD' and w['flow'] != 'DRAINING')
        up = wall['side'] == 'put'
        state, headline = f"{wall['side'].upper()}_WALL_HELD", f"{'Bounced at the put' if up else 'Turned back at the call'} wall at {wall['strike']:g}"
        meaning = f"The wall is holding. Favour {'the long' if up else 'the short'} side back toward {average:.2f}, not a break."
        ends = f"Price {'below' if up else 'above'} {wall['strike']:g}, or {wall['side']}s there being bought."
    elif price == 'FLAT' and gamma == 'LONG' and trend != 'FALLING':
        state, headline = 'RANGE', 'Range: hedging is holding price in'
        meaning = 'Favour fading the edges of the range over chasing breaks.'
        ends = f'GEX starting to fall, or price leaving {low:.2f} to {high:.2f}.'
    elif price == 'FLAT' and flow != 'NONE':
        state, headline = 'UNCONFIRMED', f"{'Bearish' if flow == 'DOWN' else 'Bullish'} option flow, but price has not followed"
        meaning = 'Wait. Flow that price ignores is often being absorbed.'
        ends = f"Price {'below' if flow == 'DOWN' else 'above'} {low if flow == 'DOWN' else high:.2f} while the flow continues."
    elif price != 'FLAT' and flow != 'NONE':
        state, headline = 'AGAINST', f"Price is {words[price]}, but option flow leans the other way"
        meaning = f"Trust price over flow. The {'bearish' if flow == 'DOWN' else 'bullish'} trades are not being paid, so do not follow them."
        ends = 'Price and option flow pointing the same way.'
    elif price != 'FLAT':
        state, headline = 'PRICE_ONLY', f'Price is {words[price]} without option flow behind it'
        meaning, ends = 'Wait. Dealer hedging is not a reason for this move to continue.', 'Option flow leaning the same way as price.'
    else:
        state, headline, meaning, ends = 'MIXED', 'No clear direction', 'Wait. Neither price nor option flow has a lean.', f'Price leaving {low:.2f} to {high:.2f} with option flow behind it.'
    return dict(state=state, direction=DIRECTION.get(state), headline=headline, why=why, meaning=meaning, change=ends, low=round(low, 2), high=round(high, 2),
                inputs=dict(price=price, flow=flow, gamma=gamma, trend=trend, move=round(move, 2), tilt=round(tilt, 3), gamma_tilt=round(change, 3), ratio=round(ratio, 3)))


def start_of_day(state, given, level):
    """Fix open interest, walls and starting GEX once. given: rows for IV, plus night OI when found."""
    night = given.get('night')
    oi = night['oi'] if night else {f"{float(r['strike']):g}|{'call' if str(r['type']).lower().startswith('c') else 'put'}": number(r.get('oi'), 0) for r in given['rows']}
    book = join(oi, given['rows'])
    price = next(v[0] for _, v in sorted(state['bars'].items(), key=lambda b: int(b[0])) if v[0])
    opened = opening(state['session_close_epoch'])
    at = opened if state['started'] <= opened+SLOT else state['started']
    first = exposure(book, {}, price, state['expiry'], at)
    return dict(oi=oi, kind=night['kind'] if night else 'older', asof=night['asof'] if night else given.get('asof'), walls=choose_walls(book, price, state, level),
                start=first and dict(at=at, price=price, gex=round(first['gex_oi'], 2)))


def join(oi, rows):
    """The day's fixed open interest with each contract's current implied volatility."""
    iv = {(float(r['strike']), 'call' if str(r['type']).lower().startswith('c') else 'put'): iv_percent(r) for r in rows}
    return [dict(strike=split(k)[0], type=split(k)[1], oi=v, iv_pct=iv.get(split(k))) for k, v in oi.items()]


def sample(state, given, earlier, at):
    """One saved point: GEX, strikes and the read. earlier: today's points, oldest first."""
    view, started = window(state, at), state['started']
    totals = cumulative(state['strike_rows'])
    traded = {split(k): v[0]-v[1] for k, v in totals.items()}
    base, fixed = day_base(earlier), None
    level = atm_iv(given['rows'], view['price']) if given['rows'] and view['price'] else None
    # Older open interest is only a stand-in until last night's is found.
    if level and (not base or base['kind'] == 'older' and given.get('night')):
        base = fixed = start_of_day(state, given, level)
    book = join(base['oi'], given['rows']) if base else []
    gex = exposure(book, traded, view['price'], state['expiry'], at) if level and book else None
    past = [p for p in earlier if p['at'] <= at-60*WINDOW+90]
    # Before the first saved point is old enough, everything traded is recent.
    recent = activity(totals, past[-1]['totals'] if past else {}, gex['unit'] if gex else {})
    anchor = base['walls'] if gex else None
    walls = {}
    if gex and anchor:
        walls = {side: wall_read(side, strike, view, recent, totals, base['oi'].get(f'{strike:g}|{side}') if strike else None, MOVE_EDGE*gex['move_30m']) for side, strike in anchor.items()}
        if any(w and w['status'] == 'BROKEN' for w in walls.values()):
            fresh = choose_walls(book, view['price'], state, gex['iv'])
            for side, w in walls.items():
                if w and w['status'] == 'BROKEN' and fresh[side] not in (None, w['strike']):
                    w['next'] = fresh[side]
    read = interpret(view, gex, recent, started, at, walls)
    # GEX added or removed at each strike since the previous saved point.
    heat = {}
    for row in activity(totals, earlier[-1]['totals'] if earlier else {}, gex['unit'] if gex else {}):
        heat[f"{row['strike']:g}"] = heat.get(f"{row['strike']:g}", 0)+row['gex_effect']
    since = earlier[-1]['at'] if earlier else 0
    minutes = [[int(t)+60, v[0]] for t, v in sorted(state['bars'].items(), key=lambda b: int(b[0])) if v[0] and since < int(t)+60 <= at]
    keep = lambda name: round(gex[name], 2) if gex and gex[name] is not None else None
    point = dict(at=at, started=started, price=view['price'], average=view['average'] and round(view['average'], 2), totals=totals, strikes=recent[:8], read=read,
                 base=fixed, walls=walls, heat={k: round(v) for k, v in heat.items() if round(v)}, minutes=minutes,
                 delta=round(sum(v[1]+v[2] for t, v in state['bars'].items() if int(t) < at)),
                 **{k: keep(k) for k in ('gex_oi', 'gex', 'flip_oi', 'flip', 'move_30m', 'move_left', 'iv')},
                 coverage=dict(share=round(view['share'], 3), seen=view['seen'], known=view['known'], minutes=view['minutes']))
    if gex and base['start']:
        first = base['start']
        point['story'] = dict(late=first['at'] > opening(state['session_close_epoch']), since=first['at'], start=first['gex'], now=gex['gex'], by_trades=gex['gex']-gex['gex_oi'], by_price_time=gex['gex_oi']-first['gex'])
    point['futures'] = given.get('futures')
    point['verdict'] = futures_view.verdict(point['futures'], read['direction'])
    point['commentary'] = commentary(point, state['session_close_epoch'])
    return point


# ── Commentary: possible moves and trade ideas ───────────────────────────

FIRST_ENTRY, LAST_ENTRY = 60, 45       # minutes after the open and before the close


def speak(point, trades, note):
    """Three lines: what is happening, the possible trade, and what proves it wrong."""
    read, spot, flip, average = point['read'], point['price'], point['flip'], point['average']
    state, inputs = read['state'], read['inputs']
    walls = {k: w for k, w in (point.get('walls') or {}).items() if w}
    where = f"{'Above' if spot > flip else 'Below'} the gamma flip at {flip:.2f}" if flip is not None else f"{'Above' if spot > average else 'Below'} the session average of {average:.2f}, with no gamma flip nearby"
    gex = {'RISING': 'is rising', 'FALLING': 'is falling', 'STEADY': 'is steady'}[inputs['trend']]
    # Name the strikes behind the largest one-sided effect on GEX.
    top = next((r['label'] for r in point['strikes'] if r['label'].endswith('ing')), None)
    at = sorted(r['strike'] for r in point['strikes'][:5] if r['label'] == top)
    if top:
        kind, act = top.split()
        gex += f" and {kind.lower()}s are being {'bought' if act == 'buying' else 'sold'} at {at[0]:g}"+(f' to {at[-1]:g}' if len(at) > 1 else '')
    held = next((w for w in walls.values() if w['status'] == 'HELD'), None)
    if state in ('DOWN_FAST', 'DOWN_SLOW', 'UP_FAST', 'UP_SLOW'):
        up = read['direction'] == 'UP'
        wall = walls.get('call' if up else 'put')
        line = hold_line(up, wall, average)
        view = f"{'Upside' if up else 'Downside'} is favoured while price stays {'above' if up else 'below'} {line:.2f}."
    elif state.endswith('HELD') and held:
        view = f"The {held['side']} wall at {held['strike']:g} turned price back, so a drift toward {average:.2f} is favoured."
    elif state == 'RANGE':
        view = 'Price is favoured to stay in its range'+(f" between {walls['put']['strike']:g} and {walls['call']['strike']:g}." if len(walls) == 2 and all(w['status'] != 'BROKEN' for w in walls.values()) else '.')
    else:
        view = 'No side is favoured.'
    idea = trades[0] if trades else None
    if idea and idea['status'] == 'FITS':
        trade, wrong = f"{idea['name']}: {idea['legs'][0].lower()+idea['legs'][1:]}. Target: {idea['target'][0].lower()+idea['target'][1:]}.", idea['exit']+'.'
    elif read['direction'] and idea:
        trade, wrong = f"No trade yet. {idea['name']} ({idea['legs'][0].lower()+idea['legs'][1:]}). {idea['when']}", idea['exit']+'.'
    elif read['direction']:
        trade, wrong = 'No trade. The walls are too far away, broken, or being bought, so there is nothing good to sell against.', read['change']
    else:
        trade, wrong = f"No trade. {read['headline']}.", None
    return dict(situation=f'{where}. GEX {gex}. {view}', trade=trade, wrong=wrong, next=None if read['direction'] else read['change'], note=note,
                futures=futures_view.sentence(point.get('futures'), point.get('verdict')))


def commentary(point, close):
    """Both paths from here and the option structures that fit them. Ideas only, never orders."""
    read, spot = point['read'], point['price']
    if 'inputs' not in read:
        return None
    state, at, inputs = read['state'], point['at'], read['inputs']
    edge, left = MOVE_EDGE*point['move_30m'], point['move_left']
    walls = {k: w for k, w in (point.get('walls') or {}).items() if w}
    # A broken wall turns into the level price should not lose again.
    named = {}
    for side, w in walls.items():
        named[w['strike']] = f'broken {side} wall' if w['status'] == 'BROKEN' else f'{side} wall'
        if w.get('next'):
            named.setdefault(w['next'], f'next {side} strike')
    if point['flip'] is not None:
        named.setdefault(point['flip'], 'gamma flip')
    named.setdefault(point['average'], 'session average')
    futures = point.get('futures') or {}
    for side in ('high', 'low'):
        if futures.get(side) is not None:
            named.setdefault(futures[side], f'overnight {side}')
    level = lambda k: f'{k:.2f} ({named[k]})' if k in named else f'{k:.2f}'
    low, high = read['low'], read['high']

    def path(up):
        sign, start = (1, high) if up else (-1, low)
        steps = sorted((k for k in named if sign*(k-start) > edge/2 and abs(k-spot) <= 1.5*left), reverse=not up)[:2]
        reach = round(spot+sign*left, 2)
        beyond = f'there is no major level before {reach:.2f}' if sign*(reach-start) > edge else 'the move would be larger than options price for today'
        text = f"{'Above' if up else 'Below'} {start:.2f}, "+('watch '+' then '.join(map(level, steps)) if steps else beyond)+'. '
        text += {'SHORT': 'Negative GEX can extend this move.', 'LONG': 'Positive GEX should slow this move.', 'NEUTRAL': 'GEX is near zero, so expect no help from hedging.'}[inputs['gamma']]
        return dict(name='Higher' if up else 'Lower', trigger=start, levels=steps, reach=reach, text=text)

    def debit(up, active, when, exit_at, why, entry=None):
        sign, kind = (1, 'call') if up else (-1, 'put')
        entry = entry or (spot if active else high if up else low)
        ahead = sorted((k for k in named if edge < sign*(k-entry) <= left), key=lambda k: abs(k-entry))
        target = ahead[0] if ahead else round(entry+sign*.6*left, 2)
        buy = round(entry)
        sell = buy+sign*min(5, max(1, round(abs(target-buy))))
        risk, reward = sign*(entry-exit_at), sign*(target-entry)
        ratio = reward/risk if risk > 0 else None
        if active and (ratio is None or ratio < 1):
            active, when = False, 'Wait for a better price: the target is closer than the exit from here.'
        return dict(name=f"{kind.title()} debit spread", legs=f'Buy {buy} {kind}, sell {sell} {kind}', status='FITS' if active else 'WAIT', when=when,
                    target=level(target), exit=f"Price {'below' if up else 'above'} {exit_at:.2f}", ratio=ratio and round(ratio, 1), why=why)

    def credit(side, active, when, why):
        w = walls[side]
        up = 1 if side == 'call' else -1
        return dict(name=f'{side.title()} credit spread', legs=f"Sell {w['strike']:g} {side}, buy {w['strike']+2*up:g} {side}", status='FITS' if active else 'WAIT', when=when,
                    target=f"Price stays {'below' if up > 0 else 'above'} {w['strike']:g}", exit=f"Ten minutes {'above' if up > 0 else 'below'} {w['strike']:g}, or {side}s there being bought", ratio=None, why=why)

    trades, fits = [], 'The read supports it now.'
    direction = read['direction']
    if state in ('DOWN_FAST', 'DOWN_SLOW', 'UP_FAST', 'UP_SLOW'):
        up = direction == 'UP'
        wall = walls.get('call' if up else 'put')
        testing = wall and wall['status'] == 'TESTING'
        exit_at = wall['strike']+(-edge if up else edge) if testing else hold_line(up, wall, point['average'])
        trades.append(debit(up, not testing, f"Wait for ten minutes {'above' if up else 'below'} {wall['strike']:g}." if testing else fits, exit_at,
                            'Price, option flow and hedging point the same way.' if state.endswith('FAST') else 'Price and flow agree, but hedging works against the move, so take profit early.', wall['strike'] if testing else None))
    elif state in ('RANGE', 'CALL_WALL_HELD', 'PUT_WALL_HELD'):
        for side in ('call', 'put') if state == 'RANGE' else (state.split('_')[0].lower(),):
            w = walls.get(side)
            if w and w['status'] != 'BROKEN' and w['flow'] != 'DRAINING' and edge < abs(w['distance']) <= 1.5*left:
                trades.append(credit(side, True, fits, w['text'] if w['status'] != 'AWAY' else f'Positive GEX favours price staying inside the {side} wall.'))
    if not trades or state == 'RANGE':
        for up in (True, False):
            if state != 'RANGE' and (state != 'UNCONFIRMED' or up == (inputs['flow'] == 'UP')):
                kind = 'calls' if up else 'puts'
                trades.append(debit(up, False, f"Only {'above' if up else 'below'} {high if up else low:.2f} with {kind} being bought.", point['average'] if (high-point['average'] if up else point['average']-low) > edge/2 else spot,
                                    'Flow is already there; price has to follow.' if state == 'UNCONFIRMED' else 'No side has control yet.'))
    if point.get('verdict') == 'DISAGREES':
        lean = 'bought' if futures['lean'] == 'UP' else 'sold'
        trades = [dict(t, status='WAIT', when=f"{futures['root']} futures are being {lean}, against this trade. Wait until that stops.") if t['status'] == 'FITS' else t for t in trades]
    note = ''
    if at < opening(close)+60*FIRST_ENTRY:
        note = 'Before 10:30 AM ET these are plans, not entries.'
    elif at > close-60*LAST_ENTRY:
        note = f'Less than {LAST_ENTRY} minutes to the close: no new 0DTE entries.'
    if note:
        trades = [dict(t, status='WAIT', when=note) for t in trades]
    avoid = {'UP': 'Do not short strength', 'DOWN': 'Do not buy the dip'}.get(direction if state[-4:] in ('FAST', 'SLOW') else None)
    avoid = avoid+' while this read holds.' if avoid else 'Do not chase breaks inside the range.' if state == 'RANGE' else ''
    return dict(say=speak(point, trades, note), outlook=f'Options price a move of about ±{point["move_30m"]:.2f} per 30 minutes and ±{left:.2f} from {spot:.2f} into the close.',
                paths=[path(True), path(False)], trades=trades, avoid=avoid, note=note)


# ── Saved readings and what followed ─────────────────────────────────────

def table(con):
    con.execute("""CREATE TABLE IF NOT EXISTS gex_flow_readings (
        symbol TEXT, day TEXT, slot INTEGER, version TEXT, state TEXT, counted INTEGER,
        payload TEXT NOT NULL, outcome TEXT, PRIMARY KEY(symbol, day, slot))""")


def exists(con):
    return con.execute("SELECT 1 FROM sqlite_master WHERE name='gex_flow_readings'").fetchone()


def grade(point, bars):
    """What price did in the 30 minutes after a reading; None when prices are missing."""
    end = point['at']+60*WINDOW
    path = sorted((int(t)+60, v[0]) for t, v in bars.items() if v[0] and point['at'] < int(t)+60 <= end)
    if len(path) < MIN_MINUTES or path[-1][0] < end-120 or not point.get('price') or not point.get('move_30m'):
        return None
    move, edge = path[-1][1]-point['price'], MOVE_EDGE*point['move_30m']
    return dict(move=round(move, 2), result='UP' if move > edge else 'DOWN' if move < -edge else 'FLAT',
                held=max(abs(p-point['price']) for _, p in path) <= point['move_30m'])


def record(path, symbol, state, load, now):
    """Save at most one reading per five minutes and grade earlier ones. state is a private copy."""
    at, day = int(now//60)*60, state['day']
    slot = at//SLOT*SLOT
    with closing(sqlite3.connect(path, timeout=5)) as con, con:
        table(con)
        saved = con.execute('SELECT slot,state,counted,payload,outcome FROM gex_flow_readings WHERE symbol=? AND day=? ORDER BY slot', (symbol, day)).fetchall()
        points = [json.loads(r[3]) for r in saved]
        for row, point in zip(saved, points):
            if row[4] is None and at >= point['at']+60*WINDOW:
                outcome = grade(point, state['bars'])
                if outcome:
                    con.execute('UPDATE gex_flow_readings SET outcome=? WHERE symbol=? AND day=? AND slot=?', (json.dumps(outcome), symbol, day, row[0]))
    if saved and saved[-1][0] >= slot or not state.get('last') or now-state['last'] > 120:
        return None
    base = day_base(points)
    point = sample(state, load(bool(base) and base['kind'] != 'older'), points, at)
    name = point['read']['state']
    # Readings minutes apart describe the same move: count each state once per window.
    repeat = any(r[1] == name and r[2] and at-p['at'] < 60*WINDOW for r, p in zip(saved, points))
    counted = name in NAMES and not repeat and at+60*WINDOW <= state.get('session_close_epoch', math.inf)-120
    with closing(sqlite3.connect(path, timeout=5)) as con, con:
        con.execute('INSERT OR IGNORE INTO gex_flow_readings VALUES(?,?,?,?,?,?,?,NULL)',
                    (symbol, day, slot, VERSION, name, int(counted), json.dumps(point, allow_nan=False)))
    return point


def interval(hits, n, z=1.96):
    """Wilson 95% range for a share."""
    p, d = hits/n, 1+z*z/n
    centre, half = p+z*z/(2*n), z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))
    return [round((centre-half)/d*100), round((centre+half)/d*100)]


def scorecard(rows):
    """rows: (day, state, outcome, futures verdict). A rate appears only with enough separate readings."""
    checked = [(state, verdict, json.loads(body)) for _, state, body, verdict in rows if body]
    rows = [row[:3] for row in rows]
    graded = [(day, state, json.loads(body)) for day, state, body in rows if body]
    good = lambda want, o: o['held'] if want == 'RANGE' else o['result'] == want
    out = []
    for state in NAMES:
        mine = [(day, o) for day, s, o in graded if s == state]
        want = DIRECTION.get(state)
        item = dict(state=state, name=NAMES[state], direction=want, n=len(mine), days=len({d for d, _ in mine}),
                    pending=sum(s == state and not body for _, s, body in rows),
                    up=sum(o['result'] == 'UP' for _, o in mine), down=sum(o['result'] == 'DOWN' for _, o in mine),
                    flat=sum(o['result'] == 'FLAT' for _, o in mine), held=sum(o['held'] for _, o in mine), rate=None)
        if want:
            item['hits'] = sum(good(want, o) for _, o in mine)
            # Whether futures add anything: the same read with and against them.
            for name in ('AGREES', 'DISAGREES'):
                found = [o for s, v, o in checked if s == state and v == name]
                item[name.lower()] = dict(n=len(found), hits=sum(good(want, o) for o in found))
            if item['n'] >= MIN_SAMPLE and item['days'] >= MIN_DAYS:
                # Compare with every counted reading: a rate no better than that is no edge.
                item.update(rate=round(item['hits']/item['n']*100), range=interval(item['hits'], item['n']),
                            usual=round(sum(good(want, o) for _, _, o in graded)/len(graded)*100))
        out.append(item)
    return out


@lru_cache(maxsize=8)
def session(day):
    from .market_clock import session_bounds
    return session_bounds(day)


def read(path, now, status):
    """Everything the panel shows. status: {symbol: collector status today}. No provider access."""
    today = now.astimezone(ET).date()
    bounds = session(today)
    out = dict(live=bool(bounds and bounds[0] <= now < bounds[1]), today=str(today), need=dict(sample=MIN_SAMPLE, days=MIN_DAYS), results=[])
    with closing(sqlite3.connect(path, timeout=2)) as con:
        ready = exists(con)
        for symbol in SYMBOLS:
            item = dict(symbol=symbol, status=status.get(symbol) or 'off', day=None, latest=None, series=[], score=[])
            out['results'].append(item)
            if not ready:
                continue
            last = con.execute('SELECT MAX(day) FROM gex_flow_readings WHERE symbol=?', (symbol,)).fetchone()[0]
            points = [json.loads(r[0]) for r in con.execute('SELECT payload FROM gex_flow_readings WHERE symbol=? AND day=? ORDER BY slot', (symbol, last))]
            if points:
                stamp = lambda epoch: datetime.fromtimestamp(epoch, ET).strftime('%Y-%m-%dT%H:%M')
                base = day_base(points)
                start = base and base['start']
                item.update(day=last, latest={k: v for k, v in points[-1].items() if k not in ('totals', 'minutes', 'heat', 'base')},
                            walls=base and base['walls'], start=start and dict(start, time=stamp(start['at'])), oi=base and dict(kind=base['kind'], asof=base['asof']),
                            prices=[[stamp(t), v] for p in points for t, v in p['minutes']],
                            series=[dict(time=stamp(p['at']), price=p['price'], gex_oi=p['gex_oi'], gex=p['gex'], flip=p['flip'], delta=p['delta'], heat=p['heat'],
                                         state=p['read']['state'], headline=p['read']['headline'], direction=p['read']['direction']) for p in points])
            item['score'] = scorecard(con.execute("SELECT day,state,outcome,json_extract(payload,'$.verdict') FROM gex_flow_readings WHERE symbol=? AND counted=1 AND version=?", (symbol, VERSION)).fetchall())
    return out


def nearest(rows, spot, count=20):
    """{'strike|kind': open interest} for the strikes around spot."""
    strikes = sorted({number(r.get('strike')) for r in rows if number(r.get('strike'))}, key=lambda k: abs(k-spot))[:2*count+1]
    out = {}
    for r in rows:
        strike, oi, side = number(r.get('strike')), number(r.get('oi')), str(r.get('type', '')).lower()[:1]
        if strike in strikes and oi is not None and oi >= 0 and side in ('c', 'p'):
            out[f"{strike:g}|{'call' if side == 'c' else 'put'}"] = oi
    kinds = {split(k)[1] for k, v in out.items() if v}
    return out if len(kinds) == 2 else None


def night_oi(path, symbol, expiry, spot, opened):
    """Last night's open interest: this morning's pre-open capture, else the first capture of the session.

    Exchanges publish open interest once, overnight, so both hold the same figures.
    A capture from an earlier day is one report behind and is not used here.
    """
    from .market_clock import parse_market_stamp
    from .pin_references import overnight_rows
    try:
        saved = overnight_rows(path, symbol, expiry, opened)
        stamp = saved and parse_market_stamp(saved[1])
        if saved and stamp.astimezone(ET).date() == opened.date():
            oi = nearest(saved[0], spot)
            if oi:
                return dict(oi=oi, kind='overnight', asof=stamp.isoformat())
        with closing(sqlite3.connect(path, timeout=2)) as con:
            bodies = con.execute('SELECT payload FROM strike_snapshots WHERE symbol=? AND day=? AND payload IS NOT NULL ORDER BY slot LIMIT 3', (symbol, str(opened.date()))).fetchall()
        for body in (json.loads(b[0]) for b in bodies):
            oi = nearest(body.get('rows') or [], spot) if body.get('expiry') == expiry else None
            if oi:
                return dict(oi=oi, kind='session', asof=body['captured_at'])
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        pass
    return None


def inputs(path, symbol, expiry, spot, known):
    """Current implied volatility from the shared chain input; night OI only until it is fixed."""
    from ..scanners.spy_strategies import _canonical_gex_input
    data = _canonical_gex_input(symbol, expiry, spot)
    signature = data.get('signature') or {}
    rows = data.get('rows') if signature.get('iv_source') == 'observed_contract_iv' else []
    opened = datetime.now(ET).replace(hour=9, minute=30, second=0, microsecond=0)
    return dict(rows=rows or [], asof=signature.get('fetch_ts'), night=None if known else night_oi(path, symbol, expiry, spot, opened),
                futures=futures_view.load(path, symbol, datetime.now(ET)))

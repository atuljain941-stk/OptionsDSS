"""Price-led conditional scenarios; no claim of confirmed entry or calibrated POP."""
import math

def number(v):
 try:
  x=float(v);return x if math.isfinite(x) and x>0 else None
 except (TypeError,ValueError):return None

def build(item):
 levels=item.get('levels') or {};spot=number(item.get('spot'));notes=[];candidates=[]
 prior=number(levels.get('prior_day_close')) or number(item.get('prior_close'))
 low=number(levels.get('prior_day_low'));high=number(levels.get('prior_day_high'))
 valid=not levels.get("prior_session_stale",False) and low is not None and high is not None and low<=high and (prior is None or low<=prior<=high)
 if not valid:notes.append('Prior-session OHLC missing/stale/inconsistent; those levels excluded')
 for key,label in [('prior_day_low','PDL'),('prior_day_high','PDH'),('prior_day_close','PDC'),('prior_week_low','PWL'),('prior_week_high','PWH'),('overnight_low','PML'),('overnight_high','PMH'),('put_support','near put OI'),('call_resistance','near call OI'),('ema13','EMA13'),('ema50','EMA50')]:
  value=number(levels.get(key))
  if key.startswith('prior_day') and not valid:continue
  if value is not None:candidates.append(dict(price=value,label=label))
 # Range pairs must be coherent, even when manually edited.
 for prefix in ('prior_week','overnight'):
  lo=number(levels.get(prefix+'_low'));hi=number(levels.get(prefix+'_high'))
  if lo and hi and lo>hi:
   labels=('PWL','PWH') if prefix=='prior_week' else ('PML','PMH')
   candidates=[x for x in candidates if x['label'] not in labels];notes.append(prefix+' range inverted; excluded')
 unique={}
 for c in candidates:
  key=round(c['price'],4)
  if key in unique:unique[key]['label']+='/'+c['label']
  else:unique[key]=dict(c)
 candidates=sorted(unique.values(),key=lambda x:x['price'])
 supports=sorted([c for c in candidates if spot and c['price']<spot],key=lambda x:-x['price'])
 resistance=[c for c in candidates if spot and c['price']>spot]
 # Trigger at validated prior/premarket boundary, otherwise nearest valid level.
 def trigger(side):
  keys=('prior_day_high','overnight_high') if side==1 else ('prior_day_low','overnight_low')
  values=[number(levels.get(k)) for k in keys if (valid or not k.startswith('prior_day'))]
  values=[v for v in values if v and any(abs(c['price']-v)<.00001 for c in candidates)]
  if values:return max(values) if side==1 else min(values)
  near=resistance if side==1 else supports
  return near[0]['price'] if near else None
 bull=trigger(1);bear=trigger(-1)
 def scenario(level,side):
  if level is None:return None
  targets=[c for c in candidates if side*(c['price']-level)>0]
  targets.sort(key=lambda x:side*x['price'])
  return dict(trigger=level,targets=targets[:2],invalidation=level,
              condition='5m close then successful retest '+('above' if side==1 else 'below'),
              invalidation_rule='Return '+('below' if side==1 else 'above')+' the reclaimed level; no entry if retest fails')
 context='Reference unavailable'
 if spot:
  context=('Above prior high: bullish price context' if valid and spot>high else 'Below prior low: bearish price context' if valid and spot<low else 'Inside prior range: breakout or rejection watch' if valid else 'Two-sided level watch')
 for side,key in [('put','largest_put_oi_strike'),('call','largest_call_oi_strike')]:
  value=number(levels.get(key))
  if spot and value and abs(value/spot-1)>.05:notes.append(f'Largest {side} OI {value:.2f} is distant; not an immediate S/R trigger')
 if not levels.get('overnight_high') or not levels.get('overnight_low'):notes.append('Premarket range unavailable; do not infer it from daily candles')
 return dict(context=context,reference=spot,supports=supports[:3],resistance=resistance[:3],bull=scenario(bull,1),bear=scenario(bear,-1),notes=notes,confirmed_entry=False)

def telegram(payload):
 lines=[f"Premarket plan | {payload['date']} | conditional, not an entry alert"]
 if payload.get('sector_brief'):
  from .ema_market_context import brief_lines
  lines.extend(brief_lines(payload['sector_brief']))
 for item in payload.get('instruments') or []:
  p=build(item);f=lambda x:'N/A' if x is None else f'{x:.2f}'
  lines.append(f"\n{item.get('ticker')} ref {f(p['reference'])} [{item.get('spot_time') or item.get('spot_source') or 'as-of unverified'}] | {p['context']}")
  def levels(items):return ', '.join(f"{x['price']:.2f} {x['label']}" for x in items) or 'unavailable'
  lines.append('S: '+levels(p['supports'])+' | R: '+levels(p['resistance']))
  for name,key in [('UP','bull'),('DOWN','bear')]:
   scenario=p[key]
   if not scenario:lines.append(name+': no validated trigger');continue
   targets=' / '.join(f(x['price']) for x in scenario['targets']) or 'no validated next target'
   lines.append(f"{name}: {scenario['condition']} {f(scenario['trigger'])} → {targets}; invalid back {'below' if key=='bull' else 'above'} {f(scenario['invalidation'])}")
  move=number(item.get('implied_move_pct'));lo=number(item.get('lower_band'));hi=number(item.get('upper_band'))
  if move and lo and hi:lines.append(f"Straddle indication ±{move:.2f}% ({lo:.2f}–{hi:.2f}); expiry {item.get('expiry') or 'unverified'}; quotes {item.get('option_snapshot_time') or 'time unverified'}; not a guaranteed session range")
  else:lines.append('Expected range unavailable; do not substitute zero')
  positioning=item.get('positioning_assessment') or {}
  lines.append('Flow: '+str(positioning.get('bias') or 'unqualified')+' ('+str(positioning.get('confidence') or 'coverage unverified')+'); opening confirmation still required')
  if p['notes']:lines.append('Data: '+'; '.join(p['notes']))
 return '\n'.join(lines)

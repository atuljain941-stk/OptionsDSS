"""Freeze captured OI before first-session cutoff; score completed cash sessions."""
import math
from datetime import date,datetime,time,timedelta
from zoneinfo import ZoneInfo
import pandas as pd
from ..market_clock import parse_market_stamp,sqlite_epoch
ET=ZoneInfo('America/New_York')
VERSION='monday-walls-v1'

def finite(v):
 try:return v is not None and math.isfinite(float(v))
 except (ValueError,TypeError):return False

def snapshots(con,symbol,start,end,legacy=False,cut=None,max_age=96):
 """Raw observations ONLY. Daily-latest views may have overwritten Monday morning."""
 rows=[]
 for table in ('weekly_option_history','options'):
  columns={r[1] for r in con.execute(f'PRAGMA table_info({table})')}
  if not {'symbol','expiration','strike','type','oi','fetch_ts'}.issubset(columns):continue
  names=['expiration','strike','type','oi','fetch_ts']
  source='data_source' if 'data_source' in columns else "'archive_unspecified'" if table=='weekly_option_history' else "'legacy'"
  where="symbol=? AND expiration>=? AND expiration<=? AND length(fetch_ts)>=16"
  args=[symbol,start,end]
  if not legacy:where+=f" AND {source} IN ('tastytrade','tastytrade_adapter','archive_unspecified')"
  if cut is not None:
   epoch=sqlite_epoch()
   where+=f" AND {epoch}<=julianday(?) AND {epoch}>=julianday(?)"
   args.extend([cut.isoformat(),(cut-timedelta(hours=max_age)).isoformat()])
   latest=con.execute(f"SELECT expiration,fetch_ts FROM {table} WHERE {where} ORDER BY expiration DESC,{epoch} DESC LIMIT 1",args).fetchone()
   if not latest:continue
   where="symbol=? AND expiration=? AND fetch_ts=?";args=[symbol,*latest]
  sql=f"SELECT {','.join(names)},{source},rowid FROM {table} WHERE {where}"
  for exp,strike,kind,oi,stamp,src,rid in con.execute(sql,args):
   if src not in ('tastytrade','tastytrade_adapter','archive_unspecified') and not legacy:continue
   if not stamp or len(str(stamp))<16:continue  # date-only rows cannot prove pre-cutoff availability
   try:captured=parse_market_stamp(stamp)
   except (ValueError,TypeError):continue
   if not finite(strike) or float(strike)<=0 or not finite(oi) or float(oi)<0:continue
   kind=str(kind).lower();kind='put' if kind.startswith('p') else 'call' if kind.startswith('c') else None
   if kind:rows.append(dict(expiry=exp,strike=float(strike),kind=kind,oi=float(oi),captured=captured,source=src,id=rid))
 return rows

def score_week(con,symbol,monday,schedule,observations,now,cutoff='09:25',max_age=96):
 sessions=schedule.loc[str(monday):str(monday+timedelta(days=6))]
 out=dict(symbol=symbol,week=str(monday),status='Excluded',reason=None,engine_version=VERSION)
 if sessions.empty:return dict(out,reason='No exchange sessions')
 first=sessions.index[0].date();cut=datetime.combine(first,time.fromisoformat(cutoff),ET)
 out.update(cutoff=cut.isoformat(),first_session=str(first))
 if cut>=now:return dict(out,status='Pending',reason='Cutoff is in the future')
 eligible=[r for r in observations if first.isoformat()<=r['expiry']<=(monday+timedelta(days=6)).isoformat() and r['captured']<=cut and 0<=(cut-r['captured']).total_seconds()<=max_age*3600]
 if not eligible:return dict(out,reason='No timestamped pre-cutoff snapshot within freshness limit')
 # Latest same-week expiry, then ONE coherent capture/source; never mix strikes across times.
 expiry=max(r['expiry'] for r in eligible);eligible=[r for r in eligible if r['expiry']==expiry]
 capture=max(r['captured'] for r in eligible);eligible=[r for r in eligible if r['captured']==capture]
 priority={'tastytrade':0,'tastytrade_adapter':1,'archive_unspecified':2}
 source=min({r['source'] for r in eligible},key=lambda x:(priority.get(x,3),str(x)))
 eligible=[r for r in eligible if r['source']==source]
 contracts={}
 for r in sorted(eligible,key=lambda x:x['id']):contracts[(r['kind'],r['strike'])]=r
 rows=list(contracts.values())
 out['oi_evidence']=[dict(type=r['kind'],strike=r['strike'],oi=r['oi']) for r in rows]
 out['chain_coverage']='Captured contracts only; completeness against listed chain is unverified'
 out.update(expiry=expiry,snapshot_time=capture.isoformat(),snapshot_age_hours=round((cut-capture).total_seconds()/3600,2),source=source,contract_count=len(rows))
 walls={}
 for side in ('put','call'):
  candidates=[r for r in rows if r['kind']==side and r['oi']>0]
  if not candidates:return dict(out,reason='Missing positive OI on one side')
  peak=max(r['oi'] for r in candidates);leaders=[r for r in candidates if r['oi']==peak]
  if len(leaders)!=1:return dict(out,reason='Tied maximum-OI wall; ambiguous level')
  walls[side]=leaders[0]['strike'];out[side+'_oi']=peak
  out[side+'_concentration']=peak/sum(r['oi'] for r in candidates)
 out.update(put_wall=walls['put'],call_wall=walls['call'])
 prior=schedule.loc[schedule.market_close<cut].tail(1)
 if prior.empty:return dict(out,reason='Missing prior session calendar')
 reference_date=str(prior.index[-1].date())
 try:
  prior_price=con.execute('SELECT close FROM price_cache WHERE symbol=? AND date=?',(symbol,reference_date)).fetchone()
  prices={str(r[0])[:10]:r[1:] for r in con.execute('SELECT date,open,high,low,close FROM price_cache WHERE symbol=? AND date>=? AND date<=?',(symbol,str(first),expiry))}
 except Exception:return dict(out,reason='Missing OHLC price history')
 if not prior_price or not finite(prior_price[0]) or prior_price[0]<=0:return dict(out,reason='Missing pre-cutoff reference close')
 reference=float(prior_price[0]);out.update(reference=reference,reference_date=reference_date)
 if not walls['put']<reference<walls['call']:return dict(out,reason='Maximum-OI walls do not bracket reference price')
 needed=sessions.loc[sessions.index<=pd.Timestamp(expiry)]
 if needed.empty or needed.market_close.iloc[-1]>now:return dict(out,status='Pending',reason='Expiry session has not completed')
 bars=[]
 for stamp in needed.index:
  day=str(stamp.date());bar=prices.get(day)
  if bar is None or not all(finite(x) and float(x)>0 for x in bar):return dict(out,reason='Missing/invalid session OHLC')
  o,h,l,c=map(float,bar)
  if not l<=min(o,c)<=max(o,c)<=h:return dict(out,reason='Inconsistent OHLC')
  bars.append((day,o,h,l,c))
 lo=min(b[3] for b in bars);hi=max(b[2] for b in bars);close=bars[-1][4];p=walls['put'];c=walls['call']
 out.update(status='Evaluated',reason=None,expiry_session=bars[-1][0],expiry_close=close,
  put_distance_pct=(reference-p)/reference*100,call_distance_pct=(c-reference)/reference*100,
  put_touched=lo<=p,call_touched=hi>=c,put_held=lo>=p,call_held=hi<=c,
  put_close_held=close>=p,call_close_held=close<=c,range_held=lo>=p and hi<=c,close_inside=p<=close<=c,
  put_breach_pct=max(0,(p-lo)/p*100),call_breach_pct=max(0,(hi-c)/c*100),
  put_reclaimed=lo<p and close>=p,call_reclaimed=hi>c and close<=c,
  put_first_breach=next((b[0] for b in bars if b[3]<p),None),call_first_breach=next((b[0] for b in bars if b[2]>c),None),
  evidence_bars=[dict(date=b[0],open=b[1],high=b[2],low=b[3],close=b[4]) for b in bars])
 half=(c-p)/2
 out['centered_control_close_inside']=reference-half<=close<=reference+half
 return out

def summary(rows):
 """Week-clustered descriptive evidence; never a calibrated trade probability."""
 evaluated=[r for r in rows if r['status']=='Evaluated'];weeks={r['week'] for r in evaluated}
 result=dict(total=len(rows),evaluated=len(evaluated),excluded=sum(r['status']=='Excluded' for r in rows),pending=sum(r['status']=='Pending' for r in rows),independent_weeks=len(weeks),trusted_for_trading=False,
  trust='Insufficient evidence',note='Price-level reliability only. OI is reported positioning, not measured dealer intent. No option premiums, fills, costs or trade profitability are tested. Daily OHLC cannot order intraday touches or measure post-touch bounces. Control is equal-width centered on the pre-cutoff close, not distance/volatility matched.')
 metrics=('put_held','call_held','put_close_held','call_close_held','range_held','close_inside','centered_control_close_inside')
 def aggregate(items):
  return {k:sum(bool(r[k]) for r in items)/len(items) if items else None for k in metrics}
 result['rates']=aggregate(evaluated)
 result['touches']={side:dict(n=sum(r[side+'_touched'] for r in evaluated),held=sum(r[side+'_touched'] and r[side+'_held'] for r in evaluated)) for side in ('put','call')}
 result['by_symbol']={s:dict(n=len(a:=[r for r in evaluated if r['symbol']==s]),**aggregate(a)) for s in sorted({r['symbol'] for r in evaluated})}
 ordered=sorted(weeks);split=max(1,len(ordered)*2//3);holdout=[r for r in evaluated if r['week'] in ordered[split:]]
 result['holdout']=dict(weeks=len(ordered[split:]),**aggregate(holdout))
 # Bootstrap whole weeks (all correlated symbols stay together), deterministic.
 if len(weeks)>=2:
  import numpy as np
  means=np.array([sum(r['close_inside'] for r in evaluated if r['week']==w)/sum(r['week']==w for r in evaluated) for w in ordered])
  boot=np.random.default_rng(42).choice(means,(2000,len(means)),replace=True).mean(axis=1)
  result['weekly_close_inside_rate']=float(means.mean());result['weekly_interval_95']=[float(x) for x in np.quantile(boot,[.025,.975])]
  if len(weeks)>=30 and len(ordered[split:])>=10:
   result['trust']='Historical support only — not trade validated' if result['weekly_interval_95'][0]>=.75 and result['holdout']['close_inside']>=.75 else 'Weak or inconsistent historical containment'
 result['sources']={source:sum(r.get('source')==source for r in evaluated) for source in sorted({r.get('source','unknown') for r in evaluated})}
 if any(r.get('source')=='archive_unspecified' for r in evaluated):result['trust']='Unverified archive provenance — descriptive only'
 result['reasons']={reason:sum(r.get('reason')==reason for r in rows) for reason in sorted({r['reason'] for r in rows if r.get('reason')})}
 return result

def run(con,settings,now):
 start=date.fromisoformat(settings['start']);end=date.fromisoformat(settings['end'])
 if start>end or (end-start).days>731:raise ValueError('Choose an ordered range of at most two years')
 cutoff=settings.get('cutoff','09:25');t=time.fromisoformat(cutoff)
 if t<time(4) or t>time(9,30):raise ValueError('Cutoff must be between 04:00 and 09:30 ET')
 age=int(settings.get('max_age',96))
 if not 1<=age<=120:raise ValueError('Snapshot age must be 1–120 hours')
 symbols=sorted(set(str(s).strip().upper() for s in settings['symbols'] if str(s).strip()))
 if not symbols or len(symbols)>50:raise ValueError('Select 1–50 symbols')
 import pandas_market_calendars as mcal
 schedule=mcal.get_calendar('NYSE').schedule(start_date=str(start-timedelta(days=14)),end_date=str(end+timedelta(days=7)))
 monday=start-timedelta(days=start.weekday());weeks=[]
 while monday<=end:
  if monday>=start:weeks.append(monday)
  monday+=timedelta(days=7)
 if not weeks:raise ValueError('Range contains no Monday week labels; include Monday in the range')
 if len(weeks)*len(symbols)>1000:raise ValueError('Limit each saved study to 1,000 symbol/weeks; split the universe or duration')
 results=[]
 for symbol in symbols:
  for monday in weeks:
   sessions=schedule.loc[str(monday):str(monday+timedelta(days=6))]
   cut=datetime.combine(sessions.index[0].date(),t,ET) if len(sessions) else now
   obs=snapshots(con,symbol,str(monday),str(monday+timedelta(days=6)),False,cut,age)
   results.append(score_week(con,symbol,monday,schedule,obs,now,cutoff,age))
 return dict(version=VERSION,settings=settings,as_of=now.isoformat(),rows=results,summary=summary(results))

"""Forward underlying outcomes and bounded chronological ranking research.

No probability output. Option profitability requires actual entry/exit quotes.
"""
import json
import math
from datetime import datetime, timezone
from uuid import uuid4
import numpy as np
import pandas as pd
from . import store, data, calendar

PROTOCOL = 'event-clustered-purged-ranking-v1'


def outcome(entry, bars, now):
    start = pd.Timestamp(calendar.instant(entry['confirmed_at']))
    end = pd.Timestamp(calendar.instant(entry['exit_at']))
    frame = bars.loc[(bars.index>start) & (bars.index<=min(pd.Timestamp(calendar.instant(now)),end))]
    if frame.empty:
        return None
    sign = 1 if entry['direction']=='Bullish' else -1
    price, stop, r = (entry[k] for k in ('entry','invalidation','underlying_r'))
    if r <= 0:
        return None
    mfe = mae = 0.
    first = {str(n):None for n in (1,2,3)}
    ambiguous = []
    exit_time, exit_price, reason = None, None, None
    for stamp, bar in frame.iterrows():
        favorable = ((bar.High-price) if sign==1 else (price-bar.Low))/r
        adverse = ((price-bar.Low) if sign==1 else (bar.High-price))/r
        stop_hit = bool(bar.Low<=stop) if sign==1 else bool(bar.High>=stop)
        gap_stop = bool(bar.Open<=stop) if sign==1 else bool(bar.Open>=stop)
        if gap_stop:
            favorable = max(0,sign*(bar.Open-price)/r)
            adverse = max(0,-sign*(bar.Open-price)/r)
        mfe,mae = max(mfe,float(favorable)),max(mae,float(adverse))
        for n in (1,2,3):
            key = str(n)
            if first[key] is None:
                if gap_stop:
                    first[key] = False
                elif stop_hit and favorable>=n:
                    first[key] = 'Ambiguous intrabar order'
                    ambiguous.append(n)
                elif favorable>=n:
                    first[key] = calendar.iso(stamp)
                elif stop_hit:
                    first[key] = False
        if stop_hit:
            exit_time = calendar.iso(stamp)
            exit_price = float(bar.Open if gap_stop else stop)
            reason = 'gap_invalidation' if gap_stop else 'structural_invalidation'
            break
        target_hit = bool(bar.High>=entry['target']) if sign==1 else bool(bar.Low<=entry['target'])
        # Target is tracked, while the hypothetical benchmark exits at structure
        # failure or fixed horizon; avoid inventing a target fill from OHLC.
        if target_hit and sign*(entry['target']-price) <= 0:
            ambiguous.append('target_was_behind_entry')
    if exit_time is None and frame.index[-1]>=end:
        exit_time,exit_price,reason = calendar.iso(frame.index[-1]),float(frame.Close.iloc[-1]),'time_exit'
    resolved = exit_time is not None
    if resolved:
        first = {k:(False if v is None else v) for k,v in first.items()}
    net_r = sign*(exit_price-price)/r if resolved else None
    return dict(status='resolved' if resolved else 'pending',hypothetical=True,asset='underlying',
                target_before_invalidation=first,mfe_r=mfe,mae_r=mae,ambiguous=ambiguous,
                exit_at=exit_time,exit_price=exit_price,exit_reason=reason,gross_r=net_r,
                net_r=None,fees='Underlying execution/borrow costs unavailable',
                options_pnl=None, note='Completed H4 OHLC reference outcome; MFE/MAE on intrabar exit bars are bounds; no option fills or profitability inference')


def update_outcomes(now,path=None,loader=None):
    loader = loader or data.history
    with store.connect(path) as c:
        rows = [json.loads(x[0]) for x in c.execute('''SELECT l.body FROM es_lifecycle l
            LEFT JOIN es_outcomes o ON o.lifecycle_id=l.id
            WHERE json_extract(l.body,'$.confirmed_at') IS NOT NULL
            AND (o.body IS NULL OR json_extract(o.body,'$.status')='pending') LIMIT 1000''')]
    updated, errors = 0, []
    cache = {}
    for row in rows:
        try:
            if row['symbol'] not in cache:
                cache[row['symbol']] = loader(row['symbol'],'4h',now)
            result = outcome(row,cache[row['symbol']],now)
            if result:
                with store.connect(path) as c:
                    c.execute('''INSERT INTO es_outcomes VALUES(?,?,?) ON CONFLICT(lifecycle_id) DO UPDATE
                        SET captured=excluded.captured,body=excluded.body''',
                              (row['lifecycle_id'],calendar.iso(now),store.dumps(result)))
                updated += 1
        except Exception as exc:
            errors.append(row['symbol']+': '+type(exc).__name__)
    rejected_updated = 0
    with store.connect(path) as c:
        rejected = [json.loads(x[0]) for x in c.execute('''SELECT l.body FROM es_lifecycle l
            LEFT JOIN es_rejected_outcomes o ON o.lifecycle_id=l.id
            WHERE json_extract(l.body,'$.confirmed_at') IS NULL
            AND json_extract(l.body,'$.first_snapshot') IS NOT NULL
            AND (o.body IS NULL OR json_extract(o.body,'$.status')='pending') LIMIT 1000''')]
    for row in rejected:
        try:
            if row['symbol'] not in cache:
                cache[row['symbol']] = loader(row['symbol'],'4h',now)
            reference = dict(row['first_snapshot'],confirmed_at=row['first_seen_at'])
            result = outcome(reference,cache[row['symbol']],now)
            if result:
                result.update(cohort='Unconfirmed counterfactual reference; not a recommendation or fill',setup_state=row['state'])
                with store.connect(path) as c:
                    c.execute('''INSERT INTO es_rejected_outcomes VALUES(?,?,?) ON CONFLICT(lifecycle_id) DO UPDATE
                        SET captured=excluded.captured,body=excluded.body''',
                              (row['lifecycle_id'],calendar.iso(now),store.dumps(result)))
                rejected_updated += 1
        except Exception as exc:
            errors.append(row['symbol']+': '+type(exc).__name__)
    return dict(updated=updated,rejected_references_updated=rejected_updated,errors=errors[:10])


def summary(path=None):
    with store.connect(path) as c:
        counts = dict(c.execute('SELECT state,count(*) FROM es_lifecycle GROUP BY state'))
        stats = c.execute("""SELECT
            SUM(json_extract(body,'$.status')='resolved' AND COALESCE(json_array_length(body,'$.ambiguous'),0)=0) resolved,
            SUM(json_extract(body,'$.status')='pending') pending,
            SUM(COALESCE(json_array_length(body,'$.ambiguous'),0)>0) ambiguous,
            AVG(CASE WHEN json_extract(body,'$.status')='resolved' AND COALESCE(json_array_length(body,'$.ambiguous'),0)=0
                THEN json_extract(body,'$.gross_r') END) mean_r FROM es_outcomes""").fetchone()
        models = [dict(x) for x in c.execute('SELECT id,created,active,body FROM es_models ORDER BY created DESC LIMIT 10')]
        rejected_count = c.execute('SELECT count(*) FROM es_rejected_outcomes').fetchone()[0]
        trials = [dict(x) for x in c.execute('SELECT * FROM es_learning_runs ORDER BY created DESC LIMIT 10')]
    resolved = int(stats['resolved'] or 0)
    return dict(lifecycle_counts=counts,unconfirmed_counterfactuals=rejected_count,resolved=resolved,pending=int(stats['pending'] or 0),
                ambiguous=int(stats['ambiguous'] or 0),
                hypothetical_underlying_mean_gross_r=stats['mean_r'],
                realized_net_expectancy=None, options_expectancy=None, probability='Unvalidated',
                evidence='Insufficient evidence' if resolved<200 else 'Unvalidated',
                models=models,learning_runs=trials,
                limitation='Gross underlying outcomes only; no actual trade/option profitability, survivorship-controlled backtest or portfolio drawdown claim')


def active_model(path=None):
    with store.connect(path) as c:
        row = c.execute('SELECT id,body FROM es_models WHERE active=1 ORDER BY created DESC LIMIT 1').fetchone()
    return (row[0],json.loads(row[1])) if row else ('baseline-rank-v1', {'event_weight':1.,'twenty_weight':0.})


def rank(row, model):
    sign = 1 if row['direction']=='Bullish' else -1
    try:
        values = row['rs']['stock_market']
        return sign*(model['event_weight']*(values['event'] or 0)+model['twenty_weight']*(values['20'] or 0))
    except (KeyError,TypeError):
        return 0.


def learn(now,path=None,min_train=100,min_test=50):
    """Rank-only challenger promotion. No confirmation/RR/stop/size changes.

    Train selects one fixed feature-weight policy. Purged later validation
    determines promotion; a further untouched final block is sealed for future
    reporting and cannot influence promotion. Insufficient evidence is a no-op.
    Automatic reruns require a wholly new chronological cohort after the last
    learning run; repeated trial peeking at the same cohort is prohibited.
    """
    ident = uuid4().hex
    with store.connect(path) as c:
        latest = c.execute('SELECT body FROM es_learning_runs ORDER BY created DESC LIMIT 1').fetchone()
        prior = json.loads(latest[0]) if latest else {}
        watermark = prior.get('consumed_through','')
        rows = c.execute('''SELECT l.body,o.body outcome FROM es_lifecycle l JOIN es_outcomes o ON o.lifecycle_id=l.id
            WHERE json_extract(o.body,'$.status')='resolved' ORDER BY json_extract(l.body,'$.confirmed_at')''').fetchall()
    groups = {}
    seen = set()
    for raw in rows:
        row,out = json.loads(raw['body']),json.loads(raw['outcome'])
        # Only immutable entry-time features can train a ranking rule.
        row = dict(row, rs=row.get('entry_snapshot',{}).get('rs'))
        if out.get('ambiguous') or not row.get('rs') or row['confirmed_at']<=watermark:
            continue
        key = (row['symbol'],row['event_key'],row['direction'])
        if key in seen:
            continue  # repeated sources/configurations are not independent events
        seen.add(key)
        day = row['confirmed_at'][:10]
        groups.setdefault(day,[]).append((row,out))
    days = sorted(groups)
    report = dict(protocol=PROTOCOL,new_date_clusters=len(days),consumed_through=watermark,
                  probability='Unvalidated',scope='Ranking only; gross underlying reference outcomes')
    needed = min_train+2*min_test
    if len(days)<needed:
        report.update(status='Insufficient evidence',required_date_clusters=needed)
    else:
        train_days = days[:min_train]
        train_end = max(calendar.instant(x[0]['exit_at']) for d in train_days for x in groups[d])
        later = [d for d in days[min_train:] if calendar.instant(d+'T00:00:00+00:00')>train_end]
        validation_days = later[:min_test]
        validation_end = max((calendar.instant(x[0]['exit_at']) for d in validation_days for x in groups[d]),default=train_end)
        final_days = [d for d in later[min_test:] if calendar.instant(d+'T00:00:00+00:00')>validation_end][:min_test]
        if len(validation_days)<min_test or len(final_days)<min_test:
            report.update(status='Insufficient evidence',reason='Insufficient nonoverlapping dates after horizon purges')
        else:
            policies = [dict(event_weight=a,twenty_weight=1-a) for a in (0.,.25,.5,.75,1.)]
            champion_id,champion = active_model(path)
            def score(model,day):
                candidates = sorted(groups[day],key=lambda x:rank(x[0],model),reverse=True)
                top = candidates[:max(1,len(candidates)//2)]
                return float(np.mean([x[1]['gross_r'] for x in top]))
            trials = [dict(policy=p,train_mean_gross_r=float(np.mean([score(p,d) for d in train_days]))) for p in policies]
            candidate = max(trials,key=lambda x:x['train_mean_gross_r'])['policy']
            deltas = np.array([score(candidate,d)-score(champion,d) for d in validation_days])
            rng = np.random.default_rng(1729)
            # Paired moving blocks preserve same-date symbols and serial
            # dependence from overlapping holding horizons within validation.
            block = min(len(deltas), max(int(x[0].get('holding_sessions',10)) for d in validation_days for x in groups[d]))
            blocks_needed = math.ceil(len(deltas)/block)
            starts = rng.integers(0,len(deltas),size=(2000,blocks_needed))
            indices = (starts[:,:,None]+np.arange(block)[None,None,:]) % len(deltas)
            draws = indices.reshape(2000,-1)[:,:len(deltas)]
            means = deltas[draws].mean(axis=1)
            lower,upper = map(float,np.quantile(means,[.025,.975]))
            promote = lower>0
            report.update(status='Promoted ranking challenger' if promote else 'Champion retained',
                          champion=champion_id,candidate=candidate,parameter_trials=trials,
                          validation_date_clusters=len(validation_days),validation_bootstrap_block_sessions=block,validation_improvement_ci95=[lower,upper],
                          final_test_status='Sealed; not evaluated or used for selection/promotion',final_test_dates=final_days,
                          consumed_through=max(x[0]['confirmed_at'] for d in days for x in groups[d]))
            if promote:
                with store.connect(path) as c:
                    c.execute('UPDATE es_models SET active=0 WHERE active=1')
                    c.execute('INSERT INTO es_models VALUES(?,?,1,?)',(ident,calendar.iso(now),store.dumps(candidate)))
    with store.connect(path) as c:
        c.execute('INSERT INTO es_learning_runs VALUES(?,?,?,?,?)',
                  (ident,calendar.iso(now),report['status'],PROTOCOL,store.dumps(report)))
    return report

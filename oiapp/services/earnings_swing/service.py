"""Serial bounded scans, persistent leases, lifecycle/history, explicit schedules."""
import json
import threading
from datetime import datetime, timezone
from uuid import uuid4
from . import store, data, engine, instruments, research, calendar


def run(source, dry_run=True, scheduled=False, path=None, now=None, adapter=None):
    now = now or datetime.now(timezone.utc)
    cfg = engine.policy(json.loads(source.get('query_text') or '{}'))
    sid = str(source.get('id') or 'preview')
    data.migrate(path)
    # One persistent global lease bounds scans across every source and worker.
    key = 'earnings_swing:scan'
    owner = store.claim(key,datetime.now(timezone.utc),path)
    if owner is None:
        return dict(ok=False,error='Another earnings scan holds the persistent lease')
    run_id = uuid4().hex
    try:
        if scheduled:
            from ...scanners.signal_notifier import get_config, get_source
            current = get_source(int(sid))
            if not get_config().get('enabled') or not current or not current.get('enabled'):
                return dict(ok=True,skipped='Schedule disabled')
            if not calendar.is_open(now):
                return dict(ok=True,skipped='Outside regular exchange session')
        names = data.symbols(source['watchlist_id'],path)
        if not names or len(names)>cfg['max_symbols']:
            raise ValueError('Select a nonempty watchlist within configured max_symbols')
        if not dry_run:
            with store.connect(path) as c:
                c.execute('INSERT INTO es_runs VALUES(?,?,?,NULL,?,NULL)',(run_id,sid,calendar.iso(now),'running'))
        if adapter is None and cfg['live_quotes']:
            names = data.quote_refresh_order(names,path)
        if adapter is None:
            from .. import alert_source_policy, scan_prices
            if alert_source_policy.current().get('refresh_before_run'):
                # Resolve required context before evaluating any price condition.
                sectors = [data.sector_for(symbol,cfg)[0] for symbol in names]
                scan_prices.prepare([cfg['benchmark'],*names,*[s for s in sectors if s]])
        loader = adapter or data
        cache,rows,errors = {},[],[]
        live_calls = 0
        model_id, model = research.active_model(path)
        rule_key = store.identity({k:v for k,v in cfg.items() if k not in ('telegram','auto_learn','advisory_rr','risk_budget','portfolio_risk_limit')})
        def load(symbol,tf):
            key = (symbol,tf)
            if key not in cache:
                cache[key] = loader.history(symbol,tf,now)
            return cache[key]
        for symbol in names:
            store.renew(key,owner,datetime.now(timezone.utc),path)
            try:
                with store.connect(path) as c:
                    event = store.latest_event(c,symbol,now)
                sector_symbol,mapping_note = loader.sector_for(symbol,cfg)
                daily = load(symbol,'1d')
                confirmation = load(symbol,cfg['confirmation_tf'])
                market = load(cfg['benchmark'],'1d')
                sector = load(sector_symbol,'1d') if sector_symbol else None
                contracts,flow,quote_provenance = loader.option_context(symbol,cfg,now,path)
                decision_rows = [engine.evaluate(symbol,direction,event,daily,confirmation,sector,market,cfg,now,flow)
                                 for direction in ('Bullish','Bearish')]
                saved_quote_time = quote_provenance.get('underlying_quote_time')
                quote_is_fresh = bool(contracts and saved_quote_time and 0 <= (calendar.instant(now)-calendar.instant(saved_quote_time)).total_seconds() <= cfg['max_quote_age_sec'])
                if not quote_is_fresh and adapter is None and cfg['live_quotes'] and live_calls<cfg['max_live_chains'] and calendar.is_open(now) and any(x['state']=='CONFIRMED' for x in decision_rows):
                    live_calls += 1
                    try:
                        batch = data.collect_chain(symbol,cfg,path,save=not dry_run)
                    except Exception:
                        batch = None
                    if batch:
                        contracts = batch['contracts']
                        quote_provenance.update(imported_chain_source=batch['source'],underlying_price=batch['underlying_price'],underlying_quote_time=batch['underlying_quote_time'])
                        now = calendar.instant(batch['received_at'])
                    else:
                        quote_provenance['live_collection'] = 'Unavailable, delayed, or missing required quote/standard-contract metadata; check Connections and entitlements'
                for direction in ('Bullish','Bearish'):
                    row = engine.evaluate(symbol,direction,event,daily,confirmation,sector,market,cfg,now,flow)
                    event_key = store.identity(symbol,event['event_time']) if event else 'no-event'
                    row.update(event_id=event['id'] if event else 'no-event',event_key=event_key,
                               lifecycle_id=store.identity(sid,event_key,direction,rule_key),
                               source_id=sid,sector=sector_symbol,sector_mapping_note=mapping_note,
                               quote_provenance=quote_provenance,model_version=model_id)
                    # Keep originally confirmed levels and horizon, then test exits
                    # against that thesis rather than a newly moved stop or target.
                    with store.connect(path) as c:
                        saved = c.execute('SELECT body FROM es_lifecycle WHERE id=?',(row['lifecycle_id'],)).fetchone()
                    old = json.loads(saved[0]) if saved else None
                    if old and old.get('confirmed_at'):
                        for field in ('entry','target','invalidation','underlying_r','underlying_rr','trigger','trigger_level','exit_at','confirmed_at','entry_snapshot'):
                            if field in old:
                                row[field] = old[field]
                        sign = 1 if direction=='Bullish' else -1
                        current_close = float(confirmation.Close.iloc[-1]) if confirmation is not None and not confirmation.empty else None
                        if current_close is not None and sign*(current_close-old['invalidation'])<=0:
                            row['state'] = 'INVALIDATED'
                        elif event and event.get('verified') and event.get('information') != ('improving' if sign==1 else 'deteriorating'):
                            row['state'] = 'INVALIDATED'
                            row['warnings'].append('Updated earnings evidence no longer supports original thesis')
                        elif calendar.instant(now)>=calendar.instant(old['exit_at']):
                            row['state'] = 'EXPIRED'
                        else:
                            row['state'] = old['state']
                        row['current_price'] = current_close
                    valuation = dict(row)
                    spot, quote_time = quote_provenance.get('underlying_price'), quote_provenance.get('underlying_quote_time')
                    live_spot = bool(spot and quote_time and 0 <= (calendar.instant(now)-calendar.instant(quote_time)).total_seconds() <= cfg['max_quote_age_sec'])
                    if live_spot and row.get('invalidation') is not None:
                        sign = 1 if direction=='Bullish' else -1
                        valuation['entry'] = float(spot)
                        valuation['underlying_r'] = sign*(float(spot)-row['invalidation'])
                        valuation['underlying_rr'] = sign*(row['target']-float(spot))/valuation['underlying_r'] if valuation['underlying_r']>0 else None
                        row['current_entry'] = float(spot)
                        row['current_underlying_rr'] = valuation['underlying_rr']
                        if valuation['underlying_r']<=0:
                            row['warnings'].append('Current executable underlying quote violates invalidation')
                    row['instruments'] = instruments.build(valuation,contracts if live_spot else [],cfg,now)
                    available = [t for t in row['instruments'] if not t.get('benchmark_only')]
                    chosen = next((t for t in available if t['budget_contracts']>0),None)
                    if chosen:
                        row.update(planned_rr=chosen['planned_rr'],instrument_summary=f"{chosen['structure']} {chosen['expiration']} {chosen['long_strike']}/{chosen['short_strike']}",
                                   execution_status='Quoted candidate; event/portfolio review required')
                        if chosen['planned_rr'] is None or chosen['planned_rr']<cfg['advisory_rr']:
                            row['warnings'].append('Option planned-exit R/R below advisory threshold; candidate retained')
                    else:
                        row['warnings'].append('No fresh standard option within liquidity, DTE and risk budget; signal retained')
                    if event and event.get('next_earnings') and calendar.instant(event['next_earnings'])<=calendar.instant(row.get('exit_at') or now):
                        row['warnings'].append('Another earnings announcement overlaps intended holding period')
                    row['iv_surface'] = instruments.surface(contracts,now,cfg['max_quote_age_sec'])
                    row['ranking_score'] = research.rank(row,model)
                    row['ranking_label'] = 'Heuristic ranking; never POP or a probability'
                    row['portfolio'] = portfolio(row,cfg,path)
                    sign = 1 if direction=='Bullish' else -1
                    row['entry_eligible'] = bool(chosen and row['state']=='CONFIRMED' and not row['blockers']
                        and live_spot and sign*(float(spot)-row.get('trigger_level',float(spot)))>0
                        and row['portfolio']['within_limits'])
                    if not row['entry_eligible'] and chosen:
                        row['execution_status'] = 'Entry requirements incomplete; confirmed signal remains visible'
                    if not row['portfolio']['within_limits']:
                        row['execution_status'] = 'Portfolio limit/reconciliation blocks entry; signal retained'
                    if not dry_run:
                        # Explicitly enabled scheduled sources only can deliver.
                        notify = bool(scheduled and cfg['telegram'])
                        if notify:
                            from ...scanners.signal_notifier import get_config,get_source
                            enabled = get_source(int(sid))
                            notify = bool(get_config().get('enabled') and enabled and enabled.get('enabled'))
                        row = store.record(run_id,sid,row,now,path,notify=notify)
                    else:
                        row['message'] = store.message(row)
                    rows.append(row)
            except Exception as exc:
                errors.append(dict(symbol=symbol,type=type(exc).__name__,error=str(exc)[:200]))
                # Every eligible watchlist member gets a durable failure record.
                if not dry_run:
                    for direction in ('Bullish','Bearish'):
                        failure = dict(symbol=symbol,direction=direction,state='WATCHING',event_id='data-failure',
                                       lifecycle_id=store.identity(sid,symbol,direction,'data-failure'),warnings=[],
                                       blockers=['Data failure: '+type(exc).__name__],execution_status='Data unavailable')
                        notify_failure = False
                        if scheduled and cfg['telegram']:
                            from ...scanners.signal_notifier import get_source,get_config
                            current = get_source(int(sid))
                            notify_failure = bool(current and current.get('enabled') and get_config().get('enabled'))
                        store.record(run_id,sid,failure,now,path,notify=notify_failure)
        rows.sort(key=lambda x:x['ranking_score'],reverse=True)
        result = dict(ok=not errors,run_id=run_id,scanned=len(names),rows=rows,errors=errors,
                      candidates=sum(x['state']=='CONFIRMED' for x in rows),sent=0,
                      queued=sum(bool(x.get('notification_queued')) for x in rows),dry_run=dry_run,
                      note='Confirmation is a setup state, never an actual order/fill; R/R is advisory')
        if errors:
            result['error'] = f'{len(errors)} symbol(s) could not be fully evaluated; see saved errors'
        if not dry_run:
            with store.connect(path) as c:
                c.execute('UPDATE es_runs SET finished=?,status=?,body=? WHERE id=?',
                          (calendar.iso(datetime.now(timezone.utc)),'partial' if errors else 'complete',store.dumps(result),run_id))
        return result
    except Exception as exc:
        if not dry_run:
            with store.connect(path) as c:
                c.execute('UPDATE es_runs SET finished=?,status=?,body=? WHERE id=?',
                          (calendar.iso(datetime.now(timezone.utc)),'failed',store.dumps({'error':str(exc)[:200]}),run_id))
        raise
    finally:
        store.release(key,owner,path)


def portfolio(row,cfg,path=None):
    with store.connect(path) as c:
        positions = [json.loads(x[0]) for x in c.execute("SELECT body FROM es_positions WHERE kind='actual'")]
    opened = [x for x in positions if x.get('status')=='open']
    known = all(isinstance(x.get('max_loss'),(int,float)) and x['max_loss']>=0 for x in opened)
    total = sum(x.get('max_loss',0) for x in opened) if known else None
    sector = sum(x.get('sector')==row.get('sector') for x in opened)
    symbol = sum(x.get('symbol')==row['symbol'] for x in opened)
    catalyst = sum(x.get('catalyst_date')==row.get('levels',{}).get('reaction_session') for x in opened)
    within = known and total+cfg['risk_budget']<=cfg['portfolio_risk_limit'] and sector<cfg['max_sector_positions'] and symbol<cfg['max_symbol_positions'] and catalyst<cfg['max_catalyst_positions']
    return dict(known_max_loss=total,within_limits=bool(within),sector_positions=sector,symbol_positions=symbol,
                note='User-confirmed positions only; external holdings and dynamic correlations require reconciliation; all positions share aggregate risk budget')


_JOB_LOCK = threading.Lock()


def start_job(action, source=None, path=None):
    """Dedicated single worker, bounded queue (zero pending jobs)."""
    data.migrate(path)
    now = datetime.now(timezone.utc)
    key = 'earnings_swing:maintenance' if action in ('outcomes','learn','maintenance') else 'earnings_swing:manual'
    owner = store.claim(key,now,path,seconds=3600)
    if owner is None or not _JOB_LOCK.acquire(blocking=False):
        if owner:
            store.release(key,owner,path)
        raise RuntimeError('An earnings background job is already running')
    ident = uuid4().hex
    with store.connect(path) as c:
        c.execute('INSERT INTO es_runs VALUES(?,?,?,NULL,?,NULL)',(ident,action,calendar.iso(now),'queued'))
    def work():
        try:
            if action=='preview':
                result = run(source,True,False,path)
            elif action=='outcomes':
                result = research.update_outcomes(datetime.now(timezone.utc),path)
            elif action=='learn':
                result = research.learn(datetime.now(timezone.utc),path)
            elif action=='maintenance':
                result = dict(outcomes=research.update_outcomes(datetime.now(timezone.utc),path),
                              learning=research.learn(datetime.now(timezone.utc),path))
            else:
                raise ValueError('Unknown action')
            with store.connect(path) as c:
                c.execute('UPDATE es_runs SET finished=?,status=?,body=? WHERE id=?',
                          (calendar.iso(datetime.now(timezone.utc)),'complete',store.dumps(result),ident))
        except Exception as exc:
            with store.connect(path) as c:
                c.execute('UPDATE es_runs SET finished=?,status=?,body=? WHERE id=?',
                          (calendar.iso(datetime.now(timezone.utc)),'failed',store.dumps({'error':str(exc)[:200]}),ident))
        finally:
            _JOB_LOCK.release()
            store.release(key,owner,path)
    threading.Thread(target=work,name='earnings-'+action,daemon=True).start()
    return ident


def maybe_maintenance(sources):
    now = datetime.now(timezone.utc)
    local = now.astimezone(calendar.ET)
    # Off-hours, once per ET date, only for an explicitly enabled source.
    if local.hour < 18 or not any(s.get('enabled') and s.get('kind')=='earnings_swing'
        and engine.policy(json.loads(s.get('query_text') or '{}'))['auto_learn'] for s in sources):
        return
    with store.connect() as c:
        row = c.execute("SELECT started FROM es_runs WHERE source_id='maintenance' ORDER BY started DESC LIMIT 1").fetchone()
    if row and calendar.instant(row[0]).astimezone(calendar.ET).date()==local.date():
        return
    try:
        start_job('maintenance')
    except RuntimeError:
        pass


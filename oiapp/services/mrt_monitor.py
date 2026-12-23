"""MRT Live: opt-in, persistent and bounded stretch -> price reversal monitor."""
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import datetime
import json
import math
import re
import sqlite3
from time import monotonic
import pandas as pd

from ..config import DB_PATH, _SQLITE_CONNECT
from . import alert_outbox, job_registry
from . import mrt_monitor_engine as engine, mrt_monitor_data as data

KEY = "mrt_live"
DEFAULT = dict(enabled=False, telegram=False, early=False, retest_alert=False,
               symbols=[dict(symbol=s, enabled=True, calendar="NYSE") for s in ("SPY", "QQQ", "IWM")],
               timeframes=["1h"], mapping=dict(engine.MAPPING), diff=20., use_price=False,
               use_gap=False, unit="atr", price_min=1.5, gap_min=1., stretch_mode="both",
               expiry_bars=8, interval=30, revision=0, stock_session="extended", show_developing=True)
_cursor = 0


@contextmanager
def db():
    with closing(sqlite3.connect(DB_PATH, timeout=5)) as c:
        with c:
            yield c


def install():
    alert_outbox._ensure_table()
    job_registry._ensure_table()
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS mrt_live_config(id INTEGER PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS mrt_live_readings(symbol TEXT,tf TEXT,body TEXT NOT NULL,
          PRIMARY KEY(symbol,tf));
        CREATE TABLE IF NOT EXISTS mrt_live_setups(id INTEGER PRIMARY KEY AUTOINCREMENT,
          symbol TEXT,tf TEXT,created TEXT,state TEXT,body TEXT NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS mrt_live_identity ON mrt_live_setups(symbol,tf,created);
        CREATE INDEX IF NOT EXISTS mrt_live_active ON mrt_live_setups(symbol,tf,state);
        CREATE TABLE IF NOT EXISTS mrt_live_events(id INTEGER PRIMARY KEY AUTOINCREMENT,
          setup INTEGER,event TEXT,bar TEXT,body TEXT NOT NULL,outbox INTEGER,
          UNIQUE(setup,event,bar));
        CREATE TABLE IF NOT EXISTS mrt_live_health(symbol TEXT,tf TEXT,body TEXT NOT NULL,
          PRIMARY KEY(symbol,tf));
        """)
    if job_registry._get_state_row(KEY) is None:
        job_registry.set_enabled(KEY, False)
    job_registry.register_job(KEY, "MRT Live", "Overstretch and lower-timeframe price reversals",
                              "interval", {"interval_min": .25}, group="Scanners",
                              run_now_fn=tick, editable=False)
    from .unified_scheduler import register
    register(KEY, tick, 15)


def settings(c):
    row = c.execute("SELECT body FROM mrt_live_config WHERE id=1").fetchone()
    return {**deepcopy(DEFAULT), **json.loads(row[0])} if row else deepcopy(DEFAULT)


def normalize(value):
    s = str(value).strip().upper()
    root = s.removesuffix("=F").removesuffix("1!").removesuffix("!").lstrip("/")
    if root in data.ROOTS:
        return "/"+root
    if not re.fullmatch(r"/?[A-Z][A-Z0-9.\-]{0,19}", s):
        raise ValueError("Unsupported symbol format")
    return s


def validate(body):
    if not isinstance(body, dict):
        raise ValueError("Expected monitoring settings")
    cfg = {k: deepcopy(body.get(k, v)) for k, v in DEFAULT.items()}
    for key in ("enabled", "telegram", "early", "retest_alert", "use_price", "use_gap", "show_developing"):
        if type(cfg[key]) is not bool:
            raise ValueError("Invalid switch: "+key)
    if not isinstance(cfg["symbols"], list) or not 1 <= len(cfg["symbols"]) <= 100:
        raise ValueError("Choose 1–100 symbols; only enabled symbols are monitored")
    symbols = []
    for item in cfg["symbols"]:
        if not isinstance(item, dict) or type(item.get("enabled", True)) is not bool:
            raise ValueError("Invalid symbol setting")
        symbol = normalize(item.get("symbol", ""))
        calendar = item.get("calendar") or data.ROOTS.get(symbol.lstrip("/"), "NYSE")
        if not isinstance(calendar, str) or not 1 <= len(calendar) <= 80:
            raise ValueError("Invalid exchange calendar")
        if symbol.startswith("/") and calendar == "NYSE":
            raise ValueError("Choose a futures exchange calendar for "+symbol)
        symbols.append(dict(symbol=symbol, calendar=calendar, enabled=item.get("enabled", True)))
    if len({s["symbol"] for s in symbols}) != len(symbols):
        raise ValueError("Remove duplicate symbols")
    cfg["symbols"] = symbols
    tfs = cfg["timeframes"]
    if not isinstance(tfs, list) or not tfs or len(tfs) != len(set(tfs)) or any(t not in engine.MAPPING for t in tfs):
        raise ValueError("Choose valid setup timeframes")
    if not isinstance(cfg["mapping"], dict):
        raise ValueError("Invalid entry timeframe mapping")
    cfg["mapping"] = {t: cfg["mapping"].get(t, e) for t, e in engine.MAPPING.items()}
    for tf, entry in cfg["mapping"].items():
        if entry not in engine.MINUTES or engine.MINUTES[entry] >= engine.MINUTES[tf]:
            raise ValueError("Entry timeframe must be lower than "+tf)
    for key in ("diff", "price_min", "gap_min"):
        cfg[key] = float(cfg[key])
        if not math.isfinite(cfg[key]) or not 0 < cfg[key] <= 100:
            raise ValueError("Invalid stretch threshold")
    for key, lo, hi in (("expiry_bars", 1, 100), ("interval", 15, 900), ("revision", 0, 10**12)):
        if isinstance(cfg[key], bool) or int(cfg[key]) != float(cfg[key]) or not lo <= int(cfg[key]) <= hi:
            raise ValueError("Invalid "+key)
        cfg[key] = int(cfg[key])
    if cfg["unit"] not in ("atr", "pct") or cfg["stretch_mode"] not in ("both", "either"):
        raise ValueError("Invalid EMA stretch settings")
    if cfg["stock_session"] not in ("regular", "extended"):
        raise ValueError("Choose regular or extended stock hours")
    return cfg


def save(body):
    cfg = validate(body)
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        old = settings(c)
        if old["revision"] != cfg["revision"]:
            raise ValueError("Settings changed elsewhere. Reload before saving.")
        cfg["revision"] += 1
        # Changes to detection rules retire old candidates. Switch-only changes
        # preserve them; quiet transitions are still recorded while alerts are off.
        rules = ("symbols", "timeframes", "mapping", "diff", "use_price", "use_gap", "unit",
                 "price_min", "gap_min", "stretch_mode", "expiry_bars", "stock_session")
        if any(old[k] != cfg[k] for k in rules):
            for ident, body in c.execute("SELECT id,body FROM mrt_live_setups WHERE state NOT IN ('ENTRY TRIGGER','EXPIRED','INVALIDATED')").fetchall():
                p = json.loads(body)
                p.update(state="EXPIRED", reason="Monitoring rules changed")
                c.execute("UPDATE mrt_live_setups SET state=?,body=? WHERE id=?", (p["state"], json.dumps(p), ident))
            for s, tf, reading in c.execute("SELECT symbol,tf,body FROM mrt_live_readings").fetchall():
                reading = json.loads(reading)
                reading["sign"] = 0
                c.execute("UPDATE mrt_live_readings SET body=? WHERE symbol=? AND tf=?", (json.dumps(reading), s, tf))
        c.execute("INSERT OR REPLACE INTO mrt_live_config VALUES(1,?)", (json.dumps(cfg),))
        c.execute("UPDATE alert_outbox SET status='failed',error='MRT settings changed before delivery' WHERE source=? AND status='pending'", (KEY,))
        c.execute("""INSERT INTO scheduled_jobs_state(job_key,enabled) VALUES(?,?)
            ON CONFLICT(job_key) DO UPDATE SET enabled=excluded.enabled""", (KEY, int(cfg["enabled"])))
    return cfg


def watchlists():
    with db() as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='watchlists'").fetchone():
            return []
        lists = c.execute("SELECT id,name FROM watchlists ORDER BY name").fetchall()
        return [dict(id=i, name=n) for i, n in lists]


def import_watchlist(ident):
    with db() as c:
        rows = c.execute("SELECT DISTINCT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol", (int(ident),)).fetchall()
    if not rows or len(rows) > 100:
        raise ValueError("Select a nonempty watchlist of at most 100 symbols")
    names = list(dict.fromkeys(normalize(r[0]) for r in rows))
    return [dict(symbol=s, enabled=True, calendar=data.ROOTS.get(s.lstrip("/"), "NYSE")) for s in names]


def notice(p, event):
    side = "BULLISH" if p["sign"] > 0 else "BEARISH"
    label = event["event"]
    action = {"WATCHING": "Waiting for lower-timeframe reversal",
              "REVERSAL CONFIRMED": "Structure broken; watch the pullback",
              "RETEST HOLDING": "Higher low held" if p["sign"] > 0 else "Lower high held",
              "ENTRY TRIGGER": "Pullback swing broken on a completed candle"}.get(label, label)
    level = f' | Level: {event["level"]:g}' if event.get("level") is not None else ""
    return (f'MRT {label} | {p["symbol"]} | {side}\n'
            f'Setup: {p["tf"]} | Reversal: {p["entry_tf"]} | RSIDiff90 at detection: {p["original_diff"]:.2f}\n'
            f'{action}\nPrice: {event["price"]:g}{level}\n'
            f'{p["contract"]} | {datetime.fromisoformat(event["bar"]).astimezone(data.ET).isoformat()}')


def record(c, ident, p, event, cfg, now):
    fresh = 0 <= now.timestamp()-datetime.fromisoformat(event["bar"]).timestamp() <= 120
    payload = dict(event, symbol=p["symbol"], sign=p["sign"], tf=p["tf"], entry_tf=p["entry_tf"],
                   original_diff=p["original_diff"], contract=p["contract"], recovered=not fresh,
                   message=notice(p, event), observed=now.isoformat())
    cur = c.execute("INSERT OR IGNORE INTO mrt_live_events(setup,event,bar,body) VALUES(?,?,?,?)",
                    (ident, event["event"], event["bar"], json.dumps(payload)))
    wanted = event["event"] in ("REVERSAL CONFIRMED", "ENTRY TRIGGER") or (event["event"] == "WATCHING" and cfg["early"]) or (event["event"] == "RETEST HOLDING" and cfg["retest_alert"])
    if cur.rowcount and fresh and wanted and cfg["telegram"] and cfg["enabled"]:
        oid = alert_outbox.enqueue_in_transaction(c, payload["message"], KEY,
                 dict(expires=datetime.fromisoformat(event["bar"]).timestamp()+120,
                      revision=cfg["revision"], setup=ident, event=event["event"], stock_session=cfg["stock_session"]))
        c.execute("UPDATE mrt_live_events SET outbox=? WHERE id=?", (oid, cur.lastrowid))


def delivery_allowed(payload):
    with db() as c:
        cfg = settings(c)
        row = c.execute("SELECT state FROM mrt_live_setups WHERE id=?", (payload["setup"],)).fetchone()
    return (cfg["enabled"] and cfg["telegram"] and cfg["revision"] == payload["revision"]
            and payload.get("stock_session") == cfg["stock_session"]
            and job_registry.is_enabled(KEY) and row and row[0] not in ("EXPIRED", "INVALIDATED")
            and datetime.now().timestamp() < payload["expires"])


def pair(item, tf, cfg, now):
    item = dict(item, session=cfg["stock_session"], show_developing=cfg["show_developing"],
                refresh=cfg["interval"] if cfg["show_developing"] else 60)
    symbol = item["symbol"]
    signature = data.policy(item, tf)
    with db() as c:
        row = c.execute("SELECT body FROM mrt_live_readings WHERE symbol=? AND tf=?", (symbol, tf)).fetchone()
        prior = json.loads(row[0]) if row else {}
        row = c.execute("SELECT id,body FROM mrt_live_setups WHERE symbol=? AND tf=? ORDER BY id DESC LIMIT 1", (symbol, tf)).fetchone()
        ident, p = (row[0], json.loads(row[1])) if row else (None, None)
    if prior.get("policy") != signature:
        prior = {}
    if p and p["state"] not in engine.TERMINAL and p.get("policy") != signature:
        p.update(state="EXPIRED", reason="Session/candle alignment changed; history recalibrated")
    cal = data.schedule(item, now, tf=tf)
    unit = engine.MINUTES[data.base_interval(tf)]
    expected = data.expected_close(cal, tf, unit, pd.Timestamp(now)-pd.Timedelta(seconds=5))
    bars = None
    preview = None
    wants_preview = cfg["show_developing"] and tf not in ("1d", "1w")
    if prior and not wants_preview and expected is not None and prior["bar"] == expected.isoformat():
        contract = data.resolve(item, now)
    else:
        contract = None
    rolled = bool(prior and contract and prior.get("contract") != contract)
    if prior and contract == prior.get("contract"):
        state = prior["indicator"]
        snapshot = {k: v for k, v in prior.items() if k not in ("indicator", "contract")}
    else:
        bars = data.load(item, tf, now)
        contract = bars.attrs["contract"]
        if prior and prior.get('provider','tastytrade') != bars.attrs.get('source','tastytrade'):
            prior = {}
            if p and p['state'] not in engine.TERMINAL:
                p.update(state='EXPIRED', reason='Price provider changed; history recalibrated')
        rolled = bool(prior and prior.get("contract") != contract)
        if prior.get("indicator") and prior["indicator"]["last"] < bars.index[0].isoformat():
            if p and p["state"] not in engine.TERMINAL:
                p.update(state="EXPIRED", reason="Setup history gap after downtime")
            prior = {}
        indicator = prior.get("indicator") if not rolled else None
        corrected_count = None
        if indicator and indicator["last"] in bars.index and float(bars.loc[indicator["last"], "Close"]) != indicator["close"]:
            corrected_count = indicator["count"]+int((bars.index > indicator["last"]).sum())
            indicator = None  # bounded re-seed after a provider correction
        state, snapshot = engine.readings(bars, indicator)
        if corrected_count is not None:
            state["count"] = corrected_count
        if wants_preview:
            preview = engine.developing_reading(state, bars.attrs.get("developing"))
    snapshot["sign"] = engine.direction(snapshot, cfg)
    events = []
    if p and p["state"] not in engine.TERMINAL:
        if p["contract"] != contract:
            p.update(state="INVALIDATED", reason="Futures contract changed")
        elif state["count"]-p["source_count"] >= cfg["expiry_bars"]:
            p.update(state="EXPIRED", reason="Candidate lifetime elapsed")
    # A continuous stretch is one episode. Require normalization before a
    # completed/expired episode can create another candidate in that direction.
    new = (not p or p["state"] in engine.TERMINAL) and snapshot["sign"] and (
        prior.get("sign") != snapshot["sign"] or not prior or rolled)
    old_ident = ident
    old_setup = deepcopy(p)
    if new:
        p = engine.candidate(symbol, tf, cfg["mapping"][tf], snapshot, state["count"], contract)
        p["policy"] = signature
        with db() as c:
            seen = c.execute("SELECT 1 FROM mrt_live_setups WHERE symbol=? AND tf=? AND created=?",
                             (symbol, tf, p["created"])).fetchone()
        if seen:
            # Preserve the previous policy's record on this source candle.
            # A new watch starts now, before any lower-timeframe replay.
            p["created"] = pd.Timestamp(now).tz_convert("UTC").isoformat()
        ident = None
        events.append(dict(event="WATCHING", bar=snapshot["bar"], price=snapshot["price"]))
    if p and p["state"] not in engine.TERMINAL:
        try:
            etf = p["entry_tf"]
            unit = engine.MINUTES[data.base_interval(etf)]
            end = data.expected_close(data.schedule(item, now, tf=etf), etf, unit, pd.Timestamp(now)-pd.Timedelta(seconds=5))
            entry = None if p.get("last") and end is not None and p["last"] == end.isoformat() else data.load(item, etf, now, warmup=False)
            if entry is not None:
                if entry.attrs.get('source','tastytrade') != (bars.attrs.get('source','tastytrade') if bars is not None else prior.get('provider','tastytrade')):
                    raise ValueError('Setup and entry price providers differ; awaiting consistent data')
                if entry.attrs["contract"] != contract:
                    raise ValueError("Futures rollover reconciliation pending")
                entry = entry.tail(300)
                if p.get("last") and p["last"] < entry.index[0].isoformat():
                    p.update(state="EXPIRED", reason="Entry history gap; no retrospective alert")
                else:
                    p, changes = engine.advance(p, entry)
                    events.extend(changes)
            p.pop("data_error", None)
        except ValueError as exc:
            # Keep the original stretch episode even when entry data is not ready.
            p["data_error"] = str(exc)[:160]
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if settings(c)["revision"] != cfg["revision"] or not job_registry.is_enabled(KEY):
            return
        if old_ident and old_setup and old_setup["state"] in ("EXPIRED", "INVALIDATED"):
            c.execute("UPDATE mrt_live_setups SET state=?,body=? WHERE id=?", (old_setup["state"], json.dumps(old_setup), old_ident))
        if p:
            if ident is None:
                cur = c.execute("INSERT OR IGNORE INTO mrt_live_setups(symbol,tf,created,state,body) VALUES(?,?,?,?,?)",
                                (symbol, tf, p["created"], p["state"], json.dumps(p)))
                if not cur.rowcount:
                    return
                ident = cur.lastrowid
            else:
                c.execute("UPDATE mrt_live_setups SET state=?,body=? WHERE id=?", (p["state"], json.dumps(p), ident))
            for event in events:
                record(c, ident, p, event, cfg, now)
        provider = bars.attrs.get('source','tastytrade') if bars is not None else prior.get('provider','tastytrade')
        primary_error = bars.attrs.get('primary_error') if bars is not None else prior.get('primary_error')
        reading = dict(snapshot, contract=contract, indicator=state, policy=signature,
                       provider=provider, primary_error=primary_error)
        c.execute("INSERT OR REPLACE INTO mrt_live_readings VALUES(?,?,?)", (symbol, tf, json.dumps(reading)))
        health = dict(status="Current completed candles", checked=now.isoformat(), bar=snapshot["bar"], contract=contract,
                      diff=snapshot["diff"], price=snapshot["price"], policy=signature,
                      rsi14=snapshot.get("rsi14"), rsi_ema90=snapshot.get("rsi_ema90"),
                      session=data.session_mode(item, tf), start=data.bar_start(cal, tf, snapshot["bar"]),
                      developing=preview, received=bars.attrs.get("received") if bars is not None else None,
                      provider=provider, primary_error=primary_error)
        if p and p.get("data_error"):
            health["status"] = "Entry data: "+p["data_error"]
        c.execute("INSERT OR REPLACE INTO mrt_live_health VALUES(?,?,?)", (symbol, tf, json.dumps(health)))


def tick():
    """One round-robin unit. Shared scheduler and OS-released cross-process lock."""
    global _cursor
    if not job_registry.is_enabled(KEY):
        return
    with closing(_SQLITE_CONNECT(str(DB_PATH)+".mrt-live-lock", timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            return
        now = datetime.now(data.ET)
        with db() as c:
            cfg = settings(c)
        if not cfg["enabled"]:
            return
        pairs = [(item, tf) for item in cfg["symbols"] if item["enabled"] for tf in cfg["timeframes"]
                 if tf != "8h" or item["symbol"].startswith("/")]
        if not pairs:
            return
        # Cold history is deliberately serialized; no watchlist-sized fan-out.
        # Round-robin provides a bounded work budget and visible queue coverage.
        deadline = monotonic()+10
        checked = 0
        for offset in range(len(pairs)):
            if not job_registry.is_enabled(KEY):
                break
            item, tf = pairs[_cursor % len(pairs)]
            item = dict(item, session=cfg["stock_session"])
            _cursor += 1
            try:
                if not data.in_session(item, now):
                    status = "Session closed / maintenance"
                else:
                    with db() as c:
                        row = c.execute("SELECT body FROM mrt_live_health WHERE symbol=? AND tf=?", (item["symbol"], tf)).fetchone()
                    last = json.loads(row[0]) if row else {}
                    if last.get("checked") and now.timestamp()-datetime.fromisoformat(last["checked"]).timestamp() < cfg["interval"]:
                        continue
                    pair(item, tf, cfg, now)
                    checked += 1
                    if monotonic() >= deadline:
                        break
                    continue
            except Exception as exc:
                status = str(exc)[:160] if isinstance(exc, ValueError) else "Data unavailable: "+type(exc).__name__
            with db() as c:
                c.execute("INSERT OR REPLACE INTO mrt_live_health VALUES(?,?,?)",
                          (item["symbol"], tf, json.dumps(dict(status=status, checked=now.isoformat(),
                           policy=data.policy(item, tf), session=data.session_mode(item, tf)))))
            if monotonic() >= deadline:
                break
        if cfg["telegram"]:
            alert_outbox.process_due_alerts(limit=10, source=KEY)


def view():
    now = datetime.now(data.ET)
    with db() as c:
        cfg = settings(c)
        enabled = {(s["symbol"], tf) for s in cfg["symbols"] if s["enabled"] for tf in cfg["timeframes"]
                   if tf != "8h" or s["symbol"].startswith("/")}
        health = [dict(symbol=s, tf=t, **json.loads(b)) for s, t, b in c.execute("SELECT symbol,tf,body FROM mrt_live_health") if (s, t) in enabled]
        setups = [dict(id=i, **json.loads(b)) for i, b in c.execute("SELECT id,body FROM mrt_live_setups ORDER BY id DESC LIMIT 200")]
        events = [dict(id=i, delivery=delivery or "On-screen only", **json.loads(b)) for i, b, delivery in c.execute("""
          SELECT e.id,e.body,o.status FROM mrt_live_events e LEFT JOIN alert_outbox o ON o.id=e.outbox
          ORDER BY e.id DESC LIMIT 200""")]
    for h in health:
        item = next(s for s in cfg["symbols"] if s["symbol"] == h["symbol"])
        if h.get("policy") != data.policy(dict(item, session=cfg["stock_session"]), h["tf"]):
            h.update(status="Recalibrating session history", diff=None, price=None, developing=None,
                     rsi14=None, rsi_ema90=None, bar=None, start=None,
                     session=data.session_mode(dict(item, session=cfg["stock_session"]), h["tf"]))
        h["age"] = max(0, int(now.timestamp()-datetime.fromisoformat(h["checked"]).timestamp()))
    return dict(config=cfg, running=bool(cfg["enabled"] and job_registry.is_enabled(KEY)),
                paused=job_registry.is_globally_paused(), health=health, events=events,
                setups=[p for p in setups if (p["symbol"], p["tf"]) in enabled],
                monitored_pairs=len(enabled), now=now.isoformat())

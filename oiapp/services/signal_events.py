"""Additive, versioned evidence records for analysis; never dispatches alerts."""
import hashlib
import json


def record(con, source, symbol, asof, version, inputs, decision):
    raw = json.dumps(inputs,sort_keys=True,separators=(',',':'),allow_nan=False)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    con.execute('''CREATE TABLE IF NOT EXISTS signal_events (
      id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, symbol TEXT NOT NULL,
      asof TEXT NOT NULL, engine_version TEXT NOT NULL, inputs_hash TEXT NOT NULL,
      inputs_json TEXT NOT NULL, decision_json TEXT NOT NULL,
      UNIQUE(source,symbol,asof,engine_version,inputs_hash))''')
    con.execute('CREATE INDEX IF NOT EXISTS idx_signal_events_asof ON signal_events(symbol,asof)')
    con.execute('INSERT OR IGNORE INTO signal_events(source,symbol,asof,engine_version,inputs_hash,inputs_json,decision_json) VALUES(?,?,?,?,?,?,?)',
                (source,symbol,asof,version,digest,raw,json.dumps(decision,sort_keys=True,allow_nan=False)))
    return digest

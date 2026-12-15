"""Saved-data research alerts; no execution."""
import json,sqlite3,hashlib
from datetime import datetime
from .delta_flow import ET
from ..config import DB_PATH

def publish(rows):
    from ..scanners.premarket_plan import _telegram
    for r in rows:
        for x in r["expiries"]:
            for t in x["trades"][:1]:
                key=json.dumps([r["symbol"],x["expiry"],t.get("strategy"),t.get("short"),t.get("long")],sort_keys=True)
                ident=hashlib.sha256(key.encode()).hexdigest()
                stamp=datetime.now(ET).isoformat()
                payload=json.dumps(dict(symbol=r["symbol"],expiry=x["expiry"],trade=t,state=r.get("state"),reason=x.get("reason"),evidence=x.get("positioning_evidence")),default=str)
                with sqlite3.connect(DB_PATH,timeout=3) as c:
                    c.execute("CREATE TABLE IF NOT EXISTS positional_alert_log (id TEXT PRIMARY KEY,captured TEXT,payload TEXT,delivery TEXT)")
                    old=c.execute("SELECT delivery FROM positional_alert_log WHERE id=?",(ident,)).fetchone()
                    if old and old[0]=="sent":continue
                    c.execute("INSERT OR IGNORE INTO positional_alert_log VALUES(?,?,?,?)",(ident,stamp,payload,"pending"))
                msg="OptionsDSS | Positional research alert\n"+r["symbol"]+" | "+str(t.get("strategy"))+" | "+x["expiry"]+"\n"+f"Short: {t.get('short')} | Long: {t.get('long')}\nCredit/debit: {t.get('credit',t.get('debit'))} | Max loss: {t.get('max_loss')}\nModeled POP: {t['pop']:.1%} | RR: {t['rr']:.2f}\n"+str(x.get("reason"))+"\nSaved quotes only; verify live prices. Experimental model."
                result=_telegram(msg)
                with sqlite3.connect(DB_PATH,timeout=3) as c:
                    c.execute("UPDATE positional_alert_log SET delivery=? WHERE id=?",("sent" if result.get("ok") else str(result.get("status","failed")),ident))

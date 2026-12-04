"""User-confirmed point-in-time sector ETF mappings."""
ETFS={"XLB","XLC","XLE","XLF","XLI","XLK","XLP","XLRE","XLU","XLV","XLY"}
def ensure(c):
    c.execute("CREATE TABLE IF NOT EXISTS advisor_sector_map(symbol TEXT NOT NULL, effective_date TEXT NOT NULL, etf TEXT NOT NULL, PRIMARY KEY(symbol,effective_date))")
def sector_at(c,symbol,day):
    ensure(c)
    r=c.execute("SELECT etf FROM advisor_sector_map WHERE symbol=? AND effective_date<=? ORDER BY effective_date DESC LIMIT 1",(symbol.upper(),day)).fetchone()
    return r[0] if r else None
def register(app):
    from flask import request,jsonify
    from .alert_intelligence import connection
    import datetime as dt
    @app.route("/alert-intelligence/sector-map",methods=["GET","POST"])
    def advisor_sector_map():
        c=connection()
        try:
            ensure(c)
            if request.method=="POST":
                p=request.get_json() or {}
                symbol=str(p.get("symbol","")).strip().upper();etf=str(p.get("etf","")).upper()
                try:day=dt.date.fromisoformat(p.get("effective_date","")).isoformat()
                except (ValueError,TypeError):return jsonify(error="Valid effective date required"),400
                if not symbol or len(symbol)>20 or etf not in ETFS:return jsonify(error="Invalid symbol or sector ETF"),400
                c.execute("INSERT OR REPLACE INTO advisor_sector_map VALUES(?,?,?)",(symbol,day,etf));c.commit()
            return jsonify([dict(r) for r in c.execute("SELECT * FROM advisor_sector_map ORDER BY symbol,effective_date")])
        finally:c.close()

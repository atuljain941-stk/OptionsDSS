"""Free sources; no paid APIs. SEC requests require configured contact identity."""
import os, json, re, time
from datetime import datetime, timezone, date, timedelta
from urllib.request import Request, urlopen
from html.parser import HTMLParser
from zoneinfo import ZoneInfo
from functools import lru_cache

ET=ZoneInfo("America/New_York")
def ensure(con):
    con.execute("""CREATE TABLE IF NOT EXISTS earnings_consensus_history(
        symbol TEXT, report_date TEXT, captured_at TEXT, eps REAL, revenue REAL,
        PRIMARY KEY(symbol,report_date,captured_at))""")

def capture(con,symbol,report_date,tk):
    now=datetime.now(ET)
    if not report_date or report_date<=now.date().isoformat(): return False
    if con.execute("SELECT 1 FROM earnings_consensus_history WHERE symbol=? AND report_date=? AND substr(captured_at,1,10)=?",(symbol,report_date,now.date().isoformat())).fetchone(): return False
    from .earnings_quality import num
    vals=[]
    for attr in ("earnings_estimate","revenue_estimate"):
        try: vals.append(num(getattr(tk,attr).loc["0q","avg"]))
        except Exception: vals.append(None)
    if all(v is None for v in vals): return False
    con.execute("INSERT INTO earnings_consensus_history VALUES (?,?,?,?,?)",(symbol,report_date,now.isoformat(),*vals))
    return True

def frozen(con,symbol,report_date):
    rows=con.execute("SELECT captured_at,eps,revenue FROM earnings_consensus_history WHERE symbol=? AND report_date=? AND substr(captured_at,1,10)<? ORDER BY captured_at DESC",(symbol,report_date,report_date)).fetchall()
    return [dict(captured_at=r[0],eps=r[1],revenue=r[2]) for r in rows]

class Text(HTMLParser):
    def __init__(self): super().__init__(); self.parts=[]
    def handle_data(self,data): self.parts.append(data)
def plain(html):
    p=Text();p.feed(html);return " ".join(" ".join(p.parts).split())

def fetch(url):
    agent=os.environ.get("SEC_USER_AGENT","").strip()
    if not agent: raise ValueError("SEC_USER_AGENT contact identity not configured")
    time.sleep(.25)
    with urlopen(Request(url,headers={"User-Agent":agent,"Accept-Encoding":"identity"}),timeout=12) as r:
        return r.read(8_000_000).decode("utf-8","replace")

@lru_cache(maxsize=1)
def tickers():
    return {v["ticker"].upper():str(v["cik_str"]).zfill(10) for v in json.loads(fetch("https://www.sec.gov/files/company_tickers.json")).values()}

def extract(text):
    evidence=[]
    for m in re.finditer(r"[^.!?]{0,180}\b(?:rais(?:es|ed|ing)|increas(?:es|ed|ing)|lower(?:s|ed|ing)|reduc(?:es|ed|ing)|reaffirm(?:s|ed|ing)|maintain(?:s|ed|ing)|withdraw(?:s|n|ing))\b[^.!?]{0,150}\b(?:guidance|outlook|forecast)\b[^.!?]{0,120}",text,re.I):
        s=m.group().strip()
        if re.search(r"\b(?:not|may|could|if|previously)\b",s,re.I): continue
        evidence.append(s)
    directions=set()
    for s in evidence:
        if re.search(r"\b(?:rais\w*|increas\w*)\b",s,re.I): directions.add("Raised")
        if re.search(r"\b(?:lower\w*|reduc\w*)\b",s,re.I): directions.add("Lowered")
        if re.search(r"\b(?:reaffirm\w*|maintain\w*)\b",s,re.I): directions.add("Maintained")
        if re.search(r"\bwithdraw\w*\b",s,re.I): directions.add("Withdrawn")
    return (next(iter(directions)) if len(directions)==1 else "Mixed" if directions else None), evidence[:5]

def numerical_ranges(evidence):
    """Conservative same-unit ranges; retain evidence, never infer period."""
    results=[]
    for sentence in evidence:
        metric=re.search(r"\b(revenue|sales|(?:adjusted |diluted )?eps|earnings per share|operating margin|free cash flow)\b",sentence,re.I)
        period=re.search(r"\b(full.year|fiscal year|next quarter|first quarter|second quarter|third quarter|fourth quarter|Q[1-4]|20\d{2})\b",sentence,re.I)
        if not metric or not period: continue
        for m in re.finditer(r"(\$)?\s*(\d[\d,]*(?:\.\d+)?)\s*(billion|million|%)?\s*(?:to|–|—|-)\s*(\$)?\s*(\d[\d,]*(?:\.\d+)?)\s*(billion|million|%)?",sentence,re.I):
            lo,hi=float(m[2].replace(",","")),float(m[5].replace(",",""))
            if lo>hi or (m[3] and m[6] and m[3].lower()!=m[6].lower()): continue
            unit=(m[6] or m[3] or ("USD" if m[1] or m[4] else "")).lower()
            if not unit: continue
            results.append(dict(metric=metric[0],period=period[0],low=lo,high=hi,unit=unit,evidence=sentence))
    return results

def guidance(symbol,report_date):
    result={"status":None,"source":None,"evidence":[]}
    try:
        cik=tickers().get(symbol.upper().replace(".","-"))
        if not cik: return result
        recent=json.loads(fetch("https://data.sec.gov/submissions/CIK"+cik+".json"))["filings"]["recent"]
        end=(date.fromisoformat(report_date)+timedelta(days=3)).isoformat()
        for i,form in enumerate(recent["form"]):
            if form not in ("8-K","6-K") or not report_date<=recent["filingDate"][i]<=end: continue
            if form=="8-K" and "2.02" not in recent["items"][i]: continue
            acc=recent["accessionNumber"][i].replace("-","")
            base="https://www.sec.gov/Archives/edgar/data/"+str(int(cik))+"/"+acc+"/"
            files=json.loads(fetch(base+"index.json"))["directory"]["item"]
            for f in files:
                name=f["name"]
                if not re.search(r"(?:99[._-]?1|exhibit99|ex99|earnings|pressrelease).*\.html?$",name,re.I): continue
                url=base+name
                status,evidence=extract(plain(fetch(url)))
                if status: return dict(status=status,source=url,evidence=evidence,ranges=numerical_ranges(evidence))
        return result
    except Exception as exc:
        result["error"]=str(exc)[:180];return result

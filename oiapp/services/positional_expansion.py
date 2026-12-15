"""Conservative quote-based expansion candidates, not executable recommendations."""
from .delta_flow import number

def expansion(universe,bullish,spot,atr):
    side=universe["calls" if bullish else "puts"]
    sign=1 if bullish else -1
    target=spot+sign*3*atr
    valid={}
    for k,r in side.items():
        b,a=number(r.get("bid")),number(r.get("ask"))
        if b is None or a is None or not 0<b<=a or (number(r.get("oi")) or 0)<25:continue
        if a-b>max(.10,.25*(a+b)/2):continue
        valid[k]=(b,a)
    out=[]
    for k in sorted(valid,key=lambda k:abs(k-spot))[:8]:
        if abs(k-spot)>2*atr:continue
        a=valid[k][1]
        gain=max(0,sign*(target-k))-a
        if gain>=.6*a:
            out.append(dict(strategy="long call" if bullish else "long put",long=k,debit=a,max_loss=a*100,scenario_profit=gain*100,scenario_rr=gain/a,breakeven=k+sign*a,pop=None,quote_date=universe["date"]))
        for w in valid:
            width=sign*(w-k)
            if not 0<width<=3*atr:continue
            debit=a-valid[w][0]
            if not 0<debit<width:continue
            gain=min(width,max(0,sign*(target-k)))-debit
            if gain<.6*debit:continue
            out.append(dict(strategy="bull call debit spread" if bullish else "bear put debit spread",long=k,short=w,debit=debit,max_loss=debit*100,max_profit=(width-debit)*100,scenario_profit=gain*100,scenario_rr=gain/debit,breakeven=k+sign*debit,pop=None,quote_date=universe["date"]))
    return sorted(out,key=lambda r:r["scenario_rr"],reverse=True)[:5]

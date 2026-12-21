"""Strongest concentrations from the full computed chain, not display-trimmed bars."""
import math

def strongest(rows):
 def finite(value):
  try:
   n=float(value);return n if math.isfinite(n) else None
  except (TypeError,ValueError):return None
 # Canonical engine rows are per strike. Deduplicate defensive repeat rows,
 # rather than summing the same computed observation twice.
 strikes={}
 for row in rows or []:
  strike=finite(row.get('strike'))
  if strike is not None and strike>0:strikes[strike]=row
 result=[]
 for side in ('call','put'):
  values=[(strike,finite(row.get(side))) for strike,row in strikes.items()]
  values=[(strike,v) for strike,v in values if v is not None and v>0]
  total=sum(v for _,v in values)
  for rank,(strike,value) in enumerate(sorted(values,key=lambda x:(-x[1],x[0]))[:2],1):
   result.append(dict(side=side,rank=rank,strike=strike,exposure=value,strength_pct=value/total*100))
 return result

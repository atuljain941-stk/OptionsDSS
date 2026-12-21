"""Scanner Builder recipes and output columns; no database or runtime work."""
def expression(field='match',bos=0,countertrend=0,age=0):
    return f'MTFSweepCISD("{field}", 20, 5, {age}, {bos}, {countertrend}, 0.05)'


def columns(bos=0,countertrend=0):
    result=[{'label':'Symbol','expr':'symbol','format':'text','locked':True}]
    for label,field,fmt in (
        ('Weekly Bias','weekly_bias','text'),('Weekly Pattern','weekly_pattern','text'),
        ('Daily Bias','daily_bias','text'),('Daily Pattern','daily_pattern','text'),
        ('Alignment','alignment','text'),('1H CISD','cisd_direction','text'),('Status','status','text'),
        ('Sweep Level','sweep_level','price'),('Sweep Reference','sweep_kind','text'),
        ('CISD Open','cisd_level','price'),('Confirmed At','trigger_time','text'),
        ('Entry Reference','entry','price'),('Invalidation','invalidation','price'),
        ('Target Reference','target','price'),('RR at CISD','rr','number'),
        ('RR at Last 1H Close','current_rr','number'),('MSS/BOS','structure_break','text'),
        ('RR Note','rr_warning','text'),('Warning','warning','text'),('Data Status','data_status','text'),
        ('Event ID','event_id','text')):
        result.append({'label':label,'expr':expression(field,bos,countertrend),'format':fmt})
    return result


PRESETS=[
    {'name':'MTF Weekly-Daily Sweep CISD - Aligned','description':'Exact two-candle W/D bias; aligned, completed 1H sweep then first-delivery-open CISD. RR advisory.',
     'query_text':expression(),'columns':columns()},
    {'name':'MTF Weekly-Daily Sweep CISD - With MSS','description':'Aligned sweep+CISD with a confirmed swing structure break by the CISD close.',
     'query_text':expression(bos=1),'columns':columns(bos=1)},
    {'name':'MTF Weekly-Daily Sweep CISD - Countertrend Allowed','description':'Also allow a directional Daily bias opposed to Weekly; preserve a counter-trend warning. Neutral Weekly is excluded.',
     'query_text':expression(countertrend=1),'columns':columns(countertrend=1)},
    {'name':'MTF New Aligned Bias','description':'New Weekly/Daily alignment at the latest Daily completion; preparation, not an entry signal.',
     'query_text':expression('new_alignment'),'columns':columns()},
    {'name':'MTF Liquidity Sweep Watch','description':'Aligned bias and a recent causal liquidity raid, awaiting the first-delivery-open CISD close.',
     'query_text':expression('aligned')+' AND '+expression('pending_sweep'),'columns':columns()},
]

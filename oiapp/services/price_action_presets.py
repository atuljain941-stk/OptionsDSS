"""Ready-to-run Scanner Builder examples for ordered price-action signals."""

def expression(field=None, side='bull', tf='1h', require_mss=True):
    args = f'"{side}", "{tf}", 20, 5, 0, 2, {str(require_mss).lower()}'
    return f'CISDThenMSS({args})' if field is None else f'CISDThenMSSInfo("{field}", {args})'


def columns(side='bull', tf='1h', require_mss=True):
    result = [{'label': 'Symbol', 'expr': 'symbol', 'format': 'text', 'locked': True}]
    for label, field, fmt in (
        ('Direction', 'direction', 'text'), ('Status', 'status', 'text'),
        ('CISD Open', 'cisd_level', 'price'), ('CISD At', 'cisd_time', 'text'),
        ('Frozen MSS Level', 'structure_level', 'price'), ('MSS At', 'mss_time', 'text'),
        ('Entry Reference', 'entry', 'price'), ('Invalidation', 'invalidation', 'price'),
        ('Signal Age', 'signal_age', 'number'), ('Event ID', 'event_id', 'text'),
        ('Data Status', 'data_status', 'text')):
        result.append({'label': label, 'expr': expression(field, side, tf, require_mss), 'format': fmt})
    return result


PRESETS = [
    {'name': 'CISD then MSS - Bullish 1H', 'description': 'Completed bullish CISD, then a later close through a frozen confirmed swing high. No RR filter.',
     'query_text': expression(), 'columns': columns()},
    {'name': 'CISD then MSS - Bearish 1H', 'description': 'Completed bearish CISD, then a later close through a frozen confirmed swing low. No RR filter.',
     'query_text': expression(side='bear'), 'columns': columns('bear')},
    {'name': 'CISD Only - Bullish 1H', 'description': 'Completed bullish delivery-open CISD; requireMSS=false. No structure-break requirement.',
     'query_text': expression(require_mss=False), 'columns': columns(require_mss=False)},
    {'name': 'CISD Only - Bearish 1H', 'description': 'Completed bearish delivery-open CISD; requireMSS=false. No structure-break requirement.',
     'query_text': expression(side='bear', require_mss=False), 'columns': columns('bear', require_mss=False)},
    {'name': 'Bull Flag Breakout - Maximum 50 Percent', 'description': '10-bar upward pole >=8%, 5-bar flag with wick retracement <=50%, completed close above flag high.',
     'query_text': 'IsBullFlag(8, 10, 5, 50, "1d")'},
    {'name': 'Bear Flag Breakdown - Maximum 50 Percent', 'description': '10-bar downward pole >=8%, 5-bar flag with wick retracement <=50%, completed close below flag low.',
     'query_text': 'IsBearFlag(8, 10, 5, 50, "1d")'},
]

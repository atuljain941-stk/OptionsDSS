"""Full UAE primitives without scanner-wide context or provider calls."""
from .market_data_access import history

TIMEFRAMES = ("1d","1w","1h","2h","4h")

def context(symbol, tf):
    from ..scanners import scanner_builder as sb
    if tf not in TIMEFRAMES:
        raise ValueError("Unsupported UAE timeframe")
    frame = history(symbol,tf)
    if frame is None or len(frame)<100:
        return None
    if not sb._is_history_fresh_enough(frame,tf):
        return None
    ctx={"timeframes":{tf:{"series":{k.lower():frame[k] for k in ("Close","High","Low","Volume")}}}}
    bundle=sb._uae_series_bundle(ctx,tf)
    if bundle is None:return None
    offset=sb._uae_latest_bar_confirm_offset(bundle,tf,confirmed=True)
    result={"bar_time":str(frame.index[-1]),"regime":sb._uae_regime_at(ctx,tf),"score":sb._uae_regime_score_at(ctx,tf)}
    for key in ("rsidiff","hist","strong_hist"):
        value=sb._uae_series_value(bundle,key)
        result[key]=value.item() if hasattr(value,"item") else value
    result["marker"]=sb._uae_marker_value(bundle,max_bars=10,base_offset=offset)
    result["marker_age"]=sb._uae_marker_age(bundle,max_bars=10,base_offset=offset)
    for side in ("bull","bear"):
        for name,key in (("triangle","triangle_strong"),("fade","fade_arrow")):
            result[f"{side}_{name}_age"]=sb._uae_signal_age(bundle,f"{side}_{key}",max_bars=20,base_offset=offset)
    return result

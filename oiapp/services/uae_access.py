"""Full UAE primitives without scanner-wide context or provider calls."""
from .market_data_access import history

TIMEFRAMES = ("1d","1w","1h","2h","4h")

def context(symbol, tf, frame=None):
    from ..scanners import scanner_builder as sb
    if tf not in TIMEFRAMES:
        raise ValueError("Unsupported UAE timeframe")
    if frame is None:
        frame = history(symbol,tf)
    if frame is None or len(frame)<515:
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

def cached_context(con, symbol, tf, compute=True):
    import hashlib
    import pandas as pd
    from . import analytics_cache as ac
    from ..scanners import scanner_builder as sb
    frame = history(symbol,tf)
    if frame is None or len(frame)<515 or not sb._is_history_fresh_enough(frame,tf):
        return None
    digest=hashlib.sha256(pd.util.hash_pandas_object(frame[["Open","High","Low","Close","Volume"]],index=True).values.tobytes()).hexdigest()
    key=tf+":"+digest
    hit=ac.read("uae", [symbol], key, con)
    if symbol in hit:
        return hit[symbol]
    if not compute:
        return None
    revision=ac.source_version(con,symbol)
    value=context(symbol,tf,frame)
    if value:
        import math
        value={k:(None if isinstance(v,float) and not math.isfinite(v) else v.item() if hasattr(v,"item") else v) for k,v in value.items()}
        try:
            ac.write("uae",{symbol:value},key,{symbol:revision},con)
        except Exception:
            import logging
            logging.getLogger(__name__).warning("UAE cache write failed for %s %s", symbol, tf, exc_info=True)
    return value

def seller_context(con,symbol):
    out={}
    for tf,prefix in (("1d","daily"),("1w","weekly")):
        value=cached_context(con,symbol,tf)
        if not value:return None
        for k in ("regime","score","rsidiff","hist","strong_hist","marker","marker_age"):
            out[f"uae_{prefix}_{k}"]=value.get(k)
        for side in ("bull","bear"):
            out[f"uae_{prefix}_{side}_triangle_age"]=value.get(f"{side}_triangle_age")
        if tf=="1d":
            out["uae_daily_mrt_buy_age"]=value.get("bull_fade_age")
            out["uae_daily_mrt_sell_age"]=value.get("bear_fade_age")
    out.update(uae_context_available=True,uae_source="full_precomputed")
    return out

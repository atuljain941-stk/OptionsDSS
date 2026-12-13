"""Shared UAE series engine with explicit legacy numerical conventions."""
import pandas as pd

def _ema(series: pd.Series, n: int) -> pd.Series:
    return series.ewm(span=n, adjust=False).mean()

def _rma(series: pd.Series, period: int) -> pd.Series:
    period = max(1, int(period or 1))
    return pd.to_numeric(series, errors="coerce").ewm(alpha=1 / period, adjust=False).mean()

def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False).mean().replace(0, 1e-9)
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))

def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    tr1 = (high - low).abs()
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    return pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

def _atr_series(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    period = max(1, int(period or 14))
    return _true_range(high, low, close).ewm(alpha=1 / period, adjust=False).mean()

def compute_series(close, high, low, tf, params, trade_legacy=False):
    fast_len = int(params["fast"])
    slow_len = int(params["slow"])
    signal_len = int(params["signal"])
    roc_len = int(params["roc"])
    slope_len = int(params["slope"])
    adx_thr = float(params["adx_thr"])
    atr_len = 14
    adx_len = 14
    adx_smooth_len = 3
    hist_lookback = 100
    hist_pct_thr = 0.60
    vol_mult = 1.5
    rsi_len = 14
    rsi_ema_len = 90
    rsi_trend_thr = 12.0
    rsi_ob_thr = 20.0
    rsi_os_thr = -20.0
    min_slope_thr = 0.001

    atrv = _atr_series(high, low, close, atr_len)
    atr_base = _ema(atrv, slow_len)
    safe_atr = atr_base.clip(lower=1e-6) if trade_legacy else atr_base.mask(atr_base.abs() < 1e-9, 1e-9)
    slow_ema = _ema(close, slow_len)

    trend_pos = (close - slow_ema) / safe_atr
    # Pine uses nz(trendPos[rocLen]), so the shifted value is zero while warming up.
    trend_mom = trend_pos - trend_pos.shift(roc_len).fillna(0.0)
    vol_amp = (atrv / safe_atr).clip(lower=0.1)
    raw_sig = trend_mom * (vol_amp ** vol_mult)
    macd_line = _ema(raw_sig, fast_len)
    signal_line = _ema(macd_line, signal_len)
    hist = macd_line - signal_line

    hist_abs = hist.abs()
    # Pine uses ta.percentile_linear_interpolation(abs(hist), 100, 60).
    # Pandas rolling quantile is the closest stable equivalent for the scanner.
    # Pine ta.percentile_linear_interpolation(source, 100, 60) is not available
    # until the full lookback is present. Do not use partial windows, otherwise
    # early/weekly symbols can produce markers that TradingView does not show.
    hist_thresh = hist_abs.rolling(hist_lookback, min_periods=hist_lookback).quantile(hist_pct_thr)
    is_strong_hist = hist_abs > hist_thresh

    rsi_val = _rsi(close, rsi_len)
    rsi_ema_val = _ema(rsi_val, rsi_ema_len)
    rsi_diff = rsi_val - rsi_ema_val

    up_move = high - high.shift(1)
    dn_move = low.shift(1) - low
    plus_dm = up_move.where((up_move > dn_move) & (up_move > 0), 0.0)
    minus_dm = dn_move.where((dn_move > up_move) & (dn_move > 0), 0.0)
    sm_tr = _rma(_true_range(high, low, close), adx_len)
    sm_tr = sm_tr.clip(lower=1e-6) if trade_legacy else sm_tr.replace(0, 1e-9)
    pdi = 100.0 * _rma(plus_dm, adx_len) / sm_tr
    mdi = 100.0 * _rma(minus_dm, adx_len) / sm_tr
    di_sum = (pdi + mdi)
    di_sum = di_sum.clip(lower=1e-6) if trade_legacy else di_sum.replace(0, 1e-9)
    adx_raw = 100.0 * _rma((pdi - mdi).abs() / di_sum, adx_len)
    adx_val = _ema(adx_raw, adx_smooth_len)

    ema_slope = (slow_ema - slow_ema.shift(slope_len)) / float(max(1, slope_len)) / safe_atr
    # Exact v5 Pine trending rule: RSIdiff beyond +/-12 OR smoothed ADX above TF threshold.
    is_trending = (rsi_diff > rsi_trend_thr) | (rsi_diff < -rsi_trend_thr) | (adx_val > adx_thr)
    # Exact v5 Pine slope rule: require minimum normalized EMA slope, not just slope > 0.
    is_bull_slope = ema_slope > min_slope_thr
    is_bear_slope = ema_slope < -min_slope_thr

    regime = pd.Series("SIDEWAYS", index=close.index, dtype="object")
    regime[(is_trending) & (is_bull_slope) & (hist > 0)] = "BULL"
    regime[(is_trending) & (is_bull_slope) & (hist <= 0)] = "WEAK_BULL"
    regime[(is_trending) & (is_bear_slope) & (hist < 0)] = "BEAR"
    regime[(is_trending) & (is_bear_slope) & (hist >= 0)] = "WEAK_BEAR"

    fade_sell = (rsi_diff.shift(1) >= rsi_ob_thr) & (rsi_diff < rsi_ob_thr)
    fade_buy = (rsi_diff.shift(1) <= rsi_os_thr) & (rsi_diff > rsi_os_thr)
    fade_any = fade_sell | fade_buy

    # Exact v5 Pine visible-marker priority:
    #   1) fade/MRT arrow
    #   2) trend triangle
    #   3) nothing
    # Keep a marker_kind series so Scanner Builder can prove which visible marker
    # fired. This prevents a same-bar MRT arrow from being reported as a trend
    # triangle.
    raw_bull_triangle = (macd_line.shift(1) <= 0) & (macd_line > 0) & is_trending & is_strong_hist
    raw_bear_triangle = (macd_line.shift(1) >= 0) & (macd_line < 0) & is_trending & is_strong_hist
    marker_kind = pd.Series("", index=close.index, dtype="object")
    marker_kind[fade_buy.fillna(False)] = "MRT_BUY"
    marker_kind[fade_sell.fillna(False)] = "MRT_SELL"
    marker_kind[(marker_kind == "") & raw_bull_triangle.fillna(False)] = "TREND_BULL"
    marker_kind[(marker_kind == "") & raw_bear_triangle.fillna(False)] = "TREND_BEAR"

    bull_triangle_strong = marker_kind == "TREND_BULL"
    bear_triangle_strong = marker_kind == "TREND_BEAR"
    # Legacy weak-triangle helper retained for older saved scanners; it is not displayed by the Pine v5 default script.
    bull_triangle_weak = (macd_line.shift(1) <= 0) & (macd_line > 0) & is_trending & (~is_strong_hist.fillna(False)) & (marker_kind == "")
    bear_triangle_weak = (macd_line.shift(1) >= 0) & (macd_line < 0) & is_trending & (~is_strong_hist.fillna(False)) & (marker_kind == "")
    bull_circle = (hist.shift(1) <= 0) & (hist > 0) & is_trending
    bear_circle = (hist.shift(1) >= 0) & (hist < 0) & is_trending
    bull_diamond = is_strong_hist & (hist > 0) & is_trending
    bear_diamond = is_strong_hist & (hist < 0) & is_trending

    adx_rising = adx_val > adx_val.shift(1)
    hist_growing = hist_abs > hist_abs.shift(1)
    slope_norm = (ema_slope.abs() * 100.0).clip(upper=25.0)
    adx_component = ((adx_val - (adx_thr - 5.0)) / 15.0 * 35.0).clip(lower=0.0, upper=35.0)
    slope_component = (slope_norm / 25.0 * 25.0).clip(lower=0.0, upper=25.0)
    hist_component = ((hist_abs / hist_thresh.where(hist_thresh != 0)).clip(upper=2.0).fillna(0.0) / 2.0 * 25.0)
    accel_component = (adx_rising.astype(float) * 7.5) + (hist_growing.astype(float) * 7.5)
    regime_score = (adx_component + slope_component + hist_component + accel_component).clip(lower=0.0, upper=100.0)

    result = {
        "tf": tf,
        "atr": atrv,
        "slow_ema": slow_ema,
        "fast_ema": _ema(close, fast_len),
        "params": params,
        "close": close,
        "adx": adx_val,
        "adx_threshold": adx_thr,
        "adx_rising": adx_rising,
        "trending": is_trending,
        "ema_slope": ema_slope,
        "rsi": rsi_val,
        "rsi_ema": rsi_ema_val,
        "rsidiff": rsi_diff,
        "hist": hist,
        "hist_threshold": hist_thresh,
        "hist_growing": hist_growing,
        "macd": macd_line,
        "signal": signal_line,
        "strong_hist": is_strong_hist,
        "regime": regime,
        "score": regime_score,
        "bull_triangle_strong": bull_triangle_strong,
        "bear_triangle_strong": bear_triangle_strong,
        "bull_triangle_weak": bull_triangle_weak,
        "bear_triangle_weak": bear_triangle_weak,
        "bull_circle": bull_circle,
        "bear_circle": bear_circle,
        "bull_diamond": bull_diamond,
        "bear_diamond": bear_diamond,
        "bull_fade_arrow": fade_buy,
        "bear_fade_arrow": fade_sell,
        "marker_kind": marker_kind,
    }
    return result

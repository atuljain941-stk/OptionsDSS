"""Shared option models with explicit legacy day-count and rounding conventions."""
import math
from functools import lru_cache

@lru_cache(maxsize=32768)
def calendar_price(S: float, K: float, T_days: int, iv_pct: float, is_call: bool) -> float:
    try:
        T = max(float(T_days), 1.0) / 365.0
        sig = max(float(iv_pct or 20.0) / 100.0, 0.05)
        sqt = math.sqrt(T)
        d1 = (math.log(S / K) + 0.5 * sig * sig * T) / (sig * sqt)
        d2 = d1 - sig * sqt

        def cdf(x: float) -> float:
            return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))

        if is_call:
            return round(max(0.01, S * cdf(d1) - K * cdf(d2)), 2)
        return round(max(0.01, K * cdf(-d2) - S * cdf(-d1)), 2)
    except Exception:
        intrinsic = max(0.0, (S - K) if is_call else (K - S))
        return round(max(0.05, intrinsic + 0.20), 2)


@lru_cache(maxsize=32768)
def calendar_delta(S: float, K: float, T_days: int, iv_pct: float, is_call: bool) -> float:
    try:
        T = max(float(T_days), 1.0) / 365.0
        sig = max(float(iv_pct or 20.0) / 100.0, 0.05)
        d1 = (math.log(S / K) + 0.5 * sig * sig * T) / (sig * math.sqrt(T))
        cdf = 0.5 * (1.0 + math.erf(d1 / math.sqrt(2.0)))
        return round(cdf if is_call else cdf - 1.0, 3)
    except Exception:
        return 0.5 if is_call else -0.5


@lru_cache(maxsize=32768)
def trading_price(S: float, K: float, T_days: int, iv_pct: float, is_call: bool) -> float:
    """Black-Scholes approximate price."""
    try:
        T = max(T_days, 1) / 252.0
        sig = max(iv_pct / 100.0, 0.05)
        sqT = math.sqrt(T)
        d1 = (math.log(S / K) + 0.5 * sig * sig * T) / (sig * sqT)
        d2 = d1 - sig * sqT

        def cdf(x):
            t = 1 / (1 + 0.2316419 * abs(x))
            poly = t * (0.319381530 + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429))))
            p = 1 - 0.3989422803 * math.exp(-0.5 * x * x) * poly
            return p if x >= 0 else 1 - p

        if is_call:
            return max(0.01, round(S * cdf(d1) - K * cdf(d2), 2))
        else:
            return max(0.01, round(K * cdf(-d2) - S * cdf(-d1), 2))
    except Exception:
        intrinsic = max(0.0, S - K if is_call else K - S)
        return max(0.05, round(intrinsic + 0.5, 2))


@lru_cache(maxsize=32768)
def gex_gamma(S, K, T_days, iv, r=0.0):
    """Black-Scholes gamma at a given strike."""
    if T_days <= 0 or iv <= 0 or S <= 0 or K <= 0:
        return 0.0
    T = max(T_days / 262.0, 1/262.0)  # Subhadip Method: T = biz_days/262, r=0
    v = iv / 100.0
    d1 = (math.log(S / K) + 0.5 * v * v * T) / (v * math.sqrt(T))
    phi_d1 = math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi)
    return phi_d1 / (S * v * math.sqrt(T))



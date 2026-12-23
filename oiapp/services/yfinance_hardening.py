# oiapp/services/yfinance_hardening.py
"""Install the Tastytrade-first adapter once; keep native Yahoo history intact.

price_fallback bounds Yahoo concurrency, caching and failure retries. Broker
transport guards allow its scoped chart/cookie GETs only. Legacy retry helpers
below remain available but are not installed (no hidden exponential waits).
"""
from __future__ import annotations

import os
import threading
import time

_installed = False
_install_lock = threading.Lock()


def install() -> bool:
    global _installed
    with _install_lock:
        if _installed:
            return False
        from .tasty_market import install as install_tasty_adapter
        install_tasty_adapter()
        _installed=True
        print('[market_data] Tastytrade-first adapter installed; scoped Yahoo price/candle fallback available')
        return True


def _patch_crumb_retry() -> None:
    from yfinance.data import YfData
    from yfinance.exceptions import YFRateLimitError

    if getattr(YfData._get_crumb_basic, "_oiapp_patched", False):
        return

    original = YfData._get_crumb_basic
    max_attempts = 4
    base_delay = 1.0

    def patched(self, timeout=30):
        last_exc = None
        for attempt in range(max_attempts):
            try:
                return original(self, timeout=timeout)
            except YFRateLimitError as e:
                last_exc = e
                if attempt < max_attempts - 1:
                    delay = base_delay * (2 ** attempt)
                    print(f"[yfinance_hardening] rate-limited fetching crumb "
                          f"(attempt {attempt + 1}/{max_attempts}), retrying in {delay:.0f}s")
                    time.sleep(delay)
        raise last_exc

    patched._oiapp_patched = True
    YfData._get_crumb_basic = patched


def _patch_global_throttle() -> None:
    from yfinance.data import YfData

    if getattr(YfData._make_request, "_oiapp_patched", False):
        return

    original = YfData._make_request
    min_interval = float(os.environ.get("OIAPP_YF_MIN_INTERVAL_SEC", "0.15"))
    lock = threading.Lock()
    state = {"last_call": 0.0}

    def patched(self, *args, **kwargs):
        with lock:
            now = time.monotonic()
            wait = min_interval - (now - state["last_call"])
            if wait > 0:
                time.sleep(wait)
            state["last_call"] = time.monotonic()
        return original(self, *args, **kwargs)

    patched._oiapp_patched = True
    YfData._make_request = patched



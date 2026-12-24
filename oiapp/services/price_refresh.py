"""Shared bounded price workers and a deadline inherited by provider adapters."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from threading import BoundedSemaphore
from time import monotonic

_deadline = ContextVar('price_refresh_deadline', default=None)
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='price-refresh')
_slots = BoundedSemaphore(2)


@contextmanager
def budget(until):
    previous = _deadline.get()
    token = _deadline.set(min(previous,until) if previous is not None else until)
    try:
        yield
    finally:
        _deadline.reset(token)


def remaining():
    until = _deadline.get()
    return None if until is None else max(0,until-monotonic())


def histories(symbols, fetch):
    """No unbounded queue or executor shutdown wait after a request expires.

    At most two provider calls run across overlapping refreshes. Calls already
    inside a provider can finish under their network timeout; their slots stay
    reserved, so later requests cannot accumulate more workers behind them.
    """
    names = list(dict.fromkeys(symbols))
    until = _deadline.get()
    until = until if until is not None else monotonic()+90
    frames, errors, pending = {}, {}, {}
    position = 0

    def collect(done):
        from .price_fallback import error_note
        for future in done:
            symbol = pending.pop(future)
            try:
                frame = future.result()
                if frame is None or frame.empty:
                    raise ValueError('No provider candles')
                frames[symbol] = frame
            except Exception as exc:
                errors[symbol] = error_note(exc)

    while position<len(names) or pending:
        collect({f for f in pending if f.done()})
        left = until-monotonic()
        if left<=0:
            break
        while position<len(names) and len(pending)<2:
            # A different refresh may own both slots. Never queue more work.
            if not _slots.acquire(timeout=0):
                break
            if monotonic()>=until:
                _slots.release()
                break
            symbol = names[position]
            context = copy_context()
            try:
                future = _pool.submit(context.run, fetch, symbol)
            except Exception:
                _slots.release()
                raise
            future.add_done_callback(lambda completed:_slots.release())
            pending[future] = symbol
            position += 1
        if pending:
            done, _ = wait(pending, timeout=max(0,min(.1,until-monotonic())), return_when=FIRST_COMPLETED)
            collect(done)
        elif position<len(names):
            # Wait briefly for global capacity without occupying an extra worker.
            if _slots.acquire(timeout=max(0,min(.05,until-monotonic()))):
                _slots.release()
    collect({f for f in pending if f.done()})
    for future,symbol in pending.items():
        future.cancel()
        errors[symbol] = 'Provider did not finish before the refresh deadline'
    errors.update({s:'Refresh time budget exceeded before fetch' for s in names[position:]})
    return frames,errors

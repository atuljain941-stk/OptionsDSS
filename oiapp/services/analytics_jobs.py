import threading
from datetime import datetime
_lock = threading.Lock()
_jobs = {}
_active = False

def status(watchlist):
    with _lock:
        return dict(_jobs.get(watchlist, {"running":False,"message":"Not run"}))

def start(watchlist, blocking=False):
    global _active
    with _lock:
        if _active:
            return {"ok":False,"error":"An analytics computation is already running"}
        _active=True
        _jobs[watchlist]={"running":True,"message":"Computing OI, flow and IV summaries"}
    def run():
        global _active
        try:
            from scripts.precompute_options_analytics import compute
            compute(watchlist)
            result={"ok":True,"message":"Computation finished"}
        except Exception as exc:
            result={"ok":False,"message":str(exc)}
        finally:
            with _lock:
                _jobs[watchlist]=dict(result,running=False,finished=datetime.now().isoformat())
                _active=False
    if blocking:
        run()
        return status(watchlist)
    threading.Thread(target=run,daemon=True).start()
    return {"ok":True,"running":True}

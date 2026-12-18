"""Isolated scheduler tests using a temporary database and no network."""
from unittest.mock import patch, MagicMock
import unittest
import pandas as pd
from radar_regression import r, tmp, NOW, unified_scheduler as sched
from oiapp.services import etf_execution as etf, job_registry as jobs

class Budget(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert str(r.DB_PATH).startswith(tmp.name)
        with patch.object(sched,'register'):
            r.install()

    def setUp(self):
        jobs.set_global_pause(True)
        jobs.set_enabled(r.KEY,True)
        jobs.set_enabled("reversal_monitor",True)
        etf.configure(dict(enabled=True,telegram=False))
        self.addCleanup(jobs._running.clear)

    def test_opt_in_and_reset(self):
        self.assertFalse(jobs.is_enabled(etf.KEY))
        etf.configure(dict(enabled=True,telegram=False,etf_only=True))
        self.assertTrue(jobs.is_globally_paused())
        self.assertTrue(etf.view(NOW)['enabled'])
        for key in (r.KEY,'reversal_monitor','signal_notifier','another'):
            self.assertFalse(jobs.is_enabled(key))
        jobs.set_enabled(etf.KEY,False)
        jobs.set_enabled(etf.KEY,True)
        self.assertFalse(jobs.is_enabled(etf.KEY))
        etf.configure(dict(enabled=True,telegram=False,etf_only=True))
        jobs.set_global_pause(False)
        self.assertTrue(jobs.is_enabled(r.KEY))
        self.assertTrue(jobs.is_enabled('reversal_monitor'))
        jobs.set_global_pause(True)
        self.assertFalse(jobs.is_enabled(etf.KEY))

    def test_reject_stale_form(self):
        jobs.set_global_pause(False)
        before=etf.view(NOW)
        with self.assertRaises(ValueError):
            etf.configure(dict(enabled=True,telegram=True,etf_only=True))
        self.assertEqual(before,etf.view(NOW))

    def test_capacity(self):
        jobs.set_global_pause(False)
        fake={str(i):dict(fn=MagicMock(),interval_seconds=15,last_run=0,running=False,low_priority=False) for i in range(100)}
        with patch.object(sched,'_jobs',fake),patch.object(sched,'_get_executor') as pool,patch.object(jobs,'_conn',wraps=jobs._conn) as conn:
            sched._dispatch_once(NOW.timestamp())
            self.assertEqual(conn.call_count,1)
            for _ in range(20):
                sched._dispatch_once(NOW.timestamp())
            self.assertEqual(pool.return_value.submit.call_count,2)
            self.assertFalse(jobs.run_now(etf.KEY)['ok'])
            jobs.set_global_pause(True)
            for call in pool.return_value.submit.call_args_list:
                fn,*args=call.args
                fn(*args)
            self.assertFalse(jobs._running)
            self.assertFalse(any(job['fn'].called for job in fake.values()))

    def test_manual_duplicate(self):
        with patch.object(jobs.threading,'Thread') as thread:
            self.assertTrue(jobs.run_now(etf.KEY)['ok'])
            self.assertFalse(jobs.run_now(etf.KEY)['ok'])
            self.assertEqual(thread.call_count,1)

    def test_buckets(self):
        stamp=NOW.timestamp()
        cal=pd.DataFrame(dict(market_close=[NOW.replace(hour=13)]),index=[pd.Timestamp(NOW.date())])
        with patch.object(etf,'schedule_for',return_value=cal),patch.object(etf,'_completed_bucket',None):
            self.assertFalse(etf.ready(stamp-3600))
            self.assertTrue(etf.ready(stamp))
            self.assertFalse(etf.ready(stamp+4*3600))
            etf._completed_bucket=int(stamp)//120
            self.assertFalse(etf.ready(stamp+30))
            self.assertTrue(etf.ready(stamp+120))

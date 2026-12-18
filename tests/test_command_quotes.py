"""Offline, deterministic Yahoo batch and cache tests."""
from datetime import datetime
import unittest
from unittest.mock import patch
import pandas as pd
from oiapp.services import command_quotes as q


class Quotes(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026,12,18,8,42,15,tzinfo=q.ET)
        self.cache = q.QuoteCache()
        self.minute = pd.DataFrame({(s,"Close"):[101.,105.,None] for s in q.MARKETS},
                                   index=pd.date_range("2026-12-18 13:41",periods=3,freq="min",tz="UTC"))
        self.days = pd.DataFrame({(s,"Close"):[90.,95.,98.,99.,100.,104.] for s in q.MARKETS},
                                 index=pd.bdate_range(end="2026-12-18",periods=6))

    def test_premarket_and_batch_reuse(self):
        with patch.object(q,"datetime",wraps=datetime) as dt,patch.object(q,"yf") as yf:
            dt.now.return_value=self.now
            yf.download.side_effect=[self.minute,self.days]
            result=self.cache.read()
            self.assertEqual(self.cache.read(),result)
            self.assertEqual(yf.download.call_count,2)
            call=yf.download.call_args_list[0]
            self.assertEqual(call.args[0],list(q.MARKETS))
            self.assertTrue(call.kwargs["prepost"])
            self.assertEqual(call.kwargs["interval"],"1m")
            self.assertEqual(len(result["quotes"]),7)
            for x in result["quotes"]:
                self.assertTrue(x["recent"])
                self.assertEqual(x["stamp"],"2026-12-18T08:42:00-05:00")
                self.assertEqual((x["price"],x["d1"],x["d5"]),(105.,5.,16.67))

    def test_partial_and_failure(self):
        with patch.object(q,"datetime",wraps=datetime) as dt,patch.object(q,"yf") as yf:
            dt.now.return_value=self.now
            yf.download.side_effect=[self.minute.drop(columns="^VIX",level=0),self.days,None]
            result = {row["symbol"]:row for row in self.cache.read()["quotes"]}
            self.assertEqual(result["^VIX"]["source"],"daily")
            self.assertFalse(result["^VIX"]["recent"])
            self.assertTrue(result["SPY"]["recent"])
            self.cache.next_refresh=0
            again=self.cache.read()
            self.assertFalse(any(x["recent"] for x in again["quotes"]))
            self.assertEqual(again["quotes"][0]["price"],105.)
            self.assertEqual(yf.download.call_count,3)

    def test_ignore_future_and_stale(self):
        with patch.object(q,"datetime",wraps=datetime) as dt:
            dt.now.return_value=self.now
            bars=pd.Series([90.,999.],index=pd.DatetimeIndex(["2026-12-17 16:00","2026-12-18 08:43"],tz=q.ET))
            self.cache.update({"SPY":bars},self.now)
            with self.cache.lock,patch.object(q,"fetch") as fetch:
                data=self.cache.read()
                fetch.assert_not_called()
            self.assertTrue(data["loading"])
            self.assertFalse(data["quotes"][0]["recent"])
            self.assertEqual(data["quotes"][0]["price"],90.)

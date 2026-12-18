"""Isolated Command Center OI checks. Run with unittest discover -s tests -p command_oi_regression.py."""
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch
import pandas as pd

_tmp = tempfile.TemporaryDirectory()
os.environ["OIAPP_DB_PATH"] = _tmp.name+"/isolated.db"
from oiapp.services import command_oi as oi
from oiapp.services.delta_flow import ET

DAYS = ["2026-12-16","2026-12-17","2026-12-18","2026-12-21"]
NOW = datetime(2026,12,21,9,tzinfo=ET)


class Levels(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.executescript("""
            CREATE TABLE options(symbol,date,fetch_ts,expiration,type,strike,oi,data_source);
            CREATE TABLE price_cache(symbol,date,close);
            INSERT INTO price_cache VALUES ('SPY','2026-12-18',100);
        """)
        schedule = pd.DataFrame(dict(market_close=[datetime.fromisoformat(day).replace(hour=16,tzinfo=ET)
                                                   for day in DAYS]),index=pd.to_datetime(DAYS))
        calendar = patch.object(oi,"schedule_for",return_value=schedule)
        calendar.start()
        self.addCleanup(calendar.stop)

    def add(self,day,k,n,side="call",expiry=DAYS[-1],provider="tastytrade",clock="16:00"):
        self.c.execute("INSERT INTO options VALUES(?,?,?,?,?,?,?,?)",
                       ("SPY",DAYS[day],DAYS[day]+"T"+clock,expiry,side,k,n,provider))

    def read(self,**kwargs):
        return oi.overview(self.c,NOW,**kwargs)["items"][0]

    def test_adjacent_sessions_and_reductions(self):
        for k,side,a,b in [(101,"call",100,500),(102,"call",200,100),(99,"put",50,90),
                           (98,"put",90,10),(105,"call",5,900),(100,"put",20,20)]:
            self.add(2,k,a,side)
            self.add(3,k,b,side)
        self.c.execute("PRAGMA query_only=ON")
        result = self.read()
        self.assertEqual(result["before"],DAYS[2])
        self.assertEqual(result["totals"],dict(c=1195,p=-40))
        self.assertEqual([result[k][0]["strike"] for k in ("above","below","call_drop","put_drop")],
                         [101,99,102,98])
        self.assertEqual(len(result["rows"]),5)

    def test_prior_and_fallback(self):
        self.add(1,101,10)
        self.add(2,101,90)
        self.assertTrue(self.read()["prior"])
        self.add(3,101,60)
        self.assertEqual(self.read()["totals"]["c"],-30)
        self.assertEqual(self.read(mode="prior")["totals"]["c"],80)

    def test_partial_and_expired(self):
        self.add(2,101,20)
        self.add(3,102,20)
        self.add(2,102,30,provider="other")
        self.add(2,103,50,expiry=DAYS[2])
        self.add(3,103,10,expiry=DAYS[2])
        self.assertIn("error",self.read())
        self.add(3,101,0)
        result = self.read()
        self.assertEqual(result["totals"]["c"],-20)
        self.assertEqual(result["possible"],2)
        self.assertEqual(result["matched"],1)
        self.assertFalse(result["above"])

    def test_no_double_count(self):
        for i in (2,3):
            self.add(i,101,i*50,provider="other")
            self.add(i,101,500,clock="09:00")
            self.add(i,101,i*10)
            self.add(i,101,7*i,expiry="2026-12-24",clock="15:00")
        self.assertEqual(self.read()["totals"]["c"],17)
        self.assertEqual(self.read(horizon=0)["totals"]["c"],10)
        self.add(3,101,90)
        self.assertEqual(self.read(horizon=0)["totals"]["c"],50)

    def test_missing_per_symbol(self):
        self.add(2,99,90,"put")
        self.add(3,99,90,"put")
        items = oi.overview(self.c,NOW)["items"]
        self.assertEqual([x["symbol"] for x in items],["SPY","QQQ","IWM"])
        self.assertFalse(items[0]["below"])
        self.assertIn("error",items[1])
        self.assertIn("error",items[2])

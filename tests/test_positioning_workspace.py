import sqlite3
import unittest
from oiapp.services.positioning_workspace import _cell, _model_greeks, _reference_spot, _years_to_expiry
from oiapp.services.positioning_readout import analyze


class PositioningWorkspaceTests(unittest.TestCase):
    def test_provider_first(self):
        c = _cell("p", 100, 100, -.4, .02, 100, .2, "snapshot", .1)
        self.assertEqual(c["delta_source"], "provider")
        self.assertEqual(c["gamma_source"], "provider")
        self.assertAlmostEqual(c["delta"], -400000)
        self.assertAlmostEqual(c["gamma"], -20000)

    def test_model_and_missing_inputs(self):
        c = _cell("c", 100, 100, None, None, 100, .2, "snapshot", .1)
        self.assertEqual(c["delta_source"], "model")
        self.assertGreater(c["gamma"], 0)
        for source in ("missing", "prior_close_reference"):
            c = _cell("c", 100, 100, None, None, 100, .2, source, .1)
            self.assertIsNone(c["gamma"])
            self.assertIsNone(c["delta"])
        self.assertEqual(_model_greeks(100,100,None,.1,"c"), (None,None))

    def test_same_day_expiry(self):
        self.assertGreater(_years_to_expiry("2026-12-16","2026-12-16T09:30:00-05:00"),0)
        self.assertIsNone(_years_to_expiry("2026-12-16","2026-12-16T16:01:00-05:00"))

    def test_reference_never_uses_future(self):
        con=sqlite3.connect(":memory:")
        con.execute("CREATE TABLE options(symbol,date,underlying,fetch_ts)")
        con.execute("CREATE TABLE price_cache(symbol,date,close)")
        con.execute("INSERT INTO options VALUES('QQQ','2026-12-16',640,'2026-12-16T10:00:00')")
        con.execute("INSERT INTO price_cache VALUES('QQQ','2026-12-15',630)")
        con.execute("INSERT INTO price_cache VALUES('QQQ','2026-12-16',650)")
        self.assertEqual(_reference_spot(con,"QQQ","2026-12-16","2026-12-16T09:30:00",[]),(630,"prior_close_reference"))
        con.close()

    def test_readout_does_not_infer_put_selling(self):
        exp="2026-12-18"; old="2026-12-15"; now="2026-12-16"
        cell=lambda oi: {"oi":oi,"gamma":None,"delta":None}
        snapshots={(exp,old):{("p",95):cell(100)},(exp,now):{("p",95):cell(200),("c",105):cell(300)}}
        cov={m:{"available":0,"total":2} for m in ("gamma","delta")}
        a=analyze(snapshots,[exp],now,old,{"spot":100},cov,{})
        self.assertIn("Unconfirmed",a["bias"])
        self.assertEqual(a["matched_contracts"],1)
        self.assertEqual(a["additions"]["p"][0]["value"],100)
        self.assertEqual(a["additions"]["c"],[])


if __name__ == "__main__":
    unittest.main()

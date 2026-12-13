import unittest
from oiapp.services.momentum_engine import momentum_score
from oiapp.services.mrt_positioning import summarize

class MomentumPositioningTests(unittest.TestCase):
    def evidence(self, support="build", opposite="stable"):
        return {"windows":{"event":{"support":{"state":support},"opposite":{"state":opposite}},"5":{"support":{"state":support},"opposite":{"state":opposite}}},"migration":{k:{"shift":0} for k in ("oi","gamma","delta")}}
    def check(self,support,opposite,fresh=True,contradiction=False):
        return momentum_score(self.evidence(support,opposite),"bullish",2,{"confirmation":not contradiction,"contradiction":contradiction},"aligned",65,fresh)["qualified"]
    def test_build_or_unwind(self):
        self.assertTrue(self.check("build","stable"))
        self.assertTrue(self.check("stable","unwind"))
    def test_stable_only(self):
        self.assertFalse(self.check("stable","stable"))
        self.assertTrue(self.check("stable","stable",False))
    def test_adverse(self):
        self.assertFalse(self.check("unwind","build"))
        self.assertFalse(self.check("build","unwind",contradiction=True))
    def test_event_requires_post_event_snapshot(self):
        rows={("p",100):(2000,.02,.3),("c",105):(2000,.02,.3)}
        e=summarize([("2026-12-09",rows),("2026-12-10",rows)],105,"p","c",100,100,5,"2026-12-10")
        self.assertNotIn("event",e["windows"])

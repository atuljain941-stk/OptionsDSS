import unittest
from oiapp.services.mrt_positioning import summarize, score

class MRTPositioningTest(unittest.TestCase):
    def fixture(self, put=5000, call=3000):
        old={("p",160):(5000,.03,.4),("c",165):(5000,.02,.4)}
        new={("p",160):(put,.03,.4),("c",165):(call,.02,.4)}
        return [(str(i),old) for i in range(5)]+[("5",new)]

    def test_crm_like_stable_put_call_unwind(self):
        e=summarize(self.fixture(),164.55,"p","c",155,163,10)
        self.assertEqual(e["windows"]["5"]["support"]["state"],"stable")
        self.assertEqual(e["windows"]["5"]["opposite"]["state"],"unwind")
        self.assertTrue(score(e,"bullish",10)["qualified"])

    def test_put_unwind_rejected(self):
        e=summarize(self.fixture(3000),164.55,"p","c",155,163,10)
        self.assertFalse(score(e,"bullish",10)["qualified"])

    def test_missing_history_rejected(self):
        e=summarize(self.fixture()[-1:],164.55,"p","c",155,163,10)
        self.assertFalse(score(e,"bullish",10)["qualified"])

    def test_bearish_mirror(self):
        history=[(day,{("c" if s=="p" else "p",330-k):v for (s,k),v in rows.items()}) for day,rows in self.fixture()]
        e=summarize(history,165.45,"c","p",167,175,10)
        self.assertTrue(score(e,"bearish",10)["qualified"])

if __name__=="__main__":
    unittest.main()

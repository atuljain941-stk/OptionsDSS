import unittest
import pandas as pd
from oiapp.services.impulse_cisd import config, impulses, entry_state

def bars(rows):
    return pd.DataFrame(rows,columns=["Open","High","Low","Close"],index=pd.date_range("2026-12-15 14:30",periods=len(rows),freq="h",tz="UTC")).assign(Volume=1000)

class CISDTests(unittest.TestCase):
    def setUp(self):
        self.c=config({})
        self.imp=dict(direction="bullish",impulse_tf="1d",impulse_start="2026-12-09",impulse_end="2026-12-14",high=120.,low=100.)
        self.seq=[(112,113,109,110),(110,111,108,109),(109,113,108.5,112.5)]

    def test_first_open_and_close_confirmation(self):
        watch=entry_state(self.imp,bars(self.seq[:2]),"1h",self.c)
        self.assertEqual(watch["stage"],"CISD watch")
        self.assertEqual(watch["level"],112)
        result=entry_state(self.imp,bars(self.seq),"1h",self.c)
        self.assertEqual(result["stage"],"Confirmed")
        self.assertEqual(result["entry"],112.5)
        self.assertEqual(result["stop"],108)
        self.assertEqual(result["target"],120)
        self.assertAlmostEqual(result["rr"],7.5/4.5)

    def test_wick_not_confirmation(self):
        seq=self.seq[:2]+[(109,113,108.5,111.5)]
        self.assertEqual(entry_state(self.imp,bars(seq),"1h",self.c)["stage"],"CISD watch")

    def test_bearish_symmetry(self):
        imp={**self.imp,"direction":"bearish","high":120.,"low":100.}
        seq=[(220-o,220-l,220-h,220-c) for o,h,l,c in self.seq]
        result=entry_state(imp,bars(seq),"4h",self.c)
        self.assertEqual(result["stage"],"Confirmed")
        self.assertEqual(result["level"],108)
        self.assertEqual(result["stop"],112)
        self.assertEqual(result["target"],100)

    def test_volume_optional(self):
        result=entry_state(self.imp,bars(self.seq),"1h",config({"volume_required":True}))
        self.assertEqual(result["stage"],"Confirmed — watch only")

    def test_outcome_and_ambiguity(self):
        for row,outcome in [((113,121,112,120),"target"),((113,114,107,108),"stop"),((113,121,107,114),"ambiguous")]:
            r=entry_state(self.imp,bars(self.seq+[row]),"1h",self.c)
            self.assertEqual(r["outcome"],outcome)

    def test_deep_pullback_invalidates(self):
        r=entry_state(self.imp,bars([(112,113,106,107)]),"1h",self.c)
        self.assertEqual(r["stage"],"Invalidated")

    def test_impulse_detection(self):
        idx=pd.date_range("2026-10-01",periods=32,freq="B")
        rows=[(100,101,99,100)]*28+[(100,103,99.5,102.5),(102.5,106,102,105.5),(105.5,110,105,109.5),(109.5,109.8,106,107)]
        f=pd.DataFrame(rows,columns=["Open","High","Low","Close"],index=idx).assign(Volume=1000)
        r=impulses(f,"1d",self.c)
        self.assertTrue(any(x["direction"]=="bullish" and x["high"]==110 for x in r))

if __name__=="__main__":unittest.main()

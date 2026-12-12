import unittest
from oiapp.services.delta_flow import classify, signed_delta, point_in_time, ema


class DeltaFlowTests(unittest.TestCase):
    def test_signs(self):
        for kind, delta in [('call', .5), ('put', -.5)]:
            for sign in (1, -1):
                self.assertEqual(signed_delta(sign, 2, 100, delta, 500, kind),
                                 sign * delta * 100000)
    def test_unknown(self):
        self.assertEqual(classify(None, 1.5, 1, 2), (None, 'midpoint'))
        self.assertEqual(classify(None, 2, 1, 2), (1, 'quote_edge'))
        self.assertIsNone(signed_delta(None, 2, 100, .5, 500, 'call'))
        self.assertIsNone(signed_delta(1, 2, 100, .5, 500, 'put'))
    def test_causal(self):
        self.assertEqual(point_in_time([(10, 1), (12, 2)], 11, 2), 1)
        self.assertIsNone(point_in_time([(10, 1)], 20, 2))
    def test_ema(self):
        self.assertEqual(ema([10, 12, 14], 3), [10, 11, 12.5])


if __name__ == '__main__':
    unittest.main()

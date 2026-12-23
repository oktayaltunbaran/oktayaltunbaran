"""K3 (orion/lab/k3.py): ilk dokunus indeksleri, ayni mumda TP+SL = SL (kotumser), ucretler, 30 gun sonu piyasa kapanisi,
short yonu, iyimser sinir."""
import unittest

from orion.lab import k3


def b(h, lo, c=100.0):
    return (0, 100.0, h, lo, c)


class TestK3(unittest.TestCase):
    def test_first_hits_long_and_short(self):
        bars = [b(100.6, 99.9), b(101.1, 98.5), b(102.1, 97.0)]
        th, sh, last, n = k3.first_hits("long", 100.0, bars, tps=(0.5, 1.0, 2.0), sls=(1.4, 3.0))
        self.assertEqual((th, sh, n), ({0.5: 0, 1.0: 1, 2.0: 2}, {1.4: 1, 3.0: 2}, 3))
        th, sh, _, _ = k3.first_hits("short", 100.0, bars, tps=(0.5, 3.0), sls=(1.0,))
        self.assertEqual((th, sh), ({0.5: 1, 3.0: 2}, {1.0: 1}))

    def test_outcome_rules(self):
        fee = 2 * k3.FEE * 100
        self.assertAlmostEqual(k3.outcome("long", 100, 1.0, 1.4, {1.0: 2}, {1.4: 3}, 100), 1.0 - fee)
        self.assertAlmostEqual(k3.outcome("long", 100, 1.0, 1.4, {1.0: 2}, {1.4: 2}, 100),
                               -1.4 - fee - k3.SLIP * 100)                       # ayni mum: SL
        self.assertAlmostEqual(k3.outcome("short", 100, 1.0, 1.4, {}, {}, 99.5), 0.5 - fee)   # sure doldu
        self.assertIsNone(k3.outcome("long", 100, 1.0, 1.4, {}, {}, None))


if __name__ == "__main__":
    unittest.main()

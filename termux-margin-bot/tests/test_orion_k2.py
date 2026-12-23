"""K2 (orion/lab/k2.py): mum doluluk sayimi [giris, cikis), giriste ayni yon sayisi, es sonuc orani, gunluk K/Z."""
import unittest

from orion.lab import k2

H = k2.TF
D0 = 1_700_000_000_000 - 1_700_000_000_000 % (24 * 3600 * 1000)


def t(side, a, b, pnl):
    return {"side": side, "entry_ts": D0 + a * H, "exit_ts": D0 + b * H, "pnl": pnl, "r": pnl / 21}


class TestK2(unittest.TestCase):
    def setUp(self):
        self.tr = [t("long", 0, 3, 10), t("long", 1, 2, -21), t("short", 1, 4, -21), t("long", 2, 5, 5)]

    def test_occupancy_half_open(self):
        occ = k2.occupancy(self.tr)
        self.assertEqual(occ[D0], (1, 0))
        self.assertEqual(occ[D0 + H], (2, 1))
        self.assertEqual(occ[D0 + 2 * H], (2, 1))     # 2. islem bu mumda kapandi, 4. acildi
        self.assertEqual(occ[D0 + 4 * H], (1, 0))
        self.assertEqual(occ[D0 + 5 * H], (0, 0))

    def test_at_entry_counts_itself_and_same_side_only(self):
        self.assertEqual(k2.at_entry(self.tr), [1, 2, 1, 2])

    def test_same_outcome_vs_independence(self):
        tr = [t("long", 0, 1, -1)] * 3 + [t("long", 5, 6, 1), t("long", 5, 6, -1), t("long", 5, 6, 1)]
        s = k2.same_outcome(tr)
        self.assertEqual((s["groups"], s["same"]), (2, 1))
        p = 2 / 6                                   # kazanma orani
        self.assertAlmostEqual(s["expected"], 2 * (p ** 3 + (1 - p) ** 3))

    def test_daily_by_exit_day_and_crowd(self):
        days = k2.daily(self.tr, k2.occupancy(self.tr))
        self.assertEqual(len(days), 1)
        self.assertAlmostEqual(days[0]["pnl"], -27.0)
        self.assertEqual((days[0]["crowd"], days[0]["n"]), (2, 4))

    def test_bucket(self):
        self.assertEqual([k2._bucket(n) for n in (1, 2, 4, 6, 9, 10)], ["1", "2", "3-4", "5-6", "7-9", ">9"])


if __name__ == "__main__":
    unittest.main()

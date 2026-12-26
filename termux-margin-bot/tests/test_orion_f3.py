"""E047 F3: olcu zamanlamasi, portfoy, maliyet, funding, bootstrap."""
import unittest

from orion.lab import f3 as F

H2, DAY, WEEK = F.H2, F.DAY, F.WEEK


def series_rows(t0, n, px=lambda i: 100.0 + i * 0.01, qv=1e9):
    return F._Rows([(t0 + i * H2, px(i), px(i), qv) for i in range(n)])


class TestFeatures(unittest.TestCase):
    def setUp(self):
        self.t = F.MONDAY0 + 10 * WEEK
        self.rows = series_rows(self.t - 400 * H2, 400 + 84 + 10)

    def test_uses_only_bars_before_t(self):
        a = F.features(self.rows, self.t)
        self.assertIsNotNone(a)
        bad = F._Rows([r if r[0] < self.t else (r[0], r[1] * 50, r[2] * 50, r[3] * 50) for r in self.rows])
        self.assertEqual(F.features(bad, self.t), a)
        # t'de biten mum (open_time t-2s) degisirse olcu degismeli (kullaniliyor)
        alt = F._Rows([r if r[0] != self.t - H2 else (r[0], r[1], r[2] * 2, r[3]) for r in self.rows])
        self.assertNotEqual(F.features(alt, self.t)["mom"][14], a["mom"][14])

    def test_momentum_and_volume(self):
        a = F.features(self.rows, self.t)
        i = 399                                    # t'de biten mum
        k = i - 14 * 12
        self.assertAlmostEqual(a["mom"][14], self.rows[i][2] / self.rows[k][2] - 1)
        self.assertAlmostEqual(a["qv"], 360 * 1e9 / 30)

    def test_gap_in_volume_window_rejected(self):
        rows = F._Rows([r for r in self.rows if r[0] != self.t - 100 * H2])
        self.assertIsNone(F.features(rows, self.t))

    def test_outcome_entry_open_exit_close(self):
        o = F.outcome(self.rows, self.t)
        self.assertEqual(o["entry"], self.rows[400][1])
        self.assertFalse(o["cut"])
        short = F._Rows(self.rows[:420])
        self.assertTrue(F.outcome(short, self.t)["cut"])


class TestBook(unittest.TestCase):
    def cell(self, n, t):
        return [{"symbol": f"C{i:02d}", "mom": {7: i, 14: i, 28: i}, "qv": 1e9, "ret": 0.01 * i,
                 "fund": 0.001, "cut": False, "bad": {7: False, 14: False, 28: False}} for i in range(n)]

    def test_quintiles_and_min_n(self):
        w = F.week_book(self.cell(20, 0), 14)
        self.assertEqual(sum(1 for v in w.values() if v > 0), 4)
        self.assertAlmostEqual(sum(w.values()), 0.0)
        self.assertAlmostEqual(sum(abs(v) for v in w.values()), 1.0)
        self.assertIn("C19", w)
        self.assertLess(w["C00"], 0)
        self.assertIsNone(F.week_book(self.cell(14, 0), 14))

    def test_series_costs_and_funding(self):
        t0 = F.MONDAY0
        data = {"cells": {t0: self.cell(20, t0), t0 + WEEK: self.cell(20, t0 + WEEK)}}
        s = F.series(data, [t0, t0 + WEEK], 14, cost=0.001)
        self.assertAlmostEqual(s[0]["turn"], 1.0)
        self.assertAlmostEqual(s[1]["turn"], 0.0)                      # ayni defter: devir yok
        gl = 0.5 * (0.16 + 0.17 + 0.18 + 0.19) / 4
        gs = -0.5 * (0.00 + 0.01 + 0.02 + 0.03) / 4
        self.assertAlmostEqual(s[0]["gross"], gl + gs)
        self.assertAlmostEqual(s[0]["fund"], 0.0)                      # long oder, short alir: esit oran -> 0
        self.assertAlmostEqual(s[0]["net"], gl + gs - 0.001)
        self.assertAlmostEqual(s[1]["net"], gl + gs - 0.001 * 1.0)     # son haftada kapanis maliyeti

    def test_block_ci_and_pearson(self):
        ci = F.block_ci([0.01] * 40)
        self.assertAlmostEqual(ci[0], 0.01)
        self.assertAlmostEqual(F.pearson([1, 2, 3], [2, 4, 6]), 1.0)
        self.assertIsNone(F.pearson([1, 1, 1], [1, 2, 3]))

    def test_mondays_inside_window(self):
        ws = F.mondays(F.MONDAY0 + DAY, F.MONDAY0 + 5 * WEEK)
        self.assertEqual(ws[0], F.MONDAY0 + WEEK)
        self.assertTrue(all(t + WEEK <= F.MONDAY0 + 5 * WEEK for t in ws))


if __name__ == "__main__":
    unittest.main()


class TestQuarters(unittest.TestCase):
    """Denetci bulgusu: ceyrek toplami ana seriden alinmali, her ceyrekte seri yeniden kurulmamali."""

    def test_quarters_sum_main_series_without_extra_costs(self):
        from orion.lab import walkforward as W
        cell = [{"symbol": f"C{i:02d}", "mom": {7: i, 14: i, 28: i}, "qv": 1e9, "ret": 0.0, "fund": 0.0,
                 "cut": False, "bad": {7: False, 14: False, 28: False}} for i in range(20)]
        weeks = F.mondays(W.VALID[0], W.VALID[1])
        data = {"cells": {t: cell for t in weeks}}
        rows = F.series(data, weeks, 14, cost=0.001)
        q = F.quarters(rows)
        self.assertAlmostEqual(sum(q), sum(r["net"] for r in rows))
        self.assertAlmostEqual(q[0], -0.001)          # yalniz ilk giris
        self.assertAlmostEqual(sum(q[1:5]), 0.0)      # degismeyen defter: ara ceyreklerde maliyet yok
        self.assertAlmostEqual(q[5], -0.001)          # yalniz son kapanis

"""K1 (orion/lab/k1.py) + Policy.log_skips: kayit sonucu degistirmez, her sinyalin tam bir kaderi olur, nedenler dogru,
tek basina R ve en iyi %10 payi, gun-kume guven araligi."""
import unittest

from orion.lab import k1
from orion.lab import labels as L
from orion.lab import portfolio as P
from tests.test_orion_portfolio import DAY, H2, POL, T0, sig


def run(sigs, **kw):
    return P.simulate(sigs, P.Policy(**{**POL.__dict__, **kw}))


class TestSkipLog(unittest.TestCase):
    def mixed(self):
        s = [sig(f"C{i}", T0, adx=float(i)) for i in range(12)]                       # 3 slot_adx
        s += [sig("R", T0 + H2, adx=99.0, reason=L.REJECTED)]                         # slot_dolu (9 acik)
        s += [sig("A", T0 + 10 * H2, exit_after=3), sig("A", T0 + 11 * H2), sig("A", T0 + 13 * H2)]
        s += [sig(f"L{i}", T0 + 20 * H2 + i * H2, exit_after=0, pnl=-1.0) for i in range(6)]
        s += [sig("S", T0 + 27 * H2, exit_after=0), sig("Q", T0 + 3 * DAY, reason=L.REJECTED)]
        return s

    def test_logging_does_not_change_result(self):
        a, b = run(self.mixed()), run(self.mixed(), log_skips=True)
        self.assertEqual(a.trades, b.trades)
        self.assertEqual((a.equity, a.skipped_slots, a.skipped_guard, a.skipped_held, a.rejected),
                         (b.equity, b.skipped_slots, b.skipped_guard, b.skipped_held, b.rejected))
        self.assertEqual((a.skips, a.taken), ([], []))

    def test_every_signal_has_exactly_one_fate(self):
        sigs = self.mixed()
        r = run(sigs, log_skips=True, min_equity=0)
        fate = k1.fates(r)
        self.assertEqual(len(r.skips) + len(r.taken), len(sigs))
        self.assertEqual(set(fate), {id(s) for s in sigs})
        by = {}
        for s in sigs:
            by.setdefault(fate[id(s)], []).append(s.symbol)
        self.assertEqual(sorted(by["slot_adx"]), ["C0", "C1", "C2"])
        self.assertEqual(by["slot_dolu"], ["R"])
        self.assertEqual(by["acik"], ["A"])
        self.assertEqual(by["ayni_mum"], ["A"])
        self.assertEqual(by["seri"], ["S"])
        self.assertEqual(by["red"], ["Q"])
        self.assertEqual(len(by["alindi"]), len(r.trades))

    def test_tabulate_top_share(self):
        sigs = [sig(f"C{i}", T0 + i * DAY, pnl=21.0 * i) for i in range(10)]
        fate = {id(s): ("alindi" if i < 5 else "seri") for i, s in enumerate(sigs)}
        t = k1.tabulate(sigs, fate, 0, 2 ** 62, cut=9.0)
        self.assertEqual((t["seri"]["n"], t["seri"]["top"], t["alindi"]["top"]), (5, 1, 0))
        self.assertAlmostEqual(t["alindi"]["mean_r"], 2.0)
        self.assertEqual(k1.solo_r(sig("X", T0, reason=L.REJECTED)), None)
        self.assertAlmostEqual(k1.solo_r(sig("X", T0, pnl=21.0, funding=-2.1)), 0.9)

    def test_day_cluster_ci_wider_than_iid_for_correlated_days(self):
        days = {d: [1.0] * 10 if d % 2 else [-1.0] * 10 for d in range(20)}   # gun icinde tam es hareket
        lo, hi = k1.boot_ci(days)
        self.assertLess(lo, -0.2)
        self.assertGreater(hi, 0.2)


if __name__ == "__main__":
    unittest.main()

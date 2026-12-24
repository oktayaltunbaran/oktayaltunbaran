"""U1 (docs/orion/USTA_PROMPT.md): F1 ek bacak (piramit) yolu + portfoy simulatorunun F2 boyut kurallari.
Varsayilanlar (addon=0, size_rule="") eski davranisi degistirmez."""
import dataclasses
import unittest

from bot.risk import realized_pnl
from orion import TF_MS
from orion.lab import portfolio as P
from orion.lab import usta
from tests.test_orion_portfolio import POL, T0, sig

CFG = P.scheme_cfg("st")
SLIP = CFG.slippage_pct / 100


class FakePaths:
    def __init__(self, bars):
        self.bars = bars           # (open_time, o, h, l, c)

    def candles(self, sym, entry_ts):
        return iter([b for b in self.bars if b[0] >= entry_ts])

    def funding(self, *a):
        return 0.0


def bars(start, ohlc):
    return [(start + i * TF_MS, *x) for i, x in enumerate(ohlc)]


def st_sig(n_bars, exit_px, entry=100.0, sl=2.0, side="long"):
    ets = T0 + TF_MS
    return P.Sig("X", T0, side, ets, entry, sl, 30.0, ets + n_bars * TF_MS, exit_px, "IZ-STOP", 5.0, 0.0)


class TestAddon(unittest.TestCase):
    def test_trigger_on_close_enters_next_open_and_exits_with_st(self):
        s = st_sig(4, 110.0)
        p = FakePaths(bars(s.entry_ts, [(100, 101, 99.5, 100.5), (100.5, 102.5, 100.2, 102.1),
                                        (103, 105, 102.5, 104), (104, 111, 103, 110)]))
        a = usta.addon(s, 1.0, p, CFG)
        px = 103 * (1 + SLIP)
        self.assertAlmostEqual(a["add_px"], px)
        self.assertEqual(a["add_ts"], s.entry_ts + 2 * TF_MS)
        q = min(21.0 / (px - 100.0), 1500.0 / px)
        self.assertAlmostEqual(a["qty"], q)
        self.assertEqual(a["why"], "st")
        self.assertAlmostEqual(a["pnl"], realized_pnl("long", px, 110.0, q, CFG.fee_rate)[0])

    def test_stop_at_first_entry_and_no_trigger(self):
        s = st_sig(5, 104.0)
        p = FakePaths(bars(s.entry_ts, [(100, 102.5, 99.5, 102.2), (102.4, 103, 99.8, 100.5),
                                        (100.5, 101, 99, 100), (100, 101, 99, 100), (100, 105, 99, 104)]))
        a = usta.addon(s, 1.0, p, CFG)
        self.assertEqual((a["why"], a["exit_ts"]), ("stop", s.entry_ts + 2 * TF_MS))
        self.assertAlmostEqual(a["exit_px"], 100.0 * (1 - SLIP))
        self.assertLess(a["pnl"], 0)
        self.assertIsNone(usta.addon(s, 2.0, p, CFG))                   # +2R kapanisi hic olmadi

    def test_gap_below_stop_and_short_side(self):
        s = st_sig(3, 101.0)
        p = FakePaths(bars(s.entry_ts, [(100, 103, 99.5, 102.5), (99.0, 101, 98, 100), (100, 101, 99, 101)]))
        self.assertIsNone(usta.addon(s, 1.0, p, CFG))                   # stopun altinda acildi: ek yok
        sh = st_sig(4, 90.0, side="short")
        p = FakePaths(bars(sh.entry_ts, [(100, 100.5, 97, 97.5), (97.5, 98, 96, 96.5), (96.5, 97, 92, 93),
                                         (93, 94, 89, 90)]))
        a = usta.addon(sh, 1.0, p, CFG)
        self.assertAlmostEqual(a["add_px"], 97.5 * (1 - SLIP))            # ilk kapanis 97,5 <= tetik 98
        self.assertEqual(a["why"], "st")
        self.assertGreater(a["pnl"], 0)

    def test_signal_exiting_before_add_has_none(self):
        s = st_sig(2, 103.0)
        p = FakePaths(bars(s.entry_ts, [(100, 101, 99.5, 100.5), (100.5, 103.5, 100.2, 103.0), (103, 104, 102, 103)]))
        self.assertIsNone(usta.addon(s, 1.0, p, CFG))                   # tetik cikis mumunda: sonraki mum yok


class TestSizeRules(unittest.TestCase):
    def run_(self, sigs, **kw):
        return P.simulate(sigs, P.Policy(**{**POL.__dict__, **kw}))

    def test_defaults_unchanged_and_addon_added(self):
        sigs = [sig(f"C{i}", T0, adx=float(i), pnl=10.0) for i in range(3)]
        base = self.run_(sigs)
        self.assertEqual([t["pnl"] for t in base.trades], [10.0] * 3)
        mod = [dataclasses.replace(sigs[0], addon=4.0)] + sigs[1:]
        self.assertEqual(sorted(t["pnl"] for t in self.run_(mod).trades), [10.0, 10.0, 14.0])

    def test_heat_cap_skips_and_side_scale(self):
        sigs = [sig(f"C{i}", T0, adx=float(i), pnl=10.0) for i in range(5)]
        r = self.run_(sigs, max_positions=27, size_rule="isi", heat_r=3.0)
        self.assertEqual((len(r.trades), r.skipped_rule), (3, 2))
        r = self.run_(sigs, max_positions=27, size_rule="yon", side_k=2)
        self.assertEqual(sorted(round(t["pnl"], 6) for t in r.trades), sorted([10.0, 10.0, round(10 * 2 / 3, 6), 5.0, 4.0]))
        with self.assertRaises(ValueError):
            self.run_(sigs, size_rule="baska")


if __name__ == "__main__":
    unittest.main()

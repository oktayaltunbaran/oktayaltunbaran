"""S2 (SAHTE_PROMPT): sahte kirilim olculeri x1..x9 — elle hesap, bakis-ileri testi, BTC eksik bayragi."""

import math
import random
import unittest

from bot.indicators import adx, atr
from orion.features import breakout as B

H2 = B.BAR_MS
T0 = 1_640_995_200_000          # 2022-01-01 00:00 UTC


def rows2h(n=60, seed=3):
    rnd = random.Random(seed)
    px, out = 100.0, []
    for j in range(n):
        o = px
        px = max(1.0, px * (1 + rnd.uniform(-0.03, 0.031)))
        out.append((T0 + j * H2, o, max(o, px) * 1.004, min(o, px) * 0.996, px, 1000.0 + 37 * j))
    return out


def bars1m(start, n=120, base=100.0, seed=5):
    rnd = random.Random(seed)
    px, out = base, []
    for j in range(n):
        o = px
        px = px * (1 + rnd.uniform(-0.002, 0.0021))
        v = 10.0 + j
        out.append((start + j * 60_000, o, max(o, px), min(o, px), px, v, v * 0.6))
    return out


class TestContext(unittest.TestCase):
    def test_uses_previous_bar_only(self):
        r = rows2h()
        c = B.Context(r).at(50)
        hs, ls, cs = [x[2] for x in r], [x[3] for x in r], [x[4] for x in r]
        self.assertAlmostEqual(c["atr"], atr(hs, ls, cs, 14)[49])
        self.assertAlmostEqual(c["adx"], adx(hs, ls, cs, 14)[49])
        self.assertEqual(c["prev_vol"], r[49][5])
        self.assertAlmostEqual(c["mean_vol30"], sum(x[5] for x in r[20:50]) / 30)
        self.assertEqual(c["open"], r[50][1])

    def test_missing(self):
        self.assertIsNone(B.Context(rows2h()).at(5))


class TestFeatures(unittest.TestCase):
    def setUp(self):
        self.ctx = {"atr": 2.0, "adx": 25.0, "prev_vol": 1200.0, "mean_vol30": 600.0, "open": 99.0}
        # 12 dakika: hacim 10, taker alis 7 (long payi 0,7); k=11 kapanis 101
        self.bs = [(T0 + j * 60_000, 99.5, 101.2, 99.0, 99.8, 10.0, 7.0) for j in range(11)] + \
                  [(T0 + 11 * 60_000, 99.8, 101.2, 99.7, 101.0, 20.0, 14.0)] + \
                  [(T0 + (12 + j) * 60_000, 101.0, 105.0, 90.0, 104.0, 999.0, 0.0) for j in range(108)]
        self.btc = [(T0 + j * 60_000, 40000.0 if j == 0 else 40100.0, 0, 0, 40200.0, 1.0, 0.5) for j in range(120)]

    def test_long_by_hand(self):
        f = B.features(self.ctx, "long", 100.0, 96.0, self.bs, 11, self.btc)
        self.assertAlmostEqual(f["brk_gecen"], 12 / 120)
        self.assertAlmostEqual(f["brk_asim"], (101.0 - 100.0) / 2.0)
        self.assertAlmostEqual(f["brk_mum"], (101.0 - 99.0) / 2.0)
        self.assertAlmostEqual(f["brk_hacim"], math.log((20.0 + B.EPS) / (1200.0 / 120 + B.EPS)))
        self.assertAlmostEqual(f["brk_tempo"], math.log((130.0 + B.EPS) / (600.0 * 12 / 120 + B.EPS)))
        self.assertAlmostEqual(f["brk_alici"], 91.0 / 130.0 - 0.5)
        self.assertAlmostEqual(f["brk_stop"], 4.0)
        self.assertEqual(f["brk_adx"], 25.0)
        self.assertAlmostEqual(f["brk_btc"], (40200.0 / 40000.0 - 1) * 100)
        self.assertFalse(f["btc_missing"])

    def test_short_by_hand(self):
        bs = [(b[0], b[1], b[2], b[3], 98.5 if j == 11 else b[4], b[5], b[6]) for j, b in enumerate(self.bs)]
        f = B.features(self.ctx, "short", 99.0, 103.0, bs, 11, self.btc)
        self.assertAlmostEqual(f["brk_asim"], -(98.5 - 99.0) / 2.0)
        self.assertAlmostEqual(f["brk_mum"], -(98.5 - 99.0) / 2.0)
        self.assertAlmostEqual(f["brk_alici"], (1 - 91.0 / 130.0) - 0.5)
        self.assertAlmostEqual(f["brk_stop"], 4.0 / 99.0 * 100)
        self.assertAlmostEqual(f["brk_btc"], -(40200.0 / 40000.0 - 1) * 100)

    def test_zero_volume_taker(self):
        bs = [(b[0], b[1], b[2], b[3], b[4], 0.0, 0.0) for b in self.bs]
        self.assertEqual(B.features(self.ctx, "long", 100.0, 96.0, bs, 11)["brk_alici"], 0.0)

    def test_btc_missing_and_is_btc(self):
        f = B.features(self.ctx, "long", 100.0, 96.0, self.bs, 11, None)
        self.assertEqual((f["brk_btc"], f["btc_missing"]), (0.0, True))
        f = B.features(self.ctx, "long", 100.0, 96.0, self.bs, 11, self.btc[:5])   # k. dakika yok
        self.assertEqual((f["brk_btc"], f["btc_missing"]), (0.0, True))
        f = B.features(self.ctx, "long", 100.0, 96.0, self.bs, 11, None, is_btc=True)
        self.assertEqual((f["brk_btc"], f["btc_missing"]), (0.0, False))


class TestLookahead(unittest.TestCase):
    def setUp(self):
        self.r = rows2h()
        self.i = 50
        self.bs = bars1m(self.r[self.i][0], base=self.r[self.i][1])
        self.btc = bars1m(self.r[self.i][0], base=40000.0, seed=9)

    def test_clean(self):
        for k in (0, 7, 60, 118):
            self.assertEqual(B.lookahead_check(self.r, self.i, "long", 100.0, 95.0, self.bs, k, self.btc), [])
            self.assertEqual(B.lookahead_check(self.r, self.i, "short", 100.0, 105.0, self.bs, k, self.btc), [])

    def test_detects_next_minute_leak(self):
        orig = B.features

        def leaky(ctx_i, side, T, stop, bars, k, btc_bars=None, is_btc=False):
            return orig(ctx_i, side, T, stop, bars, min(k + 1, len(bars) - 1), btc_bars, is_btc)
        B.features = leaky
        try:
            self.assertNotEqual(B.lookahead_check(self.r, self.i, "long", 100.0, 95.0, self.bs, 10, self.btc), [])
        finally:
            B.features = orig

    def test_detects_current_bar_volume_leak(self):
        orig = B.Context.at

        def leaky(self_, i):
            c = orig(self_, i)
            c["prev_vol"] = self_.rows[i][5]          # i mumunun hacmi (sinyal aninda bilinmez)
            return c
        B.Context.at = leaky
        try:
            self.assertNotEqual(B.lookahead_check(self.r, self.i, "long", 100.0, 95.0, self.bs, 10, self.btc), [])
        finally:
            B.Context.at = orig

    def test_detects_future_btc_leak(self):
        orig = B._btc

        def leaky(s, bars, k, btc):
            return orig(s, bars, min(k + 5, len(bars) - 1), btc)
        B._btc = leaky
        try:
            self.assertNotEqual(B.lookahead_check(self.r, self.i, "long", 100.0, 95.0, self.bs, 10, self.btc), [])
        finally:
            B._btc = orig


if __name__ == "__main__":
    unittest.main()

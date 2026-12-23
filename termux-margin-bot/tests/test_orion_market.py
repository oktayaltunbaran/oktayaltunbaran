"""Y1 piyasa yonu olculeri (orion/features/market.py) + E033-E035 kurallari: bakis-ileri yok, likidite kurali,
genislik sayimi, dogal esikler, hizali/ters, E004 tekrari yok."""
import random
import unittest

from orion import TF_MS
from orion.features import market as MK


def rows(n, start=0, drift=0.0, qv=1e9, seed=1):
    rng = random.Random(seed)
    out, c = [], 100.0
    for i in range(n):
        c = max(1.0, c * (1 + drift + rng.uniform(-0.01, 0.01)))
        out.append((start + i * TF_MS, c * 1.005, c * 0.995, c, qv))
    return out


class TestMeasures(unittest.TestCase):
    def test_liquidity_needs_full_30_days(self):
        s = MK.coin_states(rows(400, qv=MK.MIN_QV * 30 / 360 * 1.01))   # gunluk ort hacim ~1.01 x sinir
        self.assertFalse(s[MK.QV_BARS - 2][2])
        self.assertTrue(s[MK.QV_BARS - 1][2])
        s = MK.coin_states(rows(400, qv=MK.MIN_QV * 30 / 360 * 0.99))
        self.assertFalse(any(x[2] for x in s))
        gap = rows(200) + rows(200, start=300 * TF_MS)                    # aralik varsa likit sayilmaz
        self.assertFalse(MK.coin_states(gap)[MK.QV_BARS - 1][2])

    def test_breadth_counts_and_min_coins(self):
        st = {"A": [(0, 1, True), (1, 1, True)], "B": [(0, -1, True), (1, 1, False)], "C": [(0, None, True)]}
        b = MK.breadth_from(st)
        self.assertEqual(b, {0: (2, 1), 1: (1, 1)})
        self.assertIsNone(MK.breadth_pct(b, 0))                          # < MIN_COINS
        self.assertEqual(MK.breadth_pct({5: (40, 30)}, 5), 75.0)

    def test_ret24_and_alignment(self):
        c = {0: 100.0, 12 * TF_MS: 110.0}
        self.assertAlmostEqual(MK.ret24(c, 12 * TF_MS), 10.0)
        self.assertIsNone(MK.ret24(c, 13 * TF_MS))
        self.assertTrue(MK.aligned("breadth", "long", 50.1))
        self.assertFalse(MK.aligned("breadth", "long", 49.9))
        self.assertTrue(MK.aligned("breadth", "short", 49.9))
        self.assertIsNone(MK.aligned("breadth", "long", 50.0))            # tam esik: yon yok
        self.assertTrue(MK.aligned("btc_ret24", "short", -0.1))
        self.assertIsNone(MK.aligned("btc_slope", "long", None))
        self.assertEqual(MK.CUTS, {"breadth": 50.0, "btc_ret24": 0.0, "btc_slope": 0.0})   # dogal, sabit

    def test_lookahead_clean_on_synthetic(self):
        data = {"BTC": rows(900, drift=0.001, seed=2), "ETH": rows(900, drift=-0.001, seed=3), "X": rows(900, seed=4)}
        old = MK.MIN_COINS
        MK.MIN_COINS = 1
        try:
            self.assertEqual(MK.lookahead_check(data), [])
        finally:
            MK.MIN_COINS = old

    def test_lookahead_check_detects_leak(self):
        real = MK.coin_states

        def leaky(rs):                                                   # gelecegi okuyan sahte olcu
            out = real(rs)
            return [(t, (1 if rs[min(i + 1, len(rs) - 1)][3] > rs[i][3] else -1), liq)
                    for i, (t, d, liq) in enumerate(out)]
        data = {"BTC": rows(900, seed=2), "ETH": rows(900, seed=3)}
        old = MK.MIN_COINS
        MK.MIN_COINS = 1
        try:
            MK.coin_states = leaky
            self.assertTrue(MK.lookahead_check(data))
        finally:
            MK.coin_states = real
            MK.MIN_COINS = old


class TestFamily(unittest.TestCase):
    def test_rules_and_no_e004_repeat(self):
        from orion.lab import yon
        self.assertEqual(yon.FAMILY, ("E033", "E034", "E035"))
        self.assertNotIn("btc_st_dir", yon.RULES.values())               # E004 tekrar edilmez
        k = yon.keep_fn("E034")
        self.assertTrue(k({"side": "long", "mk": {"breadth": 70.0}}))
        self.assertFalse(k({"side": "long", "mk": {"breadth": 30.0}}))
        self.assertIsNone(k({"side": "long", "mk": None}))

    def test_known_feature_for_gate(self):
        from orion.lab import evaluate as E
        recs = [{"symbol": "A", "bar_ts": 1_640_000_000_000 + i * TF_MS, "side": "long", "fx_r": 0.1, "fx_fee": 0.0,
                 "features": {}} for i in range(5)]
        res = E.evaluate_filter(recs, lambda r: True, scheme="fx", features=["breadth"], leak_errors=[])
        self.assertNotIn("bilinmeyen", res["checks"]["sizinti"]["detail"])

    def test_two_way_description(self):
        from orion.lab import yon
        t0 = 1_640_000_000_000
        recs = [{"bar_ts": t0, "side": "long", "fx_r": 1.0, "st_r": 0, "blocked": False, "mk": {}},
                {"bar_ts": t0, "side": "short", "fx_r": -1.0, "st_r": 0, "blocked": False, "mk": {}},
                {"bar_ts": t0 + TF_MS, "side": "long", "fx_r": 0.5, "st_r": 0, "blocked": False, "mk": {}}]
        d = yon.describe_training(recs)
        self.assertEqual((d["two_way"]["mixed_n"], d["two_way"]["single_n"]), (2, 1))
        self.assertEqual(d["two_way"]["single_fx"], 0.5)


if __name__ == "__main__":
    unittest.main()

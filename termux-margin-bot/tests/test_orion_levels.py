"""D1 destek/direnc olculeri (orion/features/levels.py): pivot ancak K mum sonra bilinir, bakis-ileri yok,
elle hesaplanan ornek, long/short ayna, eksik veri uydurulmaz; D1 yalniz egitimi ve sonucsuz sutunlari okur."""
import random
import sqlite3
import unittest

from orion.features import levels as LV
from orion.lab import d1
from orion.lab import walkforward as W

TF = 2 * 3600 * 1000


def walk(n=600, seed=3):
    rnd = random.Random(seed)
    rows, p = [], 100.0
    for k in range(n):
        o = p
        p = max(1.0, p * (1 + rnd.gauss(0, 0.01)))
        hi, lo = max(o, p) * (1 + abs(rnd.gauss(0, 0.004))), min(o, p) * (1 - abs(rnd.gauss(0, 0.004)))
        rows.append((k * TF, o, hi, lo, p))
    return rows


class TestLevels(unittest.TestCase):
    def test_pivot_known_only_after_k_bars(self):
        highs = [1, 2, 3, 9, 3, 2, 1, 1, 1, 1] + [1] * 40
        lows = [0.5] * len(highs)
        self.assertNotIn(9, LV.pivots(highs, lows, 3 + LV.K - 1)[0])   # K mum gecmeden bilinmez
        self.assertIn(9, LV.pivots(highs, lows, 3 + LV.K)[0])

    def test_no_lookahead_random_walks(self):
        for seed in range(5):
            self.assertEqual(LV.lookahead_check(walk(seed=seed), cut_points=(0.2, 0.5, 0.8, 0.99)), [])

    def test_future_bars_do_not_change_value(self):
        rows = walk()
        i = 400
        h, lw, c = ([r[k] for r in rows] for k in (2, 3, 4))
        base = LV.at(h[: i + 1], lw[: i + 1], c[: i + 1], i, "long")
        h2 = h[: i + 1] + [x * 3 for x in h[i + 1:]]
        self.assertEqual(LV.at(h2, lw, c, i, "long"), base)

    def test_hand_computed_long_and_short_mirror(self):
        n = 80
        highs, lows, closes = [10.0] * n, [9.0] * n, [9.5] * n
        highs[50], lows[60] = 12.0, 8.0          # pivot tepe 12 (50), pivot dip 8 (60)
        closes[-1], highs[-1], lows[-1] = 10.5, 10.6, 10.4
        a = [1.0] * n
        m = LV.at(highs, lows, closes, n - 1, "long", a)
        self.assertAlmostEqual(m["ext_atr"], 10.5 - 10.0)            # onceki 20 mumun tepesi 10 (pivot 12 pencere disinda)
        self.assertAlmostEqual(m["room_atr"], 12.0 - 10.5)
        self.assertAlmostEqual(m["sup_atr"], 10.5 - 8.0)
        s = LV.at(highs, lows, closes, n - 1, "short", a)
        self.assertAlmostEqual(s["room_atr"], 10.5 - 8.0)            # short: ondeki engel = alttaki dip
        self.assertAlmostEqual(s["sup_atr"], 12.0 - 10.5)

    def test_missing_history_or_atr_is_none(self):
        self.assertIsNone(LV.at([1.0] * 10, [0.5] * 10, [0.8] * 10, 9, "long"))
        self.assertIsNone(LV.at([1.0] * 60, [0.5] * 60, [0.8] * 60, 59, "long", [None] * 60))

    def test_open_sky_is_capped(self):
        n = 80
        highs = [float(k) for k in range(n)]
        m = LV.at(highs, [h - 0.5 for h in highs], [h - 0.1 for h in highs], n - 1, "long", [1.0] * n)
        self.assertEqual(m["room_atr"], LV.ROOM_CAP)                  # ustte pivot yok: acik alan


class TestD1ReadsTrainOnly(unittest.TestCase):
    def test_train_signals_skip_validation_and_outcomes(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE signals (symbol, bar_ts, side, features, fx_pnl, st_pnl)")
        t_in, t_out = W.TRAIN[0] + TF, W.VALID[0] + TF
        conn.execute("INSERT INTO signals VALUES ('A', ?, 'long', '{\"quote_vol_30d\": 3e7}', 1, 1)", (t_in,))
        conn.execute("INSERT INTO signals VALUES ('A', ?, 'long', '{\"quote_vol_30d\": 3e7}', 1, 1)", (t_out,))
        conn.execute("INSERT INTO signals VALUES ('B', ?, 'short', '{\"quote_vol_30d\": 1e6}', 1, 1)", (t_in,))
        self.assertEqual(d1.train_signals(conn), {"A": [(t_in, "long")]})
        import inspect
        src = inspect.getsource(d1)
        self.assertNotIn("fx_pnl", src)                               # sonuc sutunu okunmaz
        self.assertNotIn("st_pnl", src)


if __name__ == "__main__":
    unittest.main()


class TestD2Rules(unittest.TestCase):
    def test_keep_direction_matches_preregistration(self):
        from orion.lab import d2
        e25, e26, e27 = (d2.keep_fn(e, 0.5) for e in d2.FAMILY)
        r = lambda **kw: {"lv": {"ext_atr": 0.0, "room_atr": 1.0, "sup_atr": 0.0, **kw}}  # noqa: E731
        self.assertFalse(e25(r(ext_atr=0.5)))      # kirilimdan uzak (>= esik) elenir
        self.assertTrue(e25(r(ext_atr=0.49)))
        self.assertFalse(e26(r(room_atr=0.49)))    # onu kapali (< esik) elenir
        self.assertTrue(e26(r(room_atr=0.5)))
        self.assertFalse(e27(r(sup_atr=0.5)))      # destekten uzak (>= esik) elenir
        self.assertIsNone(e25({"lv": None}))       # olcu yok: karsilastirmaya girmez

    def test_user_scheme_is_tp10(self):
        from orion.lab import d2
        fx, base = d2.user_cfg()
        self.assertEqual((fx.tp_roi_pct, fx.risk_mode), (10.0, "fixed"))

    def test_gate_knows_level_features(self):
        from orion.lab import evaluate as E
        recs = [{"symbol": "A", "bar_ts": W.VALID[0] + k * TF, "side": "long", "fx_r": 0.1 * (k % 3 - 1),
                 "fx_fee": 0.1, "features": {}} for k in range(40)]
        res = E.evaluate_filter(recs, lambda r: True, features=["ext_atr"], leak_errors=[])
        self.assertNotIn("bilinmeyen", res["checks"]["sizinti"]["detail"])


class TestD3Target(unittest.TestCase):
    def setUp(self):
        from orion.lab import d3
        self.d3 = d3
        self.fx, _b = __import__("orion.lab.d2", fromlist=["x"]).user_cfg()

    def test_obstacle_price_matches_room(self):
        rows = walk()
        h, lw, c = ([r[k] for r in rows] for k in (2, 3, 4))
        for i in (200, 350, 500):
            for side in ("long", "short"):
                m, o = LV.at(h, lw, c, i, side), LV.obstacle(h, lw, c, i, side)
                if o["price"] is None:
                    self.assertEqual(m["room_atr"], LV.ROOM_CAP)
                elif abs(o["price"] - c[i]) / o["atr"] < LV.ROOM_CAP:
                    self.assertAlmostEqual(abs(o["price"] - c[i]) / o["atr"], m["room_atr"])

    def test_obstacle_no_lookahead(self):
        rows = walk()
        h, lw, c = ([r[k] for r in rows] for k in (2, 3, 4))
        i = 400
        base = LV.obstacle(h[: i + 1], lw[: i + 1], c[: i + 1], i, "long")
        self.assertEqual(LV.obstacle(h[: i + 1] + [x * 2 for x in h[i + 1:]], lw, c, i, "long"), base)

    def test_target_rules(self):
        t, fr = self.d3.target, 0.0006
        obs = {"price": 110.0, "atr": 2.0}
        self.assertAlmostEqual(t("E028", 0.5, obs, 100.0, "long", 102.0, fr), 109.0)    # direnc - 0,5 ATR
        self.assertIsNone(t("E029", 0.5, obs, 100.0, "long", 102.0, fr))                 # %10 hedefi daha yakin
        self.assertAlmostEqual(t("E029", 0.5, {"price": 101.5, "atr": 1.0}, 100.0, "long", 102.0, fr), 101.0)
        self.assertAlmostEqual(t("E028", 0.25, {"price": 90.0, "atr": 2.0}, 100.0, "short", 98.0, fr), 90.5)
        self.assertIsNone(t("E028", 0.5, {"price": 100.05, "atr": 1.0}, 100.0, "long", 102.0, fr))  # basabas alti
        self.assertIsNone(t("E028", 0.0, {"price": None, "atr": 1.0}, 100.0, "long", 102.0, fr))    # engel yok

    def test_replay_target_default_equals_replay_fx(self):
        from orion.lab import paths as PT
        rnd = random.Random(5)
        for _ in range(30):
            p, path = 100.0, []
            for _k in range(40):
                q = p * (1 + rnd.gauss(0, 0.01))
                path.append((max(p, q) * 1.003, min(p, q) * 0.997, q, float("nan"), 1.0))
                p = q
            side = rnd.choice(("long", "short"))
            a = PT.replay_fx(path, 100.0, side, self.fx, 3000.0)
            b = self.d3.replay_target(path, 100.0, side, self.fx, 3000.0)
            self.assertEqual(a if a is None else a[:4], b if b is None else b[:4])


class TestE031(unittest.TestCase):
    def test_rule_is_e027_with_fixed_cut(self):
        from bot.level_shadow import FIRST_CUT
        from orion.lab import e031
        self.assertFalse(e031.keep({"lv": {"sup_atr": FIRST_CUT}}))
        self.assertTrue(e031.keep({"lv": {"sup_atr": FIRST_CUT - 1e-9}}))
        self.assertIsNone(e031.keep({"lv": None}))

    def test_holdout_needs_stage1_and_is_refused_before(self):
        import tempfile
        from pathlib import Path
        from orion import __main__ as M
        from orion.lab.registry import Registry
        import json
        d = Path(tempfile.mkdtemp())
        with open(M.REGISTRY, encoding="utf-8") as src, open(d / "r.jsonl", "w", encoding="utf-8") as dst:
            for line in src:   # yalniz E031'in on kayit hali (asama 1 sonucu yok)
                ev = json.loads(line)
                if ev.get("id") == "E031" and ev["op"] != "create":
                    continue
                dst.write(line)
        old = M.REGISTRY
        M.REGISTRY = d / "r.jsonl"
        try:
            args = type("A", (), {"dokunulmaz": True, "likidite": 20, "mc": 0, "kaydet": False})()
            with self.assertRaises(SystemExit) as cm:
                M.e031_cmd(None, args)          # asama 1 yokken 2026 acilmaz (veritabanina hic dokunmadan)
            self.assertIn("2026 acilmaz", str(cm.exception))
            self.assertFalse(Registry(d / "r.jsonl").get("E031")["holdout"])
        finally:
            M.REGISTRY = old

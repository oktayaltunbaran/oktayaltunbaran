"""ORION R4: meta-etiketleme (orion/lab/meta.py)."""

import math
import random
import unittest

from bot.risk import realized_pnl
from orion.data import archive
from orion.lab import baseline
from orion.lab import evaluate as E
from orion.lab import labels as L
from orion.lab import meta as M
from tests.test_orion_labels import eth, funding_for

FX, ST = L.schemes()


def synth(n, w, seed=5):
    rng = random.Random(seed)
    x = [[rng.gauss(0, 1) for _ in range(len(w) - 1)] for _ in range(n)]
    y = [1 if rng.random() < M._sig(w[0] + sum(a * b for a, b in zip(w[1:], r))) else 0 for r in x]
    return x, y


class TestModel(unittest.TestCase):
    def test_solve(self):
        self.assertEqual([round(v, 9) for v in M._solve([[2, 1], [1, 3]], [3, 5])], [0.8, 1.4])

    def test_fit_recovers_coefficients_and_l2_shrinks(self):
        w = [-0.3, 1.2, -0.8, 0.0]
        x, y = synth(6000, w)
        got = M.fit(x, y, 1.0)
        for a, b in zip(got, w):
            self.assertAlmostEqual(a, b, delta=0.12)
        big = M.fit(x, y, 1e5)
        self.assertLess(max(abs(v) for v in big[1:]), 0.05)

    def test_auc_brier_calibration(self):
        self.assertEqual(M.auc([0.1, 0.2, 0.8, 0.9], [0, 0, 1, 1]), 1.0)
        self.assertEqual(M.auc([0.9, 0.8, 0.2, 0.1], [0, 0, 1, 1]), 0.0)
        self.assertEqual(M.auc([0.5] * 4, [0, 1, 0, 1]), 0.5)
        c = M.calibration([0.2] * 50 + [0.8] * 50, [0] * 40 + [1] * 10 + [0] * 10 + [1] * 40)
        self.assertAlmostEqual(c["brier_base"], 0.25)
        self.assertLess(c["brier"], c["brier_base"])

    def test_transform_aligns_direction(self):
        f = {"taker_share": 0.7, "ema200_slope": 0.4, "btc_st_dir": 1, "btc_ema200_slope": 0.1, "funding": 0.01,
             "funding_pct": 80, "rel_volume": 2.0, "quote_vol_30d": 3e7, "efficiency": 0.4, "adx": 30, "rv_pct": 60,
             "bbw_pct": 40}
        lo = M.transform({"side": "long", "features": f})
        sh = M.transform({"side": "short", "features": f})
        self.assertEqual(len(lo), len(M.COLS))
        for j in range(7):
            self.assertAlmostEqual(lo[j], -sh[j])            # yonlu olculer (ve yon) isaret degistirir
        self.assertEqual(lo[7:], sh[7:])                     # yonsuzler ayni
        self.assertAlmostEqual(lo[1], 0.2)
        self.assertIsNone(M.transform({"side": "long", "features": {}})[1])

    def test_prep_from_training_only(self):
        p = M.Prep([[1.0], [2.0], [3.0], [None]])
        self.assertEqual(p.med, [2.0])
        self.assertAlmostEqual(p([None])[0], p([2.0])[0])
        self.assertAlmostEqual(p([1e9])[0], p([3.0])[0])     # %99 kirpma

    def test_walk_forward_does_not_see_future(self):
        x, y = synth(500, [0.0, 1.0, 0.5])
        raw = [list(r) for r in x]
        a, ka, s = M.walk_forward(raw, y, 10.0)
        fs = M.folds(len(raw))
        cut = fs[2][0]                                      # dilim 2'nin tahminleri yalnizca dilim 1'den
        y2 = y[:cut] + [1 - t for t in y[cut:]]
        raw2 = raw[:cut] + [[v * 5 for v in r] for r in raw[cut:]]
        b, kb, _ = M.walk_forward(raw2, y2, 10.0)
        self.assertEqual(a[:cut - s], b[:cut - s])
        self.assertEqual(ka[:cut - s], kb[:cut - s])

    def test_cscv(self):
        rng = random.Random(2)
        sums = [[rng.gauss(0, 1) + (5 if c == 1 else 0) for _ in range(10)] for c in range(3)]
        self.assertEqual(M.cscv(sums, [[1] * 10] * 3, 10)["pbo"], 0.0)

    def test_slip_r(self):
        entry, sl_exit, q = 100.0, 98.0, 3.0
        pnl, fee = realized_pnl("long", entry, sl_exit, q, ST.fee_rate)
        fee_r = baseline.fee_of("long", entry, sl_exit, pnl, ST.fee_rate) / ST.sl_loss_usdt
        self.assertAlmostEqual(fee_r * ST.sl_loss_usdt, fee)
        want = ST.slippage_pct / 100 * q * (entry + sl_exit) / ST.sl_loss_usdt
        self.assertAlmostEqual(M.slip_r(fee_r, entry, sl_exit, "SL", ST), want)
        self.assertAlmostEqual(M.slip_r(fee_r, entry, sl_exit, "TP", ST),
                               ST.slippage_pct / 100 * q * entry / ST.sl_loss_usdt)
        self.assertEqual(M.slip_r(0.1, None, 98.0, "SL", ST), 0.0)

    def test_gate_requires_extra_for_meta(self):
        ok = {"status": E.PASS, "detail": "x"}
        res = {"kind": "meta", "split": "dogrulama", "checks": {c: ok for c in E.CHECKS},
               "splits": {"dogrulama": {"pf_gain": 0.2}}}
        self.assertIn("meta sonucunda ek kosullar (PBO, portfoy) yok", E.gate_failures({"results": [res]}, "PROMISING"))
        self.assertEqual(E.gate_failures({"results": [dict(res, extra_fails=[])]}, "PROMISING"), [])


class TestOnFixture(unittest.TestCase):
    def test_run_smoke(self):
        conn = archive.connect(":memory:")
        rows = eth()
        archive.store(conn, "klines", "ETH", rows)
        archive.store(conn, "funding", "ETH", [(*f, None) for f in funding_for(rows)])
        L.build(conn, ["ETH"])
        d = M.load(conn, 0)
        self.assertTrue(d["recs"])
        for r in d["recs"]:
            self.assertGreaterEqual(r["fx_slip"], 0.0)
            self.assertIn("blocked", r)
        self.assertTrue(all(math.isfinite(r["st_slip"]) for r in d["recs"]))


if __name__ == "__main__":
    unittest.main()


class TestReportRendersNewKinds(unittest.TestCase):
    def test_exit_and_meta_results_are_readable(self):
        import json as _j
        from orion.__main__ import REGISTRY
        from orion.lab import report
        from orion.lab.registry import Registry
        reg = Registry(REGISTRY)
        for eid, needle in (("E019", "Portfoy MC"), ("E023", "Kalibrasyon")):
            txt = report.build(reg.get(eid))
            self.assertNotIn('{"', txt, eid)                  # ham JSON basilmaz
            self.assertIn(needle, txt)
            self.assertIn("Motor karari: PROMISING kapisindan gecmez", txt)
            self.assertIn("PBO", txt)
            _j.dumps(txt)

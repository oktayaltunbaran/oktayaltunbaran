"""ORION R3: cikis aileleri (orion/lab/exits.py), PBO, kapi ve portfoy bacaklari."""

import math
import random
import unittest

from orion.data import archive
from orion.lab import evaluate as E
from orion.lab import exits as X
from orion.lab import labels as L
from orion.lab import paths as PT
from orion.lab import portfolio as P
from orion.lab import r3
from tests.test_orion_labels import eth, funding_for

FX, ST = L.schemes()
NAN = math.nan


def bar(hi, lo, cl=None, stop=math.inf, atr=1.0):
    return (hi, lo, (hi + lo) / 2 if cl is None else cl, stop, atr)


class TestFamilies(unittest.TestCase):
    """long, giris 100, stop mesafesi 2 (stop 98)."""
    E0, D = 100.0, 2.0

    def run_(self, kind, param, path, complete=True, side="long"):
        return X.run_exit(kind, param, path, self.E0, side, self.D, 1.0, ST, complete)

    def test_fixed_target_and_same_bar_is_stop(self):
        legs = self.run_("fixed", 2.0, [bar(101, 99.5), bar(104.5, 100)])
        self.assertEqual(legs, [(1, 104.0, 1.0, "TP")])
        legs = self.run_("fixed", 2.0, [bar(104.5, 97.5)])                 # ayni mum: stop (kotumser)
        self.assertEqual(legs[0][3], "SL")
        self.assertAlmostEqual(legs[0][1], 98 * (1 - ST.slippage_pct / 100))

    def test_partial_takes_half_then_supertrend(self):
        legs = self.run_("partial", 1.0, [bar(102.5, 100, stop=99), bar(103, 101, cl=102, stop=NAN)])
        self.assertEqual([(j, w) for j, _p, _q, w in legs], [(0, "TP1"), (1, "ST-DONUS")])
        self.assertAlmostEqual(legs[0][2] + legs[1][2], 1.0)
        self.assertEqual(legs[0][2], L._a2p(0.5))

    def test_atr_trail_moves_next_bar_only_in_favour(self):
        # mum 0: en yuksek 106, ATR 1, k=2 -> stop 104 (sonraki mumdan); mum 1 dusuk 103.9 -> iz-stop
        legs = self.run_("atr", 2.0, [bar(106, 99, atr=1.0), bar(105, 103.9, atr=1.0)])
        self.assertEqual(legs[-1][3], "IZ-STOP")
        self.assertAlmostEqual(legs[-1][1], 104 * (1 - ST.slippage_pct / 100))
        self.assertEqual(self.run_("atr", 2.0, [bar(106, 99)], complete=False), None)   # ayni mumda stop tasinmaz

    def test_breakeven_arms_after_trigger(self):
        legs = self.run_("be", 1.0, [bar(102.2, 99.5), bar(101, 100.05)])
        self.assertEqual(legs[-1][3], "BE")
        self.assertAlmostEqual(legs[-1][1], 100 * (1 + 2 * ST.fee_rate) * (1 - ST.slippage_pct / 100))
        self.assertIsNone(self.run_("be", 1.0, [bar(101.9, 99.5), bar(101, 100.05)], complete=False))

    def test_time_stop_at_close_of_bar_n(self):
        path = [bar(101, 99, cl=100 + i / 10) for i in range(60)]
        legs = self.run_("time", 48, path)
        self.assertEqual(len(legs), 1)
        self.assertEqual(legs[0][0], 47)
        self.assertAlmostEqual(legs[0][1], 104.7 * (1 - ST.slippage_pct / 100))   # piyasa emri: kaymali
        self.assertEqual(legs[0][2:], (1.0, "ZAMAN"))

    def test_horizon_close_and_open_path(self):
        path = [bar(101, 99, cl=100.5)] * 5
        self.assertEqual(self.run_("atr", 3.0, path)[-1][3], "UFUK")
        self.assertIsNone(self.run_("atr", 3.0, path, complete=False))

    def test_short_mirror(self):
        legs = X.run_exit("fixed", 1.5, [bar(101, 96.9)], 100.0, "short", 2.0, 1.0, ST, True)
        self.assertEqual(legs, [(0, 97.0, 1.0, "TP")])


class TestOnRealPaths(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = archive.connect(":memory:")
        rows = eth()
        archive.store(cls.conn, "klines", "ETH", rows)
        archive.store(cls.conn, "funding", "ETH", [(*f, None) for f in funding_for(rows)])
        L.build(cls.conn, ["ETH"])
        PT.build(cls.conn, ["ETH"], min_qv=0)

    def test_base_equals_l3_and_no_lookahead(self):
        n = 0
        for side, entry, sld, ets, blob, ste, str_, stp, endr in self.conn.execute(
                "SELECT p.side, p.entry, p.sl_dist, p.entry_ts, p.blob, s.st_exit_ts, s.st_reason, s.st_pnl, p.end_reason "
                "FROM paths p JOIN signals s USING (symbol, bar_ts)"):
            if endr != "tam" or str_ == L.REJECTED:
                continue
            path = PT.decode(blob)
            qty = X.try_qty(ST, side, entry, sld, ST.paper_start_equity)
            res = r3.evaluate_signal(path, side, entry, sld, ets, qty, ST, ST.risk_per_trade_usdt, lambda q, t: 0.0)
            self.assertEqual(res.pop("_leak"), 0)
            b = res["st"]
            self.assertEqual((b["exit_ts"], b["reason"]), (ste, str_))
            self.assertAlmostEqual(b["pnl"], stp, places=9)
            self.assertEqual(len(res), 16)
            n += 1
        self.assertGreater(n, 10)

    def test_collect_and_run_smoke(self):
        out = r3.collect(self.conn, min_qv=0, secondary=True)
        c = out["counts"]
        self.assertEqual((c["label_mismatch"], c["leak"]), (0, 0), c["examples"])
        self.assertGreater(len(out["recs"]), 10)
        self.assertTrue(all(r["split"] in ("egitim", "dogrulama") for r in out["recs"]))
        self.assertEqual(c["no_funding"], 0)
        r = out["recs"][0]
        legs = r["res"]["st"]
        self.assertAlmostEqual(legs["r"], (legs["pnl"] + legs["funding"]) / ST.risk_per_trade_usdt)
        self.assertNotEqual(legs["funding"], 0.0)


class TestSelectionAndPbo(unittest.TestCase):
    def recs(self, fn, n=400, seed=3):
        rng = random.Random(seed)
        names = [r3.cfg_name(e, p) for e, _k, p in X.configs()]
        return [{"res": {nm: {"r": fn(i, k, rng)} for k, nm in enumerate(names)}} for i in range(n)]

    def test_pbo_dominant_config_is_zero_and_noise_is_high(self):
        dom = self.recs(lambda i, k, rng: rng.gauss(0, 1) + (1.0 if k == 4 else 0.0))
        self.assertEqual(r3.pbo(dom)["pbo"], 0.0)
        noise = self.recs(lambda i, k, rng: rng.gauss(0, 1))
        self.assertGreater(r3.pbo(noise)["pbo"], 0.3)

    def test_select_tie_takes_middle(self):
        flat = self.recs(lambda i, k, rng: 0.0, n=10)
        sel = r3.select(flat)
        self.assertEqual(sel["E017"]["param"], 2.0)
        best = self.recs(lambda i, k, rng: 1.0 if k == 0 else 0.0, n=10)
        self.assertEqual(r3.select(best)["E017"]["param"], 1.5)

    def test_boot_p(self):
        rng = random.Random(1)
        self.assertLess(r3._boot_p([0.5 + rng.gauss(0, 1) for _ in range(400)], 7), 0.01)
        self.assertGreater(r3._boot_p([rng.gauss(0, 1) for _ in range(400)], 7), 0.05)


class TestGateAndPortfolio(unittest.TestCase):
    def test_gate_requires_extra_conditions_for_exit_results(self):
        ok = {"status": E.PASS, "detail": "x"}
        res = {"kind": "cikis", "split": "dogrulama", "checks": {c: ok for c in E.CHECKS},
               "splits": {"dogrulama": {"pf_gain": 0.2}}}
        exp = {"results": [dict(res)]}
        self.assertIn("cikis sonucunda ek kosullar (PBO, portfoy) yok", E.gate_failures(exp, "PROMISING"))
        exp = {"results": [dict(res, extra_fails=["PBO 0.400 >= 0.2 (asiri uyum)"])]}
        self.assertEqual(E.gate_failures(exp, "PROMISING"), ["PBO 0.400 >= 0.2 (asiri uyum)"])
        exp = {"results": [dict(res, extra_fails=[])]}
        self.assertEqual(E.gate_failures(exp, "PROMISING"), [])

    def test_portfolio_resize_uses_all_legs(self):
        pol = P.Policy(scheme="st", start_equity=60, min_equity=0, guards=False, funding=False)
        cfg = P.scheme_cfg("st")
        q0 = P.plan(cfg, P.Sig("A", 0, "long", 7_200_000, 100.0, 2.0, 1, None, None, "", None, None),
                    cfg.paper_start_equity).base_qty
        legs = ((104.0, 0.5), (110.0, 0.5))
        from bot.risk import realized_pnl
        pnl0 = sum(realized_pnl("long", 100.0, px, q0 * fr, cfg.fee_rate)[0] for px, fr in legs)
        s = P.Sig("A", 0, "long", 7_200_000, 100.0, 2.0, 1, 7_200_000 * 5, 110.0, "ST-DONUS", pnl0, 0.0, legs=legs)
        res = P.simulate([s], pol)
        qty = res.trades[0]["qty"]
        self.assertLess(qty, q0)                                    # bakiye yetmedi: kucultuldu
        want = sum(realized_pnl("long", 100.0, px, qty * fr, cfg.fee_rate)[0] for px, fr in legs)
        self.assertAlmostEqual(res.trades[0]["pnl"], want, places=9)
        self.assertNotAlmostEqual(want, realized_pnl("long", 100.0, 110.0, qty, cfg.fee_rate)[0], places=3)


if __name__ == "__main__":
    unittest.main()

"""ORION A3: on kayitli deney kurallari, hatali mum dislama, E006 davranis olcumu, Holm ve motor karari."""

import unittest

from orion import TF_MS
from orion.lab import a3
from orion.lab import evaluate as E
from orion.lab import walkforward as W
from tests.test_orion_gate import synth


class TestRules(unittest.TestCase):
    def test_thresholds_from_training_only(self):
        tr = synth(n=300, start=W._ms(2022, 1))
        va = synth(n=300)
        for r in va:
            r["features"]["rel_volume"] = 100.0     # dogrulama degerleri esigi etkilememeli
        for i, r in enumerate(tr):
            r["features"]["rel_volume"] = float(i % 3)
        self.assertEqual(a3.rules(tr + va)["E002"]["cut"], 1.0)

    def test_aligned_taker_and_btc_alignment(self):
        r = {"symbol": "X", "side": "short", "features": {"taker_share": 0.8, "btc_st_dir": -1}}
        self.assertAlmostEqual(a3.aligned_taker(r), 0.2)
        spec = a3.rules(synth(n=50, start=W._ms(2022, 1)))      # rel_volume yok: cokmemeli
        self.assertIsNone(spec["E002"]["cut"])
        self.assertIsNone(spec["E002"]["keep"]({"features": {"rel_volume": 2.0}}))
        self.assertTrue(spec["E004"]["keep"](r))
        self.assertFalse(spec["E004"]["keep"]({**r, "side": "long"}))
        self.assertIsNone(spec["E004"]["keep"]({**r, "symbol": "BTC"}))


class TestBadBars(unittest.TestCase):
    def test_only_signals_using_bad_bar_dropped(self):
        t = W._ms(2023, 5)
        bad = {"INJ": [t]}
        recs = [{"symbol": "INJ", "bar_ts": t - 100 * TF_MS, "fx_exit_ts": t - 90 * TF_MS, "st_exit_ts": None},  # once
                {"symbol": "INJ", "bar_ts": t + 10 * TF_MS, "fx_exit_ts": t + 20 * TF_MS, "st_exit_ts": None},  # 50 mum icinde
                {"symbol": "INJ", "bar_ts": t - 5 * TF_MS, "fx_exit_ts": t + TF_MS, "st_exit_ts": t + TF_MS},  # islem sirasinda
                {"symbol": "INJ", "bar_ts": t + 60 * TF_MS, "fx_exit_ts": t + 70 * TF_MS, "st_exit_ts": None},  # sonra
                {"symbol": "ETH", "bar_ts": t, "fx_exit_ts": t + TF_MS, "st_exit_ts": None}]
        keep, n = a3.drop_bad(recs, bad)
        self.assertEqual(n, 2)
        self.assertEqual([r["bar_ts"] for r in keep], [t - 100 * TF_MS, t + 60 * TF_MS, t])

    def test_bad_bar_sql_matches_quality_rules(self):
        from orion.data import archive
        conn = archive.connect(":memory:")
        good = (0, 10.0, 11.0, 9.0, 10.5, 5.0, 50.0, 3, 2.0, 20.0)
        archive.store(conn, "klines", "A", [good, (TF_MS, 10.0, 11.0, 9.0, 10.5, 5.0, 50.0, 3, 6.0, 60.0),
                                            (2 * TF_MS, 10.0, 9.0, 11.0, 10.0, 5.0, 50.0, 3, 1.0, 10.0)])
        self.assertEqual(a3.bad_bars(conn), {"A": [TF_MS, 2 * TF_MS]})


class TestE006(unittest.TestCase):
    def rows(self, n, start):
        import math
        return [(start + i * TF_MS, 0, 0, 0, 100 * math.exp(0.01 * math.sin(i / 3.0)), 0, 0, 0, 0, 0) for i in range(n)]

    def test_samples_non_overlapping_skip_gap_holdout_and_bad(self):
        rows = self.rows(120, W._ms(2025, 3))
        feats = [{"bbw_pct": 5.0 if i % 24 == 0 else 50.0, "quote_vol_30d": 1e9, "btc_st_dir": 1, "rv_pct": 40}
                 for i in range(120)]
        s = a3.squeeze_samples(rows, feats, 20e6)
        self.assertEqual(len(s["dogrulama"]), 9)                     # her 12. mum, son 12 haric
        self.assertEqual(sum(1 for x in s["dogrulama"] if x[1]), 5)
        gap = rows[:30] + [(r[0] + TF_MS, *r[1:]) for r in rows[30:]]
        self.assertLess(len(a3.squeeze_samples(gap, feats, 20e6)["dogrulama"]), 9)
        self.assertNotIn("dogrulama", a3.squeeze_samples(rows, feats, 2e9))   # likidite
        s = a3.squeeze_samples(rows, feats, 20e6, bad_ts=[rows[50][0]])
        self.assertGreater(len(s["_bad"]), 0)
        hold = a3.squeeze_samples(self.rows(60, W.HOLDOUT_START), feats, 20e6)
        self.assertEqual(hold, {"_bad": []})

    def test_effect_and_sign_flip(self):
        samples = [(0, i % 4 == 0, 2.0 if i % 4 == 0 else 1.0, 1, 50) for i in range(40)]
        d, nsq, nall = a3.coin_effect(samples)
        self.assertGreater(d, 0)
        self.assertEqual((nsq, nall), (10, 40))
        self.assertLess(a3.sign_flip_p([0.1 + 0.01 * i for i in range(30)]), 0.001)
        self.assertGreater(a3.sign_flip_p([(-1) ** i * 0.1 for i in range(30)]), 0.3)


class TestFamily(unittest.TestCase):
    def test_holm_overrides_raw_p_and_decisions(self):
        good = E.evaluate_filter(synth(), lambda r: r["features"]["taker_share"] > 0.5, features=["taker_share"],
                                 bad_coins=[], leak_errors=[])
        weak = E.evaluate_filter(synth(edge=-0.1), lambda r: r["bar_ts"] % 3 == 0, features=["taker_share"],
                                 bad_coins=[], leak_errors=[])
        leaky = E.evaluate_filter(synth(), lambda r: r["features"]["taker_share"] > 0.5, features=["taker_share"],
                                  bad_coins=[], leak_errors=["sizinti"])
        res = {"E001": good, "E002": weak, "E004": leaky}
        adj = a3.apply_holm(res)
        self.assertGreaterEqual(adj["E001"], good["raw_p"])
        self.assertIn("Holm p=", good["checks"]["taban"]["detail"])
        self.assertEqual(a3.decide("E001", good)[0], "PROMISING")
        self.assertEqual(a3.decide("E002", weak)[0], "FAILED")
        self.assertEqual(a3.decide("E004", leaky)[0], "REJECTED")

    def test_behaviour_experiment_never_promising(self):
        r = {"kind": "olay", "checks": {c: {"status": "gecti", "detail": "x"} for c in E.CHECKS}}
        r["checks"]["maliyet"] = {"status": "yok", "detail": "davranis"}
        r["gate"] = ["maliyet: yok"]
        self.assertEqual(a3.decide("E006", r)[0], "TESTING")


class TestEndToEnd(unittest.TestCase):
    def test_run_on_real_eth_fixture(self):
        from orion.data import archive
        from orion.lab import labels as L
        from tests.test_orion_labels import eth, funding_for
        rows = eth()
        conn = archive.connect(":memory:")
        for sym in ("BTC", "ETH"):
            archive.store(conn, "klines", sym, rows)
            archive.store(conn, "funding", sym, [(*f, None) for f in funding_for(rows)])
        L.build(conn, ["BTC", "ETH"])
        res = a3.run(conn, ["BTC", "ETH"], min_qv=0)
        self.assertEqual(set(res), set(a3.FAMILY))
        for eid, r in res.items():
            self.assertEqual(set(r["checks"]), set(E.CHECKS), eid)
            self.assertIn(r["decision"][0], ("PROMISING", "FAILED", "REJECTED", "TESTING"))
            self.assertEqual(r["checks"]["sizinti"]["status"], "gecti", eid)   # gercek veride bakis-ileri temiz
        self.assertIn("E001", a3.text(res))


if __name__ == "__main__":
    unittest.main()


class TestT1(unittest.TestCase):
    def rec(self, side, crowd, top, svc, start=None, sym="X"):
        return {"symbol": sym, "bar_ts": start or W._ms(2022, 3), "side": side,
                "features": {"crowd_ls_pct": crowd, "top_ls_pct": top, "smart_vs_crowd": svc}}

    def test_rules_aligned_and_training_only(self):
        from orion.lab import t1
        tr = [self.rec("long", float(i), float(i), 0.1) for i in range(100)]
        va = [self.rec("long", 99.0, 99.0, 0.1, start=W._ms(2025, 1)) for _ in range(50)]
        spec = t1.rules(tr + va)
        self.assertEqual(spec["E010"]["cut"], 80.0)
        self.assertEqual(spec["E011"]["cut"], 50.0)
        self.assertFalse(spec["E010"]["keep"](self.rec("long", 90.0, 0, 0)))     # kalabalik long'a yigilmis
        self.assertTrue(spec["E010"]["keep"](self.rec("short", 90.0, 0, 0)))     # short icin hizali 10
        self.assertFalse(spec["E011"]["keep"](self.rec("short", 0, 90.0, 0)))    # buyukler long: short'u desteklemez
        self.assertFalse(spec["E012"]["keep"](self.rec("short", 0, 0, 0.3)))
        self.assertTrue(spec["E012"]["keep"](self.rec("long", 0, 0, 0.3)))
        self.assertIsNone(spec["E012"]["keep"](self.rec("long", 0, 0, None)))

    def test_preregistered_in_repo(self):
        from orion.__main__ import REGISTRY
        from orion.lab.registry import Registry
        exps = Registry(REGISTRY).experiments()
        for eid in ("E010", "E011", "E012"):
            self.assertIn(eid, exps)
            self.assertIn("Holm", exps[eid]["success"])


class TestFollowupWiring(unittest.TestCase):
    def test_family_has_alpha_and_text_survives_other_scheme(self):
        from orion.lab import followup
        for eid in followup.FAMILY:
            self.assertIn(eid, a3.ALPHA)                       # eskiden KeyError (Holm)
        chk = {c: {"status": "gecti", "detail": ""} for c in a3.E.CHECKS}
        v = {"n_kept": 10, "n_all": 20, "kept": {"mean": 0.1}, "all": {"mean": 0.0}, "delta": 0.1,
             "delta_ci": [0.0, 0.2], "pf_gain": 0.1}
        r = {"kind": "filtre", "scheme": "st", "rule": "x", "splits": {"dogrulama": v}, "checks": chk,
             "decision": ("FAILED", "y")}
        self.assertIn("birincil ST", a3.text({"E013": r}, ("E013",)))   # eskiden KeyError secondary_st
        r.update(secondary="fx", secondary_st={"dogrulama": {"delta": 0.05}})
        self.assertIn("FX farki +0.050R", a3.text({"E013": r}, ("E013",)))

    def test_holdout_not_opened_without_2026_measurements(self):
        from unittest import mock
        from orion.__main__ import REGISTRY
        from orion.lab import followup
        from orion.lab.registry import Registry
        recs = synth(n=200, start=W._ms(2026, 2))
        for i, r in enumerate(recs):
            r["symbol"] = "BTC"
            r["features"]["crowd_ls_pct"] = 40.0 if i < 100 else None   # yarisinda metrics yok
        with mock.patch.object(followup.baseline, "load", return_value=recs):
            cov = followup.holdout_coverage(None, ["BTC"], "E013", Registry(REGISTRY))
        self.assertEqual((cov["n"], cov["known"]), (200, 100))
        self.assertFalse(cov["ok"])
        for r in recs:
            r["features"]["crowd_ls_pct"] = 40.0
        with mock.patch.object(followup.baseline, "load", return_value=recs):
            self.assertTrue(followup.holdout_coverage(None, ["BTC"], "E013", Registry(REGISTRY))["ok"])

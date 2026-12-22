"""ORION A2: oz degerlendirme kapisi, yeni durum modeli, 12 baslikli rapor."""

import tempfile
import unittest
from pathlib import Path

from bot.risk import realized_pnl
from orion.lab import baseline
from orion.lab import evaluate as E
from orion.lab import report
from orion.lab import walkforward as W
from orion.lab.registry import Registry, RegistryError

F = dict(title="t", hypothesis="h", null="n", metric="m", baseline="b", data="d", split="s", success="c")


def synth(n=1200, start=None, edge=0.6, seed=3):
    """Zaman sirali sentetik sinyaller. 'iyi' olcusu True olanlarin R'si `edge` kadar yuksek."""
    import random
    rnd = random.Random(seed)  # nosec B311 - test verisi
    t0 = start or W._ms(2024, 8)
    out = []
    for i in range(n):
        good = rnd.random() < 0.4
        r = rnd.gauss(0.0, 1.0) + (edge if good else -0.1)
        out.append({"symbol": f"C{i % 40}", "bar_ts": t0 + i * 3_600_000 * 8, "side": "long",
                    "fx_r": r, "st_r": r, "fx_fee": 0.05, "st_fee": 0.05,
                    "features": {"taker_share": 0.7 if good else 0.3, "btc_st_dir": 1 if i % 2 else -1,
                                 "rv_pct": (i % 4) / 4}})
    return out


def keep_good(r):
    return r["features"]["taker_share"] > 0.5


class TestFee(unittest.TestCase):
    def test_fee_recovered_from_net_pnl(self):
        for side, entry, exit_ in (("long", 100.0, 107.0), ("short", 50.0, 52.5), ("long", 2.0, 1.9)):
            pnl, fees = realized_pnl(side, entry, exit_, 3.7, 0.0006)
            self.assertAlmostEqual(baseline.fee_of(side, entry, exit_, pnl, 0.0006), fees, places=9)
        self.assertEqual(baseline.fee_of("long", None, 1.0, 1.0, 0.0006), 0.0)


class TestEvaluate(unittest.TestCase):
    def test_real_edge_passes_all_checks(self):
        res = E.evaluate_filter(synth(), keep_good, features=["taker_share"], bad_coins=[], leak_errors=[])
        self.assertEqual({c: v["status"] for c, v in res["checks"].items()}, {c: "gecti" for c in E.CHECKS})
        self.assertEqual(res["gate"], [])
        v = res["splits"]["dogrulama"]
        self.assertGreater(v["delta_ci"][0], 0)
        self.assertLess(v["perm_p"], 0.05)

    def test_random_filter_fails_baseline(self):
        res = E.evaluate_filter(synth(edge=-0.1), lambda r: r["bar_ts"] % 3 == 0, features=["taker_share"],
                                bad_coins=[], leak_errors=[])
        self.assertEqual(res["checks"]["taban"]["status"], "kaldi")
        self.assertTrue(res["gate"])

    def test_missing_inputs_are_not_passes(self):
        res = E.evaluate_filter(synth(), keep_good, features=["taker_share"])   # kalite + sizinti calismadi
        self.assertEqual((res["checks"]["veri"]["status"], res["checks"]["sizinti"]["status"]), ("yok", "yok"))
        self.assertIn("veri: yok", res["gate"])

    def test_leak_unknown_feature_and_holdout(self):
        res = E.evaluate_filter(synth(), keep_good, features=["gelecek_fiyat"], bad_coins=[], leak_errors=[])
        self.assertEqual(res["checks"]["sizinti"]["status"], "kaldi")
        recs = synth() + synth(n=50, start=W._ms(2026, 2))
        res = E.evaluate_filter(recs, keep_good, features=["taker_share"], bad_coins=[], leak_errors=[])
        self.assertEqual(res["checks"]["sizinti"]["status"], "kaldi")
        res = E.evaluate_filter(synth(), keep_good, features=["taker_share"], bad_coins=[], leak_errors=["x"])
        self.assertEqual(res["checks"]["sizinti"]["status"], "kaldi")

    def test_cost_and_bad_data(self):
        recs = synth()
        for r in recs:
            r["fx_fee"] = 2.0          # komisyon x2 tum kazanci yer
        res = E.evaluate_filter(recs, keep_good, features=["taker_share"], bad_coins=[], leak_errors=[])
        self.assertEqual(res["checks"]["maliyet"]["status"], "kaldi")
        res = E.evaluate_filter(synth(), keep_good, features=["taker_share"], bad_coins=["C1", "C2"], leak_errors=[])
        self.assertEqual(res["checks"]["veri"]["status"], "kaldi")

    def test_small_sample_and_missing_feature(self):
        recs = synth(n=150)
        res = E.evaluate_filter(recs, lambda r: None if r["features"]["btc_st_dir"] == 1 else keep_good(r),
                                features=["taker_share"], bad_coins=[], leak_errors=[])
        self.assertEqual(res["checks"]["orneklem"]["status"], "kaldi")
        self.assertGreater(res["no_feature"], 0)


class TestRegimes(unittest.TestCase):
    def test_vol_threshold_from_training_only(self):
        tr = synth(n=200, start=W._ms(2022, 1))
        for r in tr:
            r["features"]["rv_pct"] = 0.9
        va = synth(n=200)
        for r in va:
            r["features"]["rv_pct"] = 0.1
        self.assertEqual(E.vol_threshold(tr + va), 0.9)       # dogrulama degerleri esigi etkilemez
        res = E.evaluate_filter(tr + va, keep_good, features=["taker_share"], bad_coins=[], leak_errors=[])
        self.assertEqual(res["vol_cut"], 0.9)
        self.assertTrue(all("dusuk" in g for g in res["regimes"]))


class TestStatusModel(unittest.TestCase):
    def reg(self):
        r = Registry(Path(tempfile.mkdtemp()) / "r.jsonl")
        r.create("E1", **F)
        r.set_status("E1", "TESTING")
        return r

    def test_promising_needs_engine_gate(self):
        r = self.reg()
        with self.assertRaises(RegistryError):
            r.set_status("E1", "PROMISING", "iyi gorunuyor")          # motor sonucu yok
        bad = E.evaluate_filter(synth(edge=-0.1), lambda r: r["bar_ts"] % 3 == 0, features=["taker_share"],
                                bad_coins=[], leak_errors=[])
        r.add_result("E1", bad)
        with self.assertRaises(RegistryError):
            r.set_status("E1", "PROMISING", "yine de")               # kapidan gecmez
        good = E.evaluate_filter(synth(), keep_good, features=["taker_share"], bad_coins=[], leak_errors=[])
        r.add_result("E1", good)
        r.set_status("E1", "PROMISING", "kapi gecildi", actor="motor")
        with self.assertRaises(RegistryError):
            r.set_status("E1", "PAPER_TRADING", "atla")               # golge atlanamaz
        r.set_status("E1", "SHADOW_TESTING", "golge basladi")
        with self.assertRaises(RegistryError):
            r.set_status("E1", "PAPER_TRADING", "erken")              # golge sonucu yok
        r.add_result("E1", {"split": "golge", "n": 12, "days": 30, "delta": 0.1, "checks": good["checks"]})
        with self.assertRaises(RegistryError):
            r.set_status("E1", "PAPER_TRADING", "az islem")           # n < 30
        r.add_result("E1", {"split": "golge", "n": 40, "days": 30, "delta": 0.1, "checks": good["checks"]})
        r.set_status("E1", "PAPER_TRADING", "golge tamam")
        r.add_result("E1", {"split": "paper", "n": 35, "days": 29, "delta": 0.05, "checks": good["checks"]})
        with self.assertRaises(RegistryError):
            r.set_status("E1", "APPROVED_FOR_HUMAN_REVIEW", "ajan onayi", actor="ajan")
        with self.assertRaises(RegistryError):
            r.set_status("E1", "APPROVED_FOR_HUMAN_REVIEW", "motor onayi", actor="motor")
        r.set_status("E1", "APPROVED_FOR_HUMAN_REVIEW", "insan inceledi", actor="insan")
        with self.assertRaises(RegistryError):
            r.set_status("E1", "FAILED", "son durum degismez")
        self.assertEqual(r.get("E1")["status"], "APPROVED_FOR_HUMAN_REVIEW")

    def test_reference_needs_no_checks_and_comments(self):
        r = Registry(Path(tempfile.mkdtemp()) / "r.jsonl")
        r.create("E0", **{**F, "null": "-"})
        r.set_status("E0", "TESTING")
        r.add_result("E0", {"split": "egitim", "x": 1})
        r.add_comment("E0", "sonraki", "Taker payini dene")
        with self.assertRaises(RegistryError):
            r.add_comment("E0", "sonraki", "R 0.3 artti", actor="ajan")   # ajan sayi yazamaz
        with self.assertRaises(RegistryError):
            r.add_comment("E0", "uydurma", "x")
        r.add_comment("E0", "zayiflik", "Tek borsa verisi", actor="ajan")
        self.assertEqual(len(r.get("E0")["comments"]), 2)

    def test_repo_registry_maps_to_new_model(self):
        from orion.__main__ import REGISTRY
        exps = Registry(REGISTRY).experiments()
        self.assertEqual(exps["E000"]["status"], "TESTING")
        self.assertEqual(exps["E003"]["status"], "RESEARCHING")   # eski "planned" olayi
        self.assertEqual(exps["E001"]["status"], "FAILED")        # A3 motor karari


class TestHoldoutRequired(unittest.TestCase):
    def test_followup_needs_2026_confirmation(self):
        r = Registry(Path(tempfile.mkdtemp()) / "r.jsonl")
        r.create("E9", holdout_required="evet", **F)
        r.set_status("E9", "TESTING")
        good = E.evaluate_filter(synth(), keep_good, features=["taker_share"], bad_coins=[], leak_errors=[])
        r.add_result("E9", good)
        with self.assertRaises(RegistryError):
            r.set_status("E9", "PROMISING", "dogrulama yeterli sanildi")      # 2026 sonucu yok
        r.open_holdout("E9", "kapi gecildi")
        bad_h = E.holdout_check(synth(n=400, start=W._ms(2026, 2), edge=-0.5), keep_good, "fx")
        self.assertFalse(bad_h["holdout_ok"])
        r.add_result("E9", {**bad_h, "checks": good["checks"]})
        with self.assertRaises(RegistryError):
            r.set_status("E9", "PROMISING", "yine de")
        ok_h = E.holdout_check(synth(n=600, start=W._ms(2026, 2), edge=0.8), keep_good, "fx")
        self.assertTrue(ok_h["holdout_ok"], ok_h["holdout_fails"])
        r.add_result("E9", {**ok_h, "checks": good["checks"]})
        r.set_status("E9", "PROMISING", "2026 da tuttu", actor="motor")
        from orion.lab import report
        txt = report.build(r.get("E9"))
        self.assertIn("Dokunulmaz test 2026 (FX): tutulan", txt)          # 2026 sonucu raporda gorunur
        self.assertIn("Dokunulmaz test (onceden yazili olcut): TUTTU", txt)

    def test_holdout_check_ignores_non_2026_and_needs_positive_mean(self):
        recs = synth(n=600, start=W._ms(2026, 2), edge=0.3)
        for x in recs:
            x["fx_r"] -= 1.0                                   # fark var ama tutulanlar zararda
        h = E.holdout_check(recs + synth(n=300), keep_good, "fx")
        self.assertFalse(h["holdout_ok"])
        self.assertTrue(any("tutulan ort" in f for f in h["holdout_fails"]))
        self.assertEqual(h["stats"]["n_all"], 600)            # 2024-2025 sinyalleri sayilmaz

    def test_followup_specs_use_recorded_cuts(self):
        from orion.__main__ import REGISTRY
        from orion.lab import followup
        reg = Registry(REGISTRY)
        sp = followup.specs(reg)
        self.assertAlmostEqual(sp["E013"]["cut"], 64.63)
        long_hi = {"side": "long", "features": {"crowd_ls_pct": 70.0, "taker_share": 0.9}}
        short_hi = {"side": "short", "features": {"crowd_ls_pct": 70.0, "taker_share": 0.1}}
        self.assertFalse(sp["E013"]["keep"](long_hi))      # kalabalik long'a yigilmis
        self.assertTrue(sp["E013"]["keep"](short_hi))
        self.assertTrue(sp["E014"]["keep"](short_hi))      # short: hizali taker 0.9, hizali kalabalik 30
        self.assertIsNone(sp["E014"]["keep"]({"side": "long", "features": {"crowd_ls_pct": None, "taker_share": 0.9}}))
        for eid in followup.FAMILY:
            self.assertEqual(reg.get(eid)["holdout_required"], "evet")


class TestReport(unittest.TestCase):
    def test_twelve_sections_with_engine_numbers(self):
        r = Registry(Path(tempfile.mkdtemp()) / "r.jsonl")
        r.create("E1", **F)
        r.set_status("E1", "TESTING")
        r.add_result("E1", E.evaluate_filter(synth(), keep_good, features=["taker_share"], bad_coins=[], leak_errors=[]))
        r.add_comment("E1", "sonraki", "Rejim kirilimini genislet", actor="ajan")
        txt = report.build(r.get("E1"))
        for t in report.TITLES.values():
            self.assertIn(t, txt)
        self.assertEqual(len(report.TITLES), 12)
        self.assertIn("PROMISING kapisindan GECER", txt)
        self.assertIn("Yorum (ajan): Rejim kirilimini genislet", txt)
        self.assertIn("[gecti] taban", txt)

    def test_reference_report(self):
        from orion.__main__ import REGISTRY
        txt = report.build(Registry(REGISTRY).get("E000"))
        self.assertIn("Referans olcum", txt)
        self.assertIn("dogrulama n=9333", txt)


if __name__ == "__main__":
    unittest.main()

"""Odak motoru (docs/orion/ODAK.md): kanit seviyesi yalniz motor kaydindan, zayif ipucu odak sayilmaz, alan = parent
koku, takip butcesi + alfa harcama + ust uste iki dusus durdurur, motor kayda hic yazmaz."""
import unittest
from pathlib import Path

from orion.lab import focus as F


def exp(eid, status="FAILED", parent=None, created=0, promoted=None, results=(), title=""):
    h = [{"ts": promoted, "status": "PROMISING"}] if promoted is not None else []
    return {"id": eid, "status": status, "parent": parent, "created": created, "history": h,
            "results": list(results), "title": title or eid}


def valid(ci):
    return {"split": "dogrulama", "splits": {"dogrulama": {"delta": sum(ci) / 2, "delta_ci": list(ci)}}}


class TestLevels(unittest.TestCase):
    def test_level_rules(self):
        self.assertEqual(F.level(exp("A", "PROMISING")), 2)
        self.assertEqual(F.level(exp("A", "SHADOW_TESTING")), 3)
        self.assertEqual(F.level(exp("A", "TESTING", results=[{"split": "golge", "decision": "aday_insana"}])), 3)
        self.assertEqual(F.level(exp("A", "FAILED", results=[valid((0.01, 0.2))])), 1)
        self.assertEqual(F.level(exp("A", "FAILED", results=[valid((-0.01, 0.2))])), 0)
        self.assertEqual(F.level(exp("A", "FAILED", results=[{"split": "golge", "decision": "aday_insana"}])), 0)

    def test_weak_hint_is_not_focus(self):
        a = F.analyze({"A": exp("A", results=[valid((0.01, 0.2))]), "B": exp("B", "PROMISING", parent="A", promoted=5)})
        self.assertEqual([f["area"] for f in a["focus"]], ["A"])     # alan = kok; en iyi B
        self.assertEqual(a["focus"][0]["best"], "B")
        a = F.analyze({"A": exp("A", results=[valid((0.01, 0.2))])})
        self.assertEqual((a["focus"], a["weak_hints"]), ([], ["A"]))


class TestBudget(unittest.TestCase):
    def base(self, *follow):
        e = {"R": exp("R"), "P": exp("P", "PROMISING", parent="R", created=1, promoted=10),
             "S": exp("S", "FAILED", parent="R", created=2)}         # kazanc ONCESI kardes: takip sayilmaz
        for k, st in enumerate(follow):
            e[f"T{k}"] = exp(f"T{k}", st, parent="P", created=20 + k)
        return F.analyze(e)["focus"][0]

    def test_alpha_halves_and_budget(self):
        f = self.base()
        self.assertEqual((f["followups"], f["next_alpha"], f["budget_left"]), ([], 0.05, 3))
        self.assertIn("golge", f["next"])
        f = self.base("FAILED")
        self.assertEqual((f["next_alpha"], f["budget_left"], f["stopped"]), (0.025, 2, False))

    def test_pending_blocks_and_two_fails_stop(self):
        self.assertIn("bekleyen takip", self.base("TESTING")["next"])
        f = self.base("FAILED", "REJECTED")
        self.assertTrue(f["stopped"])
        self.assertIsNone(f["next_alpha"])
        self.assertIn("odak bitti", f["next"])
        f = self.base("FAILED", "PROMISING", "FAILED")
        self.assertEqual((f["budget_left"], f["stopped"]), (0, False))
        self.assertIn("butcesi doldu", f["next"])

    def test_ranking_level_first(self):
        e = {"A": exp("A", "PROMISING", promoted=1), "B": exp("B", "SHADOW_TESTING")}
        self.assertEqual([f["area"] for f in F.analyze(e)["focus"]], ["B", "A"])


class TestRealRegistry(unittest.TestCase):
    def test_reads_only(self):
        from orion.__main__ import REGISTRY
        from orion.lab.registry import Registry
        before = Path(REGISTRY).read_bytes()
        a = F.analyze(Registry(REGISTRY).experiments())
        F.text(a)
        self.assertEqual(Path(REGISTRY).read_bytes(), before)
        self.assertNotIn("E031", [f["best"] for f in a["focus"]])     # 2026'da dusen deney odak olamaz


if __name__ == "__main__":
    unittest.main()

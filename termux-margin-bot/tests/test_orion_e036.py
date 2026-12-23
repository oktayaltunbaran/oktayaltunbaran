"""E036 (2026 sema karsilastirmasi): on kayit zorunlu, kapsam yetmezse 2026 acilmaz, tek bakis,
on kayitli bes kosul, gecse bile durum TESTING (bot ayari degismez)."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orion.lab import e036
from orion.lab.registry import Registry

REAL = Path(__file__).resolve().parent.parent / "orion" / "experiments" / "registry.jsonl"


def side(n, end, p50, halt):
    return {"signals": n, "real": {"n": n, "end": end, "max_dd": 100.0, "pf": 1.1},
            "mc": {"end_p50": p50, "end_p05": p50 - 100, "end_p95": p50 + 100, "p_halt": halt}}


class Base(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        self.path = d / "r.jsonl"
        self.path.write_text("".join(ln for ln in REAL.read_text(encoding="utf-8").splitlines(True)
                                     if '"E036"' not in ln), encoding="utf-8")
        self.reg = Registry(self.path)


class TestE036(Base):
    def test_window_and_preregistration(self):
        import datetime as dt
        self.assertEqual(e036.WINDOW[0], int(dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc).timestamp() * 1000))
        e036.preregister(self.reg)
        e = self.reg.get("E036")
        self.assertEqual((e["status"], e["parent"], e["holdout"]), ("TESTING", "E016", None))
        self.assertIn("GORULDU", e["data"])                 # ST tarafinin gorulmus oldugu kayitta

    def test_coverage_gate(self):
        c = {"seen": 100, "label_mismatch": 0}
        self.assertFalse(e036.coverage({"recs": [0] * 94, "counts": c})["ok"])
        self.assertTrue(e036.coverage({"recs": [0] * 95, "counts": c})["ok"])
        self.assertFalse(e036.coverage({"recs": [0] * 99, "counts": dict(c, label_mismatch=1)})["ok"])

    def decide(self, fx, st, st_mean=0.1, fee2=0.05, n=500):
        recs = [{"symbol": "A", "bar_ts": 0, "sig": None, "blocked": False, "fx_r": 0.0, "fx_fee": 0.0, "st_r": st_mean, "st_fee": 0.0}] * n
        sides = iter([fx, st])
        with mock.patch.object(e036, "_side", side_effect=lambda *a: next(sides)), \
                mock.patch.object(e036.P, "load", return_value=[]), \
                mock.patch.object(e036, "_per_trade", side_effect=[{"mean": -0.1}, {"mean": st_mean, "fee2_mean": fee2}]):
            return e036.run(None, {"recs": recs, "base": None, "counts": {"seen": n, "label_mismatch": 0}})

    def test_five_conditions(self):
        good = self.decide(side(500, 2000, 1950, 1.0), side(300, 3400, 3300, 0.0))
        self.assertEqual((good["decision"], good["fails"]), ("st_daha_iyi", []))
        self.assertEqual(self.decide(side(500, 3500, 1950, 1.0), side(300, 3400, 3300, 0.0))["decision"], "dustu")
        self.assertEqual(self.decide(side(500, 2000, 1950, 0.0), side(300, 3400, 3300, 0.1))["decision"], "dustu")
        self.assertEqual(self.decide(side(500, 2000, 1950, 1.0), side(300, 3400, 3300, 0.0), fee2=-0.01)["decision"],
                         "dustu")
        self.assertEqual(self.decide(side(500, 2000, 1950, 1.0), side(300, 3400, 3300, 0.0), n=50)["decision"], "dustu")

    def test_record_pass_stays_testing_fail_is_final(self):
        e036.preregister(self.reg)
        self.reg.open_holdout("E036", "test")
        out = self.decide(side(500, 2000, 1950, 1.0), side(300, 3400, 3300, 0.0))
        self.assertIn("kullanicinin", e036.record(self.reg, out))
        self.assertEqual(self.reg.get("E036")["status"], "TESTING")
        bad = self.decide(side(500, 3500, 3500, 0.0), side(300, 3400, 3300, 0.0))
        self.assertIn("FAILED", e036.record(self.reg, bad))
        self.assertEqual(self.reg.get("E036")["status"], "FAILED")

    def test_cli_refuses_second_look_and_without_prereg(self):
        from orion import __main__ as M
        old = M.REGISTRY
        M.REGISTRY = self.path
        try:
            args = type("A", (), {"on_kayit": False, "dokunulmaz": True, "mc": 0})()
            with self.assertRaises(Exception):
                M.e036_cmd(None, args)                       # on kayit yok
            e036.preregister(self.reg)
            self.reg.open_holdout("E036", "test")
            self.assertEqual(M.e036_cmd(None, args), 0)       # zaten acik: veritabanina dokunmadan cikar
        finally:
            M.REGISTRY = old


if __name__ == "__main__":
    unittest.main()

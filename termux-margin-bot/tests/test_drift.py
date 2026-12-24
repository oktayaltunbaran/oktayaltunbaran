"""K0 sapma bekcisi (bot/drift.py + orion/lab/k0.py): yalniz risk modunda acilmis islemler, son N islem tek
karsilastirma, bant alti/ustu, bildirim yalniz 'alt'a giris/cikista bir kez, referans yoksa sessiz, islem/ayar yok."""
import unittest
from types import SimpleNamespace as NS

from bot import drift
from orion.lab import k0

REF = {"grid": {"5": {"cum_r": {"p05": -3.0, "p50": -1.0, "p95": 8.0}, "dd_r": {"p05": 0, "p50": 2, "p95": 3.5},
                      "streak": {"p05": 0, "p50": 2, "p95": 5}},
                "10": {"cum_r": {"p05": -5.0, "p50": -1.0, "p95": 15.0}, "dd_r": {"p05": 0, "p50": 3, "p95": 6.0},
                       "streak": {"p05": 0, "p50": 3, "p95": 10}}}}


def tr(i, pnl, rm="risk", mode="paper"):
    return NS(id=i, mode=mode, status="closed", pnl_usdt=pnl, closed_at=1000 + i, meta={"risk_mode": rm})


class FakeStorage:
    def __init__(self, trades):
        self.trades, self.kv = trades, {}

    def closed_trades(self, since, mode=None):
        return [t for t in self.trades if mode is None or t.mode == mode]

    def get(self, k, d=None):
        return self.kv.get(k, d)

    def set(self, k, v):
        self.kv[k] = v


class TestEvaluate(unittest.TestCase):
    def test_window_stats(self):
        w = drift.window_stats([1, -1, -1, 2, -1])
        self.assertEqual((w["cum_r"], w["dd_r"], w["streak"]), (0, 2, 2))
        self.assertEqual(drift.window_stats([1, -1, -1, 2, -1]), k0.window_stats([1, -1, -1, 2, -1]))   # tek tanim

    def test_few_and_missing_ref(self):
        self.assertEqual(drift.evaluate(REF, [1, 1])["status"], "az")
        self.assertEqual(drift.evaluate(None, [1] * 20)["status"], "referans_yok")

    def test_uses_last_N_largest_grid(self):
        r = drift.evaluate(REF, [-5.0] * 3 + [1.0] * 10)    # eski kayiplar son 10'da yok
        self.assertEqual((r["N"], r["status"]), (10, "bant"))
        r = drift.evaluate(REF, [-1.0] * 7)                 # N=5: -5 < -3 ve seri 5 = sinir (asmaz)
        self.assertEqual((r["N"], r["status"]), (5, "alt"))
        self.assertTrue(any("%5" in x for x in r["reasons"]))
        self.assertEqual(drift.evaluate(REF, [2.0] * 5)["status"], "ust")

    def test_only_risk_mode_trades(self):
        ts = [tr(1, -21, rm="fixed"), tr(2, 21, mode="live")] + [tr(i, 21) for i in range(3, 8)]
        r = drift.report(ts, "paper", 21.0, REF)
        self.assertEqual((r["n"], r["total_r"]), (5, 5.0))


class TestCheck(unittest.TestCase):
    def cfg(self, rm="risk"):
        return NS(risk_mode=rm, mode="paper", risk_per_trade_usdt=21.0, max_open_positions=27)

    def test_notify_only_on_entering_and_leaving_alt(self):
        st, sent = FakeStorage([tr(i, -21) for i in range(7)]), []
        orig = drift.load_ref
        drift.load_ref = lambda path=drift.REF_PATH: REF
        try:
            drift.check(st, self.cfg(), sent.append)
            drift.check(st, self.cfg(), sent.append)                   # ayni durum: tekrar yok
            self.assertEqual(len(sent), 1)
            self.assertIn("ALTINDA", sent[0])
            st.trades += [tr(100 + i, 63) for i in range(10)]
            drift.check(st, self.cfg(), sent.append)                   # banda dondu: bir bildirim
            self.assertEqual(len(sent), 2)
            self.assertIn(st.kv[drift.STATE_KEY]["status"], ("bant", "ust"))
        finally:
            drift.load_ref = orig

    def test_silent_in_fixed_mode_and_with_few_trades(self):
        sent = []
        self.assertIsNone(drift.check(FakeStorage([tr(i, -21) for i in range(9)]), self.cfg("fixed"), sent.append))
        drift.check(FakeStorage([tr(1, -21)]), self.cfg(), sent.append)
        self.assertEqual(sent, [])


class TestReference(unittest.TestCase):
    def test_band_percentiles(self):
        b = k0.band([1.0, -1.0] * 30, grid=(10,))
        self.assertEqual(b["10"]["cum_r"]["p50"], 0.0)
        self.assertEqual(b["10"]["windows"], 51)
        self.assertEqual(k0.band([1.0] * 12, grid=(10,)), {})       # yeterli pencere yok

    def test_shipped_reference_is_valid(self):
        ref = drift.load_ref()
        self.assertIsNotNone(ref, "bot/drift_ref.json yok: python -m orion k0 --yaz")
        self.assertEqual(ref["version"], k0.REF_VERSION)
        for n, g in ref["grid"].items():
            self.assertLessEqual(g["cum_r"]["p05"], g["cum_r"]["p50"])
            self.assertLessEqual(g["cum_r"]["p50"], g["cum_r"]["p95"])
            self.assertGreater(g["windows"], 100)
        self.assertIn("20M", ref["liquidity"])


if __name__ == "__main__":
    unittest.main()


class TestEngineIntegration(unittest.TestCase):
    def test_command_and_failure_never_blocks_close(self):
        from unittest import mock
        from tests.test_engine import Harness
        h = Harness()
        h.cmd("/sapma")
        self.assertIn("Sapma bekcisi", h.tg.texts())
        self.assertIn("henuz az islem", h.tg.texts())
        h.eng.run_cycle()
        pid = list(h.eng.pending)[0]
        h.press(f"open:{pid}")
        t = h.st.open_trades()[0]
        self.assertEqual(t.meta.get("risk_mode"), "risk")
        with mock.patch.object(drift, "check", side_effect=RuntimeError("bozuk")):
            h.eng.finalize(t, h.price, "TEST")              # bekci patlasa da islem kapanir
        self.assertEqual(h.st.closed_trades(0)[0].exit_reason, "TEST")

    def test_fixed_mode_command_explains(self):
        from tests.test_engine import Harness
        h = Harness(risk_mode="fixed")
        h.cmd("/sapma")
        self.assertIn("yalniz Supertrend", h.tg.texts())

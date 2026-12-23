"""E032 (E013 ileriye donuk golge): pencere on kayittan sonra ve sabit, kural E013'un birebir aynisi,
hazir olmadan sonuca bakilmaz ve kayda yazilmaz, tek bakis, on kayitli karar kurallari."""
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orion.lab import e032
from orion.lab import labels as L
from orion.lab.registry import Registry

REAL = Path(__file__).resolve().parent.parent / "orion" / "experiments" / "registry.jsonl"


def rec(i, kept, r, sym="BTC"):
    pct = 10.0 if kept else 90.0          # long: hizali = pct; esik E010 ~64.6
    return {"symbol": sym, "bar_ts": e032.WINDOW[0] + i * 7_200_000, "side": "long", "st_r": r, "st_fee": 0.01,
            "features": {"crowd_ls_pct": pct}}


class Base(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d, True)
        self.reg_path = self.d / "r.jsonl"
        lines = [ln for ln in REAL.read_text(encoding="utf-8").splitlines(True) if '"E032"' not in ln]
        self.reg_path.write_text("".join(lines), encoding="utf-8")
        self.reg = Registry(self.reg_path)


class TestPreregistration(Base):
    def test_window_after_registration_and_fixed_alpha(self):
        import datetime as dt
        self.assertGreaterEqual(e032.WINDOW[0], int(dt.datetime(2026, 12, 24, tzinfo=dt.timezone.utc).timestamp() * 1000))
        self.assertEqual(e032.WINDOW[1] - e032.WINDOW[0] > 180 * 86_400_000, True)
        from orion.lab import focus
        self.assertEqual(e032.ALPHA, focus.ALPHA)            # odak butcesinin ilk takibi

    def test_rule_is_e013(self):
        from orion.lab import followup
        k, ref = e032.keep(self.reg), followup.specs(self.reg)["E013"]["keep"]
        for side in ("long", "short"):
            for x in (0.0, 64.62, 64.63, 64.64, 100.0, None):
                r = {"side": side, "features": {"crowd_ls_pct": x}}
                self.assertEqual(k(r), ref(r))

    def test_preregister_once_and_is_followup_of_e013(self):
        e032.preregister(self.reg)
        e = self.reg.get("E032")
        self.assertEqual((e["status"], e["parent"]), ("TESTING", "E013"))
        with self.assertRaises(Exception):
            e032.preregister(self.reg)
        from orion.lab import focus
        f = [x for x in focus.analyze(self.reg.experiments())["focus"] if x["area"] == "E010"][0]
        self.assertIn("E032", f["followups"])
        self.assertIn("bekleyen takip", f["next"])


class TestDecision(Base):
    def setUp(self):
        super().setUp()
        e032.preregister(self.reg)
        self.conn = sqlite3.connect(":memory:")
        from orion.data import archive
        self.conn.executescript(archive.SCHEMA)
        L.ensure(self.conn)
        self.addCleanup(self.conn.close)

    def run_with(self, recs, ready=True):
        cov = {"ready": ready, "why": [] if ready else ["arsiv pencere sonuna ulasmadi"], "n": len(recs),
               "closed": len(recs), "liquid": len(recs), "known": len(recs)}
        with mock.patch.object(e032, "coverage", return_value=cov), \
                mock.patch.object(e032.baseline, "load", return_value=recs):
            return e032.decide(self.conn, self.reg)

    def test_not_ready_does_not_look_or_write(self):
        before = self.reg_path.read_bytes()
        with mock.patch.object(e032, "evaluate") as ev:
            msg = self.run_with([], ready=False)
        ev.assert_not_called()
        self.assertIn("sonuca bakilmadi", msg)
        self.assertEqual(self.reg_path.read_bytes(), before)

    def test_coverage_on_empty_archive_not_ready(self):
        cov = e032.coverage(self.conn, self.reg)
        self.assertFalse(cov["ready"])
        txt = e032.text(cov, self.reg.get("E032"))
        self.assertIn("getiri GOSTERILMEZ", txt)

    def test_coverage_counts_only_core_window_signals(self):
        cols = [r[1] for r in self.conn.execute("PRAGMA table_info(signals)")]
        def put(sym, ts, pnl, fund):
            row = {c: None for c in cols}
            row.update(symbol=sym, bar_ts=ts, side="long", label_version=L.LABEL_VERSION, feature_version="f2",
                       st_pnl=pnl, st_funding=fund)
            self.conn.execute(f"INSERT INTO signals ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                              [row[c] for c in cols])
        w0 = e032.WINDOW[0]
        put("BTC", w0, 1.0, 0.0)
        put("ETH", w0 + 7_200_000, None, None)        # hala acik
        put("ZZZ", w0, 1.0, 0.0)                     # cekirdek degil
        put("BTC", w0 - 7_200_000, 1.0, 0.0)          # pencere oncesi
        with mock.patch.object(e032.baseline, "load", return_value=[]):
            cov = e032.coverage(self.conn, self.reg)
        self.assertEqual((cov["n"], cov["closed"]), (2, 1))
        self.assertFalse(cov["ready"])

    def test_clear_effect_passes_and_stays_testing(self):
        recs = [rec(i, i % 3 != 0, (1.0 if i % 2 else 0.2) if i % 3 != 0 else -0.9) for i in range(300)]
        msg = self.run_with(recs)
        e = self.reg.get("E032")
        self.assertEqual(e["status"], "TESTING", msg)
        self.assertEqual(e["results"][-1]["decision"], "aday_insana")
        self.assertIn("insanin", msg)

    def test_small_sample_fails_and_second_look_refused(self):
        recs = [rec(i, i % 2 == 0, 1.0 if i % 2 == 0 else -1.0) for i in range(120)]   # TUT 60 < 100
        msg = self.run_with(recs)
        self.assertIn("FAILED", msg)
        self.assertIn("TUT n=60", msg)
        self.assertEqual(self.reg.get("E032")["status"], "FAILED")
        self.assertIn("yeniden degerlendirilmez", self.run_with(recs))

    def test_no_effect_fails(self):
        recs = [rec(i, i % 4 != 0, 0.5 if i % 3 == 0 else -0.2) for i in range(480)]   # filtre sonuctan bagimsiz
        self.assertIn("FAILED", self.run_with(recs))

    def test_window_bounds(self):
        recs = [rec(i, True, 1.0) for i in range(150)]
        out = [dict(r, bar_ts=e032.WINDOW[1]) for r in recs] + [dict(r, bar_ts=e032.WINDOW[0] - 1) for r in recs]
        msg = self.run_with(out)
        self.assertIn("olculebilen sinyal yok", msg)


if __name__ == "__main__":
    unittest.main()

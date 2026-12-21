"""Bulgu karnesi: kayit, tekrar engeli, zamaninda/gec olcum, yonlu getiri, rapor ve uc noktalar."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from scanner import scorecard as sc

H = 3_600_000
T0 = 1_700_000_000_000


def row(sym, bias, score=7.0, price=100.0):
    return {"symbol": sym, "bias": bias, "score": score, "price": price,
            "hits": [{"type": "volume_spike"}, {"type": "breakout"}]}


class TestScorecard(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        sc.ensure(self.c)

    def test_record_and_dedup(self):
        n = sc.record(self.c, [row("A/USDT", "bull"), row("B/USDT", "bear")], T0, "1h", {"BTC/USDT": 50000})
        self.assertEqual(n, 2)
        # 1 saat sonra ayni cift ayni yon: tekrar sayilmaz; ters yon sayilir
        n = sc.record(self.c, [row("A/USDT", "bull"), row("A/USDT", "bear")], T0 + H, "1h", {})
        self.assertEqual(n, 1)
        # 4 saatten sonra yeniden kaydedilebilir
        self.assertEqual(sc.record(self.c, [row("A/USDT", "bull")], T0 + 5 * H, "1h", {}), 1)
        hits = json.loads(self.c.execute("SELECT hits FROM scan_findings LIMIT 1").fetchone()[0])
        self.assertEqual(hits, ["breakout", "volume_spike"])

    def test_bad_price_skipped(self):
        self.assertEqual(sc.record(self.c, [row("A/USDT", "bull", price=0)], T0, "1h", {}), 0)

    def test_evaluate_on_time_and_direction(self):
        sc.record(self.c, [row("UP/USDT", "bull"), row("DN/USDT", "bear")], T0, "1h", {"BTC/USDT": 100})
        # 3 saat: henuz vade yok
        self.assertEqual(sc.evaluate(self.c, {"UP/USDT": 110, "DN/USDT": 90}, T0 + 3 * H), 0)
        # 4s15dk: iki kayit olculur (UP +10%, DN -10% -> ayi yonu icin +10%)
        sc.evaluate(self.c, {"UP/USDT": 110, "DN/USDT": 90, "BTC/USDT": 101}, T0 + 4 * H + 900_000)
        rep = sc.report(self.c, cost_pct=0.17)
        g = rep["horizons"]["4s"]["groups"]
        self.assertEqual(g["Tumu (🟢+🔴)"]["n"], 2)
        self.assertEqual(g["Tumu (🟢+🔴)"]["hit_pct"], 100.0)
        self.assertAlmostEqual(g["Tumu (🟢+🔴)"]["avg_pct"], 10.0)
        self.assertAlmostEqual(g["Tumu (🟢+🔴)"]["net_avg_pct"], 9.83)
        self.assertAlmostEqual(g["🟢 yukselis yonlu"]["btc_avg_pct"], 1.0)   # BTC +1% -> boga yonu +1
        self.assertAlmostEqual(g["🔴 dusus yonlu"]["btc_avg_pct"], -1.0)     # ayi yonu icin -1
        self.assertFalse(g["Tumu (🟢+🔴)"]["enough"])
        self.assertEqual(rep["horizons"]["24s"]["pending"], 2)

    def test_late_measurement_is_missed_not_counted(self):
        sc.record(self.c, [row("A/USDT", "bull")], T0, "1h", {})
        sc.evaluate(self.c, {"A/USDT": 200}, T0 + 6 * H)  # 4s hedefinden 2 saat gec (> 1s tolerans)
        hz = sc.report(self.c, 0.17)["horizons"]["4s"]
        self.assertEqual(hz["missed"], 1)
        self.assertEqual(hz["groups"]["Tumu (🟢+🔴)"]["n"], 0)

    def test_missing_price_waits_then_missed(self):
        sc.record(self.c, [row("A/USDT", "bull")], T0, "1h", {})
        sc.evaluate(self.c, {}, T0 + 4 * H + 60_000)
        self.assertIsNone(self.c.execute("SELECT t4 FROM scan_findings").fetchone()[0])
        sc.evaluate(self.c, {}, T0 + 5 * H + 60_000)
        self.assertEqual(self.c.execute("SELECT t4 FROM scan_findings").fetchone()[0], -1)

    def test_mixed_and_score_buckets(self):
        sc.record(self.c, [row("M/USDT", "mixed"), row("S/USDT", "bull", score=3), row("X/USDT", "bull", score=12)],
                  T0, "1h", {})
        sc.evaluate(self.c, {"M/USDT": 95, "S/USDT": 99, "X/USDT": 102}, T0 + 4 * H)
        hz = sc.report(self.c, 0.17)["horizons"]["4s"]
        self.assertEqual(hz["mixed"]["n"], 1)
        self.assertAlmostEqual(hz["mixed"]["avg_abs_pct"], 5.0)
        self.assertEqual(hz["groups"]["skor < 6"]["hit_pct"], 0.0)
        self.assertEqual(hz["groups"]["skor 9+"]["hit_pct"], 100.0)
        self.assertEqual(hz["groups"]["Tumu (🟢+🔴)"]["n"], 2)  # karisik haric

    def test_report_text_and_empty(self):
        empty = sc.report(sqlite3.connect(":memory:"), 0.17)  # tablo yok -> bos rapor, hata yok
        self.assertEqual(empty["total"], 0)
        self.assertIn("Henuz kayitli bulgu yok", sc.report_text(empty))
        sc.record(self.c, [row("A/USDT", "bull")], T0, "1h", {})
        sc.evaluate(self.c, {"A/USDT": 101}, T0 + 4 * H)
        txt = sc.report_text(sc.report(self.c, 0.17))
        self.assertIn("az ornek", txt)
        self.assertIn("garanti etmez", txt)

    def test_old_rows_pruned(self):
        sc.record(self.c, [row("A/USDT", "bull")], T0, "1h", {})
        sc.record(self.c, [row("B/USDT", "bull")], T0 + (sc.KEEP_DAYS + 1) * 24 * H, "1h", {})
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM scan_findings").fetchone()[0], 1)


class TestScannerIntegration(unittest.TestCase):
    def test_scan_records_findings(self):
        from tests.test_scanner import FakeMD, FakeScanEx, settings
        from scanner.service import Scanner
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "bot.sqlite3"
            cfg = settings(scan_min_volume_usd=1e7)
            s = Scanner(cfg, md_factory=lambda: FakeMD(FakeScanEx()), db_path=db)
            snap = s.scan_once()
            c = sqlite3.connect(db)
            n = c.execute("SELECT COUNT(*) FROM scan_findings").fetchone()[0]
            self.assertEqual(n, len(snap["results"]))
            s.scan_once()  # ayni anda ikinci tarama: tekrar kaydedilmez
            self.assertEqual(c.execute("SELECT COUNT(*) FROM scan_findings").fetchone()[0], n)
            c.close()
            s._conn.close()

    def test_scorecard_failure_does_not_break_scan(self):
        from tests.test_scanner import FakeMD, FakeScanEx, settings
        from scanner.service import Scanner
        s = Scanner(settings(scan_min_volume_usd=1e7), md_factory=lambda: FakeMD(FakeScanEx()),
                    db_path=Path("/nonexistent/dir/x.sqlite3"))
        self.assertTrue(s.scan_once()["ok"])


class TestCommandAndPanel(unittest.TestCase):
    def test_karne_command_and_endpoint(self):
        from bot.engine import Engine
        from bot.storage import Storage
        from dashboard.api import DashboardAPI
        from tests.helpers import FakeTelegram, settings
        cfg = settings()
        st = Storage(cfg.data_dir / "bot.sqlite3")
        self.addCleanup(st.close)
        tg = FakeTelegram()
        eng = Engine(cfg, tg=tg, md=object(), storage=st, broker=type("B", (), {"mode": "paper"})())
        eng.cmd_karne([])  # tablo henuz yok
        self.assertIn("Henuz kayitli bulgu yok", tg.sent[-1]["text"])
        sc.ensure(st.conn)
        sc.record(st.conn, [row("A/USDT", "bull")], T0, "1h", {})
        sc.evaluate(st.conn, {"A/USDT": 103}, T0 + 4 * H)
        eng.cmd_karne([])
        self.assertIn("dogru yon %100", tg.sent[-1]["text"])
        d = DashboardAPI(cfg, eng, db_path=cfg.data_dir / "bot.sqlite3").scorecard()
        self.assertEqual(d["data"]["total"], 1)
        self.assertEqual(d["data"]["horizons"]["4s"]["groups"]["Tumu (🟢+🔴)"]["n"], 1)
        self.assertAlmostEqual(d["data"]["cost_pct"], (2 * cfg.fee_rate + cfg.slippage_pct / 100) * 100, 3)


if __name__ == "__main__":
    unittest.main()

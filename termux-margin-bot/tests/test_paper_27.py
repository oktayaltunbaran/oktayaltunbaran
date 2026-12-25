"""Kullanici karari 24.12.2026: paper bakiye 10.000$, ayni anda 27 islem (300$ marjin, 5x).
Paper'da MAX_OPEN_POSITIONS 1..30, canlida yine 1..10; acik pozisyonlar korunarak bakiye yenilenebilir;
sapma bekcisi referansi baska pozisyon sayisiyla uretildiyse yanlis alarm vermez."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace as NS

from bot import drift
from bot.config import ConfigError, Settings
from tests.helpers import settings


class TestLimits(unittest.TestCase):
    def test_paper_allows_27_live_max_10(self):
        s = settings(max_open_positions=27)
        s.validate()
        s.max_open_positions = 31
        with self.assertRaises(ConfigError):
            s.validate()
        live = Settings(mode="live", max_open_positions=27)
        errs = []
        try:
            live.validate()
        except ConfigError as e:
            errs.append(str(e))
        self.assertTrue(errs and "MAX_OPEN_POSITIONS 1..10" in errs[0], errs)


class TestAyarCommand(unittest.TestCase):
    def test_user_command_paper_ok_live_rejected(self):
        import shutil
        from bot.__main__ import cmd_set
        from bot.config import load_settings
        from tests.test_volume_universe import env_with
        d = env_with(PAPER_START_EQUITY=3000, MIN_EQUITY_USDT=2000)
        self.addCleanup(shutil.rmtree, d)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cmd_set(["PAPER_START_EQUITY=10000", "MAX_OPEN_POSITIONS=27"], base=d), 0)
        s = load_settings(d / ".env")
        self.assertEqual((s.paper_start_equity, s.max_open_positions), (10000, 27))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertNotEqual(cmd_set(["MODE=live"], base=d), 0)      # 27 pozisyonla canliya gecilemez
        self.assertEqual(load_settings(d / ".env").mode, "paper")


class TestResetKeepOpen(unittest.TestCase):
    def test_reset_with_open_positions(self):
        from bot.__main__ import cmd_paper_reset
        from bot.storage import Storage
        from tests.test_settings_cli import trade
        with tempfile.TemporaryDirectory() as d:
            cfg = settings(data_dir=Path(d), paper_start_equity=10000.0)
            st = Storage(Path(d) / "bot.sqlite3")
            st.set("paper_equity", 3000.0)
            trade(st, status="open")
            st.close()
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(cmd_paper_reset(["10000"], cfg=cfg), 3)          # eski davranis: reddet
                self.assertIn("--acik-kalsin", buf.getvalue())
                self.assertEqual(cmd_paper_reset(["10000", "--acik-kalsin"], cfg=cfg), 0)
            st = Storage(Path(d) / "bot.sqlite3")
            try:
                self.assertEqual(float(st.get("paper_equity")), 10000.0)
                self.assertEqual(len([t for t in st.open_trades() if t.mode == "paper"]), 1)   # pozisyon duruyor
            finally:
                st.close()
            self.assertIn("1 açık pozisyon korundu", buf.getvalue())


class TestDriftReference(unittest.TestCase):
    def test_mismatch_is_silent_and_warned(self):
        ref = {"policy": {"max_positions": 27}, "grid": {}}
        self.assertIsNone(drift.ref_mismatch(NS(max_open_positions=27), ref))
        w = drift.ref_mismatch(NS(max_open_positions=9), ref)
        self.assertIn("--pozisyon 9", w)
        orig = drift.load_ref
        drift.load_ref = lambda path=drift.REF_PATH: ref
        try:
            cfg = NS(risk_mode="risk", mode="paper", risk_per_trade_usdt=21.0, max_open_positions=9)
            self.assertIsNone(drift.check(NS(closed_trades=lambda *a, **k: []), cfg, lambda m: None))
        finally:
            drift.load_ref = orig

    def test_shipped_reference_matches_27_positions(self):
        ref = drift.load_ref()
        self.assertEqual(ref["policy"]["max_positions"], 27)
        self.assertEqual(ref["policy"]["start_equity"], 10000.0)
        self.assertIn("27 pozisyon", ref["scheme"])


if __name__ == "__main__":
    unittest.main()

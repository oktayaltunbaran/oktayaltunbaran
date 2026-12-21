"""Kullanicinin semasi kodun varsayilani: Supertrend, VOL100 (3 borsa), 300$ x 5x,
TP +%20 ROI, SL -%7 ROI, 9 pozisyon, paper 3000$."""

import shutil
import unittest

from bot.config import Settings, load_settings
from tests.test_volume_universe import env_with


class TestDefaults(unittest.TestCase):
    def check(self, s):
        self.assertEqual(s.mode, "paper")
        self.assertEqual(s.strategy, "supertrend")
        self.assertEqual(s.risk_mode, "fixed")
        self.assertTrue(s.auto_symbols and s.volume_symbols)
        self.assertEqual(s.volume_count, 100)
        self.assertEqual(sorted(s.data_exchanges), ["binance", "bybit", "okx"])
        self.assertEqual((s.fixed_margin_usdt, s.leverage, s.tp_roi_pct, s.sl_roi_pct), (300, 5, 20, 7))
        self.assertAlmostEqual(s.sl_loss_usdt, 21.0)
        self.assertEqual(s.max_open_positions, 9)
        self.assertEqual(s.paper_start_equity, 3000)
        self.assertGreaterEqual(s.max_daily_loss_usdt, s.sl_loss_usdt)

    def test_dataclass_defaults(self):
        self.check(Settings())

    def test_env_example_matches(self):
        d = env_with()
        self.addCleanup(shutil.rmtree, d)
        self.check(load_settings(d / ".env"))  # dogrulamadan da gecer

    def test_bare_env_uses_defaults(self):
        import tempfile
        from pathlib import Path
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        (d / ".env").write_text("TELEGRAM_BOT_TOKEN=123456:" + "A" * 35 + "\nTELEGRAM_CHAT_ID=42\n")
        self.check(load_settings(d / ".env"))

    def test_dollar_stop_alone_still_works(self):
        d = env_with()
        self.addCleanup(shutil.rmtree, d)
        txt = (d / ".env").read_text().replace("SL_ROI_PCT=7\n", "")
        (d / ".env").write_text(txt.replace("SL_LOSS_USDT=21", "SL_LOSS_USDT=30"))
        s = load_settings(d / ".env")
        self.assertEqual(s.sl_roi_pct, 0)        # %7 varsayilani dolar stopu ezmez
        self.assertAlmostEqual(s.sl_loss_usdt, 30)

    def test_roi_follows_margin(self):
        d = env_with(FIXED_MARGIN_USDT=100)
        self.addCleanup(shutil.rmtree, d)
        self.assertAlmostEqual(load_settings(d / ".env").sl_loss_usdt, 7.0)

    def test_top_and_list_disable_volume(self):
        for val, auto in (("TOP30", True), ("BTC/USDT,ETH/USDT", False)):
            d = env_with(SYMBOLS=val)
            self.addCleanup(shutil.rmtree, d)
            s = load_settings(d / ".env")
            self.assertFalse(s.volume_symbols, val)
            self.assertEqual(s.auto_symbols, auto)


if __name__ == "__main__":
    unittest.main()

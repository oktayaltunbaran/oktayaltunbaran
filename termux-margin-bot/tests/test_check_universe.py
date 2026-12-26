"""`python main.py check` ilk satiri (telefon 25.12.2026: SYMBOLS=ALL iken yedek 10 coinlik liste gorundu)."""
import unittest

from bot.__main__ import universe_text
from tests.helpers import settings


class TestCheckUniverse(unittest.TestCase):
    def test_all_universe_not_fallback_list(self):
        cfg = settings()
        cfg.auto_symbols, cfg.volume_symbols, cfg.volume_count, cfg.volume_min_usd = True, True, 1000, 5e6
        cfg.data_exchanges = ["binance", "bybit", "okx"]
        t = universe_text(cfg)
        self.assertNotIn("BTC/USDT", t)
        self.assertIn("binance, bybit, okx", t)
        self.assertIn("5,0 milyon $", t)
        self.assertIn("her turda", t)

    def test_fixed_list_shown(self):
        cfg = settings()
        cfg.auto_symbols, cfg.symbols = False, ["BTC/USDT", "ETH/USDT"]
        self.assertIn("BTC/USDT, ETH/USDT", universe_text(cfg))


if __name__ == "__main__":
    unittest.main()

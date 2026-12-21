"""Coklu borsa evreni (Binance + OKX + Bybit): birlestirme, borsa secimi, yonlendirme."""

import unittest

from bot.venues import Venues, build
from tests.helpers import settings


def tk(qv, last=1.0, chg=0.0):
    return {"quoteVolume": qv, "last": last, "percentage": chg}


TICKS = {
    "binance": {"BTC/USDT:USDT": tk(9e9, 60000), "1000PEPE/USDT:USDT": tk(5e8, 0.01),
                "USDC/USDT:USDT": tk(9e9), "ETH/USDC:USDC": tk(9e9)},
    "okx": {"BTC/USDT:USDT": tk(3e9, 60010), "PEPE/USDT:USDT": tk(2e8, 0.00001),
            "OKONLY/USDT:USDT": tk(4e7, 2.0)},
    "bybit": {"BTC/USDT:USDT": tk(2e9), "BYB/USDT:USDT": tk(3e7, 5.0), "OKONLY/USDT:USDT": tk(9e7, 2.01),
              "TINY/USDT:USDT": tk(1e5)},
}


class TestBuild(unittest.TestCase):
    def test_merge_and_venue_choice(self):
        rows = {r.symbol: r for r in build(TICKS, "binance")}
        self.assertNotIn("USDC/USDT", rows)                       # stabil coin
        self.assertEqual(rows["BTC/USDT"].venue, "binance")       # exec borsasi her zaman oncelikli
        self.assertAlmostEqual(rows["BTC/USDT"].total_volume, 14e9)
        self.assertEqual(sorted(rows["BTC/USDT"].listed), ["binance", "bybit", "okx"])
        self.assertIn("1000PEPE/USDT", rows)                      # carpanli ad tek coin
        self.assertNotIn("PEPE/USDT", rows)
        self.assertAlmostEqual(rows["1000PEPE/USDT"].total_volume, 7e8)
        self.assertEqual(rows["OKONLY/USDT"].venue, "bybit")      # binance'te yok: en hacimli borsa
        self.assertEqual(rows["BYB/USDT"].venue, "bybit")
        self.assertEqual(next(iter(rows)), "BTC/USDT")            # hacme gore sirali

    def test_min_volume_and_live_mode(self):
        rows = [r.symbol for r in build(TICKS, "binance", min_usd=5e7)]
        self.assertNotIn("BYB/USDT", rows)
        self.assertIn("OKONLY/USDT", rows)                         # toplam 1.3e8
        live = [r.symbol for r in build(TICKS, "binance", live=True)]
        self.assertEqual(sorted(live), ["1000PEPE/USDT", "BTC/USDT"])  # canlida yalnizca exec borsasi


class MD:
    def __init__(self, fail=()):
        outer = self
        self.calls = 0

        class Cl:
            def __init__(self, name):
                self.name = name

            def fetch_tickers(self):
                outer.calls += 1
                if self.name in fail:
                    raise RuntimeError("down")
                return TICKS[self.name]
        self.swap = {n: Cl(n) for n in TICKS}

    def _ensure(self, ex):
        pass


class TestVenues(unittest.TestCase):
    def test_tradable_resolve_and_failover(self):
        cfg = settings()
        v = Venues(MD(fail=("okx",)), cfg)
        syms = v.tradable(2e7, 100)
        self.assertIn("OKONLY/USDT", syms)          # okx dustu, bybit'ten geldi
        self.assertIn("okx", v.errors)
        self.assertEqual(v.venue("BYB/USDT"), "bybit")
        self.assertEqual(v.venue("UNKNOWN/USDT"), "binance")
        self.assertEqual(v.resolve("pepe"), "1000PEPE/USDT")
        self.assertIsNone(v.resolve("nope"))
        self.assertEqual(v.tradable(2e7, 100, exclude=lambda s: s.startswith("BYB")).count("BYB/USDT"), 0)

    def test_cache(self):
        md = MD()
        v = Venues(md, settings())
        v.refresh()
        v.refresh()
        self.assertEqual(md.calls, 3)  # 30 dk icinde tekrar istek yok


class TestRouting(unittest.TestCase):
    def test_paper_trade_and_candles_use_venue(self):
        from bot.engine import Engine
        from bot.execution import PaperBroker
        from bot.storage import Storage
        from tests.helpers import FakeMD, FakeTelegram
        cfg = settings(symbols=["BYB/USDT"])
        md = FakeMD({"BYB/USDT": []}, {}, {"BYB/USDT": 5.0})
        seen = []
        orig = md.ohlcv
        md.ohlcv = lambda ex, sym, tf, limit=300: (seen.append(ex), orig(ex, sym, tf, limit))[1]
        st = Storage(cfg.data_dir / "r.sqlite3")
        self.addCleanup(st.close)
        b = PaperBroker(cfg, md, st)
        eng = Engine(cfg, tg=FakeTelegram(), md=md, storage=st, broker=b)
        eng.venues.map = {"BYB/USDT": "bybit"}
        self.assertIs(b.ex_for("BYB/USDT"), md.swap["bybit"])
        self.assertIs(b.ex_for("BTC/USDT"), md.swap["binance"])
        try:
            eng.analyze_symbol("BYB/USDT", with_market=False)
        except ValueError:
            pass  # bos mum: yetersiz mum; onemli olan hangi borsadan istendigi
        self.assertEqual(seen, ["bybit"])

    def test_config_all_and_sources(self):
        import shutil
        from bot.config import load_settings
        from tests.test_volume_universe import env_with
        d = env_with(SYMBOLS="ALL", MIN_PRICE_SOURCES=1)
        self.addCleanup(shutil.rmtree, d)
        s = load_settings(d / ".env")
        self.assertTrue(s.volume_symbols)
        self.assertEqual(s.volume_count, 1000)
        self.assertEqual(s.min_price_sources, 1)


if __name__ == "__main__":
    unittest.main()

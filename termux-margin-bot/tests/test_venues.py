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

    def test_messages_name_the_exchange_the_price_came_from(self):
        """Coin islem borsasinda yoksa fiyat Bybit / OKX'ten gelir; mesaj "binance (paper)" demez."""
        from tests.test_supertrend import StHarness
        for auto in (True, False):
            h = StHarness()
            h.eng.venues.map = {"X/USDT": "bybit"}
            h.eng.storage.set("auto_trade", auto)
            h.eng.handle_signal(h.eng.analyze_symbol("X/USDT")[0], None, None)
            texts = [m["text"] for m in h.tg.sent if "X/USDT" in m["text"]]
            self.assertEqual(len(texts), 2 if auto else 1)
            for t in texts:
                self.assertIn("<i>bybit (paper)</i>", t)
        self.assertEqual(h.eng.broker_label("Y/USDT"), "binance (paper)")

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


class TestBigUniverseRobustness(unittest.TestCase):
    """Yuzlerce coinlik evrende: ag kesintisi turu kilitlemez, /durum mesaji kisa kalir,
    komut hatasi sessiz kalmaz."""

    def harness(self, n=40):
        import ccxt

        from tests.test_engine import Harness
        h = Harness()
        syms = [f"C{i}/USDT" for i in range(n)]
        h.eng.symbols = lambda: syms

        def boom(*a, **k):
            raise ccxt.NetworkError("binanceusdm GET https://fapi.binance.com/fapi/v1/klines")
        h.md.ohlcv = boom
        return h, syms

    def test_network_breaker(self):
        h, syms = self.harness()
        before = h.eng.next_cycle_ms = 0
        h.eng.run_cycle()
        self.assertIn("Borsaya ulaşılamıyor", h.tg.texts())
        self.assertIn("8/40", h.tg.texts())
        self.assertGreater(h.eng.next_cycle_ms, before)   # 2 dk sonra yeniden dene
        self.assertNotIn("Hata", h.tg.texts())             # coin basina hata yagmuru yok
        self.assertIsNone(h.eng.live.get("cycle_progress"))

    def test_durum_short_with_many_symbols(self):
        h, syms = self.harness(n=600)
        h.cmd("/durum")
        txt = h.tg.sent[-1]["text"]
        self.assertIn("Semboller (600)", txt)
        self.assertIn("(+575)", txt)
        self.assertLess(len(txt), 4096)

    def test_command_error_always_answered(self):
        import time as _t

        h, _ = self.harness()
        h.eng._last_err_notice = _t.time()  # baska bir hata az once bildirilmis olsun

        def bad(args):
            raise RuntimeError("bozuk")
        h.eng.cmd_ayarlar = bad
        h.cmd("/ayarlar")
        self.assertIn("/ayarlar çalıştırılamadı", h.tg.texts())


class TestPageSize(unittest.TestCase):
    def test_binance_one_request(self):
        from bot.exchanges import MarketData
        calls = []

        class Ex:
            id = "binanceusdm"
            markets = {"x": 1}
            options = {}

            def parse_timeframe(self, tf):
                return 7200

            def milliseconds(self):
                return 1000 * 7200_000 + 5000  # mum ortasi (guncel mum dahil)

            def fetch_ohlcv(self, sym, tf, since=None, limit=None):
                calls.append(limit)
                start = -(-since // 7200_000) * 7200_000
                return [[start + i * 7200_000, 1, 1, 1, 1, 1] for i in range(min(limit, 1000))
                        if start + i * 7200_000 <= self.milliseconds()]
        md = MarketData.__new__(MarketData)
        md.swap = {"binance": Ex(), "okx": Ex()}
        md._candles = {}
        md._ensure = lambda ex: None
        out = md.ohlcv("binance", "X/USDT", "2h", limit=1000)
        self.assertEqual(len(out), 1000)
        self.assertEqual(calls, [1000])                 # tek istek (eskiden 4)
        calls.clear()
        md.ohlcv("okx", "X/USDT", "2h", limit=1000)
        self.assertTrue(all(c == 300 for c in calls))   # OKX siniri 300


class TestPanelBigUniverse(unittest.TestCase):
    """Panel yuzlerce coinde kilitlenmemeli: liste icin ag istegi yok, fiyatlar tek istekte."""

    def test_status_and_prices_no_per_symbol_requests(self):
        from dashboard.api import DashboardAPI
        from tests.test_dashboard import FakeEngine, FakeMD, make_candles
        cfg = settings(symbols=["BTC/USDT"])
        eng = FakeEngine(cfg)
        syms = ["BTC/USDT"] + [f"C{i}/USDT" for i in range(400)]
        eng.cached_symbols = lambda: syms

        def slow():
            raise AssertionError("panel botun ağ isteyen symbols() metodunu cagirmamali")
        eng.symbols = slow
        md = FakeMD(make_candles(+1, n=50))
        calls = []
        orig = md.ex.fetch_tickers
        md.ex.fetch_ticker = lambda s: (_ for _ in ()).throw(AssertionError("tek tek istek yok"))
        md.ex.fetch_tickers = lambda s=None: (calls.append(s), orig(s))[1]
        api = DashboardAPI(cfg, eng, md_factory=lambda: md)
        self.assertEqual(len(api.status()["data"]["symbols"]), 401)
        rows = api.prices()["data"]
        self.assertEqual(len(rows), 401)
        self.assertEqual(rows[0]["last"], 100.0)
        self.assertIsNone(rows[1]["last"])           # bilinmeyen coin: bos (uydurulmaz)
        self.assertLessEqual(len(calls), 2)           # exec + coklu borsa listesi
        self.assertTrue(all(c is None for c in calls))

    def test_engine_cached_symbols(self):
        from tests.test_engine import Harness
        h = Harness()
        self.assertEqual(h.eng.cached_symbols(), ["X/USDT"])  # once: sabit liste
        h.eng.symbols()
        self.assertEqual(h.eng.cached_symbols(), ["X/USDT"])

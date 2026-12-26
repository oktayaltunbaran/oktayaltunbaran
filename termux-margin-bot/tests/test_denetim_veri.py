"""Satir satir denetim (docs/DENETIM_PROMPT.md, 26.12.2026), veri katmani: funding araligi, OKX hacmi, mum sayfalari,
piyasa listesi / coin listesi yenileme hatalari, telefon saatinin geri alinmasi."""
import time
import unittest
from unittest import mock

import ccxt

from bot.backtest import fetch_history
from bot.clock import elapsed
from bot.coins import CoinInfo, CoinUniverse, Http, RateLimited, SecurityReport
from bot.exchanges import MarketData, funding_8h
from bot.storage import Storage
from bot.venues import Venues, build, quote_volume
from tests.helpers import FakeMD, settings
from tests.test_ccxt_wire import SYM, patched

H2 = 7_200_000


class TestClock(unittest.TestCase):
    def test_elapsed(self):
        self.assertEqual(elapsed(100.0, 130.0), 30.0)
        self.assertEqual(elapsed(130.0, 100.0), float("inf"))      # saat geri alindi: "cok zaman gecti"
        self.assertEqual(elapsed(5.0, 5.0), 0.0)
        self.assertLess(elapsed(time.time() - 3), 60)


class TestFundingInterval(unittest.TestCase):
    """Binance oran ucu funding araligini vermez. 4 saatlik coinde oran 8 saate cevrilirken 2 ile carpilmaliydi; bot hep 8
    saat sanip funding suzgecini yarisi kadar (1 saatlikte 1/8) uyguluyordu."""

    def wire(self, info):
        ex, _ = patched("binance")
        base = ex.fetch
        self.info_calls = 0

        def fetch(url, method="GET", headers=None, body=None):
            if "fundingInfo" in url:
                self.info_calls += 1
                if isinstance(info, Exception):
                    raise info
                return info
            if "premiumIndex" in url:
                row = {"symbol": "ETHUSDT", "markPrice": "3000", "indexPrice": "3000", "lastFundingRate": "0.0004",
                       "nextFundingTime": 1, "interestRate": "0.0001", "time": 1}
                return row if "symbol=" in url else [row]
            return base(url, method, headers, body)
        ex.fetch = fetch
        return ex

    def test_four_hour_coin(self):
        ex = self.wire([{"symbol": "ETHUSDT", "adjustedFundingRateCap": "0.03", "adjustedFundingRateFloor": "-0.03",
                         "fundingIntervalHours": 4, "disclaimer": False}])
        fr = ex.fetch_funding_rate(SYM)
        self.assertIsNone(fr["interval"])                            # sorunun kaynagi: ccxt araligi bilmiyor
        self.assertEqual(funding_8h(ex, fr, SYM), (0.0008, 4.0))
        self.assertEqual(funding_8h(ex, ex.fetch_funding_rates()[SYM], SYM), (0.0008, 4.0))
        self.assertEqual(self.info_calls, 1)                         # aralik tablosu 6 saatte bir

    def test_unlisted_is_eight_hours_and_given_interval_wins(self):
        ex = self.wire([])
        self.assertEqual(funding_8h(ex, {"fundingRate": 0.0004, "interval": None}, SYM), (0.0004, 8.0))
        self.assertEqual(funding_8h(ex, {"fundingRate": 0.0004, "interval": "1h"}, SYM), (0.0032, 1.0))
        self.assertEqual(funding_8h(ex, {"fundingRate": None, "interval": "4h"}, SYM), (None, 4.0))

    def test_failure_keeps_last_table_and_retries_in_ten_minutes(self):
        ex = self.wire([{"symbol": "ETHUSDT", "fundingIntervalHours": 4}])
        fr = {"fundingRate": 0.0004}
        self.assertEqual(funding_8h(ex, fr, SYM)[1], 4.0)
        ex.fetch_funding_intervals = mock.Mock(side_effect=ccxt.NetworkError("ag"))
        real = time.time
        with mock.patch("time.time", lambda: real() + 7 * 3600), self.assertLogs("bot.exchanges", "WARNING"):
            self.assertEqual(funding_8h(ex, fr, SYM)[1], 4.0)        # son bilinen tablo
            self.assertEqual(funding_8h(ex, fr, SYM)[1], 4.0)
        self.assertEqual(ex.fetch_funding_intervals.call_count, 1)   # her coinde yeniden denenmez
        with mock.patch("time.time", lambda: real() + 7 * 3600 + 601), self.assertLogs("bot.exchanges", "WARNING"):
            funding_8h(ex, fr, SYM)
        self.assertEqual(ex.fetch_funding_intervals.call_count, 2)

    def test_bot_panel_and_scanner_use_it(self):
        ex = self.wire([{"symbol": "ETHUSDT", "fundingIntervalHours": 4}])
        ex.fetch_ticker = lambda s: {"last": 3000.0}
        ex.fetch_open_interest = lambda s: {"openInterestValue": 1.0}
        md = MarketData(("binance",))
        md.spot, md.swap, md._ensure = {"binance": ex}, {"binance": ex}, lambda e: None
        self.assertAlmostEqual(md.snapshot("ETH/USDT").funding_avg, 0.0008)     # strateji suzgecinin girdisi
        from dashboard.api import DashboardAPI
        from tests.test_dashboard import FakeEngine
        cfg = settings()
        api = DashboardAPI(cfg, FakeEngine(cfg), db_path=cfg.data_dir / "x.sqlite3", md_factory=lambda: md)
        top = api._funding()["highest"][0]
        self.assertEqual((top["symbol"], top["interval"]), ("ETH", "4h"))
        self.assertAlmostEqual(top["rate_8h"], 0.0008)
        self.assertAlmostEqual(top["rate"], 0.0004)
        from scanner.service import Scanner
        now = int(time.time() * 1000)
        ex.fetch_tickers = lambda: {SYM: {"last": 3000.0, "percentage": 1.0, "quoteVolume": 9e9}}
        md.ohlcv = lambda *a, **k: [[(now // 3_600_000 - 161 + i) * 3_600_000, 1, 1.01, 0.99, 1 + i % 2 / 100, 5]
                                    for i in range(161)]
        res = Scanner(cfg, md_factory=lambda: md).scan_once()["results"]
        self.assertAlmostEqual(res[0]["funding_8h"], 0.0008)
        self.assertIn("funding", [h["type"] for h in res[0]["hits"]])            # esik %0,05: 0,04 -> 0,08 ile gecer


OKX_TICKER = {"instType": "SWAP", "instId": "ETH-USDT-SWAP", "last": "3000", "lastSz": "1", "askPx": "3000.1", "askSz": "1",
              "bidPx": "2999.9", "bidSz": "1", "open24h": "2900", "high24h": "3050", "low24h": "2880",
              "volCcy24h": "250000", "vol24h": "2500000", "sodUtc0": "2950", "sodUtc8": "2950", "ts": "1700000000000"}


class TestOkxVolume(unittest.TestCase):
    """ccxt OKX vadelide dolar hacmini bos birakiyor: bot OKX hacmini 0 sayiyor, yalniz OKX'te olan coinler 5M$ suzgecini
    hic gecemiyordu (panel hacmi dogru gosteriyordu)."""

    def test_wire(self):
        ex, _ = patched("okx")
        base = ex.fetch
        ex.fetch = lambda url, method="GET", headers=None, body=None: (
            {"code": "0", "msg": "", "data": [OKX_TICKER]} if "market/tickers" in url else base(url, method, headers, body))
        t = ex.fetch_tickers()
        self.assertIsNone(t[SYM]["quoteVolume"])                     # sorunun kaynagi
        self.assertEqual(quote_volume(t[SYM]), 750e6)                # 250.000 ETH x 3000
        rows = build({"okx": t}, "binance", min_usd=5e6)
        self.assertEqual([(r.symbol, r.venue, r.total_volume) for r in rows], [("ETH/USDT", "okx", 750e6)])
        from dashboard.live import parse_okx                         # panel ile ayni sayi
        self.assertEqual(parse_okx({"data": [OKX_TICKER]})["ETH/USDT"]["quote_volume"], 750e6)

    def test_missing_fields_are_zero(self):
        for t in ({}, {"quoteVolume": None}, {"quoteVolume": None, "info": {"volCcy24h": ""}, "last": 1},
                  {"quoteVolume": None, "info": {"volCcy24h": "5"}, "last": None}):
            self.assertEqual(quote_volume(t), 0.0)
        self.assertEqual(quote_volume({"quoteVolume": "12.5"}), 12.5)


class Window:
    """Borsanin mum ucu. okx/bybit: yalniz [since, since + limit x mum) araligi; binance: since'ten sonraki ilk mumdan."""

    def __init__(self, name, first, now, cap):
        self.id = {"binance": "binanceusdm"}.get(name, name)
        self.name, self.first, self.now, self.cap = name, first, now, cap
        self.calls, self.markets, self.options, self.rateLimit = [], {"x": 1}, {}, 0

    def parse_timeframe(self, tf):
        return 7200

    def milliseconds(self):
        return self.now

    def fetch_ohlcv(self, sym, tf, since=None, limit=None):
        lim = min(limit, self.cap)
        self.calls.append((since, limit))
        a = max(-(-since // H2) * H2, self.first)
        end = self.now if self.name == "binance" else min(self.now, since + lim * H2 - 1)
        return [[t, 1, 2, 0.5, 1.5, 1] for t in range(a, end + 1, H2)][:lim]


class TestPages(unittest.TestCase):
    """OKX/Bybit yalniz istenen araligi verir. Yeni listelenen coinde ilk (listeden onceki) sayfa bos/kisa gelince bot
    'veri bitti' sanip gunler oncesinin mumlariyla kaliyordu."""

    NOW = 1000 * H2 + 5000

    def md(self, name, first):
        m = MarketData.__new__(MarketData)
        ex = Window(name, first, self.NOW, {"okx": 300, "bybit": 1000, "binance": 1500}[name])
        m.swap, m._candles, m._loaded, m._ensure = {name: ex}, {}, {}, lambda e: None
        return m, ex

    def test_recent_listing_reaches_now(self):
        for name in ("okx", "bybit", "binance"):
            for age in (1200, 960, 840, 400, 301, 300, 299, 40):
                first = (1000 - age) * H2
                m, ex = self.md(name, first)
                got = m.ohlcv(name, "NEW/USDT", "2h", limit=1000)
                self.assertEqual(got[-1][0], 1000 * H2, (name, age))            # guncel mum
                self.assertEqual(len(got), min(1000, age + 1), (name, age))
                self.assertTrue(all(b[0] - a[0] == H2 for a, b in zip(got, got[1:])))
                self.assertLessEqual(len(ex.calls), 5)

    def test_binance_still_one_request(self):
        m, ex = self.md("binance", 960 * H2)
        m.ohlcv("binance", "NEW/USDT", "2h", limit=1000)
        self.assertEqual(len(ex.calls), 1)

    def test_backtest_history(self):
        for name in ("okx", "bybit", "binance"):
            ex = Window(name, 700 * H2, self.NOW, {"okx": 300, "bybit": 1000, "binance": 1500}[name])
            got = fetch_history(ex, "NEW/USDT:USDT", "2h", 80)                  # 960 mum istendi, coin 300 mumluk
            self.assertEqual((got[0][0], got[-1][0], len(got)), (700 * H2, 999 * H2, 300), name)   # acik mum yok

    def test_clock_behind_still_asks_new_candles(self):
        m, ex = self.md("binance", 0)
        m.ohlcv("binance", "A/USDT", "2h", limit=1000)
        ex.now -= 20 * H2                                              # telefon saati geri alindi
        m.ohlcv("binance", "A/USDT", "2h", limit=1000)
        self.assertGreaterEqual(ex.calls[-1][1], 2)


class TestRefreshFailures(unittest.TestCase):
    def test_market_list_refresh_failure_keeps_old_list(self):
        md = MarketData.__new__(MarketData)
        md._loaded = {}
        ex = mock.Mock(id="binanceusdm", options={"defaultType": "swap"}, markets=None)
        ex.load_markets.side_effect = ccxt.NetworkError("ag")
        with self.assertRaises(ccxt.NetworkError):
            md._ensure(ex)                                             # hic liste yok: hata gizlenmez
        ex.markets = {"X": 1}
        with self.assertLogs("bot.exchanges", "WARNING"):
            md._ensure(ex)                                             # eldeki liste gecerli
        n = ex.load_markets.call_count
        md._ensure(ex)
        self.assertEqual(ex.load_markets.call_count, n)                # her mumda yeniden denenmez
        real = time.time
        with mock.patch("time.time", lambda: real() + 601), self.assertLogs("bot.exchanges", "WARNING"):
            md._ensure(ex)
        self.assertEqual(ex.load_markets.call_count, n + 1)            # 10 dk sonra yeniden

    def venues(self):
        t = [1e6]
        down = set()
        ticks = {"binance": {"BTC/USDT:USDT": {"quoteVolume": 9e9, "last": 1}, "1000PEPE/USDT:USDT": {"quoteVolume": 5e8}},
                 "bybit": {"BTC/USDT:USDT": {"quoteVolume": 2e9}, "BYB/USDT:USDT": {"quoteVolume": 3e7}},
                 "okx": {"PEPE/USDT:USDT": {"quoteVolume": 2e8}}}
        calls = []

        class Cl:
            def __init__(self, n):
                self.n = n

            def fetch_tickers(self):
                calls.append(self.n)
                if self.n in down:
                    raise ccxt.NetworkError("ag")
                return ticks[self.n]
        md = type("MD", (), {"swap": {n: Cl(n) for n in ticks}, "_ensure": lambda s, e: None})()
        return Venues(md, settings(), now=lambda: t[0]), t, down, ticks, calls

    def test_failed_exchange_keeps_last_list(self):
        v, t, down, ticks, calls = self.venues()
        v.refresh()
        down.add("binance")
        t[0] += 1801
        v.refresh()
        self.assertEqual((v.venue("BTC/USDT"), v.venue("1000PEPE/USDT")), ("binance", "binance"))   # Bybit/OKX'e kaymadi
        self.assertEqual({r.symbol for r in v.rows}, {"BTC/USDT", "1000PEPE/USDT", "BYB/USDT"})
        self.assertEqual(v.rows[0].total_volume, 11e9)
        n = len(calls)
        t[0] += 299
        v.refresh()
        self.assertEqual(len(calls), n)
        t[0] += 2                                                      # 5 dk sonra yeniden (30 dk degil)
        down.clear()
        ticks["binance"]["BTC/USDT:USDT"]["quoteVolume"] = 8e9
        v.refresh()
        self.assertEqual((v.rows[0].total_volume, v.errors), (10e9, {}))

    def test_last_list_expires(self):
        v, t, down, _, _ = self.venues()
        v.refresh()
        down.add("bybit")
        t[0] += 6 * 3600 + 1
        v.refresh()
        self.assertNotIn("BYB/USDT", {r.symbol for r in v.rows})

    def test_empty_answer_is_a_failure(self):
        v, t, down, ticks, _ = self.venues()
        v.refresh()
        ticks["bybit"] = {}
        t[0] += 1801
        v.refresh()
        self.assertIn("bybit", v.errors)
        self.assertEqual(v.venue("BYB/USDT"), "bybit")

    def test_clock_set_back_refreshes(self):
        v, t, _, _, calls = self.venues()
        v.refresh()
        n = len(calls)
        t[0] -= 86_400
        v.refresh()
        self.assertGreater(len(calls), n)


class TestVenueOfOpenTrade(unittest.TestCase):
    def test_open_trade_keeps_its_exchange(self):
        """Coin sonradan Binance'te listelenirse (orada yeterli mum yok) ya da listeden duserse acik islem yonetimsiz
        kalmasin; islem kapaninca tablo gecerli."""
        from bot.engine import Engine
        from bot.execution import PaperBroker
        from tests.helpers import FakeTelegram
        from tests.test_addon_shadow import trade
        cfg = settings(symbols=["BYB/USDT"])
        st = Storage(cfg.data_dir / "v.sqlite3")
        self.addCleanup(st.close)
        md = FakeMD({}, {}, {})
        eng = Engine(cfg, tg=FakeTelegram(), md=md, storage=st, broker=PaperBroker(cfg, md, st))
        tr = trade(symbol="BYB/USDT")
        tr.exchange = "bybit"
        st.insert_trade(tr)
        eng.venues.map = {"BYB/USDT": "binance"}
        self.assertEqual(eng.venue("BYB/USDT"), "bybit")
        eng.venues.map = {}
        self.assertEqual(eng.venue("BYB/USDT"), "bybit")
        self.assertIs(eng.broker.ex_for("BYB/USDT"), md.swap["bybit"])
        tr.status = "closed"
        tr.closed_at = 1
        st.update_trade(tr)
        eng.venues.map = {"BYB/USDT": "binance"}
        self.assertEqual(eng.venue("BYB/USDT"), "binance")


class TestCoins(unittest.TestCase):
    def test_one_bad_coin_does_not_block_the_rest(self):
        """Tek coinin guvenlik taramasi surekli hata verince sonraki meme coinler HIC taranmiyordu."""
        cfg = settings(coins_enabled=True, auto_symbols=True)
        st = Storage(cfg.data_dir / "u.sqlite3")
        self.addCleanup(st.close)
        t = [1e6]
        coins = [CoinInfo(i, i.upper(), i, 1.0, 1e9 - k, 0.0, k, chain="solana", address="x") for k, i in enumerate("abc")]
        seen = []

        class Src:
            def top_by_volume(self, n):
                return coins

            def memes(self, n):
                return coins

        class Scan:
            def scan(self, c):
                seen.append(c.id)
                if c.id == "a":
                    raise ValueError("400")
                return SecurityReport("GUVENLI", checked_at=t[0])
        u = CoinUniverse(cfg, st, source=Src(), scanner=Scan(), now=lambda: t[0])
        for _ in range(12):
            u.tick()
            t[0] += 121
        self.assertEqual(seen, ["a", "b", "c"])
        t[0] += 3600
        for _ in range(4):                                             # liste yenilemeleri + a
            u.tick()
        self.assertEqual(seen, ["a", "b", "c", "a"])                   # 1 saat sonra yeniden denenir

    def test_long_rate_limit_is_honoured_and_clock_back_ends_it(self):
        cfg = settings(coins_enabled=True)
        st = Storage(cfg.data_dir / "u.sqlite3")
        self.addCleanup(st.close)
        t, calls = [1e6], []

        class Src:
            def top_by_volume(self, n):
                calls.append(1)
                raise RateLimited("x", 7200)
        u = CoinUniverse(cfg, st, source=Src(), scanner=object(), now=lambda: t[0])
        u.tick()
        t[0] += 7100
        u.tick()
        self.assertEqual(len(calls), 1)
        t[0] -= 86_400
        u.tick()
        self.assertEqual(len(calls), 2)

    def test_http_wait_is_bounded_when_clock_goes_back(self):
        """Saat 1 saat geri alininca ana dongu 1 saat uyuyordu."""
        s = mock.Mock(headers={})
        s.get.return_value = mock.Mock(status_code=200, json=lambda: {})
        h = Http(s)
        slept = []
        with mock.patch("bot.coins.time.sleep", slept.append):
            h.get("https://a.b/c", host_gap=6.0)
            h.get("https://a.b/c", host_gap=6.0)
            self.assertAlmostEqual(slept[0], 6.0, delta=0.5)
            h._last["a.b"] += 3600
            h.get("https://a.b/c", host_gap=6.0)
        self.assertEqual(len(slept), 1)


if __name__ == "__main__":
    unittest.main()

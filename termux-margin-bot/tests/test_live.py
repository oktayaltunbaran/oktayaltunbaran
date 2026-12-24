"""H1 canli akis (docs/PANEL_HIZ_PROMPT.md): ham uc ayristirma, abonesiz istek yok, agirlik butcesi,
bayatlik, hata, panel API'sinin akistan fiyat/K-Z uretmesi (Telegram formulu), /api/stream guvenligi."""
import http.client
import json
import time
import unittest

from bot import views
from dashboard.live import (LiveFeed, MAX_AGE, parse_binance_24h, parse_binance_price, parse_bybit, parse_okx)
from dashboard.server import Dashboard
from tests.test_parity import Env


class FakeVenue:
    def __init__(self, name, prices, fail=False):
        self.name, self.prices, self.fail, self.calls = name, prices, fail, []

    def _chk(self, what):
        self.calls.append(what)
        if self.fail:
            raise RuntimeError("ag yok")

    def fapiPublicGetTickerPrice(self):
        self._chk("price")
        return [{"symbol": s.replace("/", ""), "price": str(p)} for s, p in self.prices.items()] + \
            [{"symbol": "BTCUSDT_250328", "price": "1"}]

    def fapiPublicGetTicker24hr(self):
        self._chk("24h")
        return [{"symbol": s.replace("/", ""), "lastPrice": str(p), "priceChangePercent": "1.5", "quoteVolume": "1000"}
                for s, p in self.prices.items()]

    def publicGetV5MarketTickers(self, params):
        self._chk("bybit")
        return {"result": {"list": [{"symbol": s.replace("/", ""), "lastPrice": str(p), "price24hPcnt": "0.02",
                                     "turnover24h": "5"} for s, p in self.prices.items()]}}

    def publicGetMarketTickers(self, params):
        self._chk("okx")
        return {"data": [{"instId": s.replace("/", "-") + "-SWAP", "last": str(p), "open24h": str(p / 1.1), "volCcy24h": "3"}
                         for s, p in self.prices.items()]}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class TestParsers(unittest.TestCase):
    def test_binance(self):
        self.assertEqual(parse_binance_price([{"symbol": "BTCUSDT", "price": "87250.5"}, {"symbol": "BTCUSDT_250328", "price": "1"},
                                              {"symbol": "ETHBTC", "price": "0.03"}, {"symbol": "1000PEPEUSDT", "price": "0.01"},
                                              {"symbol": "XUSDT", "price": "0"}]),
                         {"BTC/USDT": 87250.5, "1000PEPE/USDT": 0.01})
        r = parse_binance_24h([{"symbol": "ETHUSDT", "lastPrice": "3000", "priceChangePercent": "-2.5", "quoteVolume": "9"}])
        self.assertEqual(r["ETH/USDT"], {"last": 3000.0, "change_pct": -2.5, "quote_volume": 9.0})

    def test_bybit_okx(self):
        r = parse_bybit({"result": {"list": [{"symbol": "SOLUSDT", "lastPrice": "150", "price24hPcnt": "0.031", "turnover24h": "7"},
                                             {"symbol": "BTCPERP", "lastPrice": "1"}]}})
        self.assertEqual(list(r), ["SOL/USDT"])
        self.assertAlmostEqual(r["SOL/USDT"]["change_pct"], 3.1)
        r = parse_okx({"data": [{"instId": "BTC-USDT-SWAP", "last": "110", "open24h": "100"},
                                {"instId": "BTC-USD-SWAP", "last": "1", "open24h": "1"}, {"instId": "BTC-USDT", "last": "1"}]})
        self.assertEqual(list(r), ["BTC/USDT"])
        self.assertAlmostEqual(r["BTC/USDT"]["change_pct"], 10.0)


class TestFeed(unittest.TestCase):
    def make(self, needed=()):
        self.clock = Clock()
        self.ven = {"binance": FakeVenue("binance", {"BTC/USDT": 100.0, "ETH/USDT": 10.0}),
                    "bybit": FakeVenue("bybit", {"ZZZ/USDT": 2.0}), "okx": FakeVenue("okx", {"QQQ/USDT": 3.0})}
        return LiveFeed("binance", client_factory=self.ven.__getitem__, needed_venues=lambda: set(needed), clock=self.clock,
                        ws_urls=())

    def test_no_requests_without_subscribers(self):
        f = self.make().start()
        time.sleep(0.3)
        f.stop()
        self.assertEqual(self.ven["binance"].calls, [])
        self.assertEqual(f.calls, {})

    def test_thread_polls_when_subscribed_and_stops_after(self):
        f = LiveFeed("binance", client_factory=lambda v: FakeVenue(v, {"BTC/USDT": 1.0}), ws_urls=())
        f.start()
        sid = f.subscribe(["BTC"])
        for _ in range(30):
            if f.price("BTC/USDT"):
                break
            time.sleep(0.05)
        self.assertEqual(f.price("BTC/USDT")[0], 1.0)
        f.unsubscribe(sid)
        n = sum(f.calls.values())
        time.sleep(2.5)
        self.assertLessEqual(sum(f.calls.values()), n + 1)  # abone gidince en fazla devam eden bir tur
        f.stop()

    def test_weight_budget_and_other_venues_only_when_needed(self):
        f = self.make()
        f.subscribe([])
        for _ in range(120):          # 60 sn, 0,5 sn adim
            f.poll_once()
            self.clock.t += 0.5
        weight = f.calls.get("binance:ticker/24hr", 0) * 40 + f.calls.get("binance:ticker/price", 0) * 2
        self.assertLessEqual(weight, 150)
        self.assertGreaterEqual(f.calls.get("binance:ticker/price", 0), 25)   # ~2 sn'de bir
        self.assertNotIn("bybit:tickers", f.calls)
        g = self.make(needed={"bybit"})
        g.subscribe([])
        for _ in range(120):
            g.poll_once()
            self.clock.t += 0.5
        self.assertLessEqual(g.calls["bybit:tickers"], 16)
        self.assertEqual(g.price("ZZZ/USDT", "bybit")[0], 2.0)

    def test_stale_and_errors(self):
        f = self.make()
        f.subscribe([])
        f.poll_once()
        self.assertEqual(f.price("BTC/USDT")[0], 100.0)
        self.assertEqual(f.changes()["BTC/USDT"]["change_pct"], 1.5)
        self.ven["binance"].fail = True
        self.clock.t += 3
        f.poll_once()
        self.assertEqual(f.price("BTC/USDT")[0], 100.0)          # son iyi deger (yasiyla)
        self.assertEqual(f.snapshot()["binance"]["errors"], 1)
        self.clock.t += MAX_AGE + 1
        self.assertIsNone(f.price("BTC/USDT"))                    # bayat: gosterilmez


class FeedEnv(Env):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.clock = Clock()
        prices = {f"{s}": p for s, p in self.h.md.prices.items()}
        self.venue = FakeVenue("binance", prices)
        self.api.feed = LiveFeed(self.h.cfg.exec_exchange, client_factory=lambda v: self.venue, clock=time.time,
                                 ws_urls=())


class TestApiFromFeed(unittest.TestCase):
    def setUp(self):
        self.e = FeedEnv()
        self.sid = self.e.api.feed.subscribe(["BTC"])
        self.e.api.feed.poll_once()

    def test_stream_tick_uses_telegram_formula(self):
        d = self.e.api.stream_tick(["A"])
        trades = {t.id: t for t in self.e.h.st.open_trades()}
        self.assertEqual(len(d["positions"]), 3)
        for p in d["positions"]:
            t = trades[p["id"]]
            c = self.e.h.cfg
            ref = views.position_rows([t], lambda s: self.e.venue.prices[s], c.leverage,
                                      fee_rate=c.fee_rate, slip_pct=c.slippage_pct)[0]
            self.assertAlmostEqual(p["mark"], ref["mark"])
            self.assertAlmostEqual(p["upnl"], ref["upnl"])
            self.assertAlmostEqual(p["upnl_net"], ref["upnl_net"])
            self.assertAlmostEqual(p["roi_pct"], ref["roi_pct"])
        self.assertAlmostEqual(d["unrealized"], sum(p["upnl"] for p in d["positions"]))
        self.assertEqual(d["prices"]["A"]["last"], self.e.venue.prices["A/USDT"])
        self.assertTrue(d["sig"])

    def test_missing_price_is_none_not_invented(self):
        del self.e.venue.prices["B/USDT"]
        self.e.api.feed._last.clear()
        self.e.api.feed.poll_once()
        d = self.e.api.stream_tick([])
        b = [p for p in d["positions"] if p["symbol"] == "B/USDT"][0]
        self.assertIsNone(b["mark"])
        self.assertIsNone(b["upnl"])
        self.assertIsNone(d["unrealized"])                       # eksik varken toplam uydurulmaz

    def test_signature_changes_on_trade_close(self):
        s1 = self.e.api.db_signature()
        t = self.e.h.st.open_trades()[0]
        t.status, t.pnl_usdt, t.closed_at, t.exit_price, t.exit_reason = "closed", 1.0, int(time.time() * 1000), 1.0, "TP"
        self.e.h.st.update_trade(t)
        self.assertNotEqual(s1, self.e.api.db_signature())

    def test_prices_endpoint_uses_feed_without_ccxt(self):
        self.e.api._md = None
        self.e.api._md_factory = lambda: (_ for _ in ()).throw(AssertionError("ccxt yoluna girildi"))
        r = self.e.api.prices()
        self.assertIn("canli akis", r["source"])
        self.assertTrue(all(x["last"] for x in r["data"]))


class TestStreamEndpoint(unittest.TestCase):
    def setUp(self):
        self.e = FeedEnv()
        self.dash = Dashboard(self.e.h.cfg, api=self.e.api, port=0).start()

    def tearDown(self):
        self.dash.stop()

    def open(self, path="/api/stream?w=BTC,A", cookie=True):
        c = http.client.HTTPConnection("127.0.0.1", self.dash.port, timeout=10)
        h = {"Host": f"127.0.0.1:{self.dash.port}"}
        if cookie:
            h["Cookie"] = f"mb_auth={self.dash.token}"
        c.request("GET", path, headers=h)
        return c, c.getresponse()

    def first_event(self, r):
        lines = []
        while True:
            ln = r.fp.readline().decode()
            if ln == "\n" and lines:
                break
            lines.append(ln.strip())
        return json.loads([x for x in lines if x.startswith("data: ")][0][6:])

    def test_requires_auth_and_valid_watch(self):
        c, r = self.open(cookie=False)
        self.assertEqual(r.status, 401)
        c.close()
        c, r = self.open("/api/stream?w=btc;rm")
        self.assertEqual(r.status, 400)
        c.close()

    def test_streams_ticks_and_releases_feed(self):
        c, r = self.open()
        self.assertEqual(r.status, 200)
        self.assertTrue(r.getheader("Content-Type").startswith("text/event-stream"))
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        d = self.first_event(r)
        self.assertEqual(len(d["positions"]), 3)
        self.assertTrue(all(p["mark"] for p in d["positions"]))
        self.assertTrue(self.e.api.feed.active)
        c.close()
        self.dash.stream_stop.set()
        for _ in range(50):
            if not self.e.api.feed.active:
                break
            time.sleep(0.1)
        self.assertFalse(self.e.api.feed.active)                 # baglanti kapaninca abonelik biter

    def test_connection_limit(self):
        conns = [self.open() for _ in range(4)]
        for _, r in conns:
            self.assertEqual(r.status, 200)
        c, r = self.open()
        self.assertEqual(r.status, 429)
        c.close()
        for c, _ in conns:
            c.close()

    def test_server_timing_and_perf(self):
        c, r = self.open("/api/positions")
        self.assertIn("app;dur=", r.getheader("Server-Timing") or "")
        r.read()
        c.close()
        d = self.e.api.diag()["data"]
        self.assertTrue(any(p["name"] == "positions" for p in d["perf"]))


class TestFrontendLive(unittest.TestCase):
    def test_eventsource_lifecycle(self):
        from tests.test_panel_ui import JS
        self.assertIn('new EventSource("/api/stream?w="', JS)
        self.assertIn("if (document.hidden) { stopStream(); return; }", JS)
        self.assertIn("data-pos-upnl", JS)
        self.assertIn("p.mark === null || p.mark === undefined) return;", JS)


if __name__ == "__main__":
    unittest.main()


class TestLeaseOnFirstLoad(unittest.TestCase):
    """Telefon olcumu: /api/portfolio 2.750 ms (ekran akistan once acildi, ccxt yoluna dustu)."""

    def test_prices_without_stream_starts_feed_and_skips_ccxt(self):
        e = FeedEnv()
        e.api.feed.start()
        self.addCleanup(e.api.feed.stop)
        self.assertFalse(e.api.feed.active)
        e.api._md = None
        e.api._md_factory = lambda: (_ for _ in ()).throw(AssertionError("ccxt yoluna girildi"))
        r = e.api.prices()
        self.assertIn("canli akis", r["source"])
        self.assertTrue(e.api.feed.active)                      # kira suresince calisir
        p = e.api.positions()["data"]
        self.assertTrue(all(x["mark"] for x in p))

    def test_lease_expires(self):
        c = Clock()
        f = LiveFeed("binance", client_factory=lambda v: FakeVenue(v, {}), clock=c, ws_urls=())
        f.lease(30)
        self.assertTrue(f.active)
        c.t += 31
        self.assertFalse(f.active)                               # kira bitince borsaya istek biter

    def test_falls_back_when_feed_never_fresh(self):
        import dashboard.api as dapi
        e = FeedEnv()
        e.venue.fail = True
        e.api.feed.start()
        self.addCleanup(e.api.feed.stop)
        old, dapi.FEED_WAIT = dapi.FEED_WAIT, 0.3
        self.addCleanup(setattr, dapi, "FEED_WAIT", old)
        self.assertIsNone(e.api._feed_prices(["A/USDT"]))      # eski yol (uydurma yok)


class TestOverviewFast(unittest.TestCase):
    """Telefon olcumu: /api/overview 9.823 ms (5 blok sirayla, agda)."""

    def setUp(self):
        import dashboard.api as dapi
        self.dapi = dapi
        self.e = FeedEnv()
        self.e.api.feed.subscribe([])
        self.e.api.feed.poll_once()
        self.slow = []

        def slow(name, val, t=1.0):
            def fn():
                self.slow.append(name)
                time.sleep(t)
                return val
            return fn
        self.e.api._cg_global = slow("global", {"mcap": 1})
        self.e.api._cg_trending = slow("trending", [])
        self.e.api._funding = slow("funding", {"count": 0}, 0.2)
        self.e.api._open_interest = slow("oi", [], 0.2)

    def test_parallel_then_cached_instant(self):
        old, self.dapi.OVERVIEW_WAIT = self.dapi.OVERVIEW_WAIT, 1.5   # paralellik olcumu icin bekleme uzatilir
        self.addCleanup(setattr, self.dapi, "OVERVIEW_WAIT", old)
        t0 = time.time()
        d = self.e.api.overview()["data"]
        self.assertLess(time.time() - t0, 1.45)                 # paralel: 2 x 1 sn sirayla degil
        self.assertTrue(all(d[k]["ok"] for k in ("global", "trending", "movers", "funding", "open_interest")))
        self.assertIn("canli akis", d["movers"]["source"])        # hareketliler akistan (borsaya istek yok)
        self.assertEqual(self.e.venue.calls.count("24h"), 1)    # yalniz akisin kendi ilk okumasi
        for k in ("global", "trending", "funding", "oi"):
            self.e.api._blocks[k]["fetched"] -= 10_000          # vadesi gecti
        t0 = time.time()
        d = self.e.api.overview()["data"]
        self.assertLess(time.time() - t0, 0.3)                  # eski veri hemen, tazeleme arka planda
        self.assertTrue(d["global"]["ok"] and d["global"]["stale"])   # yasi rozetle gosterilir

    def test_slow_first_block_reports_loading_not_fake(self):
        old, self.dapi.OVERVIEW_WAIT = self.dapi.OVERVIEW_WAIT, 0.2
        self.addCleanup(setattr, self.dapi, "OVERVIEW_WAIT", old)
        t0 = time.time()
        d = self.e.api.overview()["data"]
        self.assertLess(time.time() - t0, 0.6)
        self.assertTrue(d["global"]["loading"])
        self.assertFalse(d["global"]["ok"])
        self.assertIsNone(d["global"]["data"])
        time.sleep(1.1)
        d = self.e.api.overview()["data"]
        self.assertTrue(d["global"]["ok"])
        self.assertEqual(self.slow.count("global"), 1)          # tek ucus: ikinci istek yeni cekim baslatmadi


class TestOverviewFrontend(unittest.TestCase):
    def test_loading_badge_and_bounded_retry(self):
        from tests.test_panel_ui import JS
        self.assertIn('"YÜKLENİYOR"', JS)
        self.assertIn("<= 5", JS)


class TestPerpsFromFeed(unittest.TestCase):
    """Telefon olcumu: /api/perps 7.062 ms (uc borsanin tum ccxt fiyatlari)."""

    def test_perps_built_from_feed_without_ccxt(self):
        e = FeedEnv()
        e.h.cfg.data_exchanges = ["binance", "bybit", "okx"]
        ven = {"binance": FakeVenue("binance", {"BTC/USDT": 100.0, "ONLYB/USDT": 5.0}),
               "bybit": FakeVenue("bybit", {"BTC/USDT": 101.0, "ZZZ/USDT": 2.0}),
               "okx": FakeVenue("okx", {"BTC/USDT": 99.0, "QQQ/USDT": 3.0})}
        e.api.feed = LiveFeed("binance", client_factory=ven.__getitem__, ws_urls=()).start()
        self.addCleanup(e.api.feed.stop)
        e.api._md = None
        e.api._md_factory = lambda: (_ for _ in ()).throw(AssertionError("ccxt yoluna girildi"))
        t0 = time.time()
        r = e.api.perps()
        self.assertLess(time.time() - t0, 2.0)
        self.assertIn("canli akis", r["source"])
        rows = {x["symbol"]: x for x in r["data"]}
        self.assertEqual(rows["BTC/USDT"]["venue"], "binance")          # islem borsasi oncelikli
        self.assertEqual(rows["BTC/USDT"]["last"], 100.0)
        self.assertEqual(sorted(rows["BTC/USDT"]["listed"]), ["binance", "bybit", "okx"])
        self.assertEqual(rows["ZZZ/USDT"]["venue"], "bybit")
        self.assertAlmostEqual(rows["QQQ/USDT"]["change_pct"], 10.0)
        self.assertEqual(e.api._vmap["QQQ/USDT"], "okx")
        self.assertIsNotNone(e.api.feed.tickers("okx"))

    def test_okx_quote_volume(self):
        from dashboard.live import parse_okx
        r = parse_okx({"data": [{"instId": "ETH-USDT-SWAP", "last": "2000", "open24h": "2000", "volCcy24h": "10"}]})
        self.assertEqual(r["ETH/USDT"]["quote_volume"], 20000.0)

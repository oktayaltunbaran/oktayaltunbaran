"""Mobil panel: guvenlik (anahtar, host, dizin disi), API veri dogrulugu."""

import http.client
import json
import os
import stat
import time
import unittest
from pathlib import Path

from dashboard.api import DashboardAPI, vwap_daily
from dashboard.server import Dashboard
from bot.storage import Storage, Trade
from tests.helpers import TF, make_candles, settings


class FakeEx:
    def __init__(self, candles):
        self.candles = candles
        self.markets = {"BTC/USDT:USDT": {"linear": True}, "ETH/USDT:USDT": {"linear": True}}
        self.options = {"defaultType": "swap"}
        self.id = "fake"

    def parse_timeframe(self, tf):
        return {"15m": 900, "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400}[tf]

    def milliseconds(self):
        return self.candles[-1][0] + TF + 1

    def fetch_ohlcv(self, sym, tf, since=None, limit=None):
        rows = [c for c in self.candles if since is None or c[0] >= since]
        return rows[: limit or 300]

    def fetch_tickers(self, syms=None):
        if syms is None:  # tum vadeli ciftler (piyasa ozeti)
            return {"AAA/USDT:USDT": {"last": 1, "percentage": 25.0, "quoteVolume": 2e7},
                    "BBB/USDT:USDT": {"last": 2, "percentage": -18.0, "quoteVolume": 9e6},
                    "CCC/USDT:USDT": {"last": 3, "percentage": 90.0, "quoteVolume": 1e5},  # likit degil
                    "BTC/USDT:USDT": {"last": 100.0, "percentage": 1.0, "quoteVolume": 9e9},
                    "XYZ/BUSD:BUSD": {"last": 1, "percentage": 5.0, "quoteVolume": 1e9}}
        return {s: {"last": 100.0, "percentage": 1.5, "quoteVolume": 1e9, "timestamp": 1} for s in syms}

    def fetch_funding_rates(self):
        return {"AAA/USDT:USDT": {"fundingRate": 0.001, "interval": "4h"},
                "BBB/USDT:USDT": {"fundingRate": -0.0005, "interval": "8h"},
                "BTC/USDT:USDT": {"fundingRate": 0.0001}}

    def fetch_open_interest(self, sym):
        return {"openInterestValue": 5e9} if sym.startswith("BTC") else {"openInterestAmount": 1000}

    def fetch_ticker(self, sym):
        return {"last": 3000.0}

    def market(self, sym):
        return {"contractSize": 1}


class FakeMD:
    def __init__(self, candles):
        from bot.exchanges import MarketData
        self.ex = FakeEx(candles)
        self.swap = {"binance": self.ex}
        self._candles = {}
        self.ohlcv = MarketData.ohlcv.__get__(self)

    def _ensure(self, ex):
        pass


class FakeEngine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.live = {"analyses": {"BTC/USDT": {"symbol": "BTC/USDT", "bias": "long", "rsi": 55.0, "adx": 30.0,
                                               "close": 100.0, "signal": None,
                                               "plan": {"side": "short", "trigger": 95.0, "distance_pct": -5.0}}},
                     "errors": [{"ts": 1, "where": "test", "msg": "ornek"}], "last_cycle_ms": 123,
                     "cycle_seconds": 4.2, "equity": None}
        self.reconciled = True
        self.next_cycle_ms = 456
        self.broker = type("B", (), {"mode": "paper"})()

    def symbols(self):
        return ["BTC/USDT", "ETH/USDT"]


def setup_env():
    cfg = settings(symbols=["BTC/USDT", "ETH/USDT"])
    st = Storage(cfg.data_dir / "bot.sqlite3")
    t1 = Trade("paper", "binance", "BTC/USDT", "long", 0.5, 1.0, 98.0, 96.0, 96.0, 104.0, 1.0, 49.0, 1000, 0)
    st.insert_trade(t1)
    now = int(time.time() * 1000)  # tek okuma: yavas telefonda kapanis sirasi karismasin
    for pnl, k in ((3.0, 1), (-1.0, 2), (2.0, 3)):
        t = Trade("paper", "binance", "ETH/USDT", "short", 1, 1, 100, 102, 102, 96, 2, 100, 1000 + k, 0)
        st.insert_trade(t)
        t.status, t.pnl_usdt, t.closed_at, t.exit_price, t.exit_reason = "closed", pnl, now - k, 99, "TP"
        st.update_trade(t)
    st.set("paper_equity", 34.0)
    st.log_signal("ETH/USDT", "short", "opened")
    st.close()
    eng = FakeEngine(cfg)
    candles = make_candles(+1, n=500)
    api = DashboardAPI(cfg, eng, md_factory=lambda: FakeMD(candles))
    return cfg, eng, api


class TestApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg, cls.eng, cls.api = setup_env()

    def test_status(self):
        r = self.api.status()
        self.assertEqual(r["kind"], "real")
        self.assertEqual(r["data"]["mode"], "paper")
        self.assertEqual(r["data"]["symbols"], ["BTC/USDT", "ETH/USDT"])
        self.assertIn("ts", r)

    def test_positions_and_upnl(self):
        r = self.api.positions()
        self.assertEqual(r["kind"], "simulated")
        p = r["data"][0]
        self.assertEqual(p["symbol"], "BTC/USDT")
        self.assertAlmostEqual(p["upnl"], (100.0 - 98.0) * 0.5)

    def test_history_stats(self):
        s = self.api.history()["data"]["stats"]
        self.assertEqual(s["trades"], 3)
        self.assertAlmostEqual(s["net"], 4.0)
        self.assertAlmostEqual(s["profit_factor"], 5.0)
        self.assertAlmostEqual(s["win_rate"], 200 / 3)
        self.assertAlmostEqual(s["day"], 4.0)

    def test_risk(self):
        d = self.api.risk()["data"]
        self.assertEqual(d["equity"], 34.0)
        self.assertEqual(d["open_positions"], 1)
        self.assertEqual(d["loss_streak"], 0)

    def test_signals(self):
        d = self.api.signals()["data"]
        self.assertEqual(d["current"][0]["symbol"], "BTC/USDT")
        self.assertEqual(d["log"][0]["action"], "opened")

    def test_candles_with_indicators_and_marks(self):
        d = self.api.candles("BTC", "2h", 200)["data"]
        self.assertEqual(len(d["candles"]), 200)
        for k in ("ema20", "ema50", "ema200", "st_line", "vwap", "bb_up"):
            self.assertEqual(len(d["ind"][k]), 200)
        self.assertEqual(d["marks"][0]["type"], "entry")
        with self.assertRaises(ValueError):
            self.api.candles("BTC", "7m")

    def test_analysis_is_computed(self):
        r = self.api.analysis("BTC")
        self.assertEqual(r["kind"], "computed")
        self.assertIn(r["data"]["bias"], ("long", "short", "none"))
        self.assertIn("checks", r["data"])

    def test_vwap_resets_daily(self):
        day = 86_400_000
        raw = [[0, 1, 2, 0, 1, 10], [day // 2, 1, 4, 2, 3, 10], [day, 1, 10, 10, 10, 5]]
        v = vwap_daily(raw)
        self.assertAlmostEqual(v[0], 1.0)
        self.assertAlmostEqual(v[1], 2.0)
        self.assertAlmostEqual(v[2], 10.0)  # yeni gun -> sifirlandi


FX = Path(__file__).parent / "fixtures"


class TestOverview(unittest.TestCase):
    def setUp(self):
        self.cfg, self.eng, self.api = setup_env()
        self.calls = []

        def get_json(url):
            self.calls.append(url)
            if self.fail:
                raise ConnectionError("ag yok")
            name = "cg_global.json" if url.endswith("/global") else "cg_trending.json"
            return json.loads((FX / name).read_text())

        self.fail = False
        self.api._get_json = get_json

    def test_perps_lists_all_usdt_perpetuals(self):
        d = self.api.perps()
        self.assertEqual(d["kind"], "real")
        syms = [r["symbol"] for r in d["data"]]
        self.assertEqual(set(syms), {"AAA/USDT", "BBB/USDT", "CCC/USDT", "BTC/USDT"})  # BUSD yok; likit olmayan dahil
        self.assertEqual(syms[0], "BTC/USDT")  # hacme gore
        self.assertEqual(syms[-1], "CCC/USDT")

    def test_overview_real_shapes(self):
        d = self.api.overview()["data"]
        g = d["global"]
        self.assertTrue(g["ok"])
        self.assertGreater(g["data"]["mcap"], 1e12)
        self.assertTrue(0 < g["data"]["btc_dom"] < 100)
        self.assertIn("value", g["data"]["fear_greed"])
        self.assertEqual(g["source"], "CoinGecko")
        self.assertTrue(d["trending"]["ok"])
        self.assertTrue(d["trending"]["data"][0]["symbol"])
        mv = d["movers"]["data"]
        self.assertEqual(mv["scanned"], 4)  # BUSD cifti haric
        self.assertEqual(mv["gainers"][0]["symbol"], "AAA")  # CCC likit degil, elendi
        self.assertEqual(mv["losers"][0]["symbol"], "BBB")
        self.assertTrue(all(x["change_pct"] > 0 for x in mv["gainers"]))
        self.assertTrue(all(x["change_pct"] < 0 for x in mv["losers"]))  # BTC +%1 dusenlerde degil
        self.assertNotIn("BTC", [x["symbol"] for x in mv["losers"]])
        fu = d["funding"]["data"]
        self.assertAlmostEqual(fu["highest"][0]["rate_8h"], 0.002)  # 4s -> 8s esdegeri
        self.assertEqual(fu["lowest"][0]["symbol"], "BBB")
        self.assertEqual([x["symbol"] for x in fu["lowest"]], ["BBB"])  # yalnizca negatifler
        oi = {x["symbol"]: x["value_usd"] for x in d["open_interest"]["data"]}
        self.assertEqual(oi["BTC"], 5e9)
        self.assertEqual(oi["ETH"], 1000 * 3000.0)
        self.assertFalse(d["liquidations"]["ok"])  # uydurma yok: acikca 'veri yok'

    def test_stale_and_unavailable(self):
        self.fail = True
        b = self.api._block("global", 300, self.api._cg_global, "CoinGecko")
        self.assertFalse(b["ok"])
        self.assertIn("ag yok", b["error"])
        n = len(self.calls)
        self.api._block("global", 300, self.api._cg_global, "CoinGecko")
        self.assertEqual(len(self.calls), n)  # hatadan sonra 1 dk tekrar deneme yok
        # veri alindiktan sonra hata -> eski veri BAYAT olarak doner
        self.fail = False
        self.api._blocks.clear()
        ok = self.api._block("global", 300, self.api._cg_global, "CoinGecko")
        self.assertTrue(ok["ok"] and not ok["stale"])
        self.api._blocks["global"]["fetched"] -= 400
        self.fail = True
        st = self.api._block("global", 300, self.api._cg_global, "CoinGecko")
        self.assertTrue(st["ok"] and st["stale"])
        self.assertGreaterEqual(st["age_s"], 400)

    def test_portfolio(self):
        d = self.api.portfolio()["data"]
        self.assertEqual(d["equity"], 34.0)
        self.assertAlmostEqual(d["realized"], 4.0)
        self.assertAlmostEqual(d["unrealized"], 1.0)
        self.assertAlmostEqual(d["used_margin"], 49.0 / self.cfg.leverage)
        self.assertAlmostEqual(d["available"], 34.0 - 49.0 / self.cfg.leverage)


class TestServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg, cls.eng, api = setup_env()
        cls.dash = Dashboard(cls.cfg, api=api, port=0).start()

    @classmethod
    def tearDownClass(cls):
        cls.dash.stop()

    def req(self, path, host=None, cookie=None):
        c = http.client.HTTPConnection("127.0.0.1", self.dash.port, timeout=10)
        h = {"Host": host or f"127.0.0.1:{self.dash.port}"}
        if cookie:
            h["Cookie"] = cookie
        c.request("GET", path, headers=h)
        r = c.getresponse()
        body = r.read()
        c.close()
        return r, body

    def cookie(self):
        return f"mb_auth={self.dash.token}"

    def test_bound_to_localhost_only(self):
        self.assertEqual(self.dash.httpd.server_address[0], "127.0.0.1")

    def test_token_file_private(self):
        mode = stat.S_IMODE(os.stat(self.cfg.data_dir / "dashboard_token").st_mode)
        self.assertEqual(mode, 0o600)
        self.assertGreaterEqual(len(self.dash.token), 20)

    def test_requires_token(self):
        r, _ = self.req("/api/status")
        self.assertEqual(r.status, 401)
        r, body = self.req("/")
        self.assertEqual(r.status, 401)
        self.assertIn(b"/panel", body)
        r, _ = self.req("/api/status", cookie="mb_auth=yanlis")
        self.assertEqual(r.status, 401)

    def test_login_sets_cookie_and_strips_token(self):
        r, _ = self.req(f"/?t={self.dash.token}")
        self.assertEqual(r.status, 303)
        self.assertEqual(r.getheader("Location"), "/")
        sc = r.getheader("Set-Cookie")
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Lax", sc)
        r, body = self.req("/api/status", cookie=self.cookie())
        self.assertEqual(r.status, 200)
        self.assertEqual(json.loads(body)["data"]["mode"], "paper")

    def test_login_with_pasted_full_link(self):
        from urllib.parse import quote
        link = f" http://127.0.0.1:{self.dash.port}/?t={self.dash.token} "
        r, _ = self.req("/?t=" + quote(link, safe=""))
        self.assertEqual(r.status, 303)
        self.assertIn("mb_auth=", r.getheader("Set-Cookie"))
        r, body = self.req("/?t=" + quote("http://127.0.0.1/?t=yanlis", safe=""))
        self.assertEqual(r.status, 401)
        self.assertIn("gecersiz".encode(), body)
        self.assertIn(b"<form", body)

    def test_dns_rebinding_blocked(self):
        r, _ = self.req("/api/status", host="evil.example.com", cookie=self.cookie())
        self.assertEqual(r.status, 421)

    def test_path_traversal_blocked(self):
        for path in ("/../bot/config.py", "/%2e%2e/bot/config.py", "/../../.env", "/vendor/../../server.py"):
            r, _ = self.req(path, cookie=self.cookie())
            self.assertEqual(r.status, 404, path)

    def test_security_headers_and_static(self):
        r, body = self.req("/", cookie=self.cookie())
        self.assertEqual(r.status, 200)
        self.assertIn(b"<title>ORION</title>", body)
        self.assertIn("script-src 'self'", r.getheader("Content-Security-Policy"))
        self.assertEqual(r.getheader("X-Frame-Options"), "DENY")
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        r, _ = self.req("/vendor/lightweight-charts.standalone.production.js", cookie=self.cookie())
        self.assertEqual(r.status, 200)
        self.assertIn("javascript", r.getheader("Content-Type"))

    def test_all_api_endpoints(self):
        for name in ("status", "prices", "perps", "universe", "signals", "watch", "positions", "history", "risk", "portfolio",
                     "candles?symbol=BTC&tf=1h&limit=100", "analysis?symbol=BTC"):
            r, body = self.req("/api/" + name, cookie=self.cookie())
            self.assertEqual(r.status, 200, name)
            j = json.loads(body)
            self.assertIn(j["kind"], ("real", "computed", "estimate", "simulated"), name)
        r, body = self.req("/api/candles?symbol=BTC&tf=9z", cookie=self.cookie())
        self.assertEqual(r.status, 400)
        r, _ = self.req("/api/yok", cookie=self.cookie())
        self.assertEqual(r.status, 404)


if __name__ == "__main__":
    unittest.main()

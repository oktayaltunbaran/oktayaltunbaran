"""Denetim D5 (docs/DENETIM_PROMPT.md): panel sunucusu, canli akis, API ve ekran kodu."""
import http.client
import io
import json
import re
import socket
import sqlite3
import time
import unittest
from pathlib import Path
from unittest import mock

import ccxt

from bot import fmt
from bot.demo import DemoAccount
from dashboard import hyperliquid, ws
from dashboard import server as S
from dashboard.api import DashboardAPI
from dashboard.live import LiveFeed
from tests.panel_js import run
from tests.test_dashboard import setup_env
from tests.test_demo import M, T0, Clock, Feed
from tests.helpers import settings

ROOT = Path(__file__).resolve().parents[1]


class Api:
    """Sahte panel API'si: gelen islemler kaydedilir."""
    feed = None

    def __init__(self):
        self.calls, self.val, self.tick = [], 1.0, {"n": 1}

    def action(self, action, args):
        self.calls.append((action, args))
        return {"data": {"ok": True}}

    def positions(self):
        return {"data": [self.val]}

    def stream_tick(self, watch):
        if isinstance(self.tick, Exception):
            raise self.tick
        return self.tick


class Server(unittest.TestCase):
    def setUp(self):
        self.api, self.notes = Api(), []
        self.dash = S.Dashboard(settings(), api=self.api, port=0, notify=self.notes.append).start()
        self.addCleanup(self.dash.stop)
        self.host = f"127.0.0.1:{self.dash.port}"

    def req(self, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.dash.port, timeout=10)
        self.addCleanup(c.close)
        h = {"Host": self.host, "Cookie": f"mb_auth={self.dash.token}", "Origin": f"http://{self.host}",
             "X-CSRF-Token": S.csrf_for(self.dash.token), "Content-Type": "application/json"}
        h.update({k.replace("_", "-"): v for k, v in headers.items()})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        return r.status, r.read()

    def act(self, action, args, nonce=None, **headers):
        return self.req("POST", "/api/action", json.dumps({"action": action, "args": args, "nonce": nonce or f"n{time.time_ns()}"}), **headers)

    def test_non_ascii_key_is_wrong_not_a_crash(self):
        """compare_digest ASCII olmayan metinde istisna atar: istek yanitsiz kapaniyordu."""
        self.assertEqual(self.req("GET", "/?t=%C5%9Fifre", Cookie="")[0], 401)
        self.assertEqual(self.req("GET", "/api/positions", Cookie="mb_auth=\xe7\xf6p")[0], 401)
        self.assertEqual(self.act("pause", {}, X_CSRF_Token="\xe7\xf6p")[0], 403)
        self.assertEqual(self.api.calls, [])

    def test_foreign_cookie_does_not_lock_the_panel(self):
        """127.0.0.1'deki baska bir uygulamanin cerezleri de gelir (portlar cerez ayirmaz)."""
        for other in ("a[b]=1; ", "bozuk cerez; ", "x=\"yarim; ", "mb_auth=eski; "):
            self.assertEqual(self.req("GET", "/api/positions", Cookie=other + f"mb_auth={self.dash.token}")[0], 200, other)
        self.assertEqual(self.req("GET", "/api/positions", Cookie="mb_auth=yanlis; x=1")[0], 401)
        self.assertEqual(self.req("GET", "/api/positions", Cookie=f"baska_mb_auth={self.dash.token}")[0], 401)

    def test_arguments_must_match_whole_text(self):
        """re.match + $ sondaki satir sonunu kabul ediyordu: 'long\\n' dogrulamadan geciyordu."""
        good = {"symbol": "BTC", "side": "long", "margin": "100", "leverage": "5", "sl": "", "tp": ""}
        self.assertEqual(self.act("demo_open", good)[0], 200)
        for k in good:
            self.assertEqual(self.act("demo_open", {**good, k: good[k] + "\n"})[0], 400, k)
        self.assertEqual(self.act("pause", {}, nonce="abcdefgh1234\n")[0], 400)
        self.assertEqual(self.req("GET", "/api/stream?w=BTC%0A")[0], 400)
        self.assertEqual(len(self.api.calls), 1)

    def test_one_broken_number_does_not_break_the_screen(self):
        self.api.val = float("nan")
        st, body = self.req("GET", "/api/positions")
        self.assertEqual((st, json.loads(body, parse_constant=lambda c: self.fail(c))), (200, {"data": [None]}))
        self.assertEqual(json.loads(S.dumps({"a": [1.5, float("inf"), {"b": (float("-inf"), "x")}]})), {"a": [1.5, None, {"b": [None, "x"]}]})

    def test_errors_do_not_leak_secrets(self):
        key = "https://api.x.com/bot123456789:AAbbCCddEEffGGhhIIjjKKllMMnnOOppQQr/getMe"
        self.api.positions = mock.Mock(side_effect=RuntimeError(key))
        st, body = self.req("GET", "/api/positions")
        self.assertEqual(st, 500)
        self.assertIn(b"RuntimeError", body)
        self.assertNotIn(b"AAbbCCdd", body)

    def stream(self):
        s = socket.create_connection(("127.0.0.1", self.dash.port), timeout=5)
        self.addCleanup(s.close)
        s.sendall(f"GET /api/stream?w=BTC HTTP/1.0\r\nHost: {self.host}\r\nCookie: mb_auth={self.dash.token}\r\n\r\n".encode())
        return s

    def test_frozen_tabs_give_their_stream_back(self):
        """Donmus sekme okumaz: yazma sonsuza kadar bekler, 4 canli akis hakki biter, panel canli fiyat gostermez."""
        self.dash.httpd.RequestHandlerClass.timeout = 0.5
        self.api.tick = {"x": "y" * 6_000_000}      # soket tamponlarina sigmaz
        frozen = [self.stream() for _ in range(S.STREAM_MAX)]
        time.sleep(0.3)
        self.assertEqual(self.req("GET", "/api/stream?w=BTC")[0], 429)
        self.api.tick = {"n": 1}
        end, line = time.time() + 6, b""
        while time.time() < end and b"200" not in line:
            line = self.stream().recv(200)
            time.sleep(0.2)
        self.assertIn(b"200 OK", line)
        self.assertEqual(len(frozen), S.STREAM_MAX)

    def test_default_timeout_is_set(self):
        self.assertEqual(self.dash.httpd.RequestHandlerClass.timeout, 30)

    def test_stream_error_is_not_written_into_the_stream(self):
        self.api.tick = sqlite3.OperationalError("database is locked")
        with self.assertLogs("bot.dashboard", "WARNING") as lg:
            got, s = b"", self.stream()
            while chunk := s.recv(4096):
                got += chunk
        self.assertNotIn(b"{", got.split(b"\r\n\r\n", 1)[1])      # eskiden akisin icine JSON hata + ikinci baslik yaziliyordu
        self.assertIn("canli akis", lg.output[0])
        self.api.tick = {"n": 1}
        for _ in range(S.STREAM_MAX):                             # yer geri verildi
            self.assertIn(b"200 OK", self.stream().recv(200))

    def test_wrong_pin_warning_once(self):
        """Bekleme suresinde sayac artmaz; ayni uyari her denemede yeniden gidiyordu."""
        self.dash.pins.set("482913")
        for _ in range(9):
            self.req("POST", "/login", "pin=111111")
        self.assertEqual([re.search(r"\d+ kez", n).group() for n in self.notes], ["3 kez", "5 kez"])

    def test_action_budget_after_clock_set_back(self):
        lim, t = S.RateLimiter(2), [1_000_000.0]
        with mock.patch("time.time", lambda: t[0]):
            self.assertEqual([lim.allow(), lim.allow(), lim.allow()], [True, True, False])
            t[0] -= 3600                                          # telefon saati duzeldi: 1 saat kilitli kalmasin
            self.assertTrue(lim.allow())


class FeedClient:
    def __init__(self):
        self.n = 0

    def fapiPublicGetTicker24hr(self):
        self.n += 1
        return [{"symbol": "BTCUSDT", "lastPrice": "100", "priceChangePercent": "1", "quoteVolume": "5"}]

    def fapiPublicGetTickerPrice(self):
        self.n += 1
        return [{"symbol": "BTCUSDT", "price": "101"}]


class TestFeed(unittest.TestCase):
    def test_clock_set_back(self):
        """Saat geri alininca (or. telefon saati duzeldi) eski fiyat 'taze' sayiliyor ve yoklama duruyordu."""
        t, ex = [1_000_000.0], FeedClient()
        f = LiveFeed("binance", client_factory=lambda v: ex, ws_urls=(), clock=lambda: t[0])
        f.poll_once()
        self.assertEqual(f.price("BTC/USDT")[0], 100.0)
        t[0] -= 3600
        self.assertIsNone(f.price("BTC/USDT"))
        self.assertFalse(f.fresh())
        self.assertIsNone(f.tickers("binance"))
        self.assertEqual(f.changes(), {})
        f.poll_once()
        self.assertEqual(ex.n, 2)
        self.assertTrue(f.fresh())

    def test_clock_set_back_with_websocket(self):
        """Yayin 'canli' sayilip REST yedegi 1 saat susuyor, 24 saatlik liste hic yenilenmiyordu."""
        t, ex = [1_000_000.0], FeedClient()
        f = LiveFeed("binance", client_factory=lambda v: ex, ws_urls=("wss://x",), clock=lambda: t[0])
        f.poll_once()                                                  # 24 saatlik tam liste
        t[0] += 3
        f._ws_merge({"BTC/USDT": {"last": 102.0, "change_pct": 1.0, "quote_volume": 5.0}})
        self.assertTrue(f.ws_live())
        t[0] -= 3600
        self.assertFalse(f.ws_live())
        f._ws_merge({"BTC/USDT": {"last": 103.0, "change_pct": 1.0, "quote_volume": 5.0}})
        self.assertTrue(f.ws_live())
        f.poll_once()                                                  # yayin canliyken 60 sn'de bir tam liste
        self.assertEqual((ex.n, f.calls["binance:ticker/24hr"]), (2, 2))

    def test_polling_thread_survives_errors(self):
        """needed_venues istisnasi is parcacigini oldururdu: bot yeniden baslayana kadar canli fiyat yok."""
        n = []

        def needed():
            n.append(1)
            if len(n) == 1:
                raise RuntimeError("veritabani kilitli")
            return ()
        f = LiveFeed("binance", client_factory=lambda v: FeedClient(), ws_urls=(), needed_venues=needed).start()
        self.addCleanup(f.stop)
        f.lease(30)
        self.assertTrue(f.wait_fresh(4))

    def test_socket_closed_when_handshake_fails(self):
        """wrap_socket ham soketi devralir: hata yolunda ham soketi kapatmak baglantiyi acik birakiyordu."""
        class Wrapped:
            closed = False

            def sendall(self, b):
                pass

            def recv(self, n):
                return b"HTTP/1.1 403 Forbidden\r\n\r\n"

            def close(self):
                self.closed = True
        w = Wrapped()
        ctx = mock.Mock(wrap_socket=lambda raw, server_hostname: w)
        with mock.patch.object(ws.socket, "create_connection"), mock.patch.object(ws, "_tls_context", return_value=ctx):
            with self.assertRaises(ws.WSError):
                ws.WebSocket.connect("wss://x.example/ws")
        self.assertTrue(w.closed)

    def test_leaderboard_names_split_between_chunks(self):
        rows = [{"ethAddress": "0x1", "displayName": "Şeyh 🐋 ığ"}, {"ethAddress": "0x2", "displayName": "ç"}]
        raw = json.dumps({"leaderboardRows": rows}, ensure_ascii=False).encode()
        for chunk in (1, 2, 3, 7):
            self.assertEqual(list(hyperliquid.iter_leaderboard(io.BytesIO(raw), chunk)), rows, chunk)


class TestApi(unittest.TestCase):
    def setUp(self):
        self.cfg, self.eng, self.api = setup_env()

    def test_locked_database_is_not_an_empty_one(self):
        """'Acik pozisyon yok' ya da baslangic bakiyesi yazmak yaniltici: hata olarak doner, ekrandaki son veri kalir."""
        class Conn:
            def execute(self, *a):
                raise sqlite3.OperationalError("database is locked")

            def close(self):
                pass
        with mock.patch.object(self.api, "_db", return_value=Conn()):
            for f in (self.api.positions, self.api.portfolio, self.api.signals, lambda: self.api._kv("paper_equity", 3000)):
                with self.assertRaises(sqlite3.OperationalError):
                    f()

    def test_missing_table_is_still_empty(self):
        empty = sqlite3.connect(":memory:", check_same_thread=False)
        empty.row_factory = sqlite3.Row
        with mock.patch.object(self.api, "_db", return_value=empty):
            self.assertEqual(self.api._trades("open_mode", ("paper",)), [])
        with mock.patch.object(self.api, "_db", return_value=sqlite3.connect(":memory:")):
            self.assertEqual(self.api._kv("paused", False), False)

    def test_chart_marks_only_this_mode(self):
        db = sqlite3.connect(self.cfg.data_dir / "bot.sqlite3")
        db.execute("UPDATE trades SET mode='live' WHERE symbol='ETH/USDT' AND pnl_usdt < 0")
        db.commit()
        db.close()
        marks = self.api.candles("ETH/USDT", "2h")["data"]["marks"]
        self.assertEqual(len([m for m in marks if m["type"] == "exit"]), 2)
        self.assertTrue(all(m["pnl"] > 0 for m in marks if m["type"] == "exit"))

    def test_price_of_an_open_trade_comes_from_its_exchange(self):
        """Islem Bybit'te acildiysa K/Z Bybit fiyatiyla; canli akis ile ilk yukleme ayni sayiyi gosterir."""
        t = self.api.positions()["data"][0]
        f = mock.Mock(price=lambda s, v=None: ({"bybit": 90.0}.get(v, 100.0), 1, v), changes=lambda v=None: {}, fresh=lambda *a: True)
        db = sqlite3.connect(self.cfg.data_dir / "bot.sqlite3")
        db.execute("UPDATE trades SET exchange='bybit' WHERE id=?", (t["id"],))
        db.commit()
        db.close()
        self.api.feed = f
        self.assertEqual(self.api.positions()["data"][0]["mark"], 90.0)
        self.assertEqual(self.api.stream_tick([])["positions"][0]["mark"], 90.0)

    def test_market_list_survives_an_outage(self):
        with mock.patch.object(self.api.md.swap["binance"], "fetch_tickers", side_effect=ccxt.NetworkError("yok")):
            self.api._vmap = {"QQQ/USDT": "okx"}
            self.api._cache.clear()
            with self.assertRaises(ConnectionError):
                self.api.perps()
        self.assertEqual(self.api._venue("QQQ/USDT"), "okx")       # coin -> borsa tablosu bosalmadi
        self.api.perps()
        self.assertEqual(self.api._venue("QQQ/USDT"), "okx")

    def test_coin_names_with_multiplier(self):
        self.api._vmap = {"1000PEPE/USDT": "binance", "BTC/USDT": "binance", "1INCH/USDT": "binance"}
        names = self.api._perp_names()
        self.assertEqual([names.get(x) for x in ("PEPE", "1000PEPE", "BTC", "1INCH", "YOK")],
                         ["1000PEPE/USDT", "1000PEPE/USDT", "BTC/USDT", "1INCH/USDT", None])
        with mock.patch.object(self.api.md, "ohlcv", side_effect=ccxt.BadSymbol("binanceusdm does not have market symbol")):
            for f in (lambda s: self.api.candles(s, "2h"), self.api.analysis):
                with self.assertRaisesRegex(ValueError, "PEPE için USDT vadeli çifti yok; borsada 1000PEPE"):
                    f("PEPE/USDT")
                with self.assertRaisesRegex(ValueError, "^YOK için USDT vadeli çifti yok$"):
                    f("YOK/USDT")

    def test_lists_carry_the_tradable_name(self):
        from bot.coins import CoinInfo

        def coin(sym):
            return CoinInfo("x", sym, sym, 1.0, 5.0, 1.0, 1)
        self.api._vmap = {"1000PEPE/USDT": "binance"}
        self.eng.universe = mock.Mock(top=[coin("PEPE"), coin("STETH")], memes=[coin("PEPE")], security={}, _t_top=1, _t_meme=1,
                                      source_name="x")
        d = self.api.universe()["data"]
        self.assertEqual([c["perp"] for c in d["top"] + d["memes"]], ["1000PEPE/USDT", None, "1000PEPE/USDT"])

    def test_cache_is_bounded_and_survives_clock_change(self):
        t = [1_000_000.0]
        with mock.patch("time.time", lambda: t[0]):
            for i in range(50):
                self.api._cached(f"c:binance:COIN{i}:2h:400", 20, lambda: [0] * 10)
                t[0] += 60
            self.assertLessEqual(len(self.api._cache), self.api.CACHE_KEEP_S // 60 + 2)
            t[0] -= 7200
            self.assertEqual(self.api._cached("c:binance:COIN49:2h:400", 20, lambda: "yeni"), "yeni")

    def test_block_age_after_clock_set_back(self):
        t = [1_000_000.0]
        with mock.patch("time.time", lambda: t[0]):
            self.api._block("x", 60, lambda: 1, "k")
            t[0] -= 3600
            v = self.api._block_view("x", 60, "k")
            self.assertEqual((v["age_s"], v["stale"]), (None, True))
            self.assertTrue(self.api._block_due("x", 60))

    def test_failed_block_waits_a_minute_also_after_clock_change(self):
        t, n = [1_000_000.0], []

        def fn(ok=False):
            n.append(1)
            if not ok:
                raise OSError("yok")
            return 1
        with mock.patch("time.time", lambda: t[0]):
            for _ in range(3):
                self.api._block("x", 60, fn, "k")                      # hic veri yokken: 1 deneme, sonra bekle
            self.assertEqual(len(n), 1)
            t[0] -= 7200
            self.api._block("x", 60, lambda: fn(True), "k")            # saat geri alindi: 2 saat beklemez
            self.assertEqual(len(n), 2)
            t[0] += 61
            for _ in range(3):
                self.api._block("x", 60, fn, "k")                      # veri varken hata: yine 1 deneme
            self.assertEqual(len(n), 3)
            t[0] += 61
            self.assertEqual(self.api._block("x", 60, lambda: fn(True), "k")["stale"], False)

    def test_demo_price_after_clock_set_back(self):
        t, ex = [1_000_000.0], mock.Mock()
        ex.fetch_ticker.side_effect = [{"last": 100.0}, {"last": 90.0}]
        with mock.patch("time.time", lambda: t[0]), mock.patch.dict(self.api.md.swap, {"binance": ex}), \
                mock.patch.object(self.api.md, "_ensure"):
            self.assertEqual([self.api._demo_price("BTC/USDT"), self.api._demo_price("BTC/USDT")], [100.0, 100.0])
            t[0] -= 3600
            self.assertEqual(self.api._demo_price("BTC/USDT"), 90.0)    # eski fiyatla likidasyon hesaplanmaz

    def test_unfinished_candle_decided_by_request_time(self):
        """Mum kapanmadan istenmis veri, onbellekten kapanistan sonra okunsa da son mum kesin sayilmaz."""
        self.api.md.swap["binance"].parse_timeframe = lambda tf: 7200
        raw = [[i * 7_200_000, 100, 101, 99, 100, 5] for i in range(400)]
        self.api._cache["c:binance:BTC/USDT:2h:400"] = (time.time(), (raw, 400 * 7_200_000 - 1000))
        self.assertTrue(self.api.candles("BTC/USDT", "2h")["data"]["live_bar_open"])
        self.api._cache["c:binance:BTC/USDT:2h:400"] = (time.time(), (raw, 400 * 7_200_000 + 1000))
        self.assertFalse(self.api.candles("BTC/USDT", "2h")["data"]["live_bar_open"])


class TestDemoWatch(unittest.TestCase):
    """Elle demo islem: bot ya da ag kapaliyken gecen dakikalar da sayilir."""

    def acc(self):
        cfg, feed, clock = settings(fee_rate=0.0006, slippage_pct=0.05), Feed({"BTC/USDT": 100.0}), Clock()
        feed.asked = []

        def c1m(sym, n):
            feed.asked.append(n)
            return feed.candles.get(sym, [])[-n:]
        return DemoAccount(cfg, cfg.data_dir / "bot.sqlite3", price=feed.price, candles_1m=c1m, now=clock), feed, clock

    def bars(self, *rows):
        t = T0 // M * M + M
        return [[t + i * M, 100.0, h, lo, 100.0, 1.0] for i, (h, lo) in enumerate(rows)]

    def test_stop_hit_while_the_bot_was_off(self):
        a, feed, clock = self.acc()
        a.open("BTC/USDT", "long", 100, 5, sl=95.0)
        rows = [(101, 99)] * 60
        rows[5] = (100, 94)                                          # 5. dakikada stop
        feed.candles["BTC/USDT"] = self.bars(*rows)
        clock.t += 60 * 60
        ev = a.tick()
        self.assertEqual(len(ev), 1)
        self.assertIn("(stop)", ev[0])
        self.assertGreaterEqual(feed.asked[-1], 61)

    def test_first_event_wins(self):
        """Once hedef, dakikalar sonra stop seviyesi: hedefte kapanmistir (eskiden araligin en kotusu secilirdi)."""
        a, feed, clock = self.acc()
        a.open("BTC/USDT", "long", 100, 5, sl=95.0, tp=105.0)
        rows = [(101, 99)] * 30
        rows[4], rows[20] = (106, 100), (100, 90)
        feed.candles["BTC/USDT"] = self.bars(*rows)
        clock.t += 30 * 60
        self.assertIn("(hedef)", a.tick()[0])

    def test_same_candle_stays_pessimistic(self):
        a, feed, clock = self.acc()
        a.open("BTC/USDT", "short", 100, 5, sl=105.0, tp=95.0)
        feed.candles["BTC/USDT"] = self.bars((101, 99), (106, 94))
        clock.t += 180
        self.assertIn("(stop)", a.tick()[0])

    def test_gap_is_bounded(self):
        a, feed, clock = self.acc()
        a.open("BTC/USDT", "long", 100, 5)
        clock.t += 90 * 86400
        a.tick()
        self.assertEqual(feed.asked[-1], a.MAX_GAP_MIN)

    def test_api_asks_every_missing_minute(self):
        """Tek istek en cok 1000 mum: uzun aralik sayfa sayfa, eksiksiz."""
        cfg, eng, api = setup_env()
        ex, now = api.md.swap["binance"], 1_700_000_000_000 // M * M
        asked = []

        def ohlcv(sym, tf, since=None, limit=None, params=None):
            asked.append((sym, tf, limit))
            a = max(since, now - 5000 * M)
            return [[t, 1, 1, 1, 1, 1] for t in range(-(-a // M) * M, now + 1, M)][:limit]
        with mock.patch.object(ex, "fetch_ohlcv", ohlcv), mock.patch.object(ex, "milliseconds", lambda: now + 5000, create=True), \
                mock.patch.object(ex, "parse_timeframe", lambda tf: 60):
            rows = api._demo_candles("BTC/USDT", 2500)
        ts = [r[0] for r in rows]
        self.assertEqual(ts, list(range(ts[0], now + 1, M)))
        self.assertGreaterEqual(len(ts), 2500)
        self.assertEqual({x[:2] for x in asked}, {("BTC/USDT:USDT", "1m")})

    def test_notice_goes_through_the_queue(self):
        """Telegram istemcisi is parcaciklari arasinda paylasilmaz: panel parcacigi motor.notify cagirmaz."""
        import queue
        cfg, eng, api = setup_env()
        eng.panel_notices = queue.Queue()
        eng.notify = mock.Mock(side_effect=AssertionError("panel is parcacigindan Telegram"))
        api.demo.notify("x")
        self.assertEqual(eng.panel_notices.get_nowait(), "x")


class TestScreenCode(unittest.TestCase):
    """app.js davranisi (sahte tarayici: tests/panel_js.py)."""

    def test_profit_factor_text_same_as_server(self):
        self.assertEqual(run(self, "return [PARITY_FMT.pf(null), PARITY_FMT.pf(1.5)];"),
                         [DashboardAPI.parity_text("pf", None), DashboardAPI.parity_text("pf", 1.5)])

    TICK = "const tick = (sig, px) => ({ ts: clock, positions: [], prices: { BTC: { last: px || 100, ts: clock } }, sig }); live.sig = null; live.sigAt = 0;"

    def test_change_during_the_pause_is_not_lost(self):
        """3 sn icinde ikinci degisiklik (or. iki islem art arda kapandi): imza kabul edilip ekran yenilenmiyordu."""
        n = run(self, self.TICK + """
          let n = 0; LOADERS.home = () => { n += 1; }; const out = [];
          applyTick(tick("a")); out.push(n);
          clock += 5000; applyTick(tick("b")); out.push(n);
          clock += 1000; applyTick(tick("c")); out.push(n);
          clock += 1000; applyTick(tick("c")); out.push(n);
          clock += 2000; applyTick(tick("c")); out.push(n);
          clock += 5000; applyTick(tick("c")); out.push(n);
          return out;""")
        self.assertEqual(n, [0, 1, 1, 1, 2, 2])

    CHART = """
      const bar = (t) => ({ t, o: 100, h: 101, l: 99, c: 100, v: 1 }), H2 = 7200000, start = Math.floor(clock / H2) * H2;
      const ind = Object.fromEntries(["ema20", "ema50", "ema200", "vwap", "st_line", "st_dir"].map((k) => [k, [null, null]]));
      reply.candles = { symbol: "BTC/USDT", tf: "2h", candles: [bar(start - H2), bar(start)], ind, marks: [], open: [], live_bar_open: true };
      reply.analysis = { bias: null, checks: [], blocks: [], bar_ts: 1 }; state.tf = "2h"; state.sym = "BTC/USDT"; state.tab = "coin";
      await loadChart(); await settle(); drawn.length = 0;"""

    def test_closed_candle_is_not_touched_by_live_price(self):
        out = run(self, self.TICK + self.CHART + """
          applyTick(tick("a", 105)); const live1 = drawn.slice(); drawn.length = 0; calls.length = 0;
          clock = start + H2 + 1000; applyTick(tick("a", 140)); await settle();
          const asked = calls.filter((c) => c.name === "candles").length;
          clock += 1000; applyTick(tick("a", 141)); await settle();
          return { live1, after: drawn.filter((x) => x.high >= 140), asked, again: calls.filter((c) => c.name === "candles").length };""")
        self.assertEqual((out["live1"][0]["close"], out["live1"][0]["high"]), (105, 105))
        self.assertEqual(out["after"], [])                           # eskiden kapanmis mumun tepesi 140 cizilirdi
        self.assertEqual((out["asked"], out["again"]), (1, 1))       # yeni mum istendi, saniyede bir degil

    def test_refused_stream_is_tried_again(self):
        out = run(self, """
          const es = live.es; es.readyState = 0; es.onerror(); const kept = live.es === es;
          timers.length = 0; es.readyState = 2; es.onerror(); const n = streams.length;
          const t = timers.filter((x) => x.ms >= 5000); t.forEach((x) => x.f());
          return [kept, n, streams.length, live.es === streams[streams.length - 1]];""")
        self.assertEqual(out, [True, 1, 2, True])

    def test_failed_refresh_keeps_the_numbers(self):
        """Yenileme basarisizsa eldeki sayilar silinmez, 'Güncellenemedi' yazilir."""
        stats = {"net": 5, "trades": 1, "profit_factor": None, "max_dd": 0, "avg_r": 1, "win_rate": 100, "avg_win": 5, "avg_loss": 0}
        reply = {"history": {"stats": stats, "drift": {"proof_n": 1700, "n": 1, "status": "", "text": "x"}, "curve": []},
                 "portfolio": {"equity": 10000, "available": 9000, "used_margin": 1000, "realized": 1, "unrealized": 1, "open_positions": 1, "day": 1, "week": 1, "month": 1},
                 "risk": {"equity": 10000, "min_equity": 2000.5, "day_pnl": -1, "max_daily_loss": 200.5, "loss_streak": 0, "max_streak": 6, "open_positions": 1,
                          "max_positions": 27, "open_risk": 21, "per_trade": 21.5, "leverage": 5, "paused": False, "blocked_symbols": []},
                 "demo": {"enabled": True, "price_ok": True, "equity": 3000, "free": 3000, "used_margin": 0, "unrealized": 0, "realized": 0, "net_pnl": 0, "deposits": 3000,
                          "stats": {"trades": 0, "wins": 0, "win_rate": None, "liquidations": 0}, "positions": [], "history": [], "limits": {"fee_rate": 0.0006, "mmr": 0.005}}}
        out = run(self, "Object.assign(reply, " + json.dumps(reply) + """); state.mode = "paper";
          const all = [["stats", loadPerf], ["pf", loadPortfolio], ["risk", loadRisk], ["demo-pos", loadDemo]], out = {};
          for (const [id, f] of all) { await f(); await settle(); out[id] = [$(id).textContent]; }
          Object.keys(reply).forEach((k) => { reply[k] = { error: "bozuk" }; });
          for (const [id, f] of all) { await f(); await settle(); out[id].push($(id).textContent); }
          return out;""")
        for k, (ok, bad) in out.items():
            self.assertTrue(bad.startswith(ok), k)
            self.assertIn("Güncellenemedi", bad, k)
        self.assertIn("Kâr faktörü— (kayıp yok)", out["stats"][0])
        for x in ("2.000,5 USDT", "-200,5 $", "21,5 $"):             # ondalik nokta yok
            self.assertIn(x, out["risk"][0])

    def test_texts_say_who_guards_the_stop(self):
        out = run(self, 'state.mode = "paper"; const a = keepTxt(); state.mode = "live"; return [a, keepTxt()];')
        self.assertIn("bot izler", out[0])
        self.assertNotIn("borsadaki stop", out[0])                   # simulasyonda borsada emir yok
        self.assertIn("borsadaki stoplarla", out[1])
        app = (ROOT / "dashboard/static/app.js").read_text(encoding="utf-8")
        self.assertEqual(app.count("borsadaki stoplarla korunmaya"), 1)   # acil durdurma ve duraklatma ayni metni kullanir

    def test_action_result_does_not_repeat_the_title(self):
        """Motorun 'Panel işlemi: …' basligi bildirimde ayiklanir; metin iki tarafta ayni olmali."""
        src = (ROOT / "bot" / "engine_commands.py").read_text(encoding="utf-8")
        key = re.search(r'!m\.includes\("([^"]+)"\)', (ROOT / "dashboard/static/app.js").read_text(encoding="utf-8")).group(1)
        self.assertIn(key, src)
        out = run(self, """state.csrf = "c"; LOADERS.home = () => {}; reply.pending = { pending: [] };
          reply.action = { ok: true, message: "tamam", messages: ["🖥 Panel işlemi: Kapat", "🟩 BTC kapandı"] };
          await act("close", { trade_id: "1" }); return $("toast").textContent;""")
        self.assertEqual(out, "BTC kapandı")

    def test_coin_lists_open_the_right_chart(self):
        out = run(self, """
          const opened = []; LOADERS.coin = () => opened.push(state.sym);
          reply.perps = [{ symbol: "1000PEPE/USDT", last: 1, quote_volume: 9, change_pct: 1 }]; reply.scanner = { results: [] };
          const m = { symbol: "PEPE", perp: "1000PEPE/USDT", volume_24h: 5, chain_name: "ETH", change_24h: 1 };
          reply.universe = { top: [], memes: [m], top_ts: 1, memes_ts: 1 };
          state.mk.filter = "meme"; await loadMkList(); await settle();
          $("mk-list").querySelector(".row").click();
          reply.universe.top = [{ ...m, name: "Pepe", rank: 9 }]; state.mk.filter = "top"; await loadMkList(); await settle();
          $("mk-list").querySelector(".row").click();
          whaleCoinRow({ coin: "kPEPE", gross_usd: 2, long_usd: 1, net_usd: 0, short_usd: 1, wallets: 1, long_n: 1, short_n: 0 }).click();
          return [opened, hlSym("kPEPE"), hlSym("BTC"), hlSym("KAS")];""")
        self.assertEqual(out, [["1000PEPE/USDT"] * 3, "1000PEPE/USDT", "BTC/USDT", "KAS/USDT"])
        self.assertNotIn('c.coin + "/USDT"', (ROOT / "dashboard/static/app.js").read_text(encoding="utf-8"))

    def test_no_coin_yet(self):
        out = run(self, """reply.status = { mode: "paper", symbols: [], vault: "none" }; state.sym = null; state.symbols = []; clear($("sym"));
          await loadStatus(); return [$("sym").textContent, String(state.sym)];""")
        self.assertEqual(out, ["", "null"])                          # eskiden 'undefined' adli bir coin eklenirdi

    def test_new_trade_while_paging_history(self):
        """2. sayfa istenirken yeni islem kapandiysa satirlar kayar: liste bastan alinir, islem iki kez gorunmez."""
        out = run(self, """
          const row = (id) => ({ id, day: 0, symbol: "C" + id + "/USDT", side: "long", pnl: 1, r: 1, reason: "x", closed_at: 1 });
          const page = (ids, total) => { reply.trades = { rows: ids.map(row), total, net: 1, today: 0, days: { 0: { n: 1, net: 1 } } }; };
          page([3, 2], 3); await loadTrades(true); await settle();
          page([2, 1], 4); const p = loadTrades(true, true); await Promise.resolve();
          page([4, 3], 4); await p; await settle();
          return [calls.filter((c) => c.name === "trades").map((c) => c.q.offset), $("history").querySelectorAll(".sym").map((n) => n.textContent)];""")
        self.assertEqual(out[0], ["0", "2", "0"])
        self.assertEqual(len(out[1]), len(set(out[1])))

    def test_late_chart_error_belongs_to_another_trade(self):
        out = run(self, """
          state.trData = { opened_at: clock - 1, symbol: "BTC/USDT" };
          state.trade = 7; const p = loadTradeChart(7); state.trade = 8; await p; const other = $("tr-chart-meta").textContent;
          await loadTradeChart(8); return [other, $("tr-chart-meta").textContent];""")
        self.assertEqual(out[0], "")
        self.assertIn("Grafik alınamadı", out[1])

    def test_evidence_names_and_numbers(self):
        src = (ROOT / "scanner" / "detectors.py").read_text(encoding="utf-8")
        keys = set(re.findall(r'"([a-z0-9_]+)": (?:_r\(|p\.|rising|"|\()', src)) - set(__import__("scanner.detectors", fromlist=["TYPES"]).TYPES)
        self.assertGreaterEqual(len(keys), 20)
        out = run(self, "return [Object.keys(EV_NAMES), evVal(1234.5), evVal(0.00001234), evVal(48), evVal(true), evVal(null)];")
        shown = run(self, """
          const hit = { type: "vol_spike", label: "Hacim patlaması", direction: "bull", score: 3, evidence: { hacim_kati: 4.25, medyan_mum: 48 } };
          reply.scanner = { enabled: true, ok: true, ts: clock, age_s: 5, stale: false, running: false, scanned: 1, liquid_pairs: 1, total_pairs: 1, timeframe: "2h",
            duration_s: 12.34, error: null, config: { min_volume: 1e6, interval_min: 15 }, history: [],
            results: [{ symbol: "BTC/USDT", score: 8, price: 1, change_24h: 1, quote_volume: 1e6, bias: "bull", hits: [hit], bar_ts: 1, funding_8h: null }] };
          scanF.open = "BTC/USDT"; await loadScanner(); await settle();
          return $("scan-info").textContent + $("scan-list").textContent;""")
        self.assertIn("hacim (kat) 4,25 · karşılaştırılan mum 48", shown)
        self.assertIn("12 sn", shown)
        self.assertEqual(sorted(keys - set(out[0])), [])
        self.assertEqual(out[1:], [fmt.px(1234.5), fmt.px(0.00001234), "48", "evet", "—"])


if __name__ == "__main__":
    unittest.main()

"""H2: saf Python WebSocket istemcisi (dashboard/ws.py) ve canli akisin WebSocket yolu.
Ag yok: yerel bir RFC 6455 test sunucusu (bu dosyada) kullanilir."""
import base64
import hashlib
import json
import socket
import struct
import threading
import time
import unittest

from dashboard import live
from dashboard.live import LiveFeed, parse_binance_mini
from dashboard.ws import GUID, WSClosed, WSError, WebSocket, accept_key, encode_frame
from tests.test_live import FakeVenue


def server_frame(op, payload, fin=True):
    return encode_frame(op, payload, mask=False, fin=fin)


def read_client_frame(conn):
    h = conn.recv(2)
    n = h[1] & 0x7F
    assert h[1] & 0x80, "istemci cercevesi maskeli olmali"
    if n == 126:
        n = struct.unpack("!H", conn.recv(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", conn.recv(8))[0]
    key = conn.recv(4)
    data = b""
    while len(data) < n:
        data += conn.recv(n - len(data))
    return h[0] & 0x0F, bytes(b ^ key[i % 4] for i, b in enumerate(data))


class WSServer:
    """Tek baglantilik test sunucusu; script(conn) el sikismadan sonra calisir."""

    def __init__(self, script, bad_accept=False, status="101 Switching Protocols"):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]
        self.script, self.bad_accept, self.status = script, bad_accept, status
        self.got, self.conns = [], 0
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            self.conns += 1
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        try:
            req = b""
            while b"\r\n\r\n" not in req:
                req += conn.recv(4096)
            key = [ln.split(":", 1)[1].strip() for ln in req.decode().split("\r\n") if ln.lower().startswith("sec-websocket-key")][0]
            acc = "x" if self.bad_accept else base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
            conn.sendall(f"HTTP/1.1 {self.status}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         f"Sec-WebSocket-Accept: {acc}\r\n\r\n".encode())
            self.script(conn, self)
        except (OSError, IndexError, AssertionError):
            pass
        finally:
            conn.close()

    def url(self):
        return f"ws://127.0.0.1:{self.port}/ws/x"

    def close(self):
        self.srv.close()


class TestFrames(unittest.TestCase):
    def test_accept_key_rfc_example(self):
        self.assertEqual(accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_lengths_and_mask(self):
        for n in (0, 125, 126, 65535, 65536):
            f = encode_frame(1, b"a" * n, mask=False)
            ws = WebSocket.__new__(WebSocket)
            ws._buf, ws._frag, ws.closed = f, None, False
            self.assertEqual(ws._frame(), (True, 1, b"a" * n))
        m = encode_frame(1, b"hello", mask=True)
        self.assertTrue(m[1] & 0x80)
        self.assertNotIn(b"hello", m)


class TestClient(unittest.TestCase):
    def run_script(self, script, **kw):
        srv = WSServer(script, **kw)
        self.addCleanup(srv.close)
        return srv

    def test_text_ping_fragment_close(self):
        def script(conn, srv):
            conn.sendall(server_frame(1, "merhaba".encode()))
            conn.sendall(server_frame(9, b"p1"))                       # ping -> pong beklenir
            srv.got.append(read_client_frame(conn))
            big = json.dumps([{"s": "X%dUSDT" % i} for i in range(3000)]).encode()
            conn.sendall(server_frame(1, big[:70000], fin=False))      # parcali + 64 KiB ustu
            conn.sendall(server_frame(0, big[70000:]))
            msg = server_frame(1, b"yarim")
            conn.sendall(msg[:3]); time.sleep(0.3); conn.sendall(msg[3:])   # zaman asimi kismi cerceveyi kaybetmez
            srv.got.append(read_client_frame(conn))                    # istemcinin gonderdigi
            conn.sendall(server_frame(8, struct.pack("!H", 1000)))
            srv.got.append(read_client_frame(conn))                    # kapanis cevabi
        srv = self.run_script(script)
        ws = WebSocket.connect(srv.url(), timeout=5)
        ws.settimeout(2)
        self.assertEqual(ws.recv(), "merhaba")
        self.assertEqual(len(json.loads(ws.recv())), 3000)
        ws.settimeout(0.1)
        got = None
        for _ in range(20):
            got = ws.recv()
            if got is not None:
                break
        self.assertEqual(got, "yarim")
        ws.settimeout(2)
        ws.send_text("selam")
        with self.assertRaises(WSClosed):
            ws.recv()
        time.sleep(0.2)
        self.assertEqual(srv.got[0], (0xA, b"p1"))
        self.assertEqual(srv.got[1], (1, b"selam"))
        self.assertEqual(srv.got[2][0], 8)

    def test_handshake_must_verify(self):
        srv = self.run_script(lambda c, s: None, bad_accept=True)
        with self.assertRaises(WSError):
            WebSocket.connect(srv.url(), timeout=5)
        srv2 = self.run_script(lambda c, s: None, status="451 Unavailable")
        with self.assertRaisesRegex(WSError, "reddedildi"):
            WebSocket.connect(srv2.url(), timeout=5)
        with self.assertRaises(WSError):
            WebSocket.connect("http://ornek/", timeout=1)

    def test_masked_server_frame_and_oversize_rejected(self):
        def script(conn, srv):
            conn.sendall(encode_frame(1, b"x", mask=True))
            time.sleep(0.5)
        ws = WebSocket.connect(self.run_script(script).url(), timeout=5)
        ws.settimeout(2)
        with self.assertRaisesRegex(WSError, "maskeli"):
            ws.recv()
        ws.close()

        def big(conn, srv):
            conn.sendall(bytes([0x81, 127]) + struct.pack("!Q", (1 << 20) + 1))
            time.sleep(0.5)
        ws = WebSocket.connect(self.run_script(big).url(), timeout=5)
        ws.settimeout(2)
        with self.assertRaisesRegex(WSError, "buyuk"):
            ws.recv()
        ws.close()


def mini(sym, c, o, q=1000.0):
    return {"e": "24hrMiniTicker", "E": 1, "s": sym, "c": str(c), "o": str(o), "h": "0", "l": "0", "v": "0", "q": str(q)}


class TestMiniParser(unittest.TestCase):
    def test_parse(self):
        r = parse_binance_mini([mini("BTCUSDT", 110, 100), mini("BTCUSDT_250328", 1, 1), mini("ETHBTC", 1, 1),
                                {"e": "other", "s": "XUSDT", "c": "1"}, "bozuk"])
        self.assertEqual(list(r), ["BTC/USDT"])
        self.assertAlmostEqual(r["BTC/USDT"]["change_pct"], 10.0)
        self.assertEqual(parse_binance_mini({"e": "24hrMiniTicker", "s": "ETHUSDT", "c": "5", "o": "0"})["ETH/USDT"]["change_pct"], None)
        self.assertEqual(parse_binance_mini(None), {})


class TestFeedWebSocket(unittest.TestCase):
    def setUp(self):
        self.venue = FakeVenue("binance", {"BTC/USDT": 100.0, "ETH/USDT": 10.0})

    def feed(self, urls, factory=None):
        f = LiveFeed("binance", client_factory=lambda v: self.venue, ws_urls=urls,
                     ws_factory=factory or (lambda u: WebSocket.connect(u, timeout=5)))
        self.addCleanup(f.stop)
        return f

    def wait(self, cond, t=5.0):
        end = time.time() + t
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def test_ws_prices_merge_and_rest_price_stops(self):
        def script(conn, srv):
            for i in range(80):
                conn.sendall(server_frame(1, json.dumps([mini("BTCUSDT", 200 + i, 100)]).encode()))
                time.sleep(0.05)
        srv = WSServer(script)
        self.addCleanup(srv.close)
        f = self.feed([srv.url()]).start()
        sid = f.subscribe(["BTC"])
        self.assertTrue(self.wait(lambda: f.ws_live()))
        self.assertTrue(self.wait(lambda: (f.price("BTC/USDT") or [0])[0] >= 210))
        self.assertEqual(f.price("ETH/USDT")[0], 10.0)                  # REST'ten gelen tam liste korunur
        n = f.calls.get("binance:ticker/price", 0)
        time.sleep(2.5)
        self.assertLessEqual(f.calls.get("binance:ticker/price", 0), n)  # yayin canliyken REST fiyat yok
        self.assertAlmostEqual(f.changes()["BTC/USDT"]["change_pct"], (f.price("BTC/USDT")[0] / 100 - 1) * 100)
        self.assertEqual(f.snapshot()["binance"]["ws"]["state"], "canli")
        f.unsubscribe(sid)
        self.assertTrue(self.wait(lambda: f.ws["state"] == "kapali"))   # abone gidince baglanti kapanir

    def test_fallback_url_and_rest_when_ws_fails(self):
        tried = []

        def factory(u):
            tried.append(u)
            raise OSError("baglanamadi")
        f = self.feed(["wss://a/x", "wss://b/x"], factory).start()
        f.subscribe([])
        self.assertTrue(self.wait(lambda: len(tried) >= 2, 8))
        self.assertEqual(tried[:2], ["wss://a/x", "wss://b/x"])         # ilk adres olmazsa ikincisi
        self.assertTrue(self.wait(lambda: f.price("BTC/USDT") is not None))  # REST yedegi calisir
        self.assertFalse(f.ws_live())
        self.assertGreaterEqual(f.snapshot()["binance"]["ws"]["errors"], 1)

    def test_silent_connection_switches_url(self):
        """Telefonda goruldu (23.12.2026): WebSocket 'baglandi · 0 mesaj' kaldi, ikinci adrese hic gecilmedi."""
        from unittest import mock
        tried = []

        class Silent:                                  # el sikismasi tamam, veri hic gelmiyor
            def settimeout(self, t):
                pass

            def recv(self):
                time.sleep(0.02)
                return None

            def close(self):
                pass

        class Talker(Silent):
            def recv(self):
                time.sleep(0.02)
                return json.dumps([mini("BTCUSDT", 321, 300)])

        def factory(u):
            tried.append(u)
            return Silent() if u == "wss://a/x" else Talker()
        with mock.patch.object(live, "WS_SILENT", 0.3):
            f = self.feed(["wss://a/x", "wss://b/x"], factory).start()
            f.subscribe([])
            self.assertTrue(self.wait(lambda: f.ws_live(), 6))
        self.assertEqual(tried[:2], ["wss://a/x", "wss://b/x"])
        self.assertGreaterEqual(f.ws["errors"], 1)     # sessizlik hata sayilir
        self.assertEqual(f.price("BTC/USDT")[0], 321.0)

    def test_no_connection_without_subscribers(self):
        tried = []
        f = self.feed(["wss://a/x"], lambda u: tried.append(u)).start()
        time.sleep(0.4)
        self.assertEqual(tried, [])
        self.assertEqual(f.ws["connects"], 0)

    def test_stale_ws_falls_back_to_rest(self):
        f = LiveFeed("binance", client_factory=lambda v: self.venue, ws_urls=["wss://a/x"], clock=lambda: self.t)
        self.t = 1000.0
        f.subscribe([])
        f._ws_merge({"BTC/USDT": {"last": 300.0, "change_pct": 1.0, "quote_volume": 1.0}})
        f.poll_once()
        self.assertEqual(f.calls.get("binance:ticker/price", 0) + f.calls.get("binance:ticker/24hr", 0), 1)  # ilk tam liste
        self.t += 3
        f.poll_once()
        self.assertEqual(f.calls.get("binance:ticker/price", 0), 0)
        self.t += live.WS_FRESH + 1                                     # yayin sustu
        f.poll_once()
        self.assertEqual(f.calls.get("binance:ticker/price", 0), 1)


if __name__ == "__main__":
    unittest.main()

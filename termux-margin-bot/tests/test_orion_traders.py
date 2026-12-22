"""ORION T2: trader orani toplayicisi (Binance / OKX / Bybit). Ag yok: yanitlar resmi belge orneklerinin bicimiyle."""

import io
import json
import unittest
import urllib.error

from orion.data import archive
from orion.data import traders as T

NOW = 1_797_900_000_000  # 2026-12
H = 3_600_000


def binance(n=3, key="longShortRatio"):
    return json.dumps([{"symbol": "BTCUSDT", key: str(1.1 + i / 10), "longAccount": "0.52", "shortAccount": "0.48",
                        "timestamp": NOW - (n - i) * H} for i in range(n)])


def okx(n=3, code="0"):
    return json.dumps({"code": code, "msg": "", "data": [[str(NOW - (i + 1) * H), str(0.9 + i / 10)] for i in range(n)]})


def bybit(n=3, code=0):
    return json.dumps({"retCode": code, "retMsg": "OK", "result": {"list": [
        {"symbol": "BTCUSDT", "buyRatio": "0.6", "sellRatio": "0.4", "timestamp": str(NOW - (i + 1) * H)} for i in range(n)]},
        "time": NOW})


class TestParse(unittest.TestCase):
    def test_three_exchanges(self):
        self.assertEqual([round(v, 2) for _, v in T.parse("binance", "top_pos_ls", binance(), NOW)], [1.1, 1.2, 1.3])
        self.assertEqual(len(T.parse("binance", "taker_ls", binance(key="buySellRatio"), NOW)), 3)
        self.assertEqual(len(T.parse("binance", "taker_ls", binance(), NOW)), 0)   # yanlis alan -> olcum yok
        self.assertEqual(len(T.parse("okx", "crowd_ls", okx(), NOW)), 3)
        self.assertAlmostEqual(T.parse("bybit", "crowd_ls", bybit(), NOW)[0][1], 1.5)  # 0.6 / 0.4

    def test_untrusted_values_dropped_not_invented(self):
        bad = json.dumps([{"longShortRatio": "nan", "timestamp": NOW}, {"longShortRatio": "-1", "timestamp": NOW},
                          {"longShortRatio": "1e9", "timestamp": NOW}, {"longShortRatio": "1.2", "timestamp": "x"},
                          {"longShortRatio": "1.2", "timestamp": NOW + 10 * 86_400_000},
                          {"longShortRatio": "1.2", "timestamp": NOW}])
        self.assertEqual(T.parse("binance", "crowd_ls", bad, NOW), [(NOW, 1.2)])
        with self.assertRaises(ValueError):
            T.parse("okx", "crowd_ls", "<html>", NOW)
        with self.assertRaises(ValueError):
            T.parse("bybit", "crowd_ls", json.dumps([1, 2]), NOW)

    def test_missing_symbol_is_unsupported(self):
        with self.assertRaises(T.Unsupported):
            T.parse("binance", "crowd_ls", json.dumps({"code": -1121, "msg": "Invalid symbol."}), NOW)
        with self.assertRaises(T.Unsupported):
            T.parse("okx", "crowd_ls", okx(code="51001"), NOW)
        with self.assertRaises(T.Unsupported):
            T.parse("bybit", "crowd_ls", bybit(code=10001), NOW)
        with self.assertRaises(ValueError):
            T.parse("okx", "crowd_ls", okx(code="50011"), NOW)   # hiz siniri vb.: gecici hata, "yok" degil

    def test_urls_are_allowlisted_and_public(self):
        for (ex, m) in T.ENDPOINTS:
            u = T.url_for(ex, m, "BTC")
            self.assertTrue(archive.allowed(u), u)
            self.assertNotIn("key", u.lower())
        self.assertIn("instId=BTC-USDT-SWAP", T.url_for("okx", "crowd_ls", "BTC"))
        self.assertIn("instId=PEPE-USDT-SWAP", T.url_for("okx", "crowd_ls", "1000PEPE"))   # telefonda "borsada yok" cikti
        self.assertIn("symbol=1000PEPEUSDT", T.url_for("bybit", "crowd_ls", "1000PEPE"))
        self.assertFalse(archive.allowed("https://www.okx.com/api/v5/trade/order"))       # emir uc noktasi asla
        self.assertFalse(archive.allowed("https://fapi.binance.com/fapi/v1/order"))


class TestFetch(unittest.TestCase):
    def http_error(self, code, body=b""):
        return urllib.error.HTTPError("https://x", code, "e", {}, io.BytesIO(body))

    def test_retry_transient_and_bad_request_body(self):
        calls, waits = [], []

        def flaky(url):
            calls.append(url)
            if len(calls) == 1:
                raise self.http_error(429)
            return b"[]"

        self.assertEqual(T.fetch_body("u", flaky, sleep=waits.append), "[]")
        self.assertEqual(waits, [2])
        body = json.dumps({"code": -1121, "msg": "Invalid symbol."}).encode()
        self.assertIn("-1121", T.fetch_body("u", lambda u: (_ for _ in ()).throw(self.http_error(400, body)), sleep=waits.append))

        def nf(url):
            raise archive.NotFound(url)

        with self.assertRaises(T.Unsupported):
            T.fetch_body("u", nf, sleep=waits.append)


class TestCollect(unittest.TestCase):
    def fake(self, url):
        if "XYZ" in url:
            if "okx" in url:
                return okx(code="51001").encode()
            if "bybit" in url:
                return bybit(code=10001).encode()
            raise urllib.error.HTTPError(url, 400, "e", {}, io.BytesIO(json.dumps({"code": -1121, "msg": "x"}).encode()))
        if "BROKEN" in url:
            raise OSError("Connection reset by peer")
        if "okx" in url:
            return okx().encode()
        if "bybit" in url:
            return bybit().encode()
        return binance(key="buySellRatio" if "taker" in url else "longShortRatio").encode()

    def test_collect_dedupe_skip_and_status(self):
        conn = archive.connect(":memory:")
        waits = []
        st = T.collect(conn, ["BTC", "XYZ", "BROKEN"], get=self.fake, now_ms=NOW, sleep=waits.append)
        self.assertEqual(st["requests"], 3 * len(T.ENDPOINTS))
        self.assertEqual(st["new"], 3 * len(T.ENDPOINTS))           # yalnizca BTC
        self.assertEqual(st["unsupported"], len(T.ENDPOINTS))
        self.assertEqual(st["errors"], len(T.ENDPOINTS))            # ag hatasi tek coini durdurur, toplamayi degil
        again = T.collect(conn, ["BTC", "XYZ"], get=self.fake, now_ms=NOW + H, sleep=waits.append)
        self.assertEqual(again["new"], 0)                           # ayni olcum ikinci kez yazilmaz
        self.assertEqual(again["skipped"], len(T.ENDPOINTS))        # borsada olmayan coin bir gun atlanir
        rows = {(r["exchange"], r["metric"]): r for r in T.status(conn, NOW + H)}
        self.assertEqual(rows[("okx", "crowd_ls")]["coins"], 1)
        self.assertEqual(rows[("okx", "crowd_ls")]["unsupported"], 1)
        txt = T.status_text(T.status(conn, NOW + 10 * H))
        self.assertIn("toplayici durmus olabilir", txt)             # eski veri canli gibi gosterilmez
        self.assertNotIn("durmus", T.status_text(T.status(conn, NOW + H)))


if __name__ == "__main__":
    unittest.main()

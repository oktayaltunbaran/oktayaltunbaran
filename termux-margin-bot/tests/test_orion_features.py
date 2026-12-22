"""ORION Faz 3: tum-coin evreni (listeden cikmislar dahil) ve davranis olculeri + bakis-ileri testi."""

import math
import unittest
from unittest import mock

from orion import TF_MS
from orion.data import archive, universe
from orion.features import behavior as B

T0 = 1_700_000_000_000 - 1_700_000_000_000 % TF_MS


def series(n, seed=1, start=T0, base=100.0):
    rows, c, x = [], base, seed
    for i in range(n):
        x = (x * 1103515245 + 12345) % 2**31
        r = (x / 2**31 - 0.5) * 0.04
        o, c = c, c * (1 + r)
        v = 1000 + (x % 997)
        rows.append((start + i * TF_MS, o, max(o, c) * 1.002, min(o, c) * 0.998, c, v, v * c, 10, v * (0.3 + (x % 400) / 1000),
                     0.0))
    return rows


class TestUniverse(unittest.TestCase):
    XML = ('<ListBucketResult><IsTruncated>{t}</IsTruncated>{m}'
           '<CommonPrefixes><Prefix>data/futures/um/monthly/klines/{a}/</Prefix></CommonPrefixes>'
           '<CommonPrefixes><Prefix>data/futures/um/monthly/klines/{b}/</Prefix></CommonPrefixes></ListBucketResult>')

    def test_listing_paginates_and_filters(self):
        pages = [self.XML.format(t="true", m="<NextMarker>x</NextMarker>", a="BTCUSDT", b="BTCUSDT_250328"),
                 self.XML.format(t="false", m="", a="FTTUSDT", b="ETHUSDC")]
        got = universe.list_pairs(lambda url: pages.pop(0))
        self.assertEqual(got, ["BTCUSDT", "FTTUSDT"])  # vadeli (_) ve USDC haric, listeden cikan FTT dahil

    def test_classify_exchange_info_then_list(self):
        info = universe.parse_info('{"symbols":[{"symbol":"BTCUSDT","underlyingType":"COIN","status":"TRADING"},'
                                   '{"symbol":"XYZUSDT","underlyingType":"EQUITY","status":"TRADING"}]}')
        rows = {r[0]: r for r in universe.classify(["BTCUSDT", "XYZUSDT", "TSLAUSDT", "FTTUSDT"], info)}
        self.assertEqual(rows["BTC"][2:4], ("COIN", "exchangeInfo:COIN"))
        self.assertEqual(rows["XYZ"][2], "NONCRYPTO")          # Binance sinifi oncelikli
        self.assertEqual(rows["TSLA"][2:4], ("NONCRYPTO", "liste"))
        self.assertEqual(rows["FTT"][2:4], ("COIN", "varsayilan"))
        self.assertEqual(universe.parse_info('{"code":0,"msg":"restricted location"}'), {})  # 451 govdesi

    def test_refresh_survives_blocked_exchange_info(self):
        conn = archive.connect(":memory:")
        xml = self.XML.format(t="false", m="", a="BTCUSDT", b="AAPLUSDT")

        def get(url):
            if "exchangeInfo" in url:
                raise OSError("451")
            return xml

        st = universe.refresh(conn, get)
        self.assertEqual((st["coin"], st["noncrypto"], st["exchange_info"]), (1, 1, False))
        self.assertEqual(universe.coins(conn), ["BTC"])

    def test_available_months_and_plan_for_delisted(self):
        xml = ("<ListBucketResult><IsTruncated>false</IsTruncated>"
               "<Contents><Key>data/futures/um/monthly/klines/FTTUSDT/2h/FTTUSDT-2h-2022-10.zip</Key></Contents>"
               "<Contents><Key>data/futures/um/monthly/klines/FTTUSDT/2h/FTTUSDT-2h-2022-10.zip.CHECKSUM</Key></Contents>"
               "<Contents><Key>data/futures/um/monthly/klines/FTTUSDT/2h/FTTUSDT-2h-2022-11.zip</Key></Contents>"
               "</ListBucketResult>")
        months = universe.available_months(lambda u: xml, "FTTUSDT", "klines")
        self.assertEqual(months, {"2022-10", "2022-11"})
        import datetime as dt
        p = archive.plan("FTT", "2021-01", dt.date(2026, 12, 21), ("klines", "funding"),
                         listed={"klines": months, "funding": set()})
        self.assertEqual(len(p), 2)  # yalnizca var olan aylar; olu sozlesme icin gunluk dosya yok

    def test_allowed_urls(self):
        ok = ["https://data.binance.vision/data/futures/um/x.zip",
              "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision?prefix=a",
              "https://fapi.binance.com/fapi/v1/exchangeInfo"]
        bad = ["https://fapi.binance.com/fapi/v1/order", "https://s3-ap-northeast-1.amazonaws.com/other-bucket",
               "https://data.binance.vision:8443/data/x", "https://user@data.binance.vision/data/x",
               "http://data.binance.vision/data/x"]
        self.assertTrue(all(archive.allowed(u) for u in ok))
        self.assertFalse(any(archive.allowed(u) for u in bad))


class TestNetworkRobustness(unittest.TestCase):
    """Telefonda gorulen hata: arsiv listesi alinirken 'Connection reset by peer' tum calismayi durdurdu."""

    def test_http_text_retries_transient_errors(self):
        calls, waits = [], []

        def flaky(url, timeout=60):
            calls.append(url)
            if len(calls) < 3:
                raise OSError("[Errno 104] Connection reset by peer")
            return b"ok"

        with mock.patch.object(archive, "http_get", flaky):
            self.assertEqual(archive.http_text("https://data.binance.vision/data/x", sleep=waits.append), "ok")
        self.assertEqual(waits, [2, 4])

    def test_http_text_gives_up_and_404_not_retried(self):
        waits = []

        def down(url, timeout=60):
            raise OSError("reset")

        with mock.patch.object(archive, "http_get", down):
            with self.assertRaises(OSError):
                archive.http_text("https://data.binance.vision/data/x", retries=2, sleep=waits.append)
        self.assertEqual(len(waits), 2)

        def nf(url, timeout=60):
            raise archive.NotFound(url)

        with mock.patch.object(archive, "http_get", nf):
            with self.assertRaises(archive.NotFound):
                archive.http_text("https://data.binance.vision/data/x", sleep=waits.append)
        self.assertEqual(len(waits), 2)

    def test_listing_failure_does_not_stop_run_and_cache_is_reused(self):
        conn = archive.connect(":memory:")
        ok_xml = ("<ListBucketResult><IsTruncated>false</IsTruncated><Contents><Key>"
                  "data/futures/um/monthly/klines/BTCUSDT/2h/BTCUSDT-2h-2024-01.zip</Key></Contents></ListBucketResult>")
        calls = []

        def get(url):
            calls.append(url)
            if "ETHUSDT" in url:
                raise OSError("Connection reset by peer")
            return ok_xml

        got = universe.listings(conn, ["BTC", "ETH"], get, workers=2, now_ms=1_000)
        self.assertEqual(got["BTC"]["klines"], {"2024-01"})
        self.assertIsNone(got["ETH"])                 # listesiz indirilecek, calisma durmaz
        n = len(calls)
        again = universe.listings(conn, ["BTC", "ETH"], get, workers=2, now_ms=2_000)
        self.assertEqual(again["BTC"]["klines"], {"2024-01"})
        self.assertFalse(any("BTCUSDT" in u for u in calls[n:]))  # BTC listesi onbellekten
        stale = universe.listings(conn, ["BTC"], get, now_ms=1_000 + 2 * 86_400_000)
        self.assertTrue(any("BTCUSDT" in u for u in calls[n:]))   # 24 saatten eskiyse yenilenir
        self.assertEqual(stale["BTC"]["klines"], {"2024-01"})


class TestFeatures(unittest.TestCase):
    def test_values(self):
        rows = series(800)
        rows[700] = rows[700][:5] + (rows[700][5], rows[700][6], 10, rows[700][5] * 2, 0.0)  # taker > hacim
        fund = [(T0 + i * 8 * 3_600_000, 0.0001 * ((i % 7) - 3)) for i in range(270)]
        out = B.compute(rows, series(800, seed=9), fund, {r[0]: 1000.0 + i for i, r in enumerate(rows)})
        d = out[600]
        self.assertAlmostEqual(d["taker_share"], rows[600][8] / rows[600][5])
        self.assertIsNone(out[700]["taker_share"])                 # gecersiz -> None, doldurulmaz
        import statistics
        self.assertAlmostEqual(d["rel_volume"], rows[600][5] / statistics.median(r[5] for r in rows[550:600]))
        self.assertAlmostEqual(d["quote_vol_30d"], sum(r[6] for r in rows[241:601]) / 30)
        self.assertIn(d["st_dir"], (1, -1))
        self.assertIn(d["btc_st_dir"], (1, -1))
        c = [r[4] for r in rows]
        self.assertAlmostEqual(d["efficiency"], abs(c[600] - c[580]) / sum(abs(c[j] - c[j - 1]) for j in range(581, 601)))
        self.assertTrue(0 <= d["rv_pct"] <= 100 and 0 <= d["bbw_pct"] <= 100)
        self.assertAlmostEqual(d["oi_chg_24h"], ((1000 + 600) / (1000 + 588) - 1) * 100)
        # funding: kapanisa kadar yayinlanmis son oran
        close = rows[600][0] + TF_MS
        last = max(f for f in fund if f[0] <= close - 1)
        self.assertAlmostEqual(d["funding"], last[1] * 100)
        self.assertIsNone(out[10]["rel_volume"])
        self.assertIsNone(out[0]["quote_vol_30d"])

    def test_funding_stale_is_none(self):
        rows = series(100)
        out = B.compute(rows, None, [(T0 - 10 * 86_400_000, 0.001)])
        self.assertIsNone(out[50]["funding"])  # 24 saatten eski funding kullanilmaz

    def test_pct_rank_uses_only_prior(self):
        r = B._pct_rank_prior([float(i) for i in range(10)], 4)
        self.assertEqual(r[5], 100.0)        # onceki 4 degerin hepsinden buyuk
        r2 = B._pct_rank_prior([5.0, 4.0, 3.0, 2.0, 1.0], 4)
        self.assertEqual(r2[4], 0.0)

    def test_no_lookahead(self):
        rows = series(900)
        fund = [(T0 + i * 8 * 3_600_000, 0.0001 * math.sin(i)) for i in range(300)]
        oi = {r[0]: 500.0 + (i % 13) for i, r in enumerate(rows)}
        self.assertEqual(B.lookahead_check(rows, series(900, seed=5), fund, oi), [])

    def test_checker_catches_leak(self):
        real = B.compute

        def leaky(rows, *a, **k):
            out = real(rows, *a, **k)
            for i in range(len(out) - 1):
                out[i]["rel_volume"] = rows[i + 1][5]  # bir sonraki mumun hacmine bakiyor
            return out

        with mock.patch.object(B, "compute", leaky):
            errs = B.lookahead_check(series(400))
        self.assertTrue(errs and "rel_volume" in errs[0])


if __name__ == "__main__":
    unittest.main()

"""ORION Faz 2: arsiv indirici, veri kalitesi raporu, deney kaydi (ag gerektirmez)."""

import datetime as dt
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from orion import TF_MS
from orion.data import archive, quality
from orion.lab.registry import Registry, RegistryError

T0 = 1_735_689_600_000  # 2025-01-01 00:00 UTC


def zbytes(text, name="x.csv"):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name, text)
    return b.getvalue()


def kline(t, c=100.0, v=10.0, tb=5.0, h=None, lo=None):
    h = c + 1 if h is None else h
    lo = c - 1 if lo is None else lo
    return f"{t},{c},{h},{lo},{c},{v},{t + TF_MS - 1},{v * c},42,{tb},{tb * c},0"


HDR = "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore"


class TestParse(unittest.TestCase):
    def test_klines_header_dups_unsorted_bad(self):
        lines = [HDR, kline(T0), kline(T0 + 2 * TF_MS), kline(T0 + TF_MS), kline(T0 + TF_MS), "1,x,y"]
        rows, q = archive.parse_klines(lines)
        self.assertEqual(len(rows), 4)
        self.assertEqual(q, {"dups": 1, "unsorted": 1, "bad": 1})
        self.assertEqual(rows[0][8], 5.0)  # taker alim hacmi korunur

    def test_klines_microseconds(self):
        rows, _ = archive.parse_klines([kline(T0 * 1000)])
        self.assertEqual(rows[0][0], T0)

    def test_funding(self):
        rows, q = archive.parse_funding(["calc_time,funding_interval_hours,last_funding_rate",
                                         f"{T0},8,0.0001", f"{T0 + 28_800_003},8,-0.0002"])
        self.assertEqual(rows, [(T0, 0.0001, 8), (T0 + 28_800_003, -0.0002, 8)])
        self.assertEqual(q["dups"], 0)

    def test_metrics_bucketed_last_value_known_at_close(self):
        hdr = "create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio," \
              "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio"
        ln = lambda hhmm, oi, tk: f"2025-01-01 {hhmm}:00,BTCUSDT,{oi},{oi * 10},1,1.5,2.0,{tk}"
        # Binance dosyasindaki gibi SIRASIZ: kovanin son olcumu (01:55) secilmeli, 02:00 sonraki kovada
        rows, q = archive.parse_metrics([hdr, ln("01:55", 3, 1.0), ln("00:00", 1, 0.5), ln("02:00", 9, 2.0),
                                         ln("00:05", 2, 1.5), ln("00:05", 2, 1.5)])
        self.assertEqual(q, {"dups": 1, "unsorted": 2, "bad": 0})
        self.assertEqual([r[0] for r in rows], [T0, T0 + TF_MS])
        self.assertEqual(rows[0][1], 3.0)              # OI = kovadaki son olcum
        self.assertAlmostEqual(rows[0][5], 1.0)        # taker oran ortalamasi (tekrar sayilmaz)
        self.assertEqual(rows[0][6], 3)                # 3 tekil olcum

    def test_unzip_guards(self):
        self.assertEqual(archive.unzip_lines(zbytes("a\nb")), ["a", "b"])
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("a.csv", "1")
            z.writestr("b.csv", "2")
        with self.assertRaises(ValueError):
            archive.unzip_lines(b.getvalue())

    def test_only_allowed_host(self):
        for u in ("http://data.binance.vision/x.zip", "https://evil.example/x.zip",
                  "https://data.binance.vision.evil.example/x.zip"):
            with self.assertRaises(ValueError):
                archive.http_get(u)


class TestPlanFetch(unittest.TestCase):
    def test_plan_months_then_days(self):
        p = archive.plan("BTC", "2026-10", dt.date(2026, 12, 3), kinds=("klines", "funding"))
        urls = [u for _, u in p]
        self.assertTrue(urls[0].endswith("BTCUSDT-2h-2026-10.zip"))
        self.assertTrue(any(u.endswith("BTCUSDT-2h-2026-11.zip") for u in urls))
        self.assertTrue(any(u.endswith("BTCUSDT-2h-2026-12-02.zip") for u in urls))
        self.assertFalse(any(u.endswith("2026-12-03.zip") for u in urls))  # bugun tamamlanmadi
        self.assertEqual(sum("fundingRate" in u for u in urls), 2)
        m = archive.plan("BTC", "2026-10", dt.date(2026, 12, 3), kinds=("metrics",), metrics_since="2026-12-01")
        self.assertEqual(len(m), 2)

    def test_fetch_resume_missing_and_errors(self):
        conn = archive.connect(Path(tempfile.mkdtemp()) / "o.sqlite3")
        calls = []

        def getter(url):
            calls.append(url)
            if "2026-11.zip" in url and "klines" in url:
                return zbytes("\n".join([HDR, kline(T0), kline(T0 + TF_MS)]))
            if "fundingRate" in url:
                raise archive.NotFound(url)
            raise OSError("baglanti koptu")

        today = dt.date(2026, 12, 2)
        st = archive.fetch(conn, ["BTC"], since="2026-11", today=today, getter=getter, workers=2,
                           sleep=lambda s: None)
        self.assertEqual((st["ok"], st["missing"], st["error"]), (1, 1, 1))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM klines").fetchone()[0], 2)
        calls.clear()
        archive.fetch(conn, ["BTC"], since="2026-11", today=today, getter=getter, retries=0)
        # ok atlanir; hata ve YAKIN tarihli "yok" yeniden denenir
        self.assertEqual(sorted(c.rsplit("/", 1)[1] for c in calls),
                         ["BTCUSDT-2h-2026-12-01.zip", "BTCUSDT-fundingRate-2026-11.zip"])
        calls.clear()
        archive.fetch(conn, ["BTC"], since="2026-11", today=dt.date(2027, 3, 2), getter=getter, retries=0)
        self.assertNotIn("BTCUSDT-fundingRate-2026-11.zip", [c.rsplit("/", 1)[1] for c in calls])


class TestRepair(unittest.TestCase):
    def test_gap_filled_from_daily_file(self):
        conn = archive.connect(Path(tempfile.mkdtemp()) / "o.sqlite3")
        day = 86_400_000
        rows, _ = archive.parse_klines([kline(T0 + i * TF_MS) for i in range(36) if not 12 <= i < 24])
        archive.store(conn, "klines", "BTC", rows)
        asked = []

        def getter(url):
            asked.append(url.rsplit("/", 1)[1])
            return zbytes("\n".join(kline(T0 + day + i * TF_MS) for i in range(12)))

        self.assertEqual(archive.repair_gaps(conn, ["BTC"], getter), 12)
        self.assertEqual(asked, ["BTCUSDT-2h-2025-01-02.zip"])
        self.assertEqual(quality.report(conn, now_ms=T0 + 37 * TF_MS)["symbols"][0]["klines"]["missing"], 0)
        archive.repair_gaps(conn, ["BTC"], getter)  # bosluk yok: tekrar indirme yok
        self.assertEqual(len(asked), 1)

    def test_gap_stays_when_daily_missing(self):
        conn = archive.connect(Path(tempfile.mkdtemp()) / "o.sqlite3")
        rows, _ = archive.parse_klines([kline(T0), kline(T0 + 3 * TF_MS)])
        archive.store(conn, "klines", "BTC", rows)

        def nf(url):
            raise archive.NotFound(url)

        self.assertEqual(archive.repair_gaps(conn, ["BTC"], nf), 0)
        self.assertEqual(quality.report(conn, now_ms=T0)["symbols"][0]["klines"]["missing"], 2)


class TestRetry(unittest.TestCase):
    def test_transient_error_retried_bad_zip_not(self):
        conn = archive.connect(Path(tempfile.mkdtemp()) / "o.sqlite3")
        n = {"k": 0, "z": 0}
        waits = []

        def getter(url):
            if "klines" in url:
                n["k"] += 1
                if n["k"] < 3:
                    raise OSError("Connection reset by peer")
                return zbytes("\n".join([HDR, kline(T0)]))
            n["z"] += 1
            return b"bu zip degil"

        st = archive.fetch(conn, ["BTC"], since="2026-11", today=dt.date(2026, 12, 1), getter=getter,
                           sleep=waits.append)
        self.assertEqual((st["ok"], st["error"]), (1, 1))
        self.assertEqual(waits, [1, 2])   # iki gecici hata, artan bekleme
        self.assertEqual(n["z"], 1)       # bozuk dosya yeniden indirilmez


class TestQuality(unittest.TestCase):
    def db(self, klines, symbol="BTC"):
        conn = archive.connect(Path(tempfile.mkdtemp()) / "o.sqlite3")
        rows, _ = archive.parse_klines(klines)
        archive.store(conn, "klines", symbol, rows)
        return conn

    def test_clean(self):
        conn = self.db([kline(T0 + i * TF_MS, c=100 + (i % 5) * 0.1) for i in range(100)])
        rep = quality.report(conn, now_ms=T0 + 101 * TF_MS)
        r = rep["symbols"][0]
        self.assertEqual(r["status"], "TEMIZ", r)
        self.assertEqual(r["klines"]["missing"], 0)

    def test_gap_spike_invalid_stale(self):
        ks = [kline(T0 + i * TF_MS, c=100 + (i % 5) * 0.1) for i in range(100) if i not in (40, 41, 42)]
        ks[50] = kline(T0 + 53 * TF_MS, c=200)                 # sicrama
        ks[60] = kline(T0 + 63 * TF_MS, c=100, h=99, lo=98)    # high < close: gecersiz
        conn = self.db(ks)
        r = quality.report(conn, now_ms=T0 + 200 * TF_MS)["symbols"][0]
        k = r["klines"]
        self.assertEqual(k["missing"], 3)
        self.assertEqual(k["gaps"][0][2], 3)
        self.assertGreaterEqual(k["spikes"], 1)
        self.assertEqual(k["invalid_ohlc"], 1)
        self.assertTrue(k["stale"])
        self.assertEqual(r["status"], "SORUNLU")
        self.assertIn("gecersiz OHLC 1", quality.report_text(quality.report(conn, now_ms=T0)))

    def test_taker_greater_than_volume_is_problem(self):
        conn = self.db([kline(T0 + i * TF_MS, v=10, tb=11 if i == 5 else 5) for i in range(40)])
        rep = quality.report(conn, now_ms=T0 + 41 * TF_MS)
        self.assertEqual(rep["symbols"][0]["status"], "SORUNLU")
        self.assertIn("taker > hacim 1 mum", quality.report_text(rep))

    def test_missing_symbol(self):
        conn = self.db([])
        self.assertEqual(quality.report(conn, ["XYZ"])["symbols"][0]["status"], "VERI YOK")


CHECKS_OK = {c: {"status": "gecti", "detail": "test"} for c in ("veri", "sizinti", "rejim", "maliyet", "orneklem", "taban")}


class TestRegistry(unittest.TestCase):
    F = dict(title="t", hypothesis="h", null="n", metric="m", baseline="b", data="d", split="s", success="c")

    def reg(self):
        return Registry(Path(tempfile.mkdtemp()) / "r.jsonl")

    def test_lifecycle_append_only(self):
        r = self.reg()
        r.create("E001", **self.F)
        with self.assertRaises(RegistryError):
            r.create("E001", **self.F)                  # uzerine yazma yok
        with self.assertRaises(RegistryError):
            r.set_status("E001", "accepted", "x")       # planned -> accepted atlanamaz
        r.set_status("E001", "running")
        with self.assertRaises(RegistryError):
            r.add_result("E001", {"split": "validation", "avg_r": -0.01})  # kontrol listesi yok
        r.add_result("E001", {"split": "validation", "avg_r": -0.01, "checks": CHECKS_OK})
        with self.assertRaises(RegistryError):
            r.set_status("E001", "rejected")            # gerekcesiz sonuc yok
        r.set_status("E001", "rejected", "guven araligi 0'i iceriyor")
        with self.assertRaises(RegistryError):
            r.add_result("E001", {"split": "validation", "checks": CHECKS_OK})  # kapanan deneye sonuc yok
        with self.assertRaises(RegistryError):
            r.set_status("E001", "running")
        e = r.get("E001")
        self.assertEqual((e["status"], len(e["results"])), ("FAILED", 1))   # eski ad yeni modele eslenir
        self.assertFalse(hasattr(r, "delete"))
        self.assertEqual(len(r.path.read_text().splitlines()), 4)  # her olay ayri satir

    def test_required_fields_and_parent(self):
        r = self.reg()
        with self.assertRaises(RegistryError):
            r.create("E002", **{**self.F, "success": " "})
        with self.assertRaises(RegistryError):
            r.create("E002", parent="E999", **self.F)

    def test_holdout_once(self):
        r = self.reg()
        r.create("E003", **self.F)
        r.set_status("E003", "running")
        with self.assertRaises(RegistryError):
            r.add_result("E003", {"split": "holdout"})
        r.open_holdout("E003", "son aday")
        r.add_result("E003", {"split": "holdout", "avg_r": 0.02, "checks": CHECKS_OK})
        with self.assertRaises(RegistryError):
            r.open_holdout("E003", "ikinci kez")

    def test_repo_registry_valid(self):
        from orion.__main__ import REGISTRY
        exps = Registry(REGISTRY).experiments()
        self.assertIn("E000", exps)
        self.assertGreaterEqual(len(exps), 10)
        for e in exps.values():
            for k in ("hypothesis", "null", "success"):
                self.assertTrue(e[k].strip(), (e["id"], k))
        self.assertTrue(all(json.loads(x) for x in REGISTRY.read_text().splitlines()))


if __name__ == "__main__":
    unittest.main()

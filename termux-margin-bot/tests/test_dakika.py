"""M1 1 dk donus teyidi sayimi (docs/orion/DAKIKA_PROMPT.md, orion/lab/dakika.py)."""
import io
import sqlite3
import unittest
import zipfile

from orion.lab import dakika as D

M = 60_000


def b(t, o, c, h=None, lw=None):
    return (t * M, o, h if h is not None else max(o, c) + 0.01, lw if lw is not None else min(o, c) - 0.01, c)


def flat(n, px=100.0, start=0):
    return [b(start + i, px, px) for i in range(n)]


class TestFindEntry(unittest.TestCase):
    def test_long_engulfing(self):
        bs = flat(3) + [b(3, 100, 99.5), b(4, 99.4, 100.2)] + flat(60, start=5)
        self.assertEqual(D.find_entry("long", bs, 95.0), (100.2, 4))

    def test_not_engulfing_is_ignored(self):
        bs = flat(3) + [b(3, 100, 99.5), b(4, 99.5, 99.9)] + flat(10, start=5)
        self.assertIsNone(D.find_entry("long", bs, 95.0))

    def test_short_mirror(self):
        bs = flat(2) + [b(2, 100, 100.5), b(3, 100.6, 99.8)]
        self.assertEqual(D.find_entry("short", bs, 105.0), (99.8, 3))

    def test_strict_needs_double_body(self):
        bs = [b(0, 100, 99.5), b(1, 99.5, 100.2)]                 # govde 0,7 < 2 x 0,5
        self.assertIsNone(D.find_entry("long", bs, 95.0, strict=True))
        bs = [b(0, 100, 99.5), b(1, 99.5, 101.1)]
        self.assertEqual(D.find_entry("long", bs, 95.0, strict=True), (101.1, 1))

    def test_stop_touch_before_entry_cancels(self):
        bs = [b(0, 100, 99, lw=94.0), b(1, 99, 100.5)]
        self.assertEqual(D.find_entry("long", bs, 95.0), ("iptal", 0))


class TestEvaluate(unittest.TestCase):
    def ev(self):
        return {"side": "long", "stop": 95.0, "exit": 110.0, "base": D.G.r_of("long", 100.0, 110.0, 95.0, 0.0),
                "entry": 100.0}

    def test_ways(self):
        bs = flat(3) + [b(3, 100, 99.0), b(4, 99.0, 100.5)] + flat(55, start=5)   # 1. dk dusus, yutan (govde 1,5)
        r = D.evaluate(self.ev(), bs, 0.0, 0.0)
        self.assertAlmostEqual(r["m1"], D.G.r_of("long", 100.5, 110, 95, 0))
        self.assertEqual(r["m1_min"], 5)
        self.assertEqual(r["m3"], 0.0)                              # govde 1,5 < 2 x 1,0 -> islem yok
        self.assertAlmostEqual(r["m2"], r["m1"])

    def test_no_pattern_m2_enters_at_60(self):
        bs = flat(60)
        r = D.evaluate(self.ev(), bs, 0.0, 0.0)
        self.assertEqual(r["m1"], 0.0)
        self.assertAlmostEqual(r["m2"], D.G.r_of("long", 100.0, 110, 95, 0))
        self.assertEqual(r["m2_min"], 60)

    def test_missing_data_is_none(self):
        self.assertIsNone(D.evaluate(self.ev(), flat(10), 0.0, 0.0)["m1"])

    def test_summary(self):
        rows = [{"bar_ts": 0, "side": "long", "entry": 100, "base": 2.0, "m1": 0.0, "m1_fill": None,
                 "m2": 1.8, "m2_fill": 101, "m2_min": 60, "m3": 0.0, "m3_fill": None}]
        s = D.summarize(rows)
        self.assertEqual(s["m1"]["top_missed"], 1)
        self.assertEqual(s["m2"]["filled"], 1)
        self.assertIn("M2 yutan+", D.text(s))


class TestFetch(unittest.TestCase):
    def test_fetch_caches_and_marks_missing(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("x.csv", "open_time,o,h,l,c,v,ct,qv,n,tb,tq,ig\n"
                                "60000,1,2,0.5,1.5,10,119999,15,3,5,7,0\n")
        calls = []

        def get(url):
            calls.append(url)
            if "2024-01-02" in url:
                raise D.A.NotFound(url)
            return buf.getvalue()
        c = sqlite3.connect(":memory:")
        D.fetch(c, [("BTC", "2024-01-01"), ("BTC", "2024-01-02")], get, workers=1)
        D.fetch(c, [("BTC", "2024-01-01")], get, workers=1)        # onbellekte: tekrar indirmez
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0].endswith("/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2024-01-01.zip"))
        self.assertEqual(D.bars(c, "BTC", 0), [(60000, 1.0, 2.0, 0.5, 1.5)])
        self.assertEqual(dict(c.execute("SELECT day, ok FROM k1m_days")), {"2024-01-01": 1, "2024-01-02": 0})

    def test_days_span_midnight(self):
        t = 1704153600000 - 30 * M                                  # 01.01.2024 23:30 UTC
        self.assertEqual(D._days(t, 60), ["2024-01-01", "2024-01-02"])


if __name__ == "__main__":
    unittest.main()

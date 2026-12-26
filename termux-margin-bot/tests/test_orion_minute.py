"""S1: genisletilmis 1 dk onbellegi (orion/data/minute.py). Ag yok: sahte getter."""

import io
import sqlite3
import unittest
import urllib.error
import zipfile

from orion.data import archive as A
from orion.data import minute as M

DAY = "2023-05-04"
T0 = 1683158400000   # 2023-05-04 00:00 UTC


def zbytes(rows):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x.csv", "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,"
                            "taker_buy_quote_volume,ignore\n" + "\n".join(rows))
    return buf.getvalue()


def day_rows(t0=T0, n=1440):
    return [f"{t0 + i * 60000},{100 + i},{101 + i},{99 + i},{100.5 + i},{10 + i},{t0 + i * 60000 + 59999},"
            f"{1000 + i},{5},{4 + i},{400 + i},0" for i in range(n)]


class Getter:
    def __init__(self, fail_first=0, missing=(), always_fail=()):
        self.calls, self.fail_first, self.missing, self.always_fail = [], fail_first, set(missing), set(always_fail)

    def __call__(self, url):
        self.calls.append(url)
        if any(m in url for m in self.missing):
            raise A.NotFound(url)
        if any(m in url for m in self.always_fail):
            raise urllib.error.URLError("reset")
        if self.fail_first > 0:
            self.fail_first -= 1
            raise ConnectionResetError("reset")
        return zbytes(day_rows())


def mem():
    return sqlite3.connect(":memory:", check_same_thread=False)


class TestMinute(unittest.TestCase):
    def test_url_same_as_dakika(self):
        from orion.lab import dakika
        self.assertEqual(M.day_url("ETH", DAY), dakika.day_url("ETH", DAY))

    def test_fetch_stores_extended_columns_and_skips_rerun(self):
        c, g = mem(), Getter()
        cnt = M.fetch(c, [("ETH", DAY)], g, workers=2)
        self.assertEqual((cnt["ok"], cnt["missing"], cnt["error"]), (1, 0, 0))
        row = c.execute("SELECT * FROM k1mx WHERE symbol='ETH' ORDER BY open_time LIMIT 1").fetchone()
        self.assertEqual(row, ("ETH", T0, 100.0, 101.0, 99.0, 100.5, 10.0, 1000.0, 5, 4.0, 400.0))
        self.assertEqual(c.execute("SELECT COUNT(*) FROM k1mx").fetchone()[0], 1440)
        M.fetch(c, [("ETH", DAY)], g, workers=2)
        self.assertEqual(len(g.calls), 1)          # tekrar kosuda indirilmez

    def test_404_marked_missing(self):
        c = mem()
        cnt = M.fetch(c, [("XYZ", DAY)], Getter(missing=("XYZ",)))
        self.assertEqual(cnt["missing"], 1)
        self.assertEqual(c.execute("SELECT ok FROM k1mx_days WHERE symbol='XYZ'").fetchone(), (0,))

    def test_retry_then_success(self):
        c, waits = mem(), []
        g = Getter(fail_first=2)
        cnt = M.fetch(c, [("ETH", DAY)], g, workers=1, sleep=waits.append)
        self.assertEqual(cnt["ok"], 1)
        self.assertEqual(waits, [2, 4])
        self.assertEqual(len(g.calls), 3)

    def test_persistent_failure_not_written_retried_later(self):
        c, waits = mem(), []
        g = Getter(always_fail=("ETH",))
        cnt = M.fetch(c, [("ETH", DAY)], g, workers=1, sleep=waits.append)
        self.assertEqual((cnt["error"], len(g.calls), waits), (1, 4, [2, 4, 8]))
        self.assertIsNone(c.execute("SELECT ok FROM k1mx_days WHERE symbol='ETH'").fetchone())
        cnt = M.fetch(c, [("ETH", DAY)], Getter(), workers=1)   # sonraki kosu tekrar dener
        self.assertEqual(cnt["ok"], 1)

    def test_holdout_rejected(self):
        with self.assertRaises(ValueError):
            M.fetch(mem(), [("ETH", "2026-01-01")], Getter())
        g = Getter()
        with self.assertRaises(ValueError):
            M.fetch(mem(), [("ETH", DAY), ("BTC", "2026-03-02")], g)
        self.assertEqual(g.calls, [])               # hicbir sey indirilmeden reddedilir

    def test_bars_range(self):
        c = mem()
        M.fetch(c, [("ETH", DAY)], Getter())
        bs = M.bars(c, "ETH", T0 + 60 * 60000, 120)
        self.assertEqual(len(bs), 120)
        self.assertEqual(bs[0][0], T0 + 60 * 60000)
        self.assertEqual(bs[-1][0], T0 + 179 * 60000)
        self.assertEqual(bs[0], (T0 + 3600000, 160.0, 161.0, 159.0, 160.5, 70.0, 64.0))

    def test_needs_adds_btc_same_day(self):
        evs = [{"symbol": "ETH", "bar_ts": T0 + 7200000}, {"symbol": "SOL", "bar_ts": T0}, {"symbol": "ETH", "bar_ts": T0}]
        self.assertEqual(M.needs(evs), [("BTC", DAY), ("ETH", DAY), ("SOL", DAY)])

    def test_counts(self):
        c = mem()
        M.fetch(c, [("BTC", DAY), ("XYZ", DAY)], Getter(missing=("XYZ",)))
        self.assertEqual(M.counts(c), {"days_ok": 1, "days_missing": 1, "rows": 1440, "btc_days": 1})


if __name__ == "__main__":
    unittest.main()

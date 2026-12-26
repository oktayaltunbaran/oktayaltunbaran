"""F4 / E045: gunluk trend olcusu (bakis-ileri yok) ve iki asamali kapinin kayit bicimi."""

import random
import unittest

from orion.features import daily as DD
from orion.lab import evaluate as E
from orion.lab import f4
from orion.lab import walkforward as W

H2 = DD.BAR_MS
DAY = DD.DAY_MS


def bars(n_days: int, start: int = W.TRAIN[0], seed: int = 1):
    rnd = random.Random(seed)
    px, out = 100.0, []
    for i in range(n_days * 12):
        o = px
        px = max(1.0, px * (1 + rnd.uniform(-0.02, 0.021)))
        out.append((start + i * H2, o, max(o, px) * 1.003, min(o, px) * 0.997, px))
    return out


class TestDailyCandles(unittest.TestCase):
    def test_incomplete_day_dropped(self):
        rows = bars(3)
        del rows[15]   # ikinci gunden bir mum eksik
        dc = DD.daily_candles(rows)
        self.assertEqual([c[0] for c in dc], [W.TRAIN[0], W.TRAIN[0] + 2 * DAY])

    def test_ohlc(self):
        rows = bars(1)
        (d, o, h, l, c), = DD.daily_candles(rows)
        self.assertEqual((o, c), (rows[0][1], rows[-1][4]))
        self.assertEqual(h, max(r[2] for r in rows))
        self.assertEqual(l, min(r[3] for r in rows))


class TestTiming(unittest.TestCase):
    def test_day_known_only_after_its_close(self):
        rows = bars(40)
        dt = DD.DailyTrend(rows)
        day = W.TRAIN[0] + 30 * DAY
        last_bar_of_day = day + 11 * H2          # kapanisi = gunun bitisi
        before = dt.at(last_bar_of_day - H2)     # o gun henuz bitmedi -> onceki gunun yonu
        self.assertEqual(before, dt.dirs[29])
        self.assertEqual(dt.at(last_bar_of_day), dt.dirs[30])

    def test_no_history(self):
        self.assertIsNone(DD.DailyTrend(bars(40)).at(W.TRAIN[0]))

    def test_lookahead_clean(self):
        rows = bars(200, seed=7)
        self.assertEqual(DD.lookahead_check(rows, [r[0] for r in rows]), [])

    def test_lookahead_detects_leak(self):
        class Leaky(DD.DailyTrend):
            def at(self, bar_ts):   # gunun bitmesini beklemeden bugunun yonunu kullanir
                import bisect
                i = bisect.bisect_right(self.ends, bar_ts + DAY) - 1
                return self.dirs[i] if i >= 0 else None
        old = DD.DailyTrend
        DD.DailyTrend = Leaky
        try:
            rows = bars(200, seed=7)
            self.assertNotEqual(DD.lookahead_check(rows, [r[0] for r in rows]), [])
        finally:
            DD.DailyTrend = old


class TestRule(unittest.TestCase):
    def test_aligned(self):
        self.assertTrue(DD.aligned(1, "long"))
        self.assertFalse(DD.aligned(1, "short"))
        self.assertTrue(DD.aligned(-1, "short"))
        self.assertIsNone(DD.aligned(None, "long"))
        self.assertIsNone(f4.keep({"side": "long"}))

    def test_feature_known_to_evaluator(self):
        recs = [{"symbol": "X", "bar_ts": W.TRAIN[0] + i * H2, "side": "long", "st_r": 0.1 * ((i % 3) - 1),
                 "st_fee": 0.01, "dd": 1 if i % 2 else -1} for i in range(200)]
        res = E.evaluate_filter(recs, f4.keep, scheme="st", features=["daily_st"], bad_coins=[], leak_errors=[])
        self.assertEqual(res["checks"]["sizinti"]["status"], E.PASS)
        self.assertNotIn("dogrulama", res["splits"])   # asama 1: dogrulama hesaplanmaz
        res["checks"]["taban"] = E._c(False, "asama 1")
        E.validate_checks(res["checks"])                  # kayda yazilabilir


if __name__ == "__main__":
    unittest.main()

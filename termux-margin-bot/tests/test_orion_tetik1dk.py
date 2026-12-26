"""T1 (TETIK1DK_PROMPT): 1 dk kapanis teyidiyle piyasa girisi — yol D'nin her dali."""

import unittest

from orion.lab import tetik as G
from orion.lab import tetik1dk as T

SLIP, FEE = 0.0005, 0.0006


def bar(o, h, l, c):
    return (0, o, h, l, c)


def flat(px, n):
    return [bar(px, px, px, px) for _ in range(n)]


def ev(**kw):
    e = dict(side="long", trigger=100.0, stop=95.0, confirmed=False, base=0.0, close=99.0, entry=None, exit=None)
    e.update(kw)
    return e


class TestWayD(unittest.TestCase):
    def test_wick_only_no_trade(self):
        bs = flat(99, 60) + [bar(99, 101, 99, 99.5)] + flat(99, 59)   # fitil 101, kapanis 99,5 < T
        r = T.way_d(ev(), bs, SLIP, FEE)
        self.assertEqual((r["d"], r["why"]), (0.0, "fitil"))

    def test_fake_breakout_enters_next_open_exits_at_close(self):
        bs = flat(99, 10) + [bar(99, 101, 99, 100.5), bar(100.6, 100.8, 100.2, 100.4)] + flat(99, 108)
        r = T.way_d(ev(close=99.0), bs, SLIP, FEE)
        self.assertEqual((r["why"], r["min"]), ("sahte", 11))
        fill = 100.6 * (1 + SLIP)
        self.assertAlmostEqual(r["fill"], fill)
        self.assertAlmostEqual(r["d"], G.r_of("long", fill, 99.0 * (1 - SLIP), 95.0, FEE))
        self.assertLess(r["d"], 0)

    def test_confirmed_follows_base_exit(self):
        bs = flat(99, 5) + [bar(99, 101, 99, 100.5)] + flat(101, 114)
        r = T.way_d(ev(confirmed=True, base=1.0, entry=101.5, exit=110.0), bs, SLIP, FEE)
        self.assertEqual(r["why"], "teyitli")
        self.assertAlmostEqual(r["d"], G.r_of("long", 101 * (1 + SLIP), 110.0, 95.0, FEE))

    def test_stop_inside_bar_after_entry(self):
        bs = flat(99, 5) + [bar(99, 101, 99, 100.5), bar(100.5, 100.5, 94, 94.5)] + flat(96, 113)
        r = T.way_d(ev(confirmed=True, base=1.0, entry=101.5, exit=110.0), bs, SLIP, FEE)
        self.assertEqual(r["why"], "stop")
        self.assertAlmostEqual(r["d"], G.r_of("long", 100.5 * (1 + SLIP), 95 * (1 - SLIP), 95.0, FEE))

    def test_confirm_in_last_minute_equals_base(self):
        bs = flat(99, 119) + [bar(99, 101, 99, 100.5)]
        r = T.way_d(ev(confirmed=True, base=0.7, entry=100.6, exit=110.0), bs, SLIP, FEE)
        self.assertEqual((r["d"], r["why"]), (0.7, "son_dk"))

    def test_short_side_mirrors(self):
        bs = flat(101, 10) + [bar(101, 101, 99, 99.5), bar(99.4, 99.8, 99.2, 99.6)] + flat(101, 108)
        r = T.way_d(ev(side="short", stop=105.0, close=101.0), bs, SLIP, FEE)
        self.assertEqual(r["why"], "sahte")
        self.assertAlmostEqual(r["fill"], 99.4 * (1 - SLIP))

    def test_gate_and_summary(self):
        rows = [dict(symbol="X", bar_ts=1_650_000_000_000 + i * 86_400_000, side="long", confirmed=i % 3 == 0,
                     base=0.5 if i % 3 == 0 else 0.0, entry=100.0, fill=99.9, min=30, why="teyitli",
                     stop_b=0.0, d=(0.6 if i % 3 == 0 else -0.2)) for i in range(60)]
        out = T.summarize(rows)
        self.assertEqual(out["all"]["n"], 60)
        self.assertFalse(out["gate"])          # sahte kayiplar teyitli kazanci asiyor


if __name__ == "__main__":
    unittest.main()

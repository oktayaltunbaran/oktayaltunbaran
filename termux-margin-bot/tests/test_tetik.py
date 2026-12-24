"""G1 tetikten giris sayimi (docs/orion/TETIK_PROMPT.md, orion/lab/tetik.py)."""
import unittest

from bot.strategy import Strategy
from orion.lab import tetik
from tests.helpers import TF, make_st_candles

BIG = 10 ** 15


def armed_series():
    """Long tetigi silahli (trend asagi, fiyat EMA200 ustu) bir seri + T."""
    c = make_st_candles(+1)
    c = c[:-1]                                  # donus mumunu cikar: son mum ST asagi
    cfg = tetik._st_cfg()
    s = Strategy(cfg)
    an = s.evaluate("X", s.compute(c), len(c) - 1, None, None, require_market=False)
    assert an.plan is not None and an.plan.side == "long" and not an.plan.waiting_for, an.plan
    return c, an.plan.trigger


def bar(c, o, h, lw, cl):
    c.append([c[-1][0] + TF, o, h, lw, cl, 1.0])


class TestTetik(unittest.TestCase):
    def test_r_of(self):
        self.assertAlmostEqual(tetik.r_of("long", 100, 110, 95, 0.0), 2.0)
        self.assertAlmostEqual(tetik.r_of("short", 100, 90, 105, 0.0), 2.0)
        self.assertLess(tetik.r_of("long", 100, 110, 95, 0.001), 2.0)
        self.assertIsNone(tetik.r_of("long", 100, 110, 101, 0.0))

    def test_fake_breakout_is_counted_and_costs(self):
        c, T = armed_series()
        last = c[-1][4]
        bar(c, last, T * 1.004, last * 0.999, last)          # T'yi fitille gecti, altinda kapandi
        bar(c, last, last * 1.001, last * 0.999, last)
        evs = tetik.scan(c, [True] * len(c), lo=0, hi=BIG)
        e = [x for x in evs if x["bar_ts"] == c[-2][0]]
        self.assertEqual(len(e), 1)
        e = e[0]
        self.assertFalse(e["confirmed"])
        self.assertAlmostEqual(e["fill"], T * (1 + tetik._st_cfg().slippage_pct / 100))
        self.assertLess(e["stop_entry"], 0)
        self.assertEqual(e["base"], 0.0)
        self.assertEqual(e["retest"], 0.0)

    def test_confirmed_entry_from_trigger_beats_close(self):
        c, T = armed_series()
        last = c[-1][4]
        bar(c, last, T * 1.008, last * 0.999, T * 1.006)      # kirilim + teyitli kapanis
        for _ in range(30):                                   # devam, sonra donus (cikis)
            p = c[-1][4]
            bar(c, p, p * 1.012, p * 0.999, p * 1.01)
        for _ in range(40):
            p = c[-1][4]
            bar(c, p, p * 1.001, p * 0.975, p * 0.977)
        evs = tetik.scan(c, [True] * len(c), lo=0, hi=BIG)
        e = [x for x in evs if x["bar_ts"] == c[len(c) - 71][0]]
        self.assertEqual(len(e), 1, evs)
        e = e[0]
        self.assertTrue(e["confirmed"])
        self.assertGreater(e["gap_r"], 0)                     # taban giris tetigin ustunde
        self.assertGreater(e["stop_entry"], e["base"])
        self.assertFalse(e["stop_hit"])

    def test_outside_window_or_illiquid_ignored(self):
        c, T = armed_series()
        last = c[-1][4]
        bar(c, last, T * 1.004, last * 0.999, last)
        bar(c, last, last, last, last)
        self.assertEqual(tetik.scan(c, [False] * len(c), lo=0, hi=BIG), [])
        self.assertEqual(tetik.scan(c, [True] * len(c), lo=BIG - 1, hi=BIG), [])

    def test_qv_flags(self):
        rows = [(i * tetik.TF_MS, 1, 1, 1, 1, 1, 30e6) for i in range(400)]
        f = tetik.qv_flags(rows)
        self.assertFalse(f[358])
        self.assertTrue(f[359])
        rows2 = rows[:100] + [(r[0] + tetik.TF_MS, *r[1:]) for r in rows[100:]]   # bosluk: 30 gun ardisik degil
        self.assertFalse(tetik.qv_flags(rows2)[400 - 1 - 1])

    def test_summary_text(self):
        evs = [{"bar_ts": 0, "side": "long", "confirmed": True, "gap_r": 0.1, "gap_pct": 0.3, "base": 1.0,
                "stop_entry": 1.1, "retest": 0.0, "retest_fill": False, "stop_hit": False},
               {"bar_ts": 86_400_000, "side": "long", "confirmed": False, "base": 0.0, "stop_entry": -0.2,
                "retest": 0.0, "stop_hit": False}]
        r = tetik.summarize(evs)
        self.assertEqual((r["n_confirmed"], r["n_fake"]), (1, 1))
        self.assertAlmostEqual(r["stop_r"], 0.9)
        self.assertIn("sahte kirilim 1", tetik.text(r))


if __name__ == "__main__":
    unittest.main()

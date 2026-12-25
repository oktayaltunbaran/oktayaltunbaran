"""Supertrend esneme payi (kullanici 25.12.2026; E043, ROADMAP §52)."""
import unittest

from bot import indicators as ind
from bot.config import _known_keys
from tests.test_supertrend import st_settings


def series():
    """Yukari trend, sonra cizginin hemen ustunde kapanan (donmeyen) bir mum."""
    h, l, c = [], [], []
    p = 100.0
    for _ in range(40):
        p *= 1.01
        h.append(p * 1.005), l.append(p * 0.995), c.append(p)
    return h, l, c


class TestIndicator(unittest.TestCase):
    def test_zero_tol_is_tradingview(self):
        h, l, c = series()
        self.assertEqual(ind.supertrend(h, l, c, 10, 3.0), ind.supertrend(h, l, c, 10, 3.0, 0.0))

    def test_near_miss_flips_only_with_tol(self):
        h, l, c = series()
        line, d = ind.supertrend(h, l, c, 10, 3.0)
        just_above = line[-1] * 1.003                      # cizginin %0,3 ustunde kapanis
        h2, l2, c2 = h + [c[-1]], l + [just_above * 0.999], c + [just_above]
        self.assertEqual(ind.supertrend(h2, l2, c2, 10, 3.0)[1][-1], 1)          # esnemesiz: donmez
        self.assertEqual(ind.supertrend(h2, l2, c2, 10, 3.0, 0.005)[1][-1], -1)  # %0,5 esneme: doner
        self.assertEqual(ind.supertrend(h2, l2, c2, 10, 3.0, 0.002)[1][-1], 1)   # %0,2: yetmez

    def test_atr_tol_flips_near_miss(self):
        h, l, c = series()
        line, d = ind.supertrend(h, l, c, 10, 3.0)
        a = ind.atr(h, l, c, 10)[-1]
        px = line[-1] + 0.05 * a                                 # cizginin 0,05 ATR ustunde kapanis
        h2, l2, c2 = h + [c[-1]], l + [px * 0.999], c + [px]
        self.assertEqual(ind.supertrend(h2, l2, c2, 10, 3.0)[1][-1], 1)
        self.assertEqual(ind.supertrend(h2, l2, c2, 10, 3.0, 0.0, 0.1)[1][-1], -1)   # 0,1 ATR payi: doner


class TestConfig(unittest.TestCase):
    def test_not_settable_from_env_and_zero_live(self):
        self.assertNotIn("ST_TOL_PCT", _known_keys())               # E043 FAILED: telefondan acilamaz
        cfg = st_settings()
        self.assertEqual(cfg.st_tol, 0.0)
        cfg.st_tol_pct = 0.5
        self.assertAlmostEqual(cfg.st_tol, 0.005)
        cfg.mode = "live"
        self.assertEqual(cfg.st_tol, 0.0)                           # canlida her zaman kapali

    def test_plan_trigger_shifts_with_tol(self):
        from bot.strategy import Strategy
        from tests.test_supertrend import make_st_candles
        rows = make_st_candles(+1)
        cfg = st_settings()
        cfg.st_tol_pct = 0.1
        seen = set()
        for cut in range(1, 30):
            a0 = Strategy(st_settings()).analyze("X/USDT", rows[:-cut], require_market=False)
            a1 = Strategy(cfg).analyze("X/USDT", rows[:-cut], require_market=False)
            if not (a0.plan and a1.plan and a0.plan.side == a1.plan.side and a0.st_dir == a1.st_dir):
                continue
            sign = -1 if a0.plan.side == "long" else +1   # long tetigi cizginin altinda, short tetigi ustunde
            self.assertAlmostEqual(a1.plan.trigger, a0.plan.trigger * (1 + sign * 0.001), places=6)
            seen.add(a0.plan.side)
        self.assertEqual(seen, {"long", "short"})

if __name__ == "__main__":
    unittest.main()

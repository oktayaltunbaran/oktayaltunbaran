"""ORION R1: portfoy simulatoru. Kapi: tek pozisyonda bot/backtest.py ile birebir esitlik (gercek ETH verisi)."""

import copy
import unittest

from bot.backtest import run_backtest
from orion import TF_MS
from orion.data import archive
from orion.lab import labels as L
from orion.lab import portfolio as P
from tests.test_orion_labels import eth

H2 = TF_MS
DAY = 86_400_000
T0 = 1_700_006_400_000 - (1_700_006_400_000 % DAY)   # bir UTC gun baslangici


def db():
    conn = archive.connect(":memory:")
    archive.store(conn, "klines", "ETH", eth())
    L.build(conn, ["ETH"])
    return conn


class TestParityWithBacktest(unittest.TestCase):
    """Tek pozisyon, kilitler kapali, funding yok: her islem ve son bakiye backtest'le ayni."""

    @classmethod
    def setUpClass(cls):
        cls.conn = db()
        cls.candles = [[r[0], r[1], r[2], r[3], r[4], r[5]] for r in eth()]

    def check(self, scheme, start):
        cfg = copy.copy(P.scheme_cfg(scheme))
        cfg.paper_start_equity = start
        bt = run_backtest(cfg, self.candles, min_cost=5.0)
        sigs = P.load(self.conn, scheme, min_qv=0, holdout_open=True)
        pol = P.Policy(scheme=scheme, max_positions=1, start_equity=start, guards=False, funding=False)
        res = P.simulate(sigs, pol, P.Paths(self.conn))
        self.assertGreater(len(bt.trades), 10)
        self.assertEqual(len(res.trades), len(bt.trades))
        for a, b in zip(res.trades, bt.trades):
            self.assertEqual((a["entry_ts"], a["exit_ts"], a["reason"]), (b.entry_ts, b.exit_ts, b.reason))
            self.assertAlmostEqual(a["pnl"], b.pnl, places=9)
            self.assertAlmostEqual(a["qty"], b.qty, places=12)
        self.assertAlmostEqual(res.equity, bt.end_equity, places=6)
        return res, bt

    def test_user_scheme(self):
        res, _ = self.check("fx", 3000.0)
        self.assertEqual(res.resized, 0)

    def test_supertrend(self):
        self.check("st", 3000.0)

    def test_user_scheme_small_balance_walks_new_stops(self):
        res, bt = self.check("fx", 260.0)        # 1500$ nominale yetmez: stop/hedef fiyati degisir
        self.assertGreater(res.resized, 0)

    def test_supertrend_drops_signals_the_strategy_blocks(self):
        st, fx = {}, {}
        a = P.load(self.conn, "st", min_qv=0, holdout_open=True, stats=st)
        b = P.load(self.conn, "fx", min_qv=0, holdout_open=True, stats=fx)
        self.assertGreater(st["st_blocked"], 0)          # stop > MAX_SL_PCT: ST botunda sinyal olusmaz
        self.assertEqual(len(a) + st["st_blocked"], len(b))
        self.assertEqual(fx["st_blocked"], 0)                # kullanici semasinda bu engel yok

    def test_supertrend_small_balance_rescales(self):
        res, _ = self.check("st", 250.0)
        self.assertGreater(res.resized, 0)


def sig(sym, bar, side="long", adx=30.0, exit_after=2, pnl=10.0, reason="TP", entry=100.0, funding=None):
    """Sentetik sinyal: K/Z dogrudan verilir (yeniden boyutlama olmayan durumlar icin)."""
    ets = bar + H2
    return P.Sig(sym, bar, side, ets, entry, 1.0, adx, ets + exit_after * H2, entry, reason, pnl, funding)


POL = P.Policy(scheme="st", funding=False)


class TestEngineRules(unittest.TestCase):
    def run_(self, sigs, **kw):
        return P.simulate(sigs, P.Policy(**{**POL.__dict__, **kw}))

    def test_slots_filled_by_adx_and_rest_skipped(self):
        sigs = [sig(f"C{i}", T0, adx=float(i)) for i in range(12)]
        r = self.run_(sigs)
        self.assertEqual(len(r.trades), 9)
        self.assertEqual(r.skipped_slots, 3)
        self.assertEqual({t["symbol"] for t in r.trades}, {f"C{i}" for i in range(3, 12)})   # en yuksek ADX

    def test_same_coin_held_and_no_reentry_in_closing_bar(self):
        sigs = [sig("A", T0, exit_after=3), sig("A", T0 + H2), sig("A", T0 + 3 * H2), sig("A", T0 + 4 * H2)]
        r = self.run_(sigs)
        # ilk islem T0+4*H2 kapanisinda (bar T0+3*H2 icinde) kapanir: o mumun sinyali alinmaz, sonraki alinir
        self.assertEqual([t["entry_ts"] for t in r.trades], [T0 + H2, T0 + 5 * H2])
        self.assertEqual(r.skipped_held, 1)

    def test_daily_loss_guard_until_utc_midnight(self):
        sigs = [sig(f"L{i}", T0 + i * H2, exit_after=0, pnl=-21.0) for i in range(10)]
        sigs.append(sig("N", T0 + DAY, exit_after=0, pnl=5.0))   # ertesi gun yeniden acilir
        r = self.run_(sigs, max_consecutive_losses=99, min_equity=0)
        losses = [t for t in r.trades if t["pnl"] < 0]
        self.assertEqual(len(losses), 10)                         # 9 x 21 = 189 < 200: 10. islem hala acilir
        sigs.insert(10, sig("X", T0 + 10 * H2, exit_after=0, pnl=-21.0))
        r = self.run_(sigs, max_consecutive_losses=99, min_equity=0)
        self.assertEqual(r.guard_hits.get("gunluk"), 1)           # 210 >= 200: ayni gun kilit
        self.assertIn("N", [t["symbol"] for t in r.trades])

    def test_streak_guard_resume_policies(self):
        loss = [sig(f"L{i}", T0 + i * H2, exit_after=0, pnl=-1.0) for i in range(6)]
        later = [sig("S", T0 + 7 * H2, exit_after=0, pnl=1.0),      # kilidin goruldugu an: herkes atlar
                 sig("S2", T0 + 9 * H2, exit_after=0, pnl=1.0),     # ayni gun, /devam sonrasi
                 sig("D", T0 + DAY + H2, exit_after=0, pnl=1.0)]
        got = {}
        for pol in P.RESUME:
            r = self.run_(loss + later, resume=pol, min_equity=0)
            got[pol] = [t["symbol"] for t in r.trades if t["pnl"] > 0]
        self.assertEqual(got["ertesi_gun"], ["D"])    # ayni gun bekler, ertesi gun /devam
        self.assertEqual(got["hemen"], ["S2", "D"])
        self.assertEqual(got["yok"], [])

    def test_min_equity_halts_trading(self):
        sigs = [sig(f"L{i}", T0 + i * DAY, exit_after=0, pnl=-400.0) for i in range(5)]
        r = self.run_(sigs, min_equity=2000.0)
        self.assertEqual(len(r.trades), 3)            # 3000 -> 1800: sonra kilit
        self.assertIsNotNone(r.halted_at)
        self.assertEqual(r.guard_hits.get("bakiye"), 2)

    def test_rejected_signal_still_uses_its_slot(self):
        sigs = [sig("R", T0, adx=50.0, reason=L.REJECTED)] + [sig(f"C{i}", T0, adx=float(i)) for i in range(9)]
        r = self.run_(sigs)
        self.assertEqual((r.rejected, len(r.trades)), (1, 8))   # motordaki cand[:slots] gibi

    def test_funding_counted_and_missing_reported(self):
        r = self.run_([sig("A", T0, pnl=10.0, funding=-2.0), sig("B", T0, pnl=10.0)], funding=True)
        self.assertAlmostEqual(sum(t["pnl"] for t in r.trades), 18.0)
        self.assertEqual(r.no_funding, 1)

    def test_drawdown_and_curve(self):
        sigs = [sig("A", T0, pnl=100.0), sig("B", T0 + 5 * H2, pnl=-250.0), sig("C", T0 + 10 * H2, pnl=50.0)]
        r = self.run_(sigs, min_equity=0)
        self.assertAlmostEqual(r.max_dd, 250.0)
        self.assertAlmostEqual(r.equity, 2900.0)
        self.assertEqual([round(e) for _, e in r.curve], [3000, 3100, 2850, 2900])



class TestMonteCarlo(unittest.TestCase):
    def test_day_blocks_keep_same_day_together_and_are_reproducible(self):
        import random
        sigs = [sig(f"C{d}{k}", T0 + d * DAY + k * H2, pnl=float(d)) for d in range(40) for k in range(3)]
        a = P.day_block_resample(sigs, T0, T0 + 40 * DAY, 10, random.Random(1))
        b = P.day_block_resample(sigs, T0, T0 + 40 * DAY, 10, random.Random(1))
        self.assertEqual([(s.symbol, s.off) for s in a], [(s.symbol, s.off) for s in b])
        self.assertEqual(len(a), len(sigs))
        days = {}
        for s in a:                                   # ayni kaynak gunun 3 sinyali ayni gune tasinir
            days.setdefault(P._day(s.bar_ts + s.off), set()).add(s.symbol[:-1])
        self.assertTrue(all(len(v) == 1 for v in days.values()))
        self.assertTrue(all(P._day(s.bar_ts + s.off) < T0 + 40 * DAY for s in a))
        m = P.monte_carlo(sigs, POL, T0, T0 + 40 * DAY, reps=5, block=10)
        self.assertEqual(m["reps"], 5)
        self.assertEqual(m, P.monte_carlo(sigs, POL, T0, T0 + 40 * DAY, reps=5, block=10))


if __name__ == "__main__":
    unittest.main()

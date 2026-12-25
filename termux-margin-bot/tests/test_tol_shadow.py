"""E044 esneme golgesi (bot/tol_shadow.py, orion/lab/e044.py; ROADMAP §53).

Gercek islem, bakiye, kilit ve emirler degismez; hata yalniz loglanir; ara ozet getiri gostermez."""
import io
import math
import random
import sqlite3
import unittest
from contextlib import redirect_stdout

from bot import tol_shadow as T
from bot.engine import Engine
from bot.execution import PaperBroker
from bot.storage import Storage
from orion.lab import e044
from tests.helpers import FakeMD, FakeTelegram, make_snapshot
from tests.test_addon_shadow import cfg_

TF = 2 * 3600 * 1000
T0 = 1_700_000_000_000 // TF * TF


def rows(n=1000, vol=1e6, seed=1, t0=T0):
    """Yukari egilimli dalgali seri: botun ST modunda ~20 islem uretir (100 $ x 1e6 adet = cok likit)."""
    r = random.Random(seed)
    p, out = 100.0, []
    for i in range(n):
        p *= 1 + 0.001 + 0.004 * math.sin(i / 6) + r.gauss(0, 0.002)
        o = p / (1 + r.gauss(0, 0.001))
        out.append([t0 + i * TF, o, max(o, p) * 1.001, min(o, p) * 0.999, p, vol])
    return out


class TestTrades(unittest.TestCase):
    def test_both_variants_produce_closed_trades_after_start(self):
        R, cfg = rows(), cfg_()
        since = R[500][0]
        base = T.trades_for(T.variant_cfg(cfg, 0.0), R, "X/USDT", since)
        var = T.trades_for(T.variant_cfg(cfg, T.TOL_ATR), R, "X/USDT", since)
        self.assertTrue(base and var)
        for t in base + var:
            self.assertGreaterEqual(t["entry_ts"], since)
            self.assertGreater(t["exit_ts"], t["entry_ts"])
            self.assertGreater(t["fee_r"], 0)

    def test_illiquid_and_frozen_filtered(self):
        cfg = cfg_()
        self.assertEqual(T.trades_for(cfg, rows(vol=1.0), "X/USDT", T0), [])         # hacim ~ 1.200 $/gun
        self.assertFalse(T.liquid_ok(rows(), 10, TF))                                 # 30 gun yok

    def test_variant_cfg_does_not_touch_real(self):
        cfg = cfg_()
        v = T.variant_cfg(cfg, 0.1)
        self.assertEqual((cfg.st_tol_atr, v.st_tol_atr), (0.0, 0.1))
        self.assertFalse(T.enabled_for(cfg_(mode="live")))
        self.assertFalse(T.enabled_for(cfg_(risk_mode="fixed", sl_loss_usdt=21.0)))
        live = cfg_(mode="live")
        live.st_tol_atr = 0.1
        self.assertEqual(live.st_tol_atr_eff, 0.0)                                    # canlida gosterge degismez


class Harness(unittest.TestCase):
    def engine(self, db="t.sqlite3", **kw):
        cfg = cfg_(symbols=["X/USDT"], **kw)
        md = FakeMD({"X/USDT": []}, {"X/USDT": make_snapshot(100.0)}, {"X/USDT": 100.0})
        st = Storage(cfg.data_dir / db)
        self.addCleanup(st.close)
        br = PaperBroker(cfg, md, st)
        eng = Engine(cfg, tg=FakeTelegram(), md=md, storage=st, broker=br)
        return eng, md, st, br


class TestEngine(Harness):
    def test_tick_writes_once_and_never_touches_real_state(self):
        eng, md, st, br = self.engine()
        self.assertIsNotNone(eng.tol_shadow)
        st.set(T.START_KEY, T0 + 500 * TF)
        R = rows()
        md._candles = {(eng.venue("X/USDT"), "X/USDT", eng.cfg.timeframe): R + [[T0 + 1000 * TF, 1, 1, 1, 1, 1]]}
        eq0 = br.equity()
        eng._tol_tick(["X/USDT"])
        n = st.conn.execute("SELECT COUNT(*) FROM tol_shadow").fetchone()[0]
        self.assertGreater(n, 0)
        eng.tol_shadow.done.clear()
        eng._tol_tick(["X/USDT"])                                   # ayni islemler yeniden yazilmaz
        self.assertEqual(st.conn.execute("SELECT COUNT(*) FROM tol_shadow").fetchone()[0], n)
        self.assertEqual(st.open_trades(), [])
        self.assertEqual(br.equity(), eq0)

    def test_error_is_only_logged(self):
        eng, *_ = self.engine()

        class Boom:
            def tick(self, *a):
                raise RuntimeError("bozuk")
        eng.tol_shadow = Boom()
        with self.assertLogs("bot", level="WARNING"):
            eng._tol_tick(["X/USDT"])

    def test_off_in_fixed_mode_and_weekly_hook(self):
        eng, *_ = self.engine(risk_mode="fixed", sl_loss_usdt=21.0)
        self.assertIsNone(eng.tol_shadow)
        eng._tol_tick(["X/USDT"])
        on, *_ = self.engine()
        self.assertIn(Engine._weekly_tol, on.weekly_extra)


class TestSummaryAndDecision(Harness):
    def fill(self, st, n_days, n_trades):
        st.set(T.START_KEY, T0)
        for k in range(n_trades):
            for v, r in (("taban", 0.1), ("esneme", 0.3)):
                st.conn.execute("INSERT INTO tol_shadow VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                ("X/USDT", v, T0 + k * 86_400_000 // 2, "long", 1, T0, 1, "ST-DONUS", r, 0.05, T0))
        st.conn.commit()
        return T0 + n_days * 86_400_000

    def test_summary_hides_returns_until_ready(self):
        eng, md, st, br = self.engine()
        now = self.fill(st, 30, 50)
        s = T.summary(st.conn, now)
        self.assertIn("taban 50, esneme 50", s)
        self.assertIn("30/180 gun", s)
        self.assertNotRegex(s, r"\d\s*R\b")                          # getiri (R) yok
        d = e044.load(st.conn)
        self.assertIn("getiri gosterilmez", e044.text(d, now))

    def test_decision_only_when_ready(self):
        eng, md, st, br = self.engine()
        now = self.fill(st, 200, 320)
        d = e044.load(st.conn)
        self.assertTrue(e044.readiness(d, now)["ready"])
        stt, why, diff, fee2 = e044.decide(d)
        self.assertEqual(stt, "PROMISING")
        self.assertAlmostEqual(diff["total"], 320 * 0.2, places=6)
        self.assertIn("Karar: PROMISING", e044.text(d, now))

    def test_cli_readonly(self):
        from bot.__main__ import cmd_tol_shadow
        eng, md, st, br = self.engine(db="bot.sqlite3")
        self.fill(st, 1, 3)
        cfg = eng.cfg
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cmd_tol_shadow([], cfg), 0)
        self.assertIn("E044", out.getvalue())
        conn = sqlite3.connect(cfg.data_dir / "bot.sqlite3")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM tol_shadow").fetchone()[0], 6)
        conn.close()


if __name__ == "__main__":
    unittest.main()

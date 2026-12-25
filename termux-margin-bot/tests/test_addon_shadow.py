"""S5 / USTA U3: F1b ileriye donuk golge defteri (bot/addon_shadow.py).

Gercek islem, bakiye, kilit ve emirler degismez; hata yalniz loglanir. Kural orion.lab.usta.addon(k=2) ile ayni."""
import io
import sqlite3
import time
import unittest
from contextlib import redirect_stdout

from bot import addon_shadow as A
from bot.engine import Engine
from bot.execution import PaperBroker
from bot.risk import realized_pnl
from bot.storage import Storage, Trade
from orion.lab import portfolio as P
from orion.lab import usta
from tests.helpers import FakeMD, FakeTelegram, make_snapshot, settings

TF = 2 * 3600 * 1000


def cfg_(**kw):
    base = dict(strategy="supertrend", risk_mode="risk", risk_per_trade_usdt=21.0, margin_usdt=300.0, leverage=5,
                fee_rate=0.0006, slippage_pct=0.05)
    base.update(kw)
    return settings(**base)


SLIP = 0.0005
T_NOW = (int(time.time() * 1000) // TF) * TF          # su anki (acik) mumun acilisi
T0 = T_NOW - 30 * TF                                   # sinyal mumu acilisi; giris mumu T0 + TF


def bars(ohlc, start=T0 + TF):
    return [[start + i * TF, o, h, lo, c, 1.0] for i, (o, h, lo, c) in enumerate(ohlc)]


def trade(side="long", entry=100.0, sl=98.0, symbol="X/USDT", mode="paper", risk_mode="risk"):
    return Trade(mode=mode, exchange="binance", symbol=symbol, side=side, qty=10.0, contract_size=1.0,
                 entry_price=entry, initial_sl=sl, sl=sl, tp=0.0, risk_usdt=abs(entry - sl) * 10,
                 notional_usdt=entry * 10, opened_at=T0 + TF + 5000, opened_bar_ts=T0, meta={"risk_mode": risk_mode})


class Book:
    def __init__(self, **kw):
        self.cfg = cfg_(**kw)
        self.st = Storage(self.cfg.data_dir / "a.sqlite3")
        self.c = {}
        self.sh = A.AddonShadow(self.cfg, self.st, lambda sym: self.c.get(sym, []))

    def add(self, t):
        self.st.insert_trade(t)
        return t

    def row(self, tid):
        r = self.st.conn.execute("SELECT * FROM addon_shadow WHERE trade_id=?", (tid,)).fetchone()
        return None if r is None else dict(r)

    def close(self, t, px, at):
        t.status, t.exit_price, t.closed_at, t.exit_reason = "closed", px, at, "IZ-STOP"
        self.st.update_trade(t)
        self.sh.on_close(t)


# long: giris 100, R 2, tetik 104. Mum 2 kapanisi 104.5 -> mum 3 acilisi 104.2'de ek bacak
LONG = [(100, 101, 99.5, 100.5), (100.5, 104.8, 100.2, 104.5), (104.2, 106, 103.5, 105.5), (105.5, 107, 104, 106)]


class TestRule(unittest.TestCase):
    def setUp(self):
        self.b = Book()
        self.addCleanup(self.b.st.close)

    def test_trigger_only_on_close_and_enter_next_open(self):
        b = self.b
        t = b.add(trade())
        # wick 104'u gecti ama kapanis 103: tetik yok
        b.c["X/USDT"] = bars([(100, 101, 99.5, 100.5), (100.5, 105.5, 100.2, 103.0), (103, 103.5, 102, 103)])
        b.sh.tick(now_ms=T0 + 4 * TF)
        r = b.row(t.id)
        self.assertEqual(r["status"], "tetiklenmedi")
        self.assertIsNone(r["add_px"])
        self.assertAlmostEqual(r["trigger"], 104.0)
        self.assertAlmostEqual(r["r_dist"], 2.0)
        # kapanis tetikte ama sonraki mum henuz kapanmadi: giris yok (acik mum kullanilmaz)
        b.c["X/USDT"] = bars(LONG[:2])
        b.sh.tick(now_ms=T0 + 3 * TF + 1)
        self.assertEqual(b.row(t.id)["status"], "tetiklenmedi")
        b.c["X/USDT"] = bars(LONG[:3])
        b.sh.tick(now_ms=T0 + 4 * TF + 1)
        r = b.row(t.id)
        px = 104.2 * (1 + SLIP)
        self.assertEqual(r["status"], "acik")
        self.assertAlmostEqual(r["add_px"], px)
        self.assertEqual(r["add_ts"], T0 + 3 * TF)
        self.assertAlmostEqual(r["qty"], min(21.0 / (px - 100.0), 1500.0 / px))
        self.assertAlmostEqual(r["stop"], 100.0)
        self.assertEqual(r["funding"], "funding yok")

    def test_close_with_real_trade_and_pnl(self):
        b = self.b
        t = b.add(trade())
        b.c["X/USDT"] = bars(LONG)
        b.sh.tick(now_ms=T0 + 5 * TF + 1)
        b.close(t, 106.0, T0 + 5 * TF + 60_000)
        r = b.row(t.id)
        px = 104.2 * (1 + SLIP)
        q = min(21.0 / (px - 100.0), 1500.0 / px)
        self.assertEqual((r["status"], r["why"]), ("kapali", "islem"))
        self.assertAlmostEqual(r["exit_px"], 106.0)
        self.assertAlmostEqual(r["pnl"], realized_pnl("long", px, 106.0, q, 0.0006)[0])

    def test_gap_beyond_stop(self):
        b = self.b
        t = b.add(trade())
        b.c["X/USDT"] = bars([(100, 101, 99.5, 100.5), (100.5, 104.8, 100.2, 104.5), (99.0, 101, 98.5, 100)])
        b.sh.tick(now_ms=T0 + 4 * TF + 1)
        r = b.row(t.id)
        self.assertEqual(r["status"], "bosluk")
        self.assertIsNone(r["pnl"])
        b.c["X/USDT"] = bars([(100, 101, 99.5, 100.5), (100.5, 104.8, 100.2, 104.5), (99.0, 101, 98.5, 100),
                              (100, 110, 99, 109), (109, 112, 108, 111)])
        b.sh.tick(now_ms=T0 + 6 * TF + 1)
        self.assertEqual(b.row(t.id)["status"], "bosluk")    # en cok bir ek bacak, tekrar denenmez

    def test_stop_by_wick_with_slippage(self):
        b = self.b
        t = b.add(trade())
        b.c["X/USDT"] = bars(LONG[:3] + [(105, 105.5, 99.8, 101)])
        b.sh.tick(now_ms=T0 + 5 * TF + 1)
        r = b.row(t.id)
        self.assertEqual((r["status"], r["why"]), ("kapali", "stop"))
        self.assertAlmostEqual(r["exit_px"], 100.0 * (1 - SLIP))
        self.assertEqual(r["exit_ts"], T0 + 5 * TF)
        self.assertLess(r["pnl"], 0)
        self.assertAlmostEqual(r["pnl"] / 21.0, -1.0, delta=0.15)
        b.close(t, 101.0, T0 + 5 * TF + 60_000)                  # kapanmis bacak degismez
        self.assertEqual(b.row(t.id)["why"], "stop")

    def test_same_candle_stop_and_real_close_takes_worse(self):
        b = self.b
        t = b.add(trade())
        b.c["X/USDT"] = bars(LONG[:3] + [(105, 105.5, 99.8, 99.5)])
        # tick bu mumu gormeden gercek islem mum kapanisinda (ST donusu) 99.0'dan kapandi
        b.close(t, 99.0, T0 + 5 * TF + 30_000)
        r = b.row(t.id)
        self.assertEqual((r["status"], r["why"]), ("kapali", "stop"))
        self.assertAlmostEqual(r["exit_px"], 99.0)

    def test_short_side(self):
        b = self.b
        t = b.add(trade("short", 100.0, 102.0))
        b.c["X/USDT"] = bars([(100, 100.5, 99, 99.5), (99.5, 99.8, 95.5, 95.8), (95.6, 96, 93, 93.5),
                              (93.5, 100.3, 93, 99)])
        b.sh.tick(now_ms=T0 + 5 * TF + 1)
        r = b.row(t.id)
        px = 95.6 * (1 - SLIP)
        self.assertAlmostEqual(r["trigger"], 96.0)
        self.assertAlmostEqual(r["add_px"], px)
        self.assertEqual((r["status"], r["why"]), ("kapali", "stop"))
        self.assertAlmostEqual(r["exit_px"], 100.0 * (1 + SLIP))
        q = min(21.0 / (100.0 - px), 1500.0 / px)
        self.assertAlmostEqual(r["pnl"], realized_pnl("short", px, 100.0 * (1 + SLIP), q, 0.0006)[0])

    def test_idempotent(self):
        b = self.b
        t = b.add(trade())
        b.c["X/USDT"] = bars(LONG)
        for _ in range(3):
            b.sh.tick(now_ms=T0 + 5 * TF + 1)
        b.close(t, 106.0, T0 + 5 * TF + 60_000)
        first = b.row(t.id)
        b.sh.on_close(t)
        b.sh.tick(now_ms=T0 + 5 * TF + 1)
        self.assertEqual(b.row(t.id), first)
        self.assertEqual(b.st.conn.execute("SELECT COUNT(*) FROM addon_shadow").fetchone()[0], 1)

    def test_not_triggered_final_after_close(self):
        b = self.b
        t = b.add(trade())
        b.c["X/USDT"] = bars(LONG[:2])          # tetik kapanisi = cikis mumu: sonraki mum yok
        b.close(t, 104.5, T0 + 3 * TF + 10_000)
        r = b.row(t.id)
        self.assertEqual(r["status"], "tetiklenmedi")
        self.assertIsNotNone(r["exit_ts"])

    def test_only_risk_trades_and_paper(self):
        b = self.b
        t1 = b.add(trade(risk_mode="fixed"))
        t2 = b.add(trade(symbol="Y/USDT", mode="live"))
        b.c["X/USDT"] = b.c["Y/USDT"] = bars(LONG)
        b.sh.tick(now_ms=T0 + 5 * TF + 1)
        self.assertIsNone(b.row(t1.id))
        self.assertIsNone(b.row(t2.id))

    def test_missing_candles_skip(self):
        b = self.b
        t = b.add(trade())
        b.sh.tick(now_ms=T0 + 5 * TF + 1)     # onbellekte mum yok: satir yazilmaz, hata yok
        self.assertIsNone(b.row(t.id))

    def test_enabled_for(self):
        self.assertTrue(A.enabled_for(cfg_()))
        self.assertFalse(A.enabled_for(cfg_(risk_mode="fixed")))
        self.assertFalse(A.enabled_for(cfg_(mode="live")))


class TestParity(unittest.TestCase):
    """Ayni sentetik mumlarda orion.lab.usta.addon(k=2) ile ayni giris/cikis fiyati ve K/Z (funding haric)."""

    class FakePaths:
        def __init__(self, rows):
            self.rows = [tuple(r[:5]) for r in rows]

        def candles(self, sym, entry_ts):
            return iter([r for r in self.rows if r[0] >= entry_ts])

        def funding(self, *a):
            return 0.0

    def check(self, side, entry, sl, ohlc, n_exit, exit_px):
        cfg = P.scheme_cfg("st")
        rows = bars(ohlc)
        ets = T0 + TF
        exit_ts = ets + n_exit * TF
        s = P.Sig("X/USDT", T0, side, ets, entry, abs(entry - sl), 30.0, exit_ts, exit_px, "IZ-STOP", 0.0, 0.0)
        ref = usta.addon(s, 2.0, self.FakePaths(rows), cfg, funding=False)
        b = Book(fee_rate=cfg.fee_rate, slippage_pct=cfg.slippage_pct)
        self.addCleanup(b.st.close)
        t = b.add(trade(side, entry, sl))
        b.c["X/USDT"] = [r for r in rows if r[0] + TF <= exit_ts]
        for k in range(1, n_exit):                    # her mum kapanisinda bir tur
            b.sh.tick(now_ms=ets + k * TF + 1)
        # cikis mumu: ST donusu turun icinde (finalize), golge turu ondan sonra
        b.close(t, exit_px, exit_ts + 30_000)
        b.sh.tick(now_ms=exit_ts + 60_000)
        r = b.row(t.id)
        return ref, r

    def test_parity_st_exit(self):
        ref, r = self.check("long", 100.0, 98.0, LONG, 4, 106.0)
        self.assertAlmostEqual(r["add_px"], ref["add_px"])
        self.assertAlmostEqual(r["exit_px"], ref["exit_px"])
        self.assertAlmostEqual(r["pnl"], ref["pnl"])
        self.assertEqual(r["why"], "islem")

    def test_parity_stop(self):
        ref, r = self.check("long", 100.0, 98.0, LONG[:3] + [(105, 105.5, 99.8, 101), (101, 103, 100.5, 102)], 5,
                            102.0)
        self.assertEqual((ref["why"], r["why"]), ("stop", "stop"))
        self.assertAlmostEqual(r["exit_px"], ref["exit_px"])
        self.assertAlmostEqual(r["pnl"], ref["pnl"])

    def test_parity_same_candle_pessimism_short(self):
        ohlc = [(100, 100.5, 99, 99.5), (99.5, 99.8, 95.5, 95.8), (95.6, 96, 93, 93.5), (93.5, 100.3, 93, 100.6)]
        ref, r = self.check("short", 100.0, 102.0, ohlc, 4, 100.8)
        self.assertAlmostEqual(r["exit_px"], ref["exit_px"])
        self.assertAlmostEqual(r["pnl"], ref["pnl"])

    def test_parity_none_cases(self):
        gap = [(100, 101, 99.5, 100.5), (100.5, 104.8, 100.2, 104.5), (99.0, 101, 98.5, 100)]
        ref, r = self.check("long", 100.0, 98.0, gap, 3, 100.0)
        self.assertIsNone(ref)
        self.assertEqual(r["status"], "bosluk")
        ref, r = self.check("long", 100.0, 98.0, LONG[:2], 2, 104.5)
        self.assertIsNone(ref)
        self.assertEqual(r["status"], "tetiklenmedi")


class TestEngine(unittest.TestCase):
    def harness(self, **kw):
        cfg = cfg_(symbols=["X/USDT"], **kw)
        md = FakeMD({"X/USDT": []}, {"X/USDT": make_snapshot(100.0)}, {"X/USDT": 106.0})
        st = Storage(cfg.data_dir / "e.sqlite3")
        self.addCleanup(st.close)
        br = PaperBroker(cfg, md, st)
        eng = Engine(cfg, tg=FakeTelegram(), md=md, storage=st, broker=br)
        return eng, md, st, br

    def test_engine_tick_and_close_do_not_touch_real_state(self):
        eng, md, st, br = self.harness()
        self.assertIsNotNone(eng.addon_shadow)
        t = trade()
        st.insert_trade(t)
        md._candles = {(eng.venue("X/USDT"), "X/USDT", eng.cfg.timeframe): bars(LONG)}
        eq0, locks0 = br.equity(), eng.guards()[0].allowed
        eng._addon_call("tick")
        self.assertEqual(len(st.open_trades()), 1)
        self.assertEqual(br.equity(), eq0)
        row = st.conn.execute("SELECT status FROM addon_shadow WHERE trade_id=?", (t.id,)).fetchone()
        self.assertEqual(row[0], "acik")
        eng.finalize(t, 106.0, "IZ-STOP")
        row = st.conn.execute("SELECT status, why FROM addon_shadow WHERE trade_id=?", (t.id,)).fetchone()
        self.assertEqual(tuple(row), ("kapali", "islem"))
        closed = st.closed_trades()
        self.assertEqual(len(closed), 1)
        # bakiye yalniz gercek islemin K/Z'si kadar degisti (ek bacak dahil edilmez)
        self.assertAlmostEqual(br.equity(), eq0 + closed[0].pnl_usdt)
        self.assertEqual(eng.guards()[0].allowed, locks0)

    def test_error_never_affects_real_trade(self):
        eng, md, st, br = self.harness()

        class Boom:
            def tick(self, *a):
                raise RuntimeError("bozuk")

            on_close = tick

        eng.addon_shadow = Boom()
        t = trade()
        st.insert_trade(t)
        with self.assertLogs("bot", level="WARNING"):
            eng._addon_call("tick")
            eng.finalize(t, 106.0, "IZ-STOP")
        self.assertEqual(st.open_trades(), [])
        self.assertEqual(len(st.closed_trades()), 1)

    def test_off_in_fixed_mode(self):
        eng, *_ = self.harness(risk_mode="fixed", sl_loss_usdt=21.0)
        self.assertIsNone(eng.addon_shadow)
        eng._addon_call("tick")                       # yoksa sessizce gecer

    def test_off_in_live_mode(self):
        self.assertFalse(A.enabled_for(cfg_(mode="live")))


class TestSummaryAndCli(unittest.TestCase):
    def test_summary_and_cli_readonly(self):
        b = Book()
        self.addCleanup(b.st.close)
        t1 = b.add(trade())
        t2 = b.add(trade(symbol="Y/USDT"))
        t3 = b.add(trade(symbol="Z/USDT"))
        b.c["X/USDT"] = bars(LONG[:3] + [(105, 105.5, 99.8, 101)])                        # stop
        b.c["Y/USDT"] = bars(LONG)                                                        # islemle kapanir
        b.c["Z/USDT"] = bars([(100, 101, 99.5, 100.5), (100.5, 104.8, 100.2, 104.5), (99.0, 101, 98.5, 100)])
        b.sh.tick(now_ms=T0 + 5 * TF + 1)
        b.close(t2, 106.0, T0 + 5 * TF + 60_000)
        txt = A.summary(b.st.conn)
        self.assertIn("ek bacak 2", txt)
        self.assertIn("kapanan 2", txt)
        self.assertIn("stop 1", txt)
        self.assertIn("bosluk 1", txt)
        self.assertIn("100 ek bacak + 3 ay", txt)
        self.assertNotIn("GA", txt)
        self.assertIn("funding yok", txt)
        # E040 on kaydi: hazirlik (>= 100 kapanan + >= 90 gun) tamamlanmadan getiri GOSTERILMEZ (erken bakis yok)
        self.assertNotIn("R,", txt)
        self.assertNotIn("ortalama", txt)
        self.assertIn("hazirlik 2/100 kapanan", txt)
        del t1, t3
        from bot.__main__ import cmd_addon_shadow
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cmd_addon_shadow([], cfg=_with_path(b))
        self.assertEqual(rc, 0)
        self.assertIn("ek bacak 2", out.getvalue())

    def test_returns_shown_only_when_ready(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE addon_shadow (status TEXT, why TEXT, pnl REAL, exit_ts INTEGER, add_ts INTEGER)")
        day = 86_400_000
        rows = [("kapali", "islem", 21.0, T0 + i, T0) for i in range(100)]
        conn.executemany("INSERT INTO addon_shadow VALUES (?,?,?,?,?)", rows)
        early = A.summary(conn, 21.0, now_ms=T0 + 89 * day)
        self.assertNotIn("ortalama", early)
        self.assertIn("hazirlik 100/100 kapanan, 89/90 gun", early)
        ready = A.summary(conn, 21.0, now_ms=T0 + 90 * day)
        self.assertIn("TEK BAKIS hazir", ready)
        self.assertIn("ortalama +1.000R", ready)

    def test_summary_empty_and_missing_table(self):
        conn = sqlite3.connect(":memory:")
        self.assertIn("henuz kayit yok", A.summary(conn))


def _with_path(b):
    b.st.conn.execute("PRAGMA wal_checkpoint(FULL)")
    import shutil
    shutil.copy(b.st.path, b.cfg.data_dir / "bot.sqlite3")
    return b.cfg



class TestWeeklyHook(unittest.TestCase):
    def test_weekly_report_has_counts_only(self):
        from bot.engine import now_ms
        from tests.test_supertrend import StHarness
        h = StHarness()
        self.assertIn(Engine._weekly_addon, h.eng.weekly_extra)     # paper + risk modu: F1b bolumu bagli
        txt = h.eng.weekly_report_text(now_ms())
        self.assertIn("F1b golge", txt)
        self.assertIn("E044 esneme golgesi", txt)                    # E044 bolumu de bagli (yalniz sayilar)
        self.assertNotIn("ortalama", txt.split("F1b golge")[1])     # E040: ara raporda getiri yok
        h2 = StHarness(risk_mode="fixed")
        self.assertEqual(h2.eng.weekly_extra, [])


if __name__ == "__main__":
    unittest.main()

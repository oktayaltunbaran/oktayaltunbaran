"""ORION D4 / E030: destek yakinligi golgesi. Olcu = orion levels (tek kaynak), tahmin bir kez ve sonuctan once
yazilir, aylik esik yalniz onceki aydan ve degismez, gercek islem asla engellenmez, rapor salt okunur + tek bakis."""
import random
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from bot import level_shadow as LS
from orion.features import levels as LV

H2 = 7_200_000
DEC_2026 = LS.month_start_ms("2026-12")
JAN_2027 = LS.month_start_ms("2027-01")
FEB_2027 = LS.month_start_ms("2027-02")


def candles(n=300, seed=1):
    rnd, p, out = random.Random(seed), 100.0, []
    for k in range(n):
        o = p
        p = p * (1 + rnd.gauss(0, 0.01))
        out.append([k * H2, o, max(o, p) * 1.004, min(o, p) * 0.996, p, 1.0])
    return out


def conn():
    c = sqlite3.connect(":memory:")
    LS.ensure(c)
    return c


class TestMeasureAndRecord(unittest.TestCase):
    def test_measure_is_orion_definition(self):
        cs = candles()
        h, lw, cl = ([c[k] for c in cs] for k in (2, 3, 4))
        for side in ("long", "short"):
            self.assertEqual(LS.measure(cs, side), LV.at(h, lw, cl, len(cl) - 1, side))

    def test_record_once_and_keep_by_cut(self):
        c = conn()
        self.assertEqual(LS.record(c, "A", "long", DEC_2026 + H2, {"sup_atr": LS.FIRST_CUT - 0.01}, DEC_2026), 1)
        self.assertEqual(LS.record(c, "B", "long", DEC_2026 + H2, {"sup_atr": LS.FIRST_CUT}, DEC_2026), 0)
        self.assertIsNone(LS.record(c, "C", "short", DEC_2026 + H2, None, DEC_2026))     # olcu yok: uydurulmaz
        LS.record(c, "A", "long", DEC_2026 + H2, {"sup_atr": 99.0}, DEC_2026 + 5)         # ayni sinyal: degismez
        rows = c.execute("SELECT symbol, keep, sup_atr FROM level_shadow ORDER BY symbol").fetchall()
        self.assertEqual(rows, [("A", 1, LS.FIRST_CUT - 0.01), ("B", 0, LS.FIRST_CUT), ("C", None, None)])


class TestMonthlyCut(unittest.TestCase):
    def test_first_month_d1_then_previous_signals_only(self):
        c = conn()
        self.assertEqual(LS.cut_for(c, "2026-12", 1), LS.FIRST_CUT)
        for k in range(LS.MIN_POOL):
            LS.record(c, f"S{k}", "long", DEC_2026 + k, {"sup_atr": k / 100}, 2)
        LS.record(c, "LATE", "long", JAN_2027 + 1, {"sup_atr": 50.0}, 3)  # ocak sinyali ocak esigine girmez
        jan = c.execute("SELECT cut, n, source FROM level_cuts WHERE month='2027-01'").fetchone()
        self.assertEqual(jan, (LS.upper_tercile([k / 100 for k in range(LS.MIN_POOL)]), LS.MIN_POOL, "onceki_sinyaller"))
        self.assertEqual(LS.upper_tercile([k / 100 for k in range(LS.MIN_POOL)]),
                         LV.tercile_cuts([k / 100 for k in range(LS.MIN_POOL)])[1])

    def test_small_pool_carries_previous_and_cut_is_immutable(self):
        c = conn()
        LS.record(c, "A", "long", DEC_2026 + 1, {"sup_atr": 0.1}, 1)
        self.assertEqual(LS.cut_for(c, "2027-01", 2), LS.FIRST_CUT)
        self.assertEqual(c.execute("SELECT source FROM level_cuts WHERE month='2027-01'").fetchone()[0], "onceki_ay")
        for k in range(LS.MIN_POOL):
            LS.record(c, f"S{k}", "long", DEC_2026 + 10 + k, {"sup_atr": 0.0}, 3)
        self.assertEqual(LS.cut_for(c, "2027-01", 4), LS.FIRST_CUT)   # yazilan esik sonradan degismez


class TestEngine(unittest.TestCase):
    def harness(self, **kw):
        from tests.test_supertrend import StHarness
        base = dict(risk_mode="fixed", fixed_margin_usdt=300.0, tp_roi_pct=10.0, sl_roi_pct=7.0, sl_loss_usdt=21.0,
                    max_daily_loss_usdt=200.0, max_open_positions=9, paper_start_equity=3000.0)
        base.update(kw)
        return StHarness(**base)

    def test_signal_recorded_trade_unchanged(self):
        h = self.harness()
        self.assertTrue(h.eng.level_shadow_on)
        h.eng.run_cycle()
        t = h.st.open_trades()
        self.assertEqual(len(t), 1)
        rows = h.st.conn.execute("SELECT symbol, side, bar_ts, keep FROM level_shadow").fetchall()
        self.assertEqual([(r[0], r[1], r[2]) for r in rows], [(t[0].symbol, t[0].side, t[0].opened_bar_ts)])
        self.assertEqual(h.broker.equity(), 3000.0)

    def test_failure_never_blocks_trade(self):
        h = self.harness()
        orig_m, orig_r = LS.measure, LS.record
        LS.measure = LS.record = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bozuk"))
        try:
            h.eng.run_cycle()
        finally:
            LS.measure, LS.record = orig_m, orig_r
        self.assertEqual(len(h.st.open_trades()), 1)
        self.assertNotIn("<b>Hata</b>", h.tg.texts())

    def test_disabled_outside_user_scheme(self):
        self.assertFalse(self.harness(risk_mode="risk").eng.level_shadow_on)


class TestReport(unittest.TestCase):
    def setup(self, keep_pnls, drop_pnls, days):
        from orion.__main__ import REGISTRY
        from orion.lab.registry import Registry
        from bot.storage import Storage
        d = Path(tempfile.mkdtemp())
        st = Storage(d / "bot.sqlite3")
        LS.ensure(st.conn)
        start = DEC_2026
        rows = [(p, 1) for p in keep_pnls] + [(p, 0) for p in drop_pnls]
        for k, (p, keep) in enumerate(rows):
            bt = start + k * H2
            st.conn.execute("INSERT INTO level_shadow(symbol,side,bar_ts,sup_atr,month,cut,keep,logged_ms) "
                            "VALUES(?,?,?,?,?,?,?,?)", (f"S{k}", "long", bt, 0.0, "2026-12", 1.0, keep, start + k))
            st.conn.execute("INSERT INTO trades(mode,exchange,symbol,side,qty,contract_size,entry_price,initial_sl,sl,tp,"
                            "risk_usdt,notional_usdt,opened_at,opened_bar_ts,status,closed_at,pnl_usdt) "
                            "VALUES('paper','binance',?,'long',1,1,1,1,1,1,1,1,?,?,'closed',?,?)",
                            (f"S{k}", start + k + 1, bt, start + k + 9, p))
        st.conn.execute("INSERT INTO level_cuts VALUES('2026-12', 1.0, 0, 'd1', 0)")
        st.conn.commit()
        st.close()
        shutil.copy(REGISTRY, d / "registry.jsonl")
        return d / "bot.sqlite3", Registry(d / "registry.jsonl"), start + days * 86400000

    def test_failed_single_look(self):
        from orion.lab import d4
        path, reg, now = self.setup([-2.0] * 30, [5.0] * 10, 30)
        r = d4.read(path, now_ms=now)
        self.assertEqual((r["keep"]["n"], r["drop"]["n"], r["decision"]), (30, 10, "dustu"))
        self.assertAlmostEqual(r["diff"], -2.0 - (-60 + 50) / 40)
        self.assertIn("KURAL DUSTU", d4.text(r))
        self.assertIn("FAILED", d4.record(reg, r))
        self.assertIn("yeniden yazilmaz", d4.record(reg, r))
        ro = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        with self.assertRaises(sqlite3.OperationalError):
            ro.execute("DELETE FROM level_shadow")

    def test_wait_then_positive_goes_to_human(self):
        from orion.lab import d4
        path, reg, now = self.setup([3.0] * 30, [-5.0] * 10, 10)
        self.assertIn("kayda yazilmadi", d4.record(reg, d4.read(path, now_ms=now)))
        r = d4.read(path, now_ms=now + 20 * 86400000)
        self.assertEqual(r["decision"], "aday_insana")
        self.assertIn("karar insanin", d4.record(reg, r))
        self.assertEqual(reg.get("E030")["status"], "TESTING")
        self.assertIsNone(d4.read(path.parent / "yok.sqlite3"))

    def test_decision_rules(self):
        self.assertIsNone(LS.decision(29, 100, 1.0, 1.0))
        self.assertEqual(LS.decision(30, 28, 1.0, -0.1), "dustu")      # fark > 0 ama TUT zararda
        self.assertEqual(LS.decision(5, 180, 1.0, 1.0), "yetersiz")


if __name__ == "__main__":
    unittest.main()

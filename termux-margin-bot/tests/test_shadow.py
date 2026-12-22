"""Sema deneyi: gercek paper (kullanici semasi) + golge Supertrend (bakiyeye dokunmaz)."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from bot import shadow
from bot.config import Settings
from bot.storage import Storage
from bot.strategy import Strategy

H2 = 7_200_000


def user_cfg(**kw):
    c = Settings()  # varsayilan = kullanici semasi (300$ x 5x, +%20 / -%7 ROI, 9 poz, 3000$)
    c.data_dir = Path(tempfile.mkdtemp())
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def sig(sym="AAA/USDT", side="long", sl_dist=2.0, bar=10 * H2, sl_pct=None):
    return NS(symbol=sym, bar_ts=bar, close=100.0, st_dir=1 if side == "long" else -1, st_line=97.0, atr=1.0,
              signal=NS(symbol=sym, side=side, sl_dist=sl_dist, sl_pct=sl_dist if sl_pct is None else sl_pct))


def bar(sym="AAA/USDT", d=1, close=101.0, st_line=98.0, bar_ts=11 * H2):
    return NS(symbol=sym, bar_ts=bar_ts, close=close, st_dir=d, st_line=st_line, atr=1.0, signal=None)


class Book:
    def __init__(self, book="st", storage=None, **kw):
        self.cfg = user_cfg(**kw)
        self.st = storage or Storage(self.cfg.data_dir / "bot.sqlite3")
        self.px = {"AAA/USDT": 100.0}
        self.candles = []
        self.t = 1_000_000.0
        mi = NS(contract_size=1.0, amount_to_precision=lambda x: round(x, 6), min_amount=None, min_cost=5.0)
        self.b = shadow.ShadowBook(self.cfg, self.st, Strategy(self.cfg), price=lambda s: self.px.get(s, 100.0),
                                   market_info=lambda s: mi, candles_1m=lambda s, since: self.candles,
                                   now=lambda: self.t, book=book)

    def rows(self, status=None):
        q = "SELECT * FROM shadow_trades" + (" WHERE status=?" if status else "") + " ORDER BY id"
        return self.st.conn.execute(q, (status,) if status else ()).fetchall()


class TestShadowBook(unittest.TestCase):
    def test_entry_sizing_same_risk(self):
        k = Book()
        k.b.on_signal(sig())
        r = k.rows("open")[0]
        self.assertAlmostEqual(r["entry"], 100.0 * 1.0005)        # aleyhte kayma
        self.assertAlmostEqual(r["entry"] - r["sl"], 2.0)          # sinyalin Supertrend stopu
        loss = (r["entry"] - r["sl"]) * r["qty"] + r["entry"] * r["qty"] * (2 * 0.0006 + 0.0005)
        self.assertAlmostEqual(loss, 21.0, delta=0.05)              # risk = gercek semanin stopu (21$)
        self.assertLessEqual(r["entry"] * r["qty"], 1500.0 + 1e-6)  # nominal tavan 300 x 5

    def test_one_per_symbol_and_cap(self):
        k = Book(max_open_positions=2)
        for s in ("A/USDT", "A/USDT", "B/USDT", "C/USDT"):
            k.b.on_signal(sig(sym=s))
        self.assertEqual([r["symbol"] for r in k.rows("open")], ["A/USDT", "B/USDT"])

    def test_st_flip_and_trailing(self):
        k = Book()
        k.b.on_signal(sig())
        k.b.on_analysis(bar(st_line=99.5))  # ayni yon: stop lehte tasinir (ST 99.5 - 1 ATR = 98.5)
        self.assertAlmostEqual(k.rows("open")[0]["sl"], 98.5)
        k.b.on_analysis(bar(st_line=95.0, bar_ts=12 * H2))  # aleyhte: stop GERI gitmez
        self.assertAlmostEqual(k.rows("open")[0]["sl"], 98.5)
        k.b.on_analysis(bar(d=-1, close=104.0, bar_ts=13 * H2))  # ST dondu -> kapanis
        r = k.rows("closed")[0]
        self.assertEqual(r["reason"], "ST-DONUS")
        self.assertAlmostEqual(r["exit"], 104.0 * (1 - 0.0005))
        exp = (r["exit"] - r["entry"]) * r["qty"] - (r["entry"] + r["exit"]) * r["qty"] * 0.0006
        self.assertAlmostEqual(r["pnl"], exp)
        # Ayni mumda kapanan coinde ters yone aninda giris yok (backtest ile ayni)
        k.b.on_signal(sig(side="short", bar=13 * H2))
        self.assertEqual(k.rows("open"), [])

    def test_signal_bar_not_managed(self):
        k = Book()
        k.b.on_signal(sig())
        k.b.on_analysis(bar(d=-1, bar_ts=10 * H2))  # sinyal mumunun kendisi: dokunulmaz
        self.assertEqual(len(k.rows("open")), 1)

    def test_stop_by_minute_candles(self):
        k = Book()
        k.b.on_signal(sig())
        r = k.rows("open")[0]
        t0 = r["entry_ts"]
        k.candles = [[t0, 100, 100.5, 99.5, 100, 1], [t0 + 60_000, 100, 100.2, r["sl"] - 0.1, 99, 1]]
        k.t += 61
        k.b.check_stops()
        c = k.rows("closed")[0]
        self.assertEqual(c["reason"], "SL")
        self.assertAlmostEqual(c["exit"], r["sl"] * (1 - 0.0005))
        self.assertAlmostEqual(c["pnl"], -21.0, delta=0.1)

    def test_trailing_stop_reason(self):
        k = Book()
        k.b.on_signal(sig())
        k.b.on_analysis(bar(st_line=99.5))
        t0 = k.rows("open")[0]["entry_ts"]
        k.candles = [[t0 + 600_000, 99, 99, 98.0, 98.2, 1], [t0 + 660_000, 98, 98, 98, 98, 1]]
        k.t += 61
        k.b.check_stops()
        self.assertEqual(k.rows("closed")[0]["reason"], "IZ-STOP")

    def test_check_throttled_and_errors_swallowed(self):
        k = Book()
        k.b.on_signal(sig())
        k.b.candles_1m = lambda s, since: (_ for _ in ()).throw(RuntimeError("ag yok"))
        k.t += 61
        k.b.check_stops()  # hata yutulur, pozisyon acik kalir
        self.assertEqual(len(k.rows("open")), 1)

    def test_no_free_margin_no_entry(self):
        k = Book(paper_start_equity=0.0)  # golge bakiyede bos marjin yok
        k.b.on_signal(sig())
        self.assertEqual(k.rows(), [])


class TestRealStMode(unittest.TestCase):
    """R5 (E024): botun gercek Supertrend modu ayri golge defter; stop > MAX_SL_PCT sinyal yok sayilir."""

    def test_wide_stop_skipped_only_in_real_book(self):
        k = Book(book=shadow.BOOK_REAL)
        k.b.on_signal(sig(sl_dist=7.0, sl_pct=7.0))            # %7 > %6: gercek ST modunda sinyal olusmaz
        self.assertEqual(k.rows(), [])
        k.b.on_signal(sig(sym="BBB/USDT", sl_dist=5.0, sl_pct=5.0))
        self.assertEqual([(r["symbol"], r["book"]) for r in k.rows()], [("BBB/USDT", shadow.BOOK_REAL)])
        a = Book()
        a.b.on_signal(sig(sl_dist=7.0, sl_pct=7.0))            # eski defter tum sinyalleri izler
        self.assertEqual([r["book"] for r in a.rows()], ["st"])

    def test_books_are_independent(self):
        a = Book(max_open_positions=1)
        r = shadow.ShadowBook(a.cfg, a.st, Strategy(a.cfg), price=lambda s: 100.0, market_info=a.b.market_info,
                              candles_1m=lambda s, since: [], now=lambda: a.t, book=shadow.BOOK_REAL)
        a.b.on_signal(sig(sym="WIDE/USDT", sl_dist=7.0, sl_pct=7.0))   # st defterinin tek slotu dolar
        r.on_signal(sig(sym="WIDE/USDT", sl_dist=7.0, sl_pct=7.0))
        a.b.on_signal(sig(sym="OK/USDT", sl_dist=2.0))
        r.on_signal(sig(sym="OK/USDT", sl_dist=2.0))
        got = sorted((x["book"], x["symbol"]) for x in a.rows("open"))
        self.assertEqual(got, [("st", "WIDE/USDT"), (shadow.BOOK_REAL, "OK/USDT")])
        # stop ve 2s yonetimi yalnizca kendi defterinin islemini kapatir
        a.candles = [[a.t * 1000, 100, 100, 97.0, 98, 1]]
        a.b.last_check = r.last_check = 0
        r.candles_1m = lambda s, since: a.candles
        r.check_stops()
        self.assertEqual(sorted((x["book"], x["status"]) for x in a.rows()),
                         [("st", "open"), (shadow.BOOK_REAL, "closed")])
        self.assertNotEqual(a.st.get(shadow.START_KEY), None)
        self.assertNotEqual(a.st.get(shadow.start_key(shadow.BOOK_REAL)), None)

    def test_old_table_migrated(self):
        import sqlite3
        cfg = user_cfg()
        conn = sqlite3.connect(cfg.data_dir / "bot.sqlite3")
        conn.executescript(shadow.SCHEMA.replace("    book        TEXT NOT NULL DEFAULT 'st',\n", "").split("CREATE INDEX")[0])
        conn.execute("INSERT INTO shadow_trades(symbol,side,bar_ts,entry_ts,entry,qty,sl,initial_sl,status) "
                     "VALUES('X/USDT','long',0,1,1,1,1,1,'open')")
        conn.commit()
        cols = [r[1] for r in conn.execute("PRAGMA table_info(shadow_trades)")]
        self.assertNotIn("book", cols)
        shadow.ensure(conn)
        self.assertEqual(conn.execute("SELECT book FROM shadow_trades").fetchall(), [("st",)])
        shadow.ensure(conn)                                     # ikinci kez sorunsuz

    def test_r5_report_and_decision(self):
        k = Book()
        self.assertIsNone(shadow.report(k.st.conn)["r5"])      # gercek ST defteri baslamadan R5 yok
        Book(book=shadow.BOOK_REAL, storage=k.st)
        start = k.st.get(shadow.start_key(shadow.BOOK_REAL))
        conn = k.st.conn
        for pnl in (-21.0, 60.0):
            conn.execute("INSERT INTO trades(mode,exchange,symbol,side,qty,contract_size,entry_price,initial_sl,sl,tp,"
                         "risk_usdt,notional_usdt,opened_at,opened_bar_ts,status,closed_at,pnl_usdt) "
                         "VALUES('paper','binance','X/USDT','long',1,1,1,1,1,1,1,1,?,0,'closed',?,?)",
                         (start + 1, start + 5, pnl))
        for p in [10.0] * 30:
            conn.execute("INSERT INTO shadow_trades(book,symbol,side,bar_ts,entry_ts,entry,qty,sl,initial_sl,status,"
                         "exit_ts,pnl) VALUES(?,'X/USDT','long',0,?,1,1,1,1,'closed',?,?)",
                         (shadow.BOOK_REAL, start + 1, start + 9, p))
        conn.execute("INSERT INTO shadow_trades(book,symbol,side,bar_ts,entry_ts,entry,qty,sl,initial_sl,status,exit_ts,"
                     "pnl) VALUES('st','X/USDT','long',0,1,1,1,1,1,'closed',1,-500)")
        conn.commit()
        day = 86_400_000
        rep = shadow.report(conn, now_ms=start + 10 * day)
        names = [r["name"] for r in rep["rows"]]
        self.assertEqual(names, [shadow.NAME_REAL, shadow.NAME_SHADOW, shadow.NAME_REAL_ST])
        r5 = rep["r5"]
        self.assertEqual((r5["real"]["n"], r5["real"]["net"], r5["shadow"]["n"], r5["shadow"]["net"]), (2, 39.0, 30, 300.0))
        self.assertEqual(r5["diff"], 261.0)
        self.assertEqual(r5["decision"], None)                  # 28 gun dolmadi: karar yok
        self.assertEqual(shadow.r5_decision(30, 28, 261.0), "aday_insana")
        self.assertEqual(shadow.r5_decision(30, 28, 0.0), "dustu")
        self.assertEqual(shadow.r5_decision(29, 200, 5.0), "yetersiz")
        self.assertIsNone(shadow.r5_decision(29, 100, 5.0))
        self.assertEqual(shadow.report(conn, now_ms=start + 28 * day)["r5"]["decision"], "aday_insana")
        txt = shadow.report_text(shadow.report(conn, now_ms=start + 10 * day), ts_str=str)
        self.assertIn(shadow.NAME_REAL_ST, txt)
        self.assertIn("R5", txt)
        self.assertIn("30/30", txt)


class TestReport(unittest.TestCase):
    def test_side_by_side(self):
        k = Book()
        start = k.st.get(shadow.START_KEY)
        conn = k.st.conn
        for pnl, opened in ((60.0, start + 1), (-21.0, start + 2), (-21.0, start + 3), (5.0, start - 10)):
            conn.execute("INSERT INTO trades(mode,exchange,symbol,side,qty,contract_size,entry_price,initial_sl,sl,tp,"
                         "risk_usdt,notional_usdt,opened_at,opened_bar_ts,status,closed_at,pnl_usdt) "
                         "VALUES('paper','binance','X/USDT','long',1,1,1,1,1,1,1,1,?,0,'closed',?,?)",
                         (opened, opened + 5, pnl))
        for p in (-21.0, 40.0):
            conn.execute("INSERT INTO shadow_trades(symbol,side,bar_ts,entry_ts,entry,qty,sl,initial_sl,status,exit_ts,"
                         "pnl) VALUES('X/USDT','long',0,1,1,1,1,1,'closed',1,?)", (p,))
        conn.commit()
        rep = shadow.report(conn)
        real, sh = rep["rows"]
        self.assertEqual((real["n"], real["net"], real["max_loss_streak"], real["max_dd"]), (3, 18.0, 2, 42.0))
        self.assertEqual((sh["n"], sh["net"], sh["win_pct"]), (2, 19.0, 50.0))
        self.assertFalse(real["enough"])
        txt = shadow.report_text(rep, ts_str=str)
        self.assertIn(shadow.NAME_REAL, txt)
        self.assertIn(shadow.NAME_SHADOW, txt)
        self.assertIn("az ornek", txt)

    def test_missing_table_and_live(self):
        import sqlite3
        self.assertFalse(shadow.report(sqlite3.connect(":memory:"))["active"])
        self.assertIn("Canli modda kapali", shadow.report_text({}, live=True))


class TestPanel(unittest.TestCase):
    def test_experiment_endpoint(self):
        from dashboard.api import DashboardAPI
        k = Book()
        k.b.on_signal(sig())
        d = DashboardAPI(k.cfg, None, db_path=k.cfg.data_dir / "bot.sqlite3").experiment()
        self.assertEqual(d["kind"], "simulated")
        self.assertTrue(d["data"]["active"])
        self.assertEqual([r["open"] for r in d["data"]["rows"]], [0, 1])
        Book(book=shadow.BOOK_REAL, storage=k.st)
        d = DashboardAPI(k.cfg, None, db_path=k.cfg.data_dir / "bot.sqlite3").experiment()
        self.assertEqual([r["open"] for r in d["data"]["rows"]], [0, 1, 0])
        self.assertEqual(d["data"]["r5"]["min_n"], 30)
        k.cfg.mode = "live"
        self.assertTrue(DashboardAPI(k.cfg, None, db_path=k.cfg.data_dir / "bot.sqlite3").experiment()["data"]["live"])


class TestEngineIntegration(unittest.TestCase):
    def harness(self, **kw):
        from tests.test_supertrend import StHarness
        base = dict(risk_mode="fixed", fixed_margin_usdt=300.0, tp_roi_pct=20.0, sl_roi_pct=7.0, sl_loss_usdt=21.0,
                    max_daily_loss_usdt=200.0, max_open_positions=9, paper_start_equity=3000.0)
        base.update(kw)
        return StHarness(**base)

    def test_same_signal_real_and_shadow(self):
        h = self.harness()
        self.assertIsNotNone(h.eng.shadow)
        h.eng.run_cycle()
        real = h.st.open_trades()
        sh = h.st.conn.execute("SELECT * FROM shadow_trades WHERE status='open' ORDER BY book").fetchall()
        self.assertEqual(len(real), 1)
        # stop <= %6: ayni sinyal iki defterde de (st = tum sinyaller, st_real = gercek ST modu)
        self.assertEqual([(r["book"], r["symbol"], r["side"]) for r in sh],
                         [(b, real[0].symbol, real[0].side) for b in ("st", shadow.BOOK_REAL)])
        self.assertEqual(h.broker.equity(), 3000.0)  # golge bakiyeye dokunmaz
        h.eng.on_update({"message": {"chat": {"id": h.cfg.telegram_chat_id}, "text": "/karne"}})
        txt = h.tg.sent[-1]["text"]
        self.assertIn("Sema deneyi", txt)
        self.assertIn("Supertrend (golge)", txt)

    def test_engine_runs_both_books(self):
        h = self.harness()
        self.assertIsNotNone(h.eng.shadow_real)
        self.assertEqual(h.eng.shadow_real.book, shadow.BOOK_REAL)
        h.eng.shadow_real.on_signal = lambda an: (_ for _ in ()).throw(RuntimeError("bozuk"))
        h.eng.run_cycle()                                       # biri bozulsa da digeri ve gercek islem surer
        self.assertEqual(len(h.st.open_trades()), 1)
        self.assertEqual(len(h.st.conn.execute("SELECT * FROM shadow_trades WHERE book='st'").fetchall()), 1)
        self.assertIsNone(self.harness(risk_mode="risk").eng.shadow_real)

    def test_shadow_failure_never_blocks_real_trade(self):
        h = self.harness()
        h.eng.shadow.on_signal = lambda an: (_ for _ in ()).throw(RuntimeError("bozuk"))
        h.eng.run_cycle()
        self.assertEqual(len(h.st.open_trades()), 1)
        self.assertNotIn("<b>Hata</b>", h.tg.texts())

    def test_disabled_when_not_applicable(self):
        self.assertIsNone(self.harness(risk_mode="risk").eng.shadow)  # gercek sema zaten Supertrend
        self.assertFalse(shadow.enabled_for(user_cfg(mode="live")))
        self.assertTrue(shadow.enabled_for(user_cfg()))


if __name__ == "__main__":
    unittest.main()


class TestOrionR5(unittest.TestCase):
    """orion golge: salt okunur okuma + tek bakis kaydi (E024)."""

    def setup(self, pnls_shadow, pnls_real, days):
        import shutil
        from orion.lab.registry import Registry
        from orion.__main__ import REGISTRY
        k = Book()
        Book(book=shadow.BOOK_REAL, storage=k.st)
        start = k.st.get(shadow.start_key(shadow.BOOK_REAL))
        conn = k.st.conn
        for p in pnls_real:
            conn.execute("INSERT INTO trades(mode,exchange,symbol,side,qty,contract_size,entry_price,initial_sl,sl,tp,"
                         "risk_usdt,notional_usdt,opened_at,opened_bar_ts,status,closed_at,pnl_usdt) "
                         "VALUES('paper','binance','X/USDT','long',1,1,1,1,1,1,1,1,?,0,'closed',?,?)", (start + 1, start + 5, p))
        for p in pnls_shadow:
            conn.execute("INSERT INTO shadow_trades(book,symbol,side,bar_ts,entry_ts,entry,qty,sl,initial_sl,status,"
                         "exit_ts,pnl) VALUES(?,'X/USDT','long',0,?,1,1,1,1,'closed',?,?)",
                         (shadow.BOOK_REAL, start + 1, start + 9, p))
        conn.commit()
        reg_path = k.cfg.data_dir / "registry.jsonl"
        shutil.copy(REGISTRY, reg_path)
        return k, Registry(reg_path), start + days * shadow.DAY_MS

    def test_read_only_and_single_look(self):
        from orion.lab import shadow5
        k, reg, now = self.setup([-5.0] * 30, [10.0], 30)
        path = k.cfg.data_dir / "bot.sqlite3"
        r5 = shadow5.read(path, now_ms=now)
        self.assertEqual((r5["decision"], r5["diff"]), ("dustu", -160.0))
        self.assertIn("ADAY DUSTU", shadow5.text(r5))
        self.assertIn("FAILED", shadow5.record(reg, r5))
        self.assertEqual(reg.get("E024")["status"], "FAILED")
        self.assertIn("yeniden yazilmaz", shadow5.record(reg, r5))
        import sqlite3
        ro = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        with self.assertRaises(sqlite3.OperationalError):
            ro.execute("DELETE FROM shadow_trades")

    def test_not_ready_and_positive_goes_to_human(self):
        from orion.lab import shadow5
        k, reg, now = self.setup([5.0] * 30, [-10.0], 10)
        r5 = shadow5.read(k.cfg.data_dir / "bot.sqlite3", now_ms=now)
        self.assertIn("kayda yazilmadi", shadow5.record(reg, r5))
        r5 = shadow5.read(k.cfg.data_dir / "bot.sqlite3", now_ms=now + 20 * shadow.DAY_MS)
        self.assertEqual(r5["decision"], "aday_insana")
        self.assertIn("karar insanin", shadow5.record(reg, r5))
        self.assertEqual(reg.get("E024")["status"], "TESTING")
        self.assertIn("zaten kayitli", shadow5.record(reg, r5))
        self.assertIsNone(shadow5.read(k.cfg.data_dir / "yok.sqlite3"))

"""Faz 0 guvenlik duzeltmeleri (docs/YONETICI_PROMPT.md B1-B5): kapatma basarisizken stop yerinde kalir, basarisiz
acil kapatma kaydedilir ve yeniden denenir, tasinan paper stopu gecmis mumlara uygulanmaz, signals tablosu sinirlidir."""
import time
import unittest
from pathlib import Path
from unittest import mock

import ccxt

from bot.engine import Engine
from bot.execution import ExecutionError, PaperBroker
from bot.storage import Storage, Trade
from tests.helpers import FakeMD, FakeTelegram, make_snapshot, settings
from tests.test_execution import FakeExchange, broker, plan
from tests.test_supertrend import StHarness

EXCHANGES = ("binance", "bybit", "okx")
PSYM = "X/USDT:USDT"
MIN = 60_000


class FlakyExchange(FakeExchange):
    """Kapatma emri `fail_close` kez hata verir; `reaches=True` ise emir yine de borsaya ulasmistir."""

    def __init__(self, name, fail_close=0, exc=ccxt.NetworkError, reaches=False, **kw):
        super().__init__(name, **kw)
        self.fail_close, self.exc, self.reaches = fail_close, exc, reaches

    def create_order(self, sym, typ, side, amount, price=None, params={}):
        close = params.get("reduceOnly") and "stopLossPrice" not in params and "takeProfitPrice" not in params
        if close and self.fail_close > 0:
            self.fail_close -= 1
            if self.reaches:
                super().create_order(sym, typ, side, amount, price, params)
            raise self.exc("kapatma hatasi")
        return super().create_order(sym, typ, side, amount, price, params)


def flaky(name, **kw):
    cfg, b = broker(name)
    b.ex = FlakyExchange(name, **kw)
    return cfg, b


def opened(cfg, b, tp=3.0):
    r = b.open_position("X/USDT", "long", plan(cfg, b), 1.5, tp)
    return Trade("live", b.exname, "X/USDT", "long", r["qty"], 1.0, r["entry"], r["sl"], r["sl"], r["tp"], 1.0, 50, 0, 0,
                 sl_order_id=r["sl_order_id"], tp_order_id=r["tp_order_id"])


@mock.patch("bot.execution.time.sleep", lambda *_: None)
class TestLiveClose(unittest.TestCase):
    def test_failed_close_keeps_stop(self):
        for name in EXCHANGES:
            for exc in (ccxt.NetworkError, ccxt.ExchangeError):
                with self.subTest(name=name, exc=exc.__name__):
                    cfg, b = flaky(name, fail_close=1, exc=exc)
                    t = opened(cfg, b)
                    with self.assertRaises(ExecutionError):
                        b.close_position(t)
                    self.assertIn(PSYM, b.ex.positions)
                    self.assertIn(t.sl_order_id, b.ex.open_orders)       # koruma duruyor

    def test_accepted_but_still_open_keeps_stop(self):
        cfg, b = flaky("binance", stuck=True)
        t = opened(cfg, b)
        with self.assertRaises(ExecutionError):
            b.close_position(t)
        self.assertIn(t.sl_order_id, b.ex.open_orders)

    def test_success_closes_before_cancelling(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                cfg, b = flaky(name)
                t = opened(cfg, b)
                n0 = len(b.ex.calls)
                b.close_position(t)
                kinds = [c[0] for c in b.ex.calls[n0:]]
                self.assertLess(kinds.index("create_order"), kinds.index("cancel_order"))
                self.assertEqual((b.ex.positions, b.ex.open_orders), ({}, {}))

    def test_network_error_but_order_reached_counts_as_closed(self):
        cfg, b = flaky("binance", fail_close=1, reaches=True)
        t = opened(cfg, b)
        self.assertEqual(b.close_position(t).exit_reason, "MANUEL")
        self.assertEqual(b.ex.open_orders, {})

    def test_guard_emergency_failure_is_not_reported_closed_and_retries(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                cfg, b = flaky(name)
                t = opened(cfg, b)
                b.ex.open_orders.pop(t.sl_order_id)                      # stop borsada kaybolmus
                b.ex.fail_sl, b.ex.fail_close = 99, 1
                with mock.patch("bot.execution.log"):
                    st = b.check(t)
                self.assertTrue(st.open)
                self.assertIn("KAPATILAMADI", " ".join(st.notes))
                self.assertIn(t.tp_order_id, b.ex.open_orders)           # kalan koruma silinmedi
                st = b.check(t)                                          # 60 sn beklemeden yeniden dener
                self.assertFalse(st.open)
                self.assertEqual(st.exit_reason, "KORUMA")


@mock.patch("bot.execution.time.sleep", lambda *_: None)
class TestOpenEmergency(unittest.TestCase):
    def _engine(self, name, **kw):
        h = StHarness(symbols=("X/USDT",))
        cfg, b = flaky(name, **kw)
        h.eng.broker = b
        h.eng.reconciled = True
        an, _, _ = h.eng.analyze_symbol("X/USDT")
        self.assertIsNotNone(an.signal)
        b.ex.price = an.signal.entry_ref
        b.ex.liq = an.signal.entry_ref * (0.8 if an.signal.side == "long" else 1.2)
        b.ex.fetch_balance = lambda: {"free": {"USDT": 3000.0}, "total": {"USDT": 3000.0}}
        return h, b, an

    def test_failed_emergency_close_is_recorded_and_finished_later(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, an = self._engine(name, fail_sl=99, fail_close=1)
                with mock.patch("bot.execution.log"), mock.patch("bot.engine_trades.log"):
                    t = h.eng.execute(an)
                self.assertIsNotNone(t)
                rows = [x for x in h.st.open_trades() if x.mode == "live"]
                self.assertEqual(len(rows), 1)                           # bot pozisyonu unutmaz
                self.assertIn("KAPATILAMADI", h.tg.texts())
                self.assertNotIn("pozisyon kapatildi", h.tg.texts())
                with mock.patch("bot.engine.log"):
                    h.eng.monitor()
                self.assertEqual(b.ex.positions, {})
                self.assertEqual([x for x in h.st.open_trades() if x.mode == "live"], [])

    def test_failed_safety_check_still_places_a_stop(self):
        h, b, an = self._engine("bybit", margin_mode="cross", fail_close=1)
        with mock.patch("bot.execution.log"), mock.patch("bot.engine_trades.log"):
            t = h.eng.execute(an)
        self.assertIn(t.sl_order_id, b.ex.open_orders)
        with mock.patch("bot.engine.log"):
            h.eng.monitor()                                              # guvensiz pozisyon stoplu diye birakilmaz
        self.assertEqual(b.ex.positions, {})

    def test_successful_emergency_close_is_not_recorded(self):
        h, b, an = self._engine("binance", fail_sl=99)
        with mock.patch("bot.execution.log"), mock.patch("bot.engine_trades.log"):
            self.assertIsNone(h.eng.execute(an))
        self.assertEqual(b.ex.positions, {})
        self.assertEqual([x for x in h.st.open_trades() if x.mode == "live"], [])


@mock.patch("bot.execution.time.sleep", lambda *_: None)
class TestReadErrorAfterEntry(unittest.TestCase):
    def test_position_read_error_does_not_leave_it_without_stop(self):
        cfg, b = flaky("binance")
        orig, n = b.ex.fetch_positions, [0]

        def fetch(syms=None):
            n[0] += 1
            if b.ex.positions and n[0] <= 4:                             # giristen sonraki ilk okumalar hata
                raise ccxt.RequestTimeout("okunamadi")
            return orig(syms)
        b.ex.fetch_positions = fetch
        with mock.patch("bot.execution.log"):
            t = opened(cfg, b)
        self.assertIn(t.sl_order_id, b.ex.open_orders)


class TestPaperMovedStop(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time() * 1000) // MIN * MIN
        cfg = settings(strategy="supertrend")
        self.st = Storage(cfg.data_dir / "p.sqlite3")
        self.addCleanup(self.st.close)
        self.md = FakeMD({"X/USDT": []}, {"X/USDT": make_snapshot(100)}, {"X/USDT": 105.0})
        self.b = PaperBroker(cfg, self.md, self.st)

    def trade(self, side="long"):
        sl = 95.0 if side == "long" else 115.0
        t = Trade("paper", "binance", "X/USDT", side, 1, 1, 105, sl, sl, 0, 5, 105, self.now - 60 * MIN, 0)
        t.meta["paper_checked_ms"] = self.now - 12 * MIN
        return t

    def candles(self, *lohi):
        """(dakika once, dip, tepe)"""
        self.md.minute_candles["X/USDT"] = [[self.now - k * MIN, 105, hi, lo, 105, 1] for k, lo, hi in lohi]

    def move(self, t, sl, mins_ago):
        with mock.patch("bot.execution.time.time", lambda: (self.now - mins_ago * MIN) / 1000 + 5):
            t.sl_order_id = self.b.move_stop(t, sl)
        t.sl = sl

    def test_moved_stop_ignores_older_minutes(self):
        for side, sl, lo, hi in (("long", 101.0, 99, 106), ("short", 109.0, 104, 111)):
            with self.subTest(side=side):
                t = self.trade(side)
                self.candles((10, lo, hi), (5, 104, 106), (1, 104, 106), (0, 104, 106))
                self.move(t, sl, 3)
                self.assertTrue(self.b.check(t).open)

    def test_moved_stop_applies_to_later_minutes(self):
        t = self.trade()
        self.candles((10, 99, 106), (2, 100.5, 106), (0, 104, 106))
        self.move(t, 101.0, 3)
        r = self.b.check(t)
        self.assertFalse(r.open)
        self.assertEqual(r.exit_reason, "IZ-STOP")
        self.assertAlmostEqual(r.exit_price, 101 * (1 - self.b.cfg.slippage_pct / 100))

    def test_old_stop_still_counts_before_the_move(self):
        t = self.trade()
        self.candles((10, 94, 106), (0, 104, 106))
        self.move(t, 101.0, 3)
        r = self.b.check(t)
        self.assertEqual(r.exit_reason, "SL")
        self.assertAlmostEqual(r.exit_price, 95 * (1 - self.b.cfg.slippage_pct / 100))

    def test_two_moves_between_checks(self):
        t = self.trade()
        self.candles((10, 99, 106), (6, 101.5, 106), (1, 104, 106), (0, 104, 106))
        self.move(t, 101.0, 8)
        self.move(t, 103.0, 3)
        self.assertTrue(self.b.check(t).open)
        self.candles((0, 102, 106))
        self.assertFalse(self.b.check(t).open)

    def test_move_history_stays_small(self):
        t = self.trade()
        self.move(t, 101.0, 8)
        self.candles((2, 104, 106), (1, 104, 106))
        self.b.check(t)
        self.assertEqual(t.meta.get("sl_moves", []), [])


class TestSignalsTable(unittest.TestCase):
    def setUp(self):
        self.cfg = settings()
        self.st = Storage(self.cfg.data_dir / "s.sqlite3")
        self.addCleanup(self.st.close)
        self.now = int(time.time() * 1000)

    def add(self, days, side, action):
        self.st.conn.execute("INSERT INTO signals(ts,symbol,side,action,detail) VALUES(?,?,?,?,?)",
                             (self.now - days * 86_400_000, "A/USDT", side, action, "{}"))

    def test_only_old_signalless_analyses_are_removed(self):
        self.add(91, None, "analyzed")
        self.add(89, None, "analyzed")
        self.add(400, "long", "analyzed")
        self.add(400, "long", "opened")
        self.add(400, None, "paper_reset")
        self.assertEqual(self.st.prune_signals(self.now), 1)
        self.assertEqual(self.st.conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0], 4)

    def test_queries_use_indexes(self):
        def qp(q):
            return " ".join(r[3] for r in self.st.conn.execute("EXPLAIN QUERY PLAN " + q))
        self.assertIn("ix_signals_ts", qp("SELECT * FROM signals WHERE ts >= 5"))
        self.assertIn("ix_signals_event", qp("SELECT ts,symbol,side,action,detail FROM signals WHERE action != 'analyzed' "
                                             "ORDER BY id DESC LIMIT 60"))   # panel gunlugu

    def test_heartbeat_prunes_once_a_day(self):
        eng = Engine(self.cfg, tg=FakeTelegram(), md=FakeMD({}, {}, {}), storage=self.st)
        self.add(91, None, "analyzed")
        eng.heartbeat()
        self.assertEqual(self.st.conn.execute("SELECT COUNT(*) FROM signals WHERE side IS NULL").fetchone()[0], 0)
        with mock.patch.object(self.st, "prune_signals", side_effect=RuntimeError("x")) as p, mock.patch("bot.engine_upkeep.log"):
            eng.heartbeat()
            self.assertEqual(p.call_count, 0)
            self.st.set("heartbeat_day", 0)
            eng.heartbeat()                                              # hata ana donguyu dusurmez
            self.assertEqual(p.call_count, 1)


class TestBackButton(unittest.TestCase):
    def test_modal_owns_a_history_entry(self):
        """Davranis Chromium'da denendi; burada baglantinin kaybolmadigi korunur."""
        js = (Path(__file__).resolve().parent.parent / "dashboard/static/app.js").read_text(encoding="utf-8")
        self.assertIn('history.pushState({ modal: true }', js)
        pop = js[js.index('addEventListener("popstate"'):][:600]
        self.assertLess(pop.index("state.modalPop"), pop.index("state.tab"))


if __name__ == "__main__":
    unittest.main()

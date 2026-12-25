"""Ayar degisince acik pozisyonlarin hedefi de guncellenir (kullanici karari 22.12.2026).

Kurallar: yeni hedef, ayni giris ve nominal icin yeni acilan islemin alacagi hedefin aynisi; yalniz sabit
semada ve hedefi olan (tp > 0) islemlerde; ayar degismediyse hicbir sey yapilmaz; simulasyonda degisiklikten
onceki mumlara yeni hedef geriye donuk uygulanmaz; canlida once yeni hedef emri kurulur, sonra eskisi iptal
edilir (pozisyon hedefsiz kalmaz).
"""
import unittest

import ccxt

from bot.execution import PaperBroker
from bot.risk import fixed_tp_frac
from tests.test_execution import broker, plan
from tests.test_parity import Env
from bot.storage import Trade


def expected_tp(cfg, t):
    d = 1 if t.side == "long" else -1
    return t.entry_price * (1 + d * fixed_tp_frac(cfg, t.notional_usdt))


class TestRetargetPaper(unittest.TestCase):
    def setUp(self):
        self.e = Env(risk_mode="fixed", paper_start_equity=1000.0, tp_roi_pct=20.0)
        self.h = self.e.h
        self.assertEqual(len(self.h.st.open_trades()), 3)

    def test_new_trade_formula_is_shared(self):
        for t in self.h.st.open_trades():
            self.assertAlmostEqual(t.tp, expected_tp(self.h.cfg, t), delta=t.entry_price * 1e-4)
            self.assertEqual(t.meta.get("tp_roi_pct"), 20.0)

    def test_retarget_on_setting_change(self):
        old = {t.id: t.tp for t in self.h.st.open_trades()}
        self.h.cfg.tp_roi_pct = 10.0
        n = len(self.h.tg.sent)
        changed = self.h.eng.retarget_open_tps()
        self.assertEqual(changed, 3)
        for t in self.h.st.open_trades():
            self.assertAlmostEqual(t.tp, expected_tp(self.h.cfg, t), delta=t.entry_price * 1e-4)
            self.assertNotAlmostEqual(t.tp, old[t.id], delta=t.entry_price * 1e-4)
            self.assertEqual(t.meta["tp_roi_pct"], 10.0)
            self.assertEqual(t.meta["tp_history"][-1]["from_roi"], 20.0)
            self.assertEqual(t.meta["tp_prev"], old[t.id])
        msg = "\n".join(m["text"] for m in self.h.tg.sent[n:])
        self.assertIn("Hedef güncellendi", msg)
        self.assertIn("%20", msg)
        self.assertIn("%10", msg)
        n = len(self.h.tg.sent)
        self.assertEqual(self.h.eng.retarget_open_tps(), 0)       # ikinci kez: degisiklik yok, mesaj yok
        self.assertEqual(len(self.h.tg.sent), n)

    def test_unchanged_setting_is_noop_even_without_meta(self):
        for t in self.h.st.open_trades():                          # eski islemler: meta yok
            t.meta.pop("tp_roi_pct", None)
            self.h.st.update_trade(t)
        before = [(t.id, t.tp) for t in self.h.st.open_trades()]
        n = len(self.h.tg.sent)
        self.assertEqual(self.h.eng.retarget_open_tps(), 0)
        self.assertEqual([(t.id, t.tp) for t in self.h.st.open_trades()], before)
        self.assertEqual(len(self.h.tg.sent), n)
        self.assertTrue(all(t.meta.get("tp_roi_pct") == 20.0 for t in self.h.st.open_trades()))  # cikarimla yazildi

    def test_trailing_and_other_mode_untouched(self):
        ts = self.h.st.open_trades()
        ts[0].tp = 0.0                                             # supertrend (iz suren) islem
        self.h.st.update_trade(ts[0])
        ts[1].mode = "live"
        self.h.st.update_trade(ts[1])
        self.h.cfg.tp_roi_pct = 10.0
        self.assertEqual(self.h.eng.retarget_open_tps(), 1)
        got = {t.id: t for t in self.h.st.open_trades()}
        self.assertEqual(got[ts[0].id].tp, 0.0)
        self.assertEqual(got[ts[1].id].tp, ts[1].tp)

    def test_lost_order_is_remembered(self):
        """Canli: yeni hedef emrinin yaniti kayboldu. Emrin numarasi (meta.lost_ids) kayda gecer; stop bekcisi onu siler."""
        def lost(t, new_tp):
            t.meta["lost_ids"] = ["mb1"]
            raise ccxt.NetworkError("down")
        self.h.eng.broker.retarget_tp = lost
        self.h.cfg.tp_roi_pct = 10.0
        old = {t.id: t.tp for t in self.h.st.open_trades()}
        self.assertEqual(self.h.eng.retarget_open_tps(), 0)
        self.assertEqual({t.id: t.tp for t in self.h.st.open_trades()}, old)
        self.assertEqual([t.meta["lost_ids"] for t in self.h.st.open_trades()], [["mb1"]] * 3)

    def test_not_in_risk_mode(self):
        self.h.cfg.risk_mode = "risk"
        self.h.cfg.tp_roi_pct = 10.0
        self.assertEqual(self.h.eng.retarget_open_tps(), 0)

    def test_run_calls_retarget_after_reconcile(self):
        import inspect
        from bot.engine import Engine
        src = inspect.getsource(Engine.run)
        self.assertLess(src.index("self.reconcile()"), src.index("self.retarget_open_tps()"))


class TestPaperCheckNoLookback(unittest.TestCase):
    """Yeni hedef yalniz degisiklik anindan sonraki mumlara uygulanir."""

    def trade(self):
        return Trade(mode="paper", exchange="binance", symbol="X/USDT", side="long", qty=1.0, contract_size=1.0,
                     entry_price=100.0, initial_sl=90.0, sl=90.0, tp=105.0, risk_usdt=10.0, notional_usdt=100.0,
                     opened_at=0, opened_bar_ts=0,
                     meta={"tp_prev": 120.0, "tp_since_ms": 120_000, "paper_checked_ms": 0})

    def check(self, candles):
        b = PaperBroker.__new__(PaperBroker)
        b.cfg = type("C", (), {"slippage_pct": 0.05})()

        class Ex:
            def fetch_ohlcv(self, *a, **k):
                return candles
        b.md = type("M", (), {"swap": {"binance": Ex()}})()
        return b.check(self.trade())

    def test_candle_before_change_uses_old_target(self):
        st = self.check([[60_000, 100, 110, 99, 101, 1], [120_000, 101, 104, 100, 103, 1]])
        self.assertTrue(st.open)

    def test_candle_after_change_uses_new_target(self):
        st = self.check([[60_000, 100, 110, 99, 101, 1], [120_000, 101, 106, 100, 103, 1]])
        self.assertEqual(st.exit_reason, "TP")
        self.assertEqual(st.exit_price, 105.0)


class TestRetargetLive(unittest.TestCase):
    def live(self):
        cfg, b = broker("binance")
        p = plan(b.cfg, b, "long")
        r = b.open_position("X/USDT", "long", p, 1.5, 3.0)
        t = Trade(mode="live", exchange="binance", symbol="X/USDT", side="long", qty=r["qty"], contract_size=1.0,
                  entry_price=r["entry"], initial_sl=r["sl"], sl=r["sl"], tp=r["tp"], risk_usdt=1.0,
                  notional_usdt=r["qty"] * r["entry"], opened_at=0, opened_bar_ts=0,
                  sl_order_id=r.get("sl_order_id"), tp_order_id=r.get("tp_order_id"))
        return b, t

    def test_places_new_then_cancels_old(self):
        b, t = self.live()
        self.assertGreater(t.tp, 0)
        old_id = t.tp_order_id
        note = b.retarget_tp(t, t.tp * 0.99)
        calls = [c[0] for c in b.ex.calls]
        i_new = max(i for i, c in enumerate(b.ex.calls) if c[0] == "create_order" and "takeProfitPrice" in c[5])
        i_cancel = max(i for i, c in enumerate(b.ex.calls) if c[0] == "cancel_order")
        self.assertLess(i_new, i_cancel)                                  # once yeni, sonra eski iptal
        self.assertNotIn(old_id, b.ex.open_orders)
        self.assertIn(t.tp_order_id, b.ex.open_orders)
        self.assertNotEqual(t.tp_order_id, old_id)
        self.assertIn("cancel_order", calls)
        self.assertIsNone(note)

    def test_immediate_trigger_leaves_guard_to_take_profit(self):
        b, t = self.live()
        old_id = t.tp_order_id
        real = b.ex.create_order

        def boom(sym, typ, side, amount, price=None, params={}):
            if "takeProfitPrice" in params:
                raise ccxt.InvalidOrder("binance -2021 Order would immediately trigger.")
            return real(sym, typ, side, amount, price, params)
        b.ex.create_order = boom
        note = b.retarget_tp(t, t.tp * 0.9)
        self.assertIsNone(t.tp_order_id)                       # stop bekcisi bir sonraki turda kar alir
        self.assertNotIn(old_id, b.ex.open_orders)
        self.assertIn("geçmiş", note)

    def test_other_error_keeps_old_target(self):
        b, t = self.live()
        old = (t.tp, t.tp_order_id)
        real = b.ex.create_order

        def boom(sym, typ, side, amount, price=None, params={}):
            if "takeProfitPrice" in params:
                raise ccxt.NetworkError("down")
            return real(sym, typ, side, amount, price, params)
        b.ex.create_order = boom
        with self.assertRaises(Exception):
            b.retarget_tp(t, t.tp * 0.9)
        self.assertEqual((t.tp, t.tp_order_id), old)
        self.assertIn(old[1], b.ex.open_orders)

    def test_lost_answer_leaves_one_target(self):
        """Yanit kayboldu ama emir borsaya ulasti: stop bekcisi fazlaligi siler, eski hedef gecerli kalir."""
        b, t = self.live()
        real, old = b.ex.create_order, (t.sl_order_id, t.tp_order_id)

        def lossy(*a, **k):
            real(*a, **k)
            raise ccxt.RequestTimeout("koptu")
        b.ex.create_order = lossy
        with self.assertRaises(ccxt.NetworkError):
            b.retarget_tp(t, t.tp * 0.9)
        self.assertEqual(len(b.ex.open_orders), 3)
        b.ex.create_order = real
        self.assertTrue(b.check(t).open)
        self.assertEqual(set(b.ex.open_orders), set(old))
        self.assertEqual((t.sl_order_id, t.tp_order_id), old)


if __name__ == "__main__":
    unittest.main()

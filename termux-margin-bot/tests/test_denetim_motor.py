"""Denetim D1 (docs/DENETIM_PROMPT.md): yarida kalan tur, telefon saati, tek kayitta kapanis, uzun komutlar, metinler."""
import re
import threading
import time
import types
import unittest
from unittest import mock

import ccxt

from bot import exchanges, fmt, views
from bot.exchanges import MarketData, closed_candles
from bot.risk import RiskReject
from bot.storage import Storage, Trade
from tests.helpers import TF
from tests.test_engine import Harness
from tests.test_supertrend import StHarness

COINS = ("A/USDT", "B/USDT", "C/USDT", "D/USDT", "E/USDT", "F/USDT", "G/USDT", "H/USDT", "I/USDT", "J/USDT")


def fail_after(h, n, exc):
    """Ilk n mum istegi gercek, sonrakiler exc firlatir."""
    real, seen = h.md.ohlcv, []

    def ohlcv(ex, sym, tf, limit=300):
        if sym not in seen:
            seen.append(sym)
        if seen.index(sym) >= n:
            raise exc
        return real(ex, sym, tf, limit)
    h.md.ohlcv = ohlcv
    return lambda: setattr(h.md, "ohlcv", real)


def closed_ago(h, ms):
    """Son 2s mumu ms once kapanmis say (gercek saat 2s izgarasinin neresinde olursa olsun ayni sonuc)."""
    return mock.patch.object(h.eng, "_closed_bar", lambda: int(time.time() * 1000) - TF - ms)


class TestInterruptedTour(unittest.TestCase):
    """Turda bulunan sinyaller tur SONUNDA acilir: tur yarida kalirsa 'mum islendi' isareti kalmamali."""

    def test_network_loss_keeps_found_signals(self):
        h = StHarness(symbols=COINS, max_open_positions=9)
        heal = fail_after(h, 1, ccxt.NetworkError("yok"))
        h.eng.run_cycle()
        self.assertIn("ulaşılamıyor", h.tg.texts())
        self.assertEqual(h.st.open_trades(), [])
        self.assertIsNone(h.st.get("last_bar:A/USDT"))
        heal()
        h.eng.run_cycle()                                        # 2 dk sonraki devam turu
        self.assertIn("A/USDT", {t.symbol for t in h.st.open_trades()})

    def test_unexpected_error_keeps_signals_and_retries_soon(self):
        h = StHarness(symbols=COINS[:3])
        for ago, soon in ((40 * 60_000, False), (60_000, True)):  # 30 dk'dan eski sinyal zaten acilmaz
            h.eng.next_cycle_ms = later = int(time.time() * 1000) + TF   # ana dongu turdan once sonraki mumu yazar
            with mock.patch.object(h.eng, "_dominance_tick", side_effect=RuntimeError("bozuk")), closed_ago(h, ago):
                with self.assertRaises(RuntimeError):
                    h.eng.run_cycle()
            self.assertEqual(h.st.open_trades(), [])
            self.assertAlmostEqual(h.eng.next_cycle_ms, time.time() * 1000 + 120_000 if soon else later, delta=5000)
        h.eng.run_cycle()
        self.assertEqual({t.symbol for t in h.st.open_trades()}, set(COINS[:3]))

    def test_shutdown_keeps_signals_for_the_restart(self):
        h = StHarness(symbols=COINS[:3])
        real = h.md.ohlcv

        def ohlcv(ex, sym, tf, limit=300):
            if sym == "C/USDT":
                h.eng.running = False
            return real(ex, sym, tf, limit)
        h.md.ohlcv = ohlcv
        h.eng.run_cycle()
        self.assertEqual(h.st.open_trades(), [])
        self.assertEqual([h.st.get(f"last_bar:{s}") for s in COINS[:3]], [None] * 3)

    def test_one_bad_signal_does_not_stop_the_others(self):
        h = StHarness(symbols=COINS[:3])
        real = h.eng.handle_signal

        def handle(an, snap, oi):
            if an.symbol == "B/USDT":
                raise KeyError("beklenmeyen")
            return real(an, snap, oi)
        with mock.patch.object(h.eng, "handle_signal", handle):
            h.eng.run_cycle()
        self.assertEqual({t.symbol for t in h.st.open_trades()}, {"A/USDT", "C/USDT"})
        acts = [r["action"] for r in h.st.conn.execute("SELECT action FROM signals WHERE symbol='B/USDT'")]
        self.assertIn("open_failed", acts)

    def test_opened_signal_is_not_opened_again_after_a_late_error(self):
        h = StHarness(symbols=COINS[:2])
        with mock.patch.object(h.eng, "_tol_tick", side_effect=RuntimeError("x")):
            with self.assertRaises(RuntimeError):
                h.eng.run_cycle()
        n = len(h.st.open_trades())
        self.assertEqual(n, 2)
        self.assertIsNotNone(h.st.get("last_bar:A/USDT"))
        h.eng.run_cycle()
        self.assertEqual(len(h.st.open_trades()), n)


class TestPhoneClock(unittest.TestCase):
    def tour(self, h):
        n = []
        with mock.patch.object(h.eng, "_tour", lambda cand: n.append(1)), closed_ago(h, 60_000):
            h.eng.run_cycle()
        return len(n)

    def test_wrong_clock_stops_scanning_and_says_so_once(self):
        for ahead, word in ((600.0, "ileride"), (-600.0, "geride")):
            h = StHarness()
            h.md.clock_ahead = lambda ex, a=ahead: a
            self.assertEqual((self.tour(h), self.tour(h)), (0, 0))
            txt = h.tg.texts()
            self.assertEqual(txt.count("saati yanlış"), 1)
            self.assertIn(word, txt)
            h.md.clock_ahead = lambda ex: None                   # borsa saati okunamadi: hala yanlis say
            self.assertEqual(self.tour(h), 0)
            h.md.clock_ahead = lambda ex: 3.0
            self.assertEqual(self.tour(h), 1)
            self.assertIn("düzeldi", h.tg.texts())

    def test_unknown_exchange_clock_does_not_block(self):
        h = StHarness()
        h.md.clock_ahead = lambda ex: None
        self.assertEqual(self.tour(h), 1)

    def test_slightly_fast_clock_waits_for_the_real_close(self):
        h = StHarness()
        bar, tours = 1_700_000_000_000 // TF * TF, []
        with mock.patch("bot.engine_cycle.now_ms", lambda: bar + 20_000), \
                mock.patch.object(h.eng, "_tour", lambda cand: tours.append(1)):   # telefona gore 20 sn once kapandi
            h.md.clock_ahead = lambda ex: 30.0                                      # gercekte 10 sn var
            h.eng.run_cycle()
            self.assertEqual((tours, h.eng.next_cycle_ms), ([], bar + 20_000 + 10_000 + 2000))
            h.md.clock_ahead = lambda ex: 15.0
            h.eng.run_cycle()
            self.assertEqual(tours, [1])

    def test_clock_offset_measure(self):
        md = MarketData.__new__(MarketData)
        now = [1000.0]

        def fetch():
            now[0] += 2                                          # istek 2 sn surdu
            return srv[0] * 1000
        md.swap = {"binance": types.SimpleNamespace(fetch_time=fetch)}
        with mock.patch("time.time", lambda: now[0]):
            srv = [now[0] + 1]
            self.assertEqual(md.clock_ahead("binance"), 0.0)     # istek suresi icinde: sapma yok
            srv = [now[0] - 100]
            self.assertEqual(md.clock_ahead("binance"), 100)
            srv = [now[0] + 102]
            self.assertEqual(md.clock_ahead("binance"), -100)
            md.swap = {"binance": types.SimpleNamespace(fetch_time=mock.Mock(side_effect=ccxt.NetworkError("x")))}
            with self.assertLogs("bot.exchanges", "WARNING"):
                self.assertIsNone(md.clock_ahead("binance"))

    def test_clock_set_back_does_not_freeze_monitoring_or_expiry(self):
        h = Harness()
        h.eng.run_cycle()
        h.eng.last_monitor = time.time() + 86_400                # saat 1 gun geri alinmis
        with mock.patch.object(h.eng, "monitor") as m:
            h.eng.monitor_tick()
        m.assert_called_once()
        for p in h.eng.pending.values():
            p["created"] = time.time() + 86_400
        h.eng.expire_pending()
        self.assertEqual(h.eng.pending, {})


class TestCandleRequestedBeforeClose(unittest.TestCase):
    def test_running_candle_fetched_early_is_not_closed(self):
        """Mum kapanmadan cekilip kapanistan sonra okunan onbellek: son satir hala yarim mumdur."""
        md = MarketData.__new__(MarketData)
        bar = 1_700_000_000_000 // TF * TF
        rows = [[bar - k * TF, 1, 1, 1, 1, 1] for k in range(5, -1, -1)]
        now = [bar + TF - 1000]
        ex = types.SimpleNamespace(markets={"X/USDT:USDT": {}}, id="binance", options={"defaultType": "swap"},
                                   parse_timeframe=lambda tf: TF // 1000, milliseconds=lambda: now[0],
                                   fetch_ohlcv=lambda *a, **k: (now.__setitem__(0, bar + TF + 3000), rows)[1])
        md.swap, md._loaded, md._candles, md._asof, md._prefetched = {"binance": ex}, {}, {}, {}, {}
        with mock.patch("time.time", lambda: now[0] / 1000), mock.patch.object(md, "_ensure"):
            got = md.ohlcv("binance", "X/USDT", "2h", 6)
            at = exchanges.asof(md, "binance", "X/USDT", "2h")
        self.assertLess(at, bar + TF)
        self.assertEqual(closed_candles(got, TF, at)[-1][0], bar - TF)
        self.assertEqual(closed_candles(got, TF, bar + TF + 3000)[-1][0], bar)   # asof olmasaydi yarim mum gecerdi


class TestCloseIsOneRecord(unittest.TestCase):
    def test_trade_and_balance_saved_together(self):
        h = Harness(auto=True)
        h.eng.run_cycle()
        t = h.st.open_trades()[0]
        eq = h.broker.equity()
        h.minute(t.sl, t.sl * 0.99, t.sl)
        with mock.patch.object(h.broker, "on_closed", side_effect=RuntimeError("surec oldu")), \
                self.assertLogs("bot.engine", "ERROR"):
            h.eng.monitor()
        other = Storage(h.cfg.data_dir / "e.sqlite3")            # diskte ne var
        self.addCleanup(other.close)
        self.assertEqual(len(other.open_trades()), 1)
        h.eng.monitor()                                          # sonraki izleme ikisini birden yazar
        self.assertEqual(other.open_trades(), [])
        pnl = other.closed_trades()[0].pnl_usdt
        self.assertAlmostEqual(h.broker.equity(), eq + pnl)

    def test_writes_after_a_rollback_are_saved_normally(self):
        h = Harness()
        with self.assertRaises(ValueError):
            with h.st.atomic():
                h.st.set("a", 1)
                raise ValueError
        h.st.set("b", 2)
        other = Storage(h.cfg.data_dir / "e.sqlite3")
        self.addCleanup(other.close)
        self.assertEqual((other.get("a"), other.get("b")), (None, 2))


class TestMonitoringIsPerTrade(unittest.TestCase):
    def test_one_trade_that_cannot_be_closed_does_not_block_the_rest(self):
        h = StHarness(symbols=COINS[:3])
        h.eng.run_cycle()
        self.assertEqual(len(h.st.open_trades()), 3)
        ts = int(time.time() * 1000) + 60_000
        for t in h.st.open_trades():                             # hepsinin stopu vuruldu
            h.md.minute_candles[t.symbol] = [[ts, t.sl, t.sl * 1.01, t.sl * 0.99, t.sl, 1]]
        real = h.broker.fee_for
        with mock.patch.object(h.broker, "fee_for", lambda t, px: 1 / 0 if t.symbol == "A/USDT" else real(t, px)), \
                self.assertLogs("bot.engine", "ERROR"):
            h.eng.monitor()
        self.assertEqual([t.symbol for t in h.st.open_trades()], ["A/USDT"])
        h.eng.monitor()
        self.assertEqual(h.st.open_trades(), [])


class TestAnswersNeverLost(unittest.TestCase):
    def test_button_error_is_answered(self):
        h = Harness()
        h.eng._last_err_notice = time.time()                     # genel hata bildirimi kisitli
        with mock.patch.object(h.eng, "on_callback", side_effect=RuntimeError("bozuk")), self.assertLogs("bot.engine", "ERROR"):
            h.press("open:1")
        self.assertIn("bozuk", h.tg.texts())

    def test_panel_gets_its_answer_even_if_logging_fails(self):
        h = Harness()
        item = {"action": "pause", "args": {}, "event": threading.Event(), "result": None}
        h.eng.commands.put(item)
        with mock.patch.object(h.st, "log_signal", side_effect=RuntimeError("disk dolu")), self.assertLogs("bot.engine", "WARNING"):
            h.eng.process_commands()
        self.assertTrue(item["event"].is_set())
        self.assertTrue(item["result"]["ok"])

    def test_panel_messages_have_no_html_codes(self):
        h = Harness()
        item = {"action": "pause", "args": {}, "event": threading.Event(), "result": None}
        h.eng.commands.put(item)

        def run(a, b):
            h.eng.notify("<b>stop</b> &lt; giriş &amp; hedef")
            return True, "tamam"
        with mock.patch.object(h.eng, "_run_command", run):
            h.eng.process_commands()
        self.assertEqual(item["result"]["messages"], ["stop < giriş & hedef"])

    def test_late_approval_updates_the_message(self):
        h = Harness()
        h.eng.run_cycle()
        pid = next(iter(h.eng.pending))
        h.eng.pending[pid]["created"] -= h.cfg.confirm_timeout_min * 60 + 5
        edits = []
        with mock.patch.object(h.tg, "edit", lambda mid, text, **k: edits.append(text)):
            h.press(f"open:{pid}")
        self.assertEqual(h.st.open_trades(), [])
        self.assertTrue(edits and "süresi doldu" in edits[-1])

    def test_close_menu_time_starts_when_shown(self):
        """27 pozisyonun fiyati yavas agda dakikalar surebilir; tuslar gosterildigi anda suresi dolmus olmamali."""
        h = Harness(auto=True)
        h.eng.run_cycle()
        real, t0, skew = h.broker.last_price, time.time(), [0.0]

        def slow(sym):
            skew[0] += h.eng.CLOSE_CONFIRM_SEC + 60
            return real(sym)
        with mock.patch.object(h.broker, "last_price", slow), mock.patch("time.time", lambda: t0 + skew[0]):
            h.cmd("/kapat")
            nonce = next(iter(h.eng.pending_close))
            h.press(f"close:{nonce}:{h.st.open_trades()[0].id}")
        self.assertEqual(h.st.open_trades(), [])


class TestLongCommands(unittest.TestCase):
    def test_backtest_on_a_long_list_asks_for_a_coin(self):
        h = StHarness(symbols=COINS)
        with mock.patch("bot.backtest.backtest_symbol") as bt:
            h.eng.cmd_backtest([])
            h.eng.cmd_backtest(["90"])
        bt.assert_not_called()
        self.assertIn("Hangi coin", h.tg.texts())

    def test_backtest_and_analysis_know_binance_names(self):
        """Kullanici 'pepe' yazar, kontratin adi 1000PEPE; coinin borsasi EXEC_EXCHANGE olmayabilir."""
        h = Harness()
        h.eng.venues.resolve = lambda n: {"pepe": "1000PEPE/USDT", "ABC": "ABC/USDT"}.get(n)
        h.eng.venues.venue = lambda s: "okx" if s == "ABC/USDT" else "binance"
        got = []
        with mock.patch("bot.backtest.backtest_symbol", lambda cfg, ex, sym, days: got.append((ex, sym, days)) or ["ok"]):
            h.eng.cmd_backtest(["pepe", "ABC", "eth", "90"])
        self.assertEqual([g[1] for g in got], ["1000PEPE/USDT", "ABC/USDT", "ETH/USDT"])
        self.assertIs(got[1][0], h.md.swap["okx"])
        self.assertEqual({g[2] for g in got}, {90})
        with mock.patch.object(h.eng, "analyze_symbol", side_effect=lambda s, **k: got.append(s) or (_ for _ in ()).throw(ValueError(s))):
            h.eng.cmd_analiz(["pepe"])
        self.assertEqual(got[-1], "1000PEPE/USDT")

    def test_monitoring_and_close_buttons_work_during_a_long_analysis(self):
        h = StHarness(symbols=COINS[:4])
        with mock.patch.object(h.eng, "monitor_tick") as mon, mock.patch.object(h.eng, "poll_quick") as quick, \
                mock.patch.object(h.eng, "process_urgent_commands") as urgent:
            h.eng.cmd_analiz([])
        self.assertEqual((mon.call_count, quick.call_count, urgent.call_count), (4, 4, 4))

    def test_analysis_gives_up_when_exchange_is_down(self):
        h = StHarness(symbols=COINS)
        n = []
        h.md.ohlcv = lambda *a, **k: n.append(1) or (_ for _ in ()).throw(ccxt.RequestTimeout("yok"))
        h.eng.cmd_analiz([])
        self.assertEqual(len(n), 8)
        self.assertIn("ulaşılamıyor", h.tg.texts())


class TestHonestTexts(unittest.TestCase):
    def test_open_interest_is_compared_only_with_a_recent_reading(self):
        """Olcum yalniz sinyalde alinir: onceki kayit gunler oncesindense "OI %+40: teyit" yazilmaz."""
        h = StHarness(symbols=["BTC/USDT"])
        snap = h.md.snapshot("BTC/USDT")
        tf = h.cfg.timeframe_ms
        for ago, seen in ((tf * 36, False), (2 * tf + 1, False), (2 * tf, True), (tf // 2 + 1, True), (tf // 2, False)):
            h.st.conn.execute("DELETE FROM oi_snapshots")
            h.st.add_oi("BTC/USDT", snap.ts - ago, snap.oi_total / 1.4)
            with mock.patch.object(h.md, "snapshot", return_value=snap):
                an, _snap, chg = h.eng.analyze_symbol("BTC/USDT")
            self.assertEqual(chg is not None, seen, ago)
            self.assertEqual(any("OI %" in n for n in an.notes), seen, ago)

    def test_simulation_never_claims_orders_on_the_exchange(self):
        h = Harness(auto=True)
        h.eng.run_cycle()
        for c in ("/dur", "/devam", "/ayarlar", "/pozisyon"):
            h.cmd(c)
        h.eng.emergency_stop(close_all=False)
        txt = h.tg.texts()
        self.assertIn("bot izler", txt)
        for bad in ("borsadaki stop", "borsadaki SL", "borsada stop-market", "borsada durur"):
            self.assertNotIn(bad, txt)

    def test_numbers_are_turkish_and_never_scientific(self):
        self.assertEqual([fmt.qty(x) for x in (3_000_000, 0.00012, 1234.5, 12)], ["3.000.000", "0,00012", "1.234,5", "12"])
        with self.assertRaises(RiskReject) as cm:
            raise RiskReject(f"{fmt.num(0.514)}R")
        self.assertEqual(str(cm.exception), "0,51R")

    def test_close_message_r_equals_panel_r(self):
        t = Trade(mode="paper", exchange="binance", symbol="X/USDT", side="long", qty=1, contract_size=1, entry_price=100,
                  initial_sl=95, sl=95, tp=0, risk_usdt=20, notional_usdt=100, opened_at=0, opened_bar_ts=0, status="closed",
                  closed_at=1000, exit_price=90, pnl_usdt=-22, fees_usdt=0.1, exit_reason="SL", id=1)
        m = re.search(r"([−-]?\d+,\d+)R", fmt.trade_close_text(t))
        self.assertEqual(m[1].replace("−", "-"), fmt.num(views.r_mult(t, t.pnl_usdt)).replace("−", "-"))


if __name__ == "__main__":
    unittest.main()

"""S4 haftalik Telegram raporu: saf hesap (views.weekly_report), metin (views.weekly_text), motor (weekly_tick,
/haftalik). Ag yok; gecici dizin."""

import time
import unittest
from datetime import datetime, timezone
from unittest import mock

from bot import backup as B
from bot import views
from bot.engine import COMMANDS, Engine
from bot.storage import Trade
from tests.test_engine import Harness

DAY = 86_400_000
# 21.12.2026 Pazartesi 00:00 UTC
MON = int(datetime(2026, 12, 21, tzinfo=timezone.utc).timestamp() * 1000)
START = MON - 7 * DAY


def tr(pnl, closed_at, sym="X/USDT", mode="paper", risk_mode="risk"):
    return Trade(mode=mode, exchange="binance", symbol=sym, side="long", qty=1.0, contract_size=1.0,
                 entry_price=100.0, initial_sl=95.0, sl=95.0, tp=0.0, risk_usdt=21.0, notional_usdt=500.0,
                 opened_at=closed_at - 3_600_000, opened_bar_ts=closed_at - 3_600_000, status="closed",
                 closed_at=closed_at, exit_price=101.0, pnl_usdt=pnl, fees_usdt=0.5,
                 meta={"risk_mode": risk_mode})


class TestWeeklyReport(unittest.TestCase):
    def setUp(self):
        self.week = [tr(42.0, START + 1 * DAY + 10, "BTC/USDT"), tr(-21.0, START + 2 * DAY, "ETH/USDT"),
                     tr(-21.0, START + 2 * DAY + 5, "SOL/USDT"), tr(10.5, START + 3 * DAY)]
        self.prev = [tr(5.0, START - 2 * DAY), tr(-1.0, START - DAY)]
        self.after = [tr(3.0, MON + 60_000)]
        self.all = self.prev + self.week + self.after

    def rep(self, **kw):
        args = dict(start_ms=START, end_ms=MON, risk_per_trade=21.0, equity_now=10_013.5, max_daily_loss=40.0)
        args.update(kw)
        return views.weekly_report(self.all, **args)

    def test_numbers_match_views_stats(self):
        r = self.rep()
        st = views.stats(self.week)
        self.assertEqual(r["trades"], 4)
        self.assertEqual(r["win_rate"], st["win_rate"])
        self.assertAlmostEqual(r["net"], 10.5)
        self.assertAlmostEqual(r["net_r"], 10.5 / 21.0)
        self.assertAlmostEqual(r["max_dd"], st["max_dd"])
        self.assertAlmostEqual(r["max_dd"], 42.0)
        self.assertEqual((r["best"]["symbol"], r["best"]["pnl"]), ("BTC/USDT", 42.0))
        self.assertEqual((r["worst"]["symbol"], r["worst"]["pnl"]), ("ETH/USDT", -21.0))

    def test_equity_and_prev_week(self):
        r = self.rep()
        self.assertAlmostEqual(r["equity_end"], 10_013.5 - 3.0)       # pencereden sonraki kapanis cikarilir
        self.assertAlmostEqual(r["equity_start"], 10_013.5 - 3.0 - 10.5)
        self.assertEqual(r["prev_trades"], 2)
        self.assertAlmostEqual(r["prev_net"], 4.0)
        self.assertEqual(r["diff_trades"], 2)
        self.assertAlmostEqual(r["diff_net"], 6.5)

    def test_daily_limit_days(self):
        self.assertEqual(self.rep()["daily_limit_days"], 1)             # 2. gun -42 <= -40
        self.assertEqual(self.rep(max_daily_loss=200.0)["daily_limit_days"], 0)

    def test_no_r_without_risk_mode_and_unknowns(self):
        r = self.rep(risk_per_trade=None, equity_now=None, reset_in_window=True)
        self.assertIsNone(r["net_r"])
        self.assertIsNone(r["equity_start"])
        self.assertIsNone(r["equity_end"])
        r = self.rep(equity_now=5000.0, reset_in_window=True)
        self.assertIsNone(r["equity_start"])                            # sifirlama: bas bakiye bilinmez

    def test_empty_week(self):
        r = views.weekly_report([], start_ms=START, end_ms=MON, risk_per_trade=21.0)
        self.assertEqual(r["trades"], 0)
        for k in ("win_rate", "best", "worst", "max_dd", "net_r", "equity_start"):
            self.assertIsNone(r[k], k)
        txt = views.weekly_text(r)
        self.assertIn("Kapanan islem 0", txt)
        self.assertIn("—", txt)
        self.assertNotIn("R)", txt)


class TestWeeklyText(unittest.TestCase):
    def rep(self, **kw):
        trades = [tr(1234.5, START + DAY, "BTC/USDT"), tr(-21.0, START + 2 * DAY, "ETH/USDT")]
        args = dict(start_ms=START, end_ms=MON, risk_per_trade=21.0, equity_now=11_213.5, mode="paper")
        args.update(kw)
        return views.weekly_report(trades, **args)

    def test_turkish_numbers_and_fields(self):
        txt = views.weekly_text(self.rep(drift={"status": "bant", "n": 14}))
        self.assertIn("Haftalik rapor", txt)
        self.assertIn("14.12", txt)
        self.assertIn("20.12", txt)
        self.assertIn("+1.213,50", txt)
        self.assertIn("+57,79R", txt)
        self.assertIn("BTC/USDT +1.234,50", txt)
        self.assertIn("ETH/USDT -21,00", txt)
        self.assertIn("10.000,00", txt)
        self.assertIn("11.213,50", txt)
        self.assertIn("gecmis bandin icinde", txt)
        self.assertIn("Gecmis haftalar kar garantisi degildir; ~1.700 islem olmadan kesin sonuc yok.", txt)
        self.assertTrue(txt.rstrip().endswith("</i>"))

    def test_drift_states(self):
        self.assertIn("yalniz Supertrend modunda", views.weekly_text(self.rep(drift=None)))
        self.assertIn("gecersiz", views.weekly_text(self.rep(drift={"status": "bant", "n": 3}, drift_warn=True)))

    def test_backup_line_only_when_set_up(self):
        self.assertNotIn("orionbak", views.weekly_text(self.rep()))
        txt = views.weekly_text(self.rep(backup_on=True, backup_last_day=MON - DAY))
        self.assertIn("20.12.2026", txt)
        self.assertIn("Bu hafta en yeni .orionbak dosyasini Google Drive'a yukleyin", txt)
        self.assertIn("Son yedek: —", views.weekly_text(self.rep(backup_on=True)))

    def test_extra_sections_hook(self):
        base = views.weekly_text(self.rep())
        self.assertEqual(views.weekly_text(self.rep(), extra_sections=[]), base)
        self.assertEqual(views.weekly_text(self.rep(), extra_sections=["", None]), base)
        txt = views.weekly_text(self.rep(), extra_sections=["⚖️ Golge: ornek"])
        self.assertIn("⚖️ Golge: ornek", txt)
        self.assertTrue(txt.rstrip().endswith("</i>"))                  # uyari hep en sonda

    def test_symbol_escaped(self):
        r = views.weekly_report([tr(1.0, START + DAY, "<X>")], start_ms=START, end_ms=MON)
        self.assertIn("&lt;X&gt;", views.weekly_text(r))


class TestEngineWeekly(unittest.TestCase):
    def sent(self, h):
        return [m for m in h.tg.sent if "Haftalik rapor" in m["text"]]

    def test_monday_once_per_iso_week_silent(self):
        h = Harness()
        h.st.insert_trade(tr(42.0, START + DAY))
        h.st.insert_trade(tr(-21.0, START + 2 * DAY))
        h.st.insert_trade(tr(99.0, START + DAY, mode="live"))           # baska mod sayilmaz
        with mock.patch("bot.engine_upkeep.now_ms", return_value=MON + 5 * 60_000):
            h.eng.weekly_tick()
            h.eng.weekly_tick()
        s = self.sent(h)
        self.assertEqual(len(s), 1)
        self.assertTrue(s[0]["silent"])
        self.assertIn("Kapanan islem 2", s[0]["text"])
        self.assertIn("+21,00", s[0]["text"])                           # DB ile ayni net
        self.assertEqual(h.st.get("weekly:last"), "2026-W52")
        with mock.patch("bot.engine_upkeep.now_ms", return_value=MON + DAY):  # Sali: yok
            h.eng.weekly_tick()
        with mock.patch("bot.engine_upkeep.now_ms", return_value=MON + 7 * DAY + 1000):
            h.eng.weekly_tick()
        self.assertEqual(len(self.sent(h)), 2)

    def test_not_monday_nothing(self):
        h = Harness()
        with mock.patch("bot.engine_upkeep.now_ms", return_value=MON - DAY):
            h.eng.weekly_tick()
        self.assertEqual(self.sent(h), [])

    def test_error_only_logged(self):
        h = Harness()
        with mock.patch("bot.engine_upkeep.now_ms", return_value=MON), \
                mock.patch("bot.views.weekly_report", side_effect=RuntimeError("x")), \
                self.assertLogs("bot.engine", level="WARNING"):
            h.eng.weekly_tick()
        self.assertEqual(self.sent(h), [])

    def test_extra_hook_failure_does_not_break(self):
        h = Harness()
        h.eng.weekly_extra = [lambda eng: "EK BOLUM", lambda eng: 1 / 0]
        with mock.patch("bot.engine_upkeep.now_ms", return_value=MON):
            h.eng.weekly_tick()
        self.assertIn("EK BOLUM", self.sent(h)[0]["text"])

    def test_command_quick_and_listed(self):
        self.assertIn("haftalik", Engine.QUICK_COMMANDS)
        self.assertIn("haftalik", [c for c, _ in COMMANDS])
        h = Harness()
        h.st.insert_trade(tr(5.0, int(time.time() * 1000) - DAY))
        h.cmd("/haftalik")
        s = self.sent(h)
        self.assertEqual(len(s), 1)
        self.assertIn("Kapanan islem 1", s[0]["text"])
        self.assertIn("Sapma bekcisi", s[0]["text"])
        self.assertNotIn("yalniz Supertrend", s[0]["text"])        # risk modu: gercek durum

    def test_backup_line_when_key(self):
        h = Harness()
        B.setup(h.cfg.data_dir, "parola-12345678")
        h.st.set("backup:last_day", MON - DAY)
        h.cmd("/haftalik")
        self.assertIn("20.12.2026", self.sent(h)[0]["text"])

    def test_fixed_mode_drift_note(self):
        h = Harness(risk_mode="fixed")
        h.cmd("/haftalik")
        txt = self.sent(h)[0]["text"]
        self.assertIn("yalniz Supertrend modunda", txt)
        self.assertNotIn("R)", txt)


if __name__ == "__main__":
    unittest.main()

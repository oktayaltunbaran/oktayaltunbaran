"""'ayar' komutu (.env guvenli degistirme) ve PAPER_START_EQUITY degisince simulasyon bakiyesinin yeniden baslamasi."""

import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from bot.__main__ import cmd_set
from bot.config import load_settings
from bot.execution import PaperBroker
from bot.storage import Storage, Trade
from tests.helpers import FakeMD, settings

ROOT = Path(__file__).resolve().parent.parent
USER_SCHEME = ["PAPER_START_EQUITY=3000", "FIXED_MARGIN_USDT=300", "MARGIN_USDT=300", "SL_LOSS_USDT=25", "TP_ROI_PCT=25",
               "MAX_DAILY_LOSS_USDT=50", "MIN_EQUITY_USDT=2000"]


class TestSetCommand(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d)
        txt = (ROOT / ".env.example").read_text(encoding="utf-8")
        txt = txt.replace("TELEGRAM_BOT_TOKEN=", "TELEGRAM_BOT_TOKEN=123456:" + "A" * 35, 1)
        txt = txt.replace("TELEGRAM_CHAT_ID=", "TELEGRAM_CHAT_ID=42", 1)
        (self.d / ".env").write_text(txt, encoding="utf-8")
        os.chmod(self.d / ".env", 0o600)
        load_settings(self.d / ".env")  # sablon + kimlik gecerli olmali

    def run_set(self, args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cmd_set(args, base=self.d)
        return rc, buf.getvalue()

    def test_user_scheme_3000_300(self):
        rc, out = self.run_set(USER_SCHEME)
        self.assertEqual(rc, 0, out)
        s = load_settings(self.d / ".env")
        self.assertEqual((s.paper_start_equity, s.fixed_margin_usdt, s.sl_loss_usdt), (3000, 300, 25))
        self.assertEqual(s.sl_roi_pct, 0)  # dolar stop verildi: %7 varsayilani kapandi
        self.assertIn("SL_ROI_PCT=0", out)
        # Oranlar 30$/2.5$ semasiyla ayni: stop ~%1.5, hedef ~%5.17 fiyat mesafesi
        slf, tpf = s.fixed_fracs()
        self.assertAlmostEqual(slf * 100, 1.497, 2)
        self.assertAlmostEqual(tpf * 100, 5.17, 2)
        self.assertEqual(os.stat(self.d / ".env").st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.d / ".env.bak").st_mode & 0o777, 0o600)
        self.assertIn("sv restart", out)
        self.assertNotIn("AAAA", out)  # token ekrana basilmaz

    def test_sl_2_5_with_300_rejected_and_env_untouched(self):
        before = (self.d / ".env").read_text()
        # 300$ marjinde 2.5$ dolar stop < komisyon+kayma (2.55$): reddedilir
        rc, out = self.run_set(["FIXED_MARGIN_USDT=300", "MARGIN_USDT=300", "SL_LOSS_USDT=2.5"])
        self.assertEqual(rc, 3)
        self.assertIn("SL_LOSS_USDT komisyon", out)
        self.assertEqual((self.d / ".env").read_text(), before)
        self.assertFalse((self.d / ".env.tmp").exists())

    def test_secrets_and_bad_input_refused(self):
        before = (self.d / ".env").read_text()
        for args in (["BINANCE_API_KEY=x"], ["TELEGRAM_BOT_TOKEN=1:a"], ["TELEGRAM_CHAT_ID=1"], ["NOPE=1"],
                     ["LEVERAGE"], ["SYMBOLS=BTC/USDT\nMODE=live"], ["MODE=live #"]):
            rc, _ = self.run_set(args)
            self.assertNotEqual(rc, 0, args)
        self.assertEqual((self.d / ".env").read_text(), before)

    def test_show_current(self):
        rc, out = self.run_set([])
        self.assertEqual(rc, 0)
        self.assertIn("FIXED_MARGIN_USDT=30", out)


def trade(st, status="closed"):
    t = Trade(mode="paper", exchange="binance", symbol="X/USDT", side="long", qty=1, contract_size=1,
              entry_price=100, initial_sl=98, sl=98, tp=105, risk_usdt=2.5, notional_usdt=150,
              opened_at=1, opened_bar_ts=1, status=status,
              closed_at=2 if status == "closed" else None)
    st.insert_trade(t)


class TestPaperEquityReset(unittest.TestCase):
    def setUp(self):
        self.cfg = settings(paper_start_equity=30)
        self.st = Storage(self.cfg.data_dir / "bot.sqlite3")
        self.addCleanup(self.st.close)
        self.md = FakeMD({}, {}, {})

    def broker(self, start):
        self.cfg.paper_start_equity = start
        return PaperBroker(self.cfg, self.md, self.st)

    def test_change_resets_balance(self):
        self.assertEqual(self.broker(30).equity(), 30)
        self.st.set("paper_equity", 27.5)
        b = self.broker(3000)
        self.assertEqual(b.equity(), 3000)
        self.assertIn("3.000,00", b.reset_note)
        self.assertIsNotNone(self.st.get("paper_reset_at"))
        b = self.broker(3000)  # ayni deger: tekrar sifirlanmaz
        self.st.set("paper_equity", 2990)
        self.assertEqual(self.broker(3000).equity(), 2990)
        self.assertIsNone(b.reset_note)

    def test_open_position_blocks_reset(self):
        self.broker(30)
        trade(self.st, status="open")
        b = self.broker(3000)
        self.assertEqual(b.equity(), 30)
        self.assertIn("açık simülasyon", b.reset_note)
        self.assertIsNone(b.apply_pending_reset())  # hala acik
        t = self.st.open_trades()[0]
        t.status, t.closed_at = "closed", 5
        self.st.update_trade(t)
        self.assertIn("3.000,00", b.apply_pending_reset())
        self.assertEqual(b.equity(), 3000)
        self.assertIsNone(b.apply_pending_reset())

    def test_legacy_install_without_trades_resets(self):
        self.st.set("paper_equity", 30)  # eski surum: paper_start kaydi yok
        self.assertEqual(self.broker(3000).equity(), 3000)

    def test_legacy_install_with_history_unchanged_setting_kept(self):
        self.st.set("paper_equity", 41.2)  # eski surum, ayar hep 30
        trade(self.st)
        self.assertEqual(self.broker(30).equity(), 41.2)
        self.assertEqual(self.st.get("paper_start"), 30)

    def test_legacy_install_with_history_then_changed_resets(self):
        # Kullanici senaryosu: eski surum, 30$ ile kapanmis islem var, ayar 3000 yapildi
        self.st.set("paper_equity", 29.7)
        trade(self.st)
        self.assertEqual(self.broker(3000).equity(), 3000)

    def test_cli_paper_reset(self):
        from bot.__main__ import cmd_paper_reset
        self.broker(30)
        self.cfg.paper_start_equity = 3000
        buf = io.StringIO()
        with redirect_stdout(buf):
            trade(self.st, status="open")
            self.assertEqual(cmd_paper_reset([], cfg=self.cfg), 3)
            t = self.st.open_trades()[0]
            t.status, t.closed_at = "closed", 5
            self.st.update_trade(t)
            self.assertEqual(cmd_paper_reset([], cfg=self.cfg), 0)
            self.assertEqual(cmd_paper_reset(["abc"], cfg=self.cfg), 2)
            self.assertEqual(cmd_paper_reset(["0"], cfg=self.cfg), 2)
        self.assertEqual(float(self.st.get("paper_equity")), 3000)
        self.assertIn("3.000,00", buf.getvalue())


if __name__ == "__main__":
    unittest.main()

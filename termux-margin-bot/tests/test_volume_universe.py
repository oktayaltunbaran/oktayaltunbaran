"""SYMBOLS=VOLn (hacme gore vadeli ciftler), SL_ROI_PCT (marjine gore stop), 9 pozisyon."""

import io
from contextlib import redirect_stdout
import shutil
import tempfile
import unittest
from pathlib import Path

from bot.config import ConfigError, load_settings
from bot.engine import Engine
from tests.helpers import FakeTelegram, settings

ROOT = Path(__file__).resolve().parent.parent


def env_with(**kv):
    d = Path(tempfile.mkdtemp())
    txt = (ROOT / ".env.example").read_text(encoding="utf-8")
    txt = txt.replace("TELEGRAM_BOT_TOKEN=", "TELEGRAM_BOT_TOKEN=123456:" + "A" * 35, 1)
    txt = txt.replace("TELEGRAM_CHAT_ID=", "TELEGRAM_CHAT_ID=42", 1)
    txt += "\n" + "\n".join(f"{k}={v}" for k, v in kv.items()) + "\n"
    (d / ".env").write_text(txt, encoding="utf-8")
    return d


class TestConfig(unittest.TestCase):
    def load(self, **kv):
        d = env_with(**kv)
        self.addCleanup(shutil.rmtree, d)
        return load_settings(d / ".env")

    def test_user_scheme(self):
        s = self.load(SYMBOLS="VOL100", FIXED_MARGIN_USDT=300, MARGIN_USDT=300, TP_ROI_PCT=20, SL_ROI_PCT=7,
                      MAX_OPEN_POSITIONS=9, MAX_DAILY_LOSS_USDT=200, MIN_EQUITY_USDT=2000, PAPER_START_EQUITY=3000)
        self.assertTrue(s.volume_symbols and s.auto_symbols)
        self.assertEqual(s.volume_count, 100)
        self.assertAlmostEqual(s.sl_loss_usdt, 21.0)  # 300 * %7, net (komisyon dahil)
        slf, tpf = s.fixed_fracs()
        self.assertAlmostEqual(slf * 100, (21 - 2.55) / 1500 * 100, 6)   # ~%1.23 fiyat
        self.assertAlmostEqual(tpf * 100, (60 + 2.55) / 1500 * 100, 6)   # ~%4.17 fiyat
        self.assertEqual(s.max_open_positions, 9)

    def test_limits(self):
        for kv in ({"MAX_OPEN_POSITIONS": 31}, {"SYMBOLS": "VOL5"}, {"SL_ROI_PCT": 150}):
            with self.assertRaises(ConfigError):
                self.load(**kv)

    def test_ayar_command_accepts_scheme(self):
        from bot.__main__ import cmd_set
        d = env_with(PAPER_START_EQUITY=3000, FIXED_MARGIN_USDT=300, MARGIN_USDT=300, SL_LOSS_USDT=25,
                     MAX_DAILY_LOSS_USDT=50, MIN_EQUITY_USDT=2000)
        self.addCleanup(shutil.rmtree, d)
        with redirect_stdout(io.StringIO()):
            rc = cmd_set(["SYMBOLS=VOL100", "TP_ROI_PCT=20", "SL_ROI_PCT=7", "MAX_OPEN_POSITIONS=9",
                          "MAX_DAILY_LOSS_USDT=200"], base=d)
        self.assertEqual(rc, 0)
        s = load_settings(d / ".env")
        self.assertEqual((s.volume_count, s.tp_roi_pct, s.sl_loss_usdt, s.max_open_positions), (100, 20, 21, 9))

    def test_top_still_works(self):
        s = self.load(SYMBOLS="TOP30")
        self.assertFalse(s.volume_symbols)


class FakeEx:
    def __init__(self):
        self.calls = 0
        self.markets = {}

    def fetch_tickers(self):
        self.calls += 1
        t = {f"C{i}/USDT:USDT": {"quoteVolume": (200 - i) * 1e6} for i in range(150)}
        t["USDC/USDT:USDT"] = {"quoteVolume": 9e9}      # stabil coin
        t["BTC/USDC:USDC"] = {"quoteVolume": 9e9}       # USDT degil
        t["LOW/USDT:USDT"] = {"quoteVolume": 1e6}       # hacim dusuk
        t["RISK/USDT:USDT"] = {"quoteVolume": 8e9}      # riskli meme
        return t


class FakeMD:
    def __init__(self):
        self.swap = {"binance": FakeEx()}

    def _ensure(self, ex):
        pass


class FakeUniverse:
    top = []

    def level_of(self, sym):
        return "RISKLI" if sym.startswith("RISK/") else None


class TestVolumeSymbols(unittest.TestCase):
    def test_selection(self):
        cfg = settings(volume_symbols=True, auto_symbols=True, volume_count=100, volume_min_usd=20e6)
        from bot.storage import Storage
        st = Storage(cfg.data_dir / "v.sqlite3")
        self.addCleanup(st.close)
        md = FakeMD()
        eng = Engine(cfg, tg=FakeTelegram(), md=md, storage=st, broker=type("B", (), {"mode": "paper"})(),
                     universe=FakeUniverse())
        syms = eng.symbols()
        self.assertEqual(len(syms), 100)
        self.assertEqual(syms[0], "C0/USDT")
        for bad in ("USDC/USDT", "LOW/USDT", "RISK/USDT", "BTC/USDC"):
            self.assertNotIn(bad, syms)
        eng.symbols()
        self.assertEqual(md.swap["binance"].calls, 1)  # 30 dk onbellek


if __name__ == "__main__":
    unittest.main()

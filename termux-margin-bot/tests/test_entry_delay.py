"""Alim gecikmesi olcumu (bot/entry_delay.py + `giris-gecikmesi`): formul, kayma ayrimi, gruplar, salt okuma."""
import io
import sqlite3
import unittest
from contextlib import redirect_stdout

from bot import entry_delay
from bot.storage import Storage, Trade
from tests.helpers import settings

TF = 2 * 3600 * 1000
BAR = 1_700_000_000_000 - (1_700_000_000_000 % TF)


def trade(side="long", ref=100.0, mkt=101.0, delay_s=120, mode="paper", pnl=-5.0, slip=0.05, status="closed", qty=10.0):
    d = 1 if side == "long" else -1
    entry = mkt * (1 + d * slip / 100) if mode == "paper" else mkt
    t = Trade(mode=mode, exchange="binance", symbol="X/USDT", side=side, qty=qty, contract_size=1.0, entry_price=entry,
              initial_sl=entry - d * 2, sl=entry - d * 2, tp=entry + d * 4, risk_usdt=20.0, notional_usdt=entry * qty,
              opened_at=BAR + TF + delay_s * 1000, opened_bar_ts=BAR, status=status, pnl_usdt=pnl if status == "closed" else None,
              closed_at=BAR + 2 * TF if status == "closed" else None, meta={"signal_close": ref})
    return t


class TestFormula(unittest.TestCase):
    def test_long_adverse_drift_excludes_simulated_slippage(self):
        r = entry_delay.trade_row(trade(), TF, 0.05)
        self.assertAlmostEqual(r["delay_s"], 120)
        self.assertAlmostEqual(r["drift_usd"], 10.0)              # (101-100) x 10, kayma haric
        self.assertAlmostEqual(r["drift_pct"], 1.0)
        self.assertAlmostEqual(r["drift_r"], 0.5)
        self.assertAlmostEqual(r["slip_usd"], 101 * 0.0005 * 10)

    def test_short_and_live(self):
        r = entry_delay.trade_row(trade("short", 100, 99, mode="live"), TF, 0.05)
        self.assertAlmostEqual(r["drift_usd"], 10.0)              # short sinyalden daha asagidan satti: aleyhte
        self.assertEqual(r["slip_usd"], 0.0)                      # canli: gercek dolum, simule kayma yok

    def test_missing_signal_price_skipped_not_invented(self):
        t = trade()
        t.meta = {}
        self.assertIsNone(entry_delay.trade_row(t, TF, 0.05))
        s = entry_delay.summarize([t], TF, 0.05)
        self.assertEqual(s["n"], 0)
        self.assertIn("uydurulmaz", entry_delay.report(s, "paper"))

    def test_buckets_and_totals(self):
        ts = [trade(delay_s=30, mkt=100.2, pnl=8), trade(delay_s=200, mkt=101, pnl=-5),
              trade(delay_s=1200, mkt=102, pnl=-20), trade(delay_s=1300, status="open", mkt=99)]
        s = entry_delay.summarize(ts, TF, 0.05)
        self.assertEqual(s["n"], 4)
        self.assertEqual(s["closed"], 3)
        self.assertAlmostEqual(s["pnl_sum"], -17)
        self.assertAlmostEqual(s["drift_usd_sum"], 2 + 10 + 20 - 10)
        self.assertEqual(s["adverse"], 3)
        b = {x["label"]: x for x in s["buckets"]}
        self.assertEqual(b["≥ 15 dk"]["n"], 2)
        self.assertEqual(b["≥ 15 dk"]["closed"], 1)
        self.assertAlmostEqual(b["≥ 15 dk"]["pnl_mean"], -20)
        self.assertEqual(b["< 1 dk"]["win"], 1.0)
        txt = entry_delay.report(s, "paper")
        self.assertIn("ortanca", txt)
        self.assertIn("gozlemseldir", txt)                        # nedensellik iddiasi yok
        # telefonda yakalandi: ozet satiri tablo ile ayni isaret kurali (eksi = gecikme yuzunden kotu giris)
        self.assertIn("toplam -22,00 $", txt)
        self.assertNotIn("toplam +22,00 $", txt)


class TestCli(unittest.TestCase):
    def test_reads_db_read_only(self):
        from bot.__main__ import cmd_entry_delay
        cfg = settings()
        st = Storage(cfg.data_dir / "bot.sqlite3")
        st.insert_trade(trade(delay_s=400, mkt=100.5))
        st.close()
        path = cfg.data_dir / "bot.sqlite3"
        before = path.stat().st_mtime_ns
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cmd_entry_delay(["paper"], cfg)
        self.assertEqual(rc, 0)
        self.assertIn("1 islem", buf.getvalue())
        self.assertIn("En cok kaybettiren", buf.getvalue())
        self.assertEqual(path.stat().st_mtime_ns, before)        # yazma yok
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cmd_entry_delay(["xyz"], cfg), 2)

    def test_since_filters_by_open_time(self):
        """Kullanici 23.12.2026: yeni islemleri ayri gormek icin tarih secenegi (UTC, acilis zamanina gore)."""
        from bot.__main__ import cmd_entry_delay
        cfg = settings()
        st = Storage(cfg.data_dir / "bot.sqlite3")
        st.insert_trade(trade(delay_s=400, mkt=100.5))                    # BAR + TF + 400 sn'de acildi
        late = trade(delay_s=60, mkt=100.1)
        late.opened_at = BAR + 3 * TF
        st.insert_trade(late)
        st.close()
        cut = entry_delay.parse_since(["2023-11-15T01:00"])           # BAR+TF ile BAR+3TF arasi
        self.assertTrue(BAR + TF + 400_000 < cut <= BAR + 3 * TF)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(cmd_entry_delay(["paper", "--sonra", "2023-11-15T01:00"], cfg), 0)
        out = buf.getvalue()
        self.assertIn("1 islem", out)
        self.assertIn("15.11 01:00 UTC", out)
        self.assertIn("Turkiye 15.11 04:00", out)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(cmd_entry_delay(["--sonra", "2023-11-15", "01:00"], cfg), 0)   # bosluklu bicim, mod varsayilan
        self.assertIn("1 islem", buf.getvalue())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cmd_entry_delay(["paper", "--sonra", "dun"], cfg), 2)          # gecersiz tarih
            self.assertEqual(cmd_entry_delay(["paper", "--sonra"], cfg), 2)

    def test_parse_since_formats(self):
        self.assertEqual(entry_delay.parse_since(["2026-12-23"]), 1797984000000)
        self.assertEqual(entry_delay.parse_since(["2026-12-23", "14:00"]), 1797984000000 + 14 * 3600_000)
        self.assertEqual(entry_delay.parse_since(["23.12.2026", "14:00"]), 1797984000000 + 14 * 3600_000)
        self.assertIsNone(entry_delay.parse_since(["xyz"]))

    def test_reader_connection_is_read_only(self):
        cfg = settings()
        Storage(cfg.data_dir / "bot.sqlite3").close()
        conn = sqlite3.connect(f"file:{cfg.data_dir / 'bot.sqlite3'}?mode=ro", uri=True)
        with self.assertRaises(sqlite3.OperationalError):
            conn.execute("DELETE FROM trades")
        conn.close()


if __name__ == "__main__":
    unittest.main()

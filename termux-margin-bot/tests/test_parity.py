"""P4 (docs/PANEL_PARITY.md): Telegram = panel = veritabani.

Ayni DB'den Telegram metnindeki her sayi, panel API'sinin ayni sayisinin ayni Turkce bicimidir;
bicim kurallari Python (bot/fmt.py) ve panel JS (dashboard/static/fmt.js) icin birebir aynidir.
"""
import json
import random
import shutil
import subprocess
import time
import unittest
from pathlib import Path

from bot import fmt, views
from bot.storage import Trade
from dashboard.api import DashboardAPI
from tests.test_supertrend import StHarness

FMT_JS = Path(__file__).resolve().parent.parent / "dashboard" / "static" / "fmt.js"


def values():
    rnd = random.Random(7)
    vs = [0, 0.0, -0.0, 0.125, -0.125, 0.375, 2.5, 0.005, -0.005, 0.0049999, 999.99995, 999.999, 1000, 1234567.891,
          87250.5, 124.5077, 0.00229285, 0.0375712, 0.00001234, 1e-9, 3e-13, -42.0, 0.1 + 0.2, 1 / 3, 299.99999]
    for _ in range(400):
        vs.append(round(rnd.uniform(-1, 1) * 10 ** rnd.uniform(-9, 7), rnd.randint(0, 12)))
    return vs


class TestFormatParity(unittest.TestCase):
    def test_python_equals_js(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node yok (telefonda normal); kural metni iki dosyada da aynı")
        vs = values()
        js = ("const F=require(%s);const vs=%s;const o=[];for(const v of vs){o.push([F.px(v),F.usd(v),F.money(v),"
              "F.pct(v),F.pct(v,1,false),F.num(v,0),F.num(v,4,true),F.g(v),F.big(v),F.big(v*1e6)]);}"
              "o.push([F.ts(1766377920000),F.ts(0),F.ts(1700000000123),F.utc(1766377920000)]);console.log(JSON.stringify(o));"
              % (json.dumps(str(FMT_JS)), json.dumps(vs)))
        out = json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout)
        py = [[fmt.px(v), fmt.usd(v), fmt.money(v), fmt.pct(v), fmt.pct(v, 1, False), fmt.num(v, 0), fmt.num(v, 4, True),
               fmt.g(v), fmt.big(v), fmt.big(v * 1e6)] for v in vs]
        py.append([fmt.ts_str(1766377920000), "—", fmt.ts_str(1700000000123), fmt.utc_str(1766377920000)])
        for v, a, b in zip(vs + ["ts"], py, out):
            self.assertEqual(a, b, v)

    def test_turkish_rules(self):
        self.assertEqual(fmt.px(87250.5), "87.250,50")
        self.assertEqual(fmt.px(124.5077), "124,5077")
        self.assertEqual(fmt.px(0.00229285), "0,00229285")     # basamak kaybi yok (F1)
        self.assertEqual(fmt.usd(8.04), "+8,04")
        self.assertEqual(fmt.usd(-0.004), "0,00")               # -0,00 yok
        self.assertEqual(fmt.money(3000), "3.000,00")


class Env:
    """Ayni DB: motor (Telegram) + panel API; ayni fiyatlar."""

    def __init__(self, **kw):
        self.h = StHarness(symbols=("A/USDT", "B/USDT", "C/USDT"), **kw)
        self.h.eng.run_cycle()
        h = self.h

        class Tick:
            def fetch_tickers(self, syms=None):
                return {f"{s}:USDT": {"last": p, "percentage": 0.0, "timestamp": 1} for s, p in h.md.prices.items()}

        class MD:
            swap = {"binance": Tick(), "bybit": Tick(), "okx": Tick()}

            def _ensure(self, ex):
                pass

        self.api = DashboardAPI(h.cfg, h.eng, md_factory=MD, db_path=h.st.path)

    def tg(self, cmd):
        n = len(self.h.tg.sent)
        self.h.eng.on_update({"message": {"chat": {"id": self.h.cfg.telegram_chat_id}, "text": cmd}})
        return "\n".join(m["text"] for m in self.h.tg.sent[n:])


class TestDataParity(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        for sym, mult in (("A/USDT", 1.013), ("B/USDT", 0.987), ("C/USDT", 1.004)):
            self.e.h.md.prices[sym] *= mult

    def test_positions_every_number_matches(self):
        self.e = Env(risk_mode="fixed", paper_start_equity=1000.0)  # kullanicinin semasi: hedefli
        for sym, mult in (("A/USDT", 1.013), ("B/USDT", 0.987), ("C/USDT", 1.004)):
            self.e.h.md.prices[sym] *= mult
        rows = self.e.api.positions()["data"]
        self.assertTrue(all(r["tp"] and r["tp_roi"] for r in rows))
        txt = self.e.tg("/pozisyon")
        self.assertEqual(len(rows), 3)
        for r in rows:
            for v in (fmt.px(r["entry"]), fmt.px(r["mark"]), fmt.px(r["sl"]), fmt.px(r["tp"]), fmt.px(r["liq"]),
                      fmt.usd(r["upnl"]), fmt.num(r["tp_roi"], 0, True)):
                self.assertIn(v, txt, (r["symbol"], v))

    def test_position_price_outside_universe(self):
        """F2: evrenden dusen coinin pozisyonunda panel fiyati bos kalmaz."""
        self.e.h.eng._last_symbols = ["A/USDT"]
        self.e.api._cache.clear() if hasattr(self.e.api, "_cache") else None
        rows = {r["symbol"]: r for r in self.e.api.positions()["data"]}
        self.assertIsNotNone(rows["B/USDT"]["mark"])
        self.assertIsNotNone(rows["B/USDT"]["upnl"])
        self.assertIsNotNone(self.e.api.portfolio()["data"]["unrealized"])

    def test_mode_filter_same_everywhere(self):
        """F3: /pozisyon, /durum ve panel ayni moddaki pozisyonlari sayar; diger mod ayrica belirtilir."""
        t = self.e.h.st.open_trades()[0]
        self.e.h.st.insert_trade(Trade(**{**t.__dict__, "id": None, "mode": "live", "symbol": "Z/USDT"}))
        txt = self.e.tg("/pozisyon")
        self.assertNotIn("Z/USDT", txt.split("ℹ️")[0])
        self.assertIn("live", txt)
        self.assertIn("Açık pozisyon: 3", self.e.tg("/durum"))
        self.assertEqual(self.e.api.portfolio()["data"]["open_positions"], 3)

    def _close_all(self, pnls):
        now = int(time.time() * 1000)
        for k, (t, p) in enumerate(zip(self.e.h.st.open_trades(), pnls)):
            t.status, t.pnl_usdt, t.closed_at, t.exit_price, t.exit_reason = "closed", p, now - 1000 + k, t.entry_price, "TP"
            self.e.h.st.update_trade(t)

    def test_stats_match_rapor(self):
        self._close_all([12.5, -21.0, 1234.5])
        txt = self.e.tg("/rapor")
        s = self.e.api.history()["data"]["stats"]
        for v in (fmt.usd(s["net"]), fmt.num(s["profit_factor"]), fmt.money(s["max_dd"]), fmt.num(s["win_rate"], 0),
                  fmt.money(s["avg_win"])):
            self.assertIn(v, txt, v)

    def test_profit_factor_without_losses(self):
        """F5: kayip yokken iki taraf da '— (kayip yok)'; inf yok."""
        self._close_all([1.0, 2.0, 3.0])
        self.assertIn("— (kayıp yok)", self.e.tg("/rapor"))
        self.assertIsNone(self.e.api.history()["data"]["stats"]["profit_factor"])

    def test_history_not_capped(self):
        """F4: panel istatistigi tum kapanmis islemler (1000 siniri yok), Telegram ile ayni."""
        t0 = self.e.h.st.open_trades()[0]
        now = int(time.time() * 1000)
        for k in range(1100):
            t = Trade(**{**t0.__dict__, "id": None, "status": "closed", "pnl_usdt": 1.0, "closed_at": now - k * 1000,
                         "exit_price": t0.entry_price, "exit_reason": "TP"})
            self.e.h.st.insert_trade(t)
        self.assertEqual(self.e.api.history()["data"]["stats"]["trades"], 1100)
        self.assertIn("İşlem 1100", self.e.tg("/rapor"))

    def test_risk_streak_same_as_engine(self):
        """F4: panel risk sayaci = risk motorunun sayaci (ayni fonksiyon, mod suzgeci SQL'de)."""
        self._close_all([1.0, -2.0, -3.0])
        streak = views.loss_streak(self.e.h.st.closed_trades(0, mode="paper"))
        self.assertEqual(streak, 2)
        self.assertEqual(self.e.api.risk()["data"]["loss_streak"], streak)

    def test_settings_text_same(self):
        """F7: Ayarlar metni iki yerde ayni (stop ROI + dolar)."""
        self.e.h.cfg.risk_mode = "fixed"
        txt = self.e.tg("/ayarlar")
        st = self.e.api.status()["data"]
        self.assertIn(st["scheme"], txt)
        self.assertIn("ROI", st["scheme"])

    def test_live_equity_has_time(self):
        """F6: canli bakiye olcum zamaniyla gelir (bayatsa panel rozet gosterir)."""
        self.e.h.eng.guards()
        st = self.e.api.portfolio()["data"]
        self.assertIn("equity_ts", st)
        self.assertIsNotNone(self.e.h.eng.live.get("equity_ts"))


if __name__ == "__main__":
    unittest.main()

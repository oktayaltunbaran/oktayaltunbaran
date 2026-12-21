"""Duman testleri (ag gerektirmez):

1. Telegram'daki TUM komutlar cevap veriyor mu (hata mesaji degil, gercek cevap).
2. PWA'nin 5 sekmesinin kullandigi TUM /api/ uclari gercek HTTP sunucusundan veri donuyor mu.
3. Kullanici semasiyla (300$ x 5x, +%20 / -%7 ROI, 9 pozisyon, 3000$) bir paper islem
   dongusu hatasiz tamamlaniyor mu: sinyal -> acilis -> TP ile kapanis -> bakiye.
"""

import http.client
import json
import re
import time
import unittest
from pathlib import Path

from bot.engine import COMMANDS
from dashboard.api import DashboardAPI
from dashboard.server import Dashboard
from tests.test_engine import Harness
from tests.test_supertrend import StHarness

STATIC = Path(__file__).resolve().parent.parent / "dashboard" / "static"
ERR = ("calistirilamadi", "<b>Hata</b>", "Bilinmeyen komut", "Traceback")


class TestTelegramCommandsSmoke(unittest.TestCase):
    def test_every_command_answers(self):
        h = Harness()
        h.eng.run_cycle()  # analiz verisi olsun
        args = {"analiz": " X", "backtest": " X 30", "oto": "", "meme": "", "tara": ""}
        for cmd, _desc in COMMANDS:
            with self.subTest(cmd=cmd):
                before = len(h.tg.sent)
                h.cmd(f"/{cmd}{args.get(cmd, '')}")
                h.eng.process_commands()
                h.eng.handle_deferred()
                new = h.tg.sent[before:]
                self.assertTrue(new, f"/{cmd} cevap vermedi")
                txt = "\n".join(m["text"] for m in new)
                for bad in ERR:
                    self.assertNotIn(bad, txt, f"/{cmd}: {txt[:300]}")

    def test_command_list_matches_handlers(self):
        h = Harness()
        for cmd, _ in COMMANDS:
            self.assertTrue(callable(getattr(h.eng, f"cmd_{cmd}", None)), cmd)


class TestPwaTabsSmoke(unittest.TestCase):
    """app.js'in cagirdigi her uc nokta; 5 sekme: Ana Sayfa, Piyasalar, Tarayici, Portfoy, Ayarlar."""

    @classmethod
    def setUpClass(cls):
        cls.h = Harness()
        cls.h.eng.run_cycle()
        from tests.test_dashboard import FakeMD, make_candles
        panel_md = FakeMD(make_candles(+1, n=500))  # panelin kendi borsa istemcisi (bottan ayri)
        api = DashboardAPI(cls.h.cfg, cls.h.eng, db_path=cls.h.cfg.data_dir / "e.sqlite3",
                           md_factory=lambda: panel_md)

        def offline(url):  # dis veri servisleri (CoinGecko vb.) testte yok: uc nokta yine cevap vermeli
            raise OSError("cevrimdisi test")
        api._get_json = offline
        cls.dash = Dashboard(cls.h.cfg, api=api, port=0).start()

    @classmethod
    def tearDownClass(cls):
        cls.dash.stop()

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.dash.port, timeout=10)
        c.request("GET", path, headers={"Host": f"127.0.0.1:{self.dash.port}",
                                        "Cookie": f"mb_auth={self.dash.token}"})
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, body

    def test_all_endpoints_used_by_app_return_data(self):
        names = sorted(set(re.findall(r'api\("([a-z_]+)"', (STATIC / "app.js").read_text(encoding="utf-8"))))
        self.assertGreaterEqual(len(names), 15)
        params = {"candles": "?symbol=BTC/USDT&tf=2h", "analysis": "?symbol=BTC/USDT"}
        for n in names:
            with self.subTest(endpoint=n):
                t0 = time.time()
                st, body = self.get(f"/api/{n}{params.get(n, '')}")
                self.assertEqual(st, 200, body[:200])
                j = json.loads(body)
                self.assertIn("data", j)
                self.assertIn(j.get("kind"), ("real", "simulated", "estimate", "computed", "mock"))
                self.assertLess(time.time() - t0, 5)

    def test_settings_tab_data(self):
        st, body = self.get("/api/status")
        d = json.loads(body)["data"]
        for k in ("mode", "exchange", "strategy", "risk_mode", "symbols", "vault", "errors"):
            self.assertIn(k, d)
        st, body = self.get("/api/pending")
        d = json.loads(body)["data"]
        for k in ("pending", "auto_trade", "paused", "mode"):
            self.assertIn(k, d)

    def test_shell_files_served(self):
        for path in ("/", "/app.js", "/style.css", "/sw.js", "/manifest.webmanifest"):
            st, _ = self.get(path)
            self.assertEqual(st, 200, path)


class TestPaperCycleSmoke(unittest.TestCase):
    def test_user_scheme_full_cycle(self):
        h = StHarness(risk_mode="fixed", fixed_margin_usdt=300.0, tp_roi_pct=20.0, sl_roi_pct=7.0,
                      sl_loss_usdt=21.0, max_daily_loss_usdt=200.0, max_open_positions=9,
                      paper_start_equity=3000.0)
        start = h.broker.equity()
        self.assertEqual(start, 3000.0)
        h.eng.run_cycle()
        ot = h.st.open_trades()
        self.assertEqual(len(ot), 1, h.tg.texts()[-500:])
        t = ot[0]
        self.assertAlmostEqual(t.notional_usdt, 1500.0, delta=5.0)
        self.assertGreater(t.tp, 0)
        d = 1 if t.side == "long" else -1
        # Hedef fiyata dokunan 1 dk mum -> TP
        ts = int(time.time() * 1000) + 60_000
        hi, lo = (t.tp * 1.001, t.entry_price) if d > 0 else (t.entry_price, t.tp * 0.999)
        h.md.minute_candles.setdefault(t.symbol, []).append([ts, t.entry_price, hi, lo, t.tp, 1])
        h.eng.monitor()
        self.assertEqual(h.st.open_trades(), [])
        c = h.st.closed_trades()[0]
        self.assertEqual(c.exit_reason, "TP")
        self.assertAlmostEqual(c.pnl_usdt, 60.0, delta=1.5)   # net +%20 ROI
        self.assertAlmostEqual(h.broker.equity(), start + c.pnl_usdt)
        self.assertEqual(h.eng.live.get("errors") or [], [])  # dongu boyunca hata yok
        self.assertNotIn("<b>Hata</b>", h.tg.texts())


if __name__ == "__main__":
    unittest.main()

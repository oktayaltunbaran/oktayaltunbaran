"""Coklu borsa guncellemesinden sonraki iki sorunun tekrar etmemesi icin:

1. PWA Ayarlar sekmesi bos: panel uc noktalari ag beklememeli, ayni veri icin istek yigini
   olusmamali, tarayici yanit vermeyen istegi iptal edip hatayi gostermeli.
2. Bot cevap vermiyor: uzun/bozuk HTML mesajlar Telegram'da kaybolmamali (yuzlerce coinlik
   listeler 4096 karakteri asar; etiketin ortasindan kesilen mesaj reddedilir).
"""

import http.client
import json
import threading
import time
import unittest
from pathlib import Path

from bot.telegram_api import MAX_LEN, Telegram, plain, split_text
from dashboard.api import DashboardAPI
from dashboard.server import Dashboard
from tests.test_engine import Harness

STATIC = Path(__file__).resolve().parent.parent / "dashboard" / "static"


class TestSettingsTabNeverBlocks(unittest.TestCase):
    def test_status_does_not_wait_for_exchange_refresh(self):
        h = Harness()
        h.cfg.auto_symbols = h.cfg.volume_symbols = True  # SYMBOLS=ALL/VOLn gibi
        gate = threading.Event()

        def slow_refresh(force=False):  # 3 borsadan fetch_tickers: telefonda dakikalar surebilir
            gate.wait(10)
            return []
        h.eng.venues.refresh = slow_refresh
        api = DashboardAPI(h.cfg, h.eng, db_path=h.cfg.data_dir / "e.sqlite3", md_factory=lambda: h.md)
        dash = Dashboard(h.cfg, api=api, port=0).start()
        self.addCleanup(dash.stop)
        self.addCleanup(gate.set)
        for path in ("/api/status", "/api/pending"):  # Ayarlar sekmesinin iki istegi
            t0 = time.time()
            c = http.client.HTTPConnection("127.0.0.1", dash.port, timeout=5)
            c.request("GET", path, headers={"Host": f"127.0.0.1:{dash.port}", "Cookie": f"mb_auth={dash.token}"})
            r = c.getresponse()
            body = json.loads(r.read())
            c.close()
            self.assertEqual(r.status, 200)
            self.assertIn("data", body)
            self.assertLess(time.time() - t0, 1.0, path)

    def test_single_flight_cache(self):
        h = Harness()
        api = DashboardAPI(h.cfg, h.eng, db_path=h.cfg.data_dir / "e.sqlite3", md_factory=lambda: h.md)
        calls = []

        def slow():
            calls.append(1)
            time.sleep(0.3)
            return [1, 2, 3]
        out = []
        ts = [threading.Thread(target=lambda: out.append(api._cached("k", 10, slow))) for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(calls), 1)        # 8 es zamanli yenileme -> tek ag istegi
        self.assertEqual(out, [[1, 2, 3]] * 8)

    def test_app_times_out_and_shows_error(self):
        js = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn("AbortController", js)
        self.assertIn("API_TIMEOUT_MS", js)
        self.assertIn("Durum alınamadı", js)    # Ayarlar bos kalmaz, nedeni yazar
        self.assertIn('"shell-v25"', (STATIC / "sw.js").read_text(encoding="utf-8"))  # yeni JS telefona gelir


class FakeResp:
    def __init__(self, status, data):
        self.status_code = status
        self._d = data

    def json(self):
        return self._d


class FakeSession:
    def __init__(self, reject_html=False):
        self.sent = []
        self.reject_html = reject_html

    def post(self, url, json=None, timeout=None):
        self.sent.append(dict(json))
        if self.reject_html and json.get("parse_mode") == "HTML":
            return FakeResp(400, {"ok": False, "description": "Bad Request: can't parse entities"})
        return FakeResp(200, {"ok": True, "result": {"message_id": len(self.sent)}})


class TestTelegramDelivery(unittest.TestCase):
    def test_bad_html_falls_back_to_plain_text(self):
        s = FakeSession(reject_html=True)
        tg = Telegram("1:x", 42, session=s)
        mid = tg.send("<b>Durum</b> a &lt; b <i>kesik")
        self.assertIsNotNone(mid)                      # mesaj kaybolmadi
        self.assertNotIn("parse_mode", s.sent[-1])
        self.assertEqual(s.sent[-1]["text"], "Durum a < b kesik")

    def test_long_message_split_on_lines(self):
        lines = [f"<b>C{i}/USDT</b>: 1.23 · long" for i in range(600)]
        text = "\n".join(lines)
        parts = split_text(text)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= MAX_LEN for p in parts))
        self.assertEqual("\n".join(parts), text)       # hicbir sey kaybolmaz
        for p in parts:                                # etiketler parcalanmaz
            self.assertEqual(p.count("<b>"), p.count("</b>"))
        s = FakeSession()
        Telegram("1:x", 42, session=s).send(text)
        self.assertEqual(len(s.sent), len(parts))

    def test_plain(self):
        self.assertEqual(plain("<code>x &amp; y</code>"), "x & y")


if __name__ == "__main__":
    unittest.main()


class TestStopDuringCycle(unittest.TestCase):
    """sv restart (TERM) 7 sn bekler: yuzlerce coinlik tur bitene kadar beklenirse ayar degisikligi
    uygulanmaz ("timeout: run: marginbot ... got TERM"). Tur bir sonraki coinde durmali, yeni islem
    acilmamali, bu turda bulunan sinyal yeniden baslatmada kaybolmamali."""

    def test_stop_interrupts_cycle_without_trading_and_keeps_signal(self):
        from tests.test_supertrend import StHarness
        h = StHarness(symbols=("A/USDT", "B/USDT", "C/USDT"))
        seen = []
        orig = h.eng.analyze_symbol

        def analyze(sym, **kw):
            seen.append(sym)
            out = orig(sym, **kw)
            if not kw.get("record_oi"):
                h.eng.stop()             # TERM: ilk coinin analizi sirasinda geldi
            return out
        h.eng.analyze_symbol = analyze
        h.eng.run_cycle()
        self.assertEqual(sorted(set(seen)), ["A/USDT"])          # kalan coinler beklenmedi
        self.assertEqual(h.st.open_trades(), [])                  # kapanirken islem acilmaz
        self.assertIsNone(h.st.get("last_bar:A/USDT"))            # sinyal yeniden baslatmada tekrar islenir
        h.eng.analyze_symbol = orig
        h.eng.running = True
        h.eng.run_cycle()
        self.assertEqual(sorted(t.symbol for t in h.st.open_trades()), ["A/USDT", "B/USDT", "C/USDT"])  # A kaybolmadi


class TestOrionTheme(unittest.TestCase):
    """Kullanicinin gorselleri: ana sayfa ust gorseli + uygulama ici arka plan; telefona uygun boyut,
    cevrimdisi kabukta, ana sayfada sabit (uydurma) rakam yok, yapay zeka karti 'Yakinda'."""

    def test_assets_and_home(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        css = (STATIC / "style.css").read_text(encoding="utf-8")
        sw = (STATIC / "sw.js").read_text(encoding="utf-8")
        for name in ("orion-hero.jpg", "orion-bg.jpg"):
            p = STATIC / "img" / name
            self.assertTrue(p.is_file(), name)
            self.assertLess(p.stat().st_size, 300_000, name)      # telefon: hafif
            self.assertIn("/img/" + name, sw)
        self.assertIn('src="/img/orion-hero.jpg"', html)
        self.assertIn('url("/img/orion-bg.jpg")', css)
        home = html[html.index('id="tab-home"'):html.index('id="tab-markets"')]
        self.assertNotRegex(home, r"\$\s?[0-9]|[0-9],[0-9]{3}")  # tasarimdaki ornek rakamlar yok
        self.assertNotIn("Yakında", home)                        # Faz 2: olmayan ozellik ana sayfada yer kaplamaz
        about = html[html.index('id="tab-settings"'):]
        self.assertIn("Yakında", about[about.index("ai-card"):])
        self.assertIn('src="/img/orion-hero.jpg"', about)
        self.assertIn('id="hl-whales"', html)

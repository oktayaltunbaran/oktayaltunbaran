"""P2 (docs/PANEL_ARGE_PROMPT.md v2): panelde kullanicinin kendi PIN'i ile kalici giris.

PIN yalnizca Termux'tan (`python main.py panel-pin`) belirlenir; diskte tuzlu scrypt karmasi, 0600.
Giris POST /login: Host + Origin kontrolu, govde siniri, 5 hatadan sonra artan bekleme, Telegram bildirimi.
"""
import http.client
import os
import stat
import unittest
from urllib.parse import urlencode

from dashboard.pin import PinStore, valid_pin
from dashboard.server import Dashboard
from tests.helpers import settings
from tests.test_dashboard import setup_env


class TestPinStore(unittest.TestCase):
    def setUp(self):
        self.cfg = settings()
        self.path = self.cfg.data_dir / "panel_pin.json"
        self.clock = [1000.0]
        self.s = PinStore(self.path, clock=lambda: self.clock[0])

    def test_valid_pin_rules(self):
        for bad in ("", "12345", "123456789", "12a456", "000000", "111111", "123456", "654321", " 482913"):
            self.assertIsNotNone(valid_pin(bad), bad)
        for good in ("482913", "90817264"):
            self.assertIsNone(valid_pin(good), good)

    def test_set_verify_and_file_is_private_hash(self):
        self.assertFalse(self.s.is_set())
        self.assertFalse(self.s.verify("482913")[0])           # PIN yokken giris yok
        self.s.set("482913")
        self.assertTrue(self.s.is_set())
        raw = self.path.read_text()
        self.assertNotIn("482913", raw)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertTrue(self.s.verify("482913")[0])
        self.assertFalse(self.s.verify("482914")[0])
        self.assertTrue(PinStore(self.path).verify("482913")[0])  # yeniden baslatmadan sonra

    def test_lockout_grows_and_survives_restart(self):
        self.s.set("482913")
        for _ in range(5):
            self.assertFalse(self.s.verify("000001")[0])
        ok, wait, _ = self.s.verify("482913")                   # dogru PIN bile beklemede reddedilir
        self.assertFalse(ok)
        self.assertGreaterEqual(wait, 60)
        s2 = PinStore(self.path, clock=lambda: self.clock[0])  # kilit yeniden baslatmayla sifirlanmaz
        self.assertFalse(s2.verify("482913")[0])
        self.clock[0] += 61
        self.assertFalse(s2.verify("000001")[0])               # 6. hata: daha uzun bekleme
        self.clock[0] += 61
        self.assertFalse(s2.verify("482913")[0])
        self.clock[0] += 200
        self.assertTrue(s2.verify("482913")[0])
        self.assertEqual(s2.failures(), 0)                       # basarili giris sayaci sifirlar

    def test_clear(self):
        self.s.set("482913")
        self.s.clear()
        self.assertFalse(self.s.is_set())
        self.assertFalse(self.path.exists())


class TestPinLogin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg, cls.eng, api = setup_env()
        cls.notes = []
        cls.dash = Dashboard(cls.cfg, api=api, port=0, notify=cls.notes.append).start()

    @classmethod
    def tearDownClass(cls):
        cls.dash.stop()

    def setUp(self):
        self.dash.pins.clear()
        self.notes.clear()

    def post(self, pin, origin=None, host=None, body=None, fetch_site=None):
        c = http.client.HTTPConnection("127.0.0.1", self.dash.port, timeout=10)
        h = {"Host": host or f"127.0.0.1:{self.dash.port}",
             "Origin": origin if origin is not None else f"http://127.0.0.1:{self.dash.port}",
             "Content-Type": "application/x-www-form-urlencoded"}
        if fetch_site:
            h["Sec-Fetch-Site"] = fetch_site
        c.request("POST", "/login", body=body if body is not None else urlencode({"pin": pin}), headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.dash.port, timeout=10)
        c.request("GET", path, headers={"Host": f"127.0.0.1:{self.dash.port}"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def test_lock_page_offers_pin_only_when_set(self):
        _, body = self.get("/")
        self.assertNotIn(b'name=pin', body)
        self.assertIn(b"panel-pin", body)                       # nasil belirlenecegi yazar
        self.dash.pins.set("482913")
        _, body = self.get("/")
        self.assertIn(b'name=pin', body)
        self.assertIn(b'inputmode=numeric', body)
        self.assertIn(b"action='/login'", body)

    def test_lock_page_style_allowed_by_csp(self):
        """Kilit sayfasindaki satir ici stil CSP'de hash ile izinli olmali (yoksa sayfa stilsiz gorunur)."""
        import base64
        import hashlib
        import re
        r, body = self.get("/")
        css = re.search(rb"<style>(.*?)</style>", body, re.S).group(1)
        h = "'sha256-" + base64.b64encode(hashlib.sha256(css).digest()).decode() + "'"
        self.assertIn(h, r.getheader("Content-Security-Policy"))

    def test_correct_pin_sets_long_cookie(self):
        self.dash.pins.set("482913")
        r, _ = self.post("482913")
        self.assertEqual(r.status, 303)
        sc = r.getheader("Set-Cookie")
        self.assertIn(f"mb_auth={self.dash.token}", sc)
        for part in ("HttpOnly", "SameSite=Lax", "Max-Age=31536000"):
            self.assertIn(part, sc)
        self.assertTrue(any("PIN ile giriş" in n for n in self.notes))

    def test_wrong_pin_rejected_and_notified(self):
        self.dash.pins.set("482913")
        for _ in range(3):
            r, body = self.post("111112")
            self.assertEqual(r.status, 401)
            self.assertIsNone(r.getheader("Set-Cookie"))
        self.assertIn("PIN yanlış".encode(), body)
        self.assertTrue(any("3" in n and "hatalı" in n for n in self.notes))
        for _ in range(2):
            self.post("111112")
        r, body = self.post("482913")
        self.assertEqual(r.status, 429)                          # bekleme: dogru PIN de reddedilir
        self.assertIsNone(r.getheader("Set-Cookie"))

    def test_browser_null_origin_same_site_form(self):
        """Chrome, no-referrer politikasinda form POST'unda 'Origin: null' yollar; tarayicinin
        degistirilemeyen Sec-Fetch-Site: same-origin basligi varsa kabul, yoksa ret."""
        self.dash.pins.set("482913")
        r, _ = self.post("482913", origin="null")
        self.assertEqual(r.status, 403)
        r, _ = self.post("482913", origin="null", fetch_site="cross-site")
        self.assertEqual(r.status, 403)
        r, _ = self.post("482913", origin="null", fetch_site="same-origin")
        self.assertEqual(r.status, 303)
        _, body = self.get("/")
        self.assertIn(b"<meta name=referrer content=same-origin>", body)  # Origin dogru gitsin

    def test_no_pin_configured(self):
        r, body = self.post("482913")
        self.assertEqual(r.status, 401)
        self.assertIsNone(r.getheader("Set-Cookie"))

    def test_origin_host_and_size_checks(self):
        self.dash.pins.set("482913")
        r, _ = self.post("482913", origin="http://evil.example.com")
        self.assertEqual(r.status, 403)
        r, _ = self.post("482913", origin="")
        self.assertEqual(r.status, 403)
        r, _ = self.post("482913", host="evil.example.com")
        self.assertEqual(r.status, 421)
        r, _ = self.post("", body="pin=" + "1" * 5000)
        self.assertEqual(r.status, 413)
        self.assertEqual(self.dash.pins.failures(), 0)           # reddedilen istekler deneme sayilmaz


class TestPinCli(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.base = tempfile.mkdtemp()
        cfg = settings()
        with open(os.path.join(self.base, ".env"), "w") as f:
            f.write(f"DATA_DIR={cfg.data_dir}\n")
        self.cfg = cfg

    def run_cli(self, args, answers):
        from bot.__main__ import cmd_panel_pin
        import contextlib
        import io
        it = iter(answers)
        with contextlib.redirect_stdout(io.StringIO()):  # test ciktisi update.sh ozetini gizlemesin
            return cmd_panel_pin(args, ask=lambda _p: next(it), base=self.base)

    def test_set_and_clear(self):
        self.assertEqual(self.run_cli([], ["482913", "482913"]), 0)
        self.assertTrue(PinStore(self.cfg.data_dir / "panel_pin.json").verify("482913")[0])
        self.assertEqual(self.run_cli(["sil"], []), 0)
        self.assertFalse(PinStore(self.cfg.data_dir / "panel_pin.json").is_set())

    def test_mismatch_and_weak_rejected(self):
        self.assertEqual(self.run_cli([], ["482913", "482914"]), 1)
        self.assertEqual(self.run_cli([], ["123456", "123456"]), 1)
        self.assertFalse(PinStore(self.cfg.data_dir / "panel_pin.json").is_set())


if __name__ == "__main__":
    unittest.main()

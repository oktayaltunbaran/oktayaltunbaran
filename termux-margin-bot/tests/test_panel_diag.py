"""P6: esitlik bekcisi ("Telegram ile ayni mi?") + panel JS hata gunlugu.

Bekci, Telegram'in kullandigi kod yolunu (bot Storage sorgulari + views + fmt) panelin API sayilariyla
karsilastirir; yalniz okur, islem tetiklemez. JS hatalari anahtarsiz/kisisel veri ayiklanarak kaydedilir.
"""
import json
import time
import unittest

from bot import fmt
from dashboard.server import csrf_for
from tests.test_panel_actions import TestPostSecurity
from tests.test_parity import Env


class TestParityWatchdog(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        now = int(time.time() * 1000)
        for k, (t, p) in enumerate(zip(self.e.h.st.open_trades()[:2], (5.5, -2.25))):
            t.status, t.pnl_usdt, t.closed_at, t.exit_price, t.exit_reason = "closed", p, now - 10 + k, t.entry_price, "SL"
            self.e.h.st.update_trade(t)

    def items(self):
        return {i["key"]: i for i in self.e.api.diag()["data"]["parity"]}

    def test_all_same_and_formats_match(self):
        it = self.items()
        for k in ("open_positions", "trades", "net", "profit_factor", "win_rate", "max_dd", "day_pnl", "loss_streak",
                  "equity"):
            self.assertIn(k, it)
            self.assertTrue(it[k]["same"], it[k])
        self.assertEqual(it["net"]["telegram"], fmt.usd(3.25))
        self.assertEqual(it["open_positions"]["telegram"], "1")
        self.assertEqual(it["loss_streak"]["telegram"], "1")

    def test_detects_difference(self):
        real = self.e.api.history

        def broken():
            r = real()
            r["data"]["stats"]["net"] += 1.0
            return r
        self.e.api.history = broken
        it = self.items()
        self.assertFalse(it["net"]["same"])
        self.assertTrue(it["trades"]["same"])
        self.assertFalse(self.e.api.diag()["data"]["all_same"])

    def test_read_only(self):
        before = (len(self.e.h.tg.sent), [t.__dict__ for t in self.e.h.st.open_trades()], self.e.h.st.get("paper_equity"))
        self.e.api.diag()
        after = (len(self.e.h.tg.sent), [t.__dict__ for t in self.e.h.st.open_trades()], self.e.h.st.get("paper_equity"))
        self.assertEqual(before, after)


class TestClientLog(unittest.TestCase):
    """Ayni sunucu ve guvenlik katmanlari; /api/clientlog ayri hiz sinirli (islem butcesini yemez)."""
    def setUp(self):  # her test kendi sunucusu: hiz siniri testler arasinda tasinmaz
        TestPostSecurity.setUpClass.__func__(self)

    def tearDown(self):
        self.dash.stop()

    post = TestPostSecurity.post
    ok_body = TestPostSecurity.ok_body

    def log(self, body, **kw):
        return self.post(body, path="/api/clientlog", **kw)

    def test_redacted_and_listed(self):
        tok = self.dash.token
        st, _ = self.log({"msg": f"TypeError: x iş null at http://127.0.0.1:1/?t={tok} key=AbCdEfGhIjKlMnOpQrStUvWx12",
                          "src": "http://127.0.0.1:8765/app.js?v=3", "line": 12})
        self.assertEqual(st, 200)
        errs = self.dash.api_errors()
        self.assertTrue(errs)
        e = errs[-1]
        self.assertNotIn(tok, json.dumps(e))
        self.assertNotIn("AbCdEfGhIjKlMnOpQrStUvWx12", e["msg"])
        self.assertIn("TypeError: x iş null", e["msg"])
        self.assertEqual(e["src"], "app.js")
        self.assertEqual(e["line"], 12)

    def test_security_layers(self):
        body = {"msg": "x", "src": "app.js", "line": 1}
        self.assertEqual(self.log(body, cookie=False)[0], 401)
        self.assertEqual(self.log(body, origin="http://evil.example.com")[0], 403)
        self.assertEqual(self.log(body, csrf=False)[0], 403)
        self.assertEqual(self.log(None, raw=b"x" * 3000)[0], 413)
        self.assertEqual(self.log({"msg": 5})[0], 400)
        self.assertEqual(self.log({"msg": "x", "extra": 1})[0], 400)

    def test_rate_limited_separately(self):
        codes = [self.log({"msg": f"hata {i}", "src": "app.js", "line": i})[0] for i in range(15)]
        self.assertIn(429, codes)
        self.assertLessEqual(codes.count(200), 10)
        st, _ = self.post(self.ok_body())          # islem butcesi etkilenmedi
        self.assertEqual(st, 200)
        self.assertEqual(csrf_for(self.dash.token), csrf_for(self.dash.token))


class TestFrontend(unittest.TestCase):
    def test_js_reports_errors_and_shows_diag(self):
        from tests.test_panel_ui import JS, HTML
        self.assertIn('addEventListener("error"', JS)
        self.assertIn('addEventListener("unhandledrejection"', JS)
        self.assertIn('"/api/clientlog"', JS)
        self.assertIn("MAX_CLIENT_ERRORS", JS)
        self.assertIn('id="diag"', HTML)
        self.assertIn("Telegram ile aynı mı?", HTML)


if __name__ == "__main__":
    unittest.main()

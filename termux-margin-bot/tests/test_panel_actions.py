"""Panelden islem: POST guvenligi (cerez, Origin, CSRF, izin listesi, nonce, hiz) ve
motor islemleri (onay, gecme, kapatma, acil durdurma) — Telegram ile ayni kod yolu."""

import http.client
import json
import threading
import time
import unittest

from dashboard.server import Dashboard, csrf_for
from tests.test_engine import Harness


class RecordingAPI:
    def __init__(self):
        self.calls = []

    def action(self, action, args):
        self.calls.append((action, args))
        return {"ts": 0, "kind": "computed", "source": "test", "data": {"ok": True, "message": "tamam", "messages": []}}

    def status(self):
        return {"ts": 0, "kind": "real", "source": "t", "data": {}}


class TestPostSecurity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.helpers import settings
        cls.cfg = settings()
        cls.api = RecordingAPI()
        cls.dash = Dashboard(cls.cfg, api=cls.api, port=0).start()

    @classmethod
    def tearDownClass(cls):
        cls.dash.stop()

    def post(self, body, cookie=True, origin=True, csrf=True, ctype="application/json", path="/api/action",
             host=None, raw=None):
        c = http.client.HTTPConnection("127.0.0.1", self.dash.port, timeout=10)
        h = {"Host": host or f"127.0.0.1:{self.dash.port}", "Content-Type": ctype}
        if cookie:
            h["Cookie"] = f"mb_auth={self.dash.token}"
        if origin:
            h["Origin"] = origin if isinstance(origin, str) else f"http://127.0.0.1:{self.dash.port}"
        if csrf:
            h["X-CSRF-Token"] = csrf if isinstance(csrf, str) else csrf_for(self.dash.token)
        data = raw if raw is not None else json.dumps(body).encode()
        c.request("POST", path, body=data, headers=h)
        r = c.getresponse()
        out = (r.status, json.loads(r.read() or b"{}"))
        c.close()
        return out

    def ok_body(self, **kw):
        b = {"action": "pause", "args": {}, "nonce": f"n{time.time_ns()}"}
        b.update(kw)
        return b

    def test_valid_request_passes_clean_args(self):
        st, _ = self.post(self.ok_body(action="close", args={"trade_id": "42"}))
        self.assertEqual(st, 200)
        self.assertIn(("close", {"trade_id": 42}), self.api.calls)
        st, _ = self.post(self.ok_body(action="emergency", args={"close_all": True}))
        self.assertEqual(st, 200)
        self.assertIn(("emergency", {"close_all": True}), self.api.calls)

    def test_rejections(self):
        n = len(self.api.calls)
        cases = [
            (dict(cookie=False), 401),
            (dict(origin="http://evil.example.com"), 403),
            (dict(origin=False), 403),
            (dict(csrf=False), 403),
            (dict(csrf="yanlis"), 403),
            (dict(ctype="text/plain"), 415),
            (dict(path="/api/baska"), 404),
            (dict(host="evil.example.com:1"), 421),
            (dict(raw=b"x" * 5000), 413),
            (dict(raw=b"{bozuk"), 400),
        ]
        for kw, code in cases:
            st, _ = self.post(self.ok_body(), **kw)
            self.assertEqual(st, code, kw)
        self.assertEqual(len(self.api.calls), n)  # hicbiri motora ulasmadi

    def test_allowlist_and_args(self):
        n = len(self.api.calls)
        for body in (self.ok_body(action="withdraw"),
                     self.ok_body(action="approve", args={"pid": "../../x"}),
                     self.ok_body(action="approve", args={"pid": "abc12345", "extra": 1}),
                     self.ok_body(action="close", args={"trade_id": "1; DROP"}),
                     self.ok_body(action="emergency", args={"close_all": "evet"}),
                     self.ok_body(nonce="x"),
                     {"action": "pause", "args": {}}):
            st, _ = self.post(body)
            self.assertEqual(st, 400, body)
        self.assertEqual(len(self.api.calls), n)

    def test_unlock_passphrase_validation(self):
        n = len(self.api.calls)
        for args in ({"passphrase": 12345678901234}, {"passphrase": "satir\nsonu-parola"}, {"passphrase": ""},
                     {"passphrase": "x" * 300}, {"passphrase": "dogru-parola-12", "extra": 1}):
            st, _ = self.post(self.ok_body(action="unlock", args=args))
            self.assertEqual(st, 400, args)
        self.assertEqual(len(self.api.calls), n)
        st, _ = self.post(self.ok_body(action="unlock", args={"passphrase": "Türkçe parola ğüş 12"}))
        self.assertEqual(st, 200)
        self.assertEqual(self.api.calls[-1], ("unlock", {"passphrase": "Türkçe parola ğüş 12"}))
        self.assertEqual(self.post(self.ok_body(action="lock"))[0], 200)

    def test_url_token_not_accepted_for_post(self):
        c = http.client.HTTPConnection("127.0.0.1", self.dash.port, timeout=10)
        c.request("POST", f"/api/action?t={self.dash.token}", body=json.dumps(self.ok_body()).encode(),
                  headers={"Host": f"127.0.0.1:{self.dash.port}", "Content-Type": "application/json",
                           "Origin": f"http://127.0.0.1:{self.dash.port}", "X-CSRF-Token": csrf_for(self.dash.token)})
        self.assertEqual(c.getresponse().status, 401)
        c.close()

    def test_nonce_replay_blocked(self):
        b = self.ok_body()
        self.assertEqual(self.post(b)[0], 200)
        self.assertEqual(self.post(b)[0], 409)

    def test_status_exposes_csrf_only_with_auth(self):
        c = http.client.HTTPConnection("127.0.0.1", self.dash.port, timeout=10)
        c.request("GET", "/api/status", headers={"Host": f"127.0.0.1:{self.dash.port}",
                                                 "Cookie": f"mb_auth={self.dash.token}"})
        j = json.loads(c.getresponse().read())
        c.close()
        self.assertEqual(j["csrf"], csrf_for(self.dash.token))
        self.assertNotEqual(j["csrf"], self.dash.token)


class TestRateLimit(unittest.TestCase):
    def test_rate_limit(self):
        from tests.helpers import settings
        api = RecordingAPI()
        dash = Dashboard(settings(), api=api, port=0).start()
        try:
            codes = []
            for i in range(23):
                c = http.client.HTTPConnection("127.0.0.1", dash.port, timeout=10)
                c.request("POST", "/api/action", body=json.dumps({"action": "pause", "args": {}, "nonce": f"rl{i}xxxxxx"}),
                          headers={"Host": f"127.0.0.1:{dash.port}", "Content-Type": "application/json",
                                   "Cookie": f"mb_auth={dash.token}", "Origin": f"http://127.0.0.1:{dash.port}",
                                   "X-CSRF-Token": csrf_for(dash.token)})
                codes.append(c.getresponse().status)
                c.close()
            self.assertEqual(codes[:20], [200] * 20)
            self.assertEqual(codes[20:], [429] * 3)
        finally:
            dash.stop()


def run_cmd(eng, action, args):
    """submit() panel is parcacigindan cagrilir; ana dongu process_commands ile isler."""
    out = {}
    th = threading.Thread(target=lambda: out.update(eng.submit(action, args, timeout=5)))
    th.start()
    for _ in range(100):
        eng.process_commands()
        if out:
            break
        time.sleep(0.02)
    th.join(5)
    return out


class TestEngineActions(unittest.TestCase):
    def test_approve_via_panel_opens_trade_and_audits(self):
        h = Harness()
        h.eng.run_cycle()
        h.eng.publish_pending()
        pend = h.eng.live["pending"]
        self.assertEqual(len(pend), 1)
        r = run_cmd(h.eng, "approve", {"pid": pend[0]["pid"]})
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(h.st.open_trades()), 1)
        self.assertTrue(any("Pozisyon acildi" in m for m in r["messages"]))
        self.assertTrue(any("Panel islemi" in m["text"] for m in h.tg.sent))  # Telegram'a da bildirildi
        rows = h.st.conn.execute("SELECT action FROM signals WHERE action LIKE 'panel:%'").fetchall()
        self.assertEqual([x[0] for x in rows], ["panel:approve"])
        # ayni sinyal ikinci kez onaylanamaz
        r2 = run_cmd(h.eng, "approve", {"pid": pend[0]["pid"]})
        self.assertFalse(r2["ok"])
        self.assertEqual(len(h.st.open_trades()), 1)

    def test_reject_and_expired(self):
        h = Harness()
        h.eng.run_cycle()
        pid = list(h.eng.pending)[0]
        self.assertTrue(run_cmd(h.eng, "reject", {"pid": pid})["ok"])
        self.assertEqual(h.eng.pending, {})
        h.st.set("last_bar:X/USDT", None)
        h.eng.run_cycle()
        pid = list(h.eng.pending)[0]
        h.eng.pending[pid]["created"] -= h.cfg.confirm_timeout_min * 60 + 1
        r = run_cmd(h.eng, "approve", {"pid": pid})
        self.assertFalse(r["ok"])
        self.assertIn("suresi", r["message"])
        self.assertEqual(h.st.open_trades(), [])

    def test_close_and_close_all(self):
        h = Harness(auto=True)
        h.eng.run_cycle()
        t = h.st.open_trades()[0]
        r = run_cmd(h.eng, "close", {"trade_id": t.id})
        self.assertTrue(r["ok"])
        self.assertEqual(h.st.closed_trades()[0].exit_reason, "MANUEL")
        self.assertFalse(run_cmd(h.eng, "close", {"trade_id": t.id})["ok"])  # zaten kapali
        self.assertFalse(run_cmd(h.eng, "close_all", {})["ok"])  # acik pozisyon yok

    def test_emergency_keep_positions(self):
        h = Harness(auto=True)
        h.eng.run_cycle()
        r = run_cmd(h.eng, "emergency", {"close_all": False})
        self.assertTrue(r["ok"])
        self.assertTrue(h.eng.paused)
        self.assertFalse(h.eng.auto)
        self.assertEqual(len(h.st.open_trades()), 1)  # stoplarla korunuyor
        self.assertTrue(any("ACIL DURDURMA" in m["text"] for m in h.tg.sent))
        # duraklatilmisken yeni sinyal islem acmaz
        h.st.set("last_bar:X/USDT", None)
        h.eng.run_cycle()
        self.assertEqual(len(h.st.open_trades()), 1)

    def test_emergency_close_all_and_pending_cleared(self):
        h = Harness()
        h.eng.run_cycle()
        pid = list(h.eng.pending)[0]
        spare = dict(h.eng.pending[pid])
        self.assertTrue(run_cmd(h.eng, "approve", {"pid": pid})["ok"])
        h.eng.pending["deadbeef"] = spare  # hala bekleyen ikinci bir onay
        r = run_cmd(h.eng, "emergency", {"close_all": True})
        self.assertTrue(r["ok"])
        self.assertEqual(h.st.open_trades(), [])
        self.assertEqual(h.eng.pending, {})
        self.assertTrue(h.eng.paused)

    def test_pause_resume_auto(self):
        h = Harness()
        run_cmd(h.eng, "pause", {})
        self.assertTrue(h.eng.paused)
        run_cmd(h.eng, "resume", {})
        self.assertFalse(h.eng.paused)
        run_cmd(h.eng, "auto_on", {})
        self.assertTrue(h.eng.auto)
        run_cmd(h.eng, "auto_off", {})
        self.assertFalse(h.eng.auto)

    def test_submit_times_out_without_main_loop(self):
        h = Harness()
        r = h.eng.submit("pause", {}, timeout=0.1)
        self.assertIsNone(r["ok"])
        self.assertIn("kuyrukta", r["message"])


if __name__ == "__main__":
    unittest.main()


class TestQuickCommandsDuringCycle(unittest.TestCase):
    def test_info_commands_answered_mid_cycle_others_deferred(self):
        h = Harness()
        msg = lambda i, t: {"update_id": i, "message": {"chat": {"id": h.cfg.telegram_chat_id}, "text": t}}  # noqa: E731
        batches = [[msg(1, "/panel"), msg(2, "/dur"), msg(3, "/ayarlar")]]
        h.tg.get_updates = lambda timeout=5: batches.pop(0) if batches else []
        h.eng.run_cycle()
        self.assertIn("Mobil panel", h.tg.texts())  # dongu icinde cevaplandi
        self.assertIn("Ayarlar", h.tg.texts())      # salt okunur: dongu icinde cevaplandi
        self.assertFalse(h.eng.paused)               # /dur dongu ortasinda uygulanmadi
        self.assertEqual(len(h.eng._deferred), 1)
        h.eng.handle_deferred()
        self.assertTrue(h.eng.paused)
        self.assertEqual(h.eng._deferred, [])


class TestPwaFiles(unittest.TestCase):
    """Kurulum dosyalari anahtarsiz verilir (gizli bilgi icermez); uygulama ve API anahtarsiz verilmez."""

    @classmethod
    def setUpClass(cls):
        from tests.helpers import settings
        cls.dash = Dashboard(settings(), api=RecordingAPI(), port=0).start()

    @classmethod
    def tearDownClass(cls):
        cls.dash.stop()

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.dash.port, timeout=10)
        c.request("GET", path, headers={"Host": f"127.0.0.1:{self.dash.port}"})
        r = c.getresponse()
        out = (r.status, r.getheader("Content-Type"), r.read())
        c.close()
        return out

    def test_public_install_files(self):
        st, ct, body = self.get("/manifest.webmanifest")
        self.assertEqual((st, ct), (200, "application/manifest+json"))
        m = json.loads(body)
        self.assertEqual((m["display"], m["start_url"]), ("standalone", "/"))
        sizes = {i["sizes"] for i in m["icons"]}
        self.assertTrue({"192x192", "512x512"} <= sizes)
        self.assertTrue(any(i.get("purpose") == "maskable" for i in m["icons"]))
        for i in m["icons"]:
            st, ct, body = self.get(i["src"])
            self.assertEqual((st, ct), (200, "image/png"), i["src"])
            self.assertTrue(body.startswith(b"\x89PNG"))
        st, ct, body = self.get("/sw.js")
        self.assertEqual(st, 200)
        self.assertIn(b'startsWith("/api/")', body)  # API asla onbellekten verilmez

    def test_app_and_api_still_need_auth(self):
        self.assertEqual(self.get("/")[0], 401)
        self.assertEqual(self.get("/app.js")[0], 401)
        self.assertEqual(self.get("/api/status")[0], 401)
        self.assertEqual(self.get("/icons/../app.js")[0], 401)
        self.assertEqual(self.get("/icons/yok.png")[0], 404)

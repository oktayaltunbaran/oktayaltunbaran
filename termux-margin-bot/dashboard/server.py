"""Mobil panel HTTP sunucusu — yalnizca Python standart kutuphanesi (Termux'ta derleme yok).

Guvenlik
--------
* Yalnizca 127.0.0.1'e baglanir: Wi-Fi'daki diger cihazlar erisemez.
* Erisim anahtari (data/dashboard_token, 0600): telefondaki baska uygulamalar da
  localhost'a istek atabilir; anahtar olmadan hicbir veri donmez.
  Ilk giris ?t=ANAHTAR ile; sonra HttpOnly + SameSite=Lax cerez (POST: Origin + CSRF).
* Host basligi kontrolu: DNS rebinding ile kotu niyetli bir sitenin tarayici
  uzerinden panele erismesini engeller.
* Katı CSP, nosniff, frame engeli; istek satirlari (anahtar iceren URL) loglanmaz.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import secrets
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import parse_qs, urlparse

from .api import DashboardAPI

log = logging.getLogger("bot.dashboard")
STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "mb_auth"
# Lightweight Charts 5.4.0'in ekledigi tek <style> blogunun hash'i (genel 'unsafe-inline' yerine)
LWC_STYLE_HASH = "'sha256-3pRED1tOXas1FXFoPb9TGCjmYe9XQsmO9OV23khV2nY='"
# Uygulama kurulumu (PWA) icin anahtarsiz verilen, gizli bilgi icermeyen dosyalar:
# tarayici manifest ve simgeleri cereze bakmadan ister.
PUBLIC_PATHS = {"/manifest.webmanifest", "/sw.js"}
mimetypes.add_type("application/manifest+json", ".webmanifest")


def load_token(data_dir: Path) -> str:
    p = data_dir / "dashboard_token"
    data_dir.mkdir(parents=True, exist_ok=True)
    if p.exists():
        tok = p.read_text().strip()
        if len(tok) >= 20:
            return tok
    tok = secrets.token_urlsafe(24)
    p.write_text(tok)
    os.chmod(p, 0o600)
    return tok


def csrf_for(token: str) -> str:
    """Oturum anahtarindan turetilen CSRF anahtari (yalnizca ayni kokenden okunabilen /api/status ile verilir)."""
    return hmac.new(token.encode(), b"csrf-v1", hashlib.sha256).hexdigest()


ACTION_RULES = {  # izinli islemler ve arguman dogrulamalari
    "approve": {"pid": re.compile(r"^[0-9a-f]{8}$")},
    "reject": {"pid": re.compile(r"^[0-9a-f]{8}$")},
    "close": {"trade_id": re.compile(r"^[0-9]{1,9}$")},
    "close_all": {},
    "pause": {},
    "resume": {},
    "auto_on": {},
    "auto_off": {},
    "emergency": {"close_all": re.compile(r"^(true|false)$")},
    # parola: yalnizca bellekte; loglanmaz, denetim kaydinda *** olarak gecer
    "unlock": {"passphrase": re.compile(r"^[^\x00-\x1f\x7f]{1,256}$")},
    "lock": {},
    # demo hesap (yalnizca MODE=paper; borsaya emir gitmez)
    "demo_open": {"symbol": re.compile(r"^[A-Z0-9]{1,20}(/USDT)?$"), "side": re.compile(r"^(long|short)$"),
                  "margin": re.compile(r"^[0-9]{1,7}(\.[0-9]{1,2})?$"), "leverage": re.compile(r"^([1-9]|1[0-9]|20)$"),
                  "sl": re.compile(r"^([0-9]{1,9}(\.[0-9]{1,12})?)?$"), "tp": re.compile(r"^([0-9]{1,9}(\.[0-9]{1,12})?)?$")},
    "demo_close": {"pos_id": re.compile(r"^[0-9]{1,9}$")},
    "demo_deposit": {"amount": re.compile(r"^[0-9]{1,7}(\.[0-9]{1,2})?$")},
}


class RateLimiter:
    def __init__(self, per_min: int):
        self.per_min = per_min
        self.hits: list = []
        self.lock = threading.Lock()

    def allow(self) -> bool:
        now = time.time()
        with self.lock:
            self.hits = [t for t in self.hits if now - t < 60]
            if len(self.hits) >= self.per_min:
                return False
            self.hits.append(now)
            return True


def make_handler(api: DashboardAPI, token: str, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}
    csrf = csrf_for(token)
    limiter = RateLimiter(20)
    seen_nonces: dict = {}
    nonce_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        server_version = "MarginBotPanel"
        sys_version = ""

        def log_message(self, fmt, *args):  # URL'de anahtar olabilir: istek satirini loglama
            return

        # ------------------------------------------------------------ yardimcilar
        def _headers(self, status: int, ctype: str, extra: Optional[dict] = None, cache: bool = False):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; script-src 'self'; style-src 'self' " + LWC_STYLE_HASH + "; img-src 'self' data:; "
                             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.send_header("Cache-Control", "public, max-age=3600" if cache else "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)

        def _json(self, status: int, obj) -> None:
            body = json.dumps(obj, default=str, separators=(",", ":")).encode()
            self._headers(status, "application/json; charset=utf-8", {"Content-Length": str(len(body))})
            self.end_headers()
            self.wfile.write(body)

        def _authed(self, qs: dict) -> Tuple[bool, bool]:
            """(yetkili_mi, url_anahtariyla_mi)"""
            c = SimpleCookie(self.headers.get("Cookie", ""))
            if COOKIE in c and hmac.compare_digest(c[COOKIE].value, token):
                return True, False
            t = (qs.get("t") or [""])[0].strip()
            if "t=" in t:  # kilit sayfasina tum baglanti yapistirildiysa
                t = t.rsplit("t=", 1)[1].split("&", 1)[0].strip()
            if t and hmac.compare_digest(t, token):
                return True, True
            return False, False

        # ------------------------------------------------------------ GET
        def do_GET(self):  # noqa: N802
            if self.headers.get("Host", "") not in allowed_hosts:
                return self._json(421, {"error": "gecersiz host"})
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            if url.path in PUBLIC_PATHS or (url.path.startswith("/icons/") and url.path.endswith(".png")):
                return self._static(url.path)
            ok, via_url = self._authed(qs)
            if not ok:
                if url.path.startswith("/api/"):
                    return self._json(401, {"error": "yetkisiz"})
                wrong = "t" in qs
                body = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                        "<title>Panel kilitli</title><body>"
                        "<h3>Panel kilitli</h3>"
                        + ("<p><b>Baglanti gecersiz.</b> Telegram'dan yeni /panel baglantisi alin.</p>" if wrong else "")
                        + "<p>1) Telegram'da botunuza <b>/panel</b> yazin.</p>"
                        "<p>2) Gelen baglantiya <b>basili tutun &rarr; Kopyala</b>.</p>"
                        "<p>3) Asagiya yapistirip <b>Giris</b>'e basin. (Bir kez yeterli.)</p>"
                        "<form method=get action='/'>"
                        "<input name=t autocomplete=off autocapitalize=off spellcheck=false "
                        "size=34 placeholder='http://127.0.0.1:8000/?t=...'>"
                        "<p><button type=submit>Giris</button></p>"
                        "</form>").encode()
                self._headers(401, "text/html; charset=utf-8", {"Content-Length": str(len(body))})
                self.end_headers()
                self.wfile.write(body)
                return
            if via_url:  # anahtari URL'den cerezlere tasi, adres cubugunda birakma
                self._headers(303, "text/plain", {
                    "Location": "/",
                    "Set-Cookie": f"{COOKIE}={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age=31536000",
                })
                self.end_headers()
                return
            try:
                if url.path.startswith("/api/"):
                    return self._api(url.path[5:], qs)
                return self._static(url.path)
            except BrokenPipeError:
                return
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                log.exception("panel %s", url.path)
                return self._json(500, {"error": f"{type(e).__name__}: {str(e)[:200]}"})

        # ------------------------------------------------------------ POST (islemler)
        def do_POST(self):  # noqa: N802
            if self.headers.get("Host", "") not in allowed_hosts:
                return self._json(421, {"error": "gecersiz host"})
            c = SimpleCookie(self.headers.get("Cookie", ""))
            if COOKIE not in c or not hmac.compare_digest(c[COOKIE].value, token):
                return self._json(401, {"error": "yetkisiz"})  # islemler icin URL anahtari KABUL EDILMEZ
            if self.headers.get("Origin", "") not in allowed_origins:
                return self._json(403, {"error": "gecersiz kaynak (Origin)"})
            if not hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), csrf):
                return self._json(403, {"error": "CSRF dogrulamasi basarisiz; sayfayi yenileyin"})
            if not (self.headers.get("Content-Type", "").startswith("application/json")):
                return self._json(415, {"error": "JSON bekleniyor"})
            if urlparse(self.path).path != "/api/action":
                return self._json(404, {"error": "bulunamadi"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if not (0 < n <= 2048):
                return self._json(413, {"error": "gecersiz govde boyutu"})
            try:
                body = json.loads(self.rfile.read(n))
            except ValueError:
                return self._json(400, {"error": "gecersiz JSON"})
            if not isinstance(body, dict):
                return self._json(400, {"error": "gecersiz istek"})
            action, args, nonce = body.get("action"), body.get("args") or {}, str(body.get("nonce", ""))
            rules = ACTION_RULES.get(action)
            if rules is None or not isinstance(args, dict) or set(args) - set(rules):
                return self._json(400, {"error": "izin verilmeyen islem veya arguman"})
            clean = {}
            for k, rx in rules.items():
                if k == "passphrase" and not isinstance(args.get(k), str):
                    return self._json(400, {"error": "gecersiz arguman: passphrase"})
                v = str(args.get(k, "")).lower() if k == "close_all" else str(args.get(k, ""))
                if k == "close_all" and k not in args:
                    v = "false"
                if not rx.match(v):
                    return self._json(400, {"error": f"gecersiz arguman: {k}"})
                clean[k] = (v == "true") if k == "close_all" else (int(v) if k == "trade_id" else v)
            if not re.match(r"^[A-Za-z0-9_-]{8,64}$", nonce):
                return self._json(400, {"error": "nonce gerekli"})
            with nonce_lock:  # cift dokunma / tekrar gonderim korumasi
                now = time.time()
                for k in [k for k, t in seen_nonces.items() if now - t > 600]:
                    seen_nonces.pop(k, None)
                if nonce in seen_nonces:
                    return self._json(409, {"error": "bu islem zaten gonderildi"})
                seen_nonces[nonce] = now
            if not limiter.allow():
                return self._json(429, {"error": "cok fazla islem; 1 dk bekleyin"})
            try:
                return self._json(200, api.action(action, clean))
            except Exception as e:  # noqa: BLE001
                log.exception("panel islemi %s", action)
                return self._json(500, {"error": f"{type(e).__name__}: {str(e)[:200]}"})

        def _api(self, name: str, qs: dict):
            q = {k: v[0] for k, v in qs.items()}
            routes = {
                "status": lambda: {**api.status(), "csrf": csrf},
                "prices": lambda: api.prices(),
                "perps": lambda: api.perps(),
                "universe": lambda: api.universe(),
                "signals": lambda: api.signals(),
                "positions": lambda: api.positions(),
                "history": lambda: api.history(),
                "risk": lambda: api.risk(),
                "overview": lambda: api.overview(),
                "portfolio": lambda: api.portfolio(),
                "scanner": lambda: api.scanner(),
                "scorecard": lambda: api.scorecard(),
                "experiment": lambda: api.experiment(),
                "demo": lambda: api.demo_state(),
                "pending": lambda: api.pending(),
                "candles": lambda: api.candles(q.get("symbol", "BTC/USDT"), q.get("tf", "2h"),
                                               int(q.get("limit", 300))),
                "analysis": lambda: api.analysis(q.get("symbol", "BTC/USDT")),
            }
            fn = routes.get(name)
            if fn is None:
                return self._json(404, {"error": "bilinmeyen uc nokta"})
            return self._json(200, fn())

        def _static(self, path: str):
            if path in ("", "/"):
                path = "/index.html"
            target = (STATIC / path.lstrip("/")).resolve()
            if STATIC not in target.parents or not target.is_file():  # dizin disina cikma engeli
                return self._json(404, {"error": "bulunamadi"})
            data = target.read_bytes()
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self._headers(200, ctype, {"Content-Length": str(len(data))}, cache="vendor" in target.parts)
            self.end_headers()
            self.wfile.write(data)

    return Handler


class Dashboard:
    def __init__(self, cfg, engine=None, api: Optional[DashboardAPI] = None, port: Optional[int] = None):
        self.cfg = cfg
        self.port = port if port is not None else cfg.dashboard_port
        self.token = load_token(cfg.data_dir)
        self.api = api or DashboardAPI(cfg, engine)
        self.httpd: Optional[ThreadingHTTPServer] = None
        self.thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?t={self.token}"

    def start(self) -> "Dashboard":
        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), make_handler(self.api, self.token, self.port))
        self.httpd.daemon_threads = True
        if self.port == 0:
            self.port = self.httpd.server_address[1]
            self.httpd.RequestHandlerClass = make_handler(self.api, self.token, self.port)
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="dashboard", daemon=True)
        self.thread.start()
        if not self.cfg.is_live:  # demo hesap izleyicisi: stop/hedef/likidasyon
            self._demo_stop = threading.Event()
            threading.Thread(target=self._demo_loop, name="demo", daemon=True).start()
        log.info("Panel 127.0.0.1:%s adresinde calisiyor", self.port)
        return self

    def _demo_loop(self) -> None:
        while not self._demo_stop.wait(10):
            try:
                if self.api.demo.open_positions():
                    self.api.demo.tick()
            except Exception as e:  # noqa: BLE001
                log.info("demo izleme: %s", e)

    def stop(self) -> None:
        if getattr(self, "_demo_stop", None):
            self._demo_stop.set()
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()

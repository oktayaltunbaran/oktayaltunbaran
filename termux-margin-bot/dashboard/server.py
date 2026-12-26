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

import base64
import hashlib
import hmac
import json
import logging
import math
import mimetypes
import os
import re
import secrets
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import parse_qs, urlparse

from bot.clock import elapsed
from bot.logger import scrub as mask

from .api import DashboardAPI
from .pin import PinStore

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


def same(a: str, b: str) -> bool:
    """Sabit sureli karsilastirma. compare_digest metinde yalniz ASCII kabul eder: 'ş' iceren istek hata degil, yanlistir."""
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode())


def dumps(obj) -> bytes:
    """JSON. NaN/sonsuz tarayicida gecersizdir (tek bozuk sayi butun ekrani dusururdu): bos (null) gider."""
    try:
        return json.dumps(obj, default=str, separators=(",", ":"), allow_nan=False).encode()
    except ValueError:
        def fix(x):
            if isinstance(x, float):
                return x if math.isfinite(x) else None
            if isinstance(x, dict):
                return {k: fix(v) for k, v in x.items()}
            return [fix(v) for v in x] if isinstance(x, (list, tuple)) else x
        return json.dumps(fix(obj), default=str, separators=(",", ":")).encode()


STREAM_MAX = 4        # ayni anda canli akis baglantisi
STREAM_LIFE = 600     # sn; sonra kapanir, EventSource kendiliginden yeniden baglanir
STREAM_EVERY = 2.0    # sn; olay araligi (REST yoklamasi)
STREAM_EVERY_WS = 1.0  # H2: borsa WebSocket yayini canliyken (Binance saniyede bir yayinlar)
CLIENTLOG_MAX_BODY = 1024
CLIENTLOG_PER_MIN = 10
_SECRETISH = re.compile(r"[A-Za-z0-9_\-]{20,}")   # oturum anahtari, API anahtari, token benzeri her sey
_QUERY = re.compile(r"\?[^\s'\"]*")               # URL sorgu dizgisi (?t=... dahil)
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}")


def scrub(text: str, limit: int = 300) -> str:
    """Panel JS hata metnini kaydetmeden once ayiklar: sorgu dizgisi, uzun anahtar benzeri dizgi, e-posta."""
    t = "".join(ch for ch in str(text) if ch >= " " and ch != "\x7f")
    t = _QUERY.sub("?[gizli]", t)
    t = _EMAIL.sub("[gizli]", t)
    t = _SECRETISH.sub("[gizli]", t)
    return t[:limit]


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
            self.hits = [t for t in self.hits if elapsed(t, now) < 60]
            if len(self.hits) >= self.per_min:
                return False
            self.hits.append(now)
            return True


LOGIN_MAX_BODY = 256
LOCK_CSS = ("body{font:16px system-ui,sans-serif;background:#0a0e17;color:#e6e9ef;"
            "max-width:420px;margin:0 auto;padding:24px 16px}input,button{font:inherit;width:100%;box-sizing:border-box;"
            "padding:12px;margin:6px 0;border-radius:10px;border:1px solid #2a3245;background:#121826;color:inherit}"
            "button{background:#2f6fed;border:0;font-weight:600}.e{color:#ff6b6b}.m{color:#8a93a6;font-size:14px}"
            "details{margin-top:28px}")
# Kilit sayfasinin tek satir ici stili: genel 'unsafe-inline' yerine yalnizca bu blogun hash'i
LOCK_STYLE_HASH = "'sha256-" + base64.b64encode(hashlib.sha256(LOCK_CSS.encode()).digest()).decode() + "'"
COOKIE_HEADER = "{name}={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age=31536000"


def lock_page(pin_set: bool, msg: str = "") -> bytes:
    """Kilit sayfasi: PIN ayarliysa PIN formu (onerilen), her zaman Telegram baglantisi yolu da."""
    head = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            "<meta name=referrer content=same-origin><title>ORION · kilitli</title><style>" + LOCK_CSS + "</style><body><h2>🔒 Panel kilitli</h2>")
    err = f"<p class=e><b>{msg}</b></p>" if msg else ""
    if pin_set:
        pin = ("<form method=post action='/login'>"
               "<input name=pin type=password inputmode=numeric pattern='[0-9]*' autocomplete=current-password "
               "maxlength=8 placeholder='PIN' autofocus required>"
               "<button type=submit>Giriş</button></form>"
               "<p class=m>Bu cihaz 1 yıl hatırlanır. PIN'i unuttuysanız Termux'ta: "
               "<code>python main.py panel-pin</code></p>")
    else:
        pin = ("<p class=m>Kalıcı giriş için Termux'ta bir kez PIN belirleyin: "
               "<code>python main.py panel-pin</code></p>")
    link = ("<details" + ("" if pin_set else " open") + "><summary>Telegram bağlantısıyla giriş</summary>"
            "<p>1) Telegram'da botunuza <b>/panel</b> yazın.</p>"
            "<p>2) Gelen bağlantıya <b>basılı tutun &rarr; Kopyala</b>.</p>"
            "<p>3) Aşağıya yapıştırıp <b>Giriş</b>'e başın.</p>"
            "<form method=get action='/'>"
            "<input name=t autocomplete=off autocapitalize=off spellcheck=false "
            "placeholder='http://127.0.0.1:8000/?t=...'>"
            "<button type=submit>Giriş</button></form></details>")
    return (head + err + pin + link).encode()


def make_handler(api: DashboardAPI, token: str, port: int, pins: Optional[PinStore] = None,
                 notify=None, client_errors: Optional[deque] = None, stream_stop: Optional[threading.Event] = None):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}
    csrf = csrf_for(token)
    limiter = RateLimiter(20)
    log_limiter = RateLimiter(CLIENTLOG_PER_MIN)  # JS hata gunlugu islem butcesini tuketmez
    client_errors = client_errors if client_errors is not None else deque(maxlen=30)
    stream_stop = stream_stop if stream_stop is not None else threading.Event()
    seen_nonces: dict = {}
    nonce_lock = threading.Lock()

    streams = [0]
    streams_lock = threading.Lock()

    def _with_errors(r):
        r["data"]["client_errors"] = list(client_errors)[::-1]
        return r

    class Handler(BaseHTTPRequestHandler):
        server_version = "MarginBotPanel"
        sys_version = ""
        timeout = 30  # sn: donmus sekme okumuyor/yazmiyorsa baglanti birakilir (canli akis hakki tukenmesin)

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
                             "default-src 'self'; script-src 'self'; style-src 'self' " + LWC_STYLE_HASH + " " + LOCK_STYLE_HASH
                             + "; img-src 'self' data:; "
                             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.send_header("Cache-Control", "public, max-age=3600" if cache else "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)

        def _reply(self, status: int, ctype: str, body: bytes, extra: Optional[dict] = None, cache: bool = False) -> None:
            try:
                self._headers(status, ctype, {"Content-Length": str(len(body)), **(extra or {})}, cache)
                self.end_headers()
                self.wfile.write(body)
            except OSError:  # tarayici ayrildi (sekme kapandi) ya da okumuyor
                self.close_connection = True

        def _json(self, status: int, obj) -> None:
            ms = getattr(self, "_timing", None)
            self._reply(status, "application/json; charset=utf-8", dumps(obj),
                        {"Server-Timing": f"app;dur={ms}"} if ms is not None else None)

        def _fail(self, e: Exception) -> None:
            self._json(500, {"error": mask(f"{type(e).__name__}: {str(e)}")[:240]})

        def _cookie_ok(self) -> bool:
            """Oturum cerezi. Elle ayristirilir: 127.0.0.1'deki baska bir uygulamanin bozuk adli cerezi SimpleCookie'yi
            dusurur, panel hic acilmazdi."""
            for part in self.headers.get("Cookie", "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == COOKIE and same(v.strip().strip('"'), token):
                    return True
            return False

        def _authed(self, qs: dict) -> Tuple[bool, bool]:
            """(yetkili_mi, url_anahtariyla_mi)"""
            if self._cookie_ok():
                return True, False
            t = (qs.get("t") or [""])[0].strip()
            if "t=" in t:  # kilit sayfasina tum baglanti yapistirildiysa
                t = t.rsplit("t=", 1)[1].split("&", 1)[0].strip()
            if t and same(t, token):
                return True, True
            return False, False

        # ------------------------------------------------------------ GET
        def do_GET(self):  # noqa: N802
            if self.headers.get("Host", "") not in allowed_hosts:
                return self._json(421, {"error": "geçersiz host"})
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            if url.path in PUBLIC_PATHS or (url.path.startswith("/icons/") and url.path.endswith(".png")):
                return self._static(url.path)
            ok, via_url = self._authed(qs)
            if not ok:
                if url.path.startswith("/api/"):
                    return self._json(401, {"error": "yetkisiz"})
                return self._lock(401, "Bağlantı geçersiz. Telegram'dan yeni /panel bağlantısı alın." if "t" in qs else "")
            if via_url:  # anahtari URL'den cerezlere tasi, adres cubugunda birakma
                return self._enter()
            try:
                if url.path.startswith("/api/"):
                    return self._api(url.path[5:], qs)
                return self._static(url.path)
            except ValueError as e:
                return self._json(400, {"error": mask(str(e))})
            except Exception as e:  # noqa: BLE001
                log.exception("panel %s", url.path)
                return self._fail(e)

        # ------------------------------------------------------------ POST (islemler)
        def _say(self, text: str) -> None:
            if notify is not None:
                try:
                    notify(text)
                except Exception:  # noqa: BLE001
                    log.info("panel bildirimi gonderilemedi")

        def _enter(self) -> None:
            """Giris tamam: cerezi ver, ana sayfaya yonlendir."""
            self._reply(303, "text/plain", b"", {"Location": "/", "Set-Cookie": COOKIE_HEADER.format(name=COOKIE, token=token)})

        def _lock(self, status: int, msg: str) -> None:
            self._reply(status, "text/html; charset=utf-8", lock_page(bool(pins and pins.is_set()), msg))

        def _login(self):
            """PIN ile giris (form POST). PIN hicbir yere yazilmaz; basarida ayni HttpOnly cerez."""
            origin = self.headers.get("Origin", "")
            # Tarayici no-referrer politikasinda form gonderiminde "Origin: null" yollayabilir; o durumda
            # sayfa kodunun degistiremedigi Sec-Fetch-Site: same-origin basligi aranir.
            if origin not in allowed_origins and not (origin == "null"
                                                      and self.headers.get("Sec-Fetch-Site", "") == "same-origin"):
                return self._json(403, {"error": "geçersiz kaynak (Origin)"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if not (0 < n <= LOGIN_MAX_BODY):
                return self._json(413, {"error": "geçersiz gövde boyutu"})
            pin = (parse_qs(self.rfile.read(n).decode("ascii", "replace")).get("pin") or [""])[0]
            if pins is None or not pins.is_set():
                return self._lock(401, "PIN ayarlı değil.")
            before = pins.failures()
            ok, wait, fails = pins.verify(pin)
            if ok:
                self._say("🔐 Panele PIN ile giriş yapıldı (bu cihaz 1 yıl hatırlanacak).")
                return self._enter()
            if fails != before and fails in (3, 5, 10, 20):  # beklemedeyken sayac artmaz: ayni mesaj yinelenmesin
                self._say(f"🔐 Panele {fails} kez hatalı PIN girildi. Siz değilseniz telefonu kontrol edin.")
            if wait:
                return self._lock(429, f"Çok fazla hatalı deneme. {wait} sn sonra tekrar deneyin.")
            return self._lock(401, "PIN yanlış.")

        def do_POST(self):  # noqa: N802
            if self.headers.get("Host", "") not in allowed_hosts:
                return self._json(421, {"error": "geçersiz host"})
            if urlparse(self.path).path == "/login":
                return self._login()
            if not self._cookie_ok():
                return self._json(401, {"error": "yetkisiz"})  # islemler icin URL anahtari KABUL EDILMEZ
            if self.headers.get("Origin", "") not in allowed_origins:
                return self._json(403, {"error": "geçersiz kaynak (Origin)"})
            if not same(self.headers.get("X-CSRF-Token", ""), csrf):
                return self._json(403, {"error": "CSRF doğrulaması başarısız; sayfayı yenileyin"})
            if not (self.headers.get("Content-Type", "").startswith("application/json")):
                return self._json(415, {"error": "JSON bekleniyor"})
            if urlparse(self.path).path == "/api/clientlog":
                return self._clientlog()
            if urlparse(self.path).path != "/api/action":
                return self._json(404, {"error": "bulunamadı"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if not (0 < n <= 2048):
                return self._json(413, {"error": "geçersiz gövde boyutu"})
            try:
                body = json.loads(self.rfile.read(n))
            except ValueError:
                return self._json(400, {"error": "geçersiz JSON"})
            if not isinstance(body, dict):
                return self._json(400, {"error": "geçersiz istek"})
            action, args, nonce = body.get("action"), body.get("args") or {}, str(body.get("nonce", ""))
            rules = ACTION_RULES.get(action)
            if rules is None or not isinstance(args, dict) or set(args) - set(rules):
                return self._json(400, {"error": "izin verilmeyen işlem veya argüman"})
            clean = {}
            for k, rx in rules.items():
                if k == "passphrase" and not isinstance(args.get(k), str):
                    return self._json(400, {"error": "geçersiz argüman: passphrase"})
                v = str(args.get(k, "")).lower() if k == "close_all" else str(args.get(k, ""))
                if k == "close_all" and k not in args:
                    v = "false"
                if not rx.fullmatch(v):  # match + $ sondaki satir sonunu kabul eder ("long\n")
                    return self._json(400, {"error": f"geçersiz argüman: {k}"})
                clean[k] = (v == "true") if k == "close_all" else (int(v) if k == "trade_id" else v)
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", nonce):
                return self._json(400, {"error": "nonce gerekli"})
            with nonce_lock:  # cift dokunma / tekrar gonderim korumasi
                now = time.time()
                for k in [k for k, t in seen_nonces.items() if now - t > 600]:
                    seen_nonces.pop(k, None)
                if nonce in seen_nonces:
                    return self._json(409, {"error": "bu işlem zaten gönderildi"})
                seen_nonces[nonce] = now
            if not limiter.allow():
                return self._json(429, {"error": "çok fazla işlem; 1 dk bekleyin"})
            try:
                return self._json(200, api.action(action, clean))
            except Exception as e:  # noqa: BLE001
                log.exception("panel islemi %s", action)
                return self._fail(e)

        def _clientlog(self):
            """Panel JS hatasi: yalniz kayit (islem yok). Govde {msg, src, line}; ayiklanir, sinirli tutulur."""
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if not (0 < n <= CLIENTLOG_MAX_BODY):
                return self._json(413, {"error": "geçersiz gövde boyutu"})
            try:
                body = json.loads(self.rfile.read(n))
            except ValueError:
                return self._json(400, {"error": "geçersiz JSON"})
            if (not isinstance(body, dict) or set(body) - {"msg", "src", "line"} or not isinstance(body.get("msg"), str)
                    or not isinstance(body.get("src", ""), str) or not isinstance(body.get("line", 0), int)):
                return self._json(400, {"error": "geçersiz istek"})
            if not log_limiter.allow():
                return self._json(429, {"error": "çok fazla hata kaydı"})
            src = urlparse(body.get("src") or "").path.rsplit("/", 1)[-1]
            src = src if re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", src) else "?"
            e = {"ts": int(time.time() * 1000), "msg": scrub(body["msg"]), "src": src,
                 "line": max(0, min(int(body.get("line") or 0), 10 ** 7))}
            client_errors.append(e)
            log.warning("panel JS hatasi: %s (%s:%s)", e["msg"], e["src"], e["line"])
            return self._json(200, {"ok": True})

        def _api(self, name: str, qs: dict):
            q = {k: v[0] for k, v in qs.items()}
            routes = {
                "status": lambda: {**api.status(), "csrf": csrf},
                "prices": lambda: api.prices(),
                "perps": lambda: api.perps(),
                "universe": lambda: api.universe(),
                "signals": lambda: api.signals(),
                "watch": lambda: api.watch(),
                "hyperliquid": lambda: api.hyperliquid(),
                "positions": lambda: api.positions(),
                "history": lambda: api.history(),
                "trades": lambda: api.trades(q.get("result", ""), q.get("coin", "")[:20], int(q.get("days", 0)),
                                             int(q.get("offset", 0))),
                "trade": lambda: api.trade(int(q.get("id", 0))),
                "risk": lambda: api.risk(),
                "health": lambda: api.health(),
                "home": lambda: api.home(),
                "settings": lambda: api.settings(),
                "shadows": lambda: api.shadows(),
                "why": lambda: api.why(q.get("period", "24h")),
                "overview": lambda: api.overview(),
                "portfolio": lambda: api.portfolio(),
                "scanner": lambda: api.scanner(),
                "scorecard": lambda: api.scorecard(),
                "experiment": lambda: api.experiment(),
                "diag": lambda: _with_errors(api.diag()),
                "demo": lambda: api.demo_state(),
                "pending": lambda: api.pending(),
                "candles": lambda: api.candles(q.get("symbol", "BTC/USDT"), q.get("tf", "2h"),
                                               int(q.get("limit", 300))),
                "analysis": lambda: api.analysis(q.get("symbol", "BTC/USDT")),
            }
            if name == "stream":
                return self._stream(q)
            fn = routes.get(name)
            if fn is None:
                return self._json(404, {"error": "bilinmeyen uç nokta"})
            t0 = time.perf_counter()
            out = fn()
            ms = round((time.perf_counter() - t0) * 1000, 1)
            perf = getattr(api, "perf", None)
            if isinstance(perf, dict):
                perf.setdefault(name, deque(maxlen=50)).append(ms)  # H0: telefonda gercek sure (🩺 karti)
            self._timing = ms
            return self._json(200, out)

        def _stream(self, q: dict):
            """H1/H2 canli akis (Server-Sent Events): 1-2 sn'de bir pozisyon fiyat/K-Z + izlenen coinler + DB imzasi.
            Yalniz okur. En fazla STREAM_MAX baglanti; STREAM_LIFE sn sonra kapanir (istemci yeniden baglanir)."""
            w = q.get("w", "")
            if w and not re.fullmatch(r"[A-Z0-9]{1,20}(,[A-Z0-9]{1,20}){0,39}", w):
                return self._json(400, {"error": "geçersiz izleme listesi"})
            watch = [x for x in w.split(",") if x]
            with streams_lock:
                if streams[0] >= STREAM_MAX:
                    return self._json(429, {"error": "çok fazla canlı bağlantı"})
                streams[0] += 1
            feed, sid = getattr(api, "feed", None), None
            try:
                sid = feed.subscribe(watch) if feed is not None else None
                self._headers(200, "text/event-stream; charset=utf-8", {"X-Accel-Buffering": "no"})
                self.end_headers()
                if feed is not None:  # ilk olay bos gitmesin: akisin ilk fiyatini kisa sure bekle
                    for _ in range(30):
                        if feed.fresh() or stream_stop.is_set():
                            break
                        time.sleep(0.1)
                end = time.time() + STREAM_LIFE
                while time.time() < end and not stream_stop.is_set():
                    self.wfile.write(b"event: tick\ndata: " + dumps(api.stream_tick(watch)) + b"\n\n")
                    self.wfile.flush()
                    live_ws = feed is not None and getattr(feed, "ws_live", lambda: False)()
                    stream_stop.wait(STREAM_EVERY_WS if live_ws else STREAM_EVERY)
            except OSError:
                pass  # istemci ayrildi (sekme arka plana gecti / kapandi / dondu)
            except Exception as e:  # noqa: BLE001 - basliklar gitti: hata yaniti yazilamaz, istemci yeniden baglanir
                log.warning("canli akis: %s: %s", type(e).__name__, e)
            finally:
                if sid is not None:
                    feed.unsubscribe(sid)
                with streams_lock:
                    streams[0] -= 1
            self.close_connection = True

        def _static(self, path: str):
            if path in ("", "/"):
                path = "/index.html"
            target = (STATIC / path.lstrip("/")).resolve()
            if STATIC not in target.parents or not target.is_file():  # dizin disina cikma engeli
                return self._json(404, {"error": "bulunamadı"})
            data = target.read_bytes()
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self._reply(200, ctype, data, cache="vendor" in target.parts)

    return Handler


class Dashboard:
    def __init__(self, cfg, engine=None, api: Optional[DashboardAPI] = None, port: Optional[int] = None,
                 notify=None):
        self.cfg = cfg
        self.port = port if port is not None else cfg.dashboard_port
        self.token = load_token(cfg.data_dir)
        self.pins = PinStore(cfg.data_dir / "panel_pin.json")
        # Telegram istemcisi is parcaciklari arasinda paylasilmaz: bildirim motorun kuyruguna gider.
        q = getattr(engine, "panel_notices", None)
        self.notify = notify or (q.put if q is not None else None)
        self.api = api or DashboardAPI(cfg, engine)
        self.client_errors: deque = deque(maxlen=30)  # panel JS hatalari (ayiklanmis, yalniz bellekte + log)
        self.stream_stop = threading.Event()
        if getattr(self.api, "feed", None) is None and api is None:  # testler kendi akisini baglar
            from .live import LiveFeed
            self.api.feed = LiveFeed(cfg.exec_exchange, needed_venues=self.api.needed_venues)
        self.httpd: Optional[ThreadingHTTPServer] = None
        self.thread: Optional[threading.Thread] = None

    def api_errors(self) -> list:
        return list(self.client_errors)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?t={self.token}"

    def start(self) -> "Dashboard":
        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), make_handler(self.api, self.token, self.port, self.pins, self.notify, self.client_errors, self.stream_stop))
        self.httpd.daemon_threads = True
        if self.port == 0:
            self.port = self.httpd.server_address[1]
            self.httpd.RequestHandlerClass = make_handler(self.api, self.token, self.port, self.pins, self.notify, self.client_errors, self.stream_stop)
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="dashboard", daemon=True)
        self.thread.start()
        if getattr(self.api, "feed", None) is not None:
            self.api.feed.start()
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
        self.stream_stop.set()
        if getattr(self.api, "feed", None) is not None:
            self.api.feed.stop()
        if getattr(self, "_demo_stop", None):
            self._demo_stop.set()
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()

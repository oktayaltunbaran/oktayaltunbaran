"""Minimal, bagimliliksiz (yalnizca requests) Telegram Bot API istemcisi.

* Long polling (getUpdates) -> webhook / acik port gerekmez; mobil ag ve NAT
  arkasinda sorunsuz calisir.
* Telegram'a ulasilamazsa bot beklemez: artan bir sure hic denenmez (tarama ve stop bekcisi surer), giden mesajlar
  saklanir ve ulasilinca zamaniyla birlikte gonderilir. 429 (flood) yanitinda da ``retry_after`` kadar boyle beklenir.
* Token URL'de bulundugu icin istek URL'leri asla log'a yazilmaz.
* Yalnizca yetkili chat id'den gelen mesajlar/islemler kabul edilir
  (kontrol engine.py'de).
"""

from __future__ import annotations

import html
import logging
import re
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Tuple

import requests

from .clock import elapsed

log = logging.getLogger("bot.telegram")

MAX_LEN = 4000  # Telegram limiti 4096; HTML etiketleri icin pay


def esc(s: Any) -> str:
    return html.escape(str(s), quote=False)


def plain(text: str) -> str:
    """HTML etiketlerini kaldirip duz metne cevirir (bicimlendirme hatasinda yedek gonderim)."""
    return html.unescape(re.sub(r"</?[a-zA-Z][^<>]*>", "", text))


def split_text(text: str, limit: int = MAX_LEN) -> List[str]:
    """Uzun mesaji satir sonlarindan boler (etiketin ortasindan kesilip mesaj kaybolmasin)."""
    if len(text) <= limit:
        return [text]
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:  # tek satir sinirdan uzunsa zorunlu kesim
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    in_pre = False
    for n, part in enumerate(out):  # tablo parcalara bolunduyse her parca kendi basina gecerli HTML olsun
        part = "<pre>" + part if in_pre else part
        in_pre = part.rfind("<pre>") > part.rfind("</pre>")
        out[n] = part + "</pre>" if in_pre else part
    return out


class TelegramError(Exception):
    pass


class TelegramDown(TelegramError):
    """Telegram'a su an ulasilamiyor (ag, 5xx, hiz limiti): mesaj saklanir, sonra gonderilir."""


class Telegram:
    TIMEOUT = (5, 10)     # sn: baglanti, yanit
    PAUSE = 5             # sn: ulasilamayinca ilk ara; her basarisizlikta iki kati
    PAUSE_MAX = 300
    OUTBOX = 100          # en cok bu kadar mesaj saklanir (en eskisi duser)

    def __init__(self, token: str, chat_id: int, session: Optional[requests.Session] = None):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.chat_id = chat_id
        self.s = session or requests.Session()
        self.offset: Optional[int] = None
        self.outbox: Deque[Tuple[int, str, Any, bool]] = deque(maxlen=self.OUTBOX)  # (ms, metin, tuslar, sessiz)
        self._down = (0.0, 0.0)   # (ne zaman, kac sn): bu sure dolana kadar istek atilmaz
        self._fails = 0
        self._skip = False        # acilista eski komutlar atlanamadi: ilk baglantida atlanir

    def _call(self, method: str, payload: Dict[str, Any], timeout: Any = TIMEOUT) -> Any:
        if self._paused():
            raise TelegramDown(f"{method}: Telegram'a ulaşılamıyor")
        why, wait = "", 0
        for attempt in range(2):
            if attempt:
                time.sleep(1)
            try:
                r = self.s.post(self.base + method, json=payload, timeout=timeout)
            except requests.RequestException as e:
                why = type(e).__name__
                if isinstance(e, requests.Timeout):
                    break
                continue
            try:
                data = r.json()
            except ValueError:
                data = {"ok": False, "description": f"HTTP {r.status_code}"}
            if data.get("ok"):
                self._fails = 0
                return data.get("result")
            why = f"HTTP {r.status_code}"
            if r.status_code == 429:
                wait = int((data.get("parameters") or {}).get("retry_after", 5)) + 1
                break
            if r.status_code < 500:
                raise TelegramError(f"{method}: {data.get('description')}")
        self._fails += 1
        self._down = (time.time(), wait or min(self.PAUSE_MAX, self.PAUSE * 2 ** min(self._fails - 1, 10)))
        log.warning("Telegram %s: %s; %d sn denenmeyecek", method, why, self._down[1])
        raise TelegramDown(f"{method}: Telegram'a ulaşılamadı ({why})")

    def _paused(self) -> bool:
        return elapsed(self._down[0]) < self._down[1]

    # ---------- gonderim ----------
    def send(self, text: str, buttons: Optional[List[List[Dict[str, str]]]] = None, silent: bool = False) -> Optional[int]:
        """Mesaj numarasi. Ulasilamiyorsa None: mesaj saklanir, baglanti gelince gonderilir."""
        self.flush()
        msg_id, rest = self._deliver(text, buttons, silent)
        if rest and all(rest != m[1] for m in self.outbox):  # ayni uyari kesinti boyunca birikmesin
            self.outbox.append((int(time.time() * 1000), rest, buttons, silent))
        return msg_id

    def flush(self) -> None:
        """Saklanan mesajlari sirayla, zamanlariyla gonderir. Tussuz olanlar birlestirilir (hiz limiti)."""
        from .fmt import ts_str
        while self.outbox and not self._paused():
            batch = [self.outbox.popleft()]
            while self.outbox and not batch[0][2] and not self.outbox[0][2] and sum(len(m[1]) for m in batch) < MAX_LEN // 2:
                batch.append(self.outbox.popleft())
            buttons, silent = batch[0][2], all(m[3] for m in batch)
            msg_id, rest = self._deliver("\n\n".join((f"🕓 <i>Gecikmeli mesaj · {ts_str(ts)}</i>\n" if ts else "") + text
                                                     for ts, text, _, _ in batch), buttons, silent)
            if rest:  # yine kesildi: hic gitmediyse aynen, bir kismi gittiyse kalani (zamani metinde yazili) basa konur
                self.outbox.extendleft(reversed(batch if msg_id is None else [(0, rest, buttons, silent)]))
                return

    def _deliver(self, text: str, buttons, silent: bool) -> Tuple[Optional[int], str]:
        """(mesaj numarasi, gonderilemeyen kisim). Ikincisi yalniz Telegram'a ulasilamazsa dolu."""
        chunks = split_text(text) or [""]
        msg_id = None
        for n, chunk in enumerate(chunks):
            payload: Dict[str, Any] = {
                "chat_id": self.chat_id,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "disable_notification": silent,
            }
            if buttons and n == len(chunks) - 1:
                payload["reply_markup"] = {"inline_keyboard": buttons}
            try:
                try:
                    res = self._call("sendMessage", payload)
                except TelegramError as e:
                    if isinstance(e, TelegramDown) or "parse" not in str(e).lower():
                        raise
                    # Bicimlendirme hatasi (bozuk/kesik HTML): mesaj kaybolmasin, duz metin gonder
                    log.warning("HTML bicimi reddedildi, duz metin gonderiliyor: %s", e)
                    payload.pop("parse_mode", None)
                    payload["text"] = plain(chunk)
                    res = self._call("sendMessage", payload)
                msg_id = res.get("message_id") if res else None
            except TelegramDown:
                return msg_id, "\n".join(chunks[n:])
            except TelegramError as e:
                log.error("Mesaj gonderilemedi: %s", e)
        return msg_id, ""

    def edit(self, message_id: int, text: str) -> None:
        try:
            self._call(
                "editMessageText",
                {"chat_id": self.chat_id, "message_id": message_id, "text": text[:MAX_LEN], "parse_mode": "HTML"},
            )
        except TelegramError as e:
            log.warning("Mesaj duzenlenemedi: %s", e)

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        try:
            self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190]})
        except TelegramError as e:
            log.debug("answerCallbackQuery: %s", e)

    def set_commands(self, commands: List[tuple]) -> None:
        try:
            self._call("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in commands]})
        except TelegramError as e:
            log.warning("Komut listesi ayarlanamadi: %s", e)

    # ---------- alim ----------
    def get_updates(self, timeout: int = 10) -> List[Dict[str, Any]]:
        """Yeni komutlar. Ulasilamazsa bos liste: ana dongu en cok 3 sn, tur icindeki yoklama (timeout=0) hic beklemez."""
        if self._skip:
            self.skip_pending()
        payload: Dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if self.offset is not None:
            payload["offset"] = self.offset
        try:
            res = self._call("getUpdates", payload, timeout=(self.TIMEOUT[0], timeout + self.TIMEOUT[1]))
        except TelegramError as e:
            if not isinstance(e, TelegramDown):
                log.warning("getUpdates: %s", e)
            time.sleep(min(3, timeout))
            return []
        updates = res or []
        if updates:
            self.offset = max(u["update_id"] for u in updates) + 1
        self.flush()
        return updates

    def skip_pending(self) -> None:
        """Bot kapaliyken birikmis eski komutlari (or. eski bir 'AC' tusu) yok say."""
        try:
            res = self._call("getUpdates", {"offset": -1, "timeout": 0})
            if res:
                self.offset = res[-1]["update_id"] + 1
            self._skip = False
        except TelegramError as e:
            self._skip = True  # telefon acilisinda ag henuz yoktur; eski komutlar ag gelince islenmesin
            log.debug("skip_pending: %s", e)

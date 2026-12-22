"""Panel PIN'i: cerez kaybolunca (yeni tarayici, uygulama, temizlik) kalici giris icin kullanicinin kendi PIN'i.

Guvenlik
--------
* PIN yalnizca Termux'tan belirlenir (`python main.py panel-pin`); panelden/Telegram'dan degistirilemez.
* Diskte yalnizca tuzlu scrypt karmasi (data/panel_pin.json, 0600, atomik yazma); PIN loga yazilmaz.
* 6-8 rakam; tek rakam tekrari ve ardisik diziler reddedilir.
* 5 hatali denemeden sonra artan bekleme (60 sn, 120 sn, ... en fazla 1 saat); sayac diskte tutulur,
  yeniden baslatma kilidi sifirlamaz. Beklemede dogru PIN de reddedilir.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Tuple

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1
FREE_TRIES = 5
MAX_WAIT_S = 3600


def valid_pin(pin: str) -> Optional[str]:
    """None = gecerli; aksi halde Turkce neden."""
    if not isinstance(pin, str) or not pin.isascii() or not pin.isdigit() or not (6 <= len(pin) <= 8):
        return "PIN 6-8 rakam olmali."
    if len(set(pin)) == 1:
        return "PIN tek rakamin tekrari olamaz."
    digits = [int(c) for c in pin]
    steps = {b - a for a, b in zip(digits, digits[1:])}
    if steps in ({1}, {-1}):
        return "PIN ardisik rakamlardan olusamaz."
    return None


def _hash(pin: str, salt: bytes) -> bytes:
    return hashlib.scrypt(pin.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)


class PinStore:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.clock = clock
        self.lock = threading.Lock()

    # ---------------------------------------------------------------- disk
    def _read(self) -> dict:
        try:
            d = json.loads(self.path.read_text())
            return d if isinstance(d, dict) and d.get("hash") and d.get("salt") else {}
        except (OSError, ValueError):
            return {}

    def _write(self, d: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(d, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    # ---------------------------------------------------------------- api
    def is_set(self) -> bool:
        return bool(self._read())

    def failures(self) -> int:
        return int(self._read().get("failures", 0))

    def set(self, pin: str) -> None:
        err = valid_pin(pin)
        if err:
            raise ValueError(err)
        salt = secrets.token_bytes(16)
        with self.lock:
            self._write({"v": 1, "kdf": {"name": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P},
                         "salt": base64.b64encode(salt).decode(), "hash": base64.b64encode(_hash(pin, salt)).decode(),
                         "failures": 0, "locked_until": 0})

    def clear(self) -> None:
        with self.lock:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass

    def verify(self, pin: str) -> Tuple[bool, int, int]:
        """(dogru_mu, bekleme_sn, hata_sayisi). PIN yoksa her zaman (False, 0, 0)."""
        with self.lock:
            d = self._read()
            if not d:
                return False, 0, 0
            now = self.clock()
            wait = int(max(0.0, float(d.get("locked_until", 0)) - now) + 0.999)
            if wait > 0:
                return False, wait, int(d.get("failures", 0))
            try:
                salt = base64.b64decode(d["salt"])
                good = base64.b64decode(d["hash"])
            except (KeyError, ValueError):
                return False, 0, 0
            ok = isinstance(pin, str) and len(pin) <= 16 and hmac.compare_digest(_hash(pin, salt), good)
            if ok:
                d["failures"], d["locked_until"] = 0, 0
            else:
                n = int(d.get("failures", 0)) + 1
                d["failures"] = n
                if n >= FREE_TRIES:
                    d["locked_until"] = now + min(MAX_WAIT_S, 60 * 2 ** (n - FREE_TRIES))
            self._write(d)
            wait = int(max(0.0, float(d.get("locked_until", 0)) - now) + 0.999) if not ok else 0
            return ok, wait, int(d["failures"])

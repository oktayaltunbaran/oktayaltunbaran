"""Sifreli API anahtari kasasi (data/credentials.enc).

Kripto: parola --scrypt(N=2^15, r=8, p=1, 16 bayt tuz)--> 256 bit anahtar
        --AES-256-GCM (12 bayt rastgele nonce)--> sifreli metin + kimlik dogrulama etiketi.
Basliktaki tum parametreler (bicim, surum, KDF ayarlari) GCM'e "ek dogrulanmis veri"
olarak baglanir: dosyada tek bayt degisirse ya da parametreler zayiflatilirsa acilmaz.

Parola diske, loga, Telegram'a asla yazilmaz. Cozulmus anahtarlar yalnizca bellekte
tutulur. (Python dizgeleri bellekte guvenle sifirlanamaz; telefona root erisimi olan
biri calisan surecin bellegini okuyabilir — bu kasa diskteki dosyayi korur.)
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

from .config import SUPPORTED_EXCHANGES, ExchangeKeys

FORMAT = "marginbot-vault"
VERSION = 1
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1  # ~32 MB bellek; telefonda ~0.2-0.5 sn
MIN_N = 2 ** 14  # dosyadan okunan parametre bundan zayifsa reddet (dusurme saldirisi)
MIN_PASSPHRASE = 12
FILENAME = "credentials.enc"


class VaultError(Exception):
    pass


class WrongPassphrase(VaultError):
    pass


def vault_path(data_dir: Path) -> Path:
    return Path(data_dir) / FILENAME


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _unb64(s: str) -> bytes:
    return base64.b64decode(s.encode("ascii"), validate=True)


def _kdf(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                          maxmem=256 * 1024 * 1024, dklen=32)


def _aad(header: Dict) -> bytes:
    return json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")


def passphrase_problem(p: str) -> Optional[str]:
    """Zayif parola icin Turkce aciklama; uygunsa None."""
    if len(p) < MIN_PASSPHRASE:
        return f"Parola en az {MIN_PASSPHRASE} karakter olmalı"
    if len(set(p)) < 5:
        return "Parola çok tekdüze (en az 5 farklı karakter)"
    if p.strip() != p:
        return "Parola boşluk ile başlayamaz/bitemez"
    return None


def encrypt(keys: Dict[str, ExchangeKeys], passphrase: str) -> Dict:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    header = {"format": FORMAT, "v": VERSION,
              "kdf": {"name": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P, "salt": _b64(salt)}}
    body = {"created": int(time.time()),
            "keys": {ex: {"api_key": k.api_key, "secret": k.secret, "password": k.password}
                     for ex, k in keys.items() if k.present}}
    key = _kdf(passphrase, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    ct = AESGCM(key).encrypt(nonce, json.dumps(body).encode("utf-8"), _aad(header))
    return {**header, "nonce": _b64(nonce), "ct": _b64(ct)}


def decrypt(blob: Dict, passphrase: str) -> Dict[str, ExchangeKeys]:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        if blob.get("format") != FORMAT or blob.get("v") != VERSION:
            raise VaultError("Kasa dosyası biçimi tanınmıyor")
        kdf = blob["kdf"]
        if kdf.get("name") != "scrypt":
            raise VaultError("Bilinmeyen KDF")
        n, r, p = int(kdf["n"]), int(kdf["r"]), int(kdf["p"])
        if n < MIN_N or n & (n - 1) or not (8 <= r <= 32) or not (1 <= p <= 4):
            raise VaultError("Kasa parametreleri güvensiz; dosya değiştirilmiş olabilir")
        salt, nonce, ct = _unb64(kdf["salt"]), _unb64(blob["nonce"]), _unb64(blob["ct"])
        if len(salt) < 16 or len(nonce) != 12:
            raise VaultError("Kasa dosyası bozuk")
        header = {"format": blob["format"], "v": blob["v"], "kdf": kdf}
    except (KeyError, TypeError, ValueError) as e:
        raise VaultError(f"Kasa dosyası bozuk: {type(e).__name__}") from e
    key = _kdf(passphrase, salt, n, r, p)
    try:
        plain = AESGCM(key).decrypt(nonce, ct, _aad(header))
    except InvalidTag:
        raise WrongPassphrase("Parola yanlış (veya kasa dosyası değiştirilmiş)") from None
    body = json.loads(plain)
    out: Dict[str, ExchangeKeys] = {}
    for ex, k in (body.get("keys") or {}).items():
        if ex in SUPPORTED_EXCHANGES:
            out[ex] = ExchangeKeys(k.get("api_key", ""), k.get("secret", ""), k.get("password", ""))
    return out


def save(path: Path, keys: Dict[str, ExchangeKeys], passphrase: str) -> None:
    """Atomik yazim: once 0600 gecici dosya, sonra yer degistirme (yarim dosya kalmaz)."""
    problem = passphrase_problem(passphrase)
    if problem:
        raise VaultError(problem)
    if not any(k.present for k in keys.values()):
        raise VaultError("Kaydedilecek anahtar yok")
    data = json.dumps(encrypt(keys, passphrase), indent=1).encode("utf-8")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def load(path: Path, passphrase: str) -> Dict[str, ExchangeKeys]:
    try:
        blob = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise VaultError("Kasa dosyası yok (python main.py kasa olustur)") from None
    except (OSError, ValueError) as e:
        raise VaultError(f"Kasa dosyası okunamadı: {type(e).__name__}") from e
    if not isinstance(blob, dict):
        raise VaultError("Kasa dosyası bozuk")
    return decrypt(blob, passphrase)


@dataclass
class UnlockGuard:
    """Parola denemesi freni: 3 hatadan sonra 30 sn, sonra her hatada iki kati (en cok 1 saat)."""
    failures: int = 0
    until: float = 0.0

    def wait_seconds(self) -> int:
        return max(0, int(self.until - time.time() + 0.999))

    def fail(self) -> None:
        self.failures += 1
        if self.failures >= 3:
            self.until = time.time() + min(3600, 30 * 2 ** (self.failures - 3))

    def ok(self) -> None:
        self.failures, self.until = 0, 0.0


def mask(s: str) -> str:
    return (s[:4] + "…" + s[-3:]) if len(s) > 10 else "***"


EXCHANGE_KEY_SUFFIXES = ("_API_KEY", "_API_SECRET", "_API_PASSWORD")


def scrub_env(path: Path) -> int:
    """.env (veya .env.bak) icindeki borsa anahtari degerlerini bosaltir; satirlar kalir.
    Degisen satir sayisini dondurur."""
    path = Path(path)
    if not path.exists():
        return 0
    names = {ex.upper() + suf for ex in SUPPORTED_EXCHANGES for suf in EXCHANGE_KEY_SUFFIXES}
    out, changed = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        k, sep, v = line.partition("=")
        k = k.strip().removeprefix("export ").strip()  # parse_env_file ile ayni bicimler
        if sep and k in names and v.strip():
            out.append(f"{k}=")
            changed += 1
        else:
            out.append(line)
    if changed:
        path.write_text("\n".join(out) + "\n", encoding="utf-8")
        os.chmod(path, 0o600)
    return changed

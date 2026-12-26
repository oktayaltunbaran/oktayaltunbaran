"""Gunluk sifreli yedek (kullanici 24.12.2026: "telefon cokerse verilerime nasil ulasacagim"; "otomatik gunluk yedek").

Icerik: data/ klasoru (SQLite dosyalari sqlite3 backup API ile tutarli anlik kopya; loglar, gecici dosyalar ve
-wal/-shm haric) + .env. Zip, ACIK ANAHTARLA sifrelenir:
  kurulum : yedek parolasi --scrypt(N=2^15, tuz)--> X25519 gizli anahtar; diske YALNIZ acik anahtar + tuz yazilir
            (data/backup_key.json). Parola diske, loga, Telegram'a yazilmaz.
  yedek   : her dosya icin gecici X25519 anahtar -> ortak sir -> HKDF-SHA256 -> AES-256-GCM, 1 MB'lik parcalar;
            parca nonce'u = sayac, ek dogrulanmis veri = baslik + parca no + son-parca isareti (kirpma/oynama acilmaz).
  geri    : parola + basliktaki tuz -> gizli anahtar (acik anahtar eslesmeli) -> coz -> guvenli acma.
Bot her gun yedegi kendi alabilir ama ACAMAZ (gizli anahtar telefonda yok). Parola unutulursa yedek acilmaz.
Yeni bagimlilik yok (cryptography zaten kasa icin kurulu)."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import struct
import tempfile
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

from .vault import passphrase_problem

FORMAT = "orion-backup"
VERSION = 1
KEY_FILE = "backup_key.json"
SUFFIX = ".orionbak"
PREFIX = "orion-yedek-"
KEEP = 7
CHUNK = 1 << 20
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1
MIN_N = 2 ** 14
SKIP_DIRS = {"logs", "__pycache__"}
SKIP_SUFFIX = ("-wal", "-shm", "-journal", ".tmp", ".lock")
SQLITE_SUFFIX = (".sqlite3", ".sqlite", ".db")


class BackupError(Exception):
    pass


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _unb64(s: str) -> bytes:
    return base64.b64decode(s.encode("ascii"), validate=True)


def _seed(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=256 * 1024 * 1024, dklen=32)


def _private(password: str, kdf: Dict):
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    if kdf.get("name") != "scrypt" or int(kdf["n"]) < MIN_N:
        raise BackupError("yedek anahtar parametreleri geçersiz/zayıf")
    return X25519PrivateKey.from_private_bytes(_seed(password, _unb64(kdf["salt"]), int(kdf["n"]), int(kdf["r"]),
                                                     int(kdf["p"])))


def _raw_pub(key) -> bytes:
    from cryptography.hazmat.primitives import serialization as S
    return key.public_bytes(S.Encoding.Raw, S.PublicFormat.Raw)


# ------------------------------------------------------------------ anahtar kurulumu
def key_path(data_dir: Path) -> Path:
    return Path(data_dir) / KEY_FILE


def setup(data_dir: Path, password: str) -> Dict:
    problem = passphrase_problem(password)
    if problem:
        raise BackupError(problem)
    kdf = {"name": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P, "salt": _b64(secrets.token_bytes(16))}
    pub = _raw_pub(_private(password, kdf).public_key())
    info = {"format": FORMAT + "-key", "version": VERSION, "kdf": kdf, "pub": _b64(pub),
            "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    p = key_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(info, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return info


def load_key(data_dir: Path) -> Optional[Dict]:
    p = key_path(data_dir)
    if not p.exists():
        return None
    try:
        info = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        info = None
    if not isinstance(info, dict) or info.get("format") != FORMAT + "-key":
        raise BackupError("backup_key.json bozuk ya da tanınmadı; yeniden kurun: python main.py yedek kur")
    return info


# ------------------------------------------------------------------ dosya toplama
def _files(data_dir: Path, exclude: List[Path]) -> List[Path]:
    out = []
    ex = [e.resolve() for e in exclude]
    for root, dirs, files in os.walk(data_dir):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not any(
            (Path(root) / d).resolve() == e for e in ex))
        for f in sorted(files):
            if f.endswith(SKIP_SUFFIX):
                continue
            out.append(Path(root) / f)
    return out


def _snapshot(src: Path, dst: Path) -> None:
    """Calisan botun SQLite dosyasindan tutarli kopya (yarim yazilmis sayfa olmaz)."""
    s = sqlite3.connect(Path(src).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def build_zip(data_dir: Path, env_file: Optional[Path], out_zip: Path, exclude: List[Path] = ()) -> Dict:
    data_dir = Path(data_dir)
    n, size = 0, 0
    with tempfile.TemporaryDirectory() as td, zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for f in _files(data_dir, list(exclude)):
            rel = Path("data") / f.relative_to(data_dir)
            src = f
            if f.name.endswith(SQLITE_SUFFIX):
                src = Path(td) / f"snap{n}"
                try:
                    _snapshot(f, src)
                except sqlite3.DatabaseError:
                    src = f                           # SQLite degilse oldugu gibi
            z.write(src, rel.as_posix())
            n += 1
            size += src.stat().st_size
        if env_file and Path(env_file).exists():
            z.write(env_file, ".env")
            n += 1
    return {"files": n, "raw_bytes": size}


# ------------------------------------------------------------------ sifreleme
def _header_bytes(h: Dict) -> bytes:
    return json.dumps(h, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _nonce(i: int, last: bool) -> bytes:
    return struct.pack(">IQ", 1 if last else 0, i)


def encrypt_file(src: Path, dst: Path, key_info: Dict) -> None:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    eph = X25519PrivateKey.generate()
    shared = eph.exchange(X25519PublicKey.from_public_bytes(_unb64(key_info["pub"])))
    h = {"format": FORMAT, "version": VERSION, "kdf": key_info["kdf"], "pub": key_info["pub"],
         "eph": _b64(_raw_pub(eph.public_key())), "chunk": CHUNK,
         "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    hb = _header_bytes(h)
    k = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"orion-backup-v1" + hb).derive(shared)
    aes = AESGCM(k)
    tmp = dst.with_name(dst.name + ".tmp")
    with open(src, "rb") as fi, open(tmp, "wb") as fo:
        fo.write(b"ORIONBAK1\n" + struct.pack(">I", len(hb)) + hb)
        i, cur = 0, fi.read(CHUNK)
        while True:
            nxt = fi.read(CHUNK)
            last = not nxt
            ct = aes.encrypt(_nonce(i, last), cur, hb + struct.pack(">Q?", i, last))
            fo.write(struct.pack(">I", len(ct)) + ct)
            if last:
                break
            i, cur = i + 1, nxt
    os.replace(tmp, dst)


def decrypt_file(src: Path, dst: Path, password: str) -> Dict:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    with open(src, "rb") as fi:
        if fi.read(10) != b"ORIONBAK1\n":
            raise BackupError("bu dosya bir ORION yedeği değil")
        (hl,) = struct.unpack(">I", fi.read(4))
        if hl > 1 << 16:
            raise BackupError("bozuk başlık")
        hb = fi.read(hl)
        try:
            h = json.loads(hb)
        except ValueError:
            raise BackupError("bozuk başlık (dosya yarım/oynanmış)") from None
        if not isinstance(h, dict) or h.get("format") != FORMAT or h.get("version") != VERSION:
            raise BackupError("yedek biçimi/sürümü tanınmadı")
        priv = _private(password, h["kdf"])
        if _raw_pub(priv.public_key()) != _unb64(h["pub"]):
            raise BackupError("yedek parolası yanlış")
        shared = priv.exchange(X25519PublicKey.from_public_bytes(_unb64(h["eph"])))
        k = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"orion-backup-v1" + hb).derive(shared)
        aes = AESGCM(k)
        i, done = 0, False
        with open(dst, "wb") as fo:
            while True:
                raw = fi.read(4)
                if not raw:
                    break
                if done:
                    raise BackupError("son parçadan sonra veri var (dosya oynanmış)")
                (n,) = struct.unpack(">I", raw)
                ct = fi.read(n)
                for last in (False, True):
                    try:
                        fo.write(aes.decrypt(_nonce(i, last), ct, hb + struct.pack(">Q?", i, last)))
                        done = last
                        break
                    except InvalidTag:
                        continue
                else:
                    raise BackupError("yedek bozuk ya da oynanmış (doğrulama başarısız)")
                i += 1
        if not done:
            raise BackupError("yedek eksik (son parça yok; dosya yarım kopyalanmış)")
    return h


# ------------------------------------------------------------------ yedek / geri yukleme
def default_dir(base: Path) -> Path:
    """Termux'ta termux-setup-storage yapildiysa telefonun Indirilenler/ORION-yedek klasoru, degilse proje/yedek."""
    dl = Path.home() / "storage" / "downloads"
    return dl / "ORION-yedek" if dl.is_dir() else Path(base) / "yedek"


def backups(out_dir: Path) -> List[Path]:
    return sorted(Path(out_dir).glob(PREFIX + "*" + SUFFIX)) if Path(out_dir).is_dir() else []


def create(data_dir: Path, env_file: Optional[Path], out_dir: Path, keep: int = KEEP, now=None) -> Dict:
    info = load_key(data_dir)
    if info is None:
        raise BackupError("yedek anahtarı kurulmamış: python main.py yedek kur")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y%m%d-%H%M")
    dst = out_dir / f"{PREFIX}{stamp}{SUFFIX}"
    with tempfile.TemporaryDirectory() as td:
        zp = Path(td) / "y.zip"
        st = build_zip(data_dir, env_file, zp, exclude=[out_dir])
        encrypt_file(zp, dst, info)
    old = backups(out_dir)
    for p in old[:-keep] if keep > 0 else []:
        p.unlink()
    return {"path": str(dst), "bytes": dst.stat().st_size, **st, "kept": min(len(old), keep)}


def _safe_members(z: zipfile.ZipFile) -> List[zipfile.ZipInfo]:
    out = []
    for m in z.infolist():
        p = Path(m.filename)
        if p.is_absolute() or ".." in p.parts or not (p.parts and (p.parts[0] == "data" or m.filename == ".env")):
            raise BackupError(f"yedekte güvensiz yol: {m.filename}")
        out.append(m)
    return out


def rehearse(src: Path, password: str, data_dir: Path) -> Dict:
    """Prova: yedek GECICI klasore acilir, veritabanlari denetlenir ve sayilir, klasor silinir. data/ ve .env'ye
    dokunulmaz. Sayilar yedek anina aittir; bot sonradan yazdigi icin bugunku sayi daha buyuk olabilir."""
    def count(db: Path, tables) -> Dict[str, Optional[int]]:
        out: Dict[str, Optional[int]] = {}
        c = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            for t in tables:
                try:
                    out[t] = c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]  # nosec B608 - ad sqlite_master'dan
                except sqlite3.Error:
                    out[t] = None
        finally:
            c.close()
        return out

    dbs = []
    with tempfile.TemporaryDirectory() as td:
        zp, stage = Path(td) / "y.zip", Path(td) / "acik"
        h = decrypt_file(Path(src), zp, password)
        with zipfile.ZipFile(zp) as z:
            members = _safe_members(z)
            z.extractall(stage, members)
        zp.unlink()
        for db in sorted((stage / "data").rglob("*.sqlite3")) if (stage / "data").is_dir() else []:
            rel = db.relative_to(stage / "data")
            try:
                c = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
                try:
                    ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                    names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
                finally:
                    c.close()
            except sqlite3.Error:
                ok, names = False, []
            live = Path(data_dir) / rel
            dbs.append({"name": str(rel), "ok": ok, "rows": count(db, names) if ok else {},
                        "now": count(live, names) if live.exists() else None})
        env = (stage / ".env").is_file()
    return {"created": h.get("created"), "files": len(members), "env": env, "dbs": dbs,
            "ok": env and bool(dbs) and all(d["ok"] for d in dbs)}


def restore(src: Path, password: str, base: Path, data_dir: Path, now=None) -> Dict:
    """Yedegi base'e acar. Var olan data/ ve .env silinmez: once data.eski-<zaman> / .env.eski-<zaman> olarak tasinir."""
    base, data_dir = Path(base), Path(data_dir)
    stamp = (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y%m%d-%H%M%S")
    with tempfile.TemporaryDirectory() as td:
        zp = Path(td) / "y.zip"
        h = decrypt_file(Path(src), zp, password)
        with zipfile.ZipFile(zp) as z:
            members = _safe_members(z)
            stage = Path(td) / "acik"
            z.extractall(stage, members)
        moved = []
        if data_dir.exists():
            old = data_dir.with_name(data_dir.name + ".eski-" + stamp)
            data_dir.rename(old)
            moved.append(str(old))
        if (stage / "data").exists():
            shutil.move(str(stage / "data"), str(data_dir))
        else:
            data_dir.mkdir(parents=True)
        env = base / ".env"
        if (stage / ".env").exists():
            if env.exists():
                env.rename(base / (".env.eski-" + stamp))
                moved.append(str(base / (".env.eski-" + stamp)))
            shutil.move(str(stage / ".env"), str(env))
            os.chmod(env, 0o600)
    return {"created": h.get("created"), "files": len(members), "moved": moved}

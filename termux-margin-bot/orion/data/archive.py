"""Binance USDT-M vadeli arsivinden (data.binance.vision) gecmis veri toplama.

* Yalnizca izinli alan adi; https; zip acilirken boyut siniri (zip bombasi korumasi).
* Ham dosyadaki tekrar / sirasiz satir sayilari dosya bazinda kaydedilir (kalite raporu icin);
  veritabanina tekil (PRIMARY KEY) yazilir. Eksik veri DOLDURULMAZ.
* Indirilen dosya `files` tablosuna yazilir; tekrar calistirmada atlanir (kaldigi yerden devam).
* metrics (5 dk OI / oranlar) telefonda yer kaplamasin diye 2 saatlik kovalara indirgenir:
  OI = kova icindeki SON olcum (kova kapanisinda bilinen deger), oranlar: son / ortalama.
"""

from __future__ import annotations

import calendar
import concurrent.futures as cf
import datetime as dt
import io
import logging
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from .. import TF, TF_MS

log = logging.getLogger("orion.archive")

HOST = "data.binance.vision"
BASE = f"https://{HOST}/data/futures/um"
MAX_ZIP_BYTES = 64 * 1024 * 1024       # indirilen
MAX_CSV_BYTES = 256 * 1024 * 1024      # acilmis
EARLIEST = "2020-01"

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS klines (
    symbol TEXT NOT NULL, tf TEXT NOT NULL, open_time INTEGER NOT NULL,
    open REAL, high REAL, low REAL, close REAL, volume REAL, quote_volume REAL, trades INTEGER,
    taker_buy_volume REAL, taker_buy_quote REAL,
    PRIMARY KEY (symbol, tf, open_time)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS funding (
    symbol TEXT NOT NULL, ts INTEGER NOT NULL, rate REAL NOT NULL, interval_h INTEGER,
    PRIMARY KEY (symbol, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS metrics2h (
    symbol TEXT NOT NULL, bucket INTEGER NOT NULL,     -- 2s kovanin acilisi (ms)
    oi REAL, oi_value REAL, top_ls REAL, ls REAL, taker_ls_mean REAL, n INTEGER,
    PRIMARY KEY (symbol, bucket)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS files (
    url TEXT PRIMARY KEY, kind TEXT, symbol TEXT, status TEXT,   -- ok | missing | error
    rows INTEGER, dups INTEGER, unsorted INTEGER, bad INTEGER, fetched_at INTEGER, note TEXT);
"""


def connect(path: Path) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)   # saatlik toplayici ile uzun komut ayni anda yazabilir
    conn.executescript(SCHEMA)
    return conn


# ------------------------------------------------------------------ indirme
class NotFound(Exception):
    pass


# Izinli adresler: (alan adi, yol oneki). Baska hicbir yere istek gitmez.
ALLOWED = (
    (HOST, "/data/"),                                          # arsiv dosyalari
    ("s3-ap-northeast-1.amazonaws.com", "/data.binance.vision"),  # arsiv dizin listesi
    ("fapi.binance.com", "/fapi/v1/exchangeInfo"),             # sozlesme sinifi (herkese acik)
    # T2 trader konumlanmasi (orion.data.traders): yalnizca herkese acik istatistik uc noktalari
    ("fapi.binance.com", "/futures/data/"),
    ("www.okx.com", "/api/v5/rubik/stat/contracts/"),
    ("api.bybit.com", "/v5/market/account-ratio"),
)


def allowed(url: str) -> bool:
    p = urllib.parse.urlparse(url)
    return p.scheme == "https" and p.port is None and not p.username and any(
        p.hostname == h and p.path.startswith(pre) for h, pre in ALLOWED)


class _Redirect(urllib.request.HTTPRedirectHandler):
    """Yonlendirme de izin listesine uyar: izinli bir adres baska yere yonlendirirse istek GITMEZ."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed(newurl):
            raise ValueError(f"izinli olmayan yonlendirme: {newurl[:200]}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_get(url: str, timeout: float = 90.0) -> bytes:
    url = urllib.parse.quote(url, safe=":/?&=%-_.~")  # Cince adli coinler vb.
    if not allowed(url):
        raise ValueError(f"izinli olmayan adres: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "orion-research/1"})
    try:
        with urllib.request.build_opener(_Redirect).open(req, timeout=timeout) as r:
            data = r.read(MAX_ZIP_BYTES + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise NotFound(url) from None
        raise
    if len(data) > MAX_ZIP_BYTES:
        raise ValueError("dosya cok buyuk")
    return data


def http_text(url: str, retries: int = 3, sleep: Callable[[float], None] = time.sleep) -> str:
    """Liste / sozlesme bilgisi gibi metin istekleri. Gecici ag hatasinda (baglanti koptu, zaman asimi)
    artan beklemeyle yeniden dener; 404 ve izin disi adres hemen hata verir."""
    for attempt in range(retries + 1):
        try:
            return http_get(url, timeout=60).decode("utf-8")
        except (NotFound, ValueError):
            raise
        except Exception:  # noqa: BLE001
            if attempt >= retries:
                raise
            sleep(2 ** (attempt + 1))
    raise RuntimeError("ulasilamaz")  # pragma: no cover


def unzip_lines(data: bytes) -> List[str]:
    z = zipfile.ZipFile(io.BytesIO(data))
    names = [n for n in z.namelist() if n.endswith(".csv")]
    if len(names) != 1:
        raise ValueError(f"beklenmeyen zip icerigi: {z.namelist()[:3]}")
    info = z.getinfo(names[0])
    if info.file_size > MAX_CSV_BYTES:
        raise ValueError("acilmis dosya cok buyuk")
    return z.read(names[0]).decode("utf-8").splitlines()


# ------------------------------------------------------------------ ayristirma
def _ms(v: str) -> int:
    t = int(float(v))
    return t // 1000 if t > 10**14 else t  # mikro saniye gelirse


def _time_ms(s: str) -> int:
    return int(calendar.timegm(time.strptime(s.strip()[:19], "%Y-%m-%d %H:%M:%S"))) * 1000


def _order_stats(keys: List) -> Tuple[int, int]:
    """(tekrar sayisi, oncekinden kucuk anahtar sayisi) — ham dosya kalitesi."""
    dups = len(keys) - len(set(keys))
    unsorted = sum(1 for a, b in zip(keys, keys[1:]) if b < a)
    return dups, unsorted


def parse_klines(lines: Iterable[str]) -> Tuple[List[tuple], Dict[str, int]]:
    rows, bad = [], 0
    for ln in lines:
        p = ln.split(",")
        if not p or not p[0].strip().isdigit():
            continue  # baslik
        try:
            o, h, lo, c = (float(x) for x in p[1:5])
            rows.append((_ms(p[0]), o, h, lo, c, float(p[5]), float(p[7]), int(float(p[8])),
                         float(p[9]), float(p[10])))
        except (IndexError, ValueError):
            bad += 1
    dups, unsorted = _order_stats([r[0] for r in rows])
    return rows, {"dups": dups, "unsorted": unsorted, "bad": bad}


def parse_funding(lines: Iterable[str]) -> Tuple[List[tuple], Dict[str, int]]:
    rows, bad = [], 0
    for ln in lines:
        p = ln.split(",")
        if not p or not p[0].strip().isdigit():
            continue
        try:
            rows.append((_ms(p[0]), float(p[2]), int(float(p[1]))))
        except (IndexError, ValueError):
            bad += 1
    dups, unsorted = _order_stats([r[0] for r in rows])
    return rows, {"dups": dups, "unsorted": unsorted, "bad": bad}


def parse_metrics(lines: Iterable[str], bucket_ms: int = TF_MS) -> Tuple[List[tuple], Dict[str, int]]:
    """5 dk -> 2s kova. Kova = [acilis, acilis+2s); kovaya giren son olcum kova kapanisinda bilinir."""
    samples, bad = [], 0
    for ln in lines:
        p = ln.split(",")
        if len(p) < 8 or not p[0][:2].isdigit():
            continue
        try:
            samples.append((_time_ms(p[0]), float(p[2]), float(p[3]), float(p[5]) if p[5] else None,
                            float(p[6]) if p[6] else None, float(p[7]) if p[7] else None))
        except ValueError:
            bad += 1
    dups, unsorted = _order_stats([s[0] for s in samples])
    seen, uniq = set(), []
    for s in sorted(samples, key=lambda s: s[0]):
        if s[0] not in seen:
            seen.add(s[0])
            uniq.append(s)
    out: Dict[int, list] = {}
    for t, oi, oiv, top, ls, tk in uniq:
        b = t - t % bucket_ms
        cur = out.setdefault(b, [None, None, None, None, [], 0])
        cur[0], cur[1] = oi, oiv
        cur[2] = top if top is not None else cur[2]
        cur[3] = ls if ls is not None else cur[3]
        if tk is not None:
            cur[4].append(tk)
        cur[5] += 1
    rows = [(b, v[0], v[1], v[2], v[3], (sum(v[4]) / len(v[4])) if v[4] else None, v[5])
            for b, v in sorted(out.items())]
    return rows, {"dups": dups, "unsorted": unsorted, "bad": bad}


# ------------------------------------------------------------------ dosya listesi
def months_between(start: str, end: str) -> List[str]:
    y, m = map(int, start.split("-"))
    ey, em = map(int, end.split("-"))
    out = []
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def plan(symbol: str, since: str, today: dt.date, kinds: Iterable[str] = ("klines", "funding"),
         metrics_since: Optional[str] = None, listed: Optional[Dict[str, set]] = None,
         metrics_until: Optional[str] = None) -> List[Tuple[str, str]]:
    """(tur, url) listesi. Bitmis aylar aylik dosya; icinde bulunulan ay gunluk (dun dahil).
    `listed` verilirse ({'klines': {'2021-01',..}, 'funding': {...}}) yalnizca arsivde VAR olan aylar
    istenir; gunluk dosyalar yalnizca son ayin aylik dosyasi varsa (sozlesme hala yasiyorsa) denenir."""
    pair = f"{symbol}USDT"
    last_full = (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    days = [today.replace(day=d) for d in range(1, today.day)]

    def months(kind):
        ms = months_between(since, last_full)
        return ms if listed is None else [m for m in ms if m in listed.get(kind, set())]

    alive = listed is None or last_full in listed.get("klines", set())
    out = []
    for kind in kinds:
        if kind == "klines":
            out += [(kind, f"{BASE}/monthly/klines/{pair}/{TF}/{pair}-{TF}-{m}.zip") for m in months(kind)]
            if alive:
                out += [(kind, f"{BASE}/daily/klines/{pair}/{TF}/{pair}-{TF}-{d:%Y-%m-%d}.zip") for d in days]
        elif kind == "funding":  # gunluk funding dosyasi yok; icindeki ay, ay bitince gelir
            out += [(kind, f"{BASE}/monthly/fundingRate/{pair}/{pair}-fundingRate-{m}.zip") for m in months(kind)]
        elif kind == "metrics":  # yalnizca gunluk dosya var
            d0 = dt.date.fromisoformat((metrics_since or since) + ("-01" if len(metrics_since or since) == 7 else ""))
            end = today if not metrics_until else min(today, dt.date.fromisoformat(metrics_until) + dt.timedelta(days=1))
            # yalnizca sozlesmenin yasadigi aylar (mum listesi) ve icinde bulunulan ay; olmayan gunler istenmez
            live = None if listed is None else set(listed.get("klines", set())) | ({today.strftime("%Y-%m")} if alive else set())
            for i in range(max(0, (end - d0).days)):
                d = d0 + dt.timedelta(days=i)
                if live is None or d.strftime("%Y-%m") in live:
                    out.append((kind, f"{BASE}/daily/metrics/{pair}/{pair}-metrics-{d:%Y-%m-%d}.zip"))
        else:
            raise ValueError(kind)
    return out


# ------------------------------------------------------------------ yazma
def store(conn: sqlite3.Connection, kind: str, symbol: str, rows: List[tuple]) -> None:
    if kind == "klines":
        conn.executemany("INSERT OR IGNORE INTO klines VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         [(symbol, TF, *r) for r in rows])
    elif kind == "funding":
        conn.executemany("INSERT OR IGNORE INTO funding VALUES (?,?,?,?)", [(symbol, *r) for r in rows])
    elif kind == "metrics":
        conn.executemany("INSERT OR REPLACE INTO metrics2h VALUES (?,?,?,?,?,?,?,?)", [(symbol, *r) for r in rows])


PARSERS: Dict[str, Callable] = {"klines": parse_klines, "funding": parse_funding, "metrics": parse_metrics}


def fetch(conn: sqlite3.Connection, symbols: Iterable[str], since: str = "2021-01",
          kinds: Iterable[str] = ("klines", "funding"), metrics_since: Optional[str] = None,
          metrics_until: Optional[str] = None,
          today: Optional[dt.date] = None, getter: Callable[[str], bytes] = http_get, workers: int = 4,
          retry_missing: bool = False, progress: Callable[[str], None] = lambda s: None,
          listed: Optional[Dict[str, Dict[str, set]]] = None, retries: int = 3,
          sleep: Callable[[float], None] = time.sleep) -> Dict[str, int]:
    today = today or dt.datetime.now(dt.timezone.utc).date()
    # Yakin tarihli dosyalar gec yayinlanabilir: son 7 gun / son ay "yok" ise yeniden denenir
    recent = {f"{today - dt.timedelta(days=i):%Y-%m-%d}" for i in range(1, 8)}
    recent.add((today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m"))
    done = {u for (u, st) in conn.execute("SELECT url, status FROM files")
            if st == "ok" or (st == "missing" and not retry_missing
                              and not any(u.endswith(f"-{r}.zip") for r in recent))}
    jobs = [(k, s, u) for s in symbols
            for k, u in plan(s, since, today, kinds, metrics_since, (listed or {}).get(s), metrics_until) if u not in done]
    stats = {"planned": len(jobs), "ok": 0, "missing": 0, "error": 0, "rows": 0}

    def work(job):
        kind, sym, url = job
        err = ""
        for attempt in range(retries + 1):  # gecici ag hatasi: bekleyip yeniden dene
            try:
                rows, q = PARSERS[kind](unzip_lines(getter(url)))
                return job, "ok", rows, q, ""
            except NotFound:
                return job, "missing", [], {}, ""
            except (ValueError, zipfile.BadZipFile) as e:  # bozuk icerik: yeniden denemek anlamsiz
                return job, "error", [], {}, f"{type(e).__name__}: {str(e)[:120]}"
            except Exception as e:  # noqa: BLE001 - dosya hatasi kayda gecer, digerleri devam eder
                err = f"{type(e).__name__}: {str(e)[:120]}"
                if attempt < retries:
                    sleep(2 ** attempt)
        return job, "error", [], {}, err

    with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for i, (job, status, rows, q, note) in enumerate(ex.map(work, jobs), 1):
            kind, sym, url = job
            if status == "ok":
                store(conn, kind, sym, rows)
            conn.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (url, kind, sym, status, len(rows), q.get("dups", 0), q.get("unsorted", 0),
                          q.get("bad", 0), int(time.time() * 1000), note))
            stats[status] += 1
            stats["rows"] += len(rows)
            if i % 50 == 0 or i == len(jobs):
                conn.commit()
                progress(f"{i}/{len(jobs)} dosya · ok {stats['ok']} · yok {stats['missing']} · hata {stats['error']}")
    conn.commit()
    if "klines" in kinds:
        stats["repaired"] = repair_gaps(conn, symbols, getter, progress)
    return stats


def repair_gaps(conn: sqlite3.Connection, symbols: Iterable[str], getter: Callable[[str], bytes] = http_get,
                progress: Callable[[str], None] = lambda s: None) -> int:
    """Aylik dosyada eksik kalan mumlari ayni kaynagin GUNLUK dosyalarindan tamamlar (or. 2022-02-26..28
    aylik dosyada yok, gunlukte var). Gunlukte de yoksa bosluk kalir ve raporlanir; uydurma yok."""
    added = 0
    for sym in symbols:
        t = [r[0] for r in conn.execute("SELECT open_time FROM klines WHERE symbol=? AND tf=? ORDER BY open_time",
                                        (sym, TF))]
        days = set()
        for a, b in zip(t, t[1:]):
            for x in range(a + TF_MS, b, TF_MS):
                days.add(dt.datetime.fromtimestamp(x / 1000, dt.timezone.utc).date())
        pair = f"{sym}USDT"
        for d in sorted(days):
            url = f"{BASE}/daily/klines/{pair}/{TF}/{pair}-{TF}-{d:%Y-%m-%d}.zip"
            if conn.execute("SELECT 1 FROM files WHERE url=? AND status IN ('ok','missing')", (url,)).fetchone():
                continue
            try:
                rows, q = parse_klines(unzip_lines(getter(url)))
                before = conn.total_changes
                store(conn, "klines", sym, rows)
                added += conn.total_changes - before
                st, note = "ok", "bosluk onarimi"
            except NotFound:
                rows, q, st, note = [], {}, "missing", "bosluk onarimi"
            except Exception as e:  # noqa: BLE001
                rows, q, st, note = [], {}, "error", f"bosluk onarimi {type(e).__name__}: {str(e)[:100]}"
            conn.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (url, "klines", sym, st, len(rows), q.get("dups", 0), q.get("unsorted", 0), q.get("bad", 0),
                          int(time.time() * 1000), note))
        conn.commit()
        if days:
            progress(f"{sym}: {len(days)} gunluk bosluk dosyasi denendi")
    return added

"""S1 (docs/orion/SAHTE_PROMPT.md): Binance USDT-M 1 dk gunluk arsivi, GENISLETILMIS onbellek.

orion/lab/dakika.py yalniz OHLC tutar; sahte kirilim olculeri (hacim, tempo, taker payi) icin hacim, islem sayisi ve
taker alis hacmi de gerekir. Ayni onbellek DB'si (data/orion_1m.sqlite3), ayri tablolar (k1mx, k1mx_days); eski
k1m tablolarina dokunulmaz.

* Yalniz eksik gunler indirilir; 404 = arsivde yok (ok=0 kaydedilir, tekrar denenmez).
* Baglanti hatasi: gun basina 4 deneme (bekleme 2, 4, 8 sn); yine olmazsa gun YAZILMAZ (sonraki kosu tekrar dener).
* 2026 ve sonrasi (dokunulmaz test) istenemez: ValueError.
* Eksik dakika doldurulmaz; veri uydurulmaz."""

from __future__ import annotations

import datetime as dt
import sqlite3
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import archive as A
from ..lab import walkforward as W

MIN_MS = 60_000
TRIES = 4
BACKOFF = (2, 4, 8)
NET_ERRORS = (urllib.error.URLError, ConnectionError, TimeoutError, OSError)

SCHEMA = """
CREATE TABLE IF NOT EXISTS k1mx (symbol TEXT NOT NULL, open_time INTEGER NOT NULL, open REAL, high REAL, low REAL,
    close REAL, volume REAL, quote_volume REAL, trades INTEGER, taker_buy_volume REAL, taker_buy_quote REAL,
    PRIMARY KEY (symbol, open_time)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS k1mx_days (symbol TEXT NOT NULL, day TEXT NOT NULL, ok INTEGER NOT NULL,
    PRIMARY KEY (symbol, day)) WITHOUT ROWID;
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def day_url(symbol: str, day: str) -> str:
    pair = f"{symbol}USDT"
    return f"{A.BASE}/daily/klines/{pair}/1m/{pair}-1m-{day}.zip"


def day_of(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts / 1000, dt.timezone.utc).date().isoformat()


def _check_day(day: str) -> None:
    d = dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
    if int(d.timestamp() * 1000) >= W.HOLDOUT_START:
        raise ValueError(f"dokunulmaz test donemi istenemez: {day}")


def needs(events: Iterable[Dict]) -> List[Tuple[str, str]]:
    """Her olay icin (coin, gun) + ('BTC', ayni gun)."""
    out = set()
    for e in events:
        d = day_of(e["bar_ts"])
        out.add((e["symbol"], d))
        out.add(("BTC", d))
    return sorted(out)


def _download(x: Tuple[str, str], getter: Callable[[str], bytes], sleep: Callable[[float], None]):
    """Doner (x, rows) | (x, None) arsivde yok | (x, 'hata') baglanti basarisiz."""
    s, d = x
    for k in range(TRIES):
        try:
            rows, _ = A.parse_klines(A.unzip_lines(getter(day_url(s, d))))
            return x, rows
        except A.NotFound:
            return x, None
        except NET_ERRORS:
            if k + 1 < TRIES:
                sleep(BACKOFF[min(k, len(BACKOFF) - 1)])
    return x, "hata"


def fetch(cache: sqlite3.Connection, need: Iterable[Tuple[str, str]], getter: Callable[[str], bytes] = A.http_get,
          workers: int = 8, progress=lambda m: None, sleep: Callable[[float], None] = time.sleep) -> Dict[str, int]:
    """need: (coin, 'YYYY-MM-DD'). Eksik gunleri indirir. Doner sayim: ok / missing / error."""
    ensure(cache)
    need = sorted(set(need))
    for _s, d in need:
        _check_day(d)
    have = {(s, d) for s, d in cache.execute("SELECT symbol, day FROM k1mx_days")}
    todo = [x for x in need if x not in have]
    cnt = {"todo": len(todo), "ok": 0, "missing": 0, "error": 0}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for k, (x, rows) in enumerate(ex.map(lambda x: _download(x, getter, sleep), todo)):
            if rows == "hata":
                cnt["error"] += 1
            else:
                if rows:
                    cache.executemany("INSERT OR REPLACE INTO k1mx VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                      [(x[0],) + tuple(r[:10]) for r in rows])
                cache.execute("INSERT OR REPLACE INTO k1mx_days VALUES (?,?,?)", (x[0], x[1], 1 if rows else 0))
                cnt["ok" if rows else "missing"] += 1
            if k % 100 == 0:
                cache.commit()
                progress(f"1 dk (genis) {k}/{len(todo)} · ok {cnt['ok']} · yok {cnt['missing']} · hata {cnt['error']}")
    cache.commit()
    return cnt


def bars(cache: sqlite3.Connection, symbol: str, t0: int, minutes: int = 120) -> List[tuple]:
    """(open_time, open, high, low, close, volume, taker_buy_volume), open_time in [t0, t0 + minutes dk)."""
    return cache.execute("SELECT open_time, open, high, low, close, volume, taker_buy_volume FROM k1mx WHERE symbol=? "
                         "AND open_time>=? AND open_time<? ORDER BY open_time",
                         (symbol, t0, t0 + minutes * MIN_MS)).fetchall()


def counts(cache: sqlite3.Connection) -> Dict[str, Optional[int]]:
    ensure(cache)
    q = lambda sql: cache.execute(sql).fetchone()[0]   # noqa: E731
    return {"days_ok": q("SELECT COUNT(*) FROM k1mx_days WHERE ok=1"),
            "days_missing": q("SELECT COUNT(*) FROM k1mx_days WHERE ok=0"),
            "rows": q("SELECT COUNT(*) FROM k1mx"),
            "btc_days": q("SELECT COUNT(*) FROM k1mx_days WHERE symbol='BTC' AND ok=1")}


def run(conn: sqlite3.Connection, cache: sqlite3.Connection, progress=lambda m: None,
        getter: Callable[[str], bytes] = A.http_get) -> Dict[str, int]:
    """Sahte kirilim olaylarinin (tetik dokunuslari) gunlerini indirir."""
    from ..lab import tetik as G
    evs: Sequence[Dict] = [e for e in G.events(conn, progress=progress)
                           if e.get("stop") is not None and e["bar_ts"] < W.HOLDOUT_START]
    progress(f"{len(evs)} olay")
    return fetch(cache, needs(evs), getter, progress=progress)

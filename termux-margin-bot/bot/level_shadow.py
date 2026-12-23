"""ORION D4 / E030: destek yakinligi kuralinin (E027) ileriye donuk golgesi. On kayit docs/orion/ROADMAP.md §30.

Her taze sinyalde sinyal mumunun kapanisinda `sup_atr` (orion/features/levels.py s1 tanimi, tek kaynak) olculur ve
o ayin esigiyle tahmin yazilir: sup_atr >= esik -> ELE, degilse TUT. Tahmin sonuctan ONCE yazilir, degismez.
Bot HICBIR islemi engellemez; emir, risk ve ayar ayni kalir. Hata yalniz loglanir (cagiran taraf yakalar).

Aylik yeniden kestirim: UTC ayin ilk sinyalinde esik bir kez hesaplanir (`level_cuts`, degistirilmez):
o aydan onceki tum kayitli sinyallerin sup_atr ust ucte bir siniri (en az MIN_POOL sinyal); yetmezse onceki ayin
esigi; ilk ay D1 egitim esigi."""

from __future__ import annotations

import datetime as _dt
import sqlite3
from typing import Any, Dict, List, Optional, Sequence

FIRST_CUT = 1.6196799182797774   # D1 egitim tercili (ROADMAP §26-§27, E027)
MIN_POOL = 300
EID = "E030"
MIN_N = 30
MIN_DAYS = 28
MAX_DAYS = 180

SCHEMA = """
CREATE TABLE IF NOT EXISTS level_shadow (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol    TEXT NOT NULL,
    side      TEXT NOT NULL,
    bar_ts    INTEGER NOT NULL,
    sup_atr   REAL,
    ext_atr   REAL,
    room_atr  REAL,
    month     TEXT NOT NULL,
    cut       REAL NOT NULL,
    keep      INTEGER,            -- 1 TUT, 0 ELE, NULL olcu yok
    logged_ms INTEGER NOT NULL,
    UNIQUE(symbol, bar_ts, side)
);
CREATE TABLE IF NOT EXISTS level_cuts (
    month      TEXT PRIMARY KEY,
    cut        REAL NOT NULL,
    n          INTEGER NOT NULL,
    source     TEXT NOT NULL,     -- d1 | onceki_sinyaller | onceki_ay
    created_ms INTEGER NOT NULL
);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def month_of(ms: int) -> str:
    return _dt.datetime.fromtimestamp(ms / 1000, _dt.timezone.utc).strftime("%Y-%m")


def month_start_ms(month: str) -> int:
    y, m = (int(x) for x in month.split("-"))
    return int(_dt.datetime(y, m, 1, tzinfo=_dt.timezone.utc).timestamp() * 1000)


def upper_tercile(xs: Sequence[float]) -> float:
    s = sorted(xs)
    return s[(2 * len(s)) // 3]          # orion.features.levels.tercile_cuts ile ayni indeks


def cut_for(conn: sqlite3.Connection, month: str, now_ms: int) -> float:
    row = conn.execute("SELECT cut FROM level_cuts WHERE month=?", (month,)).fetchone()
    if row:
        return float(row[0])
    start = month_start_ms(month)
    pool = [r[0] for r in conn.execute("SELECT sup_atr FROM level_shadow WHERE bar_ts < ? AND sup_atr IS NOT NULL",
                                       (start,))]
    if len(pool) >= MIN_POOL:
        cut, src = upper_tercile(pool), "onceki_sinyaller"
    else:
        prev = conn.execute("SELECT cut FROM level_cuts WHERE month < ? ORDER BY month DESC LIMIT 1", (month,)).fetchone()
        cut, src = (float(prev[0]), "onceki_ay") if prev else (FIRST_CUT, "d1")
    conn.execute("INSERT OR IGNORE INTO level_cuts(month, cut, n, source, created_ms) VALUES(?,?,?,?,?)",
                 (month, cut, len(pool), src, now_ms))
    conn.commit()
    return float(conn.execute("SELECT cut FROM level_cuts WHERE month=?", (month,)).fetchone()[0])


def measure(candles: Sequence[Sequence[float]], side: str) -> Optional[Dict[str, float]]:
    """Kapanmis mumlar; son mum = sinyal mumu. Tanim orion/features/levels.py (tek kaynak)."""
    from orion.features import levels as LV
    h = [float(c[2]) for c in candles]
    lw = [float(c[3]) for c in candles]
    cl = [float(c[4]) for c in candles]
    return LV.at(h, lw, cl, len(cl) - 1, side)


def record(conn: sqlite3.Connection, symbol: str, side: str, bar_ts: int, m: Optional[Dict[str, float]],
           now_ms: int) -> Optional[int]:
    """Tahmini bir kez yazar (ayni sinyal ikinci kez yazilmaz). Donus: keep (1/0) ya da None."""
    month = month_of(bar_ts)
    cut = cut_for(conn, month, now_ms)
    sup = None if m is None else m.get("sup_atr")
    keep = None if sup is None else int(sup < cut)
    conn.execute("INSERT OR IGNORE INTO level_shadow(symbol, side, bar_ts, sup_atr, ext_atr, room_atr, month, cut, keep, "
                 "logged_ms) VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (symbol, side, bar_ts, sup, None if m is None else m.get("ext_atr"),
                  None if m is None else m.get("room_atr"), month, cut, keep, now_ms))
    conn.commit()
    return keep


# ------------------------------------------------------------------ rapor (salt okunur)
def _mean(xs: List[float]) -> Optional[float]:
    return sum(xs) / len(xs) if xs else None


def decision(n_keep: int, days: float, diff: Optional[float], keep_mean: Optional[float]) -> Optional[str]:
    if n_keep >= MIN_N and days >= MIN_DAYS:
        return "aday_insana" if (diff is not None and diff > 0 and keep_mean is not None and keep_mean > 0) else "dustu"
    if days >= MAX_DAYS:
        return "yetersiz"
    return None


def report(conn: sqlite3.Connection, mode: str = "paper", now_ms: Optional[int] = None) -> Optional[Dict[str, Any]]:
    try:
        first = conn.execute("SELECT MIN(logged_ms) FROM level_shadow").fetchone()[0]
    except sqlite3.OperationalError:
        return None
    if first is None:
        return None
    import time as _t
    now_ms = int(_t.time() * 1000) if now_ms is None else now_ms
    rows = conn.execute(
        "SELECT t.pnl_usdt, t.status, l.keep, l.month, l.sup_atr, l.cut FROM trades t JOIN level_shadow l "
        "ON l.symbol = t.symbol AND l.side = t.side AND l.bar_ts = t.opened_bar_ts "
        "WHERE t.mode = ? AND t.opened_at >= ?", (mode, first)).fetchall()
    closed = [r for r in rows if r[1] == "closed" and r[0] is not None]
    allp = [float(r[0]) for r in closed]
    keepp = [float(r[0]) for r in closed if r[2] == 1]
    dropp = [float(r[0]) for r in closed if r[2] == 0]
    am, km = _mean(allp), _mean(keepp)
    diff = None if am is None or km is None else km - am
    days = (now_ms - first) / 86400000
    months = []
    for mo, cut, n, src in conn.execute("SELECT month, cut, n, source FROM level_cuts ORDER BY month"):
        sig = conn.execute("SELECT COUNT(*), SUM(keep=1), SUM(keep IS NULL) FROM level_shadow WHERE month=?", (mo,)).fetchone()
        mc = [r for r in closed if r[3] == mo]
        months.append({"month": mo, "cut": cut, "pool": n, "source": src, "signals": sig[0], "keep": sig[1] or 0,
                       "no_measure": sig[2] or 0, "closed": len(mc), "all_mean": _mean([float(r[0]) for r in mc]),
                       "keep_mean": _mean([float(r[0]) for r in mc if r[2] == 1]),
                       "keep_closed": sum(1 for r in mc if r[2] == 1)})
    return {"start_ms": first, "days": days, "trades": len(rows), "closed": len(closed), "open": len(rows) - len(closed),
            "all": {"n": len(allp), "mean": am, "sum": sum(allp)},
            "keep": {"n": len(keepp), "mean": km, "sum": sum(keepp)},
            "drop": {"n": len(dropp), "mean": _mean(dropp), "sum": sum(dropp)},
            "no_measure": sum(1 for r in closed if r[2] is None),
            "diff": diff, "months": months, "min_n": MIN_N, "min_days": MIN_DAYS,
            "decision": decision(len(keepp), days, diff, km)}

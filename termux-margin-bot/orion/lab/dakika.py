"""M1 (docs/orion/DAKIKA_PROMPT.md): 1 dk 'dusus + sert donus' teyidiyle giris. SAYIM, karar degil; bot degismez.

Sinyaller ve cikis yolu: orion/lab/tetik.events (botun ST modu, teyitli sinyaller). 1 dk mumlar Binance USDT-M
gunluk arsivinden (data.binance.vision), yalniz sinyal gunleri; ayri onbellek DB'ye yazilir.
Yollar on kayitli (DAKIKA_PROMPT): A taban, M1 yutan (yoksa islem yok), M2 yutan+ (yoksa 60. dk), M3 sert (govde x2).
Donem 2021..2025 (gorulmus; yalniz hipotez)."""

from __future__ import annotations

import datetime as dt
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional, Sequence

from ..data import archive as A
from . import tetik as G
from .k1 import boot_ci

WINDOW_MIN = 60
MIN_MS = 60_000
BODY_X = 2.0
WAYS = ("m1", "m2", "m3")


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS k1m (symbol TEXT NOT NULL, open_time INTEGER NOT NULL, open REAL, high REAL,
        low REAL, close REAL, PRIMARY KEY (symbol, open_time)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS k1m_days (symbol TEXT NOT NULL, day TEXT NOT NULL, ok INTEGER NOT NULL,
        PRIMARY KEY (symbol, day)) WITHOUT ROWID;""")


def day_url(symbol: str, day: str) -> str:
    pair = f"{symbol}USDT"
    return f"{A.BASE}/daily/klines/{pair}/1m/{pair}-1m-{day}.zip"


def _days(ts: int, minutes: int) -> List[str]:
    a = dt.datetime.fromtimestamp(ts / 1000, dt.timezone.utc).date()
    b = dt.datetime.fromtimestamp((ts + minutes * MIN_MS) / 1000, dt.timezone.utc).date()
    return sorted({a.isoformat(), b.isoformat()})


def fetch(cache: sqlite3.Connection, need: Sequence[tuple], getter: Callable[[str], bytes] = A.http_get,
          workers: int = 8, progress=lambda m: None) -> None:
    """need: (symbol, 'YYYY-MM-DD'). Eksik gunleri indirir (404 = arsivde yok, ok=0 kaydedilir)."""
    ensure(cache)
    have = {(s, d) for s, d in cache.execute("SELECT symbol, day FROM k1m_days")}
    todo = sorted({x for x in need if x not in have})

    def one(x):
        s, d = x
        try:
            rows, _ = A.parse_klines(A.unzip_lines(getter(day_url(s, d))))
            return x, rows
        except A.NotFound:
            return x, None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for k, (x, rows) in enumerate(ex.map(one, todo)):
            if rows:
                cache.executemany("INSERT OR REPLACE INTO k1m VALUES (?,?,?,?,?,?)",
                                  [(x[0], r[0], r[1], r[2], r[3], r[4]) for r in rows])
            cache.execute("INSERT OR REPLACE INTO k1m_days VALUES (?,?,?)", (x[0], x[1], 1 if rows else 0))
            if k % 100 == 0:
                cache.commit()
                progress(f"1 dk {k}/{len(todo)}")
    cache.commit()


def bars(cache: sqlite3.Connection, symbol: str, t0: int, minutes: int = WINDOW_MIN) -> List[tuple]:
    return cache.execute("SELECT open_time, open, high, low, close FROM k1m WHERE symbol=? AND open_time>=? AND "
                         "open_time<? ORDER BY open_time", (symbol, t0, t0 + minutes * MIN_MS)).fetchall()


def find_entry(side: str, bs: Sequence[tuple], stop: float, strict: bool = False) -> Optional[tuple]:
    """Ilk 'ters mum + yutan donus'. Doner (fiyat (kaymasiz), donus mumu indeksi) | ('iptal', i) | None."""
    d = 1 if side == "long" else -1
    for k, (_t, o, h, lw, c) in enumerate(bs):
        if (lw <= stop) if d == 1 else (h >= stop):
            return ("iptal", k)                       # girisden once stopa degdi: sinyal iptal
        if k == 0:
            continue
        po, pc = bs[k - 1][1], bs[k - 1][4]
        against = (pc < po) if d == 1 else (pc > po)
        rev = ((c > o) and (c > po)) if d == 1 else ((c < o) and (c < po))
        if against and rev and (not strict or abs(c - o) >= BODY_X * abs(pc - po)):
            return (c, k)
    return None


def evaluate(e: Dict, bs: Sequence[tuple], slip: float, fee: float) -> Dict[str, Optional[float]]:
    """Bir teyitli sinyal icin yollarin R'si (None = veri yok). bs: t0'dan itibaren 1 dk mumlar."""
    side, stop, x = e["side"], e["stop"], e["exit"]
    d = 1 if side == "long" else -1
    out: Dict[str, Optional[float]] = {"base": e["base"]}
    if len(bs) < WINDOW_MIN * 0.9:
        return {k: None for k in ("base",) + WAYS}
    for way, strict, fallback in (("m1", False, False), ("m2", False, True), ("m3", True, False)):
        hit = find_entry(side, bs, stop, strict)
        if hit is None and fallback:
            hit = (bs[-1][4], len(bs) - 1)            # 60. dk kapanisi
        if hit is None or hit[0] == "iptal":
            out[way], out[way + "_fill"] = 0.0, None
            continue
        px = hit[0] * (1 + d * slip)
        out[way] = G.r_of(side, px, x, stop, fee)
        out[way + "_fill"] = px
        out[way + "_min"] = hit[1] + 1
    return out


def run(conn: sqlite3.Connection, cache: sqlite3.Connection, symbols: Optional[Sequence[str]] = None,
        getter: Callable[[str], bytes] = A.http_get, progress=lambda m: None) -> Dict:
    cfg = G._st_cfg()
    evs = [e for e in G.events(conn, symbols, progress) if e["confirmed"] and e.get("entry_ts")]
    fetch(cache, [(e["symbol"], d) for e in evs for d in _days(e["entry_ts"], WINDOW_MIN)], getter, progress=progress)
    rows = []
    for e in evs:
        r = evaluate(e, bars(cache, e["symbol"], e["entry_ts"]), cfg.slippage_pct / 100, cfg.fee_rate)
        if r["base"] is None:
            continue
        r.update(symbol=e["symbol"], bar_ts=e["bar_ts"], entry=e["entry"], side=e["side"])
        rows.append(r)
    return summarize(rows, skipped=len(evs) - len(rows))


def summarize(rows: List[Dict], skipped: int = 0) -> Dict:
    n = len(rows)
    top = sorted(rows, key=lambda r: r["base"], reverse=True)[:max(1, n // 10)] if rows else []
    out = {"n": n, "no_data": skipped, "base_r": sum(r["base"] for r in rows), "top_n": len(top),
           "top_base_r": sum(r["base"] for r in top),
           "first": min((r["bar_ts"] for r in rows), default=None), "last": max((r["bar_ts"] for r in rows), default=None)}
    for w in WAYS:
        g: Dict[int, List[float]] = {}
        for r in rows:
            g.setdefault(r["bar_ts"] // 86_400_000, []).append(r[w] - r["base"])
        filled = [r for r in rows if r.get(w + "_fill")]
        better = [r for r in filled if (1 if r["side"] == "long" else -1) * (r["entry"] - r[w + "_fill"]) > 0]
        mins = sorted(r[w + "_min"] for r in filled)
        out[w] = {"r": sum(r[w] for r in rows), "filled": len(filled), "better_px": len(better),
                  "ci": boot_ci(g), "top_missed": sum(1 for r in top if not r.get(w + "_fill")),
                  "top_r": sum(r[w] for r in top), "min_median": mins[len(mins) // 2] if mins else None}
    return out


def text(r: Dict) -> str:
    def f(v, k=1):
        return "—" if v is None else f"{v:+.{k}f}"

    n = max(r["n"], 1)
    names = {"m1": "M1 yutan (yoksa islem yok)", "m2": "M2 yutan+ (yoksa 60. dk)", "m3": "M3 sert govde x2"}
    lines = [f"M1 1 dk donus teyidi (SAYIM, gorulmus {G._d(r['first'])}..{G._d(r['last'])}, ST modu, tek tek, R net)",
             f"Teyitli sinyal {r['n']} (1 dk verisi yok: {r['no_data']}) · A taban {f(r['base_r'])}R "
             f"({f(r['base_r'] / n, 3)}R/islem) · en iyi %10: {r['top_n']} islem {f(r['top_base_r'])}R"]
    for w in WAYS:
        x = r[w]
        ci = x["ci"]
        lines.append(f"{names[w]:<28}: {f(x['r'])}R · dolan {x['filled']}/{r['n']} (ortanca {x['min_median'] or '—'}. dk)"
                     f" · fiyat daha iyi {x['better_px']} · fark/olay GA [{f(ci[0], 3)}, {f(ci[1], 3)}] · "
                     f"en iyi %10'da kacan {x['top_missed']} ({f(x['top_r'])}R)")
    lines.append("Gorulmus veri: yalniz hipotez. Karar = on kayitli deney + ileriye donuk veri + kullanici onayi.")
    return "\n".join(lines)

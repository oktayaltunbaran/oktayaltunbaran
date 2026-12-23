"""D1 (docs/orion/SR_PROMPT.md): destek/direnc olculerinin gercek veride bakis-ileri testi ve YALNIZ EGITIM
donemindeki dagilimi. Sonuclara (K/Z) bakilmaz; dogrulama ve 2026 acilmaz. D2 esikleri buradaki egitim
tercilleridir (on kayit ROADMAP §26)."""

from __future__ import annotations

import sqlite3
from typing import Dict, List

from ..features import levels as LV
from . import walkforward as W

LEAK_COINS = ("BTC", "ETH", "SOL")


def leak_errors(conn: sqlite3.Connection, n: int = 1500) -> List[str]:
    errs: List[str] = []
    for c in LEAK_COINS:
        rows = conn.execute("SELECT open_time, open, high, low, close FROM klines WHERE symbol=? AND tf='2h' "
                            "ORDER BY open_time", (c,)).fetchall()
        if len(rows) < 600:
            continue
        errs += [f"{c}: {e}" for e in LV.lookahead_check(rows[-n:])]
    return errs


def train_signals(conn: sqlite3.Connection, min_qv: float = 20e6) -> Dict[str, List[tuple]]:
    """Egitim bolumundeki likit sinyaller (yalniz bar_ts, yon; sonuc sutunlari OKUNMAZ)."""
    import json
    out: Dict[str, List[tuple]] = {}
    lo, hi = W.TRAIN
    for sym, bt, side, feats in conn.execute("SELECT symbol, bar_ts, side, features FROM signals "
                                             "WHERE bar_ts>=? AND bar_ts<?", (lo, hi)):
        qv = (json.loads(feats) if feats else {}).get("quote_vol_30d")
        if min_qv and (qv is None or qv < min_qv):
            continue
        out.setdefault(sym, []).append((bt, side))
    return out


def run(conn: sqlite3.Connection, min_qv: float = 20e6, progress=lambda s: None) -> Dict:
    progress("bakis-ileri testi (BTC, ETH, SOL)...")
    leak = leak_errors(conn)
    sigs = train_signals(conn, min_qv)
    vals: Dict[str, Dict[str, list]] = {s: {n: [] for n in LV.NAMES} for s in ("long", "short")}
    missing = 0
    for k, (sym, lst) in enumerate(sorted(sigs.items())):
        if k % 50 == 0:
            progress(f"olculer {k}/{len(sigs)} coin")
        rows = conn.execute("SELECT open_time, open, high, low, close FROM klines WHERE symbol=? AND tf='2h' "
                            "AND open_time<? ORDER BY open_time", (sym, W.TRAIN[1])).fetchall()
        for (bt, side), m in LV.for_signals(rows, lst).items():
            if m is None:
                missing += 1
                continue
            for n in LV.NAMES:
                vals[side][n].append(m[n])
    desc = {side: {n: LV.describe(v) for n, v in d.items()} for side, d in vals.items()}
    allv = {n: vals["long"][n] + vals["short"][n] for n in LV.NAMES}
    return {"version": LV.LEVELS_VERSION, "leak_errors": leak, "n_signals": sum(len(v) for v in sigs.values()),
            "missing": missing, "describe": desc, "cuts": {n: LV.tercile_cuts(v) for n, v in allv.items()}}


def text(r: Dict) -> str:
    f = lambda x: "—" if x is None else f"{x:+.2f}"  # noqa: E731
    L = [f"D1 destek/direnc olculeri ({r['version']}) · YALNIZ EGITIM (2021-01..2024-06), sonuclara bakilmadi",
         f"Bakis-ileri testi: {'TEMIZ' if not r['leak_errors'] else 'HATA: ' + '; '.join(r['leak_errors'][:3])}",
         f"Sinyal: {r['n_signals']} (olcu yok: {r['missing']})", "",
         "olcu | yon | n | %10 | %33 | %50 | %67 | %90 | uca kesilen"]
    for side in ("long", "short"):
        for n in LV.NAMES:
            d = r["describe"][side][n]
            L.append(f"{n} | {side} | {d['n']} | {f(d['p10'])} | {f(d['p33'])} | {f(d['p50'])} | {f(d['p67'])} | "
                     f"{f(d['p90'])} | {d['capped']}")
    L += ["", "D2 esikleri (egitim tercilleri, iki yon birlikte; ATR cinsinden):"]
    for n, c in r["cuts"].items():
        L.append(f"  {n}: alt %33 < {f(c[0]) if c else '—'} · ust %33 >= {f(c[1]) if c else '—'}")
    return "\n".join(L)

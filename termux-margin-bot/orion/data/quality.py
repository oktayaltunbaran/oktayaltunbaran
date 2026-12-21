"""Veri kalitesi raporu: eksik mum, tekrar, sirasiz satir, gecersiz OHLC, sifir hacim, asiri sicrama,
eski veri, funding/metrics boslugu. Hicbir eksik doldurulmaz; yalnizca raporlanir.

Kararlar (onceden sabit):
* Sicrama: |log getiri| > 8 x robust sigma (1.4826 x MAD). Hata degil, "incelenecek" isaretidir.
* Eski veri: son mumun kapanisi simdiden 3 gunden eski.
* Durum: son mum 30 gunden eski -> BITMIS (listeden cikmis; arastirmada o tarihe kadar kullanilir);
  gecersiz OHLC / dosya hatasi -> SORUNLU; eksik mum > %0.5, eski veri, metrics kapsami
  < %95 -> UYARI; aksi halde TEMIZ.
"""

from __future__ import annotations

import math
import sqlite3
import statistics
import time
from typing import Any, Dict, List, Optional

from .. import TF, TF_MS

SPIKE_K = 8.0
STALE_MS = 3 * 86_400_000
ENDED_MS = 30 * 86_400_000  # bundan eski son mum: sozlesme sona ermis / listeden cikmis
GAP_WARN_PCT = 0.5
METRICS_MIN_COVER = 95.0
METRICS_MIN_SAMPLES = 12  # 2 saatte 24 olcum beklenir; yarisindan azi "seyrek"


def _gaps(times: List[int], step: int) -> List[tuple]:
    """(baslangic, bitis, eksik adet) — ardisik iki kayit arasi step'ten buyukse."""
    out = []
    for a, b in zip(times, times[1:]):
        if b - a > step:
            out.append((a + step, b - step, (b - a) // step - 1))
    return out


def kline_report(conn: sqlite3.Connection, symbol: str, now_ms: int) -> Dict[str, Any]:
    rows = conn.execute("SELECT open_time, open, high, low, close, volume, taker_buy_volume FROM klines "
                        "WHERE symbol=? AND tf=? ORDER BY open_time", (symbol, TF)).fetchall()
    if not rows:
        return {"n": 0}
    t = [r[0] for r in rows]
    gaps = _gaps(t, TF_MS)
    missing = sum(g[2] for g in gaps)
    expected = (t[-1] - t[0]) // TF_MS + 1
    invalid = [r[0] for r in rows if r[3] <= 0 or r[2] < max(r[1], r[4]) or r[3] > min(r[1], r[4]) or r[2] < r[3]]
    taker_bad_ts = [r[0] for r in rows if r[6] is not None and r[6] > r[5] * (1 + 1e-9)]
    taker_bad = len(taker_bad_ts)
    zero_vol = sum(1 for r in rows if not r[5])
    rets = [(rows[i][0], math.log(rows[i][4] / rows[i - 1][4])) for i in range(1, len(rows))
            if rows[i][0] - rows[i - 1][0] == TF_MS and rows[i - 1][4] > 0 and rows[i][4] > 0]
    spikes: List[tuple] = []
    if len(rets) > 30:
        vals = [r for _, r in rets]
        med = statistics.median(vals)
        sigma = 1.4826 * statistics.median([abs(v - med) for v in vals]) or 1e-12
        spikes = [(ts, round(v * 100, 2)) for ts, v in rets if abs(v - med) > SPIKE_K * sigma]
    last_close = t[-1] + TF_MS
    return {"n": len(rows), "first": t[0], "last": t[-1], "expected": expected, "missing": missing,
            "missing_pct": round(missing / expected * 100, 3) if expected else 0.0,
            "gaps": sorted(gaps, key=lambda g: -g[2])[:5], "invalid_ohlc": len(invalid),
            "invalid_examples": invalid[:3], "taker_gt_volume": taker_bad, "taker_examples": taker_bad_ts[:3], "zero_volume": zero_vol,
            "spikes": len(spikes), "spike_examples": sorted(spikes, key=lambda s: -abs(s[1]))[:3],
            "stale": STALE_MS < now_ms - last_close <= ENDED_MS, "ended": now_ms - last_close > ENDED_MS,
            "age_h": round((now_ms - last_close) / 3_600_000, 1)}


def funding_report(conn: sqlite3.Connection, symbol: str) -> Dict[str, Any]:
    rows = conn.execute("SELECT ts, rate, interval_h FROM funding WHERE symbol=? ORDER BY ts", (symbol,)).fetchall()
    if not rows:
        return {"n": 0}
    gaps = 0
    for (a, _, ih), (b, _, _) in zip(rows, rows[1:]):
        if b - a > 2 * (ih or 8) * 3_600_000 + 60_000:  # zaman damgasinda birkac ms sapma olur
            gaps += 1
    return {"n": len(rows), "first": rows[0][0], "last": rows[-1][0], "gaps": gaps,
            "max_abs_pct": round(max(abs(r[1]) for r in rows) * 100, 4),
            "intervals": sorted({r[2] for r in rows if r[2]})}


def metrics_report(conn: sqlite3.Connection, symbol: str) -> Dict[str, Any]:
    rows = conn.execute("SELECT bucket, n FROM metrics2h WHERE symbol=? ORDER BY bucket", (symbol,)).fetchall()
    if not rows:
        return {"n": 0}
    b = [r[0] for r in rows]
    expected = (b[-1] - b[0]) // TF_MS + 1
    return {"n": len(rows), "first": b[0], "last": b[-1], "cover_pct": round(len(rows) / expected * 100, 2),
            "sparse": sum(1 for r in rows if r[1] < METRICS_MIN_SAMPLES)}


def files_report(conn: sqlite3.Connection, symbol: str) -> Dict[str, Any]:
    q = conn.execute("SELECT status, COUNT(*), COALESCE(SUM(dups),0), COALESCE(SUM(unsorted),0), "
                     "COALESCE(SUM(bad),0) FROM files WHERE symbol=? GROUP BY status", (symbol,)).fetchall()
    out = {"ok": 0, "missing": 0, "error": 0, "raw_dups": 0, "raw_unsorted": 0, "raw_bad": 0}
    for st, n, d, u, bad in q:
        out[st] = n
        out["raw_dups"] += d
        out["raw_unsorted"] += u
        out["raw_bad"] += bad
    out["errors"] = [r[0] for r in conn.execute(
        "SELECT note FROM files WHERE symbol=? AND status='error' LIMIT 3", (symbol,))]
    return out


def status_of(r: Dict[str, Any]) -> str:
    k, f, m = r["klines"], r["files"], r["metrics"]
    if not k.get("n"):
        return "VERI YOK"
    if k["invalid_ohlc"] or k["taker_gt_volume"] or f["error"] or f["raw_bad"]:
        return "SORUNLU"
    if k.get("ended"):
        return "BITMIS"
    if k["missing_pct"] > GAP_WARN_PCT or k["stale"] or (m.get("n") and m["cover_pct"] < METRICS_MIN_COVER):
        return "UYARI"
    return "TEMIZ"


def report(conn: sqlite3.Connection, symbols: Optional[List[str]] = None,
           now_ms: Optional[int] = None) -> Dict[str, Any]:
    now_ms = now_ms or int(time.time() * 1000)
    symbols = symbols or [r[0] for r in conn.execute("SELECT DISTINCT symbol FROM klines ORDER BY symbol")]
    out = []
    for s in symbols:
        r = {"symbol": s, "klines": kline_report(conn, s, now_ms), "funding": funding_report(conn, s),
             "metrics": metrics_report(conn, s), "files": files_report(conn, s)}
        r["status"] = status_of(r)
        out.append(r)
    counts: Dict[str, int] = {}
    for r in out:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"generated_ms": now_ms, "tf": TF, "symbols": out, "counts": counts}


def _d(ms: Optional[int]) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ms / 1000)) if ms else "-"


def report_text(rep: Dict[str, Any]) -> str:
    lines = [f"ORION veri kalitesi ({rep['tf']}) · " + " · ".join(f"{k} {v}" for k, v in sorted(rep["counts"].items()))]
    for r in rep["symbols"]:
        k, fu, m, f = r["klines"], r["funding"], r["metrics"], r["files"]
        if not k.get("n"):
            lines.append(f"{r['symbol']:<9} VERI YOK")
            continue
        parts = [f"{_d(k['first'])}..{_d(k['last'])}", f"{k['n']} mum", f"eksik {k['missing']} (%{k['missing_pct']})"]
        if k["invalid_ohlc"]:
            parts.append(f"gecersiz OHLC {k['invalid_ohlc']}")
        if k["taker_gt_volume"]:
            parts.append(f"taker > hacim {k['taker_gt_volume']} mum ({', '.join(_d(t) for t in k['taker_examples'])})")
        if k["zero_volume"]:
            parts.append(f"sifir hacim {k['zero_volume']}")
        if k["spikes"]:
            parts.append(f"sicrama {k['spikes']} (" + ", ".join(f"{_d(t)} %{v}" for t, v in k["spike_examples"]) + ")")
        if k["stale"]:
            parts.append(f"ESKI ({k['age_h']} s)")
        if k.get("ended"):
            parts.append("son mum 30 gunden eski (listeden cikmis olabilir)")
        if f["raw_dups"] or f["raw_unsorted"]:
            parts.append(f"ham tekrar {f['raw_dups']} / sirasiz {f['raw_unsorted']}")
        if f["error"]:
            parts.append(f"dosya hatasi {f['error']}")
        parts.append(f"funding {fu.get('n', 0)} (bosluk {fu.get('gaps', 0)})")
        if m.get("n"):
            parts.append(f"metrics kapsam %{m['cover_pct']} (seyrek {m['sparse']})")
        lines.append(f"{r['symbol']:<9} {r['status']:<7} " + " · ".join(parts))
        for g in k["gaps"][:2]:
            lines.append(f"{'':9} bosluk {_d(g[0])}..{_d(g[1])}: {g[2]} mum")
    return "\n".join(lines)

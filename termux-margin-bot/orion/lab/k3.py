"""K3 (docs/EKIP_PROMPT.md): evren bandi ve kazanma orani haritasi. SAYIM, karar degil; bot ayari degismez.

1) Evren: telefon >= 5M$ isler, kanit >= 20M$. Botun gercek ST modunda 5-20M$ bandindaki sinyallerin tek basina R'si
   (k1.solo_r) >= 20M$ ile karsilastirilir (gun-kume GA).
2) Kazanma orani haritasi (kullanici 23.12.2026: "9 islemden 7-8'i basarili olsun"): ayni sinyaller (sabit semanin tum
   sinyalleri, >= 20M$), giris = sinyal hafizasindaki giris, sabit fiyat TP / SL izgarasi, en cok 30 gun (sonra piyasa
   kapanisi). Komisyon %0.06 x 2, stopta kayma %0.05. 2s mumda TP ve SL ayni mumdaysa SL (botun kotumser kurali; dar
   seviyelerde kazanma oranini DUSUK gosterir). Sonuc nominalin yuzdesi; 5x'te ROI = 5 x fiyat yuzdesi.
Donem 2021-01..2025-12 (gorulmus; 2026 kullanilmaz)."""

from __future__ import annotations

import sqlite3
from typing import Dict, List, Optional

from .. import TF
from . import portfolio as P
from . import walkforward as W
from .k1 import boot_ci, solo_r

TP_PCT = (0.5, 1.0, 2.0, 4.0)
SL_PCT = (1.4, 3.0, 6.0, 10.0)
HORIZON = 360                 # 2s mum = 30 gun
FEE, SLIP = 0.0006, 0.0005
LO, HI = W.TRAIN[0], W.VALID[1]


def first_hits(side: str, entry: float, bars, tps=TP_PCT, sls=SL_PCT):
    """bars: (ts, o, h, l, c). Doner: ({tp: ilk mum indeksi}, {sl: ilk mum indeksi}, son kapanis, mum sayisi)."""
    d = 1 if side == "long" else -1
    tp_hit: Dict[float, int] = {}
    sl_hit: Dict[float, int] = {}
    last, n = None, 0
    for i, (_ts, _o, h, lo, c) in enumerate(bars):
        fav = (h / entry - 1) * 100 if d == 1 else (1 - lo / entry) * 100
        adv = (1 - lo / entry) * 100 if d == 1 else (h / entry - 1) * 100
        for t in tps:
            if t not in tp_hit and fav >= t:
                tp_hit[t] = i
        for s in sls:
            if s not in sl_hit and adv >= s:
                sl_hit[s] = i
        last, n = c, i + 1
        if len(tp_hit) == len(tps) and len(sl_hit) == len(sls):
            break
    return tp_hit, sl_hit, last, n


def outcome(side: str, entry: float, tp: float, sl: float, tp_hit, sl_hit, last) -> Optional[float]:
    """Net sonuc, nominalin yuzdesi. Ayni mumda ikisi de: SL."""
    i_t, i_s = tp_hit.get(tp), sl_hit.get(sl)
    if i_s is not None and (i_t is None or i_s <= i_t):
        return -sl - (2 * FEE + SLIP) * 100
    if i_t is not None:
        return tp - 2 * FEE * 100
    if last is None:
        return None
    d = 1 if side == "long" else -1
    return d * (last / entry - 1) * 100 - 2 * FEE * 100


def _bars(conn, sym, start, n=HORIZON):
    return conn.execute("SELECT open_time, open, high, low, close FROM klines WHERE symbol=? AND tf=? AND open_time>=? "
                        "ORDER BY open_time LIMIT ?", (sym, TF, start, n)).fetchall()


def winrate_map(conn: sqlite3.Connection, sigs: List[P.Sig], progress=lambda s: None) -> Dict:
    cells = {(t, s): {"n": 0, "win": 0, "sum": 0.0, "ambig": 0, "open": 0, "days": {}} for t in TP_PCT for s in SL_PCT}
    for k, sg in enumerate(sigs):
        if sg.entry is None:
            continue
        bars = _bars(conn, sg.symbol, sg.entry_ts)
        if not bars:
            continue
        th, sh, last, _ = first_hits(sg.side, sg.entry, bars)
        for (t, s), c in cells.items():
            r = outcome(sg.side, sg.entry, t, s, th, sh, last)
            if r is None:
                continue
            c["n"] += 1
            c["win"] += r > 0
            c["sum"] += r
            c["ambig"] += th.get(t) is not None and th.get(t) == sh.get(s)
            c["open"] += th.get(t) is None and sh.get(s) is None
            c["days"].setdefault(P._day(sg.bar_ts), []).append(r)
        if (k + 1) % 5000 == 0:
            progress(f"  harita {k + 1}/{len(sigs)}")
    out = {}
    for key, c in cells.items():
        days = c.pop("days")
        n = c["n"] or 1
        out[f"{key[0]}/{key[1]}"] = {"tp": key[0], "sl": key[1], "n": c["n"], "win_rate": c["win"] / n,
                                     "mean_pct": c["sum"] / n, "ambig": c["ambig"] / n, "open": c["open"] / n,
                                     # iyimser sinir: ayni mumdaki TP+SL'nin hepsi kazanc sayilsa
                                     "win_opt": (c["win"] + c["ambig"]) / n,
                                     "mean_opt": (c["sum"] + c["ambig"] * (key[0] + key[1] + SLIP * 100)) / n,
                                     "ci": boot_ci(days, reps=500)}
    return out


def _r_stats(sigs: List[P.Sig]) -> Dict:
    rs, days = [], {}
    for s in sigs:
        r = solo_r(s)
        if r is None:
            continue
        rs.append(r)
        days.setdefault(P._day(s.bar_ts), []).append(r)
    return {"n": len(rs), "mean_r": sum(rs) / len(rs) if rs else None,
            "win_rate": sum(r > 0 for r in rs) / len(rs) if rs else None, "ci": boot_ci(days)}


def universe(conn: sqlite3.Connection) -> Dict:
    hi_ = P.load(conn, "st", 20e6, since=LO, until=HI)
    keys = {(s.symbol, s.bar_ts) for s in hi_}
    band = [s for s in P.load(conn, "st", 5e6, since=LO, until=HI) if (s.symbol, s.bar_ts) not in keys]
    return {"ge20": _r_stats(hi_), "b5_20": _r_stats(band)}


def run(conn: sqlite3.Connection, progress=lambda s: None) -> Dict:
    progress("evren bandi (ST modu)...")
    uni = universe(conn)
    sigs = P.load(conn, "fx", 20e6, since=LO, until=HI)
    progress(f"kazanma orani haritasi: {len(sigs)} sinyal...")
    return {"universe": uni, "signals": len(sigs), "map": winrate_map(conn, sigs, progress)}


def _f(x, f="{:+.3f}"):
    return "—" if x is None else f.format(x)


def text(r: Dict) -> str:
    u = r["universe"]
    L = ["K3 — evren ve kazanma orani (2021-01..2025-12, gorulmus; 2026 kullanilmadi)",
         "1) Evren, botun gercek ST modu, sinyal basina R (gun-kume %95 GA):"]
    for k, lab in (("ge20", ">= 20M$ (kanitli)"), ("b5_20", "5-20M$ (telefon ek evreni)")):
        x = u[k]
        lo, hi = x["ci"]
        L.append(f"   {lab:<27} n {x['n']:>5} · ort {_f(x['mean_r'])}R [{_f(lo)}, {_f(hi)}] · kazanma "
                 f"{_f(x['win_rate'], '{:.1%}')}")
    L.append(f"2) Kazanma orani haritasi: {r['signals']} sinyal (>= 20M$), sabit TP/SL fiyat %, 30 gun ust sinir, "
             "ucretler dahil. 5x: ROI = 5 x fiyat %.")
    L.append("   TP%  SL%   kazanma   islem basi net (nominal %)  %95 GA            ayni mum TP+SL  iyimser sinir "
             "(kazanma / net)")
    for c in sorted(r["map"].values(), key=lambda c: (c["tp"], c["sl"])):
        lo, hi = c["ci"]
        L.append(f"   {c['tp']:<4} {c['sl']:<5} {c['win_rate']:>7.1%}   {c['mean_pct']:+.3f}%"
                 f"                      [{_f(lo)}, {_f(hi)}]  {c['ambig']:>6.1%}          {c['win_opt']:.1%} / "
                 f"{c['mean_opt']:+.3f}%")
    L.append("   30 gunde ne TP ne SL: tum hucrelerde <= %0,2 (piyasa kapanisi).")
    L.append("   Basabas: kazanma orani x ort kazanc = kayip orani x ort kayip. %80 kazanma icin ort kayip ort kazancin "
             "en cok 4 kati olabilir (ucretlerden once).")
    return "\n".join(L)

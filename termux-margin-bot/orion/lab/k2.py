"""K2 (docs/EKIP_PROMPT.md): portfoy yigilmasi. SAYIM, karar degil; kural adayi burada SINANMAZ (on kayit gerekir).

Botun gercek ST modu, telefon ayarlari, 2021-01..2025-12 (2026 KULLANILMAZ), gercek sira (portfolio.simulate). Olculer:
- her 2s mumda ayni yonde acik pozisyon sayisi (zaman agirlikli dagilim);
- islemin girisinde ayni yonde acik pozisyon sayisi (kendisi dahil) -> ort R (gun-kume GA);
- gunluk K/Z (kapanis gunu, botun gunluk limit sayimi gibi) x o gun gorulen en yuksek ayni-yon sayisi;
- en kotu gunler/aylar ve o anki yigilma;
- ayni mumda >= 3 giris olan mumlarda "hepsi ayni sonuc" orani vs bagimsizlik beklentisi (es hareket olcusu)."""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Dict, List

from . import portfolio as P
from . import walkforward as W
from .k1 import boot_ci

TF = 2 * 3600 * 1000
BUCKETS = ((1, 1), (2, 2), (3, 4), (5, 6), (7, 9))
CROWD = 5


def _bar(ts: int) -> int:
    return ts - ts % TF


def _bucket(n: int) -> str:
    for lo, hi in BUCKETS:
        if lo <= n <= hi:
            return f"{lo}" if lo == hi else f"{lo}-{hi}"
    return f">{BUCKETS[-1][1]}"


def occupancy(trades: List[dict]):
    """mum -> (long acik, short acik). Pozisyon [giris mumu, cikis mumu) araliginda acik sayilir."""
    delta: Dict[int, List[int]] = {}
    for t in trades:
        k = 0 if t["side"] == "long" else 1
        a, b = _bar(t["entry_ts"]), _bar(t["exit_ts"])
        delta.setdefault(a, [0, 0])[k] += 1
        delta.setdefault(b, [0, 0])[k] -= 1
    if not delta:
        return {}
    out, cur = {}, [0, 0]
    for b in range(min(delta), max(delta) + TF, TF):
        d = delta.get(b)
        if d:
            cur = [cur[0] + d[0], cur[1] + d[1]]
        out[b] = tuple(cur)
    return out


def at_entry(trades: List[dict]) -> List[int]:
    """Her islemin girisinde (kendisi dahil) ayni yonde acik pozisyon sayisi."""
    out = []
    for t in trades:
        n = sum(1 for u in trades if u["side"] == t["side"] and u["entry_ts"] <= t["entry_ts"] < u["exit_ts"])
        out.append(n)
    return out


def same_outcome(trades: List[dict], min_k: int = 3) -> Dict:
    """Ayni mumda >= min_k giris: hepsi kazanc ya da hepsi kayip orani; beklenen = bagimsiz cekim (genel kazanma orani)."""
    by: Dict[int, List[float]] = {}
    for t in trades:
        by.setdefault(_bar(t["entry_ts"]), []).append(t["pnl"])
    p = sum(1 for t in trades if t["pnl"] > 0) / len(trades) if trades else 0.0
    groups = [g for g in by.values() if len(g) >= min_k]
    hit = sum(1 for g in groups if all(x > 0 for x in g) or all(x <= 0 for x in g))
    exp = sum(p ** len(g) + (1 - p) ** len(g) for g in groups)
    return {"groups": len(groups), "same": hit, "expected": exp, "win_rate": p}


def daily(trades: List[dict], occ: Dict[int, tuple]) -> List[dict]:
    days: Dict[int, dict] = {}
    for b, (lo_, sh) in occ.items():
        d = days.setdefault(b - b % P.DAY_MS, {"pnl": 0.0, "crowd": 0, "n": 0})
        d["crowd"] = max(d["crowd"], lo_, sh)
    for t in trades:
        d = days.setdefault(t["exit_ts"] - t["exit_ts"] % P.DAY_MS, {"pnl": 0.0, "crowd": 0, "n": 0})
        d["pnl"] += t["pnl"]
        d["n"] += 1
    return [{"day": k, **v} for k, v in sorted(days.items())]


def _q(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else None


def run(conn: sqlite3.Connection, progress=lambda s: None) -> Dict:
    lo, hi = W.TRAIN[0], W.VALID[1]
    sigs = P.load(conn, "st", 20e6, holdout_open=False, since=lo, until=hi)
    progress(f"{len(sigs)} sinyal, telefon ayarlariyla simulasyon...")
    res = P.simulate(sigs, P.Policy(scheme="st", min_equity=2000.0), P.Paths(conn, chunk=60))
    trades = [t for t in res.trades if t["exit_ts"] is not None]
    occ = occupancy(trades)
    same = [max(v) for v in occ.values()]
    any_open = [v for v in occ.values() if sum(v) > 0]
    dist = {}
    for v in any_open:
        k = _bucket(max(v))
        dist[k] = dist.get(k, 0) + 1
    ent = at_entry(trades)
    byb: Dict[str, Dict] = {}
    for t, n in zip(trades, ent):
        g = byb.setdefault(_bucket(n), {"rs": [], "days": {}})
        g["rs"].append(t["r"])
        g["days"].setdefault(t["entry_ts"] - t["entry_ts"] % P.DAY_MS, []).append(t["r"])
    entry_rows = {k: {"n": len(g["rs"]), "mean_r": sum(g["rs"]) / len(g["rs"]),
                      "ci": boot_ci(g["days"]) if len(g["rs"]) >= 20 else (None, None)} for k, g in byb.items()}
    days = daily(trades, occ)
    active = [d for d in days if d["n"]]
    crowded = [d["pnl"] for d in active if d["crowd"] >= CROWD]
    calm = [d["pnl"] for d in active if d["crowd"] < CROWD]
    worst = sorted(active, key=lambda d: d["pnl"])[:10]
    p05 = _q([d["pnl"] for d in active], 0.05)
    tail = [d for d in active if d["pnl"] <= p05]
    months: Dict[str, float] = {}
    for d in active:
        m = dt.datetime.fromtimestamp(d["day"] / 1000, dt.timezone.utc).strftime("%Y-%m")
        months[m] = months.get(m, 0.0) + d["pnl"]
    return {"signals": len(sigs), "trades": len(trades), "equity": res.equity, "max_dd": res.max_dd,
            "bars_open": len(any_open), "bars_all": len(occ), "dist": dist,
            "share_crowd_bars": sum(1 for x in same if x >= CROWD) / len(any_open) if any_open else None,
            "entry": entry_rows, "same_outcome": same_outcome(trades),
            "days_active": len(active), "crowded_days": len(crowded),
            "crowded_q05": _q(crowded, 0.05), "calm_q05": _q(calm, 0.05),
            "crowded_mean": sum(crowded) / len(crowded) if crowded else None,
            "calm_mean": sum(calm) / len(calm) if calm else None,
            "tail_p05": p05, "tail_n": len(tail), "tail_crowded": sum(1 for d in tail if d["crowd"] >= CROWD),
            "worst_days": worst, "worst_months": sorted(months.items(), key=lambda kv: kv[1])[:5]}


def _f(x, f="{:+.3f}"):
    return "—" if x is None else f.format(x)


def text(r: Dict) -> str:
    d = lambda ms: dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%d")  # noqa: E731
    L = ["K2 — portfoy yigilmasi (ST modu, telefon ayarlari, 2021-01..2025-12, >= 20M$; 2026 kullanilmadi)",
         f"{r['signals']} sinyal · {r['trades']} islem · bitis {r['equity']:.0f}$ · en buyuk dusus {r['max_dd']:.0f}$",
         f"Pozisyon acik mum: {r['bars_open']} / {r['bars_all']}",
         "Ayni yonde acik pozisyon (pozisyon acik mumlarda, en kalabalik yon):"]
    for k, n in sorted(r["dist"].items(), key=lambda kv: int(kv[0].split("-")[0].lstrip(">"))):
        L.append(f"  {k:>4}: {n:>6} mum ({n / r['bars_open']:.1%})")
    L.append(f"  >= {CROWD} ayni yon: mumlarin {_f(r['share_crowd_bars'], '{:.1%}')}")
    L.append("Girisinde ayni yonde acik sayi (kendisi dahil) -> islem R (gun-kume %95 GA):")
    for k in sorted(r["entry"], key=lambda s: int(s.split("-")[0].lstrip(">"))):
        e = r["entry"][k]
        lo, hi = e["ci"]
        L.append(f"  {k:>4}: n {e['n']:>5} · ort {e['mean_r']:+.3f}R · GA [{_f(lo)}, {_f(hi)}]")
    s = r["same_outcome"]
    L.append(f"Ayni mumda >= 3 giris: {s['groups']} mum; hepsi ayni sonuc {s['same']} "
             f"(bagimsiz olsalardi beklenen {s['expected']:.1f}; kazanma orani {s['win_rate']:.1%})")
    L.append(f"Gunluk K/Z ({r['days_active']} kapanisli gun; {r['crowded_days']} gun >= {CROWD} ayni yon gordu):")
    L.append(f"  yigilmali gun: ort {_f(r['crowded_mean'], '{:+.1f}$')} · en kotu %5 {_f(r['crowded_q05'], '{:+.1f}$')}")
    L.append(f"  sakin gun:     ort {_f(r['calm_mean'], '{:+.1f}$')} · en kotu %5 {_f(r['calm_q05'], '{:+.1f}$')}")
    L.append(f"  en kotu %5 gun (<= {r['tail_p05']:+.1f}$): {r['tail_n']} gun, {r['tail_crowded']} tanesi yigilmali")
    L.append("En kotu 10 gun:")
    for w in r["worst_days"]:
        L.append(f"  {d(w['day'])}: {w['pnl']:+.1f}$ · {w['n']} kapanis · en cok ayni yon {w['crowd']}")
    L.append("En kotu 5 ay: " + ", ".join(f"{m} {v:+.0f}$" for m, v in r["worst_months"]))
    L.append("Not: sayim; kural adayi burada sinanmadi. Bu doneme defalarca bakildi; kural on kayit + ileriye donuk teyit ister.")
    return "\n".join(L)

"""E047 (docs/orion/F3_MOMENTUM.md): kesitsel momentum, haftalik, piyasa notr. Tanim ON KAYITTA sabit.

Olculer yalniz t aninda bilinen mumlardan (open_time < t: t'de biten mum dahil). Giris t'de acilan mumun acilisi,
cikis t+7g'de biten mumun kapanisi. Maliyet agirlik degisimi uzerinden; funding gercek. 2026 okunmaz."""

from __future__ import annotations

import bisect
import math
import random
import sqlite3
from typing import Dict, List, Optional, Sequence, Tuple

from .. import TF
from . import a3 as A3
from . import walkforward as W

EID = "E047"
H2 = 7_200_000
DAY = 86_400_000
WEEK = 7 * DAY
L_MAIN = 14
L_ALL = (7, 14, 28)
MIN_QV = 20e6
QV_BARS = 360
MIN_N = 15
EXCLUDE = ("PAXG", "XAUT")
FEE, SLIP = 0.0006, 0.0005
BLOCK, REPS, SEED = 4, 10_000, 47
MONDAY0 = 1609718400000          # 2021-01-04 00:00 UTC (pazartesi)


def mondays(lo: int, hi: int) -> List[int]:
    """t >= lo ve t + 7g <= hi olan pazartesiler."""
    t = MONDAY0 + max(0, -(-(lo - MONDAY0) // WEEK)) * WEEK
    out = []
    while t + WEEK <= hi:
        out.append(t)
        t += WEEK
    return out


# ---------- coin basina olculer ----------

def features(rows: Sequence[tuple], t: int, Ls: Sequence[int] = L_ALL) -> Optional[Dict]:
    """rows: (open_time, open, close, quote_volume) sirali. Yalniz open_time < t kullanilir."""
    ts = [r[0] for r in rows] if not isinstance(rows, _Rows) else rows.ts
    i = bisect.bisect_left(ts, t) - 1                 # t'de biten mum
    if i < QV_BARS - 1 or rows[i][0] != t - H2:
        return None
    j = i - QV_BARS + 1
    if rows[j][0] != rows[i][0] - (QV_BARS - 1) * H2:
        return None
    qv = sum((r[3] or 0.0) for r in rows[j:i + 1]) / 30
    c = rows[i][2]
    mom = {}
    for L in Ls:
        k = bisect.bisect_left(ts, t - L * DAY - H2, 0, i + 1)
        mom[L] = (c / rows[k][2] - 1) if k <= i and rows[k][0] == t - L * DAY - H2 and rows[k][2] else None
    return {"qv": qv, "mom": mom}


def outcome(rows: Sequence[tuple], t: int) -> Optional[Dict]:
    ts = rows.ts if isinstance(rows, _Rows) else [r[0] for r in rows]
    a = bisect.bisect_left(ts, t)
    if a >= len(rows) or rows[a][0] != t or not rows[a][1]:
        return None
    b = bisect.bisect_left(ts, t + WEEK) - 1          # t+7g'de biten mum ya da son mevcut
    if b < a:
        return None
    return {"entry": rows[a][1], "exit": rows[b][2], "cut": rows[b][0] != t + WEEK - H2}


class _Rows(list):
    def __init__(self, rows):
        super().__init__(rows)
        self.ts = [r[0] for r in rows]


def funding_sum(fund: Sequence[Tuple[int, float]], fts: Sequence[int], t: int) -> Optional[float]:
    """(t, t+7g] funding oranlari toplami (zaman damgasi kaymasi icin +1 sn); kayit yoksa None."""
    a = bisect.bisect_right(fts, t + 1000)
    b = bisect.bisect_right(fts, t + WEEK + 1000)
    return sum(r for _, r in fund[a:b]) if b > a else None


# ---------- veri ----------

def build(conn: sqlite3.Connection, weeks: Sequence[int], progress=lambda m: None) -> Dict:
    syms = [s for (s,) in conn.execute("SELECT symbol FROM symbols WHERE klass='COIN' ORDER BY symbol")
            if s not in EXCLUDE]
    bad = A3.bad_bars(conn)
    cells: Dict[int, List[Dict]] = {t: [] for t in weeks}
    miss = {"funding": 0, "bad": 0, "outcome": 0, "cut": 0}
    for n, sym in enumerate(syms):
        if n % 100 == 0:
            progress(f"f3 olcu {n}/{len(syms)}")
        rows = _Rows(conn.execute("SELECT open_time, open, close, quote_volume FROM klines WHERE symbol=? AND tf=? "
                                  "AND open_time < ? ORDER BY open_time", (sym, TF, W.HOLDOUT_START)).fetchall())
        if len(rows) < QV_BARS:
            continue
        fund = conn.execute("SELECT ts, rate FROM funding WHERE symbol=? ORDER BY ts", (sym,)).fetchall()
        fts = [f[0] for f in fund]
        for t in weeks:
            if t < rows.ts[0] + QV_BARS * H2 or t > rows.ts[-1] + H2:
                continue
            f = features(rows, t)
            if f is None or f["qv"] < MIN_QV:
                continue
            o = outcome(rows, t)
            if o is None:
                miss["outcome"] += 1
                continue
            fs = funding_sum(fund, fts, t)
            if fs is None:
                miss["funding"] += 1
                continue
            cells[t].append({"symbol": sym, "mom": f["mom"], "qv": f["qv"], "ret": o["exit"] / o["entry"] - 1,
                             "fund": fs, "cut": o["cut"],
                             "bad": {L: A3.touches(bad, sym, t - L * DAY, t + WEEK) for L in L_ALL}})
            miss["cut"] += 1 if o["cut"] else 0
    return {"cells": cells, "miss": miss, "n_symbols": len(syms)}


# ---------- portfoy ----------

def week_book(cell: List[Dict], L: int) -> Optional[Dict[str, float]]:
    el = [c for c in cell if c["mom"].get(L) is not None and not c["bad"][L]]
    if len(el) < MIN_N:
        return None
    el.sort(key=lambda c: (-c["mom"][L], c["symbol"]))
    k = len(el) // 5
    w = {c["symbol"]: 0.5 / k for c in el[:k]}
    w.update({c["symbol"]: -0.5 / k for c in el[-k:]})
    return w


def series(data: Dict, weeks: Sequence[int], L: int, cost: float = FEE + SLIP) -> List[Dict]:
    out: List[Dict] = []
    prev: Dict[str, float] = {}
    prev_t = None
    for t in weeks:
        cell = {c["symbol"]: c for c in data["cells"].get(t, [])}
        w = week_book(list(cell.values()), L)
        if w is None:
            if out and prev:
                out[-1]["net"] -= cost * sum(abs(v) for v in prev.values())    # kapanis maliyeti
            prev, prev_t = {}, None
            continue
        if prev_t is None or prev_t != t - WEEK:
            prev = {}
        turn = sum(abs(w.get(s, 0.0) - prev.get(s, 0.0)) for s in set(w) | set(prev))
        gl = sum(v * cell[s]["ret"] for s, v in w.items() if v > 0)
        gs = sum(v * cell[s]["ret"] for s, v in w.items() if v < 0)
        fu = -sum(v * cell[s]["fund"] for s, v in w.items())
        fl = -sum(v * cell[s]["fund"] for s, v in w.items() if v > 0)
        out.append({"t": t, "gross": gl + gs, "long": gl, "short": gs, "fund": fu, "fund_long": fl,
                    "cost": cost * turn, "turn": turn, "net": gl + gs + fu - cost * turn, "n": len(cell),
                    "k": sum(1 for v in w.values() if v > 0)})
        prev, prev_t = w, t
    if out and prev:
        out[-1]["net"] -= cost * sum(abs(v) for v in prev.values())
    return out


def block_ci(xs: Sequence[float], block: int = BLOCK, reps: int = REPS, seed: int = SEED) -> Optional[Tuple[float, float]]:
    n = len(xs)
    if n < 2 * block:
        return None
    rnd = random.Random(seed)
    nb = -(-n // block)
    means = []
    for _ in range(reps):
        s = []
        for _ in range(nb):
            a = rnd.randrange(0, n - block + 1)
            s.extend(xs[a:a + block])
        s = s[:n]
        means.append(sum(s) / n)
    means.sort()
    return means[int(0.025 * reps)], means[int(0.975 * reps) - 1]


def pearson(a: Sequence[float], b: Sequence[float]) -> Optional[float]:
    n = len(a)
    if n < 3:
        return None
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va <= 0 or vb <= 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def max_dd(xs: Sequence[float]) -> float:
    peak = cur = dd = 0.0
    for x in xs:
        cur += x
        peak = max(peak, cur)
        dd = max(dd, peak - cur)
    return dd


def st_weekly(conn: sqlite3.Connection) -> Dict[int, float]:
    from . import e031
    out: Dict[int, float] = {}
    for r in e031.load(conn, MIN_QV)["recs"]:
        t = MONDAY0 + ((r["bar_ts"] - MONDAY0) // WEEK) * WEEK
        out[t] = out.get(t, 0.0) + r["st_r"]
    return out


def summarize(s: List[Dict], stw: Dict[int, float]) -> Dict:
    xs = [r["net"] for r in s]
    n = len(xs)
    if not n:
        return {"weeks": 0}
    return {"weeks": n, "mean": sum(xs) / n, "ci": block_ci(xs), "total": sum(xs), "dd": max_dd(xs),
            "gross": sum(r["gross"] for r in s) / n, "long": sum(r["long"] for r in s) / n,
            "short": sum(r["short"] for r in s) / n, "fund": sum(r["fund"] for r in s) / n,
            "cost": sum(r["cost"] for r in s) / n, "turn": sum(r["turn"] for r in s) / n,
            "pos_share": sum(1 for x in xs if x > 0) / n, "k_mean": sum(r["k"] for r in s) / n,
            "corr_st": pearson(xs, [stw.get(r["t"], 0.0) for r in s])}


def quarters(rows: List[Dict]) -> List[float]:
    """Ana serinin haftalik net getirisinin ceyrek toplamlari (seri bir kez kurulur; on kayit tanimi)."""
    return [sum(r["net"] for r in rows if a <= r["t"] < b) for a, b in W.FOLDS]


def stage(data: Dict, weeks: Sequence[int], stw: Dict[int, float]) -> Dict:
    out = {"main": summarize(series(data, weeks, L_MAIN), stw),
           "fee2": summarize(series(data, weeks, L_MAIN, 2 * FEE + SLIP), stw),
           "other_L": {L: summarize(series(data, weeks, L), stw) for L in L_ALL if L != L_MAIN}}
    m = out["main"]
    out["gate"] = bool(m.get("ci") and m["ci"][0] > 0 and m.get("corr_st") is not None and m["corr_st"] < 0.5)
    return out


def lookahead_check(conn: sqlite3.Connection, weeks: Sequence[int], n_sym: int = 40) -> List[str]:
    """t ve sonrasi mumlar sert bozulunca olculer (mom, qv) degismemeli."""
    errs = []
    syms = [s for (s,) in conn.execute("SELECT symbol FROM symbols WHERE klass='COIN' ORDER BY symbol")
            if s not in EXCLUDE][:: max(1, 800 // n_sym)][:n_sym]
    for sym in syms:
        rows = conn.execute("SELECT open_time, open, close, quote_volume FROM klines WHERE symbol=? AND tf=? "
                            "AND open_time < ? ORDER BY open_time", (sym, TF, W.HOLDOUT_START)).fetchall()
        for t in weeks[::9]:
            a = features(_Rows(rows), t)
            if a is None:
                continue
            for m in (0.01, 100.0):
                bad = _Rows([r if r[0] < t else (r[0], r[1] * m, r[2] * m, (r[3] or 0) * m) for r in rows])
                if features(bad, t) != a:
                    errs.append(f"{sym} {t} x{m}")
    return errs


def run(conn: sqlite3.Connection, progress=lambda m: None) -> Dict:
    tw = mondays(W.TRAIN[0] + L_MAIN * DAY, W.TRAIN[1])
    vw = mondays(W.VALID[0], W.VALID[1])
    leak = lookahead_check(conn, tw)
    progress(f"bakis-ileri: {len(leak)} hata")
    data = build(conn, tw + vw, progress)
    stw = st_weekly(conn)
    s1 = stage(data, tw, stw)
    out = {"miss": data["miss"], "leak": leak[:10], "stage1": s1, "stage2": None,
           "weeks_train": len(tw), "weeks_valid": len(vw)}
    if leak:
        out["decision"] = ("REJECTED", "sizinti: " + "; ".join(leak[:3]))
    elif not s1["gate"]:
        m = s1["main"]
        out["decision"] = ("FAILED", f"asama 1: haftalik net GA {m.get('ci')} / korelasyon {m.get('corr_st')}; "
                                     "dogrulama acilmadi")
    else:
        s2 = stage(data, vw, stw)
        m = s2["main"]
        q = quarters(series(data, vw, L_MAIN))
        s2["quarters"] = q
        fails = []
        if not (m.get("ci") and m["ci"][0] > 0):
            fails.append(f"GA {m.get('ci')}")
        if not s2["fee2"].get("mean", 0) > 0:
            fails.append(f"komisyon x2 ort {s2['fee2'].get('mean')}")
        if sum(1 for x in q if x > 0) < 4:
            fails.append(f"ceyrek {sum(1 for x in q if x > 0)}/6")
        if not (m.get("corr_st") is not None and m["corr_st"] < 0.5):
            fails.append(f"korelasyon {m.get('corr_st')}")
        s2["fails"] = fails
        out["stage2"] = s2
        out["decision"] = ("FAILED", "asama 2: " + "; ".join(fails)) if fails else \
            ("PROMISING", "dogrulama kapisi gecildi; golge/paper yalniz kullanici karariyla")
    out["checks"] = checks(out)
    return out


def checks(out: Dict) -> Dict:
    from . import evaluate as E
    s1 = out["stage1"]["main"]
    miss = out["miss"]
    c = {"veri": E._c(True, f"funding kaydi olmayan {miss['funding']}, cikis verisi olmayan {miss['outcome']}, "
                            f"hafta icinde biten {miss['cut']} coin-hafta (disarida/son kapanis)"),
         "sizinti": E._c(not out["leak"], "bakis-ileri temiz" if not out["leak"] else f"{len(out['leak'])} hata")}
    s2 = out["stage2"]
    if s2 is None:
        c["rejim"] = E._c(None, "dogrulama acilmadi")
        c["maliyet"] = E._c(None, f"egitim komisyon x2 ort {out['stage1']['fee2'].get('mean')}")
        c["orneklem"] = E._c(s1.get("weeks", 0) >= 100, f"egitim {s1.get('weeks')} hafta")
        c["taban"] = E._c(False, f"egitim haftalik net GA {s1.get('ci')}, korelasyon {s1.get('corr_st')}")
        return c
    m = s2["main"]
    pos = sum(1 for x in s2["quarters"] if x > 0)
    c["rejim"] = E._c(pos >= 4, f"6 ceyrekten {pos} pozitif")
    c["maliyet"] = E._c(s2["fee2"].get("mean", 0) > 0, f"komisyon x2 ort {s2['fee2'].get('mean')}")
    c["orneklem"] = E._c(m.get("weeks", 0) >= 60, f"dogrulama {m.get('weeks')} hafta")
    c["taban"] = E._c(bool(m.get("ci") and m["ci"][0] > 0), f"haftalik net GA {m.get('ci')}")
    return c


def _p(x, k=2):
    return "—" if x is None else f"{100 * x:+.{k}f}%"


def _line(name: str, m: Dict) -> str:
    if not m.get("weeks"):
        return f"  {name}: hafta yok"
    ci = m["ci"] or (None, None)
    corr = "—" if m["corr_st"] is None else f"{m['corr_st']:+.2f}"
    return (f"  {name}: {m['weeks']} hafta · ort net {_p(m['mean'], 3)}/hafta GA [{_p(ci[0], 3)}, {_p(ci[1], 3)}] · "
            f"brut {_p(m['gross'], 3)} (long {_p(m['long'], 3)}, short {_p(m['short'], 3)}) · funding {_p(m['fund'], 3)} · "
            f"maliyet -{100 * m['cost']:.3f}% (devir {m['turn']:.2f}) · toplam {_p(m['total'], 1)} · en buyuk dusus "
            f"{100 * m['dd']:.1f}% · pozitif hafta %{100 * m['pos_share']:.0f} · bacak basi {m['k_mean']:.1f} coin · "
            f"ST korelasyonu {corr}")


def text(out: Dict) -> str:
    L = [f"E047 F3 kesitsel momentum · L={L_MAIN}g · >= 20M$ · ust/alt beste bir · birim: brut pozisyonun %'si/hafta · "
         f"sizinti {len(out['leak'])}"]
    s1 = out["stage1"]
    L.append("Asama 1 egitim:")
    L.append(_line(f"L={L_MAIN} (KAPI)", s1["main"]))
    L.append(_line("komisyon x2", s1["fee2"]))
    for k, m in s1["other_L"].items():
        L.append(_line(f"L={k} (betimleme)", m))
    s2 = out["stage2"]
    if s2 is None:
        L.append("Asama 2 dogrulama: ACILMADI")
    else:
        L.append("Asama 2 dogrulama:")
        L.append(_line(f"L={L_MAIN}", s2["main"]))
        L.append(_line("komisyon x2", s2["fee2"]))
        L.append("  ceyrekler: " + ", ".join(_p(x, 1) for x in s2["quarters"]))
    L.append(f"KARAR: {out['decision'][0]} — {out['decision'][1]}")
    return "\n".join(L)

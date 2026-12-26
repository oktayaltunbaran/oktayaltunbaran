"""E048 (docs/orion/KANAL_PROMPT.md): iki yonlu tetik, islem ureticileri. Tanim ON KAYITTA sabit.

K1 — ST iki yonlu: 2s Supertrend(10,3) donusu hangi yondeyse o yon, EMA200 suzgeci YOK. Stop mesafesi
bot/strategy.py _eval_supertrend formulu; giris/cikis orion.lab.labels._simulate (botun ST iz suren cikisi, l5).
Karar mum KAPANISINDA (i dahil veriler bilinir).

K2 — kanal kirilimi: H_i = max(high[i-84..i-1]), L_i = min(low[i-84..i-1]) i mumu acilmadan bilinir. Mum ICINDE
H asilirsa (high > H) long, L kirilirsa (low < L) short (stop-giris), ikisi birden -> islem yok. ATR, likidite ve ADX i-1 mumundan
(i mumu henuz kapanmadi). Ilk stop dolum -/+ 2xATR; iz suren cikis karsi 42 mumluk kanal (j dahil, sonraki mumdan).

Ortak: COIN evreni (listeden cikanlar dahil), o anki 30 gun ort. gunluk USDT hacmi >= min_qv (behavior.quote_vol_30d
tanimi), stop > MAX_SL_PCT -> islem yok, coin basina tek pozisyon, cikis mumunda yeni giris yok, A3 bozuk mum
penceresine (K1 50, K2 84 mum geri + islem suresi) degen islem disarida (pozisyonu yine de tutar), komisyon + kayma her bacak, gercek funding.
2026 (walkforward.HOLDOUT_START ve sonrasi) okunmaz."""

from __future__ import annotations

import bisect
import sqlite3
from collections import deque
from typing import Callable, Dict, List, Optional, Sequence

from bot import indicators as ta
from bot.risk import RiskReject, realized_pnl, size_position
from bot.strategy import Strategy

from .. import TF, TF_MS
from . import a3 as A3
from . import labels as L
from . import walkforward as W

KANAL_VERSION = "k1"
N_ENTRY = 84
N_EXIT = 42
ATR_N = 14
STOP_ATR = 2.0
QV_BARS = 360
ARMS = ("K1", "K2")


# ------------------------------------------------------------------ yardimcilar (nedensel)

def qv30(t: Sequence[int], qv: Sequence[Optional[float]], i: int) -> Optional[float]:
    """i. mum DAHIL son 360 mumun gunluk ort. USDT hacmi (orion/features/behavior.py quote_vol_30d ile ayni)."""
    k = QV_BARS
    if i < k - 1 or t[i] - t[i - k + 1] != (k - 1) * TF_MS:
        return None
    return sum((x or 0.0) for x in qv[i - k + 1:i + 1]) / 30


def roll_prev(vals: Sequence[float], n: int, fn) -> List[Optional[float]]:
    """out[i] = fn(vals[i-n .. i-1]) (i HARIC); i < n ise None. fn: max ya da min (tek yonlu kuyruk)."""
    out: List[Optional[float]] = [None] * len(vals)
    dq: deque = deque()
    better = (lambda a, b: a >= b) if fn is max else (lambda a, b: a <= b)
    for i in range(len(vals)):
        if i >= n:
            while dq and dq[0] < i - n:
                dq.popleft()
            out[i] = vals[dq[0]]
        while dq and better(vals[i], vals[dq[-1]]):
            dq.pop()
        dq.append(i)
    return out


def roll_incl(vals: Sequence[float], n: int, fn) -> List[Optional[float]]:
    """out[j] = fn(vals[j-n+1 .. j]) (j DAHIL); j < n-1 ise None."""
    prev = roll_prev(list(vals) + [vals[-1] if vals else 0.0], n, fn)
    return prev[1:] if vals else []


def _cfg():
    return L.schemes()[1]


def _size(cfg, side: str, entry: float, sl: float):
    return size_position(cfg, side, entry, sl, 0.0, 1.0, L._a2p, None, 5.0, cfg.paper_start_equity)


# ------------------------------------------------------------------ K1

def k1_symbol(rows: Sequence[tuple], cfg=None, min_qv: float = 20e6, lo: int = 0, hi: int = 1 << 62,
              counts: Optional[Dict[str, int]] = None) -> List[Dict]:
    """rows: klines satirlari (open_time, open, high, low, close, volume, quote_volume, ...), sirali.
    Donus: islemler (funding haric; trades() ekler)."""
    cfg = cfg or _cfg()
    cnt = counts if counts is not None else {}
    strat = Strategy(cfg)
    candles = [[r[0], r[1], r[2], r[3], r[4], r[5]] for r in rows]
    if len(candles) < strat.min_bars + 2:
        return []
    ind = strat.compute(candles)
    t = ind["ts"]
    qv = [r[6] for r in rows]
    out: List[Dict] = []
    free_from = 0                                   # bu indeksten itibaren yeni sinyal alinabilir
    for i in range(max(strat.min_bars - 1, 1), len(candles) - 1):
        if i < free_from:
            continue
        dr, pdr, stl = ind["std"][i], ind["std"][i - 1], ind["stl"][i]
        if dr is None or pdr is None or stl is None or dr == pdr:
            continue
        vals = (ind["ef"][i], ind["em"][i], ind["es"][i], ind["rsi"][i], ind["atr"][i], ind["adx"][i])
        if any(v is None for v in vals):
            continue
        if not (lo <= t[i] < hi):
            continue
        q = qv30(t, qv, i)
        if q is None or q < min_qv:
            cnt["likidite"] = cnt.get("likidite", 0) + 1
            continue
        side = "long" if dr == 1 else "short"
        close, ai, esi = ind["c"][i], float(ind["atr"][i]), float(ind["es"][i])
        sl = strat.st_stop(stl, ai, side)
        sl_dist = max(abs(close - sl), 0.5 * ai, close * cfg.min_sl_pct / 100)
        if sl_dist / close * 100 > cfg.max_sl_pct:
            cnt["genis_stop"] = cnt.get("genis_stop", 0) + 1
            continue
        res = L._simulate(cfg, strat, ind, candles, i, side, sl_dist)
        if res is None:
            cnt["risk_red"] = cnt.get("risk_red", 0) + 1
            continue
        ets, entry, xts, xp, why, pnl, qty = res
        counter = (close < esi) if side == "long" else (close > esi)
        out.append({"symbol": None, "bar_ts": t[i], "side": side, "entry_ts": ets, "entry": entry, "sl_dist": sl_dist,
                    "exit_ts": xts, "exit": xp, "reason": why, "pnl": pnl, "qty": qty, "counter_ema": counter,
                    "adx": float(ind["adx"][i]), "qv": q})
        if xts is None:
            break                                   # veri bitti: pozisyon acik kalir
        free_from = bisect.bisect_left(t, xts - TF_MS) + 1   # cikis mumu j -> yeni sinyal mumu > j
    return out


# ------------------------------------------------------------------ K2

def k2_levels(rows: Sequence[tuple]) -> Dict[str, list]:
    h = [float(r[2]) for r in rows]
    lw = [float(r[3]) for r in rows]
    c = [float(r[4]) for r in rows]
    return {"H": roll_prev(h, N_ENTRY, max), "L": roll_prev(lw, N_ENTRY, min),
            "xlo": roll_incl(lw, N_EXIT, min), "xhi": roll_incl(h, N_EXIT, max),
            "atr": ta.atr(h, lw, c, ATR_N), "adx": ta.adx(h, lw, c, ATR_N)}


def k2_symbol(rows: Sequence[tuple], cfg=None, min_qv: float = 20e6, lo: int = 0, hi: int = 1 << 62,
              counts: Optional[Dict[str, int]] = None, lv: Optional[Dict[str, list]] = None) -> List[Dict]:
    cfg = cfg or _cfg()
    cnt = counts if counts is not None else {}
    lv = lv or k2_levels(rows)
    slip, fr = cfg.slippage_pct / 100, cfg.fee_rate
    t = [r[0] for r in rows]
    qv = [r[6] for r in rows]
    out: List[Dict] = []
    i, n = N_ENTRY, len(rows)
    while i < n:
        H, Lo, a = lv["H"][i], lv["L"][i], lv["atr"][i - 1]
        if H is None or Lo is None or a is None or not (lo <= t[i] < hi):
            i += 1
            continue
        o, h, lw = rows[i][1], rows[i][2], rows[i][3]
        up, dn = h > H, lw < Lo                     # "asilirsa": esit tepe kirilim degil
        if not up and not dn:
            i += 1
            continue
        if up and dn:
            cnt["iki_yon"] = cnt.get("iki_yon", 0) + 1
            i += 1
            continue
        q = qv30(t, qv, i - 1)
        if q is None or q < min_qv:
            cnt["likidite"] = cnt.get("likidite", 0) + 1
            i += 1
            continue
        side = "long" if up else "short"
        d = 1 if up else -1
        fill = (max(o, H) if up else min(o, Lo)) * (1 + d * slip)
        sl_dist = STOP_ATR * a
        if sl_dist / fill * 100 > cfg.max_sl_pct:
            cnt["genis_stop"] = cnt.get("genis_stop", 0) + 1
            i += 1
            continue
        stop0 = fill - d * sl_dist
        try:
            plan = _size(cfg, side, fill, stop0)
        except RiskReject:
            cnt["risk_red"] = cnt.get("risk_red", 0) + 1
            i += 1
            continue
        qty = plan.base_qty
        xp = why = None
        j_exit = None
        # giris mumu: kotumser (giristen sonra mumun diger ucu stopa degdiyse stop)
        if (lw <= stop0) if d == 1 else (h >= stop0):
            xp, why, j_exit = stop0 * (1 - d * slip), "SL", i
        else:
            stop = stop0
            ch = lv["xlo"][i] if d == 1 else lv["xhi"][i]
            if ch is not None and d * (ch - stop) > 0:
                stop = ch
            for j in range(i + 1, n):
                oj, hj, lj = rows[j][1], rows[j][2], rows[j][3]
                if (lj <= stop) if d == 1 else (hj >= stop):
                    px = min(oj, stop) if d == 1 else max(oj, stop)      # bosluklu acilis: acilistan dolar
                    xp, why, j_exit = px * (1 - d * slip), ("SL" if stop == stop0 else "KANAL"), j
                    break
                ch = lv["xlo"][j] if d == 1 else lv["xhi"][j]
                if ch is not None and d * (ch - stop) > 0:
                    stop = ch                                             # yalniz lehte, sonraki mumdan
        pnl = realized_pnl(side, fill, xp, qty, fr)[0] if xp is not None else None
        out.append({"symbol": None, "bar_ts": t[i], "side": side, "entry_ts": t[i], "entry": fill, "sl_dist": sl_dist,
                    "exit_ts": (t[j_exit] + TF_MS) if j_exit is not None else None, "exit": xp, "reason": why,
                    "pnl": pnl, "qty": qty, "counter_ema": None, "adx": lv["adx"][i - 1], "qv": q})
        if j_exit is None:
            break
        i = j_exit + 1                                                    # cikis mumunda yeni giris yok
    return out


# ------------------------------------------------------------------ toplu uretici

def trades(conn: sqlite3.Connection, arm: str, min_qv: float = 20e6, lo: int = 0, hi: int = W.HOLDOUT_START,
           progress: Callable[[str], None] = lambda m: None, counts: Optional[Dict[str, int]] = None) -> List[Dict]:
    """Kolun tum islemleri (sinyal mumu lo <= t < hi). funding None -> r None (cagiran disarida birakir, sayar).
    counts: dislanma sayilari (likidite, genis_stop, iki_yon, risk_red, a3, acik, funding_yok)."""
    if arm not in ARMS:
        raise ValueError(f"kol {ARMS}")
    hi = min(hi, W.HOLDOUT_START)
    cfg = _cfg()
    cnt = counts if counts is not None else {}
    bad = A3.bad_bars(conn)
    look = A3.LOOKBACK_BARS if arm == "K1" else max(A3.LOOKBACK_BARS, N_ENTRY)   # K2 seviyesi 84 mumdan
    syms = [s for (s,) in conn.execute("SELECT symbol FROM symbols WHERE klass='COIN' ORDER BY symbol")]
    out: List[Dict] = []
    for n, sym in enumerate(syms):
        if n % 100 == 0:
            progress(f"{arm} {n}/{len(syms)} {sym}")
        rows = conn.execute("SELECT open_time, open, high, low, close, volume, quote_volume FROM klines WHERE symbol=? "
                            "AND tf=? AND open_time < ? ORDER BY open_time", (sym, TF, W.HOLDOUT_START)).fetchall()
        if len(rows) < N_ENTRY + 2:
            continue
        gen = k1_symbol if arm == "K1" else k2_symbol
        ts = gen(rows, cfg, min_qv, lo, hi, cnt)
        if not ts:
            continue
        funding = conn.execute("SELECT ts, rate FROM funding WHERE symbol=? ORDER BY ts", (sym,)).fetchall()
        fts = [f[0] for f in funding]
        open_at = {r[0]: r[1] for r in rows}
        for tr in ts:
            tr["symbol"] = sym
            if tr["exit_ts"] is None:
                cnt["acik"] = cnt.get("acik", 0) + 1
                continue
            if A3.touches(bad, sym, tr["bar_ts"] - look * TF_MS, tr["exit_ts"]):
                cnt["a3"] = cnt.get("a3", 0) + 1
                continue
            f = L.funding_pnl(tr["side"], tr["qty"], tr["entry_ts"], tr["exit_ts"], funding, fts, open_at)
            tr["funding"] = f
            if f is None:
                cnt["funding_yok"] = cnt.get("funding_yok", 0) + 1
            tr["r"] = (tr["pnl"] + f) / cfg.sl_loss_usdt if f is not None else None
            tr["arm"] = arm
            out.append(tr)
    out.sort(key=lambda r: (r["bar_ts"], r["symbol"]))
    return out


# ------------------------------------------------------------------ bakis-ileri

def _corrupt(rows: Sequence[tuple], k: int, m: float) -> List[tuple]:
    """k ve sonrasi mumlarin fiyat/hacmini m ile carp (zaman ayni)."""
    return [r if idx < k else (r[0], r[1] * m, r[2] * m, r[3] * m, r[4] * m, r[5] * m, (r[6] or 0) * m)
            for idx, r in enumerate(rows)]


def _k2_decision(rows: Sequence[tuple], i: int, lv: Dict[str, list]):
    t = [r[0] for r in rows]
    return (lv["H"][i], lv["L"][i], lv["atr"][i - 1], lv["adx"][i - 1], qv30(t, [r[6] for r in rows], i - 1))


def _k1_decision(rows: Sequence[tuple], i: int, cfg=None):
    cfg = cfg or _cfg()
    strat = Strategy(cfg)
    candles = [[r[0], r[1], r[2], r[3], r[4], r[5]] for r in rows]
    ind = strat.compute(candles)
    dr, pdr, stl, ai, esi = ind["std"][i], ind["std"][i - 1], ind["stl"][i], ind["atr"][i], ind["es"][i]
    if None in (dr, pdr, stl, ai):
        return (dr, pdr, None, None)
    side = "long" if dr == 1 else "short"
    close = ind["c"][i]
    sl = strat.st_stop(stl, ai, side)
    return (dr, pdr, max(abs(close - sl), 0.5 * ai, close * cfg.min_sl_pct / 100), esi,
            qv30(ind["ts"], [r[6] for r in rows], i))


def lookahead_check(rows: Sequence[tuple], i: int, cfg=None, k2_fn=None) -> List[str]:
    """K2: i mumu ve sonrasi bozulunca seviye/ATR/ADX/likidite ayni kalmali (karar mum ICINDE).
    K1: i+1 ve sonrasi bozulunca donus/stop mesafesi/EMA/likidite ayni kalmali (karar KAPANISTA).
    k2_fn: test icin seviye fonksiyonu (varsayilan k2_levels)."""
    k2_fn = k2_fn or k2_levels
    errs = []
    a2 = _k2_decision(rows, i, k2_fn(rows))
    a1 = _k1_decision(rows, i, cfg) if i + 1 < len(rows) else None
    for m in (0.01, 100.0):
        b = _corrupt(rows, i, m)
        if _k2_decision(b, i, k2_fn(b)) != a2:
            errs.append(f"K2 i={i} x{m}")
        if a1 is not None and _k1_decision(_corrupt(rows, i + 1, m), i, cfg) != a1:
            errs.append(f"K1 i={i} x{m}")
    return errs

"""S2 (docs/orion/SAHTE_PROMPT.md): 1 dk teyit aninda bilinen sahte kirilim olculeri x1..x9 (surum b1).

Tanim (on kayit E046, sonuca bakilmadan sabit):
k = ilk 1 dk mumun tetigin otesinde KAPANDIGI dakika (0 tabanli), s = +1 long / -1 short,
ATR/ADX = sinyal mumundan ONCEKI 2s mumun ATR(14)/ADX(14) degeri, T = tetik.
 x1 brk_gecen = (k+1)/120
 x2 brk_asim  = s*(kapanis_k - T)/ATR
 x3 brk_mum   = s*(kapanis_k - 2s acilis)/ATR
 x4 brk_hacim = ln((hacim_k + eps)/(onceki 2s hacim/120 + eps))
 x5 brk_tempo = ln((sum hacim_0..k + eps)/(onceki 30 2s mumun ort. hacmi*(k+1)/120 + eps))
 x6 brk_alici = yonlu taker payi sum0..k - 0,5 (long: taker alis/hacim; short: 1 - bu); hacim 0 ise 0
 x7 brk_stop  = |T - stop|/T*100
 x8 brk_adx   = ADX(14)
 x9 brk_btc   = s*(BTC kapanis_k / BTC 2s acilis - 1)*100 (coin BTC ise 0; veri yoksa 0 + btc_missing)
Bakis-ileri yok: yalniz bars1m[0..k], 2s mumun ACILISI ve i-1 ve oncesi 2s mumlar (`lookahead_check`).
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence

from bot.indicators import adx, atr

BREAKOUT_VERSION = "b1"
NAMES = ("brk_gecen", "brk_asim", "brk_mum", "brk_hacim", "brk_tempo", "brk_alici", "brk_stop", "brk_adx", "brk_btc")
EPS = 1e-9
BAR_MIN = 120
BAR_MS = 7_200_000
N_ATR = N_ADX = 14
N_VOL = 30


class Context:
    """2s seri icin ATR/ADX bir kez; at(i) yalniz i-1 ve oncesi + i mumunun ACILISI."""

    def __init__(self, rows2h: Sequence[tuple]):
        self.rows = rows2h
        hs = [r[2] for r in rows2h]
        ls = [r[3] for r in rows2h]
        cs = [r[4] for r in rows2h]
        self.atr = atr(hs, ls, cs, N_ATR)
        self.adx = adx(hs, ls, cs, N_ADX)

    def at(self, i: int) -> Optional[Dict[str, float]]:
        if i < N_VOL or i >= len(self.rows):
            return None
        a, d = self.atr[i - 1], self.adx[i - 1]
        if a is None or d is None or a <= 0:
            return None
        vols = [self.rows[j][5] for j in range(i - N_VOL, i)]
        return {"atr": a, "adx": d, "prev_vol": self.rows[i - 1][5], "mean_vol30": sum(vols) / N_VOL,
                "open": self.rows[i][1]}


def _btc(side_s: int, bars1m: Sequence[tuple], k: int, btc_bars: Optional[Sequence[tuple]]) -> Optional[float]:
    if not btc_bars:
        return None
    t_k = bars1m[k][0]
    t0 = t_k - t_k % BAR_MS
    by_t = {b[0]: b for b in btc_bars}
    b0, bk = by_t.get(t0), by_t.get(t_k)
    if b0 is None or bk is None or not b0[1]:
        return None
    return side_s * (bk[4] / b0[1] - 1) * 100


def features(ctx_i: Dict[str, float], side: str, T: float, stop: float, bars1m: Sequence[tuple], k: int,
             btc_bars: Optional[Sequence[tuple]] = None, is_btc: bool = False) -> Dict[str, object]:
    s = 1 if side == "long" else -1
    seen = bars1m[:k + 1]
    ck = seen[-1][4]
    a = ctx_i["atr"]
    vol_k = seen[-1][5] or 0.0
    vsum = sum((b[5] or 0.0) for b in seen)
    tsum = sum((b[6] or 0.0) for b in seen)
    if vsum > 0:
        share = tsum / vsum
        alici = (share if s == 1 else 1 - share) - 0.5
    else:
        alici = 0.0
    if is_btc:
        btc, missing = 0.0, False
    else:
        b = _btc(s, bars1m, k, btc_bars)
        btc, missing = (0.0, True) if b is None else (b, False)
    out: Dict[str, object] = {
        "brk_gecen": (k + 1) / BAR_MIN,
        "brk_asim": s * (ck - T) / a,
        "brk_mum": s * (ck - ctx_i["open"]) / a,
        "brk_hacim": math.log((vol_k + EPS) / ((ctx_i["prev_vol"] or 0.0) / BAR_MIN + EPS)),
        "brk_tempo": math.log((vsum + EPS) / ((ctx_i["mean_vol30"] or 0.0) * (k + 1) / BAR_MIN + EPS)),
        "brk_alici": alici,
        "brk_stop": abs(T - stop) / T * 100,
        "brk_adx": ctx_i["adx"],
        "brk_btc": btc,
        "btc_missing": missing,
    }
    return out


def _scale_row(r: tuple, f: float, keep_open: bool) -> tuple:
    head = (r[0], r[1] if keep_open else r[1] * f)
    return head + tuple(x * f for x in r[2:])


def lookahead_check(rows2h: Sequence[tuple], i: int, side: str, T: float, stop: float, bars1m: Sequence[tuple],
                    k: int, btc_bars: Optional[Sequence[tuple]] = None, is_btc: bool = False) -> List[str]:
    """k'dan sonraki 1 dk mumlari, i mumunun high/low/close/hacmini ve i'den sonraki 2s mumlari sert boz
    (x0,01 ve x100); olculer degismemeli."""
    base_ctx = Context(rows2h).at(i)
    if base_ctx is None:
        return []
    base = features(base_ctx, side, T, stop, bars1m, k, btc_bars, is_btc)
    t_k = bars1m[k][0]
    errs: List[str] = []
    for f in (0.01, 100.0):
        r2 = [r if j < i else _scale_row(r, f, keep_open=(j == i)) for j, r in enumerate(rows2h)]
        b1 = [b if j <= k else _scale_row(b, f, False) for j, b in enumerate(bars1m)]
        bb = None if btc_bars is None else [b if b[0] <= t_k else _scale_row(b, f, False) for b in btc_bars]
        ctx = Context(r2).at(i)
        if ctx is None:
            errs.append(f"baglam kayboldu x{f:g}")
            continue
        alt = features(ctx, side, T, stop, b1, k, bb, is_btc)
        bad = [n for n in NAMES + ("btc_missing",) if alt[n] != base[n]]
        if bad:
            errs.append(f"x{f:g}: " + ",".join(bad))
    return errs

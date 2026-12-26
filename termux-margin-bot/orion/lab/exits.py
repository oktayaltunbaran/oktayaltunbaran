"""R3: cikis aileleri. Yol etiketleri (l4) uzerinde, bot/backtest.py kurallariyla:

* Stop fitilde ve kaymayla; hedef limit fiyatinda (kaymasiz); ayni mumda ikisi de degerse STOP (kotumser).
* Kapanis olaylari (Supertrend donusu, zaman) mumun sonunda; stop tasimalari bir SONRAKI mumdan gecerli.
* Boyut: botun risk modu (size_position, risk = SL_LOSS_USDT, stop = stratejinin stopu).

Aileler (ROADMAP §20, E017-E021) ve taban:
  st        botun mevcut Supertrend cikisi (taban B1; l3 etiketiyle birebir ayni olmali)
  fixed     sabit hedef k R
  partial   yarisi k R'de, kalani Supertrend kurallariyla
  atr       en yuksek (short: en dusuk) - k x ATR iz suren stop, donus cikisi yok
  be        Supertrend + kapanista MFE >= t R olunca stop giris + 2 x komisyon
  time      Supertrend + N. mum kapanisinda cikis

Donus: bacak listesi [(j, fiyat, miktar, neden)] ya da None (yol veri bitimiyle kesildi, islem acik).
"""

from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple

from bot.risk import RiskReject, realized_pnl, size_position

from . import labels as L

FAMILIES = {
    "E017": ("fixed", (1.5, 2.0, 3.0)),
    "E018": ("partial", (1.0, 1.5, 2.0)),
    "E019": ("atr", (2.0, 3.0, 4.0)),
    "E020": ("be", (0.5, 1.0, 1.5)),
    "E021": ("time", (48, 120, 240)),
}
Leg = Tuple[int, float, float, str]


def qty_for(cfg, side: str, entry: float, sl_dist: float, free: float) -> float:
    d = 1 if side == "long" else -1
    return size_position(cfg, side, entry, entry - d * sl_dist, 0.0, 1.0, L._a2p, None, 5.0, free).base_qty


def run_exit(kind: str, param, path: Sequence[tuple], entry: float, side: str, sl_dist: float, qty: float,
             cfg, complete: bool) -> Optional[List[Leg]]:
    d = 1 if side == "long" else -1
    slip = cfg.slippage_pct / 100
    sl = initial = entry - d * sl_dist
    legs: List[Leg] = []
    left = qty
    tp = entry + d * param * sl_dist if kind in ("fixed", "partial") else None
    tp_done = False
    extreme = entry
    armed = False
    be_px = entry * (1 + d * 2 * cfg.fee_rate)

    for j, (hi, lo, cl, stop, atr) in enumerate(path):
        # 1) borsadaki stop (fitil, kayma) -- once, kotumser
        if (lo <= sl) if d == 1 else (hi >= sl):
            why = "SL" if sl == initial else ("BE" if armed and sl == be_px else "IZ-STOP")
            legs.append((j, sl * (1 - d * slip), left, why))
            return legs
        # 2) limit hedef
        if tp is not None and not tp_done and ((hi >= tp) if d == 1 else (lo <= tp)):
            if kind == "fixed":
                legs.append((j, tp, left, "TP"))
                return legs
            half = L._a2p(qty / 2)
            if 0 < half < left:
                legs.append((j, tp, half, "TP1"))
                left -= half
            tp_done = True
        # 3) kapanis olaylari
        if kind in ("st", "partial", "be", "time") and math.isnan(stop):
            legs.append((j, cl * (1 - d * slip), left, "ST-DONUS"))
            return legs
        if kind == "time" and j == int(param) - 1:
            legs.append((j, cl * (1 - d * slip), left, "ZAMAN"))
            return legs
        # 4) stop tasima (sonraki mumdan gecerli, yalnizca lehte)
        cand = []
        if kind in ("st", "partial", "be", "time") and math.isfinite(stop):
            cand.append(stop)
        if kind == "atr":
            extreme = max(extreme, hi) if d == 1 else min(extreme, lo)
            if atr is not None and math.isfinite(atr):
                cand.append(extreme - d * param * atr)
        if kind == "be" and not armed:
            fav = d * ((hi if d == 1 else lo) - entry) / sl_dist
            if fav >= param:
                armed = True
                cand.append(be_px)
        for c in cand:
            if d * (c - sl) > 0:
                sl = c
    if not complete:
        return None
    hi, lo, cl, _s, _a = path[-1]
    legs.append((len(path) - 1, cl, left, "UFUK"))
    return legs


def settle(legs: Sequence[Leg], side: str, entry: float, cfg) -> Tuple[float, float]:
    """(net K/Z, komisyon) bacaklar toplami."""
    pnl = fees = 0.0
    for _j, px, q, _why in legs:
        p, f = realized_pnl(side, entry, px, q, cfg.fee_rate)
        pnl += p
        fees += f
    return pnl, fees


def configs() -> List[Tuple[str, str, object]]:
    """(deney, tur, parametre): 15 yapilandirma (PBO icin)."""
    return [(eid, kind, p) for eid, (kind, ps) in FAMILIES.items() for p in ps]


def try_qty(cfg, side, entry, sl_dist, free) -> Optional[float]:
    try:
        return qty_for(cfg, side, entry, sl_dist, free)
    except RiskReject:
        return None

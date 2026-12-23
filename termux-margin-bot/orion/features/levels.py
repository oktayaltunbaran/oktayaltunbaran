"""D1: destek / direnc ve kirilima yakinlik olculeri (docs/orion/SR_PROMPT.md). Surum `s1`.

Kullanici gozlemi (23.12.2026): "gercek traderlar Supertrend girisini kirilima yakin, destek/dirence yakin
bolgelerden yapiyor". Bu klasik teknik analiz fikridir; yenilik iddiasi YOK. Burada yalnizca olculur.

Tanimlar (sinyal mumu i'nin KAPANISINDA bilinen veriden; i'den sonraki hicbir mum kullanilmaz):
* ATR: Wilder ATR(10) (Supertrend 10/3 ile ayni uzunluk), i'de.
* Donus noktasi (pivot) tepe j: high[j] onceki K mumun hepsinden buyuk ve sonraki K mumun hepsinden buyuk
  ya da esit (K = 3). Ancak j + K mumu kapaninca BILINIR; bu yuzden i'de yalniz j <= i - K kullanilir.
  Dip simetrik. Pencere: son LOOKBACK = 120 mum (10 gun).
* ext   (kirilimdan uzaklik): long  (kapanis - onceki 20 mumun en yuksegi) / ATR;
                               short (onceki 20 mumun en dusugu - kapanis) / ATR.
        Kucuk = kirilima yakin giris; buyuk = fiyat kirilimdan uzaklasmis (gec giris).
* room  (ondeki engele mesafe): long  kapanisin USTUNDEKI en yakin pivot tepe; short ALTINDAKI en yakin pivot dip.
        (engel - kapanis) / ATR mutlak. Pencerede engel yoksa ROOM_CAP (acik alan).
* sup   (arkadaki destege mesafe): long kapanisin ALTINDAKI en yakin pivot dip; short USTUNDEKI en yakin pivot tepe.
        Yoksa ROOM_CAP. Kucuk = destege yakin giris.
Degerler ROOM_CAP'te kesilir (asiri uclar esik hesabini bozmasin).
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from bot.indicators import atr

LEVELS_VERSION = "s1"
K = 3
LOOKBACK = 120
DONCH = 20
ATR_N = 10
ROOM_CAP = 10.0
NAMES = ("ext_atr", "room_atr", "sup_atr")


def _cap(x: float) -> float:
    return max(-ROOM_CAP, min(ROOM_CAP, x))


def pivots(highs: Sequence[float], lows: Sequence[float], i: int) -> tuple:
    """i'de BILINEN pivot tepeler ve dipler (j <= i - K, pencere LOOKBACK)."""
    ph, pl = [], []
    lo_j = max(K, i - LOOKBACK)
    for j in range(lo_j, i - K + 1):
        h, lw = highs[j], lows[j]
        if all(h > highs[j - m] for m in range(1, K + 1)) and all(h >= highs[j + m] for m in range(1, K + 1)):
            ph.append(h)
        if all(lw < lows[j - m] for m in range(1, K + 1)) and all(lw <= lows[j + m] for m in range(1, K + 1)):
            pl.append(lw)
    return ph, pl


def at(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], i: int, side: str,
       atr_series: Optional[Sequence[Optional[float]]] = None) -> Optional[Dict[str, float]]:
    """Sinyal mumu i icin olculer; yeterli gecmis yoksa None (uydurulmaz)."""
    if i < max(DONCH, LOOKBACK // 4) or i >= len(closes):
        return None
    a = (atr_series if atr_series is not None else atr(highs[: i + 1], lows[: i + 1], closes[: i + 1], ATR_N))[i]
    if a is None or a <= 0:
        return None
    c = closes[i]
    ph, pl = pivots(highs, lows, i)
    if side == "long":
        ext = (c - max(highs[i - DONCH:i])) / a
        above = [p for p in ph if p > c]
        below = [p for p in pl if p < c]
        room = (min(above) - c) / a if above else ROOM_CAP
        sup = (c - max(below)) / a if below else ROOM_CAP
    else:
        ext = (min(lows[i - DONCH:i]) - c) / a
        below = [p for p in pl if p < c]
        above = [p for p in ph if p > c]
        room = (c - max(below)) / a if below else ROOM_CAP
        sup = (min(above) - c) / a if above else ROOM_CAP
    return {"ext_atr": _cap(ext), "room_atr": _cap(room), "sup_atr": _cap(sup)}


def for_signals(rows: Sequence[tuple], signals: Sequence[tuple]) -> Dict[tuple, Optional[Dict[str, float]]]:
    """rows: klines (open_time, open, high, low, close, ...); signals: (bar_ts, side). -> {(bar_ts, side): olcu}."""
    highs = [float(r[2]) for r in rows]
    lows = [float(r[3]) for r in rows]
    closes = [float(r[4]) for r in rows]
    a = atr(highs, lows, closes, ATR_N)
    idx = {int(r[0]): k for k, r in enumerate(rows)}
    out: Dict[tuple, Optional[Dict[str, float]]] = {}
    for bt, side in signals:
        i = idx.get(int(bt))
        out[(bt, side)] = None if i is None else at(highs, lows, closes, i, side, a)
    return out


def lookahead_check(rows: Sequence[tuple], cut_points=(0.3, 0.6, 0.9)) -> List[str]:
    """Her kesim noktasinda: tam seriyle hesaplanan olcu == yalniz o muma kadar olan seriyle hesaplanan olcu."""
    errs: List[str] = []
    highs = [float(r[2]) for r in rows]
    lows = [float(r[3]) for r in rows]
    closes = [float(r[4]) for r in rows]
    full_atr = atr(highs, lows, closes, ATR_N)
    for cp in cut_points:
        i = int(len(rows) * cp)
        for side in ("long", "short"):
            full = at(highs, lows, closes, i, side, full_atr)
            cut = at(highs[: i + 1], lows[: i + 1], closes[: i + 1], i, side)
            if full != cut:
                errs.append(f"mum {i} {side}: tam {full} != kesik {cut}")
    return errs


def tercile_cuts(values: Sequence[Optional[float]]) -> Optional[tuple]:
    xs = sorted(v for v in values if v is not None)
    if len(xs) < 30:
        return None
    return xs[len(xs) // 3], xs[(2 * len(xs)) // 3]


def describe(values: Sequence[Optional[float]]) -> Dict[str, Optional[float]]:
    xs = sorted(v for v in values if v is not None)
    if not xs:
        return {"n": 0, "p10": None, "p33": None, "p50": None, "p67": None, "p90": None, "capped": 0}
    q = lambda p: xs[min(len(xs) - 1, int(p * len(xs)))]  # noqa: E731
    return {"n": len(xs), "p10": q(0.10), "p33": q(1 / 3), "p50": q(0.5), "p67": q(2 / 3), "p90": q(0.9),
            "capped": sum(1 for x in xs if abs(x) >= ROOM_CAP)}


def obstacle(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], i: int, side: str,
             atr_series: Optional[Sequence[Optional[float]]] = None) -> Optional[Dict[str, Optional[float]]]:
    """D3: sinyal mumu i'de bilinen ondeki ilk engelin FIYATI (long: ustteki en yakin pivot tepe; short:
    alttaki en yakin pivot dip) ve ATR. Pencerede engel yoksa price None. Gecmis yetmezse None."""
    if i < max(DONCH, LOOKBACK // 4) or i >= len(closes):
        return None
    a = (atr_series if atr_series is not None else atr(highs[: i + 1], lows[: i + 1], closes[: i + 1], ATR_N))[i]
    if a is None or a <= 0:
        return None
    c = closes[i]
    ph, pl = pivots(highs, lows, i)
    if side == "long":
        cand = [p for p in ph if p > c]
        price = min(cand) if cand else None
    else:
        cand = [p for p in pl if p < c]
        price = max(cand) if cand else None
    return {"price": price, "atr": a}


def obstacles_for(rows: Sequence[tuple], signals: Sequence[tuple]) -> Dict[tuple, Optional[Dict]]:
    highs = [float(r[2]) for r in rows]
    lows = [float(r[3]) for r in rows]
    closes = [float(r[4]) for r in rows]
    a = atr(highs, lows, closes, ATR_N)
    idx = {int(r[0]): k for k, r in enumerate(rows)}
    return {(bt, side): (None if idx.get(int(bt)) is None else obstacle(highs, lows, closes, idx[int(bt)], side, a))
            for bt, side in signals}

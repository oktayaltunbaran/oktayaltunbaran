"""Faz 3: piyasa davranisi olculeri (2 saatlik mum, coin basina).

KURAL: i. mumun degeri yalnizca i. mumun KAPANISINDA bilinen veriden hesaplanir (bakis-ileri yok).
`lookahead_check` bunu gercek veride dogrular: i'den sonraki her seyi bozar, degerin degismedigini kontrol eder.

Olcu (birim) — ilgili deney:
  taker_share        sinyal mumunda agresif alim payi (0..1)                 E001
  rel_volume         hacim / onceki 50 mumun medyani                         E002
  quote_vol_30d      son 30 gunun gunluk ortalama USDT hacmi (o an icin)    likidite filtresi (zamaninda)
  st_dir             coinin Supertrend(10,3) yonu (+1 / -1)                  taban
  ema200_slope       EMA200'un son 12 mumdaki yuzde degisimi                 E004 / E005
  btc_st_dir         ayni mumda BTC Supertrend yonu                          E004
  btc_ema200_slope   ayni mumda BTC EMA200 egimi (%)                         E004
  efficiency         Kaufman verimlilik orani (20 mum, 0..1; 1 = dumduz trend) E005
  adx                ADX(14)                                                 E005
  rv_pct             gerceklesen oynaklik (20 mum) yuzdeligi, onceki 540 mum E005 / E006
  bbw_pct            Bollinger genisligi (20, 2) yuzdeligi, onceki 540 mum   E006 (dusuk = sikisma)
  funding            mum kapanisinda bilinen SON funding orani (%)           E003
  funding_pct        bu funding'in onceki 90 gundeki yuzdeligi               E003
  oi_chg_24h         OI'nin 24 saatlik % degisimi (metrics varsa)            E003

Gecersiz veri (or. taker > hacim, sifir hacim) olcuyu None yapar; doldurulmaz.
"""

from __future__ import annotations

import bisect
import math
import statistics
from typing import Dict, List, Optional, Sequence, Tuple

from bot import indicators as ind

from .. import TF_MS

FEATURE_VERSION = "f1"
NAMES = ("taker_share", "rel_volume", "quote_vol_30d", "st_dir", "ema200_slope", "btc_st_dir",
         "btc_ema200_slope", "efficiency", "adx", "rv_pct", "bbw_pct", "funding", "funding_pct", "oi_chg_24h")
REL_VOL_N = 50
PCT_WINDOW = 540            # 45 gun
FUNDING_WINDOW_MS = 90 * 86_400_000
BARS_PER_DAY = 86_400_000 // TF_MS

# kline satiri: (open_time, open, high, low, close, volume, quote_volume, trades, taker_buy_volume, taker_buy_quote)


def _pct_rank_prior(values: Sequence[Optional[float]], window: int) -> List[Optional[float]]:
    """x_i'nin ONCEKI `window` gecerli degerler icindeki yuzdeligi (0..100). x_i kendisi dahil degil."""
    out: List[Optional[float]] = [None] * len(values)
    win: List[float] = []
    order: List[float] = []
    for i, x in enumerate(values):
        if x is not None and len(win) >= window // 2:
            out[i] = round(100.0 * bisect.bisect_left(win, x) / len(win), 2)
        if x is not None:
            bisect.insort(win, x)
            order.append(x)
            if len(order) > window:
                old = order.pop(0)
                del win[bisect.bisect_left(win, old)]
    return out


def _ema_slope(closes: Sequence[float], n: int = 200, lag: int = 12) -> List[Optional[float]]:
    e = ind.ema(closes, n)
    return [(e[i] / e[i - lag] - 1) * 100 if i >= lag and e[i] and e[i - lag] else None for i in range(len(e))]


def _st_dir(rows) -> List[Optional[int]]:
    return ind.supertrend([r[2] for r in rows], [r[3] for r in rows], [r[4] for r in rows], 10, 3.0)[1]


def _pstdev(w: Sequence[float]) -> float:
    """statistics.pstdev ile ayni (iki gecisli, float). stdlib surumu Fraction ile tam hesap yapar ve
    etiketleme suresinin ~%80'ini aliyordu; fark ~1e-16 (gercek veride sira olculeri birebir ayni)."""
    m = sum(w) / len(w)
    return math.sqrt(sum((x - m) ** 2 for x in w) / len(w))


def btc_maps(btc_rows: Sequence[tuple]) -> Tuple[Dict[int, Optional[int]], Dict[int, Optional[float]]]:
    """BTC Supertrend yonu ve EMA200 egimi, mum acilis zamanina gore. Tum coinler icin BIR KEZ hesaplanir."""
    bd, bs = _st_dir(btc_rows), _ema_slope([r[4] for r in btc_rows])
    return {r[0]: bd[j] for j, r in enumerate(btc_rows)}, {r[0]: bs[j] for j, r in enumerate(btc_rows)}


def compute(rows: Sequence[tuple], btc_rows: Optional[Sequence[tuple]] = None,
            funding: Sequence[Tuple[int, float]] = (), oi: Optional[Dict[int, float]] = None,
            btc: Optional[Tuple[Dict, Dict]] = None) -> List[Dict]:
    """rows: zamana gore sirali kline satirlari. Donus: her mum icin {'t': open_time, <olcu>: deger}.
    btc: onceden hesaplanmis `btc_maps` (verilirse btc_rows yok sayilir)."""
    n = len(rows)
    t = [r[0] for r in rows]
    h, lo, c = [r[2] for r in rows], [r[3] for r in rows], [r[4] for r in rows]
    v, qv, tb = [r[5] for r in rows], [r[6] for r in rows], [r[8] for r in rows]

    st = _st_dir(rows)
    slope = _ema_slope(c)
    adx = ind.adx(h, lo, c, 14)

    btc_dir: Dict[int, Optional[int]] = {}
    btc_slope: Dict[int, Optional[float]] = {}
    if btc is not None:
        btc_dir, btc_slope = btc
    elif btc_rows:
        btc_dir, btc_slope = btc_maps(btc_rows)

    # oynaklik ve Bollinger genisligi
    lr = [None] + [math.log(c[i] / c[i - 1]) if c[i] > 0 and c[i - 1] > 0 else None for i in range(1, n)]
    rv: List[Optional[float]] = [None] * n
    for i in range(20, n):
        w = lr[i - 19:i + 1]
        if None not in w:
            rv[i] = _pstdev(w)  # type: ignore[arg-type]
    mid, up, dn = ind.bollinger(c, 20, 2.0)
    bbw = [(up[i] - dn[i]) / mid[i] if mid[i] else None for i in range(n)]  # type: ignore[operator]
    rv_pct, bbw_pct = _pct_rank_prior(rv, PCT_WINDOW), _pct_rank_prior(bbw, PCT_WINDOW)

    # funding: mum kapanisina (open + TF) kadar yayinlanmis son oran ve onceki 90 gundeki yuzdeligi
    fts = [f[0] for f in funding]
    f_pct_all = []
    win: List[float] = []
    order: List[Tuple[int, float]] = []
    for ts, rate in funding:
        while order and order[0][0] <= ts - FUNDING_WINDOW_MS:
            old = order.pop(0)[1]
            del win[bisect.bisect_left(win, old)]
        f_pct_all.append(round(100.0 * bisect.bisect_left(win, rate) / len(win), 2) if len(win) >= 30 else None)
        bisect.insort(win, rate)
        order.append((ts, rate))

    out = []
    for i in range(n):
        d: Dict = {"t": t[i]}
        ok_vol = v[i] > 0
        d["taker_share"] = (tb[i] / v[i]) if ok_vol and tb[i] is not None and tb[i] <= v[i] * (1 + 1e-9) else None
        if i >= REL_VOL_N:
            med = statistics.median(v[i - REL_VOL_N:i])
            d["rel_volume"] = v[i] / med if med > 0 else None
        else:
            d["rel_volume"] = None
        k = 30 * BARS_PER_DAY
        d["quote_vol_30d"] = sum(qv[i - k + 1:i + 1]) / 30 if i >= k - 1 and t[i] - t[i - k + 1] == (k - 1) * TF_MS else None
        d["st_dir"] = st[i]
        d["ema200_slope"] = slope[i]
        d["btc_st_dir"] = btc_dir.get(t[i])
        d["btc_ema200_slope"] = btc_slope.get(t[i])
        if i >= 20:
            path = sum(abs(c[j] - c[j - 1]) for j in range(i - 19, i + 1))
            d["efficiency"] = abs(c[i] - c[i - 20]) / path if path > 0 else None
        else:
            d["efficiency"] = None
        d["adx"] = adx[i]
        d["rv_pct"], d["bbw_pct"] = rv_pct[i], bbw_pct[i]
        j = bisect.bisect_right(fts, t[i] + TF_MS - 1) - 1  # kapanis anina kadar yayinlanmis
        d["funding"] = funding[j][1] * 100 if j >= 0 and t[i] + TF_MS - fts[j] <= 3 * 8 * 3_600_000 else None
        d["funding_pct"] = f_pct_all[j] if d["funding"] is not None else None
        o_now = (oi or {}).get(t[i])
        o_old = (oi or {}).get(t[i] - 12 * TF_MS)
        d["oi_chg_24h"] = (o_now / o_old - 1) * 100 if o_now and o_old else None
        out.append(d)
    return out


def lookahead_check(rows: Sequence[tuple], btc_rows=None, funding=(), oi=None, cut_points=(0.3, 0.6, 0.9)) -> List[str]:
    """Her kesim noktasi i icin: i'den SONRAKI mumlari, BTC'yi, funding'i ve OI'yi bozup yeniden hesapla.
    i ve oncesindeki herhangi bir olcu degisirse bakis-ileri vardir. Bos liste = temiz."""
    base = compute(rows, btc_rows, funding, oi)
    errs = []
    for frac in cut_points:
        i = int(len(rows) * frac)
        if i < 1 or i >= len(rows) - 1:
            continue
        cut = rows[i][0] + TF_MS  # i. mumun kapanisi
        bad = list(rows[:i + 1]) + [(r[0], r[1] * 3, r[2] * 5, r[3] * 0.2, r[4] * 4, r[5] * 9, r[6] * 9, r[7], r[5] * 9,
                                     r[9]) for r in rows[i + 1:]]
        bbtc = None if btc_rows is None else [r if r[0] + TF_MS <= cut else (r[0], r[1], r[2] * 2, r[3] / 2, r[4] * 3,
                                                                              *r[5:]) for r in btc_rows]
        bfund = [(ts, r if ts < cut else r * -50) for ts, r in funding]
        boi = None if oi is None else {k: (val if k + TF_MS <= cut else val * 7) for k, val in oi.items()}
        got = compute(bad, bbtc, bfund, boi)
        for j in range(i + 1):
            for name in NAMES:
                a, b = base[j][name], got[j][name]
                if a != b and not (isinstance(a, float) and isinstance(b, float) and abs(a - b) <= 1e-9 * max(1, abs(a))):
                    errs.append(f"{name} @ {rows[j][0]}: {a} != {b} (kesim {rows[i][0]})")
                    break
            if len(errs) > 20:
                return errs
    return errs


# ------------------------------------------------------------------ veritabanindan
def load(conn, symbol: str, tf: str = "2h", since_ms: int = 0):
    """since_ms verilirse yalnizca o zamandan sonraki mumlar (funding/OI 90 gun oncesinden) okunur."""
    rows = conn.execute("SELECT open_time, open, high, low, close, volume, quote_volume, trades, taker_buy_volume, "
                        "taker_buy_quote FROM klines WHERE symbol=? AND tf=? AND open_time>=? ORDER BY open_time",
                        (symbol, tf, since_ms)).fetchall()
    f_from = since_ms - FUNDING_WINDOW_MS if since_ms else 0
    funding = conn.execute("SELECT ts, rate FROM funding WHERE symbol=? AND ts>=? ORDER BY ts", (symbol, f_from)).fetchall()
    oi = {b: o for b, o in conn.execute("SELECT bucket, oi FROM metrics2h WHERE symbol=? AND oi IS NOT NULL "
                                        "AND bucket>=?", (symbol, f_from))}
    return rows, funding, (oi or None)


def summary(values: Sequence[Optional[float]]) -> Dict:
    xs = sorted(x for x in values if x is not None)
    n = len(values)
    if not xs:
        return {"cover_pct": 0.0}
    q = lambda p: xs[min(len(xs) - 1, int(p * len(xs)))]  # noqa: E731
    return {"cover_pct": round(100 * len(xs) / n, 1), "p5": q(0.05), "p50": q(0.5), "p95": q(0.95)}

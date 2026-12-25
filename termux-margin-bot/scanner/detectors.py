"""Tarayici dedektorleri: KAPANMIS mumlar uzerinde olculebilir kurallar.

Her dedektor ya None ya da bir ``Hit`` dondurur. Hit, karari aciklayan olculmus
degerleri (``evidence``) tasir; hicbir alan tahmin/uydurma icermez. "Olasi"
(potential) etiketli dedektorler ornuntu hipotezidir, islem sinyali degildir.
Strateji sinyalleri (bot/strategy.py) ayridir; tarayici yalnizca dikkat ceker.
"""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from bot import indicators as ta

BULL, BEAR, NEUTRAL = "bull", "bear", "neutral"

# (gorunen ad, agirlik) — skor = agirlik x guc (0..1)
TYPES: Dict[str, tuple] = {
    "volume_spike": ("Olağandışı hacim", 2.0),
    "momentum": ("Güçlü momentum", 2.0),
    "breakout": ("Kırılım", 3.0),
    "reversal": ("Trend dönüşü (Supertrend)", 2.5),
    "overbought": ("Aşırı alım (RSI)", 1.0),
    "oversold": ("Aşırı satım (RSI)", 1.0),
    "sweep": ("Olası likidite süpürmesi", 2.0),
    "vol_expansion": ("Volatilite genişlemesi", 1.5),
    "accumulation": ("Olası birikim", 1.5),
    "funding": ("Anormal funding", 1.5),
    "oi_change": ("Açık pozisyon (OI) değişimi", 1.5),
}


@dataclass
class Params:
    vol_mult: float = 3.0          # son hacim / medyan
    vol_lookback: int = 50
    mom_bars: int = 6
    mom_atr: float = 3.0           # 6 mumda >= 3 ATR
    mom_adx: float = 25.0
    brk_lookback: int = 48
    brk_vol_mult: float = 1.5
    rsi_hi: float = 75.0
    rsi_lo: float = 25.0
    sweep_wick: float = 0.5        # fitil / mum araligi
    squeeze_pct: float = 0.10      # BB genisligi son 100 mumun en dar %10'u
    expand_mult: float = 1.8       # sikismadan sonra genislik artisi
    atr_jump: float = 2.0          # ATR / 20 mum onceki ATR
    acc_bars: int = 20
    funding_abs: float = 0.0005    # 8s esdegeri %0.05
    oi_change_pct: float = 20.0
    st_len: int = 10
    st_mult: float = 3.0


@dataclass
class Hit:
    type: str
    direction: str
    strength: float  # 0..1
    evidence: Dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return TYPES[self.type][0]

    @property
    def score(self) -> float:
        return round(TYPES[self.type][1] * max(0.0, min(1.0, self.strength)), 3)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["label"] = self.label
        d["score"] = self.score
        return d


def _r(x: Optional[float], n: int = 4) -> Optional[float]:
    return None if x is None else round(float(x), n)


class Series:
    """Bir sembolun kapanmis mumlarindan hesaplanan, dedektorlerin paylastigi seriler."""

    def __init__(self, candles: List[List[float]], p: Params):
        self.ts = [int(c[0]) for c in candles]
        self.o = [float(c[1]) for c in candles]
        self.h = [float(c[2]) for c in candles]
        self.l = [float(c[3]) for c in candles]
        self.c = [float(c[4]) for c in candles]
        self.v = [float(c[5]) for c in candles]
        self.n = len(candles)
        self.atr = ta.atr(self.h, self.l, self.c, 14)
        self.rsi = ta.rsi(self.c, 14)
        self.adx = ta.adx(self.h, self.l, self.c, 14)
        self.bb_mid, self.bb_up, self.bb_dn = ta.bollinger(self.c, 20, 2.0)
        self.st_line, self.st_dir = ta.supertrend(self.h, self.l, self.c, p.st_len, p.st_mult)

    def bb_width(self, i: int) -> Optional[float]:
        if self.bb_mid[i] is None or not self.bb_mid[i]:
            return None
        return (self.bb_up[i] - self.bb_dn[i]) / self.bb_mid[i]  # type: ignore[operator]


MIN_BARS = 110


def detect_all(candles: List[List[float]], p: Params) -> List[Hit]:
    if len(candles) < MIN_BARS:
        return []
    s = Series(candles, p)
    out: List[Hit] = []
    for fn in (volume_spike, momentum, breakout, reversal, rsi_extreme, sweep, vol_expansion, accumulation):
        hit = fn(s, p)
        if hit is not None:
            out.append(hit)
    return out


# ---------------------------------------------------------------- dedektorler
def volume_spike(s: Series, p: Params) -> Optional[Hit]:
    i = s.n - 1
    prev = s.v[i - p.vol_lookback:i]
    med = statistics.median(prev) if prev else 0
    if med <= 0:
        return None
    ratio = s.v[i] / med
    if ratio < p.vol_mult:
        return None
    d = BULL if s.c[i] > s.o[i] else BEAR if s.c[i] < s.o[i] else NEUTRAL
    return Hit("volume_spike", d, min(1.0, (ratio - p.vol_mult) / (p.vol_mult * 2) + 0.4),
               {"hacim_kati": _r(ratio, 2), "medyan_mum": p.vol_lookback, "mum_degisim_pct": _r((s.c[i] / s.o[i] - 1) * 100, 2)})


def momentum(s: Series, p: Params) -> Optional[Hit]:
    i = s.n - 1
    a, adx = s.atr[i], s.adx[i]
    if a is None or adx is None or a <= 0:
        return None
    move = s.c[i] - s.c[i - p.mom_bars]
    in_atr = move / a
    if abs(in_atr) < p.mom_atr or adx < p.mom_adx:
        return None
    rising = s.adx[i - 3] is not None and adx > s.adx[i - 3]  # type: ignore[operator]
    return Hit("momentum", BULL if move > 0 else BEAR, min(1.0, abs(in_atr) / (p.mom_atr * 2) + (0.2 if rising else 0)),
               {"hareket_atr": _r(in_atr, 2), "mum": p.mom_bars, "adx": _r(adx, 1), "adx_yukseliyor": rising})


def breakout(s: Series, p: Params) -> Optional[Hit]:
    i = s.n - 1
    hi = max(s.h[i - p.brk_lookback:i])
    lo = min(s.l[i - p.brk_lookback:i])
    med = statistics.median(s.v[i - p.vol_lookback:i]) or 0
    vol_ok = med > 0 and s.v[i] >= p.brk_vol_mult * med
    a = s.atr[i] or 0
    if s.c[i] > hi and vol_ok:
        return Hit("breakout", BULL, min(1.0, 0.5 + (s.c[i] - hi) / (a or 1) / 2),
                   {"seviye": _r(hi, 8), "kapanis": _r(s.c[i], 8), "mum": p.brk_lookback, "hacim_kati": _r(s.v[i] / med, 2)})
    if s.c[i] < lo and vol_ok:
        return Hit("breakout", BEAR, min(1.0, 0.5 + (lo - s.c[i]) / (a or 1) / 2),
                   {"seviye": _r(lo, 8), "kapanis": _r(s.c[i], 8), "mum": p.brk_lookback, "hacim_kati": _r(s.v[i] / med, 2)})
    return None


def reversal(s: Series, p: Params) -> Optional[Hit]:
    i = s.n - 1
    d0, d1 = s.st_dir[i], s.st_dir[i - 1]
    if d0 is None or d1 is None or d0 == d1:
        return None
    return Hit("reversal", BULL if d0 == 1 else BEAR, 0.7,
               {"supertrend": _r(s.st_line[i], 8), "kapanis": _r(s.c[i], 8)})


def rsi_extreme(s: Series, p: Params) -> Optional[Hit]:
    r = s.rsi[s.n - 1]
    if r is None:
        return None
    if r >= p.rsi_hi:
        return Hit("overbought", BEAR, min(1.0, (r - p.rsi_hi) / (100 - p.rsi_hi) + 0.3), {"rsi": _r(r, 1)})
    if r <= p.rsi_lo:
        return Hit("oversold", BULL, min(1.0, (p.rsi_lo - r) / p.rsi_lo + 0.3), {"rsi": _r(r, 1)})
    return None


def sweep(s: Series, p: Params) -> Optional[Hit]:
    """Fitil onceki N mumun zirvesini/dibini delip kapanis geri iceride: stoplarin
    toplanmasi (liquidity sweep) OLASILIGI. Ters yone hipotez, kanit degil."""
    i = s.n - 1
    hi = max(s.h[i - p.brk_lookback:i])
    lo = min(s.l[i - p.brk_lookback:i])
    rng = s.h[i] - s.l[i]
    if rng <= 0:
        return None
    up_wick = s.h[i] - max(s.o[i], s.c[i])
    dn_wick = min(s.o[i], s.c[i]) - s.l[i]
    if s.h[i] > hi and s.c[i] < hi and up_wick / rng >= p.sweep_wick:
        return Hit("sweep", BEAR, min(1.0, up_wick / rng),
                   {"delinen_zirve": _r(hi, 8), "fitil_orani": _r(up_wick / rng, 2), "kapanis": _r(s.c[i], 8)})
    if s.l[i] < lo and s.c[i] > lo and dn_wick / rng >= p.sweep_wick:
        return Hit("sweep", BULL, min(1.0, dn_wick / rng),
                   {"delinen_dip": _r(lo, 8), "fitil_orani": _r(dn_wick / rng, 2), "kapanis": _r(s.c[i], 8)})
    return None


def vol_expansion(s: Series, p: Params) -> Optional[Hit]:
    i = s.n - 1
    widths = [s.bb_width(k) for k in range(i - 100, i + 1)]
    if any(w is None for w in widths):
        return None
    hist = sorted(widths[:-1])  # type: ignore[type-var]
    cutoff = hist[int(len(hist) * p.squeeze_pct)]
    recent_min = min(widths[-6:-1])  # type: ignore[type-var]
    now = widths[-1]
    a0, a20 = s.atr[i], s.atr[i - 20]
    d = BULL if s.c[i] > s.bb_mid[i] else BEAR  # type: ignore[operator]
    if recent_min <= cutoff and now >= p.expand_mult * recent_min:  # type: ignore[operator]
        return Hit("vol_expansion", d, min(1.0, now / recent_min / 3), {  # type: ignore[operator]
            "tur": "sıkışmadan çıkış", "bb_genislik_kati": _r(now / recent_min, 2)})  # type: ignore[operator]
    if a0 and a20 and a0 / a20 >= p.atr_jump:
        return Hit("vol_expansion", d, min(1.0, a0 / a20 / 3), {"tur": "ATR artışı", "atr_kati": _r(a0 / a20, 2)})
    return None


def accumulation(s: Series, p: Params) -> Optional[Hit]:
    """Uzun sikisma + yatay fiyat + yukselen OBV: birikim HIPOTEZI."""
    i = s.n - 1
    k0 = i - p.acc_bars + 1
    widths = [s.bb_width(k) for k in range(i - 100, i + 1)]
    if any(w is None for w in widths):
        return None
    cutoff = sorted(widths)[int(len(widths) * 0.25)]  # type: ignore[type-var]
    if not all(w <= cutoff for w in widths[-p.acc_bars:]):  # type: ignore[operator]
        return None
    a = s.atr[i] or 0
    rng = max(s.h[k0:i + 1]) - min(s.l[k0:i + 1])
    if a <= 0 or rng > 4 * a:
        return None
    obv = 0.0
    obvs = []
    for k in range(k0, i + 1):
        if s.c[k] > s.c[k - 1]:
            obv += s.v[k]
        elif s.c[k] < s.c[k - 1]:
            obv -= s.v[k]
        obvs.append(obv)
    tot = sum(s.v[k0:i + 1]) or 1
    obv_ratio = obvs[-1] / tot
    if obv_ratio < 0.15:
        return None
    return Hit("accumulation", BULL, min(1.0, 0.4 + obv_ratio),
               {"sikisma_mum": p.acc_bars, "aralik_atr": _r(rng / a, 2), "obv_net_orani": _r(obv_ratio, 2)})


def funding_hit(rate_8h: Optional[float], p: Params) -> Optional[Hit]:
    if rate_8h is None or abs(rate_8h) < p.funding_abs:
        return None
    # Pozitif uc funding = long kalabalik -> ters yonde risk (bear); negatif -> short kalabalik (bull)
    return Hit("funding", BEAR if rate_8h > 0 else BULL, min(1.0, abs(rate_8h) / (p.funding_abs * 4) + 0.3),
               {"funding_8s_pct": _r(rate_8h * 100, 4)})


def oi_hit(oi_change_pct: Optional[float], price_change_pct: Optional[float], p: Params) -> Optional[Hit]:
    if oi_change_pct is None or abs(oi_change_pct) < p.oi_change_pct:
        return None
    same = price_change_pct is not None and (oi_change_pct > 0) == (price_change_pct > 0)
    if oi_change_pct > 0:
        d = (BULL if price_change_pct and price_change_pct > 0 else BEAR) if price_change_pct is not None else NEUTRAL
    else:
        d = NEUTRAL  # pozisyon kapanisi: yon bilgisi zayif
    return Hit("oi_change", d, min(1.0, abs(oi_change_pct) / (p.oi_change_pct * 3) + 0.3),
               {"oi_24s_pct": _r(oi_change_pct, 1), "fiyat_24s_pct": _r(price_change_pct, 2),
                "yorum": "yeni pozisyon + fiyat aynı yönde" if same and oi_change_pct > 0 else
                         "pozisyon kapanışı" if oi_change_pct < 0 else "yeni pozisyon, fiyat ters yönde"})

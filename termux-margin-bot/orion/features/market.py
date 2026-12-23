"""Y1 (docs/orion/YON_PROMPT.md): piyasa yonu olculeri. Kullanici 23.12.2026: "piyasa yukari giderken long,
asagi giderken short bakmali; cift yonlu islem genelde zarar ettiriyor".

KURAL: t mumundaki deger yalniz t mumunun KAPANISINDA bilinen veriden (bakis-ileri yok; `lookahead_check`).

Olculer (surum m1):
  breadth      t aninda likit kripto coinlerin (30g ort. gunluk hacim >= 20M$) Supertrend(10,3) yonu YUKARI olanlarin
               yuzdesi (0..100); en az MIN_COINS coin yoksa None. "Piyasanin cogu nereye gidiyor"
  btc_ret24    BTC'nin son 12 mumdaki (24 saat) yuzde getirisi: kapanis(t) / kapanis(t-12) - 1
  btc_slope    BTC EMA200 egimi (sinyal hafizasindaki `btc_ema200_slope`, ayni tanim; burada hesaplanmaz)

Yon: deger > esik -> "yukari" (+1), < esik -> "asagi" (-1); esikler DOGAL ve sabit (breadth 50, digerleri 0),
veriye bakilarak secilmez. Hizali sinyal: long & yukari ya da short & asagi."""

from __future__ import annotations

import sqlite3
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from bot import indicators as ind

from .. import TF, TF_MS

MARKET_VERSION = "m1"
NAMES = ("breadth", "btc_ret24", "btc_slope")
MIN_QV = 20e6
QV_BARS = 30 * 86_400_000 // TF_MS        # 360 mum = 30 gun
MIN_COINS = 20
RET_BARS = 12
CUTS = {"breadth": 50.0, "btc_ret24": 0.0, "btc_slope": 0.0}


def coin_states(rows: Sequence[tuple]) -> List[Tuple[int, Optional[int], bool]]:
    """rows: (open_time, high, low, close, quote_volume) zaman sirali. Donus: (t, st_yon, likit_mi).
    Likidite = onceki 360 mumun (t dahil) gunluk ortalama hacmi >= MIN_QV, araliksiz 30 gun varsa."""
    t = [r[0] for r in rows]
    d = ind.supertrend([r[1] for r in rows], [r[2] for r in rows], [r[3] for r in rows], 10, 3.0)[1]
    out, s = [], 0.0
    for i, r in enumerate(rows):
        s += r[4] or 0.0
        if i >= QV_BARS:
            s -= rows[i - QV_BARS][4] or 0.0
        liq = i >= QV_BARS - 1 and t[i] - t[i - QV_BARS + 1] == (QV_BARS - 1) * TF_MS and s / 30 >= MIN_QV
        out.append((t[i], d[i], liq))
    return out


def breadth_from(states: Dict[str, Sequence[Tuple[int, Optional[int], bool]]]) -> Dict[int, Tuple[int, int]]:
    """coin -> coin_states  =>  t -> (likit ve yonu belli coin sayisi, yukari olan sayisi)."""
    acc: Dict[int, List[int]] = {}
    for seq in states.values():
        for t, d, liq in seq:
            if liq and d is not None:
                a = acc.setdefault(t, [0, 0])
                a[0] += 1
                a[1] += d > 0
    return {t: (n, up) for t, (n, up) in acc.items()}


def breadth_pct(b: Dict[int, Tuple[int, int]], t: int) -> Optional[float]:
    x = b.get(t)
    return None if not x or x[0] < MIN_COINS else 100.0 * x[1] / x[0]


def ret24(closes: Dict[int, float], t: int) -> Optional[float]:
    a, b = closes.get(t), closes.get(t - RET_BARS * TF_MS)
    return (a / b - 1) * 100 if a and b else None


def load(conn: sqlite3.Connection, coins: Sequence[str], until: Optional[int] = None,
         progress: Callable[[str], None] = lambda s: None) -> Tuple[Dict[int, Tuple[int, int]], Dict[int, float]]:
    """Arsivden genislik ve BTC kapanislari. until verilirse yalniz t < until mumlari okunur."""
    end = until if until is not None else 1 << 62
    states = {}
    for k, sym in enumerate(coins):
        rows = conn.execute("SELECT open_time, high, low, close, quote_volume FROM klines WHERE symbol=? AND tf=? "
                            "AND open_time < ? ORDER BY open_time", (sym, TF, end)).fetchall()
        if rows:
            states[sym] = coin_states(rows)
        if k % 100 == 0:
            progress(f"  genislik {k}/{len(coins)} coin")
    btc = {t: c for t, c in conn.execute("SELECT open_time, close FROM klines WHERE symbol='BTC' AND tf=? AND open_time < ?",
                                          (TF, end))}
    return breadth_from(states), btc


def measure(rec: dict, b: Dict[int, Tuple[int, int]], btc: Dict[int, float]) -> Dict[str, Optional[float]]:
    t = rec["bar_ts"]
    return {"breadth": breadth_pct(b, t), "btc_ret24": ret24(btc, t),
            "btc_slope": (rec.get("features") or {}).get("btc_ema200_slope")}


def direction(name: str, v: Optional[float]) -> Optional[int]:
    if v is None:
        return None
    c = CUTS[name]
    return 1 if v > c else (-1 if v < c else None)


def aligned(name: str, side: str, v: Optional[float]) -> Optional[bool]:
    d = direction(name, v)
    return None if d is None else (d > 0) == (side == "long")


def lookahead_check(states_rows: Dict[str, Sequence[tuple]], cut_points=(0.3, 0.6, 0.9)) -> List[str]:
    """Her kesim icin: kesimden SONRAKI mumlari bozup genislik ve 24s getiriyi yeniden hesapla; kesime kadarki
    degerler degismemeli. states_rows: coin -> (open_time, high, low, close, quote_volume) satirlari."""
    base = breadth_from({s: coin_states(r) for s, r in states_rows.items()})
    btc_rows = states_rows.get("BTC") or next(iter(states_rows.values()))
    base_c = {r[0]: r[3] for r in btc_rows}
    ts = sorted(base)
    errs = []
    for frac in cut_points:
        if len(ts) < 3:
            break
        cut = ts[int(len(ts) * frac)]
        bad = {s: [r if r[0] <= cut else (r[0], r[1] * 7, r[2] * 0.1, r[3] * (0.2 if i % 2 else 5), r[4] * 50)
                   for i, r in enumerate(rows)] for s, rows in states_rows.items()}
        nb = breadth_from({s: coin_states(r) for s, r in bad.items()})
        bc = {r[0]: r[3] for r in (bad.get("BTC") or next(iter(bad.values())))}
        for t in ts:
            if t > cut:
                break
            if nb.get(t) != base[t]:
                errs.append(f"genislik {t}: {base[t]} -> {nb.get(t)}")
            if ret24(bc, t) != ret24(base_c, t):
                errs.append(f"btc_ret24 {t}")
    return errs

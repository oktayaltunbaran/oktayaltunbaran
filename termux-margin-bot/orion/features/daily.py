"""F4 (docs/orion/USTA_PROMPT.md): coinin KENDI gunluk trendi — gunluk Supertrend(10,3) yonu.

Tanim (on kayit E045, sonuca bakilmadan sabit):
* Gunluk mum = ayni UTC gunune ait 12 adet 2s mum (acilis ilk mumun acilisi, kapanis son mumun kapanisi,
  yuksek/dusuk en uc). 12 mumdan eksik gun KULLANILMAZ (eksik veri doldurulmaz).
* Gosterge: bot.indicators.supertrend, n=10, mult=3 (botun 2s ayariyla ayni; yeni parametre secilmedi).
* Sinyal mumu `bar_ts` (2s mumun ACILISI) ise sinyal `bar_ts + 2s`'te bilinir. O anda bilinen son gunluk mum,
  bitisi (gun baslangici + 24s) <= bar_ts + 2s olan gundur. Bakis-ileri yok: `lookahead_check`.
* Deger: +1 yukari / -1 asagi / None (yeterli tamam gun yok).
"""

from __future__ import annotations

import bisect
from typing import Dict, List, Optional, Sequence, Tuple

from bot.indicators import supertrend

DAILY_VERSION = "g1"
DAY_MS = 86_400_000
BAR_MS = 7_200_000
BARS_PER_DAY = DAY_MS // BAR_MS
ST_N, ST_MULT = 10, 3.0


def daily_candles(rows: Sequence[tuple]) -> List[tuple]:
    """rows: (open_time, open, high, low, close) sirali 2s mumlar -> tamam gunler (gun_bas, o, h, l, c)."""
    days: Dict[int, List[tuple]] = {}
    for r in rows:
        days.setdefault(r[0] - r[0] % DAY_MS, []).append(r)
    out = []
    for d in sorted(days):
        bars = days[d]
        if len(bars) != BARS_PER_DAY:
            continue
        bars.sort(key=lambda x: x[0])
        out.append((d, bars[0][1], max(b[2] for b in bars), min(b[3] for b in bars), bars[-1][4]))
    return out


class DailyTrend:
    """Bir coin icin gunluk ST yonu; `at(bar_ts)` sinyal aninda bilinen son tamam gunun yonu."""

    def __init__(self, rows: Sequence[tuple]):
        dc = daily_candles(rows)
        _, dirs = supertrend([c[2] for c in dc], [c[3] for c in dc], [c[4] for c in dc], ST_N, ST_MULT)
        self.ends = [c[0] + DAY_MS for c in dc]
        self.dirs = dirs

    def at(self, bar_ts: int) -> Optional[int]:
        known = bar_ts + BAR_MS
        i = bisect.bisect_right(self.ends, known) - 1
        return self.dirs[i] if i >= 0 else None


def aligned(direction: Optional[int], side: str) -> Optional[bool]:
    """True tut / False ele / None olcu yok (karsilastirmaya girmez)."""
    if direction is None:
        return None
    return direction == (1 if side == "long" else -1)


def lookahead_check(rows: Sequence[tuple], probes: Sequence[int],
                    cut_points=(0.15, 0.3, 0.45, 0.6, 0.75, 0.9)) -> List[str]:
    """Kesimden SONRAKI mumlari sert boz (fiyat x0,01 ve x100: biri yonu mutlaka cevirir); kesim anina kadar
    bilinen sinyallerin degeri degismemeli."""
    base = DailyTrend(rows)
    errs: List[str] = []
    for frac in cut_points:
        if len(rows) < 3:
            break
        cut = rows[min(len(rows) - 1, int(len(rows) * frac) + 5)][0]   # gun ortasi: o gunun yarisi bozulur
        for k in (0.01, 100.0):
            bad = [r if r[0] + BAR_MS <= cut else (r[0], r[1] * k, r[2] * k, r[3] * k, r[4] * k) for r in rows]
            alt = DailyTrend(bad)
            for t in probes:
                if t + BAR_MS > cut:
                    continue
                if alt.at(t) != base.at(t):
                    errs.append(f"gunluk trend {t}")
                    break
    return errs


def measure_all(conn, recs: List[dict], until: int) -> Tuple[int, int]:
    """recs[*]['dd'] = gunluk yon. until: bu zamandan sonraki mumlar OKUNMAZ (2026 kilitli). (olculen, bos)."""
    by_sym: Dict[str, List[dict]] = {}
    for r in recs:
        by_sym.setdefault(r["symbol"], []).append(r)
    got = empty = 0
    for sym, rs in by_sym.items():
        kl = conn.execute("SELECT open_time, open, high, low, close FROM klines WHERE symbol=? AND tf='2h' AND "
                          "open_time < ? ORDER BY open_time", (sym, until)).fetchall()
        dt = DailyTrend(kl)
        for r in rs:
            r["dd"] = dt.at(r["bar_ts"])
            if r["dd"] is None:
                empty += 1
            else:
                got += 1
    return got, empty

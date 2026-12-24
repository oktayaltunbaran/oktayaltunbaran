"""B1 (docs/orion/DOMINANS_PROMPT.md): BTC dominansi (BTC.D) vekili ve kullanicinin 4 durumlu matrisi.

Kullanici 24.12.2026:
  BTC yukari + BTC.D yukari  -> ralliyi agirlikla Bitcoin surukler
  BTC yatay/yukari + BTC.D asagi -> likidite altcoinlere kayiyor olabilir
  BTC asagi + BTC.D yukari   -> savunma / kacis egilimi
  BTC asagi + BTC.D asagi    -> genis capli satis dalgasi

Arsivde gercek BTC.D gecmisi YOK (piyasa degeri yok; CoinGecko ucretsiz surum yalniz son 365 gun). Vekil:
  btc   = BTC son 24 saat getirisi (%)
  alt   = likit altcoinlerin (30g ort. gunluk hacim >= 20M$, BTC haric) 30 gunluk hacim agirlikli 24 saat getirisi (%)
  rel   = btc - alt   (> 0: BTC altlardan guclu = dominans yukari yonlu; < 0: altlar guclu = dominans asagi)
Fark: gercek BTC.D stablecoinleri de icerir (piyasa duserken stablecoin payi artar, BTC.D duser). Vekilde stablecoin
yok; "BTC asagi + D asagi" durumu gercekte kismen bu etkiden gelir. Raporda acikca yazilir.

KURAL: t mumundaki deger yalniz t mumunun KAPANISINDA bilinen veriden (bakis-ileri yok; `lookahead_check`).
Esikler ONCEDEN ve sabit (veriye bakilmadan): BTC yatay bandi +/- %1, dominans yatay bandi +/- 0,5 puan (rel)."""

from __future__ import annotations

import sqlite3
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .. import TF, TF_MS

DOM_VERSION = "b1"
MIN_QV = 20e6
QV_BARS = 30 * 86_400_000 // TF_MS        # 360 mum = 30 gun
RET_BARS = 12                             # 24 saat
MIN_ALTS = 20
BTC_BAND = 1.0                            # |btc| <= %1 yatay
DOM_BAND = 0.5                            # |rel| <= 0,5 yatay

# Rejim adlari (kullanicinin matrisi) ve Telegram/rapor metinleri
REGIMES = {
    "R1": "BTC ↑ + BTC.D ↑: ralliyi Bitcoin surukluyor",
    "R2": "BTC yatay/↑ + BTC.D ↓: likidite altcoinlere kayiyor",
    "R3": "BTC ↓ + BTC.D ↑: savunma / kacis",
    "R4": "BTC ↓ + BTC.D ↓: genis capli satis",
    "R0": "belirsiz (dominans yatay ya da BTC yatay + BTC.D ↑)",
}


def regime(btc: Optional[float], rel: Optional[float]) -> Optional[str]:
    """Kullanicinin matrisi. Veri yoksa None."""
    if btc is None or rel is None:
        return None
    b = 1 if btc > BTC_BAND else (-1 if btc < -BTC_BAND else 0)
    d = 1 if rel > DOM_BAND else (-1 if rel < -DOM_BAND else 0)
    if b == 1 and d == 1:
        return "R1"
    if b >= 0 and d == -1:
        return "R2"
    if b == -1 and d == 1:
        return "R3"
    if b == -1 and d == -1:
        return "R4"
    return "R0"


# Kurallar: rejim -> izin verilen yonler (None = filtre yok, hepsi gecer). Onceden tanimli; veriye bakilarak secilmedi.
#  E041 "matris": R1/R2 yukari piyasa -> yalniz long; R3/R4 asagi piyasa -> yalniz short.
#  E042 "alt odakli": R1'de ralli BTC'de, altlar geride -> altcoin long da ELE (yalniz BTC long); R2 alt long; R3/R4 short.
RULES = {
    "E041": {"R1": {"long"}, "R2": {"long"}, "R3": {"short"}, "R4": {"short"}},
    "E042": {"R1": {"btc_long"}, "R2": {"long"}, "R3": {"short"}, "R4": {"short"}},
}


def allowed(rule: str, reg: Optional[str], side: str, symbol: str) -> Optional[bool]:
    """True tut / False ele / None filtre yok (rejim bilinmiyor ya da R0)."""
    if reg is None or reg == "R0":
        return None
    ok = RULES[rule].get(reg)
    if ok is None:
        return None
    if "btc_long" in ok:
        return side == "long" and symbol.upper().startswith("BTC")
    return side in ok


def coin_returns(rows: Sequence[tuple]) -> List[Tuple[int, Optional[float], float]]:
    """rows: (open_time, close, quote_volume) zaman sirali -> (t, 24s getiri %, likit ise 30g ort gunluk hacim yoksa 0)."""
    out, s = [], 0.0
    for i, r in enumerate(rows):
        s += r[2] or 0.0
        if i >= QV_BARS:
            s -= rows[i - QV_BARS][2] or 0.0
        ret = None
        if i >= RET_BARS and rows[i - RET_BARS][0] == r[0] - RET_BARS * TF_MS and rows[i - RET_BARS][1]:
            ret = (r[1] / rows[i - RET_BARS][1] - 1) * 100
        liq = (i >= QV_BARS - 1 and r[0] - rows[i - QV_BARS + 1][0] == (QV_BARS - 1) * TF_MS)
        w = s / 30 if liq and s / 30 >= MIN_QV else 0.0
        out.append((r[0], ret, w))
    return out


def basket(per_coin: Dict[str, Sequence[Tuple[int, Optional[float], float]]]) -> Dict[int, Tuple[int, float]]:
    """altcoinler -> t -> (coin sayisi, hacim agirlikli 24s getiri %)."""
    acc: Dict[int, List[float]] = {}
    for sym, seq in per_coin.items():
        if sym == "BTC":
            continue
        for t, ret, w in seq:
            if ret is not None and w > 0:
                a = acc.setdefault(t, [0, 0.0, 0.0])
                a[0] += 1
                a[1] += w * ret
                a[2] += w
    return {t: (int(n), sw / ww) for t, (n, sw, ww) in acc.items() if ww > 0}


def measure_at(t: int, alts: Dict[int, Tuple[int, float]], btc: Dict[int, Optional[float]]) -> Dict[str, Optional[float]]:
    b = btc.get(t)
    a = alts.get(t)
    alt = a[1] if a and a[0] >= MIN_ALTS else None
    rel = (b - alt) if (b is not None and alt is not None) else None
    return {"btc": b, "alt": alt, "rel": rel, "regime": regime(b, rel)}


def load(conn: sqlite3.Connection, coins: Sequence[str], until: Optional[int] = None,
         progress: Callable[[str], None] = lambda s: None) -> Tuple[Dict[int, Tuple[int, float]], Dict[int, Optional[float]]]:
    end = until if until is not None else 1 << 62
    per = {}
    for k, sym in enumerate(coins):
        rows = conn.execute("SELECT open_time, close, quote_volume FROM klines WHERE symbol=? AND tf=? AND open_time < ? "
                            "ORDER BY open_time", (sym, TF, end)).fetchall()
        if rows:
            per[sym] = coin_returns(rows)
        if k % 100 == 0:
            progress(f"  dominans vekili {k}/{len(coins)} coin")
    btc = {t: r for t, r, _ in per.get("BTC", [])}
    return basket(per), btc


def lookahead_check(rows_by_coin: Dict[str, Sequence[tuple]], cut_points=(0.3, 0.6, 0.9)) -> List[str]:
    """Kesimden SONRAKI mumlari boz; kesime kadarki vekil degerleri degismemeli. rows: (open_time, close, qv)."""
    def calc(rows_map):
        per = {s: coin_returns(r) for s, r in rows_map.items()}
        return basket(per), {t: r for t, r, _ in per.get("BTC", [])}
    base_a, base_b = calc(rows_by_coin)
    ts = sorted(base_b)
    errs: List[str] = []
    for frac in cut_points:
        if len(ts) < 3:
            break
        cut = ts[int(len(ts) * frac)]
        bad = {s: [r if r[0] <= cut else (r[0], r[1] * (0.2 if i % 2 else 5), r[2] * 50) for i, r in enumerate(rows)]
               for s, rows in rows_by_coin.items()}
        na, nb = calc(bad)
        for t in ts:
            if t > cut:
                break
            if na.get(t) != base_a.get(t) or nb.get(t) != base_b.get(t):
                errs.append(f"dominans vekili {t}")
                break
    return errs

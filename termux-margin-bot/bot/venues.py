"""Coklu borsa evreni: Binance + OKX + Bybit USDT vadeli ciftlerinin birlesimi.

Her coin icin bir "islem borsasi" (venue) secilir; mum, analiz ve simulasyon fiyati o
borsadan alinir:
  * coin EXEC_EXCHANGE'de listeliyse her zaman orasi (canli moda gecince ayni yer),
  * degilse hacmi en yuksek borsa.
Hacim filtresi borsalarin TOPLAM 24s hacmine gore uygulanir. Ayni coinin carpanli adlari
(Binance 1000PEPE, OKX PEPE) tek coin sayilir; bot sembolu secilen borsadaki ad olur.

Canli modda yalnizca EXEC_EXCHANGE'de listelenen coinler islem listesine girer (emir yalnizca
o borsaya gonderilebilir).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .clock import elapsed
from .exchanges import split_multiplier

log = logging.getLogger("bot.venues")

STABLE = {"USDC", "FDUSD", "TUSD", "BUSD", "USDP", "DAI", "USDE", "EUR", "USD1", "PYUSD", "USDD"}


@dataclass
class CoinRow:
    symbol: str            # bot sembolu (secilen borsadaki ad): '1000PEPE/USDT'
    venue: str             # secilen borsa
    total_volume: float    # borsalarin toplam 24s hacmi (USDT)
    last: Optional[float] = None
    change_pct: Optional[float] = None
    listed: Dict[str, float] = field(default_factory=dict)  # borsa -> 24s hacim


def quote_volume(t: dict) -> float:
    """24s hacim (USDT). ccxt OKX vadelide bu alani bos birakir; borsa hacmi coin adedi verir (volCcy24h) -> x son fiyat."""
    qv = t.get("quoteVolume")
    try:
        if qv is None:
            qv = float((t.get("info") or {})["volCcy24h"]) * float(t["last"])
        return float(qv)
    except (KeyError, TypeError, ValueError):
        return 0.0


def build(tickers: Dict[str, Dict[str, dict]], exec_exchange: str, min_usd: float = 0.0,
          live: bool = False) -> List[CoinRow]:
    """tickers: {borsa: ccxt fetch_tickers() sonucu}. Hacme gore azalan sirali liste dondurur."""
    coins: Dict[str, Dict[str, tuple]] = {}
    for ex, tick in tickers.items():
        for sym, t in (tick or {}).items():
            if not sym.endswith("/USDT:USDT"):
                continue
            base = sym.split("/")[0]
            raw, _ = split_multiplier(base)
            if raw in STABLE or base in STABLE:
                continue
            qv = quote_volume(t)
            prev = coins.setdefault(raw, {}).get(ex)
            if prev is None or qv > prev[1]:  # ayni borsada iki ad varsa hacimli olan
                coins[raw][ex] = (f"{base}/USDT", qv, t.get("last"), t.get("percentage"))
    out: List[CoinRow] = []
    for raw, per in coins.items():
        if live and exec_exchange not in per:
            continue
        total = sum(v[1] for v in per.values())
        if total < min_usd:
            continue
        venue = exec_exchange if exec_exchange in per else max(per, key=lambda e: per[e][1])
        sym, _, last, chg = per[venue]
        out.append(CoinRow(sym, venue, total, last, chg, {e: v[1] for e, v in per.items()}))
    out.sort(key=lambda r: r.total_volume, reverse=True)
    return out


class Venues:
    """Engine ve panelin ortak kullandigi coin -> borsa tablosu (30 dk onbellek)."""

    REFRESH_S = 1800
    RETRY_S = 300        # bir borsa yanit vermediyse 5 dk sonra yeniden denenir
    KEEP_S = 6 * 3600    # yanit vermeyen borsanin son listesi en cok bu kadar kullanilir (3 tur)

    def __init__(self, md, cfg, now=time.time):
        self.md = md
        self.cfg = cfg
        self.now = now
        self.rows: List[CoinRow] = []
        self.map: Dict[str, str] = {}
        self.ts = 0.0
        self.errors: Dict[str, str] = {}
        self._good: Dict[str, tuple] = {}   # borsa -> (alindigi an, sade liste)

    def exchanges(self) -> List[str]:
        return [e for e in self.cfg.data_exchanges if e in self.md.swap]

    def refresh(self, force: bool = False) -> List[CoinRow]:
        if not force and self.rows and elapsed(self.ts, self.now()) < (self.RETRY_S if self.errors else self.REFRESH_S):
            return self.rows
        tickers: Dict[str, dict] = {}
        errors: Dict[str, str] = {}
        for ex in self.exchanges():
            try:
                cl = self.md.swap[ex]
                self.md._ensure(cl)
                got = {s: {"quoteVolume": quote_volume(t), "last": t.get("last"), "percentage": t.get("percentage")}
                       for s, t in cl.fetch_tickers().items()}
                if not got:
                    raise ValueError("boş liste")
                self._good[ex] = (self.now(), got)
            except Exception as e:  # noqa: BLE001 - bir borsa duserse digerleriyle devam
                errors[ex] = f"{type(e).__name__}: {str(e)[:120]}"
                log.warning("venues %s: %s", ex, e)
            # Yanit vermeyen borsanin son listesi: coinleri kaybolmasin, baska borsaya (baska muma) kaymasin
            if ex in self._good and elapsed(self._good[ex][0], self.now()) < self.KEEP_S:
                tickers[ex] = self._good[ex][1]
        self.errors = errors
        if not tickers:
            return self.rows  # hepsi basarisiz: eski liste (varsa)
        rows = build(tickers, self.cfg.exec_exchange, 0.0, live=self.cfg.is_live)
        self.rows = rows
        self.map = {r.symbol: r.venue for r in rows}
        self.ts = self.now()
        return rows

    def venue(self, symbol: str) -> str:
        return self.map.get(symbol, self.cfg.exec_exchange)

    def tradable(self, min_usd: float, limit: int, exclude=None) -> List[str]:
        rows = [r for r in self.refresh() if r.total_volume >= min_usd and not (exclude and exclude(r.symbol))]
        return [r.symbol for r in rows[:limit]]

    def resolve(self, raw: str) -> Optional[str]:
        """'pepe' / 'PEPE/USDT' / '1000PEPE' -> bot sembolu (listede yoksa None)."""
        base, _ = split_multiplier(raw.upper().split("/")[0])
        for r in self.refresh():
            if split_multiplier(r.symbol.split("/")[0])[0] == base:
                return r.symbol
        return None

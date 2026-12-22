"""Panel canli fiyat akisi (H1, docs/PANEL_HIZ_PROMPT.md).

Tek bir arka plan is parcacigi, YALNIZ panel ekrani acikken (abone varsa) borsalarin hafif fiyat uclarini
okur ve son degeri bellekte tutar; /api/stream bunu 2 sn'de bir istemciye iter.

- Kendi ccxt istemcileri (botun ve panel API'sinin istemcilerine dokunmaz, kilit paylasmaz).
- ccxt'nin birlesik ayristirmasi yok: ham uclar (Binance ticker/price agirlik 2, Bybit/OKX tickers) +
  sozluk donusumu; telefonda yuzlerce coin icin milisaniyeler.
- Abone yokken borsaya hic istek atilmaz. Hata: son iyi deger yasiyla kalir (uydurulmaz), hata sayilir.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, Iterable, Optional, Set

log = logging.getLogger(__name__)

PRIMARY_EVERY = 2.0     # ana borsa (EXEC_EXCHANGE) fiyat ucu
OTHER_EVERY = 4.0       # diger borsalar: yalniz gerekiyorsa
CHANGE_EVERY = 30.0     # 24 saatlik degisim % listesi (Binance agirlik 40)
MAX_AGE = 15.0          # bundan eski fiyat "taze" sayilmaz


# ------------------------------------------------------------------ ham uc ayristiricilari
def _usdt_base(raw: str) -> Optional[str]:
    """'BTCUSDT' -> 'BTC/USDT'; vadeli teslim ('BTCUSDT_250328') ve USDT disi atlanir."""
    if not raw or "_" in raw or "-" in raw or not raw.endswith("USDT") or len(raw) <= 4:
        return None
    return raw[:-4] + "/USDT"


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def parse_binance_price(rows: Iterable[dict]) -> Dict[str, float]:
    out = {}
    for r in rows or []:
        s, p = _usdt_base(str(r.get("symbol", ""))), _f(r.get("price"))
        if s and p:
            out[s] = p
    return out


def parse_binance_24h(rows: Iterable[dict]) -> Dict[str, Dict[str, Optional[float]]]:
    out = {}
    for r in rows or []:
        s = _usdt_base(str(r.get("symbol", "")))
        if not s:
            continue
        try:
            chg = float(r.get("priceChangePercent"))
        except (TypeError, ValueError):
            chg = None
        out[s] = {"last": _f(r.get("lastPrice")), "change_pct": chg, "quote_volume": _f(r.get("quoteVolume"))}
    return out


def parse_bybit(resp: dict) -> Dict[str, Dict[str, Optional[float]]]:
    out = {}
    for r in ((resp or {}).get("result") or {}).get("list") or []:
        s = _usdt_base(str(r.get("symbol", "")))
        if not s:
            continue
        try:
            chg = float(r.get("price24hPcnt")) * 100
        except (TypeError, ValueError):
            chg = None
        out[s] = {"last": _f(r.get("lastPrice")), "change_pct": chg, "quote_volume": _f(r.get("turnover24h"))}
    return out


def parse_okx(resp: dict) -> Dict[str, Dict[str, Optional[float]]]:
    out = {}
    for r in (resp or {}).get("data") or []:
        parts = str(r.get("instId", "")).split("-")
        if len(parts) != 3 or parts[1] != "USDT" or parts[2] != "SWAP":
            continue
        last, op = _f(r.get("last")), _f(r.get("open24h"))
        out[f"{parts[0]}/USDT"] = {"last": last, "change_pct": ((last / op - 1) * 100) if last and op else None,
                                   "quote_volume": None}
    return out


def _default_client(name: str):
    from bot.exchanges import make_client
    return make_client(name, "swap")


class LiveFeed:
    """Abone varken calisan fiyat akisi. snapshot()/price() is parcacigi guvenli."""

    def __init__(self, primary: str = "binance", client_factory: Callable[[str], Any] = _default_client,
                 needed_venues: Callable[[], Set[str]] = lambda: set(), clock: Callable[[], float] = time.time):
        self.primary = primary
        self._factory = client_factory
        self._clients: Dict[str, Any] = {}
        self._needed = needed_venues
        self.clock = clock
        self._lock = threading.Lock()
        self._subs: Dict[int, Set[str]] = {}
        self._next_sub = 0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        # venue -> {"ts", "rtt_ms", "prices": {sym: last}, "chg": {sym: pct}, "vol": {sym: qv}, "errors": n}
        self._data: Dict[str, Dict[str, Any]] = {}
        self._last: Dict[str, float] = {}
        self.calls: Dict[str, int] = {}   # uc -> sayi (agirlik butcesi testleri ve tanilama)

    # ---------------------------------------------------------------- abonelik
    def subscribe(self, watch: Iterable[str] = ()) -> int:
        with self._lock:
            self._next_sub += 1
            self._subs[self._next_sub] = set(watch)
            sid = self._next_sub
        self._wake.set()
        return sid

    def unsubscribe(self, sid: int) -> None:
        with self._lock:
            self._subs.pop(sid, None)

    @property
    def active(self) -> bool:
        with self._lock:
            return bool(self._subs)

    # ---------------------------------------------------------------- veri
    def price(self, symbol: str, venue: Optional[str] = None, max_age: float = MAX_AGE):
        """(son_fiyat, olcum_ms, borsa) ya da None. Once istenen borsa, sonra ana borsa, sonra digerleri."""
        now = self.clock()
        with self._lock:
            order = [v for v in (venue, self.primary) if v] + [v for v in self._data if v not in (venue, self.primary)]
            for v in order:
                d = self._data.get(v)
                if d and now - d["ts"] <= max_age and symbol in d["prices"]:
                    return d["prices"][symbol], int(d["ts"] * 1000), v
        return None

    def fresh(self, venue: Optional[str] = None, max_age: float = MAX_AGE) -> bool:
        """Borsanin (varsayilan ana borsa) son basarili okumasi taze mi?"""
        with self._lock:
            d = self._data.get(venue or self.primary)
            return bool(d and d["prices"] and self.clock() - d["ts"] <= max_age)

    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {v: {"ts": d["ts"], "rtt_ms": d.get("rtt_ms"), "n": len(d["prices"]), "errors": d.get("errors", 0)}
                    for v, d in self._data.items()}

    def changes(self, venue: Optional[str] = None, max_age: float = 90.0) -> Dict[str, Dict[str, Optional[float]]]:
        """24 saatlik degisim/hacim (sym -> {change_pct, quote_volume}); bayatsa bos."""
        with self._lock:
            d = self._data.get(venue or self.primary)
            if not d or self.clock() - d.get("chg_ts", 0) > max_age:
                return {}
            return {s: {"change_pct": d["chg"].get(s), "quote_volume": d["vol"].get(s)} for s in d["chg"]}

    # ---------------------------------------------------------------- yoklama
    def _client(self, venue: str):
        if venue not in self._clients:
            self._clients[venue] = self._factory(venue)
        return self._clients[venue]

    def _count(self, key: str) -> None:
        self.calls[key] = self.calls.get(key, 0) + 1

    def _store(self, venue: str, prices: Dict[str, float], t0: float, chg=None, vol=None) -> None:
        with self._lock:
            d = self._data.setdefault(venue, {"prices": {}, "chg": {}, "vol": {}, "errors": 0, "ts": 0.0})
            d["prices"], d["ts"], d["rtt_ms"] = prices, self.clock(), int((self.clock() - t0) * 1000)
            if chg is not None:
                d["chg"], d["vol"], d["chg_ts"] = chg, vol or {}, self.clock()

    def _fail(self, venue: str, e: Exception) -> None:
        with self._lock:
            d = self._data.setdefault(venue, {"prices": {}, "chg": {}, "vol": {}, "errors": 0, "ts": 0.0})
            d["errors"] = d.get("errors", 0) + 1
        log.info("canli akis %s: %s", venue, e)

    def poll_once(self) -> None:
        """Vadesi gelen borsalari bir kez okur (yalniz abone varken cagrilir)."""
        now = self.clock()
        venues = {self.primary} | set(self._needed() or ())
        for v in sorted(venues):
            every = PRIMARY_EVERY if v == self.primary else OTHER_EVERY
            if now - self._last.get(v, -1e9) < every - 0.05:
                continue
            self._last[v] = now
            t0 = self.clock()
            try:
                ex = self._client(v)
                if v == "binance":
                    need_chg = now - self._last.get("binance:24h", -1e9) >= CHANGE_EVERY - 0.05
                    if need_chg:
                        self._last["binance:24h"] = now
                        self._count("binance:ticker/24hr")
                        rows = parse_binance_24h(ex.fapiPublicGetTicker24hr())
                        self._store(v, {s: r["last"] for s, r in rows.items() if r["last"]}, t0,
                                    {s: r["change_pct"] for s, r in rows.items()},
                                    {s: r["quote_volume"] for s, r in rows.items()})
                    else:
                        self._count("binance:ticker/price")
                        self._store(v, parse_binance_price(ex.fapiPublicGetTickerPrice()), t0)
                elif v == "bybit":
                    self._count("bybit:tickers")
                    rows = parse_bybit(ex.publicGetV5MarketTickers({"category": "linear"}))
                    self._store(v, {s: r["last"] for s, r in rows.items() if r["last"]}, t0,
                                {s: r["change_pct"] for s, r in rows.items()},
                                {s: r["quote_volume"] for s, r in rows.items()})
                elif v == "okx":
                    self._count("okx:tickers")
                    rows = parse_okx(ex.publicGetMarketTickers({"instType": "SWAP"}))
                    self._store(v, {s: r["last"] for s, r in rows.items() if r["last"]}, t0,
                                {s: r["change_pct"] for s, r in rows.items()}, {})
            except Exception as e:  # noqa: BLE001
                self._fail(v, e)

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self.active:
                self._wake.clear()
                self._wake.wait(30)   # abone yok: borsaya istek yok
                continue
            self.poll_once()
            self._stop.wait(0.5)

    def start(self) -> "LiveFeed":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="panel-live", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

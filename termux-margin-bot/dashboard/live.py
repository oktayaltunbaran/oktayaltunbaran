"""Panel canli fiyat akisi (H1, docs/PANEL_HIZ_PROMPT.md).

Tek bir arka plan is parcacigi, YALNIZ panel ekrani acikken (abone varsa) borsalarin hafif fiyat uclarini
okur ve son degeri bellekte tutar; /api/stream bunu 2 sn'de bir istemciye iter.

- Kendi ccxt istemcileri (botun ve panel API'sinin istemcilerine dokunmaz, kilit paylasmaz).
- ccxt'nin birlesik ayristirmasi yok: ham uclar (Binance ticker/price agirlik 2, Bybit/OKX tickers) +
  sozluk donusumu; telefonda yuzlerce coin icin milisaniyeler.
- Abone yokken borsaya hic istek atilmaz. Hata: son iyi deger yasiyla kalir (uydurulmaz), hata sayilir.

H2: ana borsa Binance ise ayrica herkese acik WebSocket yayini (`!miniTicker@arr`, saniyede bir, yalniz degisen
coinler) okunur (`dashboard/ws.py`, saf stdlib). Yayin canliyken REST fiyat ucu hic cagrilmaz; tam liste 60 sn'de bir
24 saat ucuyla tazelenir (silinen coinler duser). Yayin koparsa REST yoklamasi kendiliginden devam eder; yeniden
baglanma artan beklemeyle. Abone yokken WebSocket de kapatilir.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, Iterable, Optional, Set

from bot.clock import elapsed

log = logging.getLogger(__name__)

PRIMARY_EVERY = 2.0     # ana borsa (EXEC_EXCHANGE) fiyat ucu
OTHER_EVERY = 4.0       # diger borsalar: yalniz gerekiyorsa
CHANGE_EVERY = 30.0     # 24 saatlik degisim % listesi (Binance agirlik 40)
MAX_AGE = 15.0          # bundan eski fiyat "taze" sayilmaz
WS_FRESH = 5.0          # son WebSocket mesaji bundan yeniyse yayin "canli"
RESYNC_EVERY = 60.0     # yayin canliyken tam liste tazeleme (24 saat ucu, agirlik 40)
WS_BACKOFF_MAX = 60.0
WS_SILENT = 15.0        # baglanti bu kadar sn veri getirmezse kopar (ilk baglantida siradaki adres denenir)
# Binance USD-M herkese acik piyasa yayini; ilki reddedilirse sonraki denenir (adres degisikligine karsi)
BINANCE_WS_URLS = ("wss://fstream.binance.com/market/ws/!miniTicker@arr",
                   "wss://fstream.binance.com/ws/!miniTicker@arr")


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
        last, op, vb = _f(r.get("last")), _f(r.get("open24h")), _f(r.get("volCcy24h"))
        # vadelide volCcy24h taban para birimi cinsinden: USDT hacmi ~ taban hacim x son fiyat
        out[f"{parts[0]}/USDT"] = {"last": last, "change_pct": ((last / op - 1) * 100) if last and op else None,
                                   "quote_volume": (vb * last) if vb and last else None}
    return out


def parse_binance_mini(msg: Any) -> Dict[str, Dict[str, Optional[float]]]:
    """!miniTicker@arr mesaji (liste ya da tek nesne) -> sym -> {last, change_pct, quote_volume}."""
    rows = msg if isinstance(msg, list) else [msg] if isinstance(msg, dict) else []
    out = {}
    for r in rows:
        if not isinstance(r, dict) or r.get("e") not in (None, "24hrMiniTicker"):
            continue
        s = _usdt_base(str(r.get("s", "")))
        last, op = _f(r.get("c")), _f(r.get("o"))
        if s and last:
            out[s] = {"last": last, "change_pct": ((last / op - 1) * 100) if op else None, "quote_volume": _f(r.get("q"))}
    return out


def _default_ws(url: str):
    from .ws import WebSocket
    return WebSocket.connect(url, timeout=10)


def _default_client(name: str):
    from bot.exchanges import make_client
    return make_client(name, "swap")


class LiveFeed:
    """Abone varken calisan fiyat akisi. snapshot()/price() is parcacigi guvenli."""

    def __init__(self, primary: str = "binance", client_factory: Callable[[str], Any] = _default_client,
                 needed_venues: Callable[[], Set[str]] = lambda: set(), clock: Callable[[], float] = time.time,
                 ws_urls: Optional[Iterable[str]] = None, ws_factory: Callable[[str], Any] = _default_ws):
        self.primary = primary
        self._factory = client_factory
        self._clients: Dict[str, Any] = {}
        self._needed = needed_venues
        self.clock = clock
        self._lock = threading.Lock()
        self._subs: Dict[int, Set[str]] = {}
        self._lease_until = 0.0
        self._extra: Dict[str, float] = {}   # borsa -> kira sonu (Piyasalar: uc borsanin tam listesi)   # panel ucu istegiyle kisa sureli calisma (akis baglanmadan acilan ekranlar)
        self._next_sub = 0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        # venue -> {"ts", "rtt_ms", "prices": {sym: last}, "chg": {sym: pct}, "vol": {sym: qv}, "errors": n}
        self._data: Dict[str, Dict[str, Any]] = {}
        self._last: Dict[str, float] = {}
        self.calls: Dict[str, int] = {}   # uc -> sayi (agirlik butcesi testleri ve tanilama)
        self.ws_urls = tuple(BINANCE_WS_URLS if ws_urls is None and primary == "binance" else (ws_urls or ()))
        self._ws_factory = ws_factory
        self._ws_wake = threading.Event()
        self._ws_thread: Optional[threading.Thread] = None
        self._ws_got = False
        self.ws = {"state": "kapali", "url": None, "last": 0.0, "msgs": 0, "connects": 0, "errors": 0, "error": None}

    # ---------------------------------------------------------------- abonelik
    def subscribe(self, watch: Iterable[str] = ()) -> int:
        with self._lock:
            self._next_sub += 1
            self._subs[self._next_sub] = set(watch)
            sid = self._next_sub
        self._wake.set()
        self._ws_wake.set()
        return sid

    def unsubscribe(self, sid: int) -> None:
        with self._lock:
            self._subs.pop(sid, None)

    def lease(self, seconds: float = 30.0, venues: Iterable[str] = ()) -> None:
        """Abone olmadan kisa sure calis: ekran SSE baglanmadan yuklenirken fiyati akistan versin.
        venues: kira suresince ayrica okunacak borsalar (yalniz bilinen uc borsa)."""
        with self._lock:
            until = self.clock() + seconds
            self._lease_until = max(self._lease_until, until)
            for v in venues:
                if v in ("binance", "bybit", "okx"):
                    self._extra[v] = max(self._extra.get(v, 0.0), until)
        self._wake.set()
        self._ws_wake.set()

    def wait_fresh(self, timeout: float = 3.0, venue: Optional[str] = None) -> bool:
        """Akis tazelenene kadar bekler (gercek zaman; yalniz panel istek is parcacigindan)."""
        end = time.time() + timeout
        while not self._stop.is_set():
            if self.fresh(venue):
                return True
            if time.time() >= end:
                return False
            time.sleep(0.05)
        return False

    @property
    def active(self) -> bool:
        with self._lock:
            return bool(self._subs) or self.clock() < self._lease_until

    # ---------------------------------------------------------------- veri
    def _age(self, ts: float) -> float:
        """Gecen sure (sn). Telefon saati geri alindiysa sonsuz: eski fiyat 'taze' sayilmaz, yoklama durmaz."""
        return elapsed(ts, self.clock())

    def price(self, symbol: str, venue: Optional[str] = None, max_age: float = MAX_AGE):
        """(son_fiyat, olcum_ms, borsa) ya da None. Once istenen borsa, sonra ana borsa, sonra digerleri."""
        with self._lock:
            order = [v for v in (venue, self.primary) if v] + [v for v in self._data if v not in (venue, self.primary)]
            for v in order:
                d = self._data.get(v)
                if d and self._age(d["ts"]) <= max_age and symbol in d["prices"]:
                    return d["prices"][symbol], int(d["ts"] * 1000), v
        return None

    def fresh(self, venue: Optional[str] = None, max_age: float = MAX_AGE) -> bool:
        """Borsanin (varsayilan ana borsa) son basarili okumasi taze mi?"""
        with self._lock:
            d = self._data.get(venue or self.primary)
            return bool(d and d["prices"] and self._age(d["ts"]) <= max_age)

    def tickers(self, venue: str, max_age: float = MAX_AGE) -> Optional[Dict[str, Dict[str, Any]]]:
        """ccxt fetch_tickers bicimi ({'BTC/USDT:USDT': {last, percentage, quoteVolume}}); taze degilse None."""
        with self._lock:
            d = self._data.get(venue)
            if not d or not d["prices"] or self._age(d["ts"]) > max_age or self._age(d.get("chg_ts", 0)) > 90:
                return None
            return {f"{s}:USDT": {"last": p, "percentage": d["chg"].get(s), "quoteVolume": d["vol"].get(s)}
                    for s, p in d["prices"].items()}

    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            out = {v: {"ts": d["ts"], "rtt_ms": d.get("rtt_ms"), "n": len(d["prices"]), "errors": d.get("errors", 0)}
                   for v, d in self._data.items()}
            if self.ws_urls and self.primary in out:
                w = self.ws
                out[self.primary]["ws"] = {"state": "canli" if self._ws_live_locked() else w["state"],
                                           "age_s": round(self.clock() - w["last"], 1) if w["last"] else None,
                                           "msgs": w["msgs"], "connects": w["connects"], "errors": w["errors"]}
            return out

    def _ws_live_locked(self) -> bool:
        return bool(self.ws["last"]) and self._age(self.ws["last"]) <= WS_FRESH

    def ws_live(self) -> bool:
        with self._lock:
            return self._ws_live_locked()

    def changes(self, venue: Optional[str] = None, max_age: float = 90.0) -> Dict[str, Dict[str, Optional[float]]]:
        """24 saatlik degisim/hacim (sym -> {change_pct, quote_volume}); bayatsa bos."""
        with self._lock:
            d = self._data.get(venue or self.primary)
            if not d or self._age(d.get("chg_ts", 0)) > max_age:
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
        with self._lock:
            extra = {v for v, t in self._extra.items() if now < t}
        venues = {self.primary} | set(self._needed() or ()) | extra
        for v in sorted(venues):
            every = PRIMARY_EVERY if v == self.primary else OTHER_EVERY
            if v == self.primary and self.ws_urls and self.ws_live():
                # yayin canli: REST fiyat ucu yok; yalniz seyrek tam liste tazeleme (asagida 24 saat ucu)
                if self._age(self._last.get("binance:24h", -1e9)) < RESYNC_EVERY - 0.05:
                    continue
                self._last[v] = -1e9
            if self._age(self._last.get(v, -1e9)) < every - 0.05:
                continue
            self._last[v] = now
            t0 = self.clock()
            try:
                ex = self._client(v)
                if v == "binance":
                    need_chg = self._age(self._last.get("binance:24h", -1e9)) >= CHANGE_EVERY - 0.05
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
                                {s: r["change_pct"] for s, r in rows.items()},
                                {s: r["quote_volume"] for s, r in rows.items()})
            except Exception as e:  # noqa: BLE001
                self._fail(v, e)

    # ---------------------------------------------------------------- H2 WebSocket
    def _ws_merge(self, rows: Dict[str, Dict[str, Optional[float]]]) -> None:
        with self._lock:
            d = self._data.setdefault(self.primary, {"prices": {}, "chg": {}, "vol": {}, "errors": 0, "ts": 0.0})
            now = self.clock()
            prices = dict(d["prices"])
            chg, vol = dict(d["chg"]), dict(d["vol"])
            for s, r in rows.items():
                prices[s] = r["last"]
                chg[s], vol[s] = r["change_pct"], r["quote_volume"]
            d["prices"], d["chg"], d["vol"] = prices, chg, vol
            d["ts"] = now
            if d.get("chg_ts"):
                d["chg_ts"] = now
            self.ws["last"] = now
            self.ws["msgs"] += 1
            self._ws_got = True

    def _ws_session(self, url: str) -> None:
        """Bir baglanti: abone oldukca mesaj okur; abone gidince/durdurulunca kapatir."""
        import json
        self._ws_got = False
        ws = self._ws_factory(url)
        with self._lock:
            self.ws.update(state="bagli", url=url, error=None)
            self.ws["connects"] += 1
        self._count("binance:ws-connect")
        try:
            ws.settimeout(1.0)
            last_data = time.monotonic()
            while not self._stop.is_set() and self.active:
                # Telefonda goruldu: el sikismasi tamam ama veri hic gelmeyen adreste sonsuza kadar kalinmasin
                if time.monotonic() - last_data > WS_SILENT:
                    raise TimeoutError(f"{WS_SILENT:g} sn veri yok (sessiz bağlantı)")
                msg = ws.recv()
                if msg is None:
                    continue
                try:
                    rows = parse_binance_mini(json.loads(msg))
                except ValueError:
                    continue
                if rows:
                    last_data = time.monotonic()
                    self._ws_merge(rows)
        finally:
            ws.close()
            with self._lock:
                self.ws["state"] = "kapali"

    def _ws_run(self) -> None:
        backoff, i = 2.0, 0
        while not self._stop.is_set():
            if not self.active:
                self._ws_wake.clear()
                self._ws_wake.wait(30)   # abone yok: baglanti yok
                continue
            url = self.ws_urls[i % len(self.ws_urls)]
            try:
                self._ws_session(url)
                backoff = 2.0            # duzgun kapandi (abone gitti): bekleme sifirlanir
            except Exception as e:  # noqa: BLE001
                with self._lock:
                    self.ws.update(state="hata", error=str(e)[:120])
                    self.ws["errors"] += 1
                log.info("canli akis websocket %s: %s", url, e)
                if not self._ws_got:
                    i += 1               # bu adresten hic mesaj gelmediyse siradaki adresi dene
                self._stop.wait(backoff)
                backoff = min(backoff * 2, WS_BACKOFF_MAX)

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self.active:
                self._wake.clear()
                self._wake.wait(30)   # abone yok: borsaya istek yok
                continue
            try:
                self.poll_once()
            except Exception as e:  # noqa: BLE001 - is parcacigi olurse fiyat akisi bot kapanana kadar durur
                log.warning("canli akis yoklama: %s: %s", type(e).__name__, e)
            self._stop.wait(0.5)

    def start(self) -> "LiveFeed":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="panel-live", daemon=True)
            self._thread.start()
        if self.ws_urls and self._ws_thread is None:
            self._ws_thread = threading.Thread(target=self._ws_run, name="panel-live-ws", daemon=True)
            self._ws_thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._ws_wake.set()

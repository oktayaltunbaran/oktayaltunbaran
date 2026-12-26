"""ccxt istemci fabrikasi ve uc borsadan (Binance / OKX / Bybit) spot + vadeli
(USDT perpetual) veri toplama.

Tasarim kararlari
-----------------
* Yalnizca ccxt'nin SENKRON API'si kullanilir (aiohttp gerekmez -> Termux'ta
  C derlemesi yok).
* Her borsa/piyasa tipi icin ayri istemci: ``load_markets`` sadece gereken tipi
  indirir (mobil veri ve RAM tasarrufu: OKX/Bybit opsiyon listeleri cok buyuk).
* Birlesik semboller: spot ``BTC/USDT``, perp ``BTC/USDT:USDT``.
* Bir borsanin hata vermesi analizi durdurmaz; o borsa ``None`` doner ve
  mesajda belirtilir (kismi veri ile karar verme kurallari strategy.py'de).
"""

from __future__ import annotations

import logging
import statistics
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import ccxt

from .clock import elapsed
from .config import SUPPORTED_EXCHANGES, ExchangeKeys

log = logging.getLogger("bot.exchanges")

_COMMON = {"enableRateLimit": True, "timeout": 15_000}
# Tur mumlarinin paralel on-cekimi (kullanici onayi 23.12.2026: alim gecikmesi ortanca 11,5 dk olculdu).
# 4 kanal: ~700 coin 2-3 dk; artimli istekte Binance agirligi 1 -> tur basina ~700 agirlik (sinir 2400/dk).
PREFETCH_WORKERS = 4
PREFETCH_TTL = 600.0
MARKETS_TTL = 6 * 3600.0    # piyasa listesi ve funding araliklari bu surede bir yenilenir
RETRY_S = 600.0             # yenileme basarisizsa eldeki liste kullanilir, 10 dk sonra yeniden denenir
PAGE = {"binance": 1000, "bybit": 1000, "okx": 300}    # tek istekte istenen mum (borsa sinirlari 1500 / 1000 / 300)


def perp_symbol(spot_symbol: str) -> str:
    base, quote = spot_symbol.split("/")
    return f"{base}/{quote}:{quote}"


# Dusuk fiyatli coinler vadelide carpanla listelenir (Binance 1000PEPE, 1000000MOG, 1MBABYDOGE)
_MULT_PREFIXES = (("1000000", 1_000_000), ("1M", 1_000_000), ("100000", 100_000), ("10000", 10_000), ("1000", 1_000))
# Bybit SHIB'de carpani sona yazar: taninmazsa ayni coin iki ayri coin sayilir (hacmi bolunur, iki islem birden acilabilir)
_MULT_NAMES = {"SHIB1000": ("SHIB", 1_000)}


def split_multiplier(base: str) -> Tuple[str, int]:
    """'1000PEPE' -> ('PEPE', 1000); 'SHIB1000' -> ('SHIB', 1000); 'BTC' -> ('BTC', 1)."""
    if base in _MULT_NAMES:
        return _MULT_NAMES[base]
    for pre, m in _MULT_PREFIXES:
        if base.startswith(pre) and len(base) > len(pre) and base[len(pre)].isalpha():
            return base[len(pre):], m
    return base, 1


def resolve_perp(ex, raw_base: str, quote: str = "USDT") -> Optional[Tuple[str, int]]:
    """Borsada ham coin adi icin USDT perpetual'i bulur: ('1000PEPE/USDT', 1000) gibi."""
    markets = ex.markets or {}
    raw, _ = split_multiplier(raw_base.upper())
    names = [(raw, 1)] + [(pre + raw, m) for pre, m in _MULT_PREFIXES] + [(n, m) for n, (r, m) in _MULT_NAMES.items() if r == raw]
    for name, m in names:
        mk = markets.get(f"{name}/{quote}:{quote}")
        if mk is not None and mk.get("active", True) is not False and mk.get("linear", True) is not False:
            return f"{name}/{quote}", m
    return None


def make_client(name: str, kind: str, keys: Optional[ExchangeKeys] = None, testnet: bool = False) -> ccxt.Exchange:
    """kind: 'spot' | 'swap'."""
    if name not in SUPPORTED_EXCHANGES:
        raise ValueError(name)
    if kind not in ("spot", "swap"):
        raise ValueError(kind)
    cfg: Dict[str, Any] = dict(_COMMON)
    opts: Dict[str, Any] = {"adjustForTimeDifference": True}  # Android saati kayabilir
    if name == "binance":
        if kind == "spot":
            cls = ccxt.binance
            opts.update(defaultType="spot", fetchMarkets={"types": ["spot"]})
        else:
            cls = ccxt.binanceusdm
            opts.update(fetchMarkets={"types": ["linear"]})
    elif name == "bybit":
        cls = ccxt.bybit
        opts.update(
            defaultType="spot" if kind == "spot" else "swap",
            fetchMarkets={"types": ["spot"] if kind == "spot" else ["linear"]},
        )
    else:  # okx
        cls = ccxt.okx
        opts.update(
            defaultType="spot" if kind == "spot" else "swap",
            fetchMarkets={"types": ["spot"] if kind == "spot" else ["swap"]},
        )
    cfg["options"] = opts
    if keys is not None and keys.present:
        cfg["apiKey"] = keys.api_key
        cfg["secret"] = keys.secret
        if keys.password:
            cfg["password"] = keys.password
    ex = cls(cfg)
    # Para birimi listesi (Binance'te sapi/capital, OKX'te asset/currencies) bot icin
    # gereksiz: her load_markets'te ekstra agir istek ve ek API izni demek.
    # Bakiye/islem ayristirmasi bu liste olmadan da calisir.
    ex.has["fetchCurrencies"] = False
    if testnet:
        if name == "okx":
            ex.set_sandbox_mode(True)  # OKX demo: x-simulated-trading header
        else:
            ex.enable_demo_trading(True)  # Binance/Bybit demo trading
    return ex


def _hours(iv: Any) -> Optional[float]:
    """'4h' -> 4.0; bilinmiyorsa None."""
    if isinstance(iv, str) and iv.endswith("h"):
        try:
            h = float(iv[:-1])
            if h > 0:
                return h
        except ValueError:
            pass
    return None


def _special_intervals(ex) -> Dict[str, float]:
    """Binance oran ucu araligi vermez; 8 saatten farkli coinler ayri uctadir (fundingInfo, tek istek). Alinamazsa son
    bilinen tablo kalir. Tablo istemcinin ustunde durur: istemciler is parcaciklari arasinda paylasilmaz."""
    at, got = getattr(ex, "_funding_hours", None) or (0.0, {})
    fetch = getattr(ex, "fetch_funding_intervals", None)
    if callable(fetch) and elapsed(at) > MARKETS_TTL:
        try:
            got = {s: h for s, h in ((s, _hours(r.get("interval"))) for s, r in fetch().items()) if h}
            at = time.time()
        except Exception as e:  # noqa: BLE001
            at = time.time() - MARKETS_TTL + RETRY_S
            log.warning("funding araliklari alinamadi (%s): %s", "eski tablo" if got else "8 saat varsayiliyor", e)
        ex._funding_hours = (at, got)
    return got


def funding_8h(ex, fr: Dict[str, Any], psym: str) -> Tuple[Optional[float], float]:
    """(8 saate normalize oran, aralik saat). Botun filtresi, panel ve tarayici ayni hesabi kullanir."""
    h = _hours(fr.get("interval")) or _special_intervals(ex).get(psym, 8.0)
    rate = fr.get("fundingRate")
    return (None if rate is None else float(rate) * 8.0 / h), h


@dataclass
class ExchangeSnapshot:
    exchange: str
    spot: Optional[float] = None
    perp: Optional[float] = None
    funding_8h: Optional[float] = None  # 8 saate normalize oran (0.0001 = %0.01)
    oi_usd: Optional[float] = None
    errors: List[str] = field(default_factory=list)


@dataclass
class MarketSnapshot:
    symbol: str
    ts: int
    per_exchange: Dict[str, ExchangeSnapshot]

    def _vals(self, attr: str) -> List[float]:
        return [getattr(s, attr) for s in self.per_exchange.values() if getattr(s, attr) is not None]

    @property
    def spot_median(self) -> Optional[float]:
        v = self._vals("spot")
        return statistics.median(v) if v else None

    @property
    def perp_median(self) -> Optional[float]:
        v = self._vals("perp")
        return statistics.median(v) if v else None

    @property
    def funding_avg(self) -> Optional[float]:
        v = self._vals("funding_8h")
        return sum(v) / len(v) if v else None

    @property
    def oi_total(self) -> Optional[float]:
        v = self._vals("oi_usd")
        # Toplam OI yalnizca TUM borsalardan veri geldiyse anlamli; aksi halde
        # bir borsanin dusmesi sahte bir "OI cokusu" gibi gorunur.
        return sum(v) if len(v) == len(self.per_exchange) else None

    @property
    def basis_pct(self) -> Optional[float]:
        s, p = self.spot_median, self.perp_median
        if s and p:
            return (p - s) / s * 100
        return None

    @property
    def divergence_pct(self) -> Optional[float]:
        """Borsalar arasi en buyuk fiyat sapmasi. Spot ve perp AYRI olculur
        (spot-perp farki normal bazdir, anomali degildir); buyuk olan doner."""
        out: List[float] = []
        for attr in ("spot", "perp"):
            v = self._vals(attr)
            if len(v) >= 2:
                out.append((max(v) - min(v)) / statistics.median(v) * 100)
        return max(out) if out else None

    @property
    def sources_ok(self) -> int:
        return sum(1 for s in self.per_exchange.values() if s.perp is not None)


class MarketData:
    """Uc borsadan herkese acik (public) veriler. API anahtari gerekmez."""

    def __init__(self, exchanges=SUPPORTED_EXCHANGES):
        self.names = list(exchanges)
        self.spot: Dict[str, ccxt.Exchange] = {n: make_client(n, "spot") for n in self.names}
        self.swap: Dict[str, ccxt.Exchange] = {n: make_client(n, "swap") for n in self.names}
        self._loaded: Dict[str, float] = {}
        self._candles: Dict[tuple, List[List[float]]] = {}
        self._prefetched: Dict[tuple, float] = {}   # paralel on-cekimle tazelenmis anahtarlar (tek kullanim)
        self._prefetch_exec = None
        self._client_factory = make_client

    def _ensure(self, ex: ccxt.Exchange) -> None:
        key = f"{ex.id}:{ex.options.get('defaultType', '')}"
        if ex.markets is not None and elapsed(self._loaded.get(key, 0)) <= MARKETS_TTL:
            return
        try:
            ex.load_markets(reload=ex.markets is not None)
            self._loaded[key] = time.time()
        except Exception as e:  # noqa: BLE001
            if not ex.markets:
                raise
            # Yenileme hatasi mum/fiyat almayi durdurmasin: eldeki liste gecerli
            self._loaded[key] = time.time() - MARKETS_TTL + RETRY_S
            log.warning("%s piyasa listesi yenilenemedi, eldeki kullaniliyor: %s", key, e)

    def clock_ahead(self, exchange: str) -> Optional[float]:
        """Telefon saati borsadan kac sn ileride (eksi: geride). Istegin suresi kadar belirsizlik telefonun lehine
        sayilir. Borsa saati alinamazsa None (tur zaten ag hatasini gorur)."""
        try:
            t0 = time.time()
            srv = self.swap[exchange].fetch_time() / 1000
            t1 = time.time()
        except Exception as e:  # noqa: BLE001
            log.warning("borsa saati alinamadi: %s", e)
            return None
        return t0 - srv if t0 > srv else min(0.0, t1 - srv)

    def ohlcv(self, exchange: str, symbol: str, timeframe: str, limit: int = 1000) -> List[List[float]]:
        """Son ``limit`` mumu sayfalayarak getirir.

        EMA200'un baslangic tohumunun etkisi (1-2/201)^k ile soner: 300 mumda
        ~%37, 1000 mumda ~%0.03. Bu yuzden TradingView ile tutarli EMA200 icin
        ~1000 mum gerekir. OKX tek istekte en fazla 300 mum verdigi icin 300'luk
        sayfalar kullanilir (uc borsada da calisir)."""
        key = (exchange, symbol, timeframe)
        t = self.__dict__.get("_prefetched", {}).pop(key, None)
        cached = self._candles.get(key)
        if t is not None and elapsed(t) < PREFETCH_TTL and cached and len(cached) >= limit // 2:
            return cached[-limit:]          # bu tur paralel on-cekimle zaten tazelendi: istek yok
        ex = self.swap[exchange]
        self._ensure(ex)
        return MarketData._fetch(self, ex, exchange, symbol, timeframe, limit)  # baglanmis kopyalar da calissin

    def _fetch(self, ex: ccxt.Exchange, exchange: str, symbol: str, timeframe: str, limit: int) -> List[List[float]]:
        psym = perp_symbol(symbol)
        tf_ms = int(ex.parse_timeframe(timeframe) * 1000)
        now = ex.milliseconds()
        since = now - limit * tf_ms
        # Buyuk sayfa = ilk turda coin basina 1 istek (300'luk sayfada 4 istek; yuzlerce coinde dakikalar fark eder).
        page = PAGE.get(exchange, 300)
        key = (exchange, symbol, timeframe)
        cached = self._candles.get(key)
        out: List[List[float]] = []
        lim = page
        if cached and len(cached) >= limit // 2 and cached[-1][0] >= now - 50 * tf_ms:
            # Onbellek: yalnizca son (kapanmamis) mumdan itibaren yenilerini cek (1 istek). Kucuk limit:
            # Binance agirligi limit < 100 iken 1 (1000'de 5); yuzlerce coinde fark eder.
            out = [c for c in cached if c[0] < cached[-1][0]]
            since = cached[-1][0]
            lim = min(page, max(2, int((now - since) // tf_ms) + 3))
        got = pages(ex, exchange, psym, timeframe, since, now, page, limit // page + 3, first=lim)
        out = (out + [c for c in got if not out or c[0] > out[-1][0]])[-limit:]
        self._candles[key] = out
        self.__dict__.setdefault("_asof", {})[key] = now
        return out

    def prefetch(self, jobs, workers: int = PREFETCH_WORKERS) -> Dict[str, Any]:
        """Turun mumlarini sirayla, ``workers`` paralel kanalla onceden ceker; {sembol: Future} doner.

        Her kanalin KENDI ccxt istemcisi vardir (ccxt istemcisi is parcacigi guvenli degil; botun istemcisi
        paylasilmaz), piyasa listesi ana istemciden kopyalanir. Sonuclar ayni onbellege yazilir; sonra
        ``ohlcv`` ayni coin icin istek atmadan onbellekten doner. Hata: o coin icin normal yol (istek) calisir."""
        from concurrent.futures import ThreadPoolExecutor

        self.cancel_prefetch()
        self.__dict__.setdefault("_prefetched", {})
        self.__dict__.setdefault("_client_factory", make_client)
        jobs = list(jobs)
        for v in {j[0] for j in jobs}:
            self._ensure(self.swap[v])
        local = threading.local()

        def client(v: str) -> ccxt.Exchange:
            cl = local.__dict__.setdefault("c", {})
            if v not in cl:
                c = self._client_factory(v, "swap")
                main = self.swap[v]
                c.set_markets(main.markets, getattr(main, "currencies", None))
                cl[v] = c
            return cl[v]

        def job(v: str, sym: str, tf: str, lim: int) -> int:
            out = MarketData._fetch(self, client(v), v, sym, tf, lim)
            self._prefetched[(v, sym, tf)] = time.time()
            return len(out)

        ex = ThreadPoolExecutor(max_workers=max(1, int(workers)), thread_name_prefix="mum")
        futs = {sym: ex.submit(job, v, sym, tf, lim) for v, sym, tf, lim in jobs}
        ex.shutdown(wait=False)        # kuyruktakiler calismaya devam eder; is parcaciklari is bitince kapanir
        self._prefetch_exec = ex
        return futs

    def cancel_prefetch(self) -> None:
        """Bekleyen on-cekimleri iptal eder (kapanis / tur yarida kesildi). Calisan istek biter."""
        ex, self._prefetch_exec = self.__dict__.get("_prefetch_exec"), None
        if ex is not None:
            ex.shutdown(wait=False, cancel_futures=True)

    def snapshot(self, symbol: str) -> MarketSnapshot:
        """Tum fiyatlar botun sembol birimine olceklenir: '1000PEPE/USDT' icin spot PEPE
        fiyati x1000; OKX'te 'PEPE' perp fiyati x1000 vb. (aksi halde sahte sapma olusur)."""
        base = symbol.split("/")[0]
        raw, bot_mult = split_multiplier(base)
        out: Dict[str, ExchangeSnapshot] = {}
        for n in self.names:
            snap = ExchangeSnapshot(exchange=n)
            sp, sw = self.spot[n], self.swap[n]
            psym = perp_symbol(symbol)
            perp_raw: Optional[float] = None  # borsanin kendi birimindeki fiyat (OI dolar hesabi icin)
            try:
                self._ensure(sp)
                snap.spot = float(sp.fetch_ticker(f"{raw}/USDT")["last"]) * bot_mult
            except Exception as e:  # noqa: BLE001
                snap.errors.append(f"spot: {type(e).__name__}")
                log.warning("%s spot %s: %s", n, symbol, e)
            try:
                self._ensure(sw)
                found = resolve_perp(sw, raw)
                if found is None:
                    raise ValueError(f"{raw} perp yok")
                psym = perp_symbol(found[0])
                perp_raw = float(sw.fetch_ticker(psym)["last"])
                snap.perp = perp_raw * bot_mult / found[1]
            except Exception as e:  # noqa: BLE001
                snap.errors.append(f"perp: {type(e).__name__}")
                log.warning("%s perp %s: %s", n, psym, e)
            try:
                snap.funding_8h = funding_8h(sw, sw.fetch_funding_rate(psym), psym)[0]
            except Exception as e:  # noqa: BLE001
                snap.errors.append(f"funding: {type(e).__name__}")
                log.warning("%s funding %s: %s", n, psym, e)
            try:
                oi = sw.fetch_open_interest(psym)
                val = oi.get("openInterestValue")
                if val is None and oi.get("openInterestAmount") is not None and perp_raw:
                    csize = float(sw.market(psym).get("contractSize") or 1.0)
                    val = float(oi["openInterestAmount"]) * csize * perp_raw
                if val is not None:
                    snap.oi_usd = float(val)
            except Exception as e:  # noqa: BLE001
                snap.errors.append(f"oi: {type(e).__name__}")
                log.warning("%s OI %s: %s", n, psym, e)
            out[n] = snap
        return MarketSnapshot(symbol=symbol, ts=int(time.time() * 1000), per_exchange=out)


def pages(ex, exchange: str, psym: str, timeframe: str, since: int, now: int, page: int, max_pages: int,
          first: Optional[int] = None) -> List[List[float]]:
    """``since``'ten simdiye kadar mumlar, sayfa sayfa. Binance istenen andan sonraki ILK mumdan baslar: eksik sayfa = veri
    bitti. Bybit/OKX yalniz istenen araligi verir: coin o tarihte listelenmemisse sayfa bos/kisa gelir ama devami vardir."""
    tf_ms = int(ex.parse_timeframe(timeframe) * 1000)
    out: List[List[float]] = []
    lim = first or page
    for _ in range(max_pages):
        raw = ex.fetch_ohlcv(psym, timeframe, since=since, limit=lim)
        batch = [b for b in raw if b[0] > out[-1][0]] if out else raw
        out.extend(batch)
        end = since + lim * tf_ms                       # istenen araligin sonu
        done = len(raw) < lim and (exchange == "binance" or end >= now)
        since = int(batch[-1][0]) + tf_ms if batch else end
        if done or since > now:
            break
        lim = page
    return out


def asof(md, exchange: str, symbol: str, timeframe: str) -> Optional[int]:
    """Eldeki mumlarin istendigi an (ms). Mum kapanisi buna gore belirlenir: kapanmadan once istenen mum, sonra bakilsa da
    kesin degildir (tur mum sinirini gecerken ya da on-cekim onbellekte beklerken)."""
    return (getattr(md, "_asof", None) or {}).get((exchange, symbol, timeframe))


def closed_candles(ohlcv: List[List[float]], timeframe_ms: int, now_ms: Optional[int] = None) -> List[List[float]]:
    """Henuz kapanmamis (canli) mumu atar. Borsalar son elemanda acik mumu dondurur;
    kapanmamis mumla sinyal uretmek 'repaint' (yanlis sinyal) demektir."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    return [c for c in ohlcv if c[0] + timeframe_ms <= now_ms]

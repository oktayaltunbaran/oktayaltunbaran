"""Mobil panelin veri katmani (HTTP'den bagimsiz; FastAPI'ye gecis yalnizca sunucuyu degistirir).

Ilkeler
-------
* Her yanit ``ts`` (ms, UTC) ve ``kind`` tasir:
    real      = borsadan/servisten gelen olgusal veri
    computed  = bu veriden hesaplanan indikator/istatistik
    estimate  = strateji tahmini (plan seviyeleri, tetik)
    simulated = paper (simulasyon) islemleri
* Veri alinamazsa alan bos/None doner; ASLA uydurulmaz.
* Veritabani SALT OKUNUR acilir; islem yapan koda dokunulmaz.
* Fiyat/mum icin panelin KENDI anahtarsiz ccxt istemcisi kullanilir (botun emir
  istemcisiyle ayni nesneyi farkli is parcaciklarindan paylasmamak icin).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import ccxt

from bot import indicators as ta
from bot import fmt, views
from bot.clock import elapsed
from bot.demo import DemoAccount, DemoError
from bot.exchanges import PAGE, asof, closed_candles, funding_8h, pages, perp_symbol, resolve_perp, split_multiplier
from bot.risk import utc_day_start_ms
from bot.storage import Storage, Trade
from bot.strategy import Strategy
from bot.venues import quote_volume

log = logging.getLogger("bot.dashboard")
TF_ALLOWED = ("5m", "15m", "30m", "1h", "2h", "4h", "1d")


def now_ms() -> int:
    return int(time.time() * 1000)


def wrap(data: Any, kind: str, source: str = "") -> Dict[str, Any]:
    return {"ts": now_ms(), "kind": kind, "source": source, "data": data}


def _json(raw: Any) -> Any:
    try:
        return json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None


def _no_table(e: Exception) -> bool:
    """Bot henuz hic acilmamis: tablo yok = kayit yok. Baska veritabani hatasi (kilitli, bozuk) "acik pozisyon yok" ya da
    baslangic bakiyesi gibi GOSTERILMEZ; hata olarak doner."""
    return "no such table" in str(e)


def _age(ts: float) -> Optional[int]:
    """Verinin yasi (sn). None: telefon saati geri alinmis, yasi bilinmiyor (bayat sayilir)."""
    a = elapsed(ts)
    return int(a) if a < 1e9 else None


def _clean(seq):
    return [None if v is None else round(float(v), 10) for v in seq]


def analysis_to_dict(an) -> Dict[str, Any]:
    d: Dict[str, Any] = {
        "symbol": an.symbol, "bar_ts": an.bar_ts, "close": an.close, "bias": an.bias,
        "rsi": an.rsi, "adx": an.adx, "atr": an.atr, "atr_pct": an.atr_pct,
        "ema21": an.ema_fast, "ema50": an.ema_mid, "ema200": an.ema_slow,
        "st_line": an.st_line, "st_dir": an.st_dir,
        "checks": [[n, bool(ok)] for n, ok in an.checks], "blocks": list(an.blocks), "notes": list(an.notes),
        "signal": None, "plan": None,
    }
    if an.signal:
        s = an.signal
        d["signal"] = {"side": s.side, "entry": s.entry_ref, "sl": s.sl, "tp": s.tp or None, "sl_pct": s.sl_pct}
    if an.plan:
        p = an.plan
        d["plan"] = {"side": p.side, "trigger": p.trigger, "zone_low": p.zone_low, "zone_high": p.zone_high,
                     "entry": p.entry, "sl": p.sl, "tp": p.tp or None, "distance_pct": p.distance_pct,
                     "current_trend": p.current_trend, "waiting_for": list(p.waiting_for)}
    return d


OVERVIEW_WAIT = 0.4  # sn; verisi hic olmayan bloklar icin ilk istekte bekleme (sonra "yukleniyor", istemci yeniden ister)
FEED_WAIT = 3.0   # sn; ilk istekte canli akisin ilk fiyatini bekleme siniri (asilirsa eski yol)


class DashboardAPI:
    def __init__(self, cfg, engine: Any = None, md_factory: Optional[Callable[[], Any]] = None,
                 db_path: Optional[Path] = None):
        self.cfg = cfg
        self.engine = engine
        self.db_path = Path(db_path or (cfg.data_dir / "bot.sqlite3"))
        self._md_factory = md_factory
        self._md = None
        self._lock = threading.Lock()  # panelin ccxt istemcisi icin (ThreadingHTTPServer)
        self._cache: Dict[str, tuple] = {}
        self._key_locks: Dict[str, threading.Lock] = {}
        self._key_locks_guard = threading.Lock()
        self.strategy = Strategy(cfg)
        self.started = time.time()
        self._demo: Optional[DemoAccount] = None
        self._demo_lock = threading.Lock()
        self._px_cache: Dict[str, tuple] = {}
        self._vmap: Dict[str, str] = {}  # panelin kendi coin -> borsa tablosu (Piyasalar listesinden)
        self.feed: Any = None   # dashboard.live.LiveFeed (Dashboard baglar); abone varken taze fiyat
        self.perf: Dict[str, Any] = {}  # uc -> son 50 sure (ms); sunucu doldurur, 🩺 kartinda gosterilir

    # ---------------------------------------------------------------- yardimcilar
    @property
    def md(self):
        if self._md is None:
            if self._md_factory is not None:
                self._md = self._md_factory()
            else:
                from bot.exchanges import MarketData
                self._md = MarketData(self.cfg.data_exchanges)
        return self._md

    def _db(self) -> Optional[sqlite3.Connection]:
        if not self.db_path.exists():
            return None
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    # Panelin calistirabilecegi TUM WHERE kaliplari (sabit metin; degerler her zaman parametre).
    _WHERE = {
        "symbol": "symbol=?",
        "id": "id=?",
        "open": "status='open'",
        "closed": "status='closed'",
        "closed_since": "status='closed' AND closed_at>=?",
        "closed_mode": "status='closed' AND mode=?",
        "closed_since_mode": "status='closed' AND closed_at>=? AND mode=?",
        "open_mode": "status='open' AND mode=?",
    }
    ALL = 10 ** 9  # istatistik/risk: tum satirlar (Telegram ve risk motoru gibi; P4 F4)

    def _trades(self, which: str, args: tuple = (), limit: int = 500) -> List[Trade]:
        where = self._WHERE[which]  # bilinmeyen kalip -> KeyError (dinamik SQL yok)
        conn = self._db()
        if conn is None:
            return []
        try:
            sql = "SELECT * FROM trades WHERE " + where + " ORDER BY id DESC LIMIT ?"  # nosec B608 - sabit kalip
            rows = conn.execute(sql, (*args, int(limit))).fetchall()
            return [Storage._row_to_trade(r) for r in rows]
        except sqlite3.OperationalError as e:
            if not _no_table(e):
                raise
            return []
        finally:
            conn.close()

    def _kv(self, key: str, default: Any = None) -> Any:
        conn = self._db()
        if conn is None:
            return default
        try:
            row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
            return default if row is None else json.loads(row["value"])
        except sqlite3.OperationalError as e:
            if not _no_table(e):
                raise
            return default
        finally:
            conn.close()

    def _live(self) -> Dict[str, Any]:
        return getattr(self.engine, "live", None) or {}

    def _mode(self) -> str:
        b = getattr(self.engine, "broker", None)
        return getattr(b, "mode", self.cfg.mode)

    CACHE_KEEP_S = 900

    def _cached(self, key: str, ttl: float, fn: Callable[[], Any]) -> Any:
        """Tek ucus (single-flight): ayni anahtar icin ayni anda yalnizca BIR ag istegi yapilir;
        digerleri onu bekleyip sonucunu kullanir. Aksi halde yavas bir uc noktaya gelen her yenileme
        yeni bir istek baslatir, istekler kuyrukta birikir ve tarayicinin sunucu basina 6 baglanti
        siniri dolunca panelin hicbir sekmesi (Ayarlar dahil) veri alamaz."""
        hit = self._cache.get(key)
        if hit and elapsed(hit[0]) < ttl:
            return hit[1]
        with self._key_locks_guard:
            klock = self._key_locks.setdefault(key, threading.Lock())
        with klock:
            hit = self._cache.get(key)
            if hit and elapsed(hit[0]) < ttl:
                return hit[1]
            val = fn()
            for k in [k for k, v in list(self._cache.items()) if elapsed(v[0]) > self.CACHE_KEEP_S]:
                self._cache.pop(k, None)     # bakilan her coinin mumlari bellekte birikmesin
            self._cache[key] = (time.time(), val)
            return val

    def _symbols(self) -> List[str]:
        e = self.engine
        try:
            if e is None:
                return list(self.cfg.symbols)
            if hasattr(e, "cached_symbols"):
                return e.cached_symbols()  # ag istegi yok: panel hic beklemez
            return e.symbols()
        except Exception:  # noqa: BLE001
            return list(self.cfg.symbols)

    # ---------------------------------------------------------------- uc noktalar
    def status(self) -> Dict[str, Any]:
        c = self.cfg
        live = self._live()
        e = self.engine
        u = getattr(e, "universe", None)
        data = {
            "mode": self._mode(), "exchange": c.exec_exchange, "testnet": c.use_testnet,
            "strategy": c.strategy, "risk_mode": c.risk_mode, "timeframe": c.timeframe,
            "auto_trade": bool(self._kv("auto_trade", c.auto_trade)), "paused": bool(self._kv("paused", False)),
            "reconciled": getattr(e, "reconciled", None),
            "last_cycle_ms": live.get("last_cycle_ms"), "next_cycle_ms": getattr(e, "next_cycle_ms", None),
            "cycle_seconds": live.get("cycle_seconds"), "symbols": self._symbols(),
            "universe_source": getattr(u, "source_name", None), "universe_error": getattr(u, "last_error", None),
            "errors": list(live.get("errors", []))[-10:],
            "dashboard_uptime_s": int(time.time() - self.started),
            "vault": (e.vault_status() if hasattr(e, "vault_status")
                      else ("present" if c.vault_file.exists() else "none")),
            "fixed": {"margin": c.fixed_margin_usdt, "leverage": c.leverage, "tp_roi_pct": c.tp_roi_pct,
                      "sl_loss_usdt": c.sl_loss_usdt, "sl_roi_pct": c.sl_roi_pct} if c.fixed else None,
            "scheme": views.scheme_text(c),
        }
        return wrap(data, "real", "bot")

    def needed_venues(self) -> set:
        """Canli akisin okumasi gereken borsalar: bot coinleri + acik pozisyonlarin borsalari."""
        out = {self.cfg.exec_exchange}
        try:
            out |= {t.exchange for t in self._trades("open_mode", (self._mode(),)) if t.exchange}
            out |= {self._venue(s) for s in self._symbols()[:2000]}
        except Exception as e:  # noqa: BLE001
            log.info("akis borsalari: %s", e)
        return {v for v in out if v in ("binance", "bybit", "okx")}

    def _feed_prices(self, syms: List[str]) -> Optional[List[Dict[str, Any]]]:
        """Akis taze ise fiyat listesi borsaya gitmeden (ms). Degilse None (eski yol)."""
        f = self.feed
        if f is None:
            return None
        # Ekran akistan once acildiysa: akisi kisa sure calistir ve ilk fiyati bekle (yavas ccxt yolu yerine)
        f.lease(30.0)
        if not f.fresh(self.cfg.exec_exchange) and not f.wait_fresh(FEED_WAIT, self.cfg.exec_exchange):
            return None
        chg: Dict[str, Dict[str, Dict[str, Any]]] = {}
        rows = []
        for s in syms:
            v = self._venue(s)
            hit = f.price(s, v)
            if v not in chg:
                chg[v] = f.changes(v)
            c = chg[v].get(s) or (f.changes(hit[2]).get(s) if hit and hit[2] != v else None) or {}
            rows.append({"symbol": s, "last": hit[0] if hit else None, "change_pct": c.get("change_pct"),
                         "high": None, "low": None, "quote_volume": c.get("quote_volume"),
                         "ts": hit[1] if hit else None, "venue": hit[2] if hit else None})
        return rows

    def prices(self) -> Dict[str, Any]:
        syms = self._symbols()
        # Acik pozisyonlarin coinleri her zaman (evrenden dusse bile; P4 F2)
        syms += [t.symbol for t in self._trades("open_mode", (self._mode(),)) if t.symbol not in syms]
        fast = self._feed_prices(syms)
        if fast is not None:
            return wrap(fast, "real", f"{self.cfg.exec_exchange} vadeli · canlı akış")

        def fetch():
            # Tek istek: borsanin TUM vadeli fiyatlari (yuzlerce coin icin tek tek istek panel'i kilitliyordu).
            tick: Dict[str, Any] = {}
            try:
                with self._lock:
                    ex = self.md.swap[self.cfg.exec_exchange]
                    self.md._ensure(ex)
                    tick = ex.fetch_tickers() or {}
            except Exception as e:  # noqa: BLE001
                log.info("panel fiyat: %s", e)
            other = {}
            if any(f"{s}:USDT" not in tick for s in syms):
                # EXEC borsasinda olmayan coinler (OKX/Bybit): coklu borsa listesinden (15 sn onbellek)
                try:
                    other = {r["symbol"]: r for r in (self.perps().get("data") or [])}
                except Exception as e:  # noqa: BLE001 - eldeki fiyatlar yine de gosterilir
                    log.info("panel fiyat (diger borsalar): %s", e)
            rows = []
            for s in syms:
                t = tick.get(f"{s}:USDT")
                if t:
                    rows.append({"symbol": s, "last": t.get("last"), "change_pct": t.get("percentage"),
                                 "high": t.get("high"), "low": t.get("low"), "quote_volume": quote_volume(t) or None,
                                 "ts": t.get("timestamp")})
                else:
                    o = other.get(s) or {}  # bulunamazsa bos kalir (uydurulmaz)
                    rows.append({"symbol": s, "last": o.get("last"), "change_pct": o.get("change_pct"),
                                 "high": None, "low": None, "quote_volume": o.get("quote_volume"),
                                 "ts": None, "venue": o.get("venue")})
            return rows

        try:
            rows = self._cached("prices:" + ",".join(syms), 10, fetch)
            return wrap(rows, "real", f"{self.cfg.exec_exchange} vadeli")
        except Exception as e:  # noqa: BLE001
            return wrap([], "real", f"HATA: {type(e).__name__}")

    def _venue(self, symbol: str) -> str:
        """Coinin grafik/fiyat alinacagi borsa: botun tablosu > panelin tablosu > EXEC_EXCHANGE."""
        v = getattr(self.engine, "venues", None)
        m = getattr(v, "map", None) or {}
        return m.get(symbol) or self._vmap.get(symbol) or self.cfg.exec_exchange

    def _perp_names(self) -> Dict[str, str]:
        """Coin adi -> bilinen vadeli cift (istek atmaz): BTC -> BTC/USDT, PEPE -> 1000PEPE/USDT."""
        table = {**self._vmap, **(getattr(getattr(self.engine, "venues", None), "map", None) or {})}
        names = [s.split("/")[0] for s in table]
        return {**{split_multiplier(b)[0]: f"{b}/USDT" for b in names}, **{b: f"{b}/USDT" for b in names}}

    def _ohlcv(self, venue: str, symbol: str, tf: str, limit: int):
        """(mumlar, istendikleri an). Vadeli cifti olmayan coinde borsanin ham hatasi yerine okunur neden."""
        with self._lock:
            try:
                return self.md.ohlcv(venue, symbol, tf, limit=limit), asof(self.md, venue, symbol, tf)
            except ccxt.BadSymbol:
                b = symbol.split("/")[0]
                alt = self._perp_names().get(b, symbol).split("/")[0]
                raise ValueError(f"{b} için USDT vadeli çifti yok" + (f"; borsada {alt} adıyla var" if alt != b else "")) from None

    def perps(self) -> Dict[str, Any]:
        """Binance + OKX + Bybit'teki TUM USDT vadeli ciftler (borsa basina tek istek, 15 sn
        onbellek). Ayni coin tek satir; hacim borsalarin toplami, fiyat secilen borsadan."""
        from bot.venues import build

        def listing(tickers):
            rows = build(tickers, self.cfg.exec_exchange, 0.0, live=self.cfg.is_live)
            self._vmap = {**self._vmap, **{r.symbol: r.venue for r in rows}}   # o an ulasilamayan borsanin coinleri unutulmaz
            return {"rows": [{"symbol": r.symbol, "venue": r.venue, "last": r.last, "change_pct": r.change_pct,
                              "quote_volume": r.total_volume, "listed": sorted(r.listed)} for r in rows],
                    "ok": sorted(tickers)}

        def from_feed():
            """Canli akis uc borsada da tazeyse borsaya gitmeden (telefonda ccxt yolu 7 sn olculdu)."""
            f = self.feed
            if f is None:
                return None
            exs = list(self.cfg.data_exchanges)
            f.lease(60.0, exs)
            end = time.time() + FEED_WAIT
            tickers = {}
            for ex in exs:
                while (t := f.tickers(ex)) is None and time.time() < end:
                    time.sleep(0.05)
                if t is None:
                    return None
                tickers[ex] = t
            return {**listing(tickers), "errors": {}, "live": True}

        def fetch():
            fast = from_feed()
            if fast is not None:
                return fast
            tickers, errors = {}, {}
            for ex in self.cfg.data_exchanges:
                try:
                    with self._lock:
                        cl = self.md.swap[ex]
                        self.md._ensure(cl)
                        tickers[ex] = cl.fetch_tickers()
                except Exception as e:  # noqa: BLE001 - bir borsa duserse digerleri gosterilir
                    errors[ex] = type(e).__name__
                    log.info("panel perps %s: %s", ex, e)
            if not tickers:      # bos liste "coin yok" demek degil: ekrandaki son liste kalir, neden yazilir
                raise ConnectionError("borsalara ulaşılamadı: " + ", ".join(f"{k} ({v})" for k, v in errors.items()))
            return {**listing(tickers), "errors": errors}

        d = self._cached("perps", 3 if self.feed is not None and self.feed.active else 15, fetch)
        src = " + ".join(d["ok"]) + " vadeli" + (" · canlı akış" if d.get("live") else "") + \
            (f" · erişilemedi: {', '.join(d['errors'])}" if d["errors"] else "")
        return wrap(d["rows"], "real", src)

    def universe(self) -> Dict[str, Any]:
        u = getattr(self.engine, "universe", None)
        if u is None:
            return wrap({"top": [], "memes": []}, "real", "kapalı")
        from dataclasses import asdict
        perp = self._perp_names()       # dokununca acilacak grafik: PEPE -> 1000PEPE/USDT (bilinmiyorsa None)
        memes = []
        for m in u.memes:
            rep = u.security.get(m.id)
            d = asdict(m)
            d["chain_name"] = m.chain_name
            d["security"] = asdict(rep) if rep else None
            d["perp"] = perp.get(m.symbol)
            memes.append(d)
        return wrap({"top": [{**asdict(c), "perp": perp.get(c.symbol)} for c in u.top], "memes": memes,
                     "top_ts": int(getattr(u, "_t_top", 0) * 1000), "memes_ts": int(getattr(u, "_t_meme", 0) * 1000)},
                    "real", u.source_name)

    # ---------------------------------------------------------------- piyasa ozeti
    CG = "https://api.coingecko.com/api/v3"

    def _get_json(self, url: str) -> Any:
        if getattr(self, "_http", None) is None:
            import requests
            self._http = requests.Session()
            self._http.headers.update({"User-Agent": "termux-margin-bot/1.0", "Accept": "application/json"})
        r = self._http.get(url, timeout=15)
        r.raise_for_status()
        return r.json()

    def _block(self, key: str, ttl: float, fn: Callable[[], Any], source: str) -> Dict[str, Any]:
        """Alt blok: kendi zaman damgasi + yasi. Hata olursa ESKI veri 'stale' isaretiyle doner;
        hic veri yoksa ok=False ve hata nedeni (asla uydurma veri yok)."""
        self._block_refresh(key, ttl, fn)
        return self._block_view(key, ttl, source)

    def _block_bg(self, key: str, ttl: float, fn: Callable[[], Any]) -> Optional[threading.Thread]:
        """Tazeleme vadesi geldiyse arka planda baslatir (ayni blok icin tek ucus); is parcacigini doner."""
        guard = self.__dict__.setdefault("_bg_guard", threading.Lock())
        running = self.__dict__.setdefault("_bg_running", {})
        with guard:
            th = running.get(key)
            if th is not None and th.is_alive():
                return th
            if not self._block_due(key, ttl):
                return None

            def job():
                try:
                    self._block_refresh(key, ttl, fn)
                finally:
                    with guard:
                        running.pop(key, None)
            th = threading.Thread(target=job, name=f"panel-{key}", daemon=True)
            running[key] = th
        th.start()
        return th

    def _block_due(self, key: str, ttl: float) -> bool:
        blocks = self.__dict__.setdefault("_blocks", {})
        hit = blocks.get(key)
        if hit is None:
            return elapsed(blocks.get("_fail:" + key, 0)) >= 60
        return elapsed(hit["fetched"]) >= ttl and elapsed(hit.get("fetched_try", 0)) >= 60  # hatadan sonra 1 dk bekle

    def _block_refresh(self, key: str, ttl: float, fn: Callable[[], Any]) -> None:
        blocks = self.__dict__.setdefault("_blocks", {})
        now = time.time()
        hit = blocks.get(key)
        if self._block_due(key, ttl):
            try:
                blocks[key] = hit = {"data": fn(), "fetched": now, "error": None}
            except Exception as e:  # noqa: BLE001
                log.info("panel %s: %s", key, e)
                if hit is None:
                    blocks["_fail:" + key] = now
                    blocks["_err:" + key] = f"{type(e).__name__}: {str(e)[:120]}"
                    return
                hit = {**hit, "error": f"{type(e).__name__}: {str(e)[:120]}"}
                blocks[key] = {**hit, "fetched_try": now}

    def _block_view(self, key: str, ttl: float, source: str, loading: bool = False) -> Dict[str, Any]:
        blocks = self.__dict__.setdefault("_blocks", {})
        hit = blocks.get(key)
        if hit is None and loading:
            return {"ok": False, "loading": True, "data": None, "ts": None, "age_s": None, "stale": False,
                    "source": source, "error": "yükleniyor…"}
        if hit is None:  # basarisiz denemeden sonra bekleme suresi
            return {"ok": False, "data": None, "ts": None, "age_s": None, "stale": False, "source": source,
                    "error": blocks.get("_err:" + key, "veri yok")}
        return {"ok": True, "data": hit["data"], "ts": int(hit["fetched"] * 1000), "age_s": _age(hit["fetched"]),
                "stale": elapsed(hit["fetched"]) > ttl * 3 or hit.get("error") is not None, "source": source, "error": hit.get("error")}

    def _cg_global(self) -> Dict[str, Any]:
        d = self._get_json(f"{self.CG}/global")["data"]
        fg = d.get("fear_and_greed_index") or {}
        return {
            "mcap": d["total_market_cap"]["usd"], "volume": d["total_volume"]["usd"],
            "mcap_change_24h": d.get("market_cap_change_percentage_24h_usd"),
            "btc_dom": d["market_cap_percentage"].get("btc"), "eth_dom": d["market_cap_percentage"].get("eth"),
            "fear_greed": {"value": fg.get("value"), "sentiment": fg.get("sentiment")} if fg else None,
            "updated_ms": int(d.get("updated_at", 0)) * 1000 or None,
        }

    def _cg_trending(self) -> List[Dict[str, Any]]:
        out = []
        for x in self._get_json(f"{self.CG}/search/trending").get("coins", [])[:10]:
            it = x.get("item") or {}
            chg = ((it.get("data") or {}).get("price_change_percentage_24h") or {}).get("usd")
            out.append({"symbol": str(it.get("symbol", "")).upper(), "name": it.get("name"),
                        "rank": it.get("market_cap_rank"), "change_24h": chg})
        return out

    def _movers(self) -> Dict[str, Any]:
        """Borsadaki TUM USDT vadeli ciftler (tek istek); 5M$ alti hacimli olanlar elenir.
        Canli akis tazeyse borsaya gitmeden akistaki 24 saat listesinden (ayni alanlar)."""
        rows = []
        f = self.feed
        chg = f.changes(self.cfg.exec_exchange) if f is not None and f.fresh(self.cfg.exec_exchange) else {}
        if chg:
            for sym, c in chg.items():
                hit = f.price(sym, self.cfg.exec_exchange)
                if c.get("change_pct") is None or not hit:
                    continue
                rows.append({"symbol": sym.split("/")[0], "last": hit[0], "change_pct": c["change_pct"],
                             "quote_volume": c.get("quote_volume") or 0})
        else:
            with self._lock:
                ex = self.md.swap[self.cfg.exec_exchange]
                self.md._ensure(ex)
                tick = ex.fetch_tickers()
            for sym, t in tick.items():
                if not sym.endswith("/USDT:USDT") or t.get("percentage") is None:
                    continue
                rows.append({"symbol": sym.split("/")[0], "last": t.get("last"), "change_pct": t["percentage"],
                             "quote_volume": quote_volume(t)})
        liquid = [r for r in rows if r["quote_volume"] >= 5e6]
        liquid.sort(key=lambda r: r["change_pct"])
        vol = sorted(rows, key=lambda r: r["quote_volume"], reverse=True)
        return {"scanned": len(rows), "liquid": len(liquid),
                "gainers": [r for r in liquid[::-1] if r["change_pct"] > 0][:6],
                "losers": [r for r in liquid if r["change_pct"] < 0][:6],
                "volume_leaders": vol[:6]}

    def _funding(self) -> Dict[str, Any]:
        with self._lock:
            ex = self.md.swap[self.cfg.exec_exchange]
            self.md._ensure(ex)
            rows = []
            for sym, f in ex.fetch_funding_rates().items():
                rate_8h, hours = funding_8h(ex, f, sym)
                if sym.endswith("/USDT:USDT") and rate_8h is not None:
                    rows.append({"symbol": sym.split("/")[0], "rate": float(f["fundingRate"]), "rate_8h": rate_8h,
                                 "interval": f"{hours:g}h"})
        rows.sort(key=lambda r: r["rate_8h"])
        avg = sum(r["rate_8h"] for r in rows) / len(rows) if rows else None
        return {"count": len(rows), "avg_8h": avg,
                "highest": [r for r in rows[::-1] if r["rate_8h"] > 0][:6],
                "lowest": [r for r in rows if r["rate_8h"] < 0][:6]}

    def _open_interest(self) -> List[Dict[str, Any]]:
        out = []
        for s in self._symbols()[:8]:
            psym = f"{s}:USDT"
            with self._lock:
                ex = self.md.swap[self.cfg.exec_exchange]
                self.md._ensure(ex)
                try:
                    oi = ex.fetch_open_interest(psym)
                except Exception as e:  # noqa: BLE001
                    log.info("panel OI %s: %s", psym, e)
                    continue
                val = oi.get("openInterestValue")
                if val is None and oi.get("openInterestAmount") is not None:
                    hit = self.feed.price(s, self.cfg.exec_exchange) if self.feed is not None else None
                    px = hit[0] if hit else (ex.fetch_ticker(psym) or {}).get("last")  # canli akis varsa istek yok
                    csize = float((ex.market(psym) or {}).get("contractSize") or 1.0)
                    val = float(oi["openInterestAmount"]) * csize * px if px else None
            out.append({"symbol": s.split("/")[0], "value_usd": val})
        return out

    def overview(self) -> Dict[str, Any]:
        """Bloklar paralel ve arka planda tazelenir: eski veri yasiyla hemen doner (bayatsa rozetli);
        hic verisi olmayan blok OVERVIEW_WAIT icinde gelmezse "yukleniyor" doner, istemci kisa sure sonra yeniden ister.
        (Telefon olcumu: sirayla 5 blok 9,8 sn.)"""
        ex = self.cfg.exec_exchange
        spec = [("global", "global", 300, self._cg_global, "CoinGecko"),
                ("trending", "trending", 600, self._cg_trending, "CoinGecko"),
                ("movers", "movers", 10 if self.feed is not None and self.feed.fresh(ex) else 60, self._movers, f"{ex} vadeli (tüm USDT çiftleri)"
                 + (" · canlı akış" if self.feed is not None and self.feed.fresh(ex) else "")),
                ("funding", "funding", 300, self._funding, f"{ex} vadeli"),
                ("open_interest", "oi", 300, self._open_interest, f"{ex} vadeli")]
        threads = [self._block_bg(key, ttl, fn) for _, key, ttl, fn, _ in spec]
        end = time.time() + OVERVIEW_WAIT
        blocks = self.__dict__.setdefault("_blocks", {})
        for (_, key, _, _, _), th in zip(spec, threads):
            if key not in blocks and th is not None:   # eski verisi olan bekletilmez
                th.join(max(0.0, end - time.time()))
        data = {name: self._block_view(key, ttl, src, loading=th is not None and th.is_alive())
                for (name, key, ttl, _, src), th in zip(spec, threads)}
        data.update({
            "liquidations": {"ok": False, "data": None, "ts": None, "age_s": None, "stale": False, "source": ex,
                             "error": "Borsalar likidasyon verisini yalnızca WebSocket akışıyla yayınlıyor; "
                                      "panelde bu akış henüz yok (sonraki modül)."},
        })
        return wrap(data, "real", "çoklu kaynak")

    # ---------------------------------------------------------------- Hyperliquid (yalniz okur)
    def hyperliquid(self) -> Dict[str, Any]:
        """Piyasalar sekmesi Hyperliquid kartlari: funding + acik pozisyon, borsalar arasi funding, balina
        pozisyonlari. Bloklar overview() gibi arka planda ve tek ucusta tazelenir; yalniz bu uc istenince
        (sekme acikken) Hyperliquid'e gidilir. Botun karar/risk motoruna girmez."""
        from . import hyperliquid as hlm
        hl = self.__dict__.get("_hl") or self.__dict__.setdefault("_hl", hlm.Client())
        blocks = self.__dict__.setdefault("_blocks", {})

        def predicted():
            liq = ((blocks.get("hl_market") or {}).get("data") or {}).get("liquid_coins")
            return hl.predicted(set(liq) if liq else None)
        spec = [("market", "hl_market", 60, hl.market, "Hyperliquid · tüm vadeli coinler"),
                ("predicted", "hl_predicted", 120, predicted, "Hyperliquid tahmini funding (Binance/Bybit/Hyperliquid)"),
                ("whales", "hl_whales", 60, lambda: hl.whales(self.cfg.data_dir), "Hyperliquid cüzdan pozisyonları")]
        threads = [self._block_bg(key, ttl, fn) for _, key, ttl, fn, _ in spec]
        end = time.time() + OVERVIEW_WAIT
        for (_, key, _, _, _), th in zip(spec, threads):
            if key not in blocks and th is not None:
                th.join(max(0.0, end - time.time()))
        data = {name: self._block_view(key, ttl, src, loading=th is not None and th.is_alive())
                for (name, key, ttl, _, src), th in zip(spec, threads)}
        return wrap(data, "real", "Hyperliquid herkese açık veri")

    # ---------------------------------------------------------------- islemler
    # ---------------------------------------------------------------- demo hesap
    def _demo_price(self, sym: str) -> float:
        hit = self._px_cache.get(sym)
        if hit and elapsed(hit[0]) < 3:
            return hit[1]
        with self._lock:
            ex = self.md.swap[self._venue(sym)]
            self.md._ensure(ex)
            px = float((ex.fetch_ticker(perp_symbol(sym)) or {}).get("last") or 0)
        self._px_cache[sym] = (time.time(), px)
        return px

    def _demo_candles(self, sym: str, n: int) -> list:
        venue = self._venue(sym)
        page = PAGE.get(venue, 300)
        with self._lock:
            ex = self.md.swap[venue]
            self.md._ensure(ex)
            now = ex.milliseconds()
            return pages(ex, venue, perp_symbol(sym), "1m", now - n * 60_000, now, page, n // page + 3, first=min(n + 1, page))

    def _demo_resolve(self, raw: str) -> Optional[str]:
        """Once EXEC_EXCHANGE (canliya gecince ayni yer), yoksa OKX/Bybit listesinden."""
        base = raw.upper().split("/")[0]
        with self._lock:
            ex = self.md.swap[self.cfg.exec_exchange]
            self.md._ensure(ex)
            found = resolve_perp(ex, base)
        if found:
            return found[0]
        if not self._vmap:
            self.perps()
        names = self._perp_names()
        return names.get(base) or names.get(split_multiplier(base)[0])

    @property
    def demo(self) -> DemoAccount:
        with self._demo_lock:
            if self._demo is None:
                q = getattr(self.engine, "panel_notices", None)  # Telegram istemcisi yalniz ana dongude kullanilir
                self._demo = DemoAccount(
                    self.cfg, self.db_path, price=self._demo_price, candles_1m=self._demo_candles,
                    resolve=self._demo_resolve, notify=q.put if q is not None else None)
            return self._demo

    def demo_state(self) -> Dict[str, Any]:
        if self.cfg.is_live:
            return wrap({"enabled": False}, "computed", "canlı modda kapalı")
        return wrap(self.demo.snapshot(), "simulated", f"demo hesap · {self.cfg.exec_exchange} fiyatları")

    def demo_action(self, action: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Demo islemleri motor kuyruguna GITMEZ (borsaya emir yok); aninda calisir."""
        try:
            d = self.demo
            if action == "demo_open":
                res = d.open(args["symbol"], args["side"], float(args["margin"]), int(args["leverage"]),
                             sl=float(args["sl"]) if args.get("sl") else None,
                             tp=float(args["tp"]) if args.get("tp") else None)
            elif action == "demo_close":
                res = d.close(int(args["pos_id"]))
            elif action == "demo_deposit":
                res = d.deposit(float(args["amount"]))
            else:
                res = {"ok": False, "message": "bilinmeyen demo işlemi"}
        except DemoError as e:
            res = {"ok": False, "message": str(e)}
        except Exception as e:  # noqa: BLE001 - ag/borsa hatasi
            log.warning("demo %s: %s", action, e)
            res = {"ok": False, "message": f"Borsa verisi alınamadı: {type(e).__name__}"}
        return wrap(res, "simulated", "demo hesap")

    def action(self, action: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Dogrulanmis islemi motorun komut kuyruguna verir (Telegram ile ayni kod yolu)."""
        if action.startswith("demo_"):
            return self.demo_action(action, args)
        e = self.engine
        if e is None or not hasattr(e, "submit"):
            return wrap({"ok": False, "message": "Bot motoru bağlı değil"}, "computed", "panel")
        res = e.submit(action, args)
        return wrap(res, "computed", "panel")

    def pending(self) -> Dict[str, Any]:
        rows = list(self._live().get("pending") or [])
        return wrap({"pending": rows, "auto_trade": bool(self._kv("auto_trade", self.cfg.auto_trade)),
                     "paused": bool(self._kv("paused", False)), "mode": self._mode(),
                     "confirm_timeout_min": self.cfg.confirm_timeout_min},
                    "computed", "bot")

    def scanner(self) -> Dict[str, Any]:
        sc = getattr(self.engine, "scanner", None)
        if sc is None:
            return wrap({"enabled": False}, "computed", "kapalı")
        lt = sc.latest
        c = self.cfg
        at = lt["ts"] / 1000 if lt.get("ts") else None
        stale = at is not None and elapsed(at) > c.scan_interval_min * 60 * 2.5
        data = {**lt, "enabled": True, "running": sc.running_scan, "age_s": _age(at) if at else None, "stale": stale,
                "config": {"interval_min": c.scan_interval_min, "timeframe": c.scan_timeframe,
                           "min_volume": c.scan_min_volume_usd, "max_pairs": c.scan_max_pairs,
                           "watchlist": c.scan_watchlist, "alert_min_score": c.scan_alert_min_score}}
        return wrap(data, "computed", lt.get("source") or c.exec_exchange)

    def scorecard(self) -> Dict[str, Any]:
        from scanner import scorecard as sc
        cost = (2 * self.cfg.fee_rate + self.cfg.slippage_pct / 100) * 100
        conn = self._db()
        if conn is None:
            rep = sc.report(sqlite3.connect(":memory:"), cost)
        else:
            try:
                rep = sc.report(conn, cost)
            finally:
                conn.close()
        return wrap(rep, "computed", "tarayıcı kayıtları + borsa fiyatları")

    # ------------------------------------------------------------------ H1 canli akis
    def db_signature(self) -> str:
        """Islem tablosu degisince degisen kisa imza (yeni/kapanan islem, hedef/stop guncellemesi)."""
        conn = self._db()
        if conn is None:
            return ""
        try:
            r = conn.execute("SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(MAX(closed_at),0), "
                             "COALESCE(SUM(CASE WHEN status='open' THEN 1 ELSE 0 END),0), "
                             "COALESCE(SUM(CASE WHEN status='open' THEN tp+sl ELSE 0 END),0) FROM trades").fetchone()
        finally:
            conn.close()
        pend = len(getattr(self.engine, "pending", None) or {})
        return f"{r[0]}:{r[1]}:{r[2]}:{r[3]}:{round(r[4], 8)}:{pend}"

    def stream_tick(self, watch: List[str]) -> Dict[str, Any]:
        """/api/stream icin tek olay: pozisyon fiyat/K-Z (Telegram ile ayni formul: views.position_rows),
        toplam, bakiye, izlenen coin fiyatlari ve DB imzasi. Fiyat yoksa None (uydurulmaz)."""
        mode = self._mode()
        f = self.feed
        trades = self._trades("open_mode", (mode,), self.ALL)

        def px(sym: str, venue: Optional[str] = None) -> Optional[float]:
            hit = f.price(sym, venue) if f is not None else None
            return hit[0] if hit else None
        marks = {t.symbol: px(t.symbol, t.exchange) for t in trades}   # islemin borsasindan
        rows = views.position_rows(trades, marks.get, self.cfg.leverage,
                                   fee_rate=self.cfg.fee_rate, slip_pct=self.cfg.slippage_pct)
        known = [r["upnl"] for r in rows if r["upnl"] is not None]
        eq = float(self._kv("paper_equity", self.cfg.paper_start_equity)) if mode == "paper" else self._live().get("equity")
        wp = {}
        for b in watch:
            s = f"{b}/USDT"
            hit = f.price(s, self._venue(s)) if f is not None else None
            c = (f.changes(hit[2]).get(s) if (f is not None and hit) else None) or {}
            wp[b] = {"last": hit[0], "ts": hit[1], "venue": hit[2], "change_pct": c.get("change_pct")} if hit else None
        return {"ts": now_ms(), "mode": mode,
                "positions": [{"id": r["id"], "symbol": r["symbol"], "mark": r["mark"], "upnl": r["upnl"],
                               "upnl_net": r["upnl_net"], "stop_dist_pct": r["stop_dist_pct"], "r_net": r["r_net"],
                               "liq_dist_pct": r["liq_dist_pct"], "roi_pct": r["roi_pct"], "roi_net_pct": r["roi_net_pct"]}
                              for r in rows],
                "unrealized": sum(known) if len(known) == len(rows) else None, "equity": eq,
                "open_net": views.open_summary(rows)["net"],
                "prices": wp, "sig": self.db_signature(),
                "feed": f.snapshot() if f is not None else {}}

    # ------------------------------------------------------------------ P6 esitlik bekcisi
    PARITY_KINDS = ("int", "usd", "money", "num0", "pf")

    @staticmethod
    def parity_text(kind: str, v: Any) -> str:
        """Telegram metnindeki bicim (bot/fmt.py); panel JS ayni kurali TRF ile uygular (fmt.js)."""
        if kind == "int":
            return "—" if v is None else str(int(v))
        if kind == "pf":
            return "— (kayıp yok)" if v is None else fmt.num(v)
        if kind == "num0":
            return fmt.num(v, 0)
        return fmt.usd(v) if kind == "usd" else fmt.money(v)

    def diag(self) -> Dict[str, Any]:
        """'Telegram ile ayni mi?': Telegram'in kod yolu (bot Storage sorgulari + views + fmt) ile panel API'sinin
        sayilarini yan yana koyar. Yalniz okur; islem, bildirim veya yazma yapmaz."""
        mode = self._mode()
        conn = self._db()
        if conn is None:
            return wrap({"parity": [], "all_same": None, "mode": mode}, "computed", "veritabanı yok")
        try:
            st = Storage.reader(conn)
            open_n = len([t for t in st.open_trades() if t.mode == mode])          # /durum, /pozisyon
            s = views.stats(st.closed_trades(0, mode=mode))                         # /rapor
            day = views.day_pnl(st.closed_trades(utc_day_start_ms(), mode=mode))    # /durum "Bugun"
            reset = int(st.get("streak_reset_ms", 0) or 0)
            streak = views.loss_streak(st.closed_trades(reset, mode=mode))         # risk motoru (guards)
            eq = float(st.get("paper_equity", self.cfg.paper_start_equity)) if mode == "paper" else None
        finally:
            conn.close()
        hs = self.history()["data"]["stats"]
        rk = self.risk()["data"]
        pos = self.positions()["data"]
        rows = [
            ("open_positions", "Açık pozisyon", "int", open_n, len(pos)),
            ("trades", "Kapanan işlem", "int", s["trades"], hs["trades"]),
            ("net", "Net K/Z (USDT)", "usd", s["net"], hs["net"]),
            ("win_rate", "İsabet %", "num0", s["win_rate"], hs["win_rate"]),
            ("profit_factor", "Kâr faktörü", "pf", s["profit_factor"], hs["profit_factor"]),
            ("max_dd", "Maks. düşüş (USDT)", "money", s["max_dd"], hs["max_dd"]),
            ("avg_r", "Ortalama R", "usd", s["avg_r"], hs["avg_r"]),
            ("day_pnl", "Bugünkü K/Z (USDT)", "usd", day, rk["day_pnl"]),
            ("loss_streak", "Üst üste kayıp", "int", streak, rk["loss_streak"]),
        ]
        if mode == "paper":
            rows.append(("equity", "Bakiye (USDT)", "money", eq, rk["equity"]))
        items = []
        for key, label, kind, tg, pn in rows:
            t, p = self.parity_text(kind, tg), self.parity_text(kind, pn)
            items.append({"key": key, "label": label, "kind": kind, "telegram": t, "panel": pn, "panel_text": p,
                          "same": t == p})
        note = None if mode == "paper" else "Canlı bakiye Telegram'da borsadan anlık okunur; burada karşılaştırılmaz."
        perf = []
        for name, ds in sorted(self.perf.items()):
            ds = list(ds)
            if ds:
                perf.append({"name": name, "last": ds[-1], "avg": round(sum(ds) / len(ds), 1), "max": max(ds), "n": len(ds)})
        return wrap({"parity": items, "all_same": all(i["same"] for i in items), "mode": mode, "note": note,
                     "perf": perf, "feed": self.feed.snapshot() if self.feed is not None else {},
                     "feed_active": bool(self.feed is not None and self.feed.active)},
                    "computed", "Telegram hesabı × panel")

    def experiment(self) -> Dict[str, Any]:
        """Sema deneyi: gercek paper (kullanici semasi) ve golge Supertrend, ayni sinyaller."""
        from bot import shadow
        if self.cfg.is_live:
            return wrap({"live": True, "active": False, "since": None, "rows": []}, "simulated", "şema deneyi")
        conn = self._db()
        if conn is None:
            rep = {"active": False, "since": None, "rows": []}
        else:
            try:
                rep = shadow.report(conn, mode="paper")
            finally:
                conn.close()
        return wrap({"live": False, **rep}, "simulated", "simülasyon işlemleri + gölge Supertrend")

    def portfolio(self) -> Dict[str, Any]:
        mode = self._mode()
        pos = self.positions()["data"]
        hist = self.history()["data"]["stats"]
        if mode == "paper":
            equity = float(self._kv("paper_equity", self.cfg.paper_start_equity))
        else:
            equity = self._live().get("equity")
        used = sum((p["notional"] or 0) / self.cfg.leverage for p in pos)
        upnl_known = [p["upnl"] for p in pos if p["upnl"] is not None]
        data = {
            "equity": equity,
            "available": (equity - used) if equity is not None else None,
            "used_margin": used,
            "realized": hist["net"], "unrealized": sum(upnl_known) if upnl_known else (0.0 if not pos else None),
            "day": hist["day"], "week": hist["week"], "month": hist["month"],
            "open_positions": len(pos), "open_summary": views.open_summary(pos), "available_is_estimate": mode != "paper",
            # paper: DB'deki deger her zaman guncel; canli: son olcum zamani (bayatsa panel rozet gosterir; F6)
            "equity_ts": now_ms() if mode == "paper" else self._live().get("equity_ts"),
        }
        return wrap(data, "simulated" if mode == "paper" else "real", mode)

    def candles(self, symbol: str, tf: str = "2h", limit: int = 300) -> Dict[str, Any]:
        if tf not in TF_ALLOWED:
            raise ValueError("geçersiz zaman dilimi")
        symbol = symbol.upper()
        if "/" not in symbol:
            symbol += "/USDT"
        limit = max(50, min(int(limit), 1000))

        venue, n = self._venue(symbol), max(limit, 400)
        raw, at = self._cached(f"c:{venue}:{symbol}:{tf}:{n}", 20, lambda: self._ohlcv(venue, symbol, tf, n))
        h = [c[2] for c in raw]
        lo = [c[3] for c in raw]
        cl = [c[4] for c in raw]
        vol = [c[5] for c in raw]
        stl, std = ta.supertrend(h, lo, cl, self.cfg.st_len, self.cfg.st_mult)
        mid, up, dn = ta.bollinger(cl, 20, 2.0)
        ind = {
            "ema20": ta.ema(cl, 20), "ema50": ta.ema(cl, 50), "ema100": ta.ema(cl, 100), "ema200": ta.ema(cl, 200),
            "bb_up": up, "bb_mid": mid, "bb_dn": dn, "st_line": stl, "st_dir": std, "rsi": ta.rsi(cl, 14),
            "vwap": vwap_daily(raw),
        }
        cut = len(raw) - limit
        out_c = [{"t": c[0], "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": c[5]} for c in raw[cut:]]
        out_i = {k: (_clean(v[cut:]) if k != "st_dir" else v[cut:]) for k, v in ind.items()}
        # Bu sembolde botun islemleri (grafik isaretleri)
        mode = self._mode()
        trades = [t for t in self._trades("symbol", (symbol,), 50) if t.mode == mode]
        marks = []
        for t in trades:
            marks.append({"t": t.opened_at, "type": "entry", "side": t.side, "price": t.entry_price, "id": t.id})
            if t.closed_at:
                marks.append({"t": t.closed_at, "type": "exit", "side": t.side, "price": t.exit_price,
                              "pnl": t.pnl_usdt, "reason": t.exit_reason, "id": t.id})
        closed_n = len(closed_candles(raw, int(self.md.swap[venue].parse_timeframe(tf) * 1000), at))
        return wrap({"symbol": symbol, "tf": tf, "candles": out_c, "ind": out_i, "marks": marks,
                     "live_bar_open": closed_n < len(raw), "volumes": vol[cut:], "venue": venue,
                     "open": [{"id": t.id, "side": t.side, "entry": t.entry_price, "sl": t.sl, "tp": t.tp or None}
                              for t in trades if t.status == "open"]},
                    "real", f"{venue} vadeli")

    def analysis(self, symbol: str) -> Dict[str, Any]:
        symbol = symbol.upper()
        if "/" not in symbol:
            symbol += "/USDT"
        venue = self._venue(symbol)
        raw, at = self._ohlcv(venue, symbol, self.cfg.timeframe, 1000)
        an = self.strategy.analyze(symbol, closed_candles(raw, self.cfg.timeframe_ms, at), None, None,
                                   require_market=False)
        d = analysis_to_dict(an)
        d["note"] = ("Piyasa filtreleri (funding/baz/sapma) panel analizinde uygulanmaz; "
                     "bot sinyal anında 3 borsadan kontrol eder.")
        return wrap(d, "computed", f"{venue} {self.cfg.timeframe} kapanmış mumlar")

    def signals(self) -> Dict[str, Any]:
        live = self._live()
        current = [v for v in (live.get("analyses") or {}).values()]
        conn = self._db()
        log_rows = []
        if conn is not None:
            try:
                for r in conn.execute("SELECT ts,symbol,side,action,detail FROM signals "
                                      "WHERE action != 'analyzed' ORDER BY id DESC LIMIT 60"):
                    log_rows.append({"ts": r["ts"], "symbol": r["symbol"], "side": r["side"], "action": r["action"],
                                     "text": fmt.action_text(r["action"], _json(r["detail"]))})
            except sqlite3.OperationalError as e:
                if not _no_table(e):
                    raise
            finally:
                conn.close()
        current.sort(key=lambda a: (a.get("signal") is None, a.get("symbol")))
        return wrap({"current": current, "log": log_rows, "cycle_ms": live.get("last_cycle_ms")},
                    "computed", "bot analizleri")

    WATCH_N = 8  # ana sayfada canli izlenen en yakin tetik sayisi (akis butcesi: izleme listesi <= 40)

    def watch(self) -> Dict[str, Any]:
        """Ana sayfa 'Takip: giris seviyeleri': botun son taramasinda her coin icin hesapladigi BIR SONRAKI
        Supertrend tetigi (Strategy._st_plan). Yalniz tetigi kalan coinler (EMA200 sarti tamam, tahmini
        stop <= MAX_SL_PCT): fiyata en yakin WATCH_N tanesi. Tetik calisan 2s mumun kapanisinda gecerlidir ve
        o mum icinde biraz kayabilir (yaklasik). Yalniz okur, istek atmaz; tarama yoksa bos liste."""
        live = self._live()
        c = self.cfg
        tf = c.timeframe_ms
        rows = []
        for d in (live.get("analyses") or {}).values():
            p = d.get("plan")
            if d.get("signal") or not p or not p.get("trigger") or p.get("sl") is None or not d.get("close"):
                continue
            trig = float(p["trigger"])
            dist = max(abs(trig - float(p["sl"])), 0.5 * float(d.get("atr") or 0), trig * c.min_sl_pct / 100)
            sl_pct = dist / trig * 100
            rows.append({
                "symbol": d["symbol"], "venue": self._venue(d["symbol"]), "side": p["side"], "trigger": trig,
                "sl": trig - dist if p["side"] == "long" else trig + dist, "sl_pct": sl_pct,
                "wide": (not c.fixed) and sl_pct > c.max_sl_pct, "close": d["close"],
                "distance_pct": (trig - d["close"]) / d["close"] * 100, "waiting_for": list(p.get("waiting_for") or []),
                "bar_ts": d.get("bar_ts"), "closes_at": (d["bar_ts"] + 2 * tf) if d.get("bar_ts") else None,
            })
        ready = [r for r in rows if not r["waiting_for"] and not r["wide"]]
        ready.sort(key=lambda r: abs(r["distance_pct"]))
        return wrap({"rows": ready[:self.WATCH_N], "ready": len(ready), "total": len(rows),
                     "cycle_ms": live.get("last_cycle_ms"), "max_sl_pct": c.max_sl_pct, "tf_ms": tf},
                    "computed", "bot taraması (son kapanan 2s mum)")

    def positions(self) -> Dict[str, Any]:
        mode = self._mode()
        trades = self._trades("open_mode", (mode,))
        trades.sort(key=lambda t: t.id or 0)
        prices = {p["symbol"]: p["last"] for p in (self.prices()["data"] or []) if p.get("last")}
        for t in trades if self.feed is not None else ():      # islemin kendi borsasi: canli akisla ayni fiyat
            hit = self.feed.price(t.symbol, t.exchange)
            if hit:
                prices[t.symbol] = hit[0]
        rows = views.position_rows(trades, prices.get, self.cfg.leverage,
                                   fee_rate=self.cfg.fee_rate, slip_pct=self.cfg.slippage_pct)
        return wrap(rows, "simulated" if mode == "paper" else "real", mode)

    def history(self) -> Dict[str, Any]:
        mode = self._mode()
        closed = self._trades("closed_mode", (mode,), self.ALL)
        closed.sort(key=lambda t: (t.closed_at or 0, t.id or 0))
        now = now_ms()
        day0 = utc_day_start_ms(now)

        def pnl_since(ms):
            return sum(t.pnl_usdt or 0 for t in closed if (t.closed_at or 0) >= ms)

        eq, curve = 0.0, []
        for t in closed:
            eq += t.pnl_usdt or 0
            curve.append({"t": t.closed_at, "v": round(eq, 4)})
        stats = {**views.stats(closed), "day": pnl_since(day0), "week": pnl_since(now - 7 * 86_400_000),
                 "month": pnl_since(now - 30 * 86_400_000)}
        return wrap({"stats": stats, "trades": [views.closed_row(t) for t in reversed(closed[-100:])], "curve": curve,
                     "drift": views.drift_view(closed, self.cfg, mode)},
                    "simulated" if mode == "paper" else "real", mode)

    def trades(self, result: str = "", coin: str = "", days: int = 0, offset: int = 0) -> Dict[str, Any]:
        """Islemler > Gecmis: suzulmus, sayfali, gun toplamli (views.closed_page)."""
        mode = self._mode()
        return wrap(views.closed_page(self._trades("closed_mode", (mode,), self.ALL), result=result, coin=coin,
                                      days=days, offset=offset), "simulated" if mode == "paper" else "real", mode)

    def trade(self, trade_id: int) -> Dict[str, Any]:
        """Tek islemin ayrintisi (acik ya da kapanmis, yalniz gecerli mod). found=False: kayit yok."""
        mode = self._mode()
        kind = "simulated" if mode == "paper" else "real"
        t = next((x for x in self._trades("id", (trade_id,)) if x.mode == mode), None)
        if t is None:
            return wrap({"found": False}, kind, mode)
        pos = next((p for p in self.positions()["data"] if p["id"] == t.id), None) if t.status == "open" else None
        return wrap({"found": True, "status": t.status, "symbol": t.symbol, "side": t.side, "venue": t.exchange,
                     "entry": t.entry_price, "sl": t.sl, "initial_sl": t.initial_sl, "tp": t.tp or None,
                     "liq": t.liq_price, "qty": t.base_qty, "notional": t.notional_usdt, "risk": t.risk_usdt,
                     "leverage": self.cfg.leverage, "pos": pos, "rule": views.exit_rule(t),
                     "closed": views.closed_row(t) if t.status == "closed" else None, "opened_at": t.opened_at,
                     **views.trade_events(t, self.cfg.timeframe_ms)}, kind, mode)

    def health(self) -> Dict[str, Any]:
        """S1 saglik (salt okunur, ag istegi yok): Telegram /saglik ile ayni views.health_from_storage."""
        e = self.engine
        conn = self._db()
        try:
            h = views.health_from_storage(Storage.reader(conn) if conn is not None else None, self.cfg,
                                          live=self._live(), next_cycle_ms=getattr(e, "next_cycle_ms", None),
                                          mode=self._mode(), vault_locked=bool(getattr(e, "locked", False)))
        finally:
            if conn is not None:
                conn.close()
        return wrap(h, "computed", self._mode())

    DOM_TEXT = {"R1": "Bitcoin önde", "R2": "Altcoinlere akış", "R3": "Savunma", "R4": "Geniş satış", "R0": "Belirsiz"}

    def home(self) -> Dict[str, Any]:
        """Ana Sayfa: saglik + yapilacaklar + BTC/dominans durumu. Yalniz okur, ag istegi yok."""
        from bot import addon_shadow, tol_shadow
        h = self.health()["data"]
        ready: List[str] = []
        conn = self._db()
        if conn is not None:
            try:
                ready = [n for n, m in (("Kârda ek alım", addon_shadow), ("Esneme payı", tol_shadow)) if m.ready(conn)]
            finally:
                conn.close()
        st = self._kv("dom:state")
        dom = None
        if isinstance(st, dict) and st.get("regime"):
            dom = {"regime": st["regime"], "text": self.DOM_TEXT.get(st["regime"], "Belirsiz"), "btc": st.get("btc"),
                   "alt": st.get("alt"), "btc_d": st.get("btc_d"), "ts": st.get("ts"), "filter": self.cfg.dom_filter,
                   "stale": now_ms() - (st.get("ts") or 0) > self.cfg.timeframe_ms + 3_600_000}
        prog = self._live().get("cycle_progress")
        return wrap({"health": h, "dom": dom, "scanning": list(prog) if prog else None, "tf_ms": self.cfg.timeframe_ms,
                     "todo": views.todo(h, pending=len(getattr(self.engine, "pending", None) or {}),
                                        reconciled=getattr(self.engine, "reconciled", None), shadows_ready=ready)},
                    "computed", "bot")

    def settings(self) -> Dict[str, Any]:
        """Ayarlar > Botun ayarlari: views.active_settings (salt okunur; sir icermez)."""
        return wrap(views.active_settings(self.cfg), "computed", "bot ayarları")

    def shadows(self) -> Dict[str, Any]:
        """Arastirma > Golge testler: yalniz ilerleme (views.shadow_tests); getiri yok."""
        conn = self._db()
        try:
            return wrap(views.shadow_tests(conn, self.cfg), "simulated", "gölge kayıtlar")
        finally:
            if conn is not None:
                conn.close()

    def why(self, period: str = "24h") -> Dict[str, Any]:
        """'Neden islem yok?' hunisi: Telegram /neden ile ayni views.why_no_trade. Yalniz okur."""
        if period not in views.WHY_PERIODS:
            raise ValueError("geçersiz süre")

        def calc():
            conn = self._db()
            try:
                return views.why_no_trade(conn, self.cfg, period)
            finally:
                if conn is not None:
                    conn.close()
        return wrap(self._cached("why:" + period, 15, calc), "computed", "bot kayıtları")

    def risk(self) -> Dict[str, Any]:
        c = self.cfg
        mode = self._mode()
        day = self._trades("closed_since_mode", (utc_day_start_ms(), mode), self.ALL)
        reset = int(self._kv("streak_reset_ms", 0) or 0)
        streak = views.loss_streak(self._trades("closed_since_mode", (reset, mode), self.ALL))  # = risk motoru
        open_t = self._trades("open_mode", (mode,), self.ALL)
        equity = None
        if mode == "paper":
            equity = self._kv("paper_equity", c.paper_start_equity)
        else:
            equity = self._live().get("equity")
        data = {
            "equity": equity, "min_equity": c.min_equity_usdt,
            "day_pnl": views.day_pnl(day), "max_daily_loss": c.max_daily_loss_usdt,
            "loss_streak": streak, "max_streak": c.max_consecutive_losses,
            "open_positions": len(open_t), "max_positions": c.max_open_positions,
            "open_risk": sum(t.risk_usdt for t in open_t),
            "paused": bool(self._kv("paused", False)), "blocked_symbols": self._kv("blocked_symbols", []),
            "leverage": c.leverage,
            "per_trade": c.sl_loss_usdt if c.fixed else c.risk_per_trade_usdt,
        }
        return wrap(data, "computed", mode)


def vwap_daily(raw: List[List[float]]) -> List[Optional[float]]:
    """Gunluk (UTC) sifirlanan VWAP: tipik fiyat (H+L+C)/3 x hacim."""
    out: List[Optional[float]] = []
    day = None
    pv = vv = 0.0
    for c in raw:
        d = int(c[0]) // 86_400_000
        if d != day:
            day, pv, vv = d, 0.0, 0.0
        tp = (c[2] + c[3] + c[4]) / 3
        pv += tp * c[5]
        vv += c[5]
        out.append(pv / vv if vv > 0 else None)
    return out

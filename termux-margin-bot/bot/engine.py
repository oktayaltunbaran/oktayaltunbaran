"""Ana motor: zamanlayici, sinyal dongusu, onay akisi, pozisyon izleme, komutlar.

Tek is parcacikli (single-threaded) olay dongusu bilincli bir tercihtir:
yaris durumu (race condition) yoktur, Android'de dusuk kaynak kullanir ve
davranisi deterministiktir. Dongu ~5 sn'lik Telegram long-poll ile atar.
"""

from __future__ import annotations

import logging
import queue
import re
import secrets
import signal as _signal
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import ccxt

from dashboard.api import analysis_to_dict

from . import fmt, views
from .coins import RISKY, UNKNOWN, CoinUniverse
from .config import ExchangeKeys, Settings
from .exchanges import MarketData, MarketSnapshot, closed_candles, perp_symbol, resolve_perp
from .execution import ExecutionError, LiveBroker, LockedBroker, PaperBroker, UnprotectedPosition
from .risk import RiskReject, check_guards, fixed_tp_frac, implied_tp_roi, size_fixed, size_position, utc_day_start_ms
from .storage import Storage, Trade
from .strategy import Analysis, Strategy
from .telegram_api import Telegram, esc
from .watchdog import ALIVE_KEY, AliveMark, Watchdog, gap_message
from . import dominance

log = logging.getLogger("bot.engine")

COMMANDS = [
    ("durum", "Bot, bakiye ve risk durumu"),
    ("saglik", "Tek mesajda bot sagligi (yasam isareti, tur, limitler, yedek)"),
    ("neden", "Neden yeni islem yok? Son mum, 24 saat, 7 gun"),
    ("analiz", "Tum sembolleri simdi analiz et (islem acmaz)"),
    ("pozisyon", "Acik pozisyon ayrintisi"),
    ("kapat", "Acik pozisyonu piyasa fiyatindan kapat"),
    ("rapor", "Performans istatistikleri"),
    ("dur", "Yeni islem acmayi duraklat"),
    ("devam", "Duraklatmayi kaldir"),
    ("oto", "Otomatik islem: /oto ac | /oto kapat"),
    ("backtest", "Gecmis veride test: /backtest [ETH] [gun]"),
    ("panel", "Mobil panel baglantisi (telefonun tarayicisinda acin)"),
    ("tara", "Akilli tarayicinin en guclu bulgulari (/tara yenile)"),
    ("karne", "Tarayici bulgularinin 4s/24s sonraki gercek sonucu"),
    ("sapma", "Supertrend paper sonucu gecmis banda gore (K0 bekcisi)"),
    ("haftalik", "Son 7 gunun ozeti (her Pazartesi kendiliginden gelir)"),
    ("dominans", "BTC + BTC.D durumu (4 durumlu matris) ve filtre"),
    ("top30", "24s hacme gore en buyuk 30 coin"),
    ("meme", "En hacimli 30 meme coin + ag + guvenlik: /meme PEPE ayrinti"),
    ("kasa", "Sifreli API anahtari kasasinin durumu"),
    ("ayarlar", "Gecerli ayarlar"),
    ("yardim", "Komut listesi"),
]


def now_ms() -> int:
    return int(time.time() * 1000)


class Engine:
    def __init__(self, cfg: Settings, tg: Optional[Telegram] = None, md: Optional[MarketData] = None,
                 storage: Optional[Storage] = None, broker: Any = None, universe: Optional[CoinUniverse] = None):
        self.cfg = cfg
        self.storage = storage or Storage(cfg.data_dir / "bot.sqlite3")
        self.md = md or MarketData(cfg.data_exchanges)
        self.strategy = Strategy(cfg)
        self.tg = tg or Telegram(cfg.telegram_token, cfg.telegram_chat_id)
        from .vault import UnlockGuard
        self.vault_guard = UnlockGuard()
        keys = cfg.keys.get(cfg.exec_exchange)
        if broker is not None:
            self.broker = broker
        elif cfg.is_live and cfg.vault_file.exists() and not (keys and keys.present):
            self.broker = LockedBroker(cfg)  # parola panelden girilene kadar borsa islemi yok
        elif cfg.is_live:
            self.broker = LiveBroker(cfg, self.storage)
        else:
            self.broker = PaperBroker(cfg, self.md, self.storage)
        self.universe = universe or (CoinUniverse(cfg, self.storage) if cfg.coins_enabled else None)
        from .venues import Venues
        self.venues = Venues(self.md, cfg)
        if isinstance(self.broker, PaperBroker):
            self.broker.venue_of = self.venue  # simulasyon: coin hangi borsadaysa fiyat oradan
        # Sema deneyi: yalnizca paper + sabit sema; Supertrend cikisi bakiyeye dokunmadan izlenir
        # R5 (E024): ayri defterde botun GERCEK Supertrend modu (stop > MAX_SL_PCT sinyali yok sayilir)
        self.shadow = self.shadow_real = None
        from . import shadow as _shadow
        if isinstance(self.broker, PaperBroker) and _shadow.enabled_for(cfg):
            b = self.broker

            def book(name):
                return _shadow.ShadowBook(
                    cfg, self.storage, self.strategy, price=b.last_price, market_info=b.market_info, book=name,
                    candles_1m=lambda sym, since: b.ex_for(sym).fetch_ohlcv(perp_symbol(sym), "1m", since=since, limit=500))
            self.shadow = book(_shadow.BOOK_ST)
            self.shadow_real = book(_shadow.BOOK_REAL)
        # ORION D4 / E030: destek yakinligi kuralinin ileriye donuk golgesi (yalniz olcer ve yazar; islem engellemez)
        self.level_shadow_on = False
        if isinstance(self.broker, PaperBroker) and _shadow.enabled_for(cfg):
            try:
                from . import level_shadow as _lvl
                _lvl.ensure(self.storage.conn)
                self.level_shadow_on = True
            except Exception as e:  # noqa: BLE001 - golge kurulamazsa bot yine calisir
                log.warning("seviye golgesi kurulamadi: %s", e)
        # S5 / USTA U3: F1b golge defteri (+2R'de ek bacak); yalniz paper + risk modu, mum onbellegi (ag istegi yok)
        self.addon_shadow = None
        try:
            from . import addon_shadow as _addon
            if isinstance(self.broker, PaperBroker) and _addon.enabled_for(cfg):
                self.addon_shadow = _addon.AddonShadow(cfg, self.storage, _addon.cache_source(self.md, self.venue, cfg))
        except Exception as e:  # noqa: BLE001 - golge kurulamazsa bot yine calisir
            log.warning("F1b golgesi kurulamadi: %s", e)
        # E044 esneme golgesi (0,1 x ATR payi; yalniz paper + risk modu, mum onbellegi, gercek islemlere dokunmaz)
        self.tol_shadow = None
        try:
            from . import tol_shadow as _tol
            if isinstance(self.broker, PaperBroker) and _tol.enabled_for(cfg):
                from .addon_shadow import cache_source
                self.tol_shadow = _tol.TolShadow(cfg, self.storage, cache_source(self.md, self.venue, cfg))
        except Exception as e:  # noqa: BLE001 - golge kurulamazsa bot yine calisir
            log.warning("E044 esneme golgesi kurulamadi: %s", e)
        # Haftalik rapora istege bagli bolumler (S4 kancasi): golge ozetleri yalniz sayilar (erken bakis yok)
        self.weekly_extra = []
        if self.addon_shadow is not None:
            self.weekly_extra.append(Engine._weekly_addon)
        if self.tol_shadow is not None:
            self.weekly_extra.append(Engine._weekly_tol)
        self.pending: Dict[str, Dict[str, Any]] = {}
        # Kapatma menusu: {nonce: {"t": olusturma, "ids": menudeki islemler, "used": basilan tuslar}}.
        # Yalnizca en son /kapat menusu gecerli; her tus tek kullanimlik.
        self.pending_close: Dict[str, Dict[str, Any]] = {}
        self.panel_notices: "queue.Queue[str]" = queue.Queue()  # panel is parcacigindan guvenlik bildirimleri
        # Panelle paylasilan durum: yalnizca YENI nesne atanarak guncellenir (is parcacigi guvenli okuma)
        self.live: Dict[str, Any] = {"analyses": {}, "errors": [], "last_cycle_ms": None, "cycle_seconds": None,
                                     "equity": None}
        self.dashboard = None
        self.scanner = None
        self.commands: "queue.Queue[Dict[str, Any]]" = queue.Queue()  # panel -> ana dongu
        self._capture: Optional[List[str]] = None
        self._deferred: List[Dict[str, Any]] = []  # dongu sirasinda gelen, sonra islenecek komutlar
        self._quick_at = 0.0  # son tur-ici Telegram yoklamasi (monotonic)
        self._held_commands: List[Dict[str, Any]] = []  # tur sirasinda gelen acil olmayan panel komutlari
        self.reconciled = not isinstance(self.broker, LiveBroker)  # paper: uzlastirma gerekmez
        self._last_reconcile_try = 0.0
        self._last_auth_notice = 0.0
        self.running = True
        self.next_cycle_ms = 0
        self.last_monitor = 0.0
        self._last_err_notice = 0.0
        self._last_symbols: List[str] = []
        # S3 servis bekcisi: yasam isareti (meta alive_ms, <= 60 sn'de bir) + takilma bekcisi (run'da baslar)
        self.wall_ms = now_ms  # testlerde sahte saat
        self.alive = AliveMark(self.storage, lambda: self.wall_ms())
        self.watchdog: Optional[Watchdog] = None
        self.dom_http = None  # gercek BTC.D (CoinGecko) yalniz run() icinde baglanir; testler aga cikmaz

    # ------------------------------------------------------------ helpers
    @property
    def auto(self) -> bool:
        return bool(self.storage.get("auto_trade", self.cfg.auto_trade))

    @property
    def paused(self) -> bool:
        return bool(self.storage.get("paused", False))

    def notify(self, text: str, **kw) -> Optional[int]:
        if self._capture is not None:  # panel komutu suruyor: ayni mesaji panele de dondur
            self._capture.append(text)
        return self.tg.send(text, **kw)

    def notify_error(self, where: str, e: Exception) -> None:
        log.exception("%s: %s", where, e)
        errs = (self.live.get("errors") or [])[-19:] + [{"ts": now_ms(), "where": where,
                                                          "msg": f"{type(e).__name__}: {str(e)[:200]}"}]
        self.live = {**self.live, "errors": errs}
        if isinstance(e, (ccxt.AuthenticationError, ccxt.PermissionDenied, ccxt.AccountSuspended)):
            if time.time() - self._last_auth_notice > 3600:
                self._last_auth_notice = time.time()
                self.notify("🔑 <b>API anahtari reddedildi</b> "
                            f"({esc(where)}): anahtar silinmis, suresi dolmus (IP kisitlamasiz anahtarlar "
                            "14-90 gunde gecersizlesebilir) veya izinleri degismis olabilir. Yeni islem acilamaz; "
                            "acik pozisyonlarin stoplari borsada durur. Anahtari yenileyip .env'yi guncelleyin.")
            return
        if time.time() - self._last_err_notice > 600:  # en fazla 10 dk'da bir
            self._last_err_notice = time.time()
            self.notify(f"⚠️ <b>Hata</b> ({esc(where)}): <code>{esc(type(e).__name__)}: {esc(str(e)[:300])}</code>")

    def compute_next_cycle(self, t_ms: Optional[int] = None) -> int:
        t_ms = now_ms() if t_ms is None else t_ms
        tf = self.cfg.timeframe_ms
        boundary = (t_ms // tf + 1) * tf
        return boundary + self.cfg.candle_close_delay_sec * 1000

    def guards(self):
        day = self.storage.closed_trades(utc_day_start_ms(), mode=self.broker.mode)
        reset = int(self.storage.get("streak_reset_ms", 0))
        recent = self.storage.closed_trades(reset, mode=self.broker.mode)
        try:
            eq = self.broker.equity()
            self.live = {**self.live, "equity": eq, "equity_ts": now_ms()}
        except Exception as e:  # noqa: BLE001
            log.warning("equity: %s", e)
            eq = None
        return check_guards(self.cfg, day, recent, eq, self.paused), eq

    # ------------------------------------------------------------ evren
    def cached_symbols(self) -> List[str]:
        """Son hesaplanan liste; ag istegi yapmaz (panel bunu kullanir, botun ccxt istemcilerine
        baska is parcacigindan dokunulmaz)."""
        return list(self._last_symbols or self.cfg.symbols)

    def symbols(self) -> List[str]:
        syms = self._symbols_uncached()
        self._last_symbols = list(syms)
        return syms

    def _symbols_uncached(self) -> List[str]:
        """Islem/analiz listesi. SYMBOLS=TOP30: hacim listesinden borsada USDT perpetual'i
        olanlar (1000PEPE gibi carpanli adlar cozumlenir), 'Riskli' meme coinler haric."""
        if self.cfg.auto_symbols and self.cfg.volume_symbols:
            return self._volume_symbols()
        if not self.cfg.auto_symbols or self.universe is None or not self.universe.top:
            return list(self.cfg.symbols)
        ex = self.md.swap[self.cfg.exec_exchange]
        try:
            self.md._ensure(ex)
        except Exception as e:  # noqa: BLE001
            log.warning("markets: %s", e)
            return list(self.cfg.symbols)
        out: List[str] = []
        for c in self.universe.top:
            found = resolve_perp(ex, c.symbol)
            if found and found[0] not in out and self.universe.level_of(found[0]) != RISKY:
                out.append(found[0])
        return out or list(self.cfg.symbols)

    VOLUME_REFRESH_S = 1800

    def venue(self, symbol: str) -> str:
        """Coinin mum/fiyat alinacagi borsa (EXEC_EXCHANGE'de varsa her zaman orasi)."""
        return self.venues.venue(symbol)

    def _volume_symbols(self) -> List[str]:
        """SYMBOLS=VOLn / ALL: Binance+OKX+Bybit USDT vadeli ciftlerinin birlesimi; toplam 24s
        hacmi VOLUME_MIN_USD ustunde olan en hacimli n tanesi (30 dk onbellek). 'Riskli' meme
        coinler haric. Liste alinamazsa son basarili liste, o da yoksa sabit liste."""
        u = self.universe
        try:
            syms = self.venues.tradable(self.cfg.volume_min_usd, self.cfg.volume_count,
                                        exclude=(lambda x: u.level_of(x) == RISKY) if u is not None else None)
        except Exception as e:  # noqa: BLE001
            log.warning("coin listesi: %s", e)
            syms = []
        return syms or list(self.cfg.symbols)

    # ------------------------------------------------------------ analysis
    def analyze_symbol(self, symbol: str, record_oi: bool = False, with_market: bool = True):
        raw = self.md.ohlcv(self.venue(symbol), symbol, self.cfg.timeframe, limit=max(1000, self.strategy.min_bars + 10))
        candles = closed_candles(raw, self.cfg.timeframe_ms)
        if not with_market:
            # Hizli tarama: yalnizca mumlar. Sinyal cikarsa cagiran taraf piyasa verisiyle tekrar degerlendirir.
            return self.strategy.analyze(symbol, candles, None, None, require_market=False), None, None
        snap: Optional[MarketSnapshot]
        try:
            snap = self.md.snapshot(symbol)
        except Exception as e:  # noqa: BLE001
            log.warning("snapshot %s: %s", symbol, e)
            snap = None
        oi_change = None
        if snap is not None and snap.oi_total:
            prev = self.storage.prev_oi(symbol, snap.ts - self.cfg.timeframe_ms // 2)
            if prev:
                oi_change = (snap.oi_total - prev) / prev * 100
            if record_oi:
                self.storage.add_oi(symbol, snap.ts, snap.oi_total)
        an = self.strategy.analyze(symbol, candles, snap, oi_change)
        self._measure_levels(an, candles)
        return an, snap, oi_change

    def _measure_levels(self, an, candles) -> None:
        """D4 golgesi: sinyal mumunun kapanisinda bilinen seviye olculeri. Hata karari/islemi etkilemez."""
        if not self.level_shadow_on or an.signal is None:
            return
        try:
            from . import level_shadow as _lvl
            an.levels = _lvl.measure(candles, an.signal.side)
        except Exception as e:  # noqa: BLE001
            log.warning("seviye golgesi olcu %s: %s", an.symbol, e)
            an.levels = None

    def _level_record(self, an) -> None:
        if not self.level_shadow_on or an.signal is None:
            return
        try:
            from . import level_shadow as _lvl
            _lvl.record(self.storage.conn, an.symbol, an.signal.side, an.bar_ts, an.levels, now_ms())
        except Exception as e:  # noqa: BLE001 - golge hatasi gercek islemi ASLA durdurmaz
            log.warning("seviye golgesi kayit %s: %s", an.symbol, e)

    def plan_for(self, symbol: str, side: str, sl_dist: float, entry: Optional[float] = None):
        self.broker.prepare(symbol)
        mi = self.broker.market_info(symbol)
        price = entry if entry is not None else self.broker.last_price(symbol)
        d = 1 if side == "long" else -1
        sl = price - d * sl_dist
        tp = 0.0 if self.cfg.trailing else price + d * sl_dist * self.cfg.tp_r_mult
        try:
            free = self.broker.free_balance()
        except Exception as e:  # noqa: BLE001
            log.warning("free_balance: %s", e)
            free = None
        if self.cfg.fixed:
            return size_fixed(self.cfg, side, price, mi.contract_size, mi.amount_to_precision,
                              mi.min_amount, mi.min_cost, free)
        return size_position(
            self.cfg, side, price, sl, tp, mi.contract_size, mi.amount_to_precision, mi.min_amount, mi.min_cost, free
        )

    # ------------------------------------------------------------ cycle
    def run_cycle(self) -> None:
        cfg = self.cfg
        if getattr(self.broker, "reset_pending", False):
            note = self.broker.apply_pending_reset()
            if note:
                self.notify("ℹ️ " + esc(note))
        cand: List[tuple] = []
        summary: List[str] = []
        bar_close_limit = cfg.timeframe_ms // 4  # mum kapanisindan sonra en fazla 30 dk (2s icin)
        t_start = time.time()
        analyses: Dict[str, Any] = {}
        syms = self.symbols()
        syms, fast_n = self._fast_first(syms)
        net_fail = 0
        futs = self._start_prefetch(syms)
        for i, sym in enumerate(syms):
            if fast_n and i == fast_n and self.running:
                if cand and dominance.filter_rule(cfg):
                    # Dominans filtresi bu mumun TUM coinlerini ister (gecmis testle ayni tanim): hizli grubun
                    # sinyalleri tur sonunda, bu mumun BTC + BTC.D durumuyla degerlendirilir.
                    log.info("hizli giris: dominans filtresi acik, %d sinyal tur sonuna", len(cand))
                elif cand:
                    log.info("hizli giris: %d hazir coinden %d sinyal, %.1f sn", fast_n, len(cand), time.time() - t_start)
                    self._open_candidates(cand)
                    cand = []
            if self.running:
                self._wait_prefetch(futs.get(sym))
            if not self.running:
                # Kapatma istendi (sv restart / TERM): yuzlerce coinlik turu bitirmeyi bekleme; bu turda
                # bulunan ama acilmamis sinyallerin "islendi" isaretini sil ki yeniden baslatmada (hala
                # tazeyse) tekrar degerlendirilsin. Kapanirken yeni islem acilmaz.
                for an, _, _ in cand:
                    self.storage.set(f"last_bar:{an.symbol}", None)
                self.live = {**self.live, "cycle_progress": None}
                self._cancel_prefetch()
                log.info("tur %d/%d coinde durduruldu (kapatma istegi)", i, len(syms))
                return
            self.live = {**self.live, "cycle_progress": (i, len(syms))}
            self.poll_quick()
            self.process_urgent_commands()  # panelden Kapat / Tumunu kapat / Acil durdurma beklemez
            if net_fail >= 8:
                # Ag/borsa erisimi yok: yuzlerce coinde 15 sn'lik zaman asimlarini beklemek yerine
                # turu yarida birak, 2 dk sonra kaldigi yerden dene (islenen mumlar tekrar islenmez).
                self.live = {**self.live, "cycle_progress": None}
                self._cancel_prefetch()
                self.next_cycle_ms = now_ms() + 120_000
                self.notify(f"📡 Borsaya ulasilamiyor (ust uste {net_fail} ag hatasi). Tarama {i}/{len(syms)}'de "
                            "durdu; 2 dk sonra kaldigi yerden devam edecek.", silent=True)
                return
            try:
                an, snap, oi = self.analyze_symbol(sym, with_market=False)
                if an.signal is not None:  # 3 borsa verisi yalnizca sinyal varsa (istek tasarrufu)
                    an, snap, oi = self.analyze_symbol(sym, record_oi=True)
            except ValueError as e:
                if "yetersiz mum" in str(e):  # yeni listelenmis coin: EMA200 icin gecmis yok, sessizce gec
                    log.info("%s", e)
                    continue
                self.notify_error(f"analiz {sym}", e)
                continue
            except ccxt.NetworkError as e:
                net_fail += 1
                log.warning("analiz %s: %s", sym, e)
                continue
            except Exception as e:  # noqa: BLE001
                self.notify_error(f"analiz {sym}", e)
                continue
            net_fail = 0
            analyses[sym] = analysis_to_dict(an)
            self.live = {**self.live, "analyses": {**self.live.get("analyses", {}), **analyses}}
            for t in self.storage.open_trades():
                if t.symbol == sym and t.mode == self.broker.mode and t.tp <= 0:
                    self.manage_trailing(t, an)
            self._shadow_call("on_analysis", an)
            key = f"last_bar:{sym}"
            if self.storage.get(key) == an.bar_ts:
                continue  # bu mum zaten islendi (yeniden baslatma vb.)
            self.storage.set(key, an.bar_ts)
            age = now_ms() - (an.bar_ts + cfg.timeframe_ms)
            fresh = age <= bar_close_limit
            summary.append(
                f"{esc(sym)}: {fmt.px(an.close)} · {an.bias} · RSI {an.rsi:.0f} · ADX {an.adx:.0f}"
                + (f" → {fmt.side_label(an.signal.side)}" if an.signal else "")
            )
            self.storage.log_signal(sym, an.signal.side if an.signal else None, "analyzed",
                                    {"blocks": an.blocks, "checks": an.checks, "fresh": fresh})
            if an.signal and fresh:
                self._shadow_call("on_signal", an)  # ayni sinyal, golge sema (bakiyeye dokunmaz)
                self._level_record(an)  # D4: E027 tahmini sonuctan once yazilir (islem engellenmez)
            if an.signal and fresh and self._closed_during(sym, an.bar_ts):
                # Bu mumda kapanan pozisyonun ardindan ayni mumda yeniden giris yok
                # (4 yillik testte "ters yone aninda donme" sinanmadi).
                self.storage.log_signal(sym, an.signal.side, "skipped_just_closed")
            elif an.signal and fresh:
                cand.append((an, snap, oi))
            elif an.signal and not fresh:
                log.info("%s sinyali bayat (mum %ss once kapandi), atlandi", sym, age // 1000)

        if not self.running:  # son coinde gelen kapatma: yine islem acma, sinyali koru
            for an, _, _ in cand:
                self.storage.set(f"last_bar:{an.symbol}", None)
            self.live = {**self.live, "cycle_progress": None}
            return
        self.live = {**self.live, "analyses": analyses or self.live.get("analyses", {}),
                     "last_cycle_ms": now_ms(), "cycle_seconds": time.time() - t_start, "cycle_progress": None}
        if cfg.cycle_report and summary:
            self.notify("🕑 <b>2s mum kapanisi</b>\n" + "\n".join(summary), silent=True)
        self._addon_call("tick")  # F1b golge: yalniz olcer
        self._dominance_tick(syms)
        self._open_candidates(cand)
        self._tol_tick(syms)  # E044 golge: gercek islemler acildiktan SONRA, yalniz olcer

    def _fast_first(self, syms: List[str]) -> tuple:
        """G2 hizli giris (docs/orion/TETIK_PROMPT.md): tetigi hazir coinler (son tarama) one alinir; mumlari da
        once cekilir ve sinyalleri bu grup bitince hemen acilir. Kural ayni, yalniz bekleme kisalir. Yalniz paper."""
        c = self.cfg
        if not c.fast_entry or c.is_live:
            return syms, 0
        have = set(syms)
        first = [s for s in views.armed_symbols(self.live.get("analyses") or {}, c, c.fast_entry_n) if s in have]
        if not first:
            return syms, 0
        vol = self._volumes()
        if vol:   # secim yine tetige en yakin N; tarama (= acilis) sirasi hacme gore
            first.sort(key=lambda s: -vol.get(s, 0.0))
        fs = set(first)
        return first + [s for s in syms if s not in fs], len(first)

    def _volumes(self) -> Dict[str, float]:
        """ENTRY_PRIORITY=hacim iken sembol -> borsalarin toplam 24s hacmi (son evren listesi, ag istegi yok).
        adx modunda ya da liste yoksa bos (eski davranis)."""
        if self.cfg.entry_priority != "hacim":
            return {}
        return {r.symbol: r.total_volume for r in (getattr(self.venues, "rows", None) or [])}

    def _open_candidates(self, cand: List[tuple]) -> None:
        """Taze sinyalleri bos yer kadar, en guclu trend (ADX) once acar. Tur sonunda ve G2 hizli giriste."""
        if not cand:
            return
        # Elenen her sinyal kaydedilir (yalniz gunluk; karar ayni): "neden islem yok?" cevabi views.why_no_trade
        def skip(items, action, detail=None):
            for a, _, _ in items:
                self.storage.log_signal(a.symbol, a.signal.side, action, detail)
        if not self.reconciled:
            skip(cand, "skipped_unreconciled")
            self.notify("⏸ Sinyal atlandi: borsa ile uzlastirma henuz basarili olmadi (guvenli tarafta kaliniyor).",
                        silent=True)
            return
        blocked = set(self.storage.get("blocked_symbols", []))
        skip([x for x in cand if x[0].symbol in blocked], "skipped_blocked")
        cand = [x for x in cand if x[0].symbol not in blocked]
        open_now = [t for t in self.storage.open_trades() if t.mode == self.broker.mode]
        held = {t.symbol for t in open_now}
        slots = self.cfg.max_open_positions - len(open_now)
        skip([x for x in cand if x[0].symbol in held], "skipped_open_position")
        cand = [x for x in cand if x[0].symbol not in held]  # ayni sembolde ikinci pozisyon yok
        if slots <= 0 or not cand:
            if cand:
                skip(cand, "skipped_max_positions")
                self.notify(
                    f"ℹ️ Sinyal(ler) atlandi: acik pozisyon sayisi limitte ({self.cfg.max_open_positions}): "
                    + ", ".join(f"{esc(a.symbol)} {a.signal.side}" for a, _, _ in cand),
                    silent=True,
                )
            return
        guard, _ = self.guards()
        if not guard.allowed:
            skip(cand, "skipped_guard", guard.reason)
            self.notify(f"⏸ Sinyal atlandi: {esc(guard.reason)}", silent=True)
            return
        if dominance.filter_rule(self.cfg):
            st, now, keep, drop = self.storage.get("dom:state"), now_ms(), [], []
            for x in cand:
                ok = dominance.decide(self.cfg, st, x[0].signal.side, x[0].symbol, now, self.cfg.timeframe_ms)
                (drop if ok is False else keep).append(x)
            for an, _, _ in drop:
                self.storage.log_signal(an.symbol, an.signal.side, "skipped_dominance", {"regime": (st or {}).get("regime")})
            if drop:
                self.notify(f"🧭 BTC.D filtresi ({esc((st or {}).get('regime'))}): "
                            + ", ".join(f"{esc(a.symbol)} {a.signal.side}" for a, _, _ in drop) + " elendi", silent=True)
            cand = keep
            if not cand:
                return
        # Bos yer kadar sinyal; once en guclu trend (ADX) ya da ENTRY_PRIORITY=hacim ise en hacimli coin
        vol = self._volumes()
        cand.sort(key=lambda x: (vol.get(x[0].symbol, 0.0), x[0].adx) if vol else x[0].adx, reverse=True)
        skip(cand[slots:], "skipped_max_positions")
        for an, snap, oi in cand[:slots]:
            self.handle_signal(an, snap, oi)

    # ------------------------------------------------------------ paralel mum on-cekimi
    def _start_prefetch(self, syms: List[str]) -> Dict[str, Any]:
        """Mumlar paralel cekilir; karar mantigi, sira ve DB yazimlari ana is parcaciginda aynen kalir.
        On-cekim yoksa/hata verirse eski sirali yol (her coin kendi istegini atar) calisir."""
        pre = getattr(self.md, "prefetch", None)
        if not callable(pre) or len(syms) < 2:
            return {}
        lim = max(1000, self.strategy.min_bars + 10)
        try:
            return pre([(self.venue(s), s, self.cfg.timeframe, lim) for s in syms]) or {}
        except Exception as e:  # noqa: BLE001
            log.warning("mum on-cekimi baslatilamadi (sirali yol): %s", e)
            return {}

    def _wait_prefetch(self, fut) -> None:
        """Bu coinin mumu gelene kadar bekler; beklerken Telegram kapat tuslari ve panel acil komutlari islenir."""
        import concurrent.futures as cf
        while fut is not None and not fut.done() and self.running:
            cf.wait([fut], timeout=1.0)
            if not fut.done():
                self.poll_quick()
                self.process_urgent_commands()

    def _cancel_prefetch(self) -> None:
        c = getattr(self.md, "cancel_prefetch", None)
        if callable(c):
            c()

    def _shadow_call(self, method: str, *args) -> None:
        """Golge sema hatasi gercek islemi ASLA durdurmaz; yalnizca loglanir."""
        for book in (self.shadow, self.shadow_real):
            if book is None:
                continue
            try:
                getattr(book, method)(*args)
            except Exception as e:  # noqa: BLE001 - bir defterin hatasi digerini de durdurmaz
                log.warning("golge sema %s (%s): %s", book.book, method, e)

    def _weekly_addon(self) -> str:
        from . import addon_shadow
        return addon_shadow.summary(self.storage.conn, self.cfg.risk_per_trade_usdt)

    def _weekly_tol(self) -> str:
        from . import tol_shadow
        return tol_shadow.summary(self.storage.conn)

    def _tol_tick(self, syms: List[str]) -> None:
        """E044 golge hatasi gercek islemi ASLA durdurmaz; yalnizca loglanir."""
        book = getattr(self, "tol_shadow", None)
        if book is None:
            return
        try:
            book.tick(syms)
        except Exception as e:  # noqa: BLE001
            log.warning("E044 esneme golgesi: %s", e)

    def _dominance_tick(self, syms: List[str]) -> None:
        """BTC + BTC.D durumu (vekil botun mum onbelleginden, ek borsa istegi yok; gercek BTC.D CoinGecko'dan turda
        bir, yalniz run() icinde). Hata islemi asla durdurmaz; durum yoksa filtre uygulanmaz."""
        try:
            from .exchanges import closed_candles
            cache = getattr(self.md, "_candles", None) or {}
            tf = self.cfg.timeframe
            candles = {s: closed_candles(list(cache.get((self.venue(s), s, tf)) or []), self.cfg.timeframe_ms)
                       for s in syms}
            dominance.update(self.storage, candles, self.cfg.timeframe_ms, now_ms(), self.dom_http)
        except Exception as e:  # noqa: BLE001
            log.warning("dominans olcumu: %s", e)

    def _addon_call(self, method: str, *args) -> None:
        """F1b golge hatasi gercek islemi ASLA durdurmaz; yalnizca loglanir."""
        book = getattr(self, "addon_shadow", None)
        if book is None:
            return
        try:
            getattr(book, method)(*args)
        except Exception as e:  # noqa: BLE001
            log.warning("F1b golge (%s): %s", method, e)

    def _closed_during(self, symbol: str, bar_open_ms: int) -> bool:
        return any(t.symbol == symbol for t in self.storage.closed_trades(bar_open_ms, mode=self.broker.mode))

    def manage_trailing(self, t: Trade, an: Analysis) -> None:
        """Supertrend islemi: her yeni 2s kapanista
        1) Supertrend ters yone dondu -> piyasa emriyle cik
        2) aksi halde borsadaki felaket stopunu (ST cizgisi -/+ k*ATR) yalnizca LEHTE tasi."""
        if an.st_dir is None or an.st_line is None or an.bar_ts <= t.opened_bar_ts:
            return
        if t.meta.get("managed_bar") == an.bar_ts:
            return
        t.meta["managed_bar"] = an.bar_ts
        if an.st_dir != t.direction:
            try:
                st = self.broker.close_position(t)
                self.finalize(t, st.exit_price, "ST-DONUS")
            except Exception as e:  # noqa: BLE001
                self.notify_error("supertrend cikisi", e)
                self.storage.update_trade(t)
            return
        new_sl = self.strategy.st_stop(an.st_line, an.atr, t.side)
        if t.direction * (new_sl - t.sl) <= 0:
            self.storage.update_trade(t)
            return
        try:
            price = self.broker.last_price(t.symbol)
            if (t.side == "long" and new_sl >= price) or (t.side == "short" and new_sl <= price):
                self.storage.update_trade(t)
                return  # fiyat zaten stopun otesinde; borsa stopu/kapanis halleder
            t.sl_order_id = self.broker.move_stop(t, new_sl)
            old = t.sl
            t.sl = new_sl
            t.meta.setdefault("stops", []).append([now_ms(), old, new_sl])   # yalniz kayit (islem ayrintisi)
            self.storage.update_trade(t)
            self.notify(f"🔁 {esc(t.symbol)} iz suren stop: <code>{fmt.px(old)}</code> → <code>{fmt.px(new_sl)}</code>",
                        silent=True)
        except Exception as e:  # noqa: BLE001
            self.storage.update_trade(t)
            self.notify_error("stop tasima", e)

    def handle_signal(self, an: Analysis, snap, oi) -> None:
        s = an.signal
        if s is None:  # assert degil: python -O ile kaldirilmaz
            raise ValueError("handle_signal: sinyalsiz analiz")
        try:
            plan = self.plan_for(s.symbol, s.side, s.sl_dist)
        except RiskReject as e:
            self.storage.log_signal(s.symbol, s.side, "risk_reject", str(e))
            self.notify(f"{fmt.side_label(s.side)} {esc(s.symbol)} sinyali <b>risk kurali</b> nedeniyle reddedildi:\n{esc(e)}")
            return
        except Exception as e:  # noqa: BLE001
            self.storage.log_signal(s.symbol, s.side, "open_failed", type(e).__name__)
            self.notify_error(f"boyutlama {s.symbol}", e)
            return

        if self.auto:
            self.notify(fmt.signal_text(an, plan, snap, oi, self.cfg, self.broker.name, None))
            self.execute(an)
            return
        pid = secrets.token_hex(4)
        self.pending[pid] = {"an": an, "created": time.time(), "msg_id": None}
        buttons = [[
            {"text": "✅ Pozisyonu ac", "callback_data": f"open:{pid}"},
            {"text": "❌ Gec", "callback_data": f"skip:{pid}"},
        ]]
        mid = self.notify(fmt.signal_text(an, plan, snap, oi, self.cfg, self.broker.name, self.cfg.confirm_timeout_min),
                          buttons=buttons)
        self.pending[pid]["msg_id"] = mid
        self.storage.log_signal(s.symbol, s.side, "awaiting_confirm", {"pid": pid})

    def execute(self, an: Analysis) -> Optional[Trade]:
        s = an.signal
        if s is None:
            raise ValueError("execute: sinyalsiz analiz")
        open_now = [t for t in self.storage.open_trades() if t.mode == self.broker.mode]
        if any(t.symbol == s.symbol for t in open_now):
            self.storage.log_signal(s.symbol, s.side, "skipped_open_position")
            self.notify(f"⛔ {esc(s.symbol)} icin zaten acik pozisyon var; yeni islem acilmadi.")
            return None
        if len(open_now) >= self.cfg.max_open_positions:
            self.storage.log_signal(s.symbol, s.side, "skipped_max_positions")
            self.notify(f"⛔ Acik pozisyon limiti dolu ({self.cfg.max_open_positions}); islem acilmadi.")
            return None
        guard, _ = self.guards()
        if not guard.allowed:
            self.storage.log_signal(s.symbol, s.side, "skipped_guard", guard.reason)
            self.notify(f"⛔ Islem acilmadi: {esc(guard.reason)}")
            return None
        unsafe: Optional[str] = None
        try:
            price = self.broker.last_price(s.symbol)
            d = 1 if s.side == "long" else -1
            drift_r = d * (price - s.entry_ref) / s.sl_dist
            if drift_r > 0.5:
                raise RiskReject(f"Fiyat sinyalden bu yana lehte {drift_r:.2f}R kacti; R:R bozuldu")
            if drift_r < -0.5:
                raise RiskReject(f"Fiyat sinyalden bu yana aleyhte {drift_r:.2f}R gitti; kurulum bozuldu")
            plan = self.plan_for(s.symbol, s.side, s.sl_dist, entry=price)
            if self.cfg.fixed:
                sl_dist, tp_dist = abs(plan.entry - plan.sl), abs(plan.tp - plan.entry)
            else:
                sl_dist = s.sl_dist
                tp_dist = 0.0 if self.cfg.trailing else s.sl_dist * self.cfg.tp_r_mult
            res = self.broker.open_position(s.symbol, s.side, plan, sl_dist, tp_dist)
        except RiskReject as e:
            self.storage.log_signal(s.symbol, s.side, "risk_reject", str(e))
            self.notify(f"⛔ Islem acilmadi: {esc(e)}")
            return None
        except UnprotectedPosition as e:  # pozisyon borsada: unutma, kaydet; izleme kapanana kadar dener
            log.critical("UnprotectedPosition: %s", e)
            res, unsafe = e.res, str(e)
        except ExecutionError as e:
            self.storage.log_signal(s.symbol, s.side, "open_failed", type(e).__name__)
            self.notify(f"🚨 <b>Yurutme hatasi</b>: {esc(e)}")
            log.error("ExecutionError: %s", e)
            return None
        except Exception as e:  # noqa: BLE001
            self.storage.log_signal(s.symbol, s.side, "open_failed", type(e).__name__)
            self.notify_error("islem acma", e)
            return None

        mi = self.broker.market_info(s.symbol)
        entry = float(res["entry"])
        t = Trade(
            mode=self.broker.mode,
            exchange=self.venue(s.symbol) if self.broker.mode == "paper" else self.cfg.exec_exchange,
            symbol=s.symbol,
            side=s.side,
            qty=float(res["qty"]),
            contract_size=mi.contract_size,
            entry_price=entry,
            initial_sl=float(res["sl"]),
            sl=float(res["sl"]),
            tp=float(res["tp"]),
            risk_usdt=abs(entry - float(res["sl"])) * float(res["qty"]) * mi.contract_size,
            notional_usdt=entry * float(res["qty"]) * mi.contract_size,
            opened_at=now_ms(),
            opened_bar_ts=s.bar_ts,
            liq_price=res.get("liq"),
            sl_order_id=res.get("sl_order_id"),
            tp_order_id=res.get("tp_order_id"),
            meta={"signal_close": s.entry_ref, "atr": s.atr, "adx": an.adx, "rsi": an.rsi,
                  "strategy": self.cfg.strategy, "risk_mode": self.cfg.risk_mode,
                  **({"must_close": True} if unsafe is not None else {}),
                  **({"tp_roi_pct": self.cfg.tp_roi_pct} if self.cfg.fixed and float(res["tp"]) > 0 else {})},
        )
        self.storage.insert_trade(t)
        self.storage.log_signal(s.symbol, s.side, "opened", {"trade_id": t.id})
        if unsafe is not None:
            self.notify(f"🚨🚨 <b>{esc(s.symbol)} pozisyonu KAPATILAMADI</b>: {esc(unsafe)}\nIslem kaydedildi; bot kapatmayi "
                        "yeniden deneyecek. Borsa uygulamasindan elle kontrol edin!")
            return t
        self.notify(fmt.trade_open_text(t, self.broker.name))
        return t

    # ------------------------------------------------------------ hedef guncelleme
    def retarget_open_tps(self) -> int:
        """TP_ROI_PCT degistiyse acik pozisyonlarin hedefini de gunceller (kullanici karari 22.12.2026).

        Yalniz sabit sema + bu moddaki + hedefi olan (tp > 0) islemler. Yeni hedef = ayni giris ve nominalle
        simdi acilsa alacagi hedef (risk.fixed_tp_frac). Ayar ayniysa (0,5 puan tolerans) dokunulmaz.
        Stop, miktar ve risk limitleri degismez. Donus: guncellenen islem sayisi."""
        c = self.cfg
        if not c.fixed:
            return 0
        lines, n, froms = [], 0, set()
        for t in self.storage.open_trades():
            if t.mode != self.broker.mode or not t.tp or t.tp <= 0 or not t.notional_usdt:
                continue
            had = t.meta.get("tp_roi_pct")
            cur = float(had) if had is not None else round(implied_tp_roi(c, t), 1)
            if abs(cur - c.tp_roi_pct) < 0.5:
                if had is None:  # eski islem: hedef ayari cikarimla kaydedilir (bir dahaki karsilastirma icin)
                    t.meta["tp_roi_pct"] = c.tp_roi_pct
                    self.storage.update_trade(t)
                continue
            d = 1 if t.side == "long" else -1
            try:
                new_tp = self.broker.market_info(t.symbol).price_to_precision(
                    t.entry_price * (1 + d * fixed_tp_frac(c, t.notional_usdt)))
                old_tp = t.tp
                note = self.broker.retarget_tp(t, new_tp)
            except Exception as e:  # noqa: BLE001
                lines.append(f"⚠️ {esc(t.symbol)}: hedef guncellenemedi, eski hedef ({fmt.px(t.tp)}) gecerli: {esc(e)}")
                log.warning("hedef guncelleme %s: %s", t.symbol, e)
                continue
            t.meta["tp_roi_pct"] = c.tp_roi_pct
            t.meta.setdefault("tp_history", []).append(
                {"ts": now_ms(), "from_roi": cur, "to_roi": c.tp_roi_pct, "old": old_tp, "new": new_tp})
            self.storage.update_trade(t)
            n += 1
            froms.add(fmt.g(cur))
            lines.append(f"{fmt.side_label(t.side)} <b>{esc(t.symbol)}</b>: {fmt.px(old_tp)} → <b>{fmt.px(new_tp)}</b>"
                         + (f" · {esc(note)}" if note else ""))
        if lines:
            head = (f"🎯 <b>Hedef guncellendi</b> (ayar: %{fmt.g(c.tp_roi_pct)} ROI; onceki hedefler "
                    f"%{', %'.join(sorted(froms))} idi)"
                    if n else "🎯 Hedef guncelleme")
            self.notify("\n".join([head] + lines + ["Stoplar ve miktarlar degismedi."]))
        return n

    # ------------------------------------------------------------ monitor
    def monitor(self) -> None:
        for t in self.storage.open_trades():
            self.mark_alive()  # cok pozisyonda ag zaman asimlari bekciyi yaniltmasin
            if t.mode != self.broker.mode:
                continue
            try:
                st = self.broker.check(t)
            except Exception as e:  # noqa: BLE001
                self.notify_error(f"izleme {t.symbol}", e)
                continue
            for n in st.notes:
                self.notify(esc(n))
            if not st.open:
                self.finalize(t, st.exit_price, st.exit_reason or "?")
                continue
            if t.tp <= 0:  # iz suren (supertrend) islem: stop/cikis mum kapanisinda yonetilir
                self.storage.update_trade(t)
                continue
            if t.meta.get("risk_mode") == "fixed":  # sabit sema: yalnizca borsadaki SL/TP
                self.storage.update_trade(t)
                continue
            # Breakeven: fiyat +BREAKEVEN_AT_R lehte gidince stop giris(+komisyon)'a
            if self.cfg.breakeven_at_r > 0 and not t.breakeven_done and st.mark:
                r = abs(t.entry_price - t.initial_sl)
                prog = t.direction * (st.mark - t.entry_price) / r if r > 0 else 0
                if prog >= self.cfg.breakeven_at_r:
                    new_sl = t.entry_price * (1 + t.direction * 2 * self.cfg.fee_rate)
                    valid = new_sl < st.mark if t.side == "long" else new_sl > st.mark
                    if valid:
                        try:
                            t.sl_order_id = self.broker.move_stop(t, new_sl)
                            t.meta.setdefault("stops", []).append([now_ms(), t.sl, new_sl])   # yalniz kayit
                            t.sl = new_sl
                            t.breakeven_done = 1
                            self.notify(f"🛡 {esc(t.symbol)} stop basabase tasindi: <code>{fmt.px(new_sl)}</code>")
                        except Exception as e:  # noqa: BLE001
                            self.notify_error("stop tasima", e)
            # Zaman stopu
            held = (now_ms() - (t.opened_bar_ts + self.cfg.timeframe_ms)) // self.cfg.timeframe_ms
            if self.cfg.max_hold_candles > 0 and held >= self.cfg.max_hold_candles:
                try:
                    st2 = self.broker.close_position(t)
                    self.finalize(t, st2.exit_price, f"ZAMAN ({held} mum)")
                    continue
                except Exception as e:  # noqa: BLE001
                    self.notify_error("zaman stopu", e)
            self.storage.update_trade(t)

    def finalize(self, t: Trade, exit_price: Optional[float], reason: str) -> None:
        if exit_price is None:
            exit_price = self.broker.last_price(t.symbol)
        pnl, fees = self.broker.fee_for(t, exit_price)
        t.status = "closed"
        t.closed_at = now_ms()
        t.exit_price = exit_price
        t.pnl_usdt = pnl
        t.fees_usdt = fees
        t.exit_reason = reason
        self.storage.update_trade(t)
        self.broker.on_closed(t)
        self.notify(fmt.trade_close_text(t))
        guard, eq = self.guards()
        if not guard.allowed:
            self.notify(f"⏸ <b>Koruma devrede</b>: {esc(guard.reason)}")
        try:   # K0 sapma bekcisi: yalniz olcer ve uyarir; hata islemi asla etkilemez
            from . import drift
            drift.check(self.storage, self.cfg, self.notify, esc)
        except Exception as e:  # noqa: BLE001
            log.warning("sapma bekcisi: %s", e)
        self._addon_call("on_close", t)  # F1b golge: acik ek bacak gercek cikisla kapanir

    # ------------------------------------------------------------ commands
    # Uzun analiz dongusu (or. acilista 30 coin) sirasinda bilgi komutlari beklemesin.
    # Yalnizca durum degistirmeyen komutlar hemen islenir; digerleri (onay tuslari,
    # /kapat, /dur …) dongu bitince sirayla islenir — dongu ortasinda islem acilmaz.
    # /kapat da hemen islenir: yalnizca menu gosterir; kapatma tuslari da tur sirasinda hemen islenir
    # (pozisyon azaltir, acmaz) — 60 sn onay suresi turun uzunluguna takilmasin.
    QUICK_COMMANDS = {"start", "yardim", "help", "panel", "durum", "ayarlar", "rapor", "karne", "sapma", "tara", "kasa",
                      "pozisyon", "top30", "meme", "kapat", "haftalik", "saglik", "dominans", "neden"}
    CLOSE_CONFIRM_SEC = 60

    QUICK_POLL_SEC = 1.5  # tur icinde Telegram'a en cok bu aralikla sorulur (her coinde degil)

    def mark_alive(self, force: bool = False) -> None:
        """Ilerleme: bekciyi besler (bellek) + alive_ms (kisitli DB yazimi). Asla hata firlatmaz."""
        try:
            if self.watchdog is not None:
                self.watchdog.beat()
            self.alive.tick(force=force)
        except Exception as e:  # noqa: BLE001
            log.warning("yasam isareti: %s", e)

    def startup_gap_notice(self, prev_alive: Any) -> None:
        """Acilis: onceki alive_ms'ten > 15 dk gectiyse tek (sessiz olmayan) bildirim; sonra isaret yenilenir."""
        try:
            msg = gap_message(prev_alive, self.wall_ms(), self.cfg.timeframe_ms, self.cfg.timeframe)
            if msg:
                self.notify(msg)
        except Exception as e:  # noqa: BLE001 - bildirim acilisi durdurmaz
            log.warning("acilis bildirimi: %s", e)
        self.mark_alive(force=True)

    def poll_quick(self) -> None:
        self.mark_alive()  # tur ici coin ilerlemesi ve on-cekim beklemesi
        if not self.running:
            return
        # Her coinde bir Telegram istegi turu seri olarak uzatiyordu (271 coin x ag gecikmesi; hatada
        # 3 sn bekleme). /kapat ve kapat tuslari en gec ~1,5 sn gecikir; panel acil komutlari etkilenmez.
        t = time.monotonic()
        if t - self._quick_at < self.QUICK_POLL_SEC:
            return
        self._quick_at = t
        try:
            updates = self.tg.get_updates(timeout=0)
        except Exception as e:  # noqa: BLE001
            log.warning("hizli komut yoklamasi: %s", e)
            return
        for u in updates:
            text = ((u.get("message") or {}).get("text") or "").strip()
            cmd = text[1:].split()[0].split("@")[0].lower() if text.startswith("/") and len(text) > 1 else ""
            data = ((u.get("callback_query") or {}).get("data") or "")
            if cmd in self.QUICK_COMMANDS or data.startswith("close:"):
                self.on_update(u)
            else:
                self._deferred.append(u)

    def handle_deferred(self) -> None:
        while self._deferred:
            self.on_update(self._deferred.pop(0))

    def on_update(self, u: Dict[str, Any]) -> None:
        if "callback_query" in u:
            cq = u["callback_query"]
            chat = ((cq.get("message") or {}).get("chat") or {}).get("id")
            if chat != self.cfg.telegram_chat_id:
                log.warning("Yetkisiz callback: chat=%s", chat)
                return
            self.on_callback(cq)
            return
        msg = u.get("message") or {}
        chat = (msg.get("chat") or {}).get("id")
        if chat != self.cfg.telegram_chat_id:
            log.warning("Yetkisiz mesaj: chat=%s", chat)
            return
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            return
        parts = text.split()
        cmd = parts[0][1:].split("@")[0].lower()
        args = parts[1:]
        handler = getattr(self, f"cmd_{cmd}", None)
        if handler is None:
            self.notify("Bilinmeyen komut. /yardim")
            return
        try:
            handler(args)
        except Exception as e:  # noqa: BLE001
            # Kullanici komutu sessizce kaybolmasin: hata bildirimi kisitlamasindan bagimsiz yanit ver.
            before = self._last_err_notice
            self.notify_error(f"/{cmd}", e)
            if self._last_err_notice == before:  # genel hata bildirimi kisitlandi: yine de yanit ver
                self.notify(f"⚠️ /{esc(cmd)} calistirilamadi: <code>{esc(type(e).__name__)}: {esc(str(e)[:200])}</code>")

    def on_callback(self, cq: Dict[str, Any]) -> None:
        data = cq.get("data") or ""
        action, _, pid = data.partition(":")
        if action == "close":
            self._on_close_press(cq, pid)
            return
        if action == "skip":
            ok, msg = self.reject_pending(pid)
            self.tg.answer_callback(cq["id"], "Gecildi" if ok else msg)
            return
        if action == "open":
            if pid not in self.pending:
                self.tg.answer_callback(cq["id"], "Bu sinyal artik gecerli degil")
                return
            self.tg.answer_callback(cq["id"], "Emir gonderiliyor…")
            self.approve_pending(pid)
            return
        self.tg.answer_callback(cq["id"], "Bu sinyal artik gecerli degil")

    # ------------------------------------------------------------ ortak islemler (Telegram + panel)
    def approve_pending(self, pid: str) -> tuple:
        p = self.pending.pop(pid, None)
        if p is None:
            return False, "Bu sinyal artik gecerli degil (onaylandi, gecildi veya suresi doldu)."
        an: Analysis = p["an"]
        if time.time() - p["created"] > self.cfg.confirm_timeout_min * 60:
            self.storage.log_signal(an.symbol, an.signal.side, "expired")
            return False, "Onay suresi dolmus."
        if p.get("msg_id"):
            self.tg.edit(p["msg_id"], f"⏳ {esc(an.symbol)} {an.signal.side} onaylandi, emir gonderiliyor…")
        t = self.execute(an)
        return (t is not None), ("Pozisyon acildi." if t is not None else "Pozisyon acilmadi (gerekce mesajda).")

    def reject_pending(self, pid: str) -> tuple:
        p = self.pending.pop(pid, None)
        if p is None:
            return False, "Bu sinyal artik gecerli degil."
        an: Analysis = p["an"]
        self.storage.log_signal(an.symbol, an.signal.side, "user_skip")
        if p.get("msg_id"):
            self.tg.edit(p["msg_id"], f"❌ <s>{esc(an.symbol)} {an.signal.side}</s> — gecildi")
        return True, "Sinyal gecildi."

    def expire_pending(self) -> None:
        lim = self.cfg.confirm_timeout_min * 60
        for pid in [k for k, v in self.pending.items() if time.time() - v["created"] > lim]:
            p = self.pending.pop(pid)
            an = p["an"]
            self.storage.log_signal(an.symbol, an.signal.side, "expired")
            if p.get("msg_id"):
                self.tg.edit(p["msg_id"], f"⌛ {esc(an.symbol)} {an.signal.side} sinyalinin onay suresi doldu.")

    def cmd_start(self, args): self.cmd_yardim(args)

    def cmd_yardim(self, args):
        lines = ["<b>Margin Long/Short Bot</b>", ""] + [f"/{c} — {esc(d)}" for c, d in COMMANDS]
        self.notify("\n".join(lines))

    def cmd_durum(self, args):
        guard, eq = self.guards()
        ot = self.storage.open_trades()
        lines = [
            "<b>Durum</b>",
            f"Mod: <b>{self.broker.mode.upper()}</b> · {esc(self.broker.name)}",
            f"Oto islem: {'ACIK' if self.auto else 'KAPALI (onayli)'} · {'⏸ DURAKLATILDI' if self.paused else '▶️ aktif'}",
            f"Bakiye: {fmt.money(eq)} USDT" if eq is not None else "Bakiye: okunamadi",
            f"Acik pozisyon: {len([t for t in ot if t.mode == self.broker.mode])}" + self._other_mode_note(),
            f"Risk: {'✅ islem acilabilir' if guard.allowed else '⛔ ' + esc(guard.reason)}",
            f"Sonraki analiz: {fmt.ts_str(self.next_cycle_ms)}",
            self._symbols_line(),
        ]
        prog = self.live.get("cycle_progress")
        if prog:
            lines.append(f"Tarama suruyor: {prog[0]}/{prog[1]} coin")
        day = self.storage.closed_trades(utc_day_start_ms(), mode=self.broker.mode)
        lines.append(f"Bugun: {len(day)} islem, {fmt.usd(views.day_pnl(day))} USDT")
        self.notify("\n".join(lines))

    def _symbols_line(self) -> str:
        syms = self.symbols()
        names = [x.split("/")[0] for x in syms]
        shown = ", ".join(names[:25]) + (f" … (+{len(names) - 25})" if len(names) > 25 else "")
        return f"Semboller ({len(syms)}): {esc(shown)} · {self.cfg.timeframe}"

    def cmd_analiz(self, args):
        if not args and len(self.symbols()) > 2:
            rows = []
            for sym in self.symbols():
                try:
                    raw = self.md.ohlcv(self.venue(sym), sym, self.cfg.timeframe,
                                        limit=max(1000, self.strategy.min_bars + 10))
                    rows.append(self.strategy.analyze(sym, closed_candles(raw, self.cfg.timeframe_ms), None, None,
                                                      require_market=False))
                except Exception as e:  # noqa: BLE001
                    log.warning("ozet %s: %s", sym, e)
            self.notify(fmt.summary_text(rows, self.cfg.timeframe))
            return
        syms = [a.upper() if "/" in a else f"{a.upper()}/USDT" for a in args] or self.symbols()
        for sym in syms:
            try:
                an, snap, oi = self.analyze_symbol(sym)
                self.notify(fmt.analysis_text(an, snap, oi, self.cfg.timeframe), silent=True)
            except Exception as e:  # noqa: BLE001
                self.notify(f"{esc(sym)}: analiz yapilamadi ({esc(type(e).__name__)}: {esc(str(e)[:200])})")

    def _other_mode_note(self) -> str:
        other = [t for t in self.storage.open_trades() if t.mode != self.broker.mode]
        return (f"\nℹ️ Ayrica {len(other)} adet {esc(other[0].mode)} pozisyonu var (bu modda "
                f"{esc(self.broker.mode)} gosterilmez/kapatilamaz).") if other else ""

    def cmd_pozisyon(self, args):
        rows = views.position_rows(self._closable(), self.broker.last_price, self.cfg.leverage,
                                   fee_rate=self.cfg.fee_rate, slip_pct=self.cfg.slippage_pct)
        note = self._other_mode_note()
        if not rows:
            self.notify("Acik pozisyon yok." + note)
            return
        for r in rows:
            tgt = (f"Hedef {fmt.px(r['tp'])}" + (f" (hedefte {fmt.num(r['tp_roi'], 0, True)}% ROI, brut)"
                                                  if r["tp_roi"] is not None else "")) if r["tp"] else "Cikis: Supertrend donusu"
            self.notify("\n".join([
                f"{fmt.side_label(r['side'])} <b>{esc(r['symbol'])}</b> · {esc(r['mode'])}",
                f"Giris {fmt.px(r['entry'])} · Simdi {fmt.px(r['mark'])}",
                f"Stop {fmt.px(r['sl'])}{' (BE)' if r['breakeven'] else ''} · {tgt} · Liq {fmt.px(r['liq'])}",
                f"Anlik K/Z (giris fiyatina gore): <b>{fmt.usd(r['upnl'])} USDT</b>"
                + (f" ({fmt.num(r['roi_pct'], 1, True)}% ROI)" if r["roi_pct"] is not None else ""),
                f"Simdi kapatirsan ≈ <b>{fmt.usd(r['upnl_net'])} USDT</b>"
                + (f" ({fmt.num(r['roi_net_pct'], 1, True)}% ROI)" if r["roi_net_pct"] is not None else "")
                + (f" · {fmt.num(r['r_net'], 1, True)}R" if r["r_net"] is not None else "")
                + " (komisyon + kayma dahil)",
                f"Stop calisirsa ≈ {fmt.usd(r['stop_net'])} USDT",
                f"Acilis {fmt.ts_str(r['opened_at'])}",
            ]))
        if len(rows) > 1:
            s = views.open_summary(rows)
            self.notify(f"<b>Toplam {s['n']} pozisyon</b>\nHepsi simdi kapanirsa ≈ {fmt.usd(s['net'])} USDT\n"
                        f"Hepsi stopta kapanirsa ≈ {fmt.usd(s['all_stop'])} USDT")
        if note:
            self.notify(note.strip())

    def _closable(self) -> List[Trade]:
        """Bu modda (paper/live) kapatilabilecek acik islemler; baska moddakiler bu broker'la kapatilamaz."""
        return [t for t in self.storage.open_trades() if t.mode == self.broker.mode]

    def cmd_kapat(self, args):
        trades = self._closable()
        other = [t for t in self.storage.open_trades() if t.mode != self.broker.mode]
        note = (f"\nℹ️ {len(other)} adet {esc(other[0].mode)} pozisyonu bu modda ({esc(self.broker.mode)}) "
                "kapatilamaz." if other else "")
        if not trades:
            self.notify("Acik pozisyon yok." + note)
            return
        nonce = secrets.token_hex(4)
        self.pending_close = {nonce: {"t": time.time(), "ids": {t.id for t in trades}, "used": set()}}
        rows = []
        for t in trades:
            try:
                mark = self.broker.last_price(t.symbol)
                upnl = f" {fmt.usd(t.direction * (mark - t.entry_price) * t.base_qty)}$"
            except Exception:  # noqa: BLE001
                upnl = ""
            icon = "🟢" if t.side == "long" else "🔴"
            rows.append([{"text": f"{icon} {t.symbol.split('/')[0]} {t.side}{upnl} · kapat",
                          "callback_data": f"close:{nonce}:{t.id}"}])
        rows.append([{"text": f"⚠️ Tumunu kapat ({len(trades)})", "callback_data": f"close:{nonce}:all"}])
        self.notify(f"Hangi pozisyon piyasa fiyatindan kapatilsin? ({self.CLOSE_CONFIRM_SEC} sn gecerli; "
                    "K/Z komisyon haric)" + note, buttons=rows)

    def _on_close_press(self, cq: Dict[str, Any], rest: str) -> None:
        nonce, _, target = rest.partition(":")
        menu = self.pending_close.get(nonce)
        if menu is None or not target:
            self.tg.answer_callback(cq["id"], "Bu menu gecersiz; /kapat ile yenisini isteyin")
            return
        if time.time() - menu["t"] > self.CLOSE_CONFIRM_SEC:
            self.pending_close.pop(nonce, None)
            self.tg.answer_callback(cq["id"], "Onay suresi doldu; /kapat ile tekrar isteyin")
            return
        if target in menu["used"] or "all" in menu["used"]:
            self.tg.answer_callback(cq["id"], "Bu tus zaten islendi")
            return
        if target == "all":
            menu["used"].add("all")
            self.pending_close.pop(nonce, None)
            trades = [t for t in self._closable() if t.id in menu["ids"]]
            self.tg.answer_callback(cq["id"], "Kapatiliyor…")
            mid = (cq.get("message") or {}).get("message_id")
            if mid:
                self.tg.edit(mid, "⏳ Tum pozisyonlar kapatiliyor… (bu menu kullanildi)")
            _, msg = self.close_many(trades)
            self.notify(msg)
            return
        if not target.isdigit() or int(target) not in menu["ids"]:
            self.tg.answer_callback(cq["id"], "Bu menu gecersiz; /kapat ile yenisini isteyin")
            return
        menu["used"].add(target)
        self.tg.answer_callback(cq["id"], "Kapatiliyor…")
        ok, msg = self.close_trade(int(target))
        if not ok:
            self.notify(f"❌ {esc(msg)}")

    def _close_one(self, t: Trade) -> tuple:
        """(ok, hata_metni, net_kz). Hata her zaman donulur; genel bildirim kisitlamasina takilmaz."""
        try:
            st = self.broker.close_position(t)
            self.finalize(t, st.exit_price, "MANUEL")
            return True, "", t.pnl_usdt or 0.0
        except Exception as e:  # noqa: BLE001
            log.exception("kapatma %s", t.symbol)
            errs = (self.live.get("errors") or [])[-19:] + [{"ts": now_ms(), "where": f"kapatma {t.symbol}",
                                                              "msg": f"{type(e).__name__}: {str(e)[:200]}"}]
            self.live = {**self.live, "errors": errs}
            return False, f"{type(e).__name__}: {str(e)[:150]}", 0.0

    def close_trade(self, trade_id: int) -> tuple:
        t = next((x for x in self._closable() if x.id == trade_id), None)
        if t is None:
            return False, "Bu pozisyon acik degil (zaten kapanmis olabilir)."
        ok, err, _ = self._close_one(t)
        return (True, f"{t.symbol} kapatildi.") if ok else (False, f"{t.symbol} kapatilamadi: {err}")

    def close_many(self, trades: List[Trade]) -> tuple:
        """Telegram + panel + acil durdurma icin ortak toplu kapatma; sonuc ozeti her zaman doner."""
        if not trades:
            return False, "Acik pozisyon yok."
        done, net, fails = 0, 0.0, []
        for t in trades:
            ok, err, pnl = self._close_one(t)
            if ok:
                done += 1
                net += pnl
            else:
                fails.append(f"❌ {esc(t.symbol)}: {esc(err)}")
        head = ("✅" if not fails else "⚠️") + f" <b>{done}/{len(trades)} pozisyon kapatildi</b> · net {fmt.usd(net)} USDT"
        tail = ("\n" + "\n".join(fails) + "\nKapanmayanlar acik ve stoplari duruyor; /kapat ile tekrar deneyin.") \
            if fails else ""
        return not fails, head + tail

    def emergency_stop(self, close_all: bool) -> tuple:
        """ACIL DURDURMA: yeni islem yok, oto islem kapali, bekleyen onaylar iptal;
        istenirse tum pozisyonlar piyasadan kapatilir. Borsadaki stoplar acik
        pozisyonlari korumaya devam eder (kapatilmazsa)."""
        self.storage.set("paused", True)
        self.storage.set("auto_trade", False)
        n_pending = len(self.pending)
        for pid in list(self.pending):
            self.reject_pending(pid)
        open_before = len([t for t in self.storage.open_trades() if t.mode == self.broker.mode])
        if close_all and open_before:
            self._close_open()
        left = len([t for t in self.storage.open_trades() if t.mode == self.broker.mode])
        self.notify(
            "🚨 <b>ACIL DURDURMA</b>\n⏸ Yeni islemler durduruldu · 🖐 oto islem kapatildi · "
            f"{n_pending} bekleyen onay iptal edildi"
            + (f"\n{open_before - left}/{open_before} pozisyon kapatildi" if close_all else
               f"\nAcik pozisyonlar ({open_before}) borsadaki stop emirleriyle korunuyor")
            + ("\n⚠️ Kapatilamayan pozisyon var, borsayi kontrol edin!" if close_all and left else "")
            + "\nSurdurmek icin: /devam"
        )
        return (not close_all or left == 0), "Acil durdurma uygulandi." + (f" {left} pozisyon kapatilamadi!" if left and close_all else "")

    # ------------------------------------------------------------ panel komut kuyrugu
    PANEL_ACTIONS = {"approve", "reject", "close", "close_all", "pause", "resume", "auto_on", "auto_off", "emergency",
                     "unlock", "lock"}
    # Tur sirasinda (yuzlerce coin, dakikalar) HEMEN islenen panel komutlari: yalniz riski azaltanlar
    # (Telegram'daki kapat tuslariyla ayni kural). Islem acan/kasa degistiren komutlar tur bitimini bekler.
    URGENT_PANEL_ACTIONS = {"close", "close_all", "emergency", "pause", "auto_off", "reject"}
    SECRET_ARGS = ("passphrase",)

    # ------------------------------------------------------------ kasa
    @property
    def locked(self) -> bool:
        return isinstance(self.broker, LockedBroker)

    def vault_status(self) -> str:
        if self.locked:
            return "locked"
        if self.cfg.vault_file.exists():
            return "unlocked" if self.cfg.is_live else "present"
        return "none"

    def _env_has_keys(self) -> bool:
        from .config import parse_env_file
        from .vault import EXCHANGE_KEY_SUFFIXES
        env = parse_env_file(Path(__file__).resolve().parent.parent / ".env")
        return any(v.strip() for k, v in env.items() if k.endswith(EXCHANGE_KEY_SUFFIXES))

    def _warn_withdraw(self, lines: List[str]) -> None:
        perm = self.broker.withdraw_enabled()
        if perm is None:
            lines.append("⚠️ Anahtarin cekim izni dogrulanamadi; borsada cekim izninin KAPALI oldugunu kontrol edin.")
        elif perm:
            lines.append("🚨 <b>Anahtarda CEKIM izni ACIK</b>. Bot cekim yapmaz ama anahtar calinirsa bakiye "
                         "bosaltilabilir. Borsada cekim izni kapali yeni anahtar olusturun.")

    def unlock(self, passphrase: str) -> tuple:
        from .logger import register_secrets
        from .vault import VaultError, WrongPassphrase, load

        if not self.cfg.is_live:
            return False, "Paper modda kasa gerekmez (anahtar kullanilmaz)."
        if not self.locked:
            return True, "Kasa zaten acik."
        wait = self.vault_guard.wait_seconds()
        if wait:
            return False, f"Cok fazla hatali deneme. {wait} sn sonra tekrar deneyin."
        try:
            keys = load(self.cfg.vault_file, passphrase)
        except WrongPassphrase:
            self.vault_guard.fail()
            log.warning("Kasa: hatali parola denemesi (%d)", self.vault_guard.failures)
            if self.vault_guard.failures in (3, 6, 10):
                self.notify(f"🔐 Kasaya {self.vault_guard.failures} kez hatali parola girildi.")
            return False, "Parola yanlis."
        except VaultError as e:
            return False, str(e)
        ex = self.cfg.exec_exchange
        k = keys.get(ex)
        if k is None or not k.present:
            return False, f"Kasada {ex.upper()} anahtari yok (python main.py kasa ekle {ex})."
        if ex == "okx" and not k.password:
            return False, "Kasadaki OKX anahtarinda passphrase eksik."
        register_secrets([v for kk in keys.values() for v in (kk.api_key, kk.secret, kk.password)])
        self.cfg.keys[ex] = k
        try:
            broker = LiveBroker(self.cfg, self.storage)
            test = broker.self_test()
        except Exception as e:  # noqa: BLE001
            self.cfg.keys[ex] = ExchangeKeys()
            log.warning("Kasa acildi ama borsa testi basarisiz: %s", e)
            return False, f"Parola dogru ama borsa baglantisi basarisiz: {type(e).__name__}: {str(e)[:150]}"
        if broker.withdraw_enabled():
            self.cfg.keys[ex] = ExchangeKeys()
            self.notify("🚨 <b>Kasa acilmadi</b>: API anahtarinda CEKIM izni acik. Bot cekim izni olan anahtarla "
                        "calismaz. Borsada yalnizca okuma + vadeli islem izinli yeni anahtar olusturup "
                        "<code>python main.py kasa ekle</code> ile kaydedin.")
            return False, "Anahtarda cekim izni acik — guvenlik icin reddedildi."
        self.vault_guard.ok()
        self.broker = broker
        self.reconciled = False
        self._last_reconcile_try = 0.0  # ana dongu hemen uzlastirma yapar (fail-closed)
        self.last_monitor = 0.0
        lines = [f"🔓 <b>Kasa acildi</b> · {esc(test)}"]
        self._warn_withdraw(lines)
        lines.append("Anahtarlar yalnizca bellekte. Uzlastirma basliyor; ardindan islemler normal devam eder.")
        self.notify("\n".join(lines))
        return True, "Kasa acildi."

    def lock(self) -> tuple:
        if not self.cfg.is_live or not self.cfg.vault_file.exists():
            return False, "Kilitlenecek kasa yok (yalnizca canli modda, kasa varken)."
        if self.locked:
            return True, "Kasa zaten kilitli."
        self.broker = LockedBroker(self.cfg)
        self.cfg.keys[self.cfg.exec_exchange] = ExchangeKeys()
        self.pending.clear()
        self.publish_pending()
        self.notify("🔒 <b>Kasa kilitlendi</b>: anahtarlar bellekten silindi. Yeni islem, stop bekcisi ve "
                    "uzlastirma durdu; acik pozisyonlarin stoplari borsada duruyor.")
        return True, "Kasa kilitlendi."

    def cmd_kasa(self, args):
        st = self.vault_status()
        txt = {
            "none": "🔐 Kasa yok. Canli moda gecmeden once Termux'ta: <code>python main.py kasa olustur</code>",
            "present": "🔐 Kasa var; paper modda kullanilmiyor.",
            "locked": "🔒 Kasa KILITLI. Panel → ⚙️ Sistem → Kasa'dan parolanizi girin.",
            "unlocked": "🔓 Kasa acik; anahtarlar yalnizca bellekte. Kilitlemek icin panel → Sistem → Kasa.",
        }[st]
        self.notify(txt + "\n<i>Guvenlik: parolanizi asla Telegram'a yazmayin.</i>")

    def submit(self, action: str, args: Dict[str, Any], timeout: float = 30.0) -> Dict[str, Any]:
        """Panel is parcacigindan cagrilir. Komut ANA dongude, Telegram ile ayni kod yolunda
        calisir; sonuc gelene kadar beklenir (en fazla ``timeout``)."""
        item = {"action": action, "args": args, "event": threading.Event(), "result": None}
        self.commands.put(item)
        if not item["event"].wait(timeout):
            return {"ok": None, "message": "Islem kuyrukta; bot mesgul. Sonucu birazdan Telegram'da goreceksiniz.",
                    "messages": []}
        return item["result"]

    def process_urgent_commands(self) -> None:
        """Tur sirasinda: kuyruktaki acil komutlari hemen calistirir, digerlerini sirasiyla bekletir."""
        while True:
            try:
                item = self.commands.get_nowait()
            except queue.Empty:
                return
            if item["action"] in self.URGENT_PANEL_ACTIONS:
                self._exec_command(item)
            else:
                self._held_commands.append(item)

    def process_commands(self) -> None:
        held, self._held_commands = self._held_commands, []
        for item in held:            # tur sirasinda bekletilenler once (gelis sirasiyla)
            self._exec_command(item)
        while True:
            try:
                item = self.commands.get_nowait()
            except queue.Empty:
                return
            self._exec_command(item)

    def _exec_command(self, item: Dict[str, Any]) -> None:
        """Tek panel komutu: Telegram ile ayni kod yolu; sonuc panel is parcacigina doner."""
        self._capture = []
        try:
            ok, msg = self._run_command(item["action"], item["args"])
        except Exception as e:  # noqa: BLE001
            log.exception("panel komutu %s", item["action"])
            ok, msg = False, f"Hata: {type(e).__name__}"
        finally:
            captured, self._capture = self._capture or [], None
        for k in self.SECRET_ARGS:  # parola: denetim kaydina girmez, bellekte tutulmaz
            if k in item["args"]:
                item["args"][k] = "***"
        self.storage.log_signal(str(item["args"].get("symbol") or "-"), None, f"panel:{item['action']}",
                                {"ok": ok, "args": item["args"], "message": msg})
        item["result"] = {"ok": ok, "message": msg,
                          "messages": [re.sub(r"<[^>]+>", "", m) for m in captured][-6:]}
        item["event"].set()

    def _run_command(self, action: str, args: Dict[str, Any]) -> tuple:
        if action not in self.PANEL_ACTIONS:
            return False, "Bilinmeyen islem"
        label = {"approve": "sinyal onayi", "reject": "sinyal gecme", "close": "pozisyon kapatma",
                 "close_all": "tum pozisyonlari kapatma", "pause": "duraklatma", "resume": "surdurme",
                 "auto_on": "oto islem ac", "auto_off": "oto islem kapat", "emergency": "ACIL DURDURMA",
                 "unlock": "kasa kilidini acma", "lock": "kasayi kilitleme"}[action]
        self.notify(f"🖥 Panel islemi: <b>{esc(label)}</b>", silent=action not in ("approve", "close", "close_all",
                                                                                 "emergency", "unlock", "lock"))
        if action == "unlock":
            return self.unlock(str(args["passphrase"]))
        if action == "lock":
            return self.lock()
        if action == "approve":
            return self.approve_pending(str(args["pid"]))
        if action == "reject":
            return self.reject_pending(str(args["pid"]))
        if action == "close":
            return self.close_trade(int(args["trade_id"]))
        if action == "close_all":
            ok, msg = self._close_open()
            return ok, re.sub(r"<[^>]+>", "", msg)
        if action == "pause":
            self.cmd_dur([])
            return True, "Yeni islemler duraklatildi."
        if action == "resume":
            self.cmd_devam([])
            return True, "Bot aktif."
        if action in ("auto_on", "auto_off"):
            self.cmd_oto(["ac" if action == "auto_on" else "kapat"])
            return True, "Oto islem " + ("acildi." if action == "auto_on" else "kapatildi.")
        if action == "emergency":
            return self.emergency_stop(bool(args.get("close_all")))
        return False, "Bilinmeyen islem"

    def publish_pending(self) -> None:
        lim = self.cfg.confirm_timeout_min * 60
        rows = []
        for pid, p in self.pending.items():
            s = p["an"].signal
            rows.append({"pid": pid, "symbol": s.symbol, "side": s.side, "entry": s.entry_ref, "sl": s.sl,
                         "tp": s.tp or None, "sl_pct": s.sl_pct, "created_ms": int(p["created"] * 1000),
                         "expires_ms": int((p["created"] + lim) * 1000)})
        if rows != self.live.get("pending"):
            self.live = {**self.live, "pending": rows}

    def _close_open(self) -> tuple:
        return self.close_many(self._closable())

    def cmd_rapor(self, args):
        allt = self.storage.closed_trades(0, mode=self.broker.mode)
        week = self.storage.closed_trades(now_ms() - 7 * 86_400_000, mode=self.broker.mode)
        self.notify(fmt.stats_text(week, "Son 7 gun") + "\n\n" + fmt.stats_text(allt, "Tum zamanlar"))

    def cmd_backtest(self, args):
        from .backtest import backtest_symbol

        syms = [a.upper() if "/" in a else f"{a.upper()}/USDT" for a in args if not a.isdigit()] or self.symbols()
        days = next((int(a) for a in args if a.isdigit()), 365)
        days = max(30, min(days, 1095))
        self.notify(f"⏳ Backtest: {esc(', '.join(syms))} · {days} gun · {self.cfg.timeframe}. "
                    f"Veri indiriliyor, sembol basina ~10-30 sn surer…", silent=True)
        ex = self.md.swap[self.cfg.exec_exchange]
        for sym in syms:
            try:
                lines = backtest_symbol(self.cfg, ex, sym, days)
                self.notify(f"📊 <b>Backtest · {esc(sym)}</b>\n<pre>{esc(chr(10).join(lines))}</pre>")
            except Exception as e:  # noqa: BLE001
                self.notify(f"{esc(sym)}: backtest yapilamadi ({esc(type(e).__name__)}: {esc(str(e)[:200])})")
        self.notify(
            "<i>Varsayimlar kotumser: giris sonraki mum acilisi + kayma, ayni mumda SL ve TP varsa SL, "
            "komisyon dahil. Funding/OI filtresi gecmise uygulanmaz. Gecmis sonuc gelecegi garanti etmez.</i>",
            silent=True,
        )

    def cmd_tara(self, args):
        sc = self.scanner
        if sc is None:
            self.notify("Tarayici kapali (SCANNER_ENABLED=false).")
            return
        if args and args[0].lower() in ("yenile", "simdi"):
            sc.trigger()
            self.notify("🔄 Yeni tarama baslatildi; ~1 dk icinde /tara ile bakin.", silent=True)
            return
        lt = sc.latest
        if not lt.get("results"):
            msg = "Henuz bulgu yok." if lt.get("ok") else f"Tarama sonucu yok: {esc(lt.get('error') or '')}"
            self.notify(msg + (" (tarama suruyor)" if sc.running_scan else ""))
            return
        from scanner.service import alert_text
        head = (f"{lt['scanned']} cift tarandi ({lt['liquid_pairs']}/{lt['total_pairs']} likit) · "
                f"{fmt.ts_str(lt['ts'])} · {lt['duration_s']} sn")
        self.notify(alert_text(lt["results"][:10], lt["timeframe"], len(lt["results"])) + "\n" + esc(head))

    def cmd_saglik(self, args):
        """S1: salt okunur saglik ozeti (views.health = panel /api/health = python main.py saglik). Ag istegi yok."""
        h = views.health_from_storage(self.storage, self.cfg, live=self.live, next_cycle_ms=self.next_cycle_ms,
                                      mode=self.broker.mode, vault_locked=self.locked)
        self.notify(views.health_text(h, esc))

    def cmd_neden(self, args):
        """'Neden islem yok?' (salt okunur, ag istegi yok): panel Ana Sayfa ile ayni views.why_no_trade."""
        self.notify("\n\n".join(views.why_text(views.why_no_trade(self.storage.conn, self.cfg, p), esc)
                                for p in views.WHY_PERIODS))

    def cmd_sapma(self, args):
        from . import drift
        r = drift.report(self.storage.closed_trades(0, mode=self.cfg.mode), self.cfg.mode,
                         self.cfg.risk_per_trade_usdt if self.cfg.risk_mode == "risk" else 0.0)
        if self.cfg.risk_mode != "risk":
            self.notify("🧭 Sapma bekcisi yalniz Supertrend (RISK_MODE=risk) modunda calisir.")
            return
        warn = drift.ref_mismatch(self.cfg)
        self.notify(drift.text(r, esc) + (("\n" + esc(warn)) if warn else ""))

    def cmd_karne(self, args):
        from scanner import scorecard
        from . import shadow
        rep = scorecard.report(self.storage.conn, self.round_trip_cost_pct())
        txt = scorecard.report_text(rep, esc=esc, ts_str=fmt.ts_str)
        txt += "\n" + shadow.report_text(shadow.report(self.storage.conn), esc=esc, ts_str=fmt.ts_str,
                                         live=self.cfg.is_live)
        self.notify(txt)

    def round_trip_cost_pct(self) -> float:
        return (2 * self.cfg.fee_rate + self.cfg.slippage_pct / 100) * 100

    def cmd_panel(self, args):
        if self.dashboard is None:
            self.notify("Mobil panel kapali veya baslatilamadi (DASHBOARD_ENABLED / port). Sistem loguna bakin.")
            return
        self.notify("🖥 <b>Mobil panel</b>\nTelefonun tarayicisinda acin (yalnizca bu telefondan calisir):\n"
                    f"<code>{esc(self.dashboard.url)}</code>\n"
                    "<i>Baglanti giris anahtari icerir; kimseyle paylasmayin.</i>\n"
                    + ("🔐 Panel PIN'i ayarli: uygulamayi acip kilit ekraninda PIN'inizi girmeniz yeterli."
                       if (self.cfg.data_dir / "panel_pin.json").exists() else
                       "💡 Her seferinde baglanti kopyalamamak icin Termux'ta bir kez: "
                       "<code>python main.py panel-pin</code>"))

    def cmd_top30(self, args):
        u = self.universe
        if u is None or not u.top:
            self.notify("Top liste henuz yuklenmedi (arka planda aliniyor). Biraz sonra tekrar deneyin.")
            return
        ex = self.md.swap[self.cfg.exec_exchange]
        try:
            self.md._ensure(ex)
        except Exception as e:  # noqa: BLE001
            log.warning("top30 markets: %s", e)  # liste yine gosterilir, vadeli eslesmesi bos kalir
        trading = set(self.symbols())
        self.notify(fmt.top_text(u.top, lambda sym: resolve_perp(ex, sym), trading, u.source_name,
                                 self.cfg.exec_exchange))

    def cmd_meme(self, args):
        u = self.universe
        if u is None or not u.memes:
            self.notify("Meme listesi henuz yuklenmedi (arka planda aliniyor). Biraz sonra tekrar deneyin.")
            return
        if args:
            q = args[0].upper()
            m = next((x for x in u.memes if x.symbol == q or x.id == args[0].lower()), None)
            if m is None:
                self.notify(f"{esc(q)} en hacimli {len(u.memes)} meme coin listesinde yok.")
                return
            self.notify(fmt.meme_detail(m, u.security.get(m.id)))
            return
        pending = sum(1 for m in u.memes if m.id not in u.security or u.security[m.id].level == UNKNOWN)
        self.notify(fmt.meme_text(u.memes, u.security, u.source_name, pending))

    def cmd_dur(self, args):
        self.storage.set("paused", True)
        self.notify("⏸ Yeni islemler duraklatildi. Acik pozisyon (varsa) borsadaki SL/TP ile korunmaya devam eder.")

    def cmd_devam(self, args):
        self.storage.set("paused", False)
        self.storage.set("streak_reset_ms", now_ms())
        self.notify("▶️ Bot aktif. (Ust uste kayip sayaci sifirlandi; gunluk limit gecerliligini korur.)")

    def cmd_oto(self, args):
        if not args or args[0].lower() not in ("ac", "kapat"):
            self.notify(f"Oto islem su an {'ACIK' if self.auto else 'KAPALI'}. Kullanim: /oto ac | /oto kapat")
            return
        on = args[0].lower() == "ac"
        self.storage.set("auto_trade", on)
        self.notify("🤖 Otomatik islem ACIK: sinyaller onaysiz uygulanir." if on
                    else "🖐 Otomatik islem KAPALI: her sinyal onay ister.")

    def cmd_ayarlar(self, args):
        c = self.cfg
        if c.auto_symbols and c.volume_symbols:
            ex = "/".join(e.upper() for e in self.venues.exchanges()) or c.exec_exchange
            n = sum(1 for r in self.venues.rows if r.total_volume >= c.volume_min_usd)
            head = "tum vadeli ciftler" if c.volume_count >= 1000 else f"hacmi en yuksek {c.volume_count} vadeli cift"
            uni = (f"{head} · {ex} (toplam hacim >= {c.volume_min_usd / 1e6:g}M$"
                   + (f", su an {n} coin" if n else "") + f") · fiyat dogrulama {c.min_price_sources} borsa")
        elif c.auto_symbols:
            uni = f"Top {c.universe_size} (CoinGecko hacmi)"
        else:
            uni = f"sabit liste ({len(c.symbols)})"
        lines = [
            "<b>Ayarlar</b> (degistirmek: Termux'ta <code>python main.py ayar ANAHTAR=DEGER</code> + yeniden baslatma)",
            f"Borsa {c.exec_exchange} · Mod {c.mode} · Testnet {c.use_testnet} · oto islem {'acik' if self.auto else 'kapali'}",
            f"Coinler: {esc(uni)} · {c.timeframe}",
            f"Strateji: <b>{c.strategy}</b> · giris: Supertrend({c.st_len},{c.st_mult:g}) donusu + EMA{c.ema_slow} yonu",
        ]
        if c.fixed:
            lines.append(f"Sabit sema: {esc(views.scheme_text(c))} (borsada stop-market; ayar degisince acik "
                         "pozisyonlarin hedefi de guncellenir)")
        elif c.trailing:
            lines.append(f"Risk bazli: islem basi risk {c.risk_per_trade_usdt:g}$ · marjin {c.margin_usdt:g}$ x {c.leverage} · "
                         f"stop ST∓{c.st_stop_atr:g}ATR (%{c.min_sl_pct:g}–%{c.max_sl_pct:g}) · cikis: ST donusu")
        else:
            lines.append(f"Risk bazli: islem basi risk {c.risk_per_trade_usdt:g}$ · SL {c.atr_sl_mult:g}×ATR "
                         f"(%{c.min_sl_pct:g}–%{c.max_sl_pct:g}) · TP {c.tp_r_mult:g}R · BE {c.breakeven_at_r:g}R · "
                         f"maks. {c.max_hold_candles} mum")
        lines += [
            f"Ayni anda en fazla {c.max_open_positions} pozisyon · gunluk max kayip {c.max_daily_loss_usdt:g}$ · "
            f"ust uste kayip limiti {c.max_consecutive_losses} · min bakiye {c.min_equity_usdt:g}$",
            f"Funding limit %{c.funding_limit * 100:g} · komisyon %{c.fee_rate * 100:g} · kayma %{c.slippage_pct:g}",
        ]
        self.notify("\n".join(lines))

    # ------------------------------------------------------------ lifecycle
    def reconcile(self) -> bool:
        """Acilista (ve basarisizsa her dakika) DB ile borsa durumunu esitle.
        NautilusTrader ilkesi: emin olunamiyorsa yeni islem ACMA (fail closed);
        borsadan veri alinamamasi 'pozisyon yok' anlamina gelmez."""
        if not isinstance(self.broker, LiveBroker):
            self.reconciled = True
            return True
        self._last_reconcile_try = time.time()
        try:
            positions = self.broker.all_positions()
        except Exception as e:  # noqa: BLE001
            self.reconciled = False
            self.notify_error("uzlastirma", e)
            return False
        known = {(t.symbol, t.side) for t in self.storage.open_trades() if t.mode == "live"}
        on_ex = {(p["symbol"], p["side"]) for p in positions}
        unknown = sorted(on_ex - known)
        blocked = sorted({sym for sym, _ in unknown})
        previous = set(self.storage.get("blocked_symbols", []))
        self.storage.set("blocked_symbols", blocked)
        for sym, side in unknown:
            if sym not in previous:  # yalnizca YENI durumlar bildirilir
                self.notify(f"⚠️ Borsada botun bilmedigi bir {esc(side)} {esc(sym)} pozisyonu var. "
                            "Bot ona dokunmaz; bu coinde yeni islem acilmaz (kilit, pozisyon kapaninca kalkar).")
        for sym in sorted(previous - set(blocked)):
            self.notify(f"✅ {esc(sym)} kilidi kalkti (bilinmeyen pozisyon kapanmis).", silent=True)
        first = not self.reconciled
        self.reconciled = True
        if first:
            self.monitor()  # DB'de acik ama borsada kapanmis olanlari isler, stop bekcisi calisir
        return True

    def drain_scanner_alerts(self) -> None:
        """Tarayici is parcaciginin kuyruga koydugu uyarilari ANA dongude gonder
        (Telegram istemcisi is parcaciklari arasinda paylasilmaz)."""
        sc = self.scanner
        if sc is None:
            return
        import queue as _q
        for _ in range(3):
            try:
                text = sc.alerts.get_nowait()
            except _q.Empty:
                return
            self.notify(text, silent=True)

    def drain_panel_notices(self) -> None:
        for _ in range(5):
            try:
                text = self.panel_notices.get_nowait()
            except queue.Empty:
                return
            self.notify(text)

    def backup_tick(self) -> None:
        """Gunde bir kez sifreli yedek (bot/backup.py), yalniz `yedek kur` yapildiysa. Ayri is parcaciginda;
        sonucu burada bildirir. Hata islemleri ASLA etkilemez; ertesi gun yeniden denenir."""
        res = getattr(self, "_backup_res", None)
        if res is not None:
            self._backup_res = None
            day, r = res
            self.storage.set("backup:last_day", day)
            if isinstance(r, Exception):
                self.notify(f"⚠️ Gunluk yedek alinamadi: {esc(r)} (yarin yeniden denenecek)", silent=True)
            else:
                self.notify(f"💾 Gunluk yedek alindi: {esc(r['path'].rsplit('/', 1)[-1])} ({r['bytes'] // 1024} KB). "
                            "Arada bir Google Drive'a yukleyin.", silent=True)
            return
        th = getattr(self, "_backup_th", None)
        if th is not None and th.is_alive():
            return
        day = utc_day_start_ms()
        if self.storage.get("backup:last_day") == day:
            return
        from . import backup as B
        base = Path(__file__).resolve().parent.parent
        try:
            if B.load_key(self.cfg.data_dir) is None:
                return
        except Exception as e:  # noqa: BLE001
            self._backup_res = (day, e)
            return

        def job():
            try:
                self._backup_res = (day, B.create(self.cfg.data_dir, base / ".env", B.default_dir(base)))
            except Exception as e:  # noqa: BLE001
                log.warning("gunluk yedek: %s", e)
                self._backup_res = (day, e)
        self._backup_th = threading.Thread(target=job, name="gunluk-yedek", daemon=True)
        self._backup_th.start()

    def weekly_report_text(self, end_ms: int) -> str:
        """S4: [end-7g, end) haftalik rapor metni; hesap views.weekly_report (panel/Telegram ile ayni)."""
        from . import backup as B
        from . import drift
        start = end_ms - 7 * views.DAY_MS
        mode = self.broker.mode
        trades = self.storage.closed_trades(start - 7 * views.DAY_MS, mode=mode)
        try:
            eq = self.broker.equity()
        except Exception as e:  # noqa: BLE001
            log.warning("haftalik rapor bakiye: %s", e)
            eq = None
        reset = self.storage.get("paper_reset_at")
        risk = self.cfg.risk_mode == "risk"
        dr, warn = None, False
        if risk:
            ref = drift.load_ref()
            warn = drift.ref_mismatch(self.cfg, ref) is not None
            dr = drift.report(self.storage.closed_trades(0, mode=self.cfg.mode), self.cfg.mode,
                              self.cfg.risk_per_trade_usdt, ref)
        try:
            backup_on = B.load_key(self.cfg.data_dir) is not None
        except Exception:  # noqa: BLE001
            backup_on = False
        rep = views.weekly_report(
            trades, start, end_ms, risk_per_trade=self.cfg.risk_per_trade_usdt if risk else None,
            equity_now=eq, reset_in_window=bool(mode == "paper" and reset and int(reset) >= start),
            max_daily_loss=self.cfg.max_daily_loss_usdt, mode=mode, drift=dr, drift_warn=warn,
            backup_on=backup_on, backup_last_day=self.storage.get("backup:last_day"))
        extra = []
        for fn in getattr(self, "weekly_extra", ()):   # istege bagli ek bolumler (or. F1b golge); hata yalniz log
            try:
                extra.append(fn(self))
            except Exception as e:  # noqa: BLE001
                log.warning("haftalik rapor ek bolum: %s", e)
        return views.weekly_text(rep, extra_sections=[x for x in extra if isinstance(x, str)])

    def weekly_tick(self) -> None:
        """Her ISO haftada bir kez (UTC Pazartesi) sessiz haftalik rapor; anahtar `weekly:last`. Hata yalniz loglanir,
        ana dongu durmaz; o hafta yeniden denenmez (mesaj seli olmasin)."""
        try:
            from datetime import datetime, timezone
            t = now_ms()
            d = datetime.fromtimestamp(t / 1000, tz=timezone.utc)
            if d.weekday() != 0:
                return
            y, w, _ = d.isocalendar()
            key = f"{y}-W{w:02d}"
            if self.storage.get("weekly:last") == key:
                return
            self.storage.set("weekly:last", key)
            self.notify(self.weekly_report_text(t - t % views.DAY_MS), silent=True)
        except Exception as e:  # noqa: BLE001
            log.warning("haftalik rapor: %s", e)

    def cmd_dominans(self, args):
        self.notify(dominance.text(self.cfg, self.storage.get("dom:state"), now_ms()))

    def cmd_haftalik(self, args):
        try:
            self.notify(self.weekly_report_text(now_ms()))
        except Exception as e:  # noqa: BLE001
            log.warning("haftalik rapor: %s", e)
            self.notify("Haftalik rapor hazirlanamadi (log'a yazildi).")

    def heartbeat(self) -> None:
        """Her UTC gunu bir kez 'bot calisiyor' ozeti. Gelmezse bot durmus demektir."""
        day = utc_day_start_ms()
        if self.storage.get("heartbeat_day") == day:
            return
        self.storage.set("heartbeat_day", day)
        try:
            self.storage.prune_signals(now_ms())
        except Exception as e:  # noqa: BLE001 - bakim hatasi botu durdurmaz
            log.warning("signals temizligi: %s", e)
        prev = self.storage.closed_trades(day - 86_400_000, mode=self.broker.mode)
        prev = [t for t in prev if (t.closed_at or 0) < day]
        try:
            eq = self.broker.equity()
        except Exception:  # noqa: BLE001
            eq = None
        ot = [t for t in self.storage.open_trades() if t.mode == self.broker.mode]
        self.notify(
            f"💓 Bot calisiyor · {self.broker.mode.upper()} · bakiye "
            + (fmt.money(eq) if eq is not None else "?")
            + f" USDT · acik pozisyon {len(ot)} · dun {len(prev)} islem, "
            f"{fmt.usd(views.day_pnl(prev))} USDT",
            silent=True,
        )

    def stop(self, *_):
        self.running = False

    def run(self) -> None:
        _signal.signal(_signal.SIGTERM, self.stop)
        _signal.signal(_signal.SIGINT, self.stop)
        try:
            prev_alive = self.storage.get(ALIVE_KEY)
        except Exception:  # noqa: BLE001
            prev_alive = None
        if self.dom_http is None:  # gercek BTC.D: CoinGecko /global, turda bir istek (anahtarsiz)
            from .coins import Http
            _h = Http()
            self.dom_http = lambda url: _h.get(url, host_gap=6.0)
        self.watchdog = Watchdog(self.cfg.watchdog_min, notify=lambda t: self.tg.send(t))
        self.watchdog.start()
        self.tg.skip_pending()
        self.tg.set_commands(COMMANDS)
        startup = [f"🚀 <b>Bot basladi</b> · {self.broker.mode.upper()} · {esc(self.broker.name)}"]
        if self.locked:
            startup.append("🔒 <b>Kasa KILITLI</b>: API anahtarlari sifreli. Panel → ⚙️ Sistem → Kasa'dan "
                           "parolanizi girin. O zamana kadar yeni islem, stop bekcisi ve uzlastirma calismaz; "
                           "acik pozisyonlarin stoplari borsada durur. (Parolayi Telegram'a YAZMAYIN.)")
        elif isinstance(self.broker, LiveBroker):
            try:
                startup.append(esc(self.broker.self_test()))
            except Exception as e:  # noqa: BLE001
                startup.append(f"🚨 Borsa baglanti testi BASARISIZ: {esc(e)}")
            self._warn_withdraw(startup)
        else:
            startup.append(f"Paper bakiye: {fmt.money(self.broker.equity())} USDT")
            if getattr(self.broker, "reset_note", None):
                startup.append("ℹ️ " + esc(self.broker.reset_note))
        if self.cfg.auto_symbols and self.cfg.volume_symbols:
            mode_txt = ("tum vadeli ciftler" if self.cfg.volume_count >= 1000 else f"VOL{self.cfg.volume_count}") \
                + esc(f" ({'/'.join(e.upper() for e in self.venues.exchanges())}, >= {self.cfg.volume_min_usd / 1e6:g}M$)")
        elif self.cfg.auto_symbols and self.universe:
            mode_txt = f"TOP{self.cfg.universe_size} ({esc(self.universe.source_name)})"
        else:
            mode_txt = esc(", ".join(self.cfg.symbols))
        startup.append(f"{mode_txt} · {self.cfg.timeframe} · oto islem {'acik' if self.auto else 'kapali'}")
        if self.cfg.is_live and self.cfg.vault_file.exists() and self._env_has_keys():
            startup.append("⚠️ .env dosyasinda hala duz metin borsa anahtari var. Kasa kullanilirken bunlar "
                           "yok sayilir; silmek icin Termux'ta: python main.py kasa olustur")
        if self.cfg.dashboard_enabled:
            try:
                from dashboard.server import Dashboard

                from .logger import register_secrets
                self.dashboard = Dashboard(self.cfg, engine=self).start()
                register_secrets([self.dashboard.token])
                startup.append("🖥 Mobil panel hazir: /panel")
            except OSError as e:
                startup.append(f"⚠️ Panel baslatilamadi (port {self.cfg.dashboard_port}: {esc(e)})")
        if self.cfg.scanner_enabled:
            try:
                from scanner.service import Scanner
                self.scanner = Scanner(self.cfg, db_path=self.storage.path).start()
                startup.append(f"🔍 Tarayici: {self.cfg.scan_interval_min} dk'da bir, {self.cfg.scan_timeframe} (/tara)")
            except Exception as e:  # noqa: BLE001
                startup.append(f"⚠️ Tarayici baslatilamadi: {esc(e)}")
        self.notify("\n".join(startup))
        self.startup_gap_notice(prev_alive)
        try:
            self.reconcile()
        except Exception as e:  # noqa: BLE001
            self.notify_error("reconcile", e)
        try:  # TP ayari degistiyse acik pozisyonlarin hedefi de (uzlastirmadan sonra)
            self.retarget_open_tps()
        except Exception as e:  # noqa: BLE001
            self.notify_error("hedef guncelleme", e)

        # Acilista son kapanan mum henuz islenmediyse ve tazeyse hemen analiz et
        self.next_cycle_ms = now_ms()
        while self.running:
            try:
                self.mark_alive()
                self.process_commands()
                self.handle_deferred()
                for u in self.tg.get_updates(timeout=3):
                    self.on_update(u)
                self.process_commands()
                if now_ms() >= self.next_cycle_ms:
                    self.next_cycle_ms = self.compute_next_cycle()
                    if not self.locked:
                        self.run_cycle()
                since = time.time() - self._last_reconcile_try
                if not self.locked and ((not self.reconciled and since >= 60) or since >= 900):
                    self.reconcile()  # basarisizsa 1 dk, sonra 15 dk'da bir
                if not self.locked and time.time() - self.last_monitor >= self.cfg.monitor_interval_sec:
                    self.last_monitor = time.time()
                    self.monitor()
                    self._shadow_call("check_stops")
                self.expire_pending()
                self.publish_pending()
                if not self.locked:
                    self.heartbeat()
                if self.universe is not None:
                    self.universe.tick()  # arka planda tek adim (liste/ag/guvenlik taramasi)
                self.drain_scanner_alerts()
                self.drain_panel_notices()
                self.backup_tick()
                self.weekly_tick()
            except Exception as e:  # noqa: BLE001
                self.notify_error("ana dongu", e)
                time.sleep(5)
        if self.scanner is not None:
            self.scanner.stop()
        if self.dashboard is not None:
            self.dashboard.stop()
        self.notify("🛑 Bot durduruldu. Acik pozisyonlar borsadaki SL/TP emirleriyle korunuyor.")
        self.watchdog.stop()
        self.mark_alive(force=True)  # planli kapanis: yeniden acilista "kapaliydi" abartilmasin
        self.storage.close()

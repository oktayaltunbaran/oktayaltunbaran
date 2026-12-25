"""Ana motor: kurulum, ortak durum ve ana dongu.

Isler ayri dosyalarda, hepsi ayni Engine nesnesinin parcasi:
engine_cycle (tarama turu), engine_trades (islem yasam dongusu),
engine_commands (Telegram + panel komutlari), engine_upkeep (kasa, yedek, raporlar).

Tek is parcacikli (single-threaded) olay dongusu bilincli bir tercihtir:
yaris durumu (race condition) yoktur, Android'de dusuk kaynak kullanir ve
davranisi deterministiktir. Dongu ~5 sn'lik Telegram long-poll ile atar.
"""

from __future__ import annotations

import logging
import queue
import signal as _signal
import time
from typing import Any, Dict, List, Optional

import ccxt

from . import fmt
from .clock import now_ms
from .coins import CoinUniverse
from .config import Settings
from .exchanges import MarketData, perp_symbol
from .execution import LiveBroker, LockedBroker, PaperBroker
from .risk import check_guards, utc_day_start_ms
from .storage import Storage
from .strategy import Strategy
from .telegram_api import Telegram, esc
from .watchdog import ALIVE_KEY, AliveMark, Watchdog, gap_message
from .engine_commands import COMMANDS, CommandsMixin
from .engine_cycle import CycleMixin
from .engine_trades import TradesMixin
from .engine_upkeep import UpkeepMixin

log = logging.getLogger("bot.engine")


class Engine(CycleMixin, TradesMixin, CommandsMixin, UpkeepMixin):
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

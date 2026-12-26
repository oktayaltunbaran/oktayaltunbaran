"""Tarama turu: coin evreni, analiz, sinyal secimi ve golge olcumler (Engine'in parcasi; durum Engine.__init__'te)."""

from __future__ import annotations

import logging
import secrets
import time
from typing import Any, Dict, List, Optional

import ccxt

from dashboard.api import analysis_to_dict

from . import dominance, fmt, views
from .clock import now_ms
from .coins import RISKY
from .exchanges import MarketSnapshot, asof, closed_candles, resolve_perp
from .risk import RiskReject, size_fixed, size_position
from .strategy import Analysis
from .telegram_api import esc

log = logging.getLogger("bot.engine")


class CycleMixin:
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
        """Coinin mum/fiyat alinacagi borsa (EXEC_EXCHANGE'de varsa her zaman orasi). Acik islem acildigi borsada kalir:
        coin listeden duserse ya da sonradan baska borsada listelenirse (orada yeterli mum yok) islem yonetimsiz kalmaz."""
        ex = self.storage.open_exchange(symbol, self.broker.mode)
        return ex if ex in self.md.swap else self.venues.venue(symbol)

    def broker_label(self, symbol: str) -> str:
        """Islem mesajindaki borsa adi. Simulasyonda fiyatin alindigi borsa: coin islem borsasinda yoksa Bybit / OKX."""
        return f"{self.venue(symbol)} (paper)" if self.broker.mode == "paper" else self.broker.name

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
        candles = closed_candles(raw, self.cfg.timeframe_ms, asof(self.md, self.venue(symbol), symbol, self.cfg.timeframe))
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
            # Son mumun fiyat yonuyle kiyaslanir (yalniz bilgi satiri): olcum yalniz sinyalde / istekte alindigi icin
            # onceki kayit gunler oncesinden olabilir; iki mumdan eskisi kullanilmaz
            prev = self.storage.prev_oi(symbol, snap.ts - self.cfg.timeframe_ms // 2, snap.ts - 2 * self.cfg.timeframe_ms)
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
    def _closed_bar(self) -> int:
        """Son kapanan mumun acilis zamani (ms)."""
        tf = self.cfg.timeframe_ms
        return now_ms() // tf * tf - tf

    def run_cycle(self) -> None:
        """Bir tarama turu. Nasil biterse bitsin (tamam, ag yok, kapatma istegi, hata) turda bakilamayan acik islemleri
        `manage_due` ustlenir."""
        if not self._clock_ok():
            return
        self._tour_bar = self._closed_bar()
        if self.locked:  # canli, anahtar yok: tur atlanir; kasa acilinca acik islemlere yine `manage_due` bakar
            return
        cand: List[tuple] = []  # bulunan, henuz acilmasi denenmemis sinyaller
        try:
            self._tour(cand)
        except Exception:
            # Beklenmeyen hata: bakilamayan coinler bu mumu kaybetmesin; sinyal taze sayildigi surece yeniden denenir
            if now_ms() - self._tour_bar - self.cfg.timeframe_ms <= self.cfg.timeframe_ms // 4:
                self.next_cycle_ms = now_ms() + 120_000
            raise
        finally:
            self._tour_left = set()
            # Tur yarida kaldiysa (kapatma, ag yok, hata) bu sinyallerin "mum islendi" isaretini sil ki devam turunda /
            # yeniden baslatmada (hala tazeyse) tekrar degerlendirilsin.
            for an, _, _ in cand:
                self.storage.set(f"last_bar:{an.symbol}", None)

    CLOCK_TOLERANCE_S = 60

    def _clock_ok(self) -> bool:
        """Mumun kapandigina telefon saatiyle karar verilir. Saat ileriyse kapanmamis mumla islem yapilir; geriyse
        simulasyon giristen onceki fiyatlara bakar. 60 sn'ye kadar sapmada mumun borsada da kapanmasi beklenir;
        fazlasinda tur atlanir ve haber verilir."""
        ahead = self.md.clock_ahead(self.cfg.exec_exchange) if hasattr(self.md, "clock_ahead") else None
        if ahead is None:
            if self._clock_bad:
                self.next_cycle_ms = now_ms() + 120_000
            return not self._clock_bad
        bad = abs(ahead) > self.CLOCK_TOLERANCE_S
        if bad != self._clock_bad:
            self._clock_bad = bad
            self.notify(f"🕰 <b>Telefonun saati yanlış</b>: borsa saatinden {fmt.dur(int(abs(ahead) * 1000))} "
                        f"{'ileride' if ahead > 0 else 'geride'}. Yanlış saatle mumun kapandığı anlaşılamaz: tarama durdu, "
                        "yeni işlem açılmaz. Android Ayarlar → Tarih ve saat → otomatik saati açın; bot 2 dakikada bir "
                        "yeniden bakar." if bad else "🕰 Telefonun saati düzeldi; tarama sürüyor.")
        if bad:
            log.warning("telefon saati borsadan %.0f sn sapmis, tur atlandi", ahead)
            self.next_cycle_ms = now_ms() + 120_000
            return False
        early = ahead * 1000 - (now_ms() - self._closed_bar() - self.cfg.timeframe_ms)
        if early > 0:
            self.next_cycle_ms = now_ms() + int(early) + 2000
            return False
        return True

    def _tour(self, cand: List[tuple]) -> None:
        cfg = self.cfg
        if getattr(self.broker, "reset_pending", False):
            note = self.broker.apply_pending_reset()
            if note:
                self.notify("ℹ️ " + esc(note))
        summary: List[str] = []
        bar_close_limit = cfg.timeframe_ms // 4  # mum kapanisindan sonra en fazla 30 dk (2s icin)
        t_start = time.time()
        analyses: Dict[str, Any] = {}
        syms = self.symbols()
        syms, fast_n = self._fast_first(syms)
        self._tour_left = set(syms)  # sirasi gelmemis coinler: tur ici izleme one gecmesin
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
                    cand.clear()
            if self.running:
                self._wait_prefetch(futs.get(sym))
            if not self.running:
                # Kapatma istendi (sv restart / TERM): yuzlerce coinlik turu bitirmeyi bekleme. Kapanirken yeni
                # islem acilmaz; bulunan sinyaller yeniden baslatmada islenir (run_cycle isaretlerini siler).
                self.live = {**self.live, "cycle_progress": None}
                self._cancel_prefetch()
                log.info("tur %d/%d coinde durduruldu (kapatma istegi)", i, len(syms))
                return
            self.live = {**self.live, "cycle_progress": (i, len(syms))}
            self.poll_quick()
            self.process_urgent_commands()  # panelden Kapat / Tumunu kapat / Acil durdurma beklemez
            self._cycle_monitor()
            if net_fail >= 8:
                # Ag/borsa erisimi yok: yuzlerce coinde 15 sn'lik zaman asimlarini beklemek yerine
                # turu yarida birak, 2 dk sonra kaldigi yerden dene (islenen mumlar tekrar islenmez).
                self.live = {**self.live, "cycle_progress": None}
                self._cancel_prefetch()
                self.next_cycle_ms = now_ms() + 120_000
                self.notify(f"📡 Borsaya ulaşılamıyor (üst üste {net_fail} ağ hatası). Tarama {i}/{len(syms)}'de "
                            "durdu; 2 dk sonra kaldığı yerden devam edecek.", silent=True)
                return
            self._tour_left.discard(sym)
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
                f"{esc(sym)}: {fmt.px(an.close)} · {an.bias} · RSI {fmt.num(an.rsi, 0)} · ADX {fmt.num(an.adx, 0)}"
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

        if not self.running:  # son coinde gelen kapatma: yine islem acma
            self.live = {**self.live, "cycle_progress": None}
            return
        self.live = {**self.live, "analyses": analyses or self.live.get("analyses", {}),
                     "last_cycle_ms": now_ms(), "cycle_seconds": time.time() - t_start, "cycle_progress": None}
        if cfg.cycle_report and summary:
            self.notify("🕑 <b>2s mum kapanışı</b>\n" + "\n".join(summary), silent=True)
        self._addon_call("tick")  # F1b golge: yalniz olcer
        self._dominance_tick(syms)
        self._open_candidates(cand)
        cand.clear()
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
            self.notify("⏸ Sinyal atlandı: borsa ile uzlaştırma henüz başarılı olmadı (güvenli tarafta kalınıyor).",
                        silent=True)
            return
        blocked = set(self.storage.get("blocked_symbols", []))
        skip([x for x in cand if x[0].symbol in blocked], "skipped_blocked")
        cand = [x for x in cand if x[0].symbol not in blocked]
        open_now = [t for t in self.storage.open_trades() if t.mode == self.broker.mode]
        waiting = {e["symbol"] for e in self.live_entries().values()}  # canli: sonucu belirsiz giris emri yer tutar
        skip([x for x in cand if x[0].symbol in waiting], "entry_pending")
        cand = [x for x in cand if x[0].symbol not in waiting]
        held = {t.symbol for t in open_now}
        slots = self.cfg.max_open_positions - len(open_now) - len(waiting)
        skip([x for x in cand if x[0].symbol in held], "skipped_open_position")
        cand = [x for x in cand if x[0].symbol not in held]  # ayni sembolde ikinci pozisyon yok
        # Tur icinde izleme de kapatabilir: bu mumda kapanan coine ayni mumda yeniden giris yok (run_cycle ile ayni kural)
        again = {x[0].symbol for x in cand if self._closed_during(x[0].symbol, x[0].bar_ts)}
        skip([x for x in cand if x[0].symbol in again], "skipped_just_closed")
        cand = [x for x in cand if x[0].symbol not in again]
        if slots <= 0 or not cand:
            if cand:
                skip(cand, "skipped_max_positions")
                self.notify(
                    f"ℹ️ Sinyal(ler) atlandı: açık pozisyon sayısı limitte ({self.cfg.max_open_positions}): "
                    + ", ".join(f"{esc(a.symbol)} {a.signal.side}" for a, _, _ in cand),
                    silent=True,
                )
            return
        guard, _ = self.guards()
        if not guard.allowed:
            skip(cand, "skipped_guard", guard.reason)
            self.notify(f"⏸ Sinyal atlandı: {esc(guard.reason)}", silent=True)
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
        for k, (an, snap, oi) in enumerate(cand[:slots]):
            if k and self.cfg.is_live:
                self._cycle_monitor()  # canlida her acilis saniyeler surer; oncekiler izlemesiz kalmaz
            try:
                self.handle_signal(an, snap, oi)
            except Exception as e:  # noqa: BLE001 - bir sinyalin hatasi sonrakileri dusurmesin
                self.storage.log_signal(an.symbol, an.signal.side, "open_failed", type(e).__name__)
                self.notify_error(f"sinyal {an.symbol}", e)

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
                self._cycle_monitor()

    def _cycle_monitor(self) -> None:
        """Tur ici izleme; hatasi turu (ve bulunan sinyalleri) dusurmez."""
        try:
            self.monitor_tick()
        except Exception as e:  # noqa: BLE001
            self.notify_error("izleme", e)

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
            cache = getattr(self.md, "_candles", None) or {}
            tf = self.cfg.timeframe
            candles = {s: closed_candles(list(cache.get((self.venue(s), s, tf)) or []), self.cfg.timeframe_ms,
                                         asof(self.md, self.venue(s), s, tf)) for s in syms}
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

    def handle_signal(self, an: Analysis, snap, oi) -> None:
        s = an.signal
        if s is None:  # assert degil: python -O ile kaldirilmaz
            raise ValueError("handle_signal: sinyalsiz analiz")
        try:
            plan = self.plan_for(s.symbol, s.side, s.sl_dist)
        except RiskReject as e:
            self.storage.log_signal(s.symbol, s.side, "risk_reject", str(e))
            self.notify(f"{fmt.side_label(s.side)} {esc(s.symbol)} sinyali <b>risk kuralı</b> nedeniyle reddedildi:\n{esc(e)}")
            return
        except Exception as e:  # noqa: BLE001
            self.storage.log_signal(s.symbol, s.side, "open_failed", type(e).__name__)
            self.notify_error(f"boyutlama {s.symbol}", e)
            return

        if self.auto:
            self.notify(fmt.signal_text(an, plan, snap, oi, self.cfg, self.broker_label(s.symbol), None))
            self.execute(an)
            return
        pid = secrets.token_hex(4)
        self.pending[pid] = {"an": an, "created": time.time(), "msg_id": None}
        buttons = [[
            {"text": "✅ Pozisyonu aç", "callback_data": f"open:{pid}"},
            {"text": "❌ Geç", "callback_data": f"skip:{pid}"},
        ]]
        mid = self.notify(fmt.signal_text(an, plan, snap, oi, self.cfg, self.broker_label(s.symbol),
                                          self.cfg.confirm_timeout_min),
                          buttons=buttons)
        self.pending[pid]["msg_id"] = mid
        self.storage.log_signal(s.symbol, s.side, "awaiting_confirm", {"pid": pid})

"""Islem yasam dongusu: acma, izleme, stop tasima, kapatma, onay ve borsayla uzlastirma (Engine'in parcasi)."""

from __future__ import annotations

import logging
import time
from typing import Dict, List, Optional

import ccxt

from . import fmt
from .clock import elapsed, now_ms
from .execution import EntryPending, ExecutionError, LiveBroker, UnprotectedPosition
from .logger import scrub
from .risk import RiskReject, fixed_tp_frac, implied_tp_roi
from .storage import Trade
from .strategy import Analysis
from .telegram_api import esc

log = logging.getLogger("bot.engine")


def _why(st, reason: str) -> str:
    """Kapatma nedeni. Simulasyonda kapatma aninda stopun/hedefin zaten calismis oldugu anlasilirsa broker onu bildirir."""
    return reason if st.exit_reason in (None, "MANUEL") else st.exit_reason


class TradesMixin:
    def manage_due(self) -> None:
        """Turda yonetilemeyen acik Supertrend islemleri (emir/mum hatasi, gec yayinlanan mum, yarida kalan tur, tarama
        listesinden cikan coin): sonraki 2s mum beklenmez, her izlemede yeniden denenir. Mum ve kural ayni; yeni mumda once
        tur bakar. Hatada bu izleme icin birakilir (ag yokken her coinde zaman asimi beklenmesin); en eski deneme one gecer."""
        bar = self._closed_bar()
        if self._tour_bar != bar:
            return
        due: Dict[str, List[Trade]] = {}
        for t in self._closable():
            if t.tp <= 0 and t.symbol not in self._tour_left and max(t.opened_bar_ts, t.meta.get("managed_bar") or 0) < bar:
                due.setdefault(t.symbol, []).append(t)
        for sym in sorted(due, key=lambda s: self._manage_try.get(s, 0.0)):
            self.mark_alive()
            self._manage_try[sym] = time.time()
            try:
                an = self.analyze_symbol(sym, with_market=False)[0]
            except ccxt.NetworkError as e:
                log.warning("yonetim %s: %s", sym, e)
                return
            except Exception as e:  # noqa: BLE001
                self.notify_error(f"analiz {sym}", e)
                continue
            if not all([self.manage_trailing(t, an) for t in due[sym]]):
                return

    def manage_trailing(self, t: Trade, an: Analysis) -> bool:
        """Supertrend islemi: her yeni 2s kapanista
        1) Supertrend ters yone dondu -> piyasa emriyle cik
        2) aksi halde borsadaki felaket stopunu (ST cizgisi -/+ k*ATR) yalnizca LEHTE tasi.
        False: yapilamadi; mum 'yonetildi' sayilmaz, `manage_due` yeniden dener."""
        if an.st_dir is None or an.st_line is None or an.bar_ts <= t.opened_bar_ts:
            return True
        before = t.meta.get("managed_bar") or 0
        if before == an.bar_ts:
            return True
        t.meta["managed_bar"] = an.bar_ts

        def failed(what: str, e: Exception) -> bool:
            t.meta["managed_bar"] = before
            self.storage.update_trade(t)
            self.notify_error(f"{t.symbol} {what}, yeniden denenecek", e)
            return False
        if an.st_dir != t.direction:
            try:
                self._close_now(t, "ST-DONUS", auto=True)
            except Exception as e:  # noqa: BLE001
                return failed("supertrend çıkışı", e)
            return True
        new_sl = self.strategy.st_stop(an.st_line, an.atr, t.side)
        if t.direction * (new_sl - t.sl) <= 0:
            self.storage.update_trade(t)
            return True
        try:
            price = self.broker.last_price(t.symbol)
            if (t.side == "long" and new_sl >= price) or (t.side == "short" and new_sl <= price):
                self.storage.update_trade(t)
                return True  # fiyat zaten stopun otesinde; borsa stopu/kapanis halleder
            t.sl_order_id = self.broker.move_stop(t, new_sl)
            old = t.sl
            t.sl = new_sl
            t.meta.setdefault("stops", []).append([now_ms(), old, new_sl])   # yalniz kayit (islem ayrintisi)
            self.storage.update_trade(t)
            self.notify(f"🔁 {esc(t.symbol)} iz süren stop: <code>{fmt.px(old)}</code> → <code>{fmt.px(new_sl)}</code>",
                        silent=True)
        except Exception as e:  # noqa: BLE001
            return failed("stop taşıma", e)
        return True

    def execute(self, an: Analysis) -> Optional[Trade]:
        s = an.signal
        if s is None:
            raise ValueError("execute: sinyalsiz analiz")
        open_now = [t for t in self.storage.open_trades() if t.mode == self.broker.mode]
        if any(t.symbol == s.symbol for t in open_now):
            self.storage.log_signal(s.symbol, s.side, "skipped_open_position")
            self.notify(f"⛔ {esc(s.symbol)} için zaten açık pozisyon var; yeni işlem açılmadı.")
            return None
        waiting = self.live_entries()  # sonucu belirsiz giris emirleri: pozisyon cikabilir, yer tutar
        if any(e["symbol"] == s.symbol for e in waiting.values()):
            self.storage.log_signal(s.symbol, s.side, "entry_pending")
            self.notify(f"⛔ {esc(s.symbol)} için önceki giriş emrinin sonucu bekleniyor; yeni işlem açılmadı.")
            return None
        if len(open_now) + len(waiting) >= self.cfg.max_open_positions:
            self.storage.log_signal(s.symbol, s.side, "skipped_max_positions")
            self.notify(f"⛔ Açık pozisyon limiti dolu ({self.cfg.max_open_positions}); işlem açılmadı.")
            return None
        guard, _ = self.guards()
        if not guard.allowed:
            self.storage.log_signal(s.symbol, s.side, "skipped_guard", guard.reason)
            self.notify(f"⛔ İşlem açılmadı: {esc(guard.reason)}")
            return None
        unsafe: Optional[str] = None
        info = {"bar_ts": s.bar_ts, "meta": {"signal_close": s.entry_ref, "atr": s.atr, "adx": an.adx, "rsi": an.rsi,
                                              "strategy": self.cfg.strategy, "risk_mode": self.cfg.risk_mode}}
        kw = {"info": info} if isinstance(self.broker, LiveBroker) else {}
        try:
            price = self.broker.last_price(s.symbol)
            d = 1 if s.side == "long" else -1
            drift_r = d * (price - s.entry_ref) / s.sl_dist
            if drift_r > 0.5:
                raise RiskReject(f"Fiyat sinyalden bu yana lehte {fmt.num(drift_r)}R kaçtı; R:R bozuldu")
            if drift_r < -0.5:
                raise RiskReject(f"Fiyat sinyalden bu yana aleyhte {fmt.num(drift_r)}R gitti; kurulum bozuldu")
            plan = self.plan_for(s.symbol, s.side, s.sl_dist, entry=price)
            if self.cfg.fixed:
                sl_dist, tp_dist = abs(plan.entry - plan.sl), abs(plan.tp - plan.entry)
            else:
                sl_dist = s.sl_dist
                tp_dist = 0.0 if self.cfg.trailing else s.sl_dist * self.cfg.tp_r_mult
            res = self.broker.open_position(s.symbol, s.side, plan, sl_dist, tp_dist, **kw)
        except RiskReject as e:
            self.storage.log_signal(s.symbol, s.side, "risk_reject", str(e))
            self.notify(f"⛔ İşlem açılmadı: {esc(e)}")
            return None
        except UnprotectedPosition as e:  # pozisyon borsada: unutma, kaydet; izleme kapanana kadar dener
            log.critical("UnprotectedPosition: %s", e)
            res, unsafe = e.res, str(e)
        except EntryPending as e:
            log.error("EntryPending: %s", e)
            self.storage.log_signal(s.symbol, s.side, "entry_pending")
            self.last_monitor = 0.0  # ilk firsatta yeniden bak
            self.notify(f"⏳ <b>{esc(s.symbol)}</b>: {esc(e)}. Bot emri izliyor: pozisyon çıkarsa stopunu koyup kaydeder, "
                        "çıkmazsa haber verir. Yeni emir gönderilmez.")
            return None
        except ExecutionError as e:
            self.storage.log_signal(s.symbol, s.side, "open_failed", type(e).__name__)
            self.notify(f"🚨 <b>Yürütme hatası</b>: {esc(e)}")
            log.error("ExecutionError: %s", e)
            return None
        except Exception as e:  # noqa: BLE001
            self.storage.log_signal(s.symbol, s.side, "open_failed", type(e).__name__)
            self.notify_error("işlem açma", e)
            return None

        return self._record_open(s.symbol, s.side, res, info, unsafe, now_ms())

    def _record_open(self, symbol: str, side: str, res: dict, info: dict, unsafe: Optional[str], opened_at: int) -> Trade:
        """Borsada/simulasyonda acilmis pozisyonu kaydeder ve bildirir."""
        mi = self.broker.market_info(symbol)
        entry = float(res["entry"])
        t = Trade(
            mode=self.broker.mode,
            exchange=self.venue(symbol) if self.broker.mode == "paper" else self.cfg.exec_exchange,
            symbol=symbol,
            side=side,
            qty=float(res["qty"]),
            contract_size=mi.contract_size,
            entry_price=entry,
            initial_sl=float(res["sl"]),
            sl=float(res["sl"]),
            tp=float(res["tp"]),
            risk_usdt=abs(entry - float(res["sl"])) * float(res["qty"]) * mi.contract_size,
            notional_usdt=entry * float(res["qty"]) * mi.contract_size,
            opened_at=opened_at,
            opened_bar_ts=info["bar_ts"],
            liq_price=res.get("liq"),
            sl_order_id=res.get("sl_order_id"),
            tp_order_id=res.get("tp_order_id"),
            meta={**info["meta"],
                  **({"must_close": True} if unsafe is not None else {}),
                  # canli: pos_ts = borsa saatiyle giris (kapanis kaniti), lost_ids = yaniti kaybolan SL/TP denemeleri
                  **{k: res[k] for k in ("pos_ts", "lost_ids") if k in res},
                  **({"tp_roi_pct": self.cfg.tp_roi_pct} if self.cfg.fixed and float(res["tp"]) > 0 else {})},
        )
        self.storage.insert_trade(t)
        if res.get("cid"):
            self.broker.entry_done(res["cid"])  # ancak kayit diske yazildiktan sonra unutulur
        self.storage.log_signal(symbol, side, "opened", {"trade_id": t.id})
        if unsafe is not None:
            self.notify(f"🚨🚨 <b>{esc(symbol)} pozisyonu KAPATILAMADI</b>: {esc(unsafe)}\nİşlem kaydedildi; bot kapatmayı "
                        "yeniden deneyecek. Borsa uygulamasından elle kontrol edin!")
            return t
        self.notify(fmt.trade_open_text(t, self.broker_label(symbol)))
        return t

    # ------------------------------------------------------------ sonucu belirsiz giris emirleri (yalniz canli)
    ENTRY_ALARM_SEC = 600

    def live_entries(self) -> dict:
        return self.broker.entries() if isinstance(self.broker, LiveBroker) else {}

    def resolve_entries(self) -> None:
        """Emir gitti ama pozisyon gorunmediyse her izlemede yeniden bakar. Pozisyon cikarsa stop konur ve islem
        kaydedilir; borsa emrin gerceklesmedigini soylerse kayit silinir. Okuma hatasinda hicbir sey varsayilmaz."""
        for cid, e in self.live_entries().items():
            sym, side = e["symbol"], e["side"]
            if any(t.mode == "live" and t.symbol == sym and t.side == side for t in self.storage.open_trades()):
                self.broker.entry_done(cid)  # islem kaydedilmis, bot isareti silemeden kapanmis
                continue
            self.mark_alive()
            unsafe, res = None, None
            try:
                state, res = self.broker.resolve_entry(cid, e)
            except UnprotectedPosition as x:
                log.critical("UnprotectedPosition: %s", x)
                state, res, unsafe = "found", x.res, str(x)
            except ExecutionError as x:  # pozisyon bulundu, guvensizdi, kapatildi
                self.storage.log_signal(sym, side, "open_failed", type(x).__name__)
                self.notify(f"🚨 <b>{esc(sym)}</b> geç görünen pozisyon: {esc(x)}")
                continue
            except Exception as x:  # noqa: BLE001
                self.notify_error(f"giriş emri {sym}", x)
                state = "wait"
            if state == "found":
                info = {"bar_ts": e["at"] // self.cfg.timeframe_ms * self.cfg.timeframe_ms, "meta": {}, **e["info"]}
                self._record_open(sym, side, res, info, unsafe, int(e["at"]))
            elif state == "gone":
                self.broker.entry_done(cid)
                self.storage.log_signal(sym, side, "open_failed", "gone")
                self.notify(f"ℹ️ <b>{esc(sym)}</b> {esc(side)} girişi kaydedilmedi: {esc(res)}")
            elif now_ms() - max(e["at"], e.get("alarm", 0)) >= self.ENTRY_ALARM_SEC * 1000:
                self.broker.entry_alarm(cid, now_ms())
                self.notify(f"🚨 <b>{esc(sym)}</b> {esc(side)} giriş emrinin sonucu hâlâ belirsiz. Borsa uygulamasından elle "
                            "kontrol edin; bot da bakmaya devam ediyor.")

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
                self.storage.update_trade(t)  # canli: yaniti kaybolan hedef emrinin numarasi (meta.lost_ids) unutulmasin
                lines.append(f"⚠️ {esc(t.symbol)}: hedef güncellenemedi, eski hedef ({fmt.px(t.tp)}) geçerli: {esc(e)}")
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
            head = (f"🎯 <b>Hedef güncellendi</b> (ayar: %{fmt.g(c.tp_roi_pct)} ROI; önceki hedefler "
                    f"%{', %'.join(sorted(froms))} idi)"
                    if n else "🎯 Hedef güncelleme")
            self.notify("\n".join([head] + lines + ["Stoplar ve miktarlar değişmedi."]))
        return n

    # ------------------------------------------------------------ monitor
    def monitor_tick(self) -> None:
        """Acik pozisyonlari en gec MONITOR_INTERVAL_SEC'te bir izler. Ana donguden ve tarama turunun icinden (coin
        aralarinda, mum beklerken) cagrilir; tur dakikalarca sursa da stop bekcisi ve simulasyon izleme durmaz."""
        if self.locked or elapsed(self.last_monitor) < self.cfg.monitor_interval_sec:
            return
        self.last_monitor = time.time()
        self.monitor()
        self._shadow_call("check_stops")

    def monitor(self) -> None:
        if isinstance(self.broker, LiveBroker):
            self.broker.drop_leftovers()
        self.resolve_entries()
        for t in self.storage.open_trades():
            self.mark_alive()  # cok pozisyonda ag zaman asimlari bekciyi yaniltmasin
            if t.mode != self.broker.mode:
                continue
            try:  # bir islemin hatasi (kapanisini kaydetmek dahil) digerlerinin izlenmesini durdurmaz
                st = self.broker.check(t)
                for n in st.notes:
                    self.notify(esc(n))
                if not st.open:
                    self.finalize(t, st.exit_price, st.exit_reason or "?")
                    self._lock_soon(st)
                    continue
            except Exception as e:  # noqa: BLE001
                self.notify_error(f"izleme {t.symbol}", e)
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
                            self.notify(f"🛡 {esc(t.symbol)} stop başabaşa taşındı: <code>{fmt.px(new_sl)}</code>")
                        except Exception as e:  # noqa: BLE001
                            self.notify_error("stop taşıma", e)
            # Zaman stopu
            held = (now_ms() - (t.opened_bar_ts + self.cfg.timeframe_ms)) // self.cfg.timeframe_ms
            if self.cfg.max_hold_candles > 0 and held >= self.cfg.max_hold_candles:
                try:
                    self._close_now(t, f"ZAMAN ({held} mum)", auto=True)
                    continue
                except Exception as e:  # noqa: BLE001
                    self.notify_error("zaman stopu", e)
            self.storage.update_trade(t)
        self.manage_due()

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
        with self.storage.atomic():  # islem kaydi + simulasyon bakiyesi birlikte: surec arada oldurulurse K/Z kaybolmasin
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

    # ------------------------------------------------------------ ortak islemler (Telegram + panel)
    def approve_pending(self, pid: str) -> tuple:
        p = self.pending.pop(pid, None)
        if p is None:
            return False, "Bu sinyal artık geçerli değil (onaylandı, geçildi veya süresi doldu)."
        an: Analysis = p["an"]
        if elapsed(p["created"]) > self.cfg.confirm_timeout_min * 60:
            self._expired(p)
            return False, "Onay süresi dolmuş."
        if p.get("msg_id"):
            self.tg.edit(p["msg_id"], f"⏳ {esc(an.symbol)} {an.signal.side} onaylandı, emir gönderiliyor…")
        t = self.execute(an)
        return (t is not None), ("Pozisyon açıldı." if t is not None else "Pozisyon açılmadı (gerekçe mesajda).")

    def reject_pending(self, pid: str) -> tuple:
        p = self.pending.pop(pid, None)
        if p is None:
            return False, "Bu sinyal artık geçerli değil."
        an: Analysis = p["an"]
        self.storage.log_signal(an.symbol, an.signal.side, "user_skip")
        if p.get("msg_id"):
            self.tg.edit(p["msg_id"], f"❌ <s>{esc(an.symbol)} {an.signal.side}</s> — geçildi")
        return True, "Sinyal geçildi."

    def expire_pending(self) -> None:
        lim = self.cfg.confirm_timeout_min * 60
        for pid in [k for k, v in self.pending.items() if elapsed(v["created"]) > lim]:
            self._expired(self.pending.pop(pid))

    def _expired(self, p: dict) -> None:
        an: Analysis = p["an"]
        self.storage.log_signal(an.symbol, an.signal.side, "expired")
        if p.get("msg_id"):
            self.tg.edit(p["msg_id"], f"⌛ {esc(an.symbol)} {an.signal.side} sinyalinin onay süresi doldu.")

    def _closable(self) -> List[Trade]:
        """Bu modda (paper/live) kapatilabilecek acik islemler; baska moddakiler bu broker'la kapatilamaz."""
        return [t for t in self.storage.open_trades() if t.mode == self.broker.mode]

    def _close_now(self, t: Trade, reason: str, **kw) -> None:
        """Piyasadan kapatir ve kaydeder. Kapandigi dogrulanamazsa istisna: islem acik kalir. auto=True: botun kendi karari."""
        st = self.broker.close_position(t, **kw)
        for n in st.notes:
            self.notify(esc(n))
        self.finalize(t, st.exit_price, _why(st, reason))
        self._lock_soon(st)

    def _lock_soon(self, st) -> None:
        """Coinde kullanicinin kendi pozisyonu goruldu: 15 dk beklenmeden uzlastirilir, coin yeni isleme kilitlenir."""
        if st.foreign:
            self._last_reconcile_try = 0.0

    def _close_one(self, t: Trade) -> tuple:
        """(ok, hata_metni, net_kz). Hata her zaman donulur; genel bildirim kisitlamasina takilmaz."""
        try:
            self._close_now(t, "MANUEL")
            return True, "", t.pnl_usdt or 0.0
        except Exception as e:  # noqa: BLE001
            log.exception("kapatma %s", t.symbol)
            errs = (self.live.get("errors") or [])[-19:] + [{"ts": now_ms(), "where": f"kapatma {t.symbol}",
                                                              "msg": scrub(f"{type(e).__name__}: {str(e)}")[:200]}]
            self.live = {**self.live, "errors": errs}
            return False, f"{type(e).__name__}: {str(e)[:150]}", 0.0

    def close_trade(self, trade_id: int) -> tuple:
        t = next((x for x in self._closable() if x.id == trade_id), None)
        if t is None:
            return False, "Bu pozisyon açık değil (zaten kapanmış olabilir)."
        ok, err, _ = self._close_one(t)
        return (True, f"{t.symbol} kapatıldı.") if ok else (False, f"{t.symbol} kapatılamadı: {err}")

    def close_many(self, trades: List[Trade]) -> tuple:
        """Telegram + panel + acil durdurma icin ortak toplu kapatma; sonuc ozeti her zaman doner."""
        if not trades:
            return False, "Açık pozisyon yok."
        done, net, fails = 0, 0.0, []
        for t in trades:
            ok, err, pnl = self._close_one(t)
            if ok:
                done += 1
                net += pnl
            else:
                fails.append(f"❌ {esc(t.symbol)}: {esc(err)}")
        head = ("✅" if not fails else "⚠️") + f" <b>{done}/{len(trades)} pozisyon kapatıldı</b> · net {fmt.usd(net)} USDT"
        tail = ("\n" + "\n".join(fails) + "\nKapanmayanlar açık ve stopları duruyor; /kapat ile tekrar deneyin.") \
            if fails else ""
        return not fails, head + tail

    def emergency_stop(self, close_all: bool) -> tuple:
        """ACİL DURDURMA: yeni islem yok, oto islem kapali, bekleyen onaylar iptal;
        istenirse tum pozisyonlar piyasadan kapatilir. Borsadaki stoplar acik
        pozisyonlari korumaya devam eder (kapatilmazsa)."""
        self.storage.set("paused", True)
        self.storage.set("auto_trade", False)
        n_pending = len(self.pending)
        for pid in list(self.pending):
            self.reject_pending(pid)
        open_before = len([t for t in self.storage.open_trades() if t.mode == self.broker.mode])
        if close_all:
            self._close_open()
        waiting = len(self.live_entries()) if close_all else 0
        left = len([t for t in self.storage.open_trades() if t.mode == self.broker.mode])
        self.notify(
            "🚨 <b>ACİL DURDURMA</b>\n⏸ Yeni işlemler durduruldu · 🖐 oto işlem kapatıldı · "
            f"{n_pending} bekleyen onay iptal edildi"
            + (f"\n{open_before - left}/{open_before} pozisyon kapatıldı" if close_all else
               f"\nAçık pozisyonlar ({open_before}) {fmt.guarded_by(self.broker.mode)}")
            + ("\n⚠️ Kapatılamayan pozisyon var, borsayı kontrol edin!" if close_all and left else "")
            + (f"\n⏳ {waiting} giriş emrinin sonucu bekleniyor; pozisyon çıkarsa hemen kapatılacak" if waiting else "")
            + "\nSürdürmek için: /devam"
        )
        return (not close_all or left == 0), "Acil durdurma uygulandı." + (f" {left} pozisyon kapatılamadı!" if left and close_all else "")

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
        waiting = self.broker.close_when_found() if isinstance(self.broker, LiveBroker) else 0
        ok, msg = self.close_many(self._closable())
        return ok, msg + (f"\n⏳ {waiting} giriş emrinin sonucu bekleniyor; pozisyon çıkarsa hemen kapatılacak." if waiting else "")

    # ------------------------------------------------------------ lifecycle
    def reconcile(self) -> bool:
        """Acilista (ve basarisizsa her dakika) DB ile borsa durumunu esitle.
        NautilusTrader ilkesi: emin olunamiyorsa yeni islem ACMA (fail closed);
        borsadan veri alinamamasi 'pozisyon yok' anlamina gelmez."""
        if not isinstance(self.broker, LiveBroker):
            self.reconciled = True
            return True
        self._last_reconcile_try = time.time()
        self.resolve_entries()  # once kendi yarim kalan girisleri: "bilinmeyen pozisyon" sanilmasin
        previous = set(self.storage.get("blocked_symbols", []))
        try:
            positions = self.broker.all_positions(previous)  # kilit tek bos okumayla kalkmaz
        except Exception as e:  # noqa: BLE001
            self.reconciled = False
            self.notify_error("uzlaştırma", e)
            return False
        known = {(t.symbol, t.side) for t in self.storage.open_trades() if t.mode == "live"}
        known |= {(e["symbol"], e["side"]) for e in self.live_entries().values()}  # bunlar izleniyor
        on_ex = {(p["symbol"], p["side"]) for p in positions}
        unknown = sorted(on_ex - known)
        blocked = sorted({sym for sym, _ in unknown})
        self.storage.set("blocked_symbols", blocked)
        for sym, side in unknown:
            if sym not in previous:  # yalnizca YENI durumlar bildirilir
                self.notify(f"⚠️ Borsada botun bilmediği bir {esc(side)} {esc(sym)} pozisyonu var. "
                            "Bot ona dokunmaz; bu coinde yeni işlem açılmaz (kilit, pozisyon kapanınca kalkar).")
        for sym in sorted(previous - set(blocked)):
            self.notify(f"✅ {esc(sym)} kilidi kalktı (bilinmeyen pozisyon kapanmış).", silent=True)
        first = not self.reconciled
        self.reconciled = True
        if first:
            self.monitor()  # DB'de acik ama borsada kapanmis olanlari isler, stop bekcisi calisir
        return True

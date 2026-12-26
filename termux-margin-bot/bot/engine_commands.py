"""Telegram komutlari ve panel komut kuyrugu: ikisi de ayni kod yolundan gecer (Engine'in parcasi)."""

from __future__ import annotations

import logging
import queue
import re
import secrets
import threading
import time
from typing import Any, Dict

import ccxt

from . import dominance, fmt, views
from .clock import elapsed, now_ms
from .coins import UNKNOWN
from .exchanges import resolve_perp
from .logger import scrub
from .risk import utc_day_start_ms
from .telegram_api import esc, plain

log = logging.getLogger("bot.engine")

COMMANDS = [
    ("durum", "Bot, bakiye ve risk durumu"),
    ("saglik", "Tek mesajda bot sağlığı (yaşam işareti, tur, limitler, yedek)"),
    ("neden", "Neden yeni işlem yok? Son mum, 24 saat, 7 gün"),
    ("analiz", "Tüm sembolleri şimdi analiz et (işlem açmaz)"),
    ("pozisyon", "Açık pozisyon ayrıntısı"),
    ("kapat", "Açık pozisyonu piyasa fiyatından kapat"),
    ("rapor", "Performans istatistikleri"),
    ("dur", "Yeni işlem açmayı duraklat"),
    ("devam", "Duraklatmayı kaldır"),
    ("oto", "Otomatik işlem: /oto ac | /oto kapat"),
    ("backtest", "Geçmiş veride test: /backtest [ETH] [gün]"),
    ("panel", "Mobil panel bağlantısı (telefonun tarayıcısında açın)"),
    ("tara", "Akıllı tarayıcının en güçlü bulguları (/tara yenile)"),
    ("karne", "Tarayıcı bulgularının 4s/24s sonraki gerçek sonucu"),
    ("sapma", "Supertrend paper sonucu geçmiş banda göre (K0 bekçisi)"),
    ("haftalik", "Son 7 günün özeti (her Pazartesi kendiliğinden gelir)"),
    ("dominans", "BTC + BTC.D durumu (4 durumlu matris) ve filtre"),
    ("top30", "24s hacme göre en büyük 30 coin"),
    ("meme", "En hacimli 30 meme coin + ağ + güvenlik: /meme PEPE ayrıntı"),
    ("kasa", "Şifreli API anahtarı kasasının durumu"),
    ("ayarlar", "Geçerli ayarlar"),
    ("yardim", "Komut listesi"),
]


class CommandsMixin:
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
            try:
                self.on_callback(cq)
            except Exception as e:  # noqa: BLE001 - tur icinden de cagrilir; tarama yarida kalmasin
                self._failed("tuş", e)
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
            self._failed(f"/{cmd}", e)

    def _failed(self, what: str, e: Exception) -> None:
        """Kullanicinin istegi sessizce kaybolmasin: hata bildirimi kisitlamasindan bagimsiz yanit verilir."""
        before = self._last_err_notice
        self.notify_error(what, e)
        if self._last_err_notice == before:  # genel hata bildirimi kisitlandi
            self.notify(f"⚠️ {esc(what)} çalıştırılamadı: <code>{esc(type(e).__name__)}: {esc(str(e)[:200])}</code>")

    def on_callback(self, cq: Dict[str, Any]) -> None:
        data = cq.get("data") or ""
        action, _, pid = data.partition(":")
        if action == "close":
            self._on_close_press(cq, pid)
            return
        if action == "skip":
            ok, msg = self.reject_pending(pid)
            self.tg.answer_callback(cq["id"], "Geçildi" if ok else msg)
            return
        if action == "open":
            if pid not in self.pending:
                self.tg.answer_callback(cq["id"], "Bu sinyal artık geçerli değil")
                return
            self.tg.answer_callback(cq["id"], "Emir gönderiliyor…")
            self.approve_pending(pid)
            return
        self.tg.answer_callback(cq["id"], "Bu sinyal artık geçerli değil")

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
            f"Oto işlem: {'AÇIK' if self.auto else 'KAPALI (onaylı)'} · {'⏸ DURAKLATILDI' if self.paused else '▶️ aktif'}",
            f"Bakiye: {fmt.money(eq)} USDT" if eq is not None else "Bakiye: okunamadı",
            f"Açık pozisyon: {len([t for t in ot if t.mode == self.broker.mode])}" + self._other_mode_note(),
            f"Risk: {'✅ işlem açılabilir' if guard.allowed else '⛔ ' + esc(guard.reason)}",
            f"Sonraki analiz: {fmt.ts_str(self.next_cycle_ms)}",
            self._symbols_line(),
        ]
        prog = self.live.get("cycle_progress")
        if prog:
            lines.append(f"Tarama sürüyor: {prog[0]}/{prog[1]} coin")
        day = self.storage.closed_trades(utc_day_start_ms(), mode=self.broker.mode)
        lines.append(f"Bugün: {len(day)} işlem, {fmt.usd(views.day_pnl(day))} USDT")
        self.notify("\n".join(lines))

    def _symbols_line(self) -> str:
        syms = self.symbols()
        names = [x.split("/")[0] for x in syms]
        shown = ", ".join(names[:25]) + (f" … (+{len(names) - 25})" if len(names) > 25 else "")
        return f"Semboller ({len(syms)}): {esc(shown)} · {self.cfg.timeframe}"

    def _coin(self, name: str) -> str:
        """Kullanicinin yazdigi ad -> bot sembolu: 'pepe' -> '1000PEPE/USDT' (listede yoksa yazildigi gibi)."""
        return self.venues.resolve(name) or (name.upper() if "/" in name else f"{name.upper()}/USDT")

    def _between_coins(self) -> bool:
        """Uzun komutta coinler arasinda: izleme, kapat tuslari ve panel acil komutlari beklemez. False: bot kapaniyor."""
        self.poll_quick()
        self.process_urgent_commands()
        self._cycle_monitor()
        return self.running

    def cmd_analiz(self, args):
        syms = [] if args else self.symbols()
        if len(syms) > 2:
            rows, net_fail = [], 0
            for sym in syms:
                if not self._between_coins():
                    return
                try:
                    rows.append(self.analyze_symbol(sym, with_market=False)[0])
                    net_fail = 0
                except ccxt.NetworkError as e:
                    net_fail += 1
                    log.warning("ozet %s: %s", sym, e)
                    if net_fail >= 8:
                        self.notify(f"📡 Borsaya ulaşılamıyor; analiz {len(rows)} coinde durdu.")
                        break
                except Exception as e:  # noqa: BLE001
                    log.warning("ozet %s: %s", sym, e)
            self.notify(fmt.summary_text(rows, self.cfg.timeframe))
            return
        for sym in [self._coin(a) for a in args] or syms:
            try:
                an, snap, oi = self.analyze_symbol(sym)
                self.notify(fmt.analysis_text(an, snap, oi, self.cfg.timeframe), silent=True)
            except Exception as e:  # noqa: BLE001
                self.notify(f"{esc(sym)}: analiz yapılamadı ({esc(type(e).__name__)}: {esc(str(e)[:200])})")

    def _other_mode_note(self) -> str:
        other = [t for t in self.storage.open_trades() if t.mode != self.broker.mode]
        return (f"\nℹ️ Ayrıca {len(other)} adet {esc(other[0].mode)} pozisyonu var (bu modda "
                f"{esc(self.broker.mode)} gösterilmez/kapatılamaz).") if other else ""

    def cmd_pozisyon(self, args):
        rows = views.position_rows(self._closable(), self.broker.last_price, self.cfg.leverage,
                                   fee_rate=self.cfg.fee_rate, slip_pct=self.cfg.slippage_pct)
        note = self._other_mode_note()
        if not rows:
            self.notify("Açık pozisyon yok." + note)
            return
        for r in rows:
            tgt = (f"Hedef {fmt.px(r['tp'])}" + (f" (hedefte {fmt.num(r['tp_roi'], 0, True)}% ROI, brüt)"
                                                  if r["tp_roi"] is not None else "")) if r["tp"] else "Çıkış: Supertrend dönüşü"
            self.notify("\n".join([
                f"{fmt.side_label(r['side'])} <b>{esc(r['symbol'])}</b> · {esc(r['mode'])}",
                f"Giriş {fmt.px(r['entry'])} · Şimdi {fmt.px(r['mark'])}",
                f"Stop {fmt.px(r['sl'])}{' (BE)' if r['breakeven'] else ''} · {tgt} · Liq {fmt.px(r['liq'])}",
                f"Anlık K/Z (giriş fiyatına göre): <b>{fmt.usd(r['upnl'])} USDT</b>"
                + (f" ({fmt.num(r['roi_pct'], 1, True)}% ROI)" if r["roi_pct"] is not None else ""),
                f"Şimdi kapatırsan ≈ <b>{fmt.usd(r['upnl_net'])} USDT</b>"
                + (f" ({fmt.num(r['roi_net_pct'], 1, True)}% ROI)" if r["roi_net_pct"] is not None else "")
                + (f" · {fmt.num(r['r_net'], 1, True)}R" if r["r_net"] is not None else "")
                + " (komisyon + kayma dahil)",
                f"Stop çalışırsa ≈ {fmt.usd(r['stop_net'])} USDT",
                f"Açılış {fmt.ts_str(r['opened_at'])}",
            ]))
        if len(rows) > 1:
            s = views.open_summary(rows)
            self.notify(f"<b>Toplam {s['n']} pozisyon</b>\nHepsi şimdi kapanırsa ≈ {fmt.usd(s['net'])} USDT\n"
                        f"Hepsi stopta kapanırsa ≈ {fmt.usd(s['all_stop'])} USDT")
        if note:
            self.notify(note.strip())

    def cmd_kapat(self, args):
        trades = self._closable()
        other = [t for t in self.storage.open_trades() if t.mode != self.broker.mode]
        note = (f"\nℹ️ {len(other)} adet {esc(other[0].mode)} pozisyonu bu modda ({esc(self.broker.mode)}) "
                "kapatılamaz." if other else "")
        if not trades:
            self.notify("Açık pozisyon yok." + note)
            return
        nonce = secrets.token_hex(4)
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
        rows.append([{"text": f"⚠️ Tümünü kapat ({len(trades)})", "callback_data": f"close:{nonce}:all"}])
        # Sure menu gonderilirken baslar: fiyatlarin toplanmasi (27 pozisyon, yavas ag) onay suresinden yemesin
        self.pending_close = {nonce: {"t": time.time(), "ids": {t.id for t in trades}, "used": set()}}
        self.notify(f"Hangi pozisyon piyasa fiyatından kapatılsın? ({self.CLOSE_CONFIRM_SEC} sn geçerli; "
                    "K/Z komisyon hariç)" + note, buttons=rows)

    def _on_close_press(self, cq: Dict[str, Any], rest: str) -> None:
        nonce, _, target = rest.partition(":")
        menu = self.pending_close.get(nonce)
        if menu is None or not target:
            self.tg.answer_callback(cq["id"], "Bu menü geçersiz; /kapat ile yenisini isteyin")
            return
        if elapsed(menu["t"]) > self.CLOSE_CONFIRM_SEC:
            self.pending_close.pop(nonce, None)
            self.tg.answer_callback(cq["id"], "Onay süresi doldu; /kapat ile tekrar isteyin")
            return
        if target in menu["used"] or "all" in menu["used"]:
            self.tg.answer_callback(cq["id"], "Bu tuş zaten işlendi")
            return
        if target == "all":
            menu["used"].add("all")
            self.pending_close.pop(nonce, None)
            trades = [t for t in self._closable() if t.id in menu["ids"]]
            self.tg.answer_callback(cq["id"], "Kapatılıyor…")
            mid = (cq.get("message") or {}).get("message_id")
            if mid:
                self.tg.edit(mid, "⏳ Tüm pozisyonlar kapatılıyor… (bu menü kullanıldı)")
            _, msg = self.close_many(trades)
            self.notify(msg)
            return
        if not target.isdigit() or int(target) not in menu["ids"]:
            self.tg.answer_callback(cq["id"], "Bu menü geçersiz; /kapat ile yenisini isteyin")
            return
        menu["used"].add(target)
        self.tg.answer_callback(cq["id"], "Kapatılıyor…")
        ok, msg = self.close_trade(int(target))
        if not ok:
            self.notify(f"❌ {esc(msg)}")

    # ------------------------------------------------------------ panel komut kuyrugu
    PANEL_ACTIONS = {"approve", "reject", "close", "close_all", "pause", "resume", "auto_on", "auto_off", "emergency",
                     "unlock", "lock"}

    # Tur sirasinda (yuzlerce coin, dakikalar) HEMEN islenen panel komutlari: yalniz riski azaltanlar
    # (Telegram'daki kapat tuslariyla ayni kural). Islem acan/kasa degistiren komutlar tur bitimini bekler.
    URGENT_PANEL_ACTIONS = {"close", "close_all", "emergency", "pause", "auto_off", "reject"}

    SECRET_ARGS = ("passphrase",)

    def cmd_kasa(self, args):
        st = self.vault_status()
        txt = {
            "none": "🔐 Kasa yok. Canlı moda geçmeden önce Termux'ta: <code>python main.py kasa olustur</code>",
            "present": "🔐 Kasa var; paper modda kullanılmıyor.",
            "locked": "🔒 Kasa KİLİTLİ. Panel → ⚙️ Sistem → Kasa'dan parolanızı girin.",
            "unlocked": "🔓 Kasa açık; anahtarlar yalnızca bellekte. Kilitlemek için panel → Sistem → Kasa.",
        }[st]
        self.notify(txt + "\n<i>Güvenlik: parolanızı asla Telegram'a yazmayın.</i>")

    def submit(self, action: str, args: Dict[str, Any], timeout: float = 30.0) -> Dict[str, Any]:
        """Panel is parcacigindan cagrilir. Komut ANA dongude, Telegram ile ayni kod yolunda
        calisir; sonuc gelene kadar beklenir (en fazla ``timeout``)."""
        item = {"action": action, "args": args, "event": threading.Event(), "result": None}
        self.commands.put(item)
        if not item["event"].wait(timeout):
            return {"ok": None, "message": "İşlem kuyrukta; bot meşgul. Sonucu birazdan Telegram'da göreceksiniz.",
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
        msg = scrub(msg)
        item["result"] = {"ok": ok, "message": msg, "messages": [plain(m) for m in captured][-6:]}
        item["event"].set()
        try:
            self.storage.log_signal(str(item["args"].get("symbol") or "-"), None, f"panel:{item['action']}",
                                    {"ok": ok, "args": item["args"], "message": msg})
        except Exception as e:  # noqa: BLE001 - kayit hatasi yapilan isi ve paneldeki yaniti etkilemez
            log.warning("panel komutu kaydedilemedi: %s", e)

    def _run_command(self, action: str, args: Dict[str, Any]) -> tuple:
        if action not in self.PANEL_ACTIONS:
            return False, "Bilinmeyen işlem"
        label = {"approve": "sinyal onayı", "reject": "sinyal geçme", "close": "pozisyon kapatma",
                 "close_all": "tüm pozisyonları kapatma", "pause": "duraklatma", "resume": "sürdürme",
                 "auto_on": "oto işlem aç", "auto_off": "oto işlem kapat", "emergency": "ACİL DURDURMA",
                 "unlock": "kasa kilidini açma", "lock": "kasayı kilitleme"}[action]
        self.notify(f"🖥 Panel işlemi: <b>{esc(label)}</b>", silent=action not in ("approve", "close", "close_all",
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
            return True, "Yeni işlemler duraklatıldı."
        if action == "resume":
            self.cmd_devam([])
            return True, "Bot aktif."
        if action in ("auto_on", "auto_off"):
            self.cmd_oto(["ac" if action == "auto_on" else "kapat"])
            return True, "Oto işlem " + ("açıldı." if action == "auto_on" else "kapatıldı.")
        if action == "emergency":
            return self.emergency_stop(bool(args.get("close_all")))
        return False, "Bilinmeyen işlem"

    def cmd_rapor(self, args):
        allt = self.storage.closed_trades(0, mode=self.broker.mode)
        week = self.storage.closed_trades(now_ms() - 7 * 86_400_000, mode=self.broker.mode)
        self.notify(fmt.stats_text(week, "Son 7 gün") + "\n\n" + fmt.stats_text(allt, "Tüm zamanlar"))

    BACKTEST_MAX = 5

    def cmd_backtest(self, args):
        from .backtest import backtest_symbol

        syms = [self._coin(a) for a in args if not a.isdigit()] or self.symbols()
        if len(syms) > self.BACKTEST_MAX:  # coin basina 10-30 sn: yuzlerce coin ana donguyu saatlerce tutardi
            self.notify(f"Hangi coin? En çok {self.BACKTEST_MAX} coin yazın. Örnek: <code>/backtest ETH 365</code>")
            return
        days = next((int(a) for a in args if a.isdigit()), 365)
        days = max(30, min(days, 1095))
        self.notify(f"⏳ Backtest: {esc(', '.join(syms))} · {days} gün · {self.cfg.timeframe}. "
                    f"Veri indiriliyor, sembol başına ~10-30 sn sürer…", silent=True)
        for sym in syms:
            if not self._between_coins():
                return
            try:
                lines = backtest_symbol(self.cfg, self.md.swap[self.venue(sym)], sym, days)
                self.notify(f"📊 <b>Backtest · {esc(sym)}</b>\n<pre>{esc(chr(10).join(lines))}</pre>")
            except Exception as e:  # noqa: BLE001
                self.notify(f"{esc(sym)}: backtest yapılamadı ({esc(type(e).__name__)}: {esc(str(e)[:200])})")
        self.notify(
            "<i>Varsayımlar kötümser: giriş sonraki mum açılışı + kayma, aynı mumda SL ve TP varsa SL, "
            "komisyon dahil. Funding/OI filtresi geçmişe uygulanmaz. Geçmiş sonuç geleceği garanti etmez.</i>",
            silent=True,
        )

    def cmd_tara(self, args):
        sc = self.scanner
        if sc is None:
            self.notify("Tarayıcı kapalı (SCANNER_ENABLED=false).")
            return
        if args and args[0].lower() in ("yenile", "simdi"):
            sc.trigger()
            self.notify("🔄 Yeni tarama başlatıldı; ~1 dk içinde /tara ile bakın.", silent=True)
            return
        lt = sc.latest
        if not lt.get("results"):
            msg = "Henüz bulgu yok." if lt.get("ok") else f"Tarama sonucu yok: {esc(lt.get('error') or '')}"
            self.notify(msg + (" (tarama sürüyor)" if sc.running_scan else ""))
            return
        from scanner.service import alert_text
        head = (f"{lt['scanned']} çift tarandı ({lt['liquid_pairs']}/{lt['total_pairs']} likit) · "
                f"{fmt.ts_str(lt['ts'])} · {fmt.num(lt['duration_s'], 0)} sn")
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
            self.notify("🧭 Sapma bekçisi yalnız Supertrend (RISK_MODE=risk) modunda çalışır.")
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
            self.notify("Mobil panel kapalı veya başlatılamadı (DASHBOARD_ENABLED / port). Sistem loguna bakın.")
            return
        self.notify("🖥 <b>Mobil panel</b>\nTelefonun tarayıcısında açın (yalnızca bu telefondan çalışır):\n"
                    f"<code>{esc(self.dashboard.url)}</code>\n"
                    "<i>Bağlantı giriş anahtarı içerir; kimseyle paylaşmayın.</i>\n"
                    + ("🔐 Panel PIN'i ayarlı: uygulamayı açıp kilit ekranında PIN'inizi girmeniz yeterli."
                       if (self.cfg.data_dir / "panel_pin.json").exists() else
                       "💡 Her seferinde bağlantı kopyalamamak için Termux'ta bir kez: "
                       "<code>python main.py panel-pin</code>"))

    def cmd_top30(self, args):
        u = self.universe
        if u is None or not u.top:
            self.notify("Top liste henüz yüklenmedi (arka planda alınıyor). Biraz sonra tekrar deneyin.")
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
            self.notify("Meme listesi henüz yüklenmedi (arka planda alınıyor). Biraz sonra tekrar deneyin.")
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
        self.notify("⏸ Yeni işlemler duraklatıldı. Açık pozisyonlar (varsa) " + fmt.guarded_by(self.broker.mode) + ".")

    def cmd_devam(self, args):
        self.storage.set("paused", False)
        self.storage.set("streak_reset_ms", now_ms())
        self.notify("▶️ Bot aktif. (Üst üste kayıp sayacı sıfırlandı; günlük limit geçerliliğini korur.)")

    def cmd_oto(self, args):
        if not args or args[0].lower() not in ("ac", "aç", "kapat"):
            self.notify(f"Oto işlem şu an {'AÇIK' if self.auto else 'KAPALI'}. Kullanım: /oto ac | /oto kapat")
            return
        on = args[0].lower() in ("ac", "aç")
        self.storage.set("auto_trade", on)
        self.notify("🤖 Otomatik işlem AÇIK: sinyaller onaysız uygulanır." if on
                    else "🖐 Otomatik işlem KAPALI: her sinyal onay ister.")

    def cmd_ayarlar(self, args):
        c, g = self.cfg, fmt.g
        if c.auto_symbols and c.volume_symbols:
            ex = "/".join(e.upper() for e in self.venues.exchanges()) or c.exec_exchange
            n = sum(1 for r in self.venues.rows if r.total_volume >= c.volume_min_usd)
            head = "tüm vadeli çiftler" if c.volume_count >= 1000 else f"hacmi en yüksek {c.volume_count} vadeli çift"
            uni = (f"{head} · {ex} (toplam hacim >= {fmt.big(c.volume_min_usd)}"
                   + (f", şu an {n} coin" if n else "") + f") · fiyat doğrulama {c.min_price_sources} borsa")
        elif c.auto_symbols:
            uni = f"Top {c.universe_size} (CoinGecko hacmi)"
        else:
            uni = f"sabit liste ({len(c.symbols)})"
        lines = [
            "<b>Ayarlar</b> (değiştirmek: Termux'ta <code>python main.py ayar ANAHTAR=DEĞER</code> + yeniden başlatma)",
            f"Borsa {c.exec_exchange} · Mod {c.mode} · Testnet {c.use_testnet} · oto işlem {'açık' if self.auto else 'kapalı'}",
            f"Coinler: {esc(uni)} · {c.timeframe}",
            f"Strateji: <b>{c.strategy}</b> · giriş: Supertrend({c.st_len}/{fmt.g(c.st_mult)}) dönüşü + EMA{c.ema_slow} yönü",
        ]
        if c.fixed:
            lines.append(f"Sabit şema: {esc(views.scheme_text(c))} ({'borsada stop-market; ' if c.is_live else ''}ayar "
                         "değişince açık pozisyonların hedefi de güncellenir)")
        elif c.trailing:
            lines.append(f"Risk bazlı: işlem başı risk {g(c.risk_per_trade_usdt)}$ · marjin {g(c.margin_usdt)}$ x {c.leverage} · "
                         f"stop ST∓{g(c.st_stop_atr)}ATR (%{g(c.min_sl_pct)}–%{g(c.max_sl_pct)}) · çıkış: ST dönüşü")
        else:
            lines.append(f"Risk bazlı: işlem başı risk {g(c.risk_per_trade_usdt)}$ · SL {g(c.atr_sl_mult)}×ATR "
                         f"(%{g(c.min_sl_pct)}–%{g(c.max_sl_pct)}) · TP {g(c.tp_r_mult)}R · BE {g(c.breakeven_at_r)}R · "
                         f"maks. {c.max_hold_candles} mum")
        lines += [
            f"Aynı anda en fazla {c.max_open_positions} pozisyon · günlük max kayıp {g(c.max_daily_loss_usdt)}$ · "
            f"üst üste kayıp limiti {c.max_consecutive_losses} · min bakiye {g(c.min_equity_usdt)}$",
            f"Funding limit %{g(c.funding_limit * 100)} · komisyon %{g(c.fee_rate * 100)} · kayma %{g(c.slippage_pct)}",
        ]
        self.notify("\n".join(lines))

    def cmd_dominans(self, args):
        self.notify(dominance.text(self.cfg, self.storage.get("dom:state"), now_ms()))

    def cmd_haftalik(self, args):
        try:
            self.notify(self.weekly_report_text(now_ms()))
        except Exception as e:  # noqa: BLE001
            log.warning("haftalik rapor: %s", e)
            self.notify("Haftalık rapor hazırlanamadı (log'a yazıldı).")

"""Kasa, gunluk yedek, haftalik rapor, gunluk ozet ve bildirim kuyruklari (Engine'in parcasi)."""

from __future__ import annotations

import logging
import queue
import threading
from pathlib import Path
from typing import List

from . import fmt, views
from .clock import now_ms
from .config import ExchangeKeys
from .execution import LiveBroker, LockedBroker
from .risk import utc_day_start_ms
from .telegram_api import esc

log = logging.getLogger("bot.engine")


class UpkeepMixin:
    def _weekly_addon(self) -> str:
        from . import addon_shadow
        return addon_shadow.summary(self.storage.conn, self.cfg.risk_per_trade_usdt)

    def _weekly_tol(self) -> str:
        from . import tol_shadow
        return tol_shadow.summary(self.storage.conn)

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
            lines.append("⚠️ Anahtarın çekim izni doğrulanamadı; borsada çekim izninin KAPALI olduğunu kontrol edin.")
        elif perm:
            lines.append("🚨 <b>Anahtarda ÇEKİM izni AÇIK</b>. Bot çekim yapmaz ama anahtar çalınırsa bakiye "
                         "boşaltılabilir. Borsada çekim izni kapalı yeni anahtar oluşturun.")

    def unlock(self, passphrase: str) -> tuple:
        from .logger import register_secrets
        from .vault import VaultError, WrongPassphrase, load

        if not self.cfg.is_live:
            return False, "Paper modda kasa gerekmez (anahtar kullanılmaz)."
        if not self.locked:
            return True, "Kasa zaten açık."
        wait = self.vault_guard.wait_seconds()
        if wait:
            return False, f"Çok fazla hatalı deneme. {wait} sn sonra tekrar deneyin."
        try:
            keys = load(self.cfg.vault_file, passphrase)
        except WrongPassphrase:
            self.vault_guard.fail()
            log.warning("Kasa: hatali parola denemesi (%d)", self.vault_guard.failures)
            if self.vault_guard.failures in (3, 6, 10):
                self.notify(f"🔐 Kasaya {self.vault_guard.failures} kez hatalı parola girildi.")
            return False, "Parola yanlış."
        except VaultError as e:
            return False, str(e)
        ex = self.cfg.exec_exchange
        k = keys.get(ex)
        if k is None or not k.present:
            return False, f"Kasada {ex.upper()} anahtarı yok (python main.py kasa ekle {ex})."
        if ex == "okx" and not k.password:
            return False, "Kasadaki OKX anahtarında passphrase eksik."
        register_secrets([v for kk in keys.values() for v in (kk.api_key, kk.secret, kk.password)])
        self.cfg.keys[ex] = k
        try:
            broker = LiveBroker(self.cfg, self.storage)
            test = broker.self_test()
        except Exception as e:  # noqa: BLE001
            self.cfg.keys[ex] = ExchangeKeys()
            log.warning("Kasa acildi ama borsa testi basarisiz: %s", e)
            return False, f"Parola doğru ama borsa bağlantısı başarısız: {type(e).__name__}: {str(e)[:150]}"
        if broker.withdraw_enabled():
            self.cfg.keys[ex] = ExchangeKeys()
            self.notify("🚨 <b>Kasa açılmadı</b>: API anahtarında ÇEKİM izni açık. Bot çekim izni olan anahtarla "
                        "çalışmaz. Borsada yalnızca okuma + vadeli işlem izinli yeni anahtar oluşturup "
                        "<code>python main.py kasa ekle</code> ile kaydedin.")
            return False, "Anahtarda çekim izni açık — güvenlik için reddedildi."
        self.vault_guard.ok()
        self.broker = broker
        self.reconciled = False
        self._last_reconcile_try = 0.0  # ana dongu hemen uzlastirma yapar (fail-closed)
        self.last_monitor = 0.0
        lines = [f"🔓 <b>Kasa açıldı</b> · {esc(test)}"]
        self._warn_withdraw(lines)
        lines.append("Anahtarlar yalnızca bellekte. Uzlaştırma başlıyor; ardından işlemler normal devam eder.")
        self.notify("\n".join(lines))
        return True, "Kasa açıldı."

    def lock(self) -> tuple:
        if not self.cfg.is_live or not self.cfg.vault_file.exists():
            return False, "Kilitlenecek kasa yok (yalnızca canlı modda, kasa varken)."
        if self.locked:
            return True, "Kasa zaten kilitli."
        self.broker = LockedBroker(self.cfg)
        self.cfg.keys[self.cfg.exec_exchange] = ExchangeKeys()
        self.pending.clear()
        self.publish_pending()
        self.notify("🔒 <b>Kasa kilitlendi</b>: anahtarlar bellekten silindi. Yeni işlem, stop bekçisi ve "
                    "uzlaştırma durdu; açık pozisyonların stopları borsada duruyor.")
        return True, "Kasa kilitlendi."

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
                self.notify(f"⚠️ Günlük yedek alınamadı: {esc(r)} (yarın yeniden denenecek)", silent=True)
            else:
                self.notify(f"💾 Günlük yedek alındı: {esc(r['path'].rsplit('/', 1)[-1])} ({r['bytes'] // 1024} KB). "
                            "Arada bir Google Drive'a yükleyin.", silent=True)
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
            f"💓 Bot çalışıyor · {self.broker.mode.upper()} · bakiye "
            + (fmt.money(eq) if eq is not None else "?")
            + f" USDT · açık pozisyon {len(ot)} · dün {len(prev)} işlem, "
            f"{fmt.usd(views.day_pnl(prev))} USDT",
            silent=True,
        )

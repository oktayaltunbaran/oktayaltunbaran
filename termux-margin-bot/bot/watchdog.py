"""S3 servis bekcisi: yasam isareti, takilma bekcisi, acilis bildirimi.

- Yasam isareti: meta anahtari `alive_ms` (int, ms, UTC) en cok 60 sn'de bir yazilir (her coinde degil).
  /saglik bu anahtari okur: ADI ve BICIMI degismez. Duzgun kapanista da yazilir (planli yeniden baslatma
  "kapaliydi" sayilmasin).
- Bekci: ayri daemon is parcacigi, bellekteki son ilerleme zamanini (monotonic) izler. WATCHDOG_MIN dakika
  ilerleme yoksa loglar, Telegram'a kisa uyari dener (zaman asimli) ve servis altinda (BOT_SUPERVISED)
  `os._exit(1)` ile cikar: runit yeniden baslatir, acilista mevcut uzlastirma calisir. On planda
  (termux/run.sh) yalniz uyarir, cikmaz. time.monotonic Android uykusunda ilerlemez: uyku takilma sayilmaz.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Optional

log = logging.getLogger("bot.watchdog")

ALIVE_KEY = "alive_ms"
ALIVE_EVERY_MS = 60_000
GAP_NOTICE_MS = 15 * 60_000
TR_TZ = timezone(timedelta(hours=3))  # Turkiye UTC+3 (yaz saati yok)


def tf_label(tf: str) -> str:
    """'2h' -> '2s', '15m' -> '15dk', '1d' -> '1g' (Turkce kisaltma)."""
    unit = {"m": "dk", "h": "s", "d": "g", "w": "hf"}.get(tf[-1:], tf[-1:])
    return tf[:-1] + unit


def closed_bars_between(prev_ms: int, now_ms: int, tf_ms: int) -> int:
    """(prev, now] araliginda kapanan mum sayisi."""
    return max(0, now_ms // tf_ms - prev_ms // tf_ms)


def gap_message(prev_ms: Optional[int], now_ms: int, tf_ms: int, tf: str) -> Optional[str]:
    """Kapali kalma suresi > 15 dk ise acilis bildirimi; yoksa (ilk kurulum, kisa/planli, saat geri) None."""
    if prev_ms is None:
        return None
    try:
        prev_ms = int(prev_ms)
    except (TypeError, ValueError):
        return None
    gap = now_ms - prev_ms
    if gap <= GAP_NOTICE_MS:
        return None
    mins = gap // 60_000
    h, m = divmod(mins, 60)
    dur = f"{h} sa {m} dk" if h else f"{m} dk"
    hm = datetime.fromtimestamp(prev_ms / 1000, TR_TZ).strftime("%H:%M")
    n = closed_bars_between(prev_ms, now_ms, tf_ms)
    return (f"🔁 Bot yeniden başladı · yaklaşık {dur} kapalıydı (son işaret {hm} TR saati) · "
            f"bu arada kapanan {tf_label(tf)} mum: {n}\n"
            "kaçırılan mumlarda yeni işlem açılmadı; açık pozisyonlar kontrol ediliyor")


class AliveMark:
    """`alive_ms` yazimini kisitlar (en cok every_ms'de bir). DB hatasi asla yukari cikmaz."""

    def __init__(self, storage: Any, clock_ms: Callable[[], int], every_ms: int = ALIVE_EVERY_MS):
        self.storage = storage
        self.clock_ms = clock_ms
        self.every_ms = every_ms
        self._last: Optional[int] = None

    def tick(self, force: bool = False) -> bool:
        t = int(self.clock_ms())
        if not force and self._last is not None and t - self._last < self.every_ms:
            return False
        try:
            self.storage.set(ALIVE_KEY, t)
        except Exception as e:  # noqa: BLE001 - yasam isareti islemi asla durdurmaz
            log.warning("yasam isareti yazilamadi: %s", e)
            return False
        self._last = t
        return True


class Watchdog:
    def __init__(self, minutes: int, notify: Optional[Callable[[str], Any]] = None,
                 exit_fn: Callable[[int], Any] = os._exit, clock: Callable[[], float] = time.monotonic,
                 supervised: Optional[bool] = None, env: Optional[Mapping[str, str]] = None,
                 check_sec: float = 30.0, notify_timeout: float = 15.0):
        self.minutes = int(minutes or 0)
        self.notify = notify
        self.exit_fn = exit_fn
        self.clock = clock
        if supervised is None:
            supervised = bool((os.environ if env is None else env).get("BOT_SUPERVISED"))
        self.supervised = supervised
        self.check_sec = check_sec
        self.notify_timeout = notify_timeout
        self._last = clock()
        self._fired = False
        self._stop = threading.Event()
        self._th: Optional[threading.Thread] = None

    @property
    def enabled(self) -> bool:
        return self.minutes > 0

    def beat(self) -> None:
        """Ilerleme oldu (ana dongu turu, tur ici coin, on-cekim beklemesi). Yalniz bellek; ucuz."""
        self._last = self.clock()

    def check(self) -> bool:
        """Takilma varsa uyarir (servis altinda cikar); tetiklendiyse True."""
        if not self.enabled or self._fired:
            return False
        idle = self.clock() - self._last
        if idle < self.minutes * 60:
            return False
        mins = int(idle // 60)
        if self.supervised:
            self._fired = True
            log.error("bekci: %d dk ilerleme yok, yeniden baslatiliyor (os._exit)", mins)
            self._send(f"⚠️ bot {mins} dk takıldı, yeniden başlatılıyor")
            self.exit_fn(1)
        else:
            log.error("bekci: %d dk ilerleme yok (servis disinda; yeniden baslatilmadi)", mins)
            self._send(f"⚠️ bot {mins} dk takıldı (servis dışında çalışıyor; yeniden başlatılmadı)")
            self._last = self.clock()  # yeniden uyarmak icin yeni bir tam pencere
        return True

    def _send(self, text: str) -> None:
        if self.notify is None:
            return

        def job():
            try:
                self.notify(text)
            except Exception as e:  # noqa: BLE001 - uyari gitmezse yine de yeniden baslatilir
                log.warning("bekci uyarisi gonderilemedi: %s", e)

        th = threading.Thread(target=job, name="bekci-uyari", daemon=True)
        th.start()
        th.join(self.notify_timeout)

    def _loop(self) -> None:
        while not self._stop.wait(self.check_sec):
            try:
                self.check()
            except Exception as e:  # noqa: BLE001
                log.warning("bekci denetimi: %s", e)

    def start(self) -> Optional[threading.Thread]:
        if not self.enabled:
            log.info("bekci kapali (WATCHDOG_MIN=0)")
            return None
        self.beat()
        self._th = threading.Thread(target=self._loop, name="bekci", daemon=True)
        self._th.start()
        log.info("bekci acik: %d dk ilerleme yoksa %s", self.minutes,
                 "yeniden baslatilir" if self.supervised else "uyarilir (servis disinda)")
        return self._th

    def stop(self) -> None:
        self._stop.set()

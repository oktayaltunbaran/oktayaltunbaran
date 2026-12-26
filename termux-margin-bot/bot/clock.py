"""Botun saati (UTC, ms). Motor modullerinin ortak kaynagi."""

import math
import time
from typing import Optional


def now_ms() -> int:
    return int(time.time() * 1000)


def elapsed(since: float, now: Optional[float] = None) -> float:
    """``since`` anindan (time.time, sn) beri gecen sure. Telefon saati geri alindiysa fark eksi cikar; o zaman sonsuz
    doner ("cok zaman gecti, yeniden yap"): yoksa izleme/yenileme saat farki kadar durur.
    time.monotonic kullanilmaz: Android'de telefon uyurken ilerlemez."""
    d = (time.time() if now is None else now) - since
    return d if d >= 0 else math.inf

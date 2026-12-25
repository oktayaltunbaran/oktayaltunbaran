"""Botun saati (UTC, ms). Motor modullerinin ortak kaynagi."""

import time


def now_ms() -> int:
    return int(time.time() * 1000)

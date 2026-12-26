"""Donen (rotating) dosya log'u + konsol. API anahtarlari ve Telegram token'i
log'a yazilmadan once maskelenir."""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable

_SECRETS: list = []
_TOKEN_RE = re.compile(r"\d{6,}:[A-Za-z0-9_-]{30,}")


def scrub(text: str, keep: str = "") -> str:
    """Kayitli anahtarlari ve Telegram token'ini siler. keep: bilerek gosterilen deger (/panel baglantisi)."""
    text = _TOKEN_RE.sub("[gizli]", text)
    for s in _SECRETS:
        if s != keep:
            text = text.replace(s, "[gizli]")
    return text


class _ScrubFormatter(logging.Formatter):
    """Satirin tamami ayiklanir: hata izi (traceback) ve istisna metni dahil."""

    def format(self, record: logging.LogRecord) -> str:
        return scrub(super().format(record))


def register_secrets(values: Iterable[str]) -> None:
    for v in values:
        if v and len(v) >= 6 and v not in _SECRETS:
            _SECRETS.append(v)


def setup_logging(log_dir: Path, level: int = logging.INFO) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = _ScrubFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = RotatingFileHandler(log_dir / "bot.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    for h in (fh, sh):
        root.addHandler(h)
    # ccxt/urllib3 cok konusur; uyarilari tut
    for noisy in ("urllib3", "ccxt"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return logging.getLogger("bot")

"""A1: kronolojik veri bolumleri, walk-forward katlari, arindirma (purge) ve dokunulmaz test kilidi.

Bolumler (PROMPT.md, sabit):
  egitim     2021-01-01 .. 2024-06-30
  dogrulama  2024-07-01 .. 2025-12-31  (3 aylik 6 kat, genisleyen pencere)
  holdout    2026-01-01 ..            (deney basina bir kez; Registry.open_holdout olmadan okunamaz)

Kurallar:
* Bir ornegin bolumu SINYAL mumuna gore belirlenir.
* Egitim/uydurma kumesinden, sonucu (cikis zamani) test katinin baslangicini asan ornekler
  ARINDIRILIR + 1 gun ambargo; aksi halde test donemindeki fiyat bilgisi egitime sizar.
"""

from __future__ import annotations

import calendar
from typing import Dict, Iterable, List, Optional, Tuple

DAY = 86_400_000


def _ms(y: int, m: int, d: int = 1) -> int:
    return calendar.timegm((y, m, d, 0, 0, 0)) * 1000


TRAIN = (_ms(2021, 1), _ms(2024, 7))
VALID = (_ms(2024, 7), _ms(2026, 1))
HOLDOUT_START = _ms(2026, 1)
FOLDS: List[Tuple[int, int]] = [(_ms(2024, 7), _ms(2024, 10)), (_ms(2024, 10), _ms(2025, 1)),
                                (_ms(2025, 1), _ms(2025, 4)), (_ms(2025, 4), _ms(2025, 7)),
                                (_ms(2025, 7), _ms(2025, 10)), (_ms(2025, 10), _ms(2026, 1))]
EMBARGO_MS = DAY


class HoldoutLocked(PermissionError):
    pass


def split_of(bar_ts: int) -> Optional[str]:
    if TRAIN[0] <= bar_ts < TRAIN[1]:
        return "egitim"
    if VALID[0] <= bar_ts < VALID[1]:
        return "dogrulama"
    if bar_ts >= HOLDOUT_START:
        return "holdout"
    return None


def guard(records: Iterable[dict], holdout_open: bool = False) -> List[dict]:
    """Dokunulmaz test acilmadiysa 2026 ve sonrasi orneklerini ATAR (sessizce degil: sayisi doner)."""
    out = []
    for r in records:
        if r["bar_ts"] >= HOLDOUT_START and not holdout_open:
            continue
        out.append(r)
    return out


def require_holdout(holdout_open: bool) -> None:
    if not holdout_open:
        raise HoldoutLocked("dokunulmaz test kilitli: once deney kaydinda acilmali (yalnizca kullanici)")


def folds(records: List[dict], exit_key: str) -> List[Dict]:
    """Her kat icin: fit = kat baslangicindan ONCE biten (arindirilmis + ambargo) tum ornekler,
    test = kat icindeki sinyaller. Genisleyen pencere."""
    out = []
    for a, b in FOLDS:
        fit = [r for r in records if r["bar_ts"] < a and r.get(exit_key) is not None
               and r[exit_key] <= a - EMBARGO_MS]
        test = [r for r in records if a <= r["bar_ts"] < b]
        out.append({"start": a, "end": b, "fit": fit, "test": test})
    return out

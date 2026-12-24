"""K0 (docs/EKIP_PROMPT.md): sapma bekcisinin referans bandi.

Botun gercek Supertrend modu, telefon ayarlariyla (9 pozisyon, gunluk 200$, 6 seri kilidi) 2021-01..2026-12-01 arsivinde
GERCEK SIRAYLA bir kez simule edilir (alt sinir durdurmasi kapali: dizinin tamami gerekir). Sonra ardisik N islemlik
TUM pencereler (kayan) icin kumulatif R, en buyuk dusus (R) ve en uzun kayip serisi dagilimi cikarilir.

Bu bir KAR TAHMINI degildir: "telefondaki ilk N islem, gecmisteki herhangi N islemlik dilime benziyor mu?" sorusunun
referansidir. Bandin altina inmek modelin bozuldugunu KANITLAMAZ (gecmiste de %5 olasilikla oldu); uyari isaretidir.
2026 bu sema icin E036'da harcandi; burada karar degil yalniz betimleme icin kullanilir."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Dict, List, Sequence

from . import portfolio as P
from . import walkforward as W

REF_VERSION = "k0-1"
GRID = (5, 10, 20, 30, 50, 75, 100, 150, 200, 300)
QS = (0.05, 0.5, 0.95)
END = int(dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc).timestamp() * 1000)
REF_PATH = Path(__file__).resolve().parents[2] / "bot" / "drift_ref.json"


def window_stats(rs: Sequence[float]) -> Dict[str, float]:
    cum = peak = dd = 0.0
    streak = best = 0
    for r in rs:
        cum += r
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
        streak = streak + 1 if r < 0 else 0
        best = max(best, streak)
    return {"cum_r": cum, "dd_r": dd, "streak": best}


def _q(xs: List[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(round(q * (len(xs) - 1)))))]


def band(rs: Sequence[float], grid: Sequence[int] = GRID) -> Dict[str, Dict]:
    """rs: zaman sirali islem R'leri. Her N icin kayan pencerelerin yuzdelikleri."""
    out = {}
    for n in grid:
        if len(rs) < n + 10:
            continue
        ws = [window_stats(rs[i:i + n]) for i in range(len(rs) - n + 1)]
        out[str(n)] = {k: {f"p{int(q * 100):02d}": _q([w[k] for w in ws], q) for q in QS} for k in ("cum_r", "dd_r", "streak")}
        out[str(n)]["windows"] = len(ws)
    return out


def build(conn: sqlite3.Connection, progress=lambda s: None, max_positions: int = 9,
          start_equity: float = 3000.0) -> Dict:
    # alt sinir durdurmasi yok: tam dizi. Pozisyon sayisi botun MAX_OPEN_POSITIONS'u ile ayni olmali (drift.check).
    pol = P.Policy(scheme="st", min_equity=20.0, max_positions=max_positions, start_equity=start_equity)
    sigs = P.load(conn, "st", pol.min_qv, holdout_open=True, since=W.TRAIN[0], until=END)
    progress(f"{len(sigs)} ST sinyali, gercek sira simule ediliyor...")
    res = P.simulate(sigs, pol, P.Paths(conn, chunk=60))
    rs = [t["r"] for t in res.trades]
    return {"version": REF_VERSION,
            "scheme": f"risk (Supertrend cikisi), RISK_PER_TRADE_USDT=21, MARGIN_USDT=300, 5x, {max_positions} pozisyon",
            "policy": {k: v for k, v in pol.__dict__.items()}, "period": "2021-01-01..2026-12-01",
            "liquidity": ">= 20M$ (telefon evreni >= 5M$: daha az likit coinler icin referans YOK)",
            "trades": len(rs), "mean_r": sum(rs) / len(rs) if rs else None, "grid": band(rs),
            "note": "kayan pencere betimlemesi; kar tahmini degil"}


def write(ref: Dict, path: Path = REF_PATH) -> Path:
    path.write_text(json.dumps(ref, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return path

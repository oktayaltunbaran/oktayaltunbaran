"""ORION komut satiri (yalnizca arastirma; emir gondermez).

    python -m orion veri-indir [--coin BTC,ETH] [--since 2021-01] [--metrics 2026-10] [--workers 4]
    python -m orion kalite [--coin BTC] [--json]
    python -m orion deneyler [E001]

Veri: data/orion.sqlite3 (ORION_DB ile degistirilebilir). Botun veritabanina dokunmaz.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import UNIVERSE
from .data import archive, quality
from .lab.registry import Registry, summary_text

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = Path(__file__).resolve().parent / "experiments" / "registry.jsonl"


def db_path() -> Path:
    return Path(os.environ.get("ORION_DB") or ROOT / "data" / "orion.sqlite3")


def _coins(arg: str):
    if not arg:
        return list(UNIVERSE)
    coins = [c.strip().upper() for c in arg.split(",") if c.strip()]
    bad = [c for c in coins if not c.replace("1000", "").isalnum()]
    if bad:
        raise SystemExit(f"gecersiz coin: {bad}")
    return coins


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m orion")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("veri-indir", help="Binance arsivinden 2s mum, funding (ve istege bagli metrics)")
    f.add_argument("--coin", default="")
    f.add_argument("--since", default="2021-01")
    f.add_argument("--metrics", default="", help="bu tarihten (YYYY-MM veya YYYY-MM-DD) itibaren OI/oran verisi")
    f.add_argument("--workers", type=int, default=4)
    f.add_argument("--retry-missing", action="store_true")
    q = sub.add_parser("kalite", help="veri kalitesi raporu")
    q.add_argument("--coin", default="")
    q.add_argument("--json", action="store_true")
    d = sub.add_parser("deneyler", help="deney kaydi")
    d.add_argument("id", nargs="?")
    a = ap.parse_args(argv)

    if a.cmd == "deneyler":
        print(summary_text(Registry(REGISTRY).experiments(), a.id))
        return 0
    conn = archive.connect(db_path())
    if a.cmd == "veri-indir":
        kinds = ["klines", "funding"] + (["metrics"] if a.metrics else [])
        t0 = time.time()
        st = archive.fetch(conn, _coins(a.coin), since=a.since, kinds=kinds, metrics_since=a.metrics or None,
                           workers=min(max(a.workers, 1), 8), retry_missing=a.retry_missing,
                           progress=lambda s: print(s, flush=True))
        print(f"bitti {time.time() - t0:.0f} sn: {st}  ->  {db_path()}")
        return 1 if st["error"] else 0
    rep = quality.report(conn, _coins(a.coin) if a.coin else None)
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    else:
        print(quality.report_text(rep))
    return 1 if rep["counts"].get("SORUNLU") else 0


if __name__ == "__main__":
    sys.exit(main())

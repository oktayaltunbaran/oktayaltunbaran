"""ORION-T T1: trader konumlanmasi deneyleri (E010, E011, E012). Kurallar sonuclar gorulmeden
sabitlenir (`docs/orion/TRADER_PROMPT.md` + ROADMAP ön kaydi). A3 ile ayni kapi, ayri Holm ailesi.

Yuzdelikler (0..100) coinin kendi onceki 540 mumuna gore; sinyal yonune hizalanir
(long: yuzdelik, short: 100 - yuzdelik), boylece "sinyal yonunde" tek olcek olur.
* E010 kalabaliga karsi   : hizali crowd_ls_pct >= egitimdeki %80 dilimi -> ELE (kalabalik zaten o yonde yigilmis)
* E011 buyuk hesaplar     : hizali top_ls_pct < egitim medyani -> ELE (buyukler bu yonu desteklemiyor)
* E012 akilli - kalabalik : hizali smart_vs_crowd < 0 -> ELE (buyukler kalabaliga gore ters tarafta). Sabit esik.
Olcu yoksa (metrics indirilmemis donem/coin) sinyal karsilastirmaya girmez ve sayilir.
"""

from __future__ import annotations

import sqlite3
from typing import Dict, Optional, Sequence

from . import a3
from . import baseline
from . import labels as L
from . import walkforward as W

FAMILY = ("E010", "E011", "E012")


def _aligned_pct(r: dict, name: str) -> Optional[float]:
    x = r["features"].get(name)
    if x is None:
        return None
    return x if r["side"] == "long" else 100.0 - x


def _aligned_svc(r: dict) -> Optional[float]:
    x = r["features"].get("smart_vs_crowd")
    if x is None:
        return None
    return x if r["side"] == "long" else -x


def rules(recs: Sequence[dict]) -> Dict[str, Dict]:
    train = [r for r in recs if W.split_of(r["bar_ts"]) == "egitim"]
    c10 = a3.quantile([x for x in (_aligned_pct(r, "crowd_ls_pct") for r in train) if x is not None], 0.8)
    c11 = a3.quantile([x for x in (_aligned_pct(r, "top_ls_pct") for r in train) if x is not None], 0.5)

    def k10(r):
        x = _aligned_pct(r, "crowd_ls_pct")
        return None if x is None or c10 is None else x < c10

    def k11(r):
        x = _aligned_pct(r, "top_ls_pct")
        return None if x is None or c11 is None else x >= c11

    def k12(r):
        x = _aligned_svc(r)
        return None if x is None else x >= 0

    def fmt(x):
        return "YOK (egitimde olcu yok)" if x is None else f"{x:.2f}"

    return {"E010": {"keep": k10, "cut": c10, "rule": f"hizali crowd_ls_pct < {fmt(c10)} (egitim %80) tut"},
            "E011": {"keep": k11, "cut": c11, "rule": f"hizali top_ls_pct >= {fmt(c11)} (egitim medyani) tut"},
            "E012": {"keep": k12, "cut": 0.0, "rule": "hizali smart_vs_crowd >= 0 tut"}}


def run(conn: sqlite3.Connection, coins: Sequence[str], min_qv: float = 20e6, progress=lambda s: None) -> Dict:
    info: dict = {}
    recs = [r for r in baseline.load(conn, min_qv=min_qv, stats=info) if r["symbol"] in set(coins)]
    bad = a3.bad_bars(conn)
    recs, n_bad = a3.drop_bad(recs, bad)
    have = sum(1 for r in recs if r["features"].get("top_ls") is not None)
    progress(f"{len(recs)} sinyal; trader verisi olan {have}; hatali mum yuzunden disarida {n_bad}")
    leak = a3.leak_errors(conn)
    results = a3.run_filters(recs, leak, info["no_funding"], n_bad, specs=rules(recs))
    a3.apply_holm(results)
    for eid, r in results.items():
        r["decision"] = a3.decide(eid, r)
        r["universe"] = f"{len(coins)} coin, likidite >= {min_qv / 1e6:g}M$, trader verisi olan sinyaller"
        r["label_version"] = L.LABEL_VERSION
        r["with_trader_data"] = have
    return results


def text(results: Dict[str, Dict]) -> str:
    return a3.text(results, FAMILY, "T1 sonuclari (trader konumlanmasi)")

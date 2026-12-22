"""E013-E015: A3/T1 sonuclari GORULEREK onerilen takip deneyleri. Bu yuzden daha siki kural:
dogrulamada A2 kapisini gecseler bile dokunulmaz test (2026) acilir ve orada da tutmalari gerekir
(`evaluate.holdout_check`); kayit motoru bunu `holdout_required="evet"` alaniyla zorunlu kilar.

Esikler yeniden hesaplanmaz: onceki deneylerin KAYITLI esikleri kullanilir (E001 ve E010 sonuclarindaki
`cut`). Boylece kural, daha once sabitlenmis kuralin birebir tekrari olur.
* E013: E010 kurali, birincil sema Supertrend (ST), 25 cekirdek coin.
* E014: E001 VE E010 kurali birlikte, birincil sema FX, 25 cekirdek coin.
* E015: E010 kurali, birincil sema FX, dogrulamada likit sinyali olan tum coinler (metrics 2024-05+).
Tek Holm ailesi (E013-E015).
"""

from __future__ import annotations

import sqlite3
from typing import Dict, Optional, Sequence

from .. import UNIVERSE
from . import a3
from . import baseline
from . import evaluate as E
from . import labels as L
from . import walkforward as W
from .registry import Registry

FAMILY = ("E013", "E014", "E015")
SCHEME = {"E013": "st", "E014": "fx", "E015": "fx"}


def recorded_cut(reg: Registry, eid: str) -> float:
    cuts = [r["cut"] for r in reg.get(eid)["results"] if r.get("kind") == "filtre" and r.get("cut") is not None]
    if not cuts:
        raise ValueError(f"{eid} icin kayitli esik yok")
    return float(cuts[-1])


def specs(reg: Registry) -> Dict[str, Dict]:
    c1, c10 = recorded_cut(reg, "E001"), recorded_cut(reg, "E010")

    def e010(r) -> Optional[bool]:
        x = r["features"].get("crowd_ls_pct")
        if x is None:
            return None
        return (x if r["side"] == "long" else 100.0 - x) < c10

    def e001(r) -> Optional[bool]:
        x = a3.aligned_taker(r)
        return None if x is None else x >= c1

    def both(r) -> Optional[bool]:
        a, b = e001(r), e010(r)
        return None if a is None or b is None else (a and b)

    core = set(UNIVERSE)
    return {
        "E013": {"keep": e010, "cut": c10, "coins": core, "rule": f"hizali crowd_ls_pct < {c10:.2f} (E010 kayitli esik) tut; sema ST"},
        "E014": {"keep": both, "cut": [c1, c10], "coins": core,
                 "rule": f"hizali taker payi >= {c1:.4f} (E001) VE hizali crowd_ls_pct < {c10:.2f} (E010) tut; sema FX"},
        "E015": {"keep": e010, "cut": c10, "coins": None, "rule": f"hizali crowd_ls_pct < {c10:.2f} (E010 kayitli esik) tut; tum likit coinler; sema FX"},
    }


def run(conn: sqlite3.Connection, coins: Sequence[str], reg: Registry, min_qv: float = 20e6,
        progress=lambda s: None) -> Dict:
    sp = specs(reg)
    info: dict = {}
    allrecs = baseline.load(conn, min_qv=min_qv, stats=info)
    bad = a3.bad_bars(conn)
    allrecs, n_bad = a3.drop_bad(allrecs, bad)
    leak = a3.leak_errors(conn)
    results = {}
    for eid in FAMILY:
        s = sp[eid]
        recs = [r for r in allrecs if (s["coins"] is None and r["symbol"] in set(coins)) or
                (s["coins"] is not None and r["symbol"] in s["coins"])]
        kw = dict(features=["crowd_ls_pct"] + (["taker_share"] if eid == "E014" else []), bad_coins=[],
                  leak_errors=leak, no_funding=info["no_funding"], bad_excluded=n_bad)
        res = E.evaluate_filter(recs, s["keep"], scheme=SCHEME[eid], **kw)
        other = "fx" if SCHEME[eid] == "st" else "st"
        sec = E.evaluate_filter(recs, s["keep"], scheme=other, **kw)
        res["secondary"] = other
        res["secondary_st"] = {k: {x: v.get(x) for x in ("n_kept", "n_all", "delta", "delta_ci", "perm_p", "pf_gain")}
                               for k, v in sec["splits"].items()}   # alan adi a3 ile ortak; sema `secondary`'de
        res.update({"rule": s["rule"], "cut": s["cut"], "label_version": L.LABEL_VERSION,
                    "universe": ("25 cekirdek coin" if s["coins"] else f"{len(set(r['symbol'] for r in recs))} coin")
                    + f", likidite >= {min_qv / 1e6:g}M$"})
        results[eid] = res
        progress(f"{eid}: {len(recs)} sinyal")
    a3.apply_holm(results)
    for eid, r in results.items():
        r["decision"] = a3.decide(eid, r)
    return results


MIN_COVERAGE = 0.95


def holdout_coverage(conn: sqlite3.Connection, coins: Sequence[str], eid: str, reg: Registry,
                     min_qv: float = 20e6) -> Dict:
    """Dokunulmaz test ACILMADAN once: 2026 sinyallerinin kacinda kuralin olcusu var (sonuca bakmaz,
    yalnizca olcunun bos olup olmadigini sayar). Eksik veriyle acilan test geri alinamaz sekilde bosa gider."""
    s = specs(reg)[eid]
    recs = baseline.load(conn, min_qv=min_qv, holdout_open=True)
    n = known = 0
    for r in recs:
        if W.split_of(r["bar_ts"]) != "holdout":
            continue
        if not (r["symbol"] in s["coins"] if s["coins"] else r["symbol"] in set(coins)):
            continue
        n += 1
        known += s["keep"](r) is not None
    share = known / n if n else 0.0
    return {"n": n, "known": known, "share": share, "ok": n > 0 and share >= MIN_COVERAGE}


def holdout(conn: sqlite3.Connection, coins: Sequence[str], reg: Registry, eid: str, min_qv: float = 20e6) -> Dict:
    """Yalnizca kayitta dokunulmaz testi acilmis deney icin."""
    if not reg.get(eid)["holdout"]:
        raise ValueError(f"{eid}: dokunulmaz test acilmadi")
    s = specs(reg)[eid]
    recs = baseline.load(conn, min_qv=min_qv, holdout_open=True)
    recs = [r for r in recs if (r["symbol"] in s["coins"] if s["coins"] else r["symbol"] in set(coins))]
    recs, _ = a3.drop_bad(recs, a3.bad_bars(conn))
    return E.holdout_check(recs, s["keep"], SCHEME[eid])


def text(results: Dict[str, Dict]) -> str:
    return a3.text(results, FAMILY, "Takip deneyleri E013-E015 (2026 onayi zorunlu)")

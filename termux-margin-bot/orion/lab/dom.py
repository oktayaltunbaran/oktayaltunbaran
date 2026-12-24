"""B1-B2 (docs/orion/DOMINANS_PROMPT.md): BTC + BTC.D matrisi ile islem filtresi, ailesi E041-E042.

Olcu: orion/features/dominance.py (vekil rel = BTC 24s getiri - likit alt sepeti 24s getiri; esikler onceden sabit).
Sema: botun GERCEK Supertrend modu (telefonda RISK_MODE=risk; stop > MAX_SL_PCT sinyaller yok) = E031 yukleyicisi.
B1 yalniz egitim betimlemesi (rejim x yon ortalama R); B2 on kayittan SONRA dogrulama kapisi (Holm, alfa 0.05),
portfoy telefon ayariyla (27 pozisyon, 10.000 $). 2026 okunmaz (gecerse kullanici onayiyla bir kez)."""

from __future__ import annotations

import sqlite3
from typing import Dict, List

from ..data import universe
from ..features import dominance as DM
from . import a3 as A3
from . import d1
from . import e031
from . import evaluate as E
from . import labels as L
from . import portfolio as P
from . import stats as S
from . import walkforward as W

FAMILY = ("E041", "E042")
ALPHA = 0.05
LEAK_COINS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "ADA", "LINK", "LTC", "AVAX")
POLICY = dict(scheme="st", max_positions=27, start_equity=10000.0)   # telefon ayari (24.12.2026)


def keep_fn(eid: str):
    return lambda r: DM.allowed(eid, (r.get("dm") or {}).get("regime"), r["side"], r["symbol"])


def leak_errors(conn: sqlite3.Connection) -> List[str]:
    rows = {s: conn.execute("SELECT open_time, close, quote_volume FROM klines WHERE symbol=? AND tf='2h' AND "
                            "open_time < ? ORDER BY open_time", (s, W.TRAIN[1])).fetchall() for s in LEAK_COINS}
    rows = {s: r for s, r in rows.items() if r}
    old = DM.MIN_ALTS
    DM.MIN_ALTS = 1
    try:
        return DM.lookahead_check(rows)
    finally:
        DM.MIN_ALTS = old


def collect(conn: sqlite3.Connection, min_qv: float = 20e6, progress=lambda s: None) -> Dict:
    d = e031.load(conn, min_qv)
    progress(f"{len(d['recs'])} sinyal (gercek ST modu); dominans vekili hesaplaniyor (2026 oncesi)...")
    alts, btc = DM.load(conn, universe.coins(conn), until=W.VALID[1], progress=progress)
    for r in d["recs"]:
        r["dm"] = DM.measure_at(r["bar_ts"], alts, btc)
    return d


def describe_training(recs) -> Dict:
    """YALNIZ egitim: rejim payi ve rejim x yon ortalama R (ST modu)."""
    tr = [r for r in recs if W.split_of(r["bar_ts"]) == "egitim"]
    out: Dict = {"n": len(tr), "cells": {}}
    for reg in ("R1", "R2", "R3", "R4", "R0", None):
        for side in ("long", "short"):
            xs = [r["st_r"] for r in tr if (r.get("dm") or {}).get("regime") == reg and r["side"] == side]
            sm = S.summary(xs) if xs else {}
            out["cells"][f"{reg or 'yok'}|{side}"] = {"n": len(xs), "mean": sm.get("mean")}
    return out


def portfolio(conn: sqlite3.Connection, recs, keep, reps: int, progress=lambda s: None) -> Dict:
    lo, hi = W.VALID
    pol = P.Policy(**POLICY)
    allowed = {(r["symbol"], r["bar_ts"]): keep(r) for r in recs if W.split_of(r["bar_ts"]) == "dogrulama"}
    sigs = [s for s in P.load(conn, "st", pol.min_qv, since=lo, until=hi) if (s.symbol, s.bar_ts) in allowed]
    paths = P.Paths(conn, chunk=60)
    out = {}
    for name, ss in (("taban", sigs), ("tutulan", [s for s in sigs if allowed[(s.symbol, s.bar_ts)] is not False])):
        real = P.stats_of(P.simulate(ss, pol, paths), pol)
        out[name] = {"signals": len(ss), "real": real,
                     "mc": P.monte_carlo(ss, pol, lo, hi, reps, paths=paths) if reps else None}
        progress(f"  portfoy {name}: {len(ss)} sinyal, gercek sira bitis {real['end']:.0f}$")
    return out


def run(conn: sqlite3.Connection, min_qv: float = 20e6, reps: int = 300, progress=lambda s: None) -> Dict:
    d = collect(conn, min_qv, progress)
    recs = d["recs"]
    leak = A3.leak_errors(conn) + d1.leak_errors(conn) + leak_errors(conn)
    results: Dict[str, Dict] = {}
    for eid in FAMILY:
        keep = keep_fn(eid)
        res = E.evaluate_filter(recs, keep, scheme="st", features=["dom_rel", "dom_regime"], bad_coins=[],
                                leak_errors=leak, no_funding=d["no_funding"], bad_excluded=d["bad"])
        res["rule"] = f"{eid}: " + "; ".join(f"{k} -> {'/'.join(sorted(v))}" for k, v in DM.RULES[eid].items()) + \
            f"; R0/bilinmiyor filtre yok (BTC bandi %{DM.BTC_BAND:g}, dominans bandi {DM.DOM_BAND:g})"
        res["portfolio"] = portfolio(conn, recs, keep, reps, progress)
        results[eid] = res
    raw = {eid: (r["splits"].get("dogrulama") or {}).get("perm_p") for eid, r in results.items()}
    adj = S.holm({k: (1.0 if v is None else v) for k, v in raw.items()})
    for eid, r in results.items():
        v = r["splits"].get("dogrulama") or {}
        ci = v.get("delta_ci")
        r["family"], r["raw_p"], r["holm_p"] = ",".join(FAMILY), raw[eid], adj[eid]
        r["checks"]["taban"] = E._c(bool(ci and ci[0] > 0 and adj[eid] < ALPHA),
                                    f"fark %95 {E._fmt_ci(ci)}, ham p={E._fmt(raw[eid], '.4f')}, Holm p={adj[eid]:.4f} "
                                    f"(sinir {ALPHA})")
        r["gate"] = E.promising_failures(r)
        extra = []
        pv, pb = r["portfolio"]["tutulan"]["mc"], r["portfolio"]["taban"]["mc"]
        if pv and pb:
            if not pv["end_p50"] > pb["end_p50"]:
                extra.append(f"portfoy MC medyan bitis {pv['end_p50']:.0f}$ <= taban {pb['end_p50']:.0f}$")
            if pv["p_halt"] > pb["p_halt"] + 0.02:
                extra.append(f"alt sinira inme %{100 * pv['p_halt']:.0f} > taban %{100 * pb['p_halt']:.0f} + 2 puan")
        else:
            extra.append("portfoy Monte Carlo calistirilmadi")
        r["extra_fails"] = extra
        ch = r["checks"]
        if ch["veri"]["status"] == E.FAIL or ch["sizinti"]["status"] == E.FAIL:
            r["decision"] = ("REJECTED", "veri/sizinti kontrolu kaldi: " + "; ".join(r["gate"]))
        elif r["gate"] or extra:
            r["decision"] = ("FAILED", "; ".join(r["gate"] + extra))
        else:
            r["decision"] = ("PROMISING", "dogrulama kapisi gecildi; 2026 dokunulmaz test kullanici onayiyla")
        r["universe"] = f"likidite >= {min_qv / 1e6:g}M$, stop <= MAX_SL_PCT"
        r["label_version"] = f"{L.LABEL_VERSION}+{DM.DOM_VERSION}"
    return {"results": results, "n": len(recs), "training": describe_training(recs)}


def _f(x, spec="+.3f") -> str:
    return "—" if x is None else format(x, spec)


def training_text(t: Dict) -> str:
    L_ = [f"B1 dominans matrisi · YALNIZ egitim (2021-01..2024-06) · {t['n']} sinyal · botun gercek ST modu",
          "rejim                                              long n / ort R      short n / ort R"]
    for reg in ("R1", "R2", "R3", "R4", "R0", "yok"):
        lo, sh = t["cells"][f"{reg}|long"], t["cells"][f"{reg}|short"]
        name = DM.REGIMES.get(reg, "olcu yok")
        L_.append(f"{reg} {name[:46]:<46}  {lo['n']:5d} / {_f(lo['mean'])}     {sh['n']:5d} / {_f(sh['mean'])}")
    return "\n".join(L_)


def text(out: Dict) -> str:
    L_ = [training_text(out["training"]), ""]
    for eid, r in out["results"].items():
        v = r["splits"].get("dogrulama") or {}
        pt, pb = r["portfolio"]["tutulan"], r["portfolio"]["taban"]
        L_.append(f"{eid} · {r['decision'][0]} · {r['rule']}")
        L_.append(f"  dogrulama: tutulan {v.get('n_kept')}/{v.get('n_all')}, fark {_f(v.get('delta'))}R "
                  f"{E._fmt_ci(v.get('delta_ci'))}, ham p {_f(r['raw_p'], '.4f')}, Holm p {_f(r['holm_p'], '.4f')}, "
                  f"KF artisi {_f(v.get('pf_gain'))}")
        L_.append(f"  portfoy (27 poz, 10.000 $): taban {pb['real']['end']:.0f}$ / tutulan {pt['real']['end']:.0f}$; "
                  + (f"MC medyan {pb['mc']['end_p50']:.0f}$ / {pt['mc']['end_p50']:.0f}$, alt sinir "
                     f"%{100 * pb['mc']['p_halt']:.0f} / %{100 * pt['mc']['p_halt']:.0f}" if pb["mc"] and pt["mc"] else "MC yok"))
        L_.append(f"  neden: {r['decision'][1]}")
    return "\n".join(L_)


PRE = {
    "E041": "Dominans matrisi: R1/R2 yalniz long, R3/R4 yalniz short (kullanicinin 4 durumu)",
    "E042": "Dominans matrisi alt odakli: R1'de altcoin long da elenir (ralliyi BTC surukler)",
}


def preregister(reg) -> List[str]:
    out = []
    for eid in FAMILY:
        reg.create(eid, parent="E035", title=PRE[eid],
                   hypothesis="BTC 24s yonu ile BTC dominans vekili yonunun 4 durumlu matrisine (kullanici 24.12.2026) "
                              "ters sinyaller elenirse tutulanlarin ortalama R'si artar",
                   null="Matrise hizali ve ters sinyallerin ortalama R'si farksiz",
                   metric="tutulan - hepsi ortalama R farki, botun gercek ST modu, blok bootstrap yuzde doksan bes + "
                          "permutasyon; Holm ailesi E041-E042",
                   baseline="ayni kumenin tamami (likit, stop <= MAX_SL_PCT sinyaller)",
                   data="sinyal hafizasi l3 + dominans vekili b1 (BTC 24s - hacim agirlikli likit alt sepeti 24s; "
                        "gercek BTC.D degil, stablecoin yok), likidite >= 20M$; dogrulama baska deneylerle GORULMUS",
                   split="esikler onceden sabit (BTC bandi yuzde bir, dominans bandi yarim puan); egitim yalniz "
                         "betimleme; karar dogrulama 2024-07..2025-12; gecerse 2026 kullanici onayiyla bir kez",
                   success="A2 alti kontrol + Holm p < 0.05 + KF artisi >= 0.10 + portfoy (27 poz, 10000) MC medyan "
                           "bitis tabandan iyi ve alt sinira inme taban + 2 puandan kotu degil",
                   holdout_required="evet")
        out.append(eid)
    return out

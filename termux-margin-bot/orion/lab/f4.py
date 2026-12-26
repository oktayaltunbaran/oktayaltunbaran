"""F4 / E045 (docs/orion/USTA_PROMPT.md, research/AGENT.md): coinin KENDI gunluk trendiyle hizalama filtresi.

Kural: 2s Supertrend sinyali yalniz coinin gunluk Supertrend(10,3) yonuyle ayni yondeyse tutulur
(olcu orion/features/daily.py). Sema botun GERCEK ST modu (e031 yukleyicisi, stop <= MAX_SL_PCT).

Iki asama (on kayitta sabit):
  1) EGITIM (2021-01..2024-06): fark %95 GA alt siniri > 0 (U1 kapisiyla ayni). Gecmezse FAILED ve
     dogrulama ACILMAZ (veri butcesi korunur).
  2) Gecerse DOGRULAMA (2024-07..2025-12): A2 alti kontrol + p < 0.05 + KF artisi >= 0.10 + portfoy
     (27 poz, 10.000 $) MC medyan tabandan iyi, alt sinira inme taban + 2 puandan kotu degil.
2026 okunmaz (yukleyici HOLDOUT_START'ta keser)."""

from __future__ import annotations

import sqlite3
from typing import Dict, List

from ..features import daily as DD
from . import a3 as A3
from . import d1
from . import e031
from . import evaluate as E
from . import labels as L
from . import portfolio as P
from . import walkforward as W

EID = "E045"
PARENT = "E033"   # piyasa yonu ailesi (Y); F4 = coinin kendi yonu
ALPHA = 0.05
LEAK_COINS = ("BTC", "ETH", "SOL", "DOGE", "LINK")
POLICY = dict(scheme="st", max_positions=27, start_equity=10000.0)   # telefon ayari (24.12.2026)


def keep(r) -> object:
    return DD.aligned(r.get("dd"), r["side"])


def leak_errors(conn: sqlite3.Connection) -> List[str]:
    errs: List[str] = []
    for s in LEAK_COINS:
        kl = conn.execute("SELECT open_time, open, high, low, close FROM klines WHERE symbol=? AND tf='2h' AND "
                          "open_time < ? ORDER BY open_time", (s, W.TRAIN[1])).fetchall()
        if kl:
            errs += [f"{s}: {e}" for e in DD.lookahead_check(kl, [k[0] for k in kl[::37]])]
    return errs


def collect(conn: sqlite3.Connection, min_qv: float = 20e6, progress=lambda s: None) -> Dict:
    d = e031.load(conn, min_qv)
    got, empty = DD.measure_all(conn, d["recs"], until=W.HOLDOUT_START)
    progress(f"{len(d['recs'])} sinyal (gercek ST modu); gunluk yon olculen {got}, bos {empty}")
    d["measured"], d["empty"] = got, empty
    return d


def _portfolio(conn, recs, reps, progress) -> Dict:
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
    leak = A3.leak_errors(conn) + d1.leak_errors(conn) + leak_errors(conn)
    common = dict(scheme="st", features=["daily_st"], bad_coins=[], leak_errors=leak,
                  no_funding=d["no_funding"], bad_excluded=d["bad"])
    # Asama 1: YALNIZ egitim kayitlari degerlendiriciye girer (dogrulama hic hesaplanmaz)
    tr_recs = [r for r in d["recs"] if W.split_of(r["bar_ts"]) == "egitim"]
    res = E.evaluate_filter(tr_recs, keep, **common)
    t = res["splits"].get("egitim") or {}
    ci = t.get("delta_ci")
    res["stage"] = 1
    res["train_gate"] = bool(ci and ci[0] > 0)
    out = {"n": len(d["recs"]), "measured": d["measured"], "empty": d["empty"], "result": res}
    if leak:
        res["decision"] = ("REJECTED", "sizinti kontrolu kaldi: " + "; ".join(leak[:3]))
        return out
    if not res["train_gate"]:
        res["split"] = "egitim"
        res["checks"]["taban"] = E._c(False, f"egitim fark %95 {E._fmt_ci(ci)} alt sinir <= 0 (asama 1 kapisi)")
        res["decision"] = ("FAILED", f"asama 1: egitim fark {E._fmt(t.get('delta'), '+.3f')}R GA {E._fmt_ci(ci)}; "
                                     "dogrulama acilmadi")
        return out
    # Asama 2: dogrulama
    full = E.evaluate_filter(d["recs"], keep, **common)
    v = full["splits"].get("dogrulama") or {}
    vci, p = v.get("delta_ci"), v.get("perm_p")
    full["stage"] = 2
    full["checks"]["taban"] = E._c(bool(vci and vci[0] > 0 and p is not None and p < ALPHA),
                                   f"fark %95 {E._fmt_ci(vci)}, p={E._fmt(p, '.4f')} (sinir {ALPHA})")
    full["gate"] = E.promising_failures(full)
    full["portfolio"] = _portfolio(conn, d["recs"], reps, progress)
    extra = []
    pv, pb = full["portfolio"]["tutulan"]["mc"], full["portfolio"]["taban"]["mc"]
    if pv and pb:
        if not pv["end_p50"] > pb["end_p50"]:
            extra.append(f"portfoy MC medyan bitis {pv['end_p50']:.0f}$ <= taban {pb['end_p50']:.0f}$")
        if pv["p_halt"] > pb["p_halt"] + 0.02:
            extra.append(f"alt sinira inme %{100 * pv['p_halt']:.0f} > taban %{100 * pb['p_halt']:.0f} + 2 puan")
    else:
        extra.append("portfoy Monte Carlo calistirilmadi")
    full["extra_fails"] = extra
    if full["gate"] or extra:
        full["decision"] = ("FAILED", "asama 2: " + "; ".join(full["gate"] + extra))
    else:
        full["decision"] = ("PROMISING", "dogrulama kapisi gecildi; 2026 dokunulmaz test kullanici onayiyla")
    out["result"] = full
    return out


def finalize(res: Dict, min_qv: float) -> Dict:
    res["rule"] = "E045: 2s ST sinyali yalniz coinin gunluk ST(10,3) yonuyle ayniysa tut; gunluk yon yoksa olcu yok"
    res["universe"] = f"likidite >= {min_qv / 1e6:g}M$, stop <= MAX_SL_PCT"
    res["label_version"] = f"{L.LABEL_VERSION}+{DD.DAILY_VERSION}"
    return res


def _f(x, spec="+.3f") -> str:
    return "—" if x is None else format(x, spec)


def text(out: Dict) -> str:
    r = out["result"]
    L_ = [f"E045 gunluk trend hizasi · botun gercek ST modu · {out['n']} sinyal (olculen {out['measured']}, "
          f"bos {out['empty']})"]
    for sp in ("egitim", "dogrulama"):
        v = r["splits"].get(sp)
        if not v:
            L_.append(f"  {sp}: ACILMADI" if sp == "dogrulama" else f"  {sp}: veri yok")
            continue
        L_.append(f"  {sp}: tutulan {v['n_kept']}/{v['n_all']}, hepsi {_f(v['all'].get('mean'))}R, tutulan "
                  f"{_f(v['kept'].get('mean'))}R, fark {_f(v.get('delta'))}R {E._fmt_ci(v.get('delta_ci'))}, "
                  f"p {_f(v.get('perm_p'), '.4f')}, KF artisi {_f(v.get('pf_gain'))}")
    if r.get("portfolio"):
        pt, pb = r["portfolio"]["tutulan"], r["portfolio"]["taban"]
        L_.append(f"  portfoy (27 poz, 10.000 $): taban {pb['real']['end']:.0f}$ / tutulan {pt['real']['end']:.0f}$")
    L_.append(f"  karar: {r['decision'][0]} — {r['decision'][1]}")
    return "\n".join(L_)


def preregister(reg) -> str:
    reg.create(EID, parent=PARENT, title="F4: coinin kendi gunluk Supertrend yonuyle hizali sinyaller",
               hypothesis="2s ST sinyali coinin gunluk ST(10,3) yonuyle ayni yondeyse tutulanlarin ortalama R'si artar "
                          "(ust zaman dilimi trendi ile ayni yondeki kirilimlar daha uzun surer)",
               null="Gunluk trende hizali ve ters sinyallerin ortalama R'si farksiz",
               metric="tutulan - hepsi ortalama R farki, botun gercek ST modu, funding dahil, blok bootstrap yuzde "
                      "doksan bes + permutasyon",
               baseline="ayni kumenin tamami (likit, stop <= MAX_SL_PCT sinyaller)",
               data="sinyal hafizasi + gunluk yon g1 (ayni UTC gununun 12 adet 2s mumu, eksik gun yok sayilir; "
                    "sinyal kapanisinda bitmis son gun), likidite >= 20M$; dogrulama baska deneylerle GORULMUS",
               split="asama 1 yalniz egitim 2021-01..2024-06: fark GA alt siniri > 0 degilse FAILED, dogrulama "
                     "acilmaz; asama 2 dogrulama 2024-07..2025-12; gecerse 2026 kullanici onayiyla bir kez",
               success="asama 1 egitim GA alt > 0; asama 2 A2 alti kontrol + p < 0.05 + KF artisi >= 0.10 + portfoy "
                       "(27 poz, 10000) MC medyan bitis tabandan iyi ve alt sinira inme taban + 2 puandan kotu degil",
               holdout_required="evet")
    return EID

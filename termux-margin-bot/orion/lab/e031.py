"""E031 (on kayit ROADMAP §31): E027 kurali (sup_atr >= D1 esigi -> ele) botun GERCEK Supertrend modunda.

Hipotez D2'nin ikincil sonucundan dogdu: dogrulama GORULMUS. Bu yuzden E013 kalibi: dogrulamada motor kapisi
(asama 1) + yalniz gecerse ve kullanici onaylarsa 2026 dokunulmaz test (asama 2, deney basina bir kez).
Esik yeniden hesaplanmaz (bot.level_shadow.FIRST_CUT = D1 egitim tercili)."""

from __future__ import annotations

import sqlite3
from typing import Dict, List, Sequence

from bot.level_shadow import FIRST_CUT

from .. import TF
from ..features import levels as LV
from . import a3 as A3
from . import baseline
from . import d1
from . import d2
from . import evaluate as E
from . import labels as L
from . import portfolio as P
from . import walkforward as W

EID = "E031"
MIN_COVERAGE = 0.95


def keep(r):
    return d2.keep_fn("E027", FIRST_CUT)(r)


def load(conn: sqlite3.Connection, min_qv: float = 20e6, holdout_open: bool = False) -> Dict:
    info: dict = {}
    recs = baseline.load(conn, min_qv=min_qv, holdout_open=holdout_open, stats=info)
    recs, n_bad = A3.drop_bad(recs, A3.bad_bars(conn))
    max_sl = L.schemes()[1].max_sl_pct
    sld = {(s, b): x for s, b, x in conn.execute("SELECT symbol, bar_ts, sl_dist FROM signals")}
    by_sym: Dict[str, List[dict]] = {}
    for r in recs:
        by_sym.setdefault(r["symbol"], []).append(r)
    end = W.HOLDOUT_START if not holdout_open else 1 << 62
    out, blocked, no_close = [], 0, 0
    for sym, rs in by_sym.items():
        kl = conn.execute("SELECT open_time, open, high, low, close FROM klines WHERE symbol=? AND tf=? AND open_time < ? "
                          "ORDER BY open_time", (sym, TF, end)).fetchall()
        close = {k[0]: k[4] for k in kl}
        lvs = LV.for_signals(kl, [(r["bar_ts"], r["side"]) for r in rs])
        for r in rs:
            c, d = close.get(r["bar_ts"]), sld.get((sym, r["bar_ts"]))
            if c is None or d is None:
                no_close += 1
                continue
            if d / c * 100 > max_sl:      # botun gercek ST modunda strateji bu sinyali uretmez
                blocked += 1
                continue
            r["lv"] = lvs.get((r["bar_ts"], r["side"]))
            out.append(r)
    out.sort(key=lambda r: (r["bar_ts"], r["symbol"]))
    return {"recs": out, "no_funding": info["no_funding"], "bad": n_bad, "blocked": blocked, "no_close": no_close}


def portfolio(conn: sqlite3.Connection, recs: Sequence[dict], reps: int, progress=lambda s: None) -> Dict:
    lo, hi = W.VALID
    pol = P.Policy(scheme="st")
    allowed = {(r["symbol"], r["bar_ts"]): keep(r) for r in recs if W.split_of(r["bar_ts"]) == "dogrulama"}
    sigs = [s for s in P.load(conn, "st", pol.min_qv, since=lo, until=hi)
            if allowed.get((s.symbol, s.bar_ts)) is not None]
    paths = P.Paths(conn, chunk=60)
    out = {}
    for name, ss in (("taban", sigs), ("tutulan", [s for s in sigs if allowed[(s.symbol, s.bar_ts)]])):
        real = P.stats_of(P.simulate(ss, pol, paths), pol)
        out[name] = {"signals": len(ss), "real": real,
                     "mc": P.monte_carlo(ss, pol, lo, hi, reps, paths=paths) if reps else None}
        progress(f"  portfoy {name}: {len(ss)} sinyal, gercek sira bitis {real['end']:.0f}$")
    return out


def stage1(conn: sqlite3.Connection, min_qv: float = 20e6, reps: int = 300, progress=lambda s: None) -> Dict:
    d = load(conn, min_qv)
    progress(f"{len(d['recs'])} sinyal (gercek ST modu); engellenen {d['blocked']}, funding'i bilinmeyen "
             f"{d['no_funding']}, hatali mum {d['bad']}")
    leak = A3.leak_errors(conn) + d1.leak_errors(conn)
    res = E.evaluate_filter(d["recs"], keep, scheme="st", features=["sup_atr", "rv_pct", "btc_st_dir"], bad_coins=[],
                            leak_errors=leak, no_funding=d["no_funding"], bad_excluded=d["bad"])
    res["rule"] = f"sup_atr >= {FIRST_CUT:+.4f} -> ele (E027 esigi, degismez); sema botun gercek ST modu"
    res["cut"] = FIRST_CUT
    res["note"] = "dogrulama bu hipotez icin GORULMUS (D2 ikincil); karar 2026 dokunulmaz teste bagli"
    res["blocked"] = d["blocked"]
    res["portfolio"] = portfolio(conn, d["recs"], reps, progress)
    pv, pb = res["portfolio"]["tutulan"]["mc"], res["portfolio"]["taban"]["mc"]
    extra = []
    if pv and pb:
        if not pv["end_p50"] > pb["end_p50"]:
            extra.append(f"portfoy MC medyan bitis {pv['end_p50']:.0f}$ <= taban {pb['end_p50']:.0f}$")
        if pv["p_halt"] > pb["p_halt"] + 0.02:
            extra.append(f"alt sinira inme %{100 * pv['p_halt']:.0f} > taban %{100 * pb['p_halt']:.0f} + 2 puan")
    else:
        extra.append("portfoy Monte Carlo calistirilmadi")
    res["extra_fails"] = extra
    ch = res["checks"]
    if ch["veri"]["status"] == E.FAIL or ch["sizinti"]["status"] == E.FAIL:
        res["decision"] = ("REJECTED", "veri/sizinti kontrolu kaldi: " + "; ".join(res["gate"]))
    elif res["gate"] or extra:
        res["decision"] = ("FAILED", "; ".join(res["gate"] + extra))
    else:
        res["decision"] = ("TESTING", "dogrulama kapisi gecildi; 2026 dokunulmaz test kullanici onayi bekliyor")
    res["label_version"] = f"{L.LABEL_VERSION}+{LV.LEVELS_VERSION}"
    res["universe"] = f"likidite >= {min_qv / 1e6:g}M$, stop <= MAX_SL_PCT"
    return res


def coverage(conn: sqlite3.Connection, min_qv: float = 20e6) -> Dict:
    """2026 ACILMADAN once: olcunun kac sinyalde var oldugunu sayar (sonuca bakmaz)."""
    d = load(conn, min_qv, holdout_open=True)
    hs = [r for r in d["recs"] if W.split_of(r["bar_ts"]) == "holdout"]
    known = sum(1 for r in hs if keep(r) is not None)
    share = known / len(hs) if hs else 0.0
    return {"n": len(hs), "known": known, "share": share, "ok": bool(hs) and share >= MIN_COVERAGE}


def stage2(conn: sqlite3.Connection, min_qv: float = 20e6) -> Dict:
    """Yalnizca kayitta dokunulmaz testi acilmis E031 icin cagrilir."""
    d = load(conn, min_qv, holdout_open=True)
    h = E.holdout_check(d["recs"], keep, "st")
    st = h.get("stats") or {}
    ci, f2 = st.get("delta_ci"), (st.get("fee2") or {})
    if not (ci and ci[0] > 0):
        h["holdout_fails"].append(f"fark %95 {E._fmt_ci(ci)}: alt sinir > 0 degil")
    if f2.get("kept_mean") is None or f2["kept_mean"] <= 0:
        h["holdout_fails"].append(f"komisyon x2 tutulan ort {E._fmt(f2.get('kept_mean'))}R <= 0")
    h["holdout_ok"] = not h["holdout_fails"]
    h["rule"], h["cut"] = f"sup_atr >= {FIRST_CUT:+.4f} -> ele", FIRST_CUT
    return h


def _f(x, spec="+.3f") -> str:
    return "—" if x is None else format(x, spec)


def text(r: Dict) -> str:
    L_ = [f"E031 · {r['rule']}", f"  Not: {r['note']}"]
    for sp in ("egitim", "dogrulama"):
        v = r["splits"].get(sp)
        if v:
            L_.append(f"  {sp}: hepsi n={v['n_all']} ort {_f(v['all'].get('mean'))}R · tutulan n={v['n_kept']} ort "
                      f"{_f(v['kept'].get('mean'))}R · fark {_f(v['delta'])}R %95 {E._fmt_ci(v['delta_ci'])} · "
                      f"p={_f(v['perm_p'], '.4f')} · KF artisi {_f(v['pf_gain'])} · komisyon x2 tutulan ort "
                      f"{_f(v['fee2']['kept_mean'])}R")
    for nm in ("taban", "tutulan"):
        p_ = r["portfolio"][nm]
        m = p_["mc"] or {}
        L_.append(f"  portfoy {nm}: {p_['signals']} sinyal · gercek sira bitis {p_['real']['end']:.0f}$ · MC medyan "
                  f"{_f(m.get('end_p50'), '.0f')}$ · alt sinira inme %{_f(100 * m['p_halt'] if m else None, '.0f')}")
    L_.append("  kontroller: " + ", ".join(f"{c}={r['checks'][c]['status']}" for c in E.CHECKS))
    L_.append(f"  KARAR (asama 1): {r['decision'][0]} — {r['decision'][1]}")
    return "\n".join(L_)


"""D3 (docs/orion/SR_PROMPT.md, on kayit ROADMAP §28): hedefi dirence bagla, E028-E029.

Engel R = sinyal mumu kapanisinda bilinen ondeki ilk pivot (levels.obstacle). Tampon b x ATR (b egitimde secilir).
E028: TP = R - b*ATR (long; short +). E029: TP = %10 hedefi ile (R - b*ATR) icinden girise yakin olan.
Yedek (ayarlanmaz): engel yok ya da hedef basabas fiyatini gecmiyor -> %10 hedefi. Stop, giris, sinyal kumesi D2 ile ayni.
Kiyas: ayni sinyallerde esli fark (varyant - TP %10). 2026 okunmaz."""

from __future__ import annotations

import json
import sqlite3
from typing import Dict, List, Optional, Sequence

from bot.config import Settings
from bot.risk import RiskReject, realized_pnl, size_fixed

from .. import TF, TF_MS
from ..features import levels as LV
from . import a3 as A3
from . import d1
from . import d2
from . import evaluate as E
from . import labels as L
from . import paths as PT
from . import portfolio as P
from . import r3 as R3
from . import stats as S
from . import walkforward as W

FAMILY = ("E028", "E029")
BUFFERS = (0.0, 0.25, 0.5)
BASE = "tp10"
ALPHA = 0.05


def name_of(eid: str, b: float) -> str:
    return f"{eid}_b{b:g}"


NAMES = [name_of(e, b) for e in FAMILY for b in BUFFERS]


def breakeven(entry: float, side: str, fr: float) -> float:
    """Komisyon iki yon dahil K/Z'nin sifir oldugu cikis fiyati."""
    return entry * (1 + fr) / (1 - fr) if side == "long" else entry * (1 - fr) / (1 + fr)


def target(eid: str, b: float, obs: Optional[Dict], entry: float, side: str, fixed_tp: float, fr: float) -> Optional[float]:
    """Varyant hedef fiyati; None = yedek (%10 hedefi)."""
    if not obs or obs.get("price") is None:
        return None
    d = 1 if side == "long" else -1
    t = obs["price"] - d * b * obs["atr"]
    if d * (t - breakeven(entry, side, fr)) <= 0:
        return None
    if eid == "E029" and d * (fixed_tp - t) <= 0:      # %10 hedefi daha yakin: hedef uzaga tasinmaz
        return None
    return t


def replay_target(path, entry: float, side: str, cfg, free: float, tp_px: Optional[float] = None):
    """paths.replay_fx ile ayni (once stop, sonra hedef; hedef kaymasiz), yalniz hedef fiyati verilebilir."""
    try:
        plan = size_fixed(cfg, side, entry, 1.0, L._a2p, None, 5.0, free)
    except RiskReject:
        return "RED"
    tp = plan.tp if tp_px is None else tp_px
    d = 1 if side == "long" else -1
    slip = cfg.slippage_pct / 100
    for j, (hi, lo, _c, _s, _a) in enumerate(path):
        x = None
        if (lo <= plan.sl) if d == 1 else (hi >= plan.sl):
            x, why = plan.sl * (1 - d * slip), "SL"
        elif (hi >= tp) if d == 1 else (lo <= tp):
            x, why = tp, "TP"
        if x is not None:
            return j, x, why, realized_pnl(side, entry, x, plan.base_qty, cfg.fee_rate)[0], plan
    return None


def collect(conn: sqlite3.Connection, min_qv: float = 20e6, progress=lambda s: None) -> Dict:
    fx, base = d2.user_cfg()
    gate_cfg = L.schemes()[0]
    risk = Settings().sl_loss_usdt
    fr = fx.fee_rate
    bad = A3.bad_bars(conn)
    lo, hi = W.TRAIN[0], W.VALID[1]
    q = ("SELECT p.symbol, p.bar_ts, p.side, p.entry_ts, p.entry, p.sl_dist, p.n, p.end_reason, p.blob, "
         "s.st_funding, s.features, s.fx_pnl, s.fx_exit_ts FROM paths p JOIN signals s USING (symbol, bar_ts) "
         "WHERE p.path_version = ? AND p.bar_ts >= ? AND p.bar_ts < ? ORDER BY p.symbol, p.bar_ts")
    rows = conn.execute(q, (PT.PATH_VERSION, lo, hi)).fetchall()
    by_sym: Dict[str, List[tuple]] = {}
    for r in rows:
        by_sym.setdefault(r[0], []).append((r[1], r[2]))
    cnt = {"seen": 0, "cut": 0, "bad": 0, "rejected": 0, "open": 0, "no_funding": 0, "label_mismatch": 0,
           "base_mismatch": 0, "no_obstacle": 0}
    fallback = {n: 0 for n in NAMES}
    recs: List[Dict] = []
    cur, fund, fts, opens, obs_map = None, [], [], {}, {}
    for (sym, bt, side, ets, entry, sld, n, endr, blob, stf, feats, fxp, fxe) in rows:
        f = json.loads(feats)
        qv = f.get("quote_vol_30d")
        if min_qv and (qv is None or qv < min_qv):
            continue
        cnt["seen"] += 1
        if endr != "tam":
            cnt["cut"] += 1
            continue
        if A3.touches(bad, sym, bt - A3.LOOKBACK_BARS * TF_MS, ets + (n - 1) * TF_MS):
            cnt["bad"] += 1
            continue
        if sym != cur:
            cur = sym
            fund = conn.execute("SELECT ts, rate FROM funding WHERE symbol=? ORDER BY ts", (sym,)).fetchall()
            fts = [x[0] for x in fund]
            kl = conn.execute("SELECT open_time, open, high, low, close FROM klines WHERE symbol=? AND tf=? "
                              "AND open_time < ? ORDER BY open_time", (sym, TF, hi)).fetchall()
            opens = {r[0]: r[1] for r in kl}
            obs_map = LV.obstacles_for(kl, by_sym[sym])
            progress(f"  {sym} · {len(recs)} sinyal")
        path = PT.decode(blob)
        g20 = PT.replay_fx(path, entry, side, gate_cfg, gate_cfg.paper_start_equity)
        if isinstance(g20, tuple) and fxp is not None and not (
                ets + (g20[0] + 1) * TF_MS == fxe and abs(g20[3] - fxp) <= 1e-6 * max(1.0, abs(fxp))):
            cnt["label_mismatch"] += 1
        g = replay_target(path, entry, side, fx, fx.paper_start_equity)
        if g is None or g == "RED":
            cnt["open" if g is None else "rejected"] += 1
            continue
        ref = PT.replay_fx(path, entry, side, fx, fx.paper_start_equity)
        if not isinstance(ref, tuple) or ref[:4] != g[:4]:
            cnt["base_mismatch"] += 1
        plan = g[4]
        obs = obs_map.get((bt, side))
        if not obs or obs.get("price") is None:
            cnt["no_obstacle"] += 1
        res: Dict[str, Dict] = {}
        ok = stf is not None
        for nm, tp_px in [(BASE, None)] + [(name_of(e, b), target(e, b, obs, entry, side, plan.tp, fr))
                                           for e in FAMILY for b in BUFFERS]:
            if nm != BASE and tp_px is None:
                fallback[nm] += 1
            gg = g if tp_px is None else replay_target(path, entry, side, fx, fx.paper_start_equity, tp_px)
            if not isinstance(gg, tuple):
                ok = False
                break
            j, x, why, pnl, _pl = gg
            xt = ets + (j + 1) * TF_MS
            fu = L.funding_pnl(side, plan.base_qty, ets, xt, fund, fts, opens)
            if fu is None:
                ok = False
                break
            res[nm] = {"r": (pnl + fu) / risk, "fee_r": fee_r(side, entry, x, plan.base_qty, fr) / risk, "pnl": pnl,
                       "exit_ts": xt, "exit": x, "reason": why if tp_px is None or why == "SL" else "DIRENC",
                       "funding": fu, "tp_px": tp_px}
        if not ok:
            cnt["no_funding" if g else "open"] += 1
            continue
        recs.append({"symbol": sym, "bar_ts": bt, "side": side, "entry_ts": ets, "entry": entry, "sl_dist": sld,
                     "features": f, "adx": -1.0 if f.get("adx") is None else f["adx"], "res": res,
                     "split": W.split_of(bt)})
    recs.sort(key=lambda r: (r["bar_ts"], r["symbol"]))
    return {"recs": recs, "counts": cnt, "fallback": fallback, "base": base}


def fee_r(side: str, entry: float, x: float, qty: float, fr: float) -> float:
    return fr * (entry + x) * qty


def select(train: Sequence[Dict]) -> Dict[str, Dict]:
    out = {}
    for eid in FAMILY:
        means = [R3._mean([r["res"][name_of(eid, b)]["r"] for r in train]) for b in BUFFERS]
        best = max(means)
        tied = [i for i, m in enumerate(means) if abs(m - best) <= 1e-12]
        i = 1 if 1 in tied else tied[0]
        out[eid] = {"param": BUFFERS[i], "name": name_of(eid, BUFFERS[i]),
                    "train_means": dict(zip([f"{b:g}" for b in BUFFERS], means))}
    return out


def sigs_for(recs: Sequence[Dict], name: str) -> List[P.Sig]:
    out = []
    for r in recs:
        x = r["res"][name]
        out.append(P.Sig(r["symbol"], r["bar_ts"], r["side"], r["entry_ts"], r["entry"], r["sl_dist"], r["adx"],
                         x["exit_ts"], x["exit"], x["reason"], x["pnl"], x["funding"], tp_px=x["tp_px"]))
    return out


def portfolio(conn, recs: Sequence[Dict], names: Sequence[str], base: Settings, reps: int,
              progress=lambda s: None) -> Dict[str, Dict]:
    pol = P.Policy(scheme="fx")
    paths = P.Paths(conn, chunk=60)
    lo, hi = W.VALID
    out = {}
    for name in names:
        sigs = sigs_for(recs, name)
        real = P.stats_of(P.simulate(sigs, pol, paths, base=base), pol)
        out[name] = {"real": real, "mc": P.monte_carlo(sigs, pol, lo, hi, reps, paths=paths, base=base) if reps else None}
        progress(f"  portfoy {name}: gercek sira bitis {real['end']:.0f}$")
    return out


def run(conn: sqlite3.Connection, min_qv: float = 20e6, reps: int = 300, progress=lambda s: None,
        train_only: bool = False) -> Dict:
    progress("toplama (TP %10 + direnc hedefleri, yol tekrari + funding)...")
    col = collect(conn, min_qv, progress)
    recs, cnt = col["recs"], col["counts"]
    train = [r for r in recs if r["split"] == "egitim"]
    valid = [r for r in recs if r["split"] == "dogrulama"]
    sel = select(train)
    pb = R3.pbo(train, names=NAMES)
    progress(f"egitim n={len(train)} · dogrulama n={len(valid)} · PBO {pb.get('pbo')} · secim "
             f"{ {e: s['param'] for e, s in sel.items()} }")
    out = {"counts": cnt, "fallback": col["fallback"], "selection": sel, "pbo": pb, "n_train": len(train),
           "n_valid": len(valid)}
    if train_only:
        return out
    leak = d1.leak_errors(conn)
    cut = E.vol_threshold(recs)
    comps = {eid: R3.compare(valid, s["name"], base=BASE) for eid, s in sel.items()}
    adj = S.holm({eid: (1.0 if c["p"] is None else c["p"]) for eid, c in comps.items()})
    port = portfolio(conn, valid, [BASE] + [s["name"] for s in sel.values()], col["base"], reps, progress)
    excl = cnt["bad"]
    results = {}
    for eid, s in sel.items():
        c = comps[eid]
        reg = R3.regimes(valid, s["name"], cut, base=BASE)
        usable = {g: x for g, x in reg.items() if x["n_kept"] >= E.MIN_REGIME_N and x["delta"] is not None}
        pos = sum(1 for x in usable.values() if x["delta"] > 0)
        neg = len(usable) - pos
        ex = excl / (len(recs) + excl) if recs else 0.0
        hp, ci = adj.get(eid), c["delta_ci"]
        checks = {
            "veri": E._c(ex < E.BAD_SHARE, f"hatali mum yuzunden disarida {excl} sinyal (%{100 * ex:.2f}); funding'i "
                         f"bilinmeyen {cnt['no_funding']}, kesilen {cnt['cut']} disarida"),
            "sizinti": E._c(not leak and cnt["label_mismatch"] == 0 and cnt["base_mismatch"] == 0 and
                            not any(W.split_of(r["bar_ts"]) == "holdout" for r in recs),
                            f"seviye bakis-ileri {'temiz' if not leak else leak[0]}; TP %20 tekrari-etiket uyusmayan "
                            f"{cnt['label_mismatch']}; taban tekrari uyusmayan {cnt['base_mismatch']}; 2026 ornekte yok"),
            "rejim": E._c(pos >= 2 and pos > neg, f"n>={E.MIN_REGIME_N} olan {len(usable)} rejim: {pos} pozitif, {neg} negatif"),
            "maliyet": E._c(c["fee2"]["delta"] is not None and c["fee2"]["delta"] > 0 and c["fee2"]["kept_mean"] > 0,
                            f"komisyon x{E.FEE_MULT:g}: fark {E._fmt(c['fee2']['delta'])}R, varyant ort "
                            f"{E._fmt(c['fee2']['kept_mean'])}R"),
            "orneklem": E._c(c["n"] >= E.MIN_N, f"dogrulama n={c['n']} (sinir {E.MIN_N})"),
            "taban": E._c(bool(ci and ci[0] > 0 and hp is not None and hp < ALPHA),
                          f"esli fark {E._fmt(c['delta'])}R %95 {E._fmt_ci(ci)}, Holm p={E._fmt(hp, '.4f')} "
                          f"(ham {E._fmt(c['p'], '.4f')}; sinir {ALPHA})"),
        }
        pv, pbase = port[s["name"]], port[BASE]
        extra = []
        if pb.get("pbo") is None or pb["pbo"] >= R3.PBO_MAX:
            extra.append(f"PBO {E._fmt(pb.get('pbo'), '.3f')} >= {R3.PBO_MAX} (asiri uyum)")
        if pv["mc"] and pbase["mc"]:
            if not pv["mc"]["end_p50"] > pbase["mc"]["end_p50"]:
                extra.append(f"portfoy MC medyan bitis {pv['mc']['end_p50']:.0f}$ <= TP %10 {pbase['mc']['end_p50']:.0f}$")
            if pv["mc"]["p_halt"] > pbase["mc"]["p_halt"] + R3.HALT_SLACK:
                extra.append(f"alt sinira inme %{100 * pv['mc']['p_halt']:.0f} > TP %10 %{100 * pbase['mc']['p_halt']:.0f} + 2 puan")
        else:
            extra.append("portfoy Monte Carlo calistirilmadi")
        r = {"kind": "cikis", "split": "dogrulama", "scheme": "fx", "family": s["name"], "selection": s,
             "splits": {"dogrulama": {"n_kept": c["n"], "n_all": c["n"], "delta": c["delta"], "delta_ci": ci,
                                      "pf_gain": c["pf_gain"], "kept": c["variant"], "all": c["base"],
                                      "fee2": c["fee2"], "boot_p": c["p"]}},
             "holm_p": hp, "regimes": reg, "vol_cut": cut, "reasons": c["reasons"], "pbo": pb,
             "fallback": col["fallback"][s["name"]], "portfolio": {"variant": pv, "base": pbase},
             "checks": checks, "extra_fails": extra, "universe": f"likidite >= {min_qv / 1e6:g}M$",
             "label_version": f"{L.LABEL_VERSION}+{PT.PATH_VERSION}+{LV.LEVELS_VERSION}"}
        r["gate"] = E.promising_failures(r) + extra
        r["decision"] = R3.decide(r)
        results[eid] = r
    out["results"] = results
    return out


def _f(x, spec="+.3f") -> str:
    return "—" if x is None else format(x, spec)


def text(out: Dict) -> str:
    L_ = [f"D3 hedefi dirence bagla E028-E029 · egitim {out['n_train']} · dogrulama {out['n_valid']} · sayilar {out['counts']}",
          "Egitim secimi (tampon ATR): " + "; ".join(f"{e}: b={s['param']:g} (ortalamalar "
                                                     + ", ".join(f"{k}:{v:+.4f}" for k, v in s['train_means'].items()) + ")"
                                                     for e, s in out["selection"].items()),
          f"PBO {_f(out['pbo'].get('pbo'), '.3f')} · yedege dusen (engel yok / basabas altinda / E029'da %10 daha yakin): "
          + ", ".join(f"{k} {v}" for k, v in out["fallback"].items()), ""]
    for eid, r in (out.get("results") or {}).items():
        v = r["splits"]["dogrulama"]
        L_.append(f"{eid} ({r['family']}): TP %10 ort {_f(v['all'].get('mean'))}R -> varyant {_f(v['kept'].get('mean'))}R · "
                  f"esli fark {_f(v['delta'])}R %95 {E._fmt_ci(v['delta_ci'])} · Holm p={_f(r['holm_p'], '.4f')} · "
                  f"KF {_f(v['all'].get('pf'), '.2f')} -> {_f(v['kept'].get('pf'), '.2f')}")
        L_.append(f"  cikis nedenleri: {r['reasons']}")
        pv, pb = r["portfolio"]["variant"], r["portfolio"]["base"]
        for nm, p_ in (("TP %10", pb), ("varyant", pv)):
            m = p_["mc"] or {}
            L_.append(f"  portfoy {nm}: gercek sira bitis {p_['real']['end']:.0f}$ · MC medyan {_f(m.get('end_p50'), '.0f')}$ · "
                      f"alt sinira inme %{_f(100 * m['p_halt'] if m else None, '.0f')}")
        L_.append("  kontroller: " + ", ".join(f"{c}={r['checks'][c]['status']}" for c in E.CHECKS))
        L_.append(f"  KARAR: {r['decision'][0]} — {r['decision'][1]}")
        L_.append("")
    return "\n".join(L_)

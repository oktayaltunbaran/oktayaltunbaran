"""R3: cikis ailesi deneyi E017-E021 (on kayit: docs/orion/ROADMAP.md §20).

Akis (sirasi on kayitla ayni; sonuca bakip degistirilmez):
1. Toplama: yol etiketi (l4) olan likit sinyaller, egitim + dogrulama. Birincil kume = botun risk
   modunda acilacak sinyaller (stop <= MAX_SL_PCT). Her sinyal icin taban (Supertrend cikisi) ve
   15 yapilandirma; K/Z + funding (bacak basina), R = K/Z / risk ($).
   Kontroller: taban cikisi l3 etiketiyle birebir ayni; her cikis, yol cikis mumunda kesilse de ayni
   (bakis-ileri). Hatali mum iceren yol, funding'i bilinmeyen ve reddedilen sinyal disarida (sayilir).
2. Secim YALNIZCA egitimde: ailede en yuksek ortalama R; esitlikte orta deger.
3. PBO (CSCV): egitim 10 zaman blogu, C(10,5) = 252 bolme, 15 yapilandirma.
4. Dogrulama: secilen 5 varyant, esli fark (varyant - taban), Holm (aile E017-E021).
5. Portfoy: dogrulama Monte Carlo (telefon ayarlari) varyant vs taban, ayni tohum.
"""

from __future__ import annotations

import itertools
import json
import math
import random
import sqlite3
from typing import Dict, List, Optional, Sequence

from .. import TF, TF_MS
from . import a3 as A3
from . import evaluate as E
from . import exits as X
from . import labels as L
from . import paths as PT
from . import portfolio as P
from . import stats as S
from . import walkforward as W

FAMILY = tuple(X.FAMILIES)
ALPHA = 0.05
PBO_MAX = 0.2
PBO_BLOCKS = 10
HALT_SLACK = 0.02
BASE = "st"


def cfg_name(eid: str, param) -> str:
    return f"{eid}:{param:g}"


def all_cfgs() -> List[tuple]:
    return [(BASE, "st", 0)] + [(cfg_name(e, p), k, p) for e, k, p in X.configs()]


def _boot_p(d: Sequence[float], block: int, reps: int = 2000, seed: int = 19) -> Optional[float]:
    """Tek yonlu, merkezlenmis dairesel blok bootstrap: H0 ortalama fark = 0."""
    n = len(d)
    if n < 2:
        return None
    m = sum(d) / n
    c = [x - m for x in d]
    rng = random.Random(seed)  # nosec B311 - istatistik, kasitli tekrarlanabilir; guvenlik amacli degil
    b = max(1, min(block, n))
    k = math.ceil(n / b)
    ge = 0
    for _ in range(reps):
        tot, cnt = 0.0, 0
        for _ in range(k):
            s = rng.randrange(n)
            for j in range(b):
                if cnt == n:
                    break
                tot += c[(s + j) % n]
                cnt += 1
        ge += tot / n >= m - 1e-12
    return (ge + 1) / (reps + 1)


# ------------------------------------------------------------------ 1. toplama
def evaluate_signal(path, side: str, entry: float, sld: float, ets: int, qty: float, cfg, risk: float,
                    fund_fn) -> Optional[Dict]:
    """Tum yapilandirmalar; funding bilinmiyorsa None. Bakis-ileri kontrolu `leak` alaninda."""
    out, leak = {}, 0
    for name, kind, param in all_cfgs():
        legs = X.run_exit(kind, param, path, entry, side, sld, qty, cfg, complete=True)
        last = legs[-1][0]
        if legs[-1][3] != "UFUK":
            again = X.run_exit(kind, param, path[:last + 1], entry, side, sld, qty, cfg, complete=False)
            leak += again != legs
        pnl, fees = X.settle(legs, side, entry, cfg)
        fund = 0.0
        for j, _px, q, _w in legs:
            f = fund_fn(q, ets + (j + 1) * TF_MS)
            if f is None:
                return None
            fund += f
        out[name] = {"r": (pnl + fund) / risk, "fee_r": fees / risk, "exit_ts": ets + (last + 1) * TF_MS,
                     "reason": legs[-1][3], "pnl": pnl, "funding": fund,
                     "legs": [(px, q / qty) for _j, px, q, _w in legs]}
    out["_leak"] = leak
    return out


def collect(conn: sqlite3.Connection, min_qv: float = 20e6, secondary: bool = False,
            progress=lambda s: None) -> Dict:
    _fx, st = L.schemes()
    risk = st.risk_per_trade_usdt
    bad = A3.bad_bars(conn)
    lo, hi = W.TRAIN[0], W.VALID[1]
    q = ("SELECT p.symbol, p.bar_ts, p.side, p.entry_ts, p.entry, p.sl_dist, p.n, p.end_reason, p.blob, "
         "s.st_exit_ts, s.st_reason, s.st_pnl, s.fx_pnl, s.fx_funding, s.features, k.close "
         "FROM paths p JOIN signals s USING (symbol, bar_ts) LEFT JOIN klines k "
         "ON k.symbol = p.symbol AND k.tf = ? AND k.open_time = p.bar_ts "
         "WHERE p.path_version = ? AND p.bar_ts >= ? AND p.bar_ts < ? ORDER BY p.symbol, p.bar_ts")
    cnt = {"seen": 0, "blocked": 0, "cut": 0, "bad": 0, "rejected": 0, "no_funding": 0, "cut_secondary": 0,
           "label_mismatch": 0, "leak": 0, "examples": []}
    recs: List[Dict] = []
    cur, fund, fts, opens = None, [], [], {}
    for (sym, bt, side, ets, entry, sld, n, endr, blob, ste, str_, stp, fxp, fxf, feats, close) in \
            conn.execute(q, (TF, PT.PATH_VERSION, lo, hi)):
        f = json.loads(feats)
        qv = f.get("quote_vol_30d")
        if min_qv and (qv is None or qv < min_qv):
            continue
        cnt["seen"] += 1
        if close is None:
            raise ValueError(f"{sym} {bt}: sinyal mumunun kapanisi yok (ST engel kontrolu yapilamaz)")
        blocked = sld / close * 100 > st.max_sl_pct
        cnt["blocked"] += blocked
        if blocked and not secondary:
            continue
        if endr != "tam":
            cnt["cut_secondary" if blocked else "cut"] += 1
            continue
        if A3.touches(bad, sym, bt - A3.LOOKBACK_BARS * TF_MS, ets + (n - 1) * TF_MS):
            cnt["bad"] += 1
            continue
        qty = X.try_qty(st, side, entry, sld, st.paper_start_equity)
        if qty is None:
            cnt["rejected"] += 1
            continue
        if sym != cur:
            cur = sym
            fund = conn.execute("SELECT ts, rate FROM funding WHERE symbol=? ORDER BY ts", (sym,)).fetchall()
            fts = [x[0] for x in fund]
            opens = dict(conn.execute("SELECT open_time, open FROM klines WHERE symbol=? AND tf=?", (sym, TF)))
            if len(recs) % 200 < 1:
                progress(f"  {sym} · {len(recs)} sinyal")
        res = evaluate_signal(PT.decode(blob), side, entry, sld, ets, qty, st, risk,
                              lambda qq, xt: L.funding_pnl(side, qq, ets, xt, fund, fts, opens))
        if res is None:
            cnt["no_funding"] += 1
            continue
        b = res[BASE]
        ok = b["exit_ts"] == ste and b["reason"] == str_ and abs(b["pnl"] - stp) <= 1e-9 * max(1.0, abs(stp))
        if not ok:
            cnt["label_mismatch"] += 1
            if len(cnt["examples"]) < 5:
                cnt["examples"].append([sym, bt, b["exit_ts"], b["reason"], b["pnl"], ste, str_, stp])
        cnt["leak"] += res.pop("_leak")
        recs.append({"symbol": sym, "bar_ts": bt, "side": side, "entry_ts": ets, "entry": entry, "sl_dist": sld,
                     "blocked": blocked, "split": W.split_of(bt), "features": f,
                     "adx": -1.0 if f.get("adx") is None else f["adx"],
                     "fx_r": None if fxp is None or fxf is None else (fxp + fxf) / risk, "res": res})
    recs.sort(key=lambda r: (r["bar_ts"], r["symbol"]))
    return {"recs": recs, "counts": cnt}


# ------------------------------------------------------------------ 2-3. secim + PBO (yalnizca egitim)
def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def select(train: Sequence[Dict]) -> Dict[str, Dict]:
    out = {}
    for eid, (_kind, ps) in X.FAMILIES.items():
        means = [_mean([r["res"][cfg_name(eid, p)]["r"] for r in train]) for p in ps]
        best = max(means)
        tied = [i for i, m in enumerate(means) if abs(m - best) <= 1e-12]
        i = 1 if 1 in tied else tied[0]
        out[eid] = {"param": ps[i], "name": cfg_name(eid, ps[i]), "train_means": dict(zip([f"{p:g}" for p in ps], means))}
    return out


def pbo(train: Sequence[Dict], blocks: int = PBO_BLOCKS, names: Optional[Sequence[str]] = None) -> Dict:
    names = list(names) if names is not None else [cfg_name(e, p) for e, _k, p in X.configs()]
    n = len(train)
    if n < blocks * 10:
        return {"pbo": None, "detail": f"egitim n={n} PBO icin az"}
    edges = [round(i * n / blocks) for i in range(blocks + 1)]
    sums = [[sum(r["res"][c]["r"] for r in train[edges[b]:edges[b + 1]]) for b in range(blocks)] for c in names]
    cnts = [edges[b + 1] - edges[b] for b in range(blocks)]
    lam, over = [], 0
    for ins in itertools.combinations(range(blocks), blocks // 2):
        oos = [b for b in range(blocks) if b not in ins]
        is_m = [sum(s[b] for b in ins) / sum(cnts[b] for b in ins) for s in sums]
        oos_m = [sum(s[b] for b in oos) / sum(cnts[b] for b in oos) for s in sums]
        star = max(range(len(names)), key=lambda c: (is_m[c], -c))
        below = sum(1 for v in oos_m if v < oos_m[star])
        eq = sum(1 for v in oos_m if v == oos_m[star]) - 1
        rank = below + 1 + eq / 2                     # 1 = en kotu, N = en iyi
        w = rank / (len(names) + 1)
        x = math.log(w / (1 - w))
        lam.append(x)
        over += x <= 0
    return {"pbo": over / len(lam), "splits": len(lam), "configs": len(names), "blocks": blocks,
            "lambda_median": sorted(lam)[len(lam) // 2]}


# ------------------------------------------------------------------ 4. dogrulama
def compare(recs: Sequence[Dict], name: str, base: str = BASE) -> Dict:
    a = [r["res"][name]["r"] for r in recs]
    b = [r["res"][base]["r"] for r in recs]
    d = [x - y for x, y in zip(a, b)]
    blk = E._block(len(d))
    sa, sb = S.summary(a), S.summary(b)
    fa = [r["res"][name]["r"] - (E.FEE_MULT - 1) * r["res"][name]["fee_r"] for r in recs]
    fb = [r["res"][base]["r"] - (E.FEE_MULT - 1) * r["res"][base]["fee_r"] for r in recs]
    return {"n": len(d), "variant": sa, "base": sb, "delta": _mean(d),
            "delta_ci": S.block_bootstrap_ci(d, block=blk) if len(d) > 1 else None,
            "p": _boot_p(d, blk),
            "pf_gain": (sa["pf"] - sb["pf"]) if sa.get("pf") is not None and sb.get("pf") is not None else None,
            "fee2": {"delta": _mean([x - y for x, y in zip(fa, fb)]), "kept_mean": _mean(fa)},
            "reasons": _reasons(recs, name)}


def _reasons(recs, name):
    out: Dict[str, int] = {}
    for r in recs:
        k = r["res"][name]["reason"]
        out[k] = out.get(k, 0) + 1
    return out


def regimes(recs: Sequence[Dict], name: str, cut: float, base: str = BASE) -> Dict[str, Dict]:
    g: Dict[str, List[float]] = {}
    for r in recs:
        k = E.regime_of(r, cut)
        if k:
            g.setdefault(k, []).append(r["res"][name]["r"] - r["res"][base]["r"])
    return {k: {"n_kept": len(v), "n_all": len(v), "delta": _mean(v)} for k, v in sorted(g.items())}


# ------------------------------------------------------------------ 5. portfoy
def sigs_for(recs: Sequence[Dict], name: str) -> List[P.Sig]:
    out = []
    for r in recs:
        x = r["res"][name]
        legs = tuple((px, fr) for px, fr in x["legs"])
        out.append(P.Sig(r["symbol"], r["bar_ts"], r["side"], r["entry_ts"], r["entry"], r["sl_dist"], r["adx"],
                         x["exit_ts"], legs[-1][0], x["reason"], x["pnl"], x["funding"],
                         legs=legs if len(legs) > 1 else None))
    return out


def portfolio(recs: Sequence[Dict], names: Sequence[str], reps: int, pol: Optional[P.Policy] = None,
              progress=lambda s: None) -> Dict[str, Dict]:
    pol = pol or P.Policy(scheme="st")
    lo, hi = W.VALID
    out = {}
    for name in names:
        sigs = sigs_for(recs, name)
        real = P.stats_of(P.simulate(sigs, pol), pol)
        out[name] = {"real": real, "mc": P.monte_carlo(sigs, pol, lo, hi, reps) if reps else None}
        progress(f"  portfoy {name}: bitis {real['end']:.0f}$")
    return out


# ------------------------------------------------------------------ hepsi
def run(conn: sqlite3.Connection, min_qv: float = 20e6, reps: int = 500, secondary: bool = True,
        progress=lambda s: None) -> Dict:
    progress("toplama (yol etiketleri + 16 cikis)...")
    col = collect(conn, min_qv, secondary=secondary, progress=progress)
    cnt, every = col["counts"], col["recs"]
    prim = [r for r in every if not r["blocked"]]
    train = [r for r in prim if r["split"] == "egitim"]
    valid = [r for r in prim if r["split"] == "dogrulama"]
    sel = select(train)
    pb = pbo(train)
    progress(f"egitim n={len(train)} · dogrulama n={len(valid)} · PBO {pb.get('pbo')}")
    cut = E.vol_threshold(prim)
    comps = {eid: compare(valid, s["name"]) for eid, s in sel.items()}
    adj = S.holm({eid: c["p"] for eid, c in comps.items() if c["p"] is not None})
    port = portfolio(valid, [BASE] + [s["name"] for s in sel.values()], reps, progress=progress)
    kept_all = len(prim)
    excl = cnt["bad"]
    results = {}
    for eid, s in sel.items():
        c = comps[eid]
        reg = regimes(valid, s["name"], cut)
        usable = {g: x for g, x in reg.items() if x["n_kept"] >= E.MIN_REGIME_N and x["delta"] is not None}
        pos = sum(1 for x in usable.values() if x["delta"] > 0)
        neg = len(usable) - pos
        ex = excl / (kept_all + excl) if kept_all + excl else 0.0
        hp = adj.get(eid)
        ci = c["delta_ci"]
        checks = {
            "veri": E._c(ex < E.BAD_SHARE, f"hatali mum yuzunden disarida {excl} sinyal (%{100 * ex:.2f}); sinir "
                         f"%{100 * E.BAD_SHARE:g}; funding'i bilinmeyen {cnt['no_funding']}, reddedilen {cnt['rejected']}, "
                         f"veri bitimiyle kesilen {cnt['cut']} disarida"),
            "sizinti": E._c(cnt["label_mismatch"] == 0 and cnt["leak"] == 0 and
                            not any(W.split_of(r["bar_ts"]) == "holdout" for r in every),
                            f"taban cikisi l3 etiketiyle uyusmayan {cnt['label_mismatch']}; yol cikis mumunda kesilince "
                            f"degisen cikis {cnt['leak']}; 2026 ornekte yok"),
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
        if pb.get("pbo") is None or pb["pbo"] >= PBO_MAX:
            extra.append(f"PBO {E._fmt(pb.get('pbo'), '.3f')} >= {PBO_MAX} (asiri uyum)")
        if pv["mc"] and pbase["mc"]:
            if not pv["mc"]["end_p50"] > pbase["mc"]["end_p50"]:
                extra.append(f"portfoy MC medyan bitis {pv['mc']['end_p50']:.0f}$ <= Supertrend {pbase['mc']['end_p50']:.0f}$")
            if pv["mc"]["p_halt"] > pbase["mc"]["p_halt"] + HALT_SLACK:
                extra.append(f"alt sinira inme olasiligi %{100 * pv['mc']['p_halt']:.0f} > Supertrend "
                             f"%{100 * pbase['mc']['p_halt']:.0f} + {100 * HALT_SLACK:.0f} puan")
        else:
            extra.append("portfoy Monte Carlo calistirilmadi")
        r = {"kind": "cikis", "split": "dogrulama", "scheme": "st", "family": s["name"], "selection": s,
             "splits": {"dogrulama": {"n_kept": c["n"], "n_all": c["n"], "delta": c["delta"], "delta_ci": ci,
                                      "pf_gain": c["pf_gain"], "kept": c["variant"], "all": c["base"],
                                      "fee2": c["fee2"], "boot_p": c["p"]}},
             "holm_p": hp, "regimes": reg, "vol_cut": cut, "reasons": c["reasons"], "pbo": pb,
             "portfolio": {"variant": pv, "base": pbase}, "checks": checks, "extra_fails": extra}
        r["gate"] = E.promising_failures(r) + extra
        r["decision"] = decide(r)
        results[eid] = r
    sec = None
    if secondary:
        sec = {}
        for split in ("egitim", "dogrulama"):
            rs = [r for r in every if r["split"] == split]
            sec[split] = {"n": len(rs), "base": _mean([r["res"][BASE]["r"] for r in rs]),
                          **{eid: _mean([r["res"][s["name"]]["r"] for r in rs]) for eid, s in sel.items()}}
    fx_ref = {sp: _mean([r["fx_r"] for r in prim if r["split"] == sp and r["fx_r"] is not None])
              for sp in ("egitim", "dogrulama")}
    return {"results": results, "counts": {k: v for k, v in cnt.items()}, "n_train": len(train),
            "n_valid": len(valid), "selection": sel, "pbo": pb, "secondary": sec, "fx_ref": fx_ref,
            "base_train": _mean([r["res"][BASE]["r"] for r in train])}


def decide(r: Dict) -> tuple:
    ch = r["checks"]
    if ch["veri"]["status"] == E.FAIL or ch["sizinti"]["status"] == E.FAIL:
        return "REJECTED", "veri/sizinti kontrolu kaldi: " + "; ".join(r["gate"])
    return ("PROMISING", "R3 motor kapisi gecildi") if not r["gate"] else ("FAILED", "; ".join(r["gate"]))


def text(out: Dict) -> str:
    f = E._fmt
    c = out["counts"]
    lines = ["R3 cikis ailesi deneyi (E017-E021) · botun risk modu sinyalleri (stop <= %6) · likidite >= 20M$ · 2026 KILITLI",
             f"Egitim n={out['n_train']} · dogrulama n={out['n_valid']} · disarida: hatali mum {c['bad']}, "
             f"funding yok {c['no_funding']}, red {c['rejected']}, kesik yol {c['cut']} · taban = Supertrend cikisi",
             f"Kontrol: taban = l3 etiketi (uyusmayan {c['label_mismatch']}), bakis-ileri (degisen {c['leak']})",
             f"Taban egitim ort {f(out['base_train'])}R · kullanici semasi (FX) referans egitim {f(out['fx_ref']['egitim'])}R / "
             f"dogrulama {f(out['fx_ref']['dogrulama'])}R (kendi boyutuyla)",
             f"PBO (CSCV, {out['pbo'].get('splits')} bolme, 15 yapilandirma): {f(out['pbo'].get('pbo'), '.3f')} "
             f"(sinir < {PBO_MAX})", ""]
    for eid, r in out["results"].items():
        s = r["selection"]
        v = r["splits"]["dogrulama"]
        pv, pb = r["portfolio"]["variant"], r["portfolio"]["base"]
        tm = " / ".join(f"{k}:{f(m)}" for k, m in s["train_means"].items())
        lines.append(f"{eid} {X.FAMILIES[eid][0]} · egitim ortalamalari {tm} -> secilen {s['param']:g}")
        lines.append(f"   dogrulama: varyant {f(v['kept']['mean'])}R (KF {f(v['kept'].get('pf'), '.2f')}) vs taban "
                     f"{f(v['all']['mean'])}R (KF {f(v['all'].get('pf'), '.2f')}) · fark {f(v['delta'])}R "
                     f"{E._fmt_ci(v['delta_ci'])} Holm p={f(r['holm_p'], '.4f')}")
        if pv["mc"]:
            lines.append(f"   portfoy MC: medyan bitis {pv['mc']['end_p50']:.0f}$ vs taban {pb['mc']['end_p50']:.0f}$ · "
                         f"alt sinir %{100 * pv['mc']['p_halt']:.0f} vs %{100 * pb['mc']['p_halt']:.0f} · "
                         f"gercek sira {pv['real']['end']:.0f}$ vs {pb['real']['end']:.0f}$")
        for k, ch in r["checks"].items():
            lines.append(f"   [{ch['status']}] {k}: {ch['detail']}")
        lines.append(f"   KARAR: {r['decision'][0]} · {r['decision'][1]}")
        lines.append("")
    if out.get("secondary"):
        lines.append("Ikincil (karara girmez): tum likit sinyaller (stop > %6 dahil), cikis karsilastirmasi, ort R")
        for sp, x in out["secondary"].items():
            lines.append(f"   {sp} n={x['n']}: taban {f(x['base'])} · " +
                         " · ".join(f"{eid} {f(x[eid])}" for eid in out["results"]))
    return "\n".join(lines)

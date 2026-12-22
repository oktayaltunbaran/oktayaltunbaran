"""R4: meta-etiketleme E022-E023 (on kayit: docs/orion/ROADMAP.md §22).

Sinyal anindaki 13 olcuden L2 lojistik regresyon "bu islem kar eder mi" olasiligini tahmin eder;
skoru egitim skorlarinin %30 diliminin altindaki sinyaller elenir. Model, on isleme, lambda ve esik
YALNIZCA egitimden; dogrulama yalnizca degerlendirilir. Saf Python (numpy yok).
"""

from __future__ import annotations

import itertools
import math
import random
import sqlite3
from typing import Dict, List, Optional, Sequence, Tuple

from .. import TF
from . import a3 as A3
from . import baseline
from . import evaluate as E
from . import labels as L
from . import portfolio as P
from . import stats as S
from . import walkforward as W

FAMILY = ("E022", "E023")
SCHEME = {"E022": "st", "E023": "fx"}
ALPHA = 0.05
LAMBDAS = (1.0, 10.0, 100.0)
CV_FOLDS = 5
DROP_Q = 0.30
PBO_MAX = 0.2
PBO_BLOCKS = 10
HALT_SLACK = 0.02
STOP_REASONS = ("SL", "IZ-STOP")
# kullanilan Faz 3 olculeri (sizinti kontrolu bunlari bilinen olculer listesiyle karsilastirir)
USED = ("taker_share", "ema200_slope", "btc_st_dir", "btc_ema200_slope", "funding", "funding_pct",
        "rel_volume", "quote_vol_30d", "efficiency", "adx", "rv_pct", "bbw_pct")
COLS = ("yon", "taker_share_h", "ema200_slope_h", "btc_st_dir_h", "btc_ema200_slope_h", "funding_h",
        "funding_pct_h", "ln_rel_volume", "ln_quote_vol", "efficiency", "adx", "rv_pct", "bbw_pct")


def _ln(x):
    return math.log(x) if x is not None and x > 0 else None


def _mul(x, d, c=0.0):
    return None if x is None else d * (x - c)


def transform(rec: dict) -> List[Optional[float]]:
    f = rec["features"]
    d = 1 if rec["side"] == "long" else -1
    return [float(d), _mul(f.get("taker_share"), d, 0.5), _mul(f.get("ema200_slope"), d),
            _mul(f.get("btc_st_dir"), d), _mul(f.get("btc_ema200_slope"), d), _mul(f.get("funding"), d),
            _mul(f.get("funding_pct"), d, 50.0), _ln(f.get("rel_volume")), _ln(f.get("quote_vol_30d")),
            f.get("efficiency"), f.get("adx"), f.get("rv_pct"), f.get("bbw_pct")]


# ------------------------------------------------------------------ on isleme (yalnizca egitimden)
def _q(xs: List[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(p * (len(xs) - 1))))]


class Prep:
    def __init__(self, raw: Sequence[Sequence[Optional[float]]]):
        k = len(raw[0])
        self.med, self.lo, self.hi, self.mu, self.sd = [], [], [], [], []
        for j in range(k):
            col = [r[j] for r in raw if r[j] is not None]
            med = _q(col, 0.5) if col else 0.0
            lo, hi = (_q(col, 0.01), _q(col, 0.99)) if col else (0.0, 0.0)
            vals = [min(hi, max(lo, med if r[j] is None else r[j])) for r in raw]
            mu = sum(vals) / len(vals)
            sd = math.sqrt(sum((v - mu) ** 2 for v in vals) / len(vals)) or 1.0
            self.med.append(med)
            self.lo.append(lo)
            self.hi.append(hi)
            self.mu.append(mu)
            self.sd.append(sd)

    def __call__(self, row: Sequence[Optional[float]]) -> List[float]:
        return [(min(self.hi[j], max(self.lo[j], self.med[j] if x is None else x)) - self.mu[j]) / self.sd[j]
                for j, x in enumerate(row)]


# ------------------------------------------------------------------ L2 lojistik (Newton / IRLS)
def _solve(a: List[List[float]], b: List[float]) -> List[float]:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        if abs(m[c][c]) < 1e-15:
            raise ValueError("tekil matris")
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                if f:
                    for k in range(c, n + 1):
                        m[r][k] -= f * m[c][k]
    return [m[i][n] / m[i][i] for i in range(n)]


def _sig(z: float) -> float:
    return 1 / (1 + math.exp(-z)) if z >= 0 else math.exp(z) / (1 + math.exp(z))


def fit(x: Sequence[Sequence[float]], y: Sequence[int], lam: float, iters: int = 25) -> List[float]:
    """w[0] = sabit (cezasiz); kayip = -log-olabilirlik + lam/2 * |w[1:]|^2."""
    k = len(x[0]) + 1
    w = [0.0] * k
    rows = [[1.0, *r] for r in x]
    for _ in range(iters):
        g = [0.0] * k
        h = [[0.0] * k for _ in range(k)]
        for r, t in zip(rows, y):
            p = _sig(sum(a * b for a, b in zip(w, r)))
            e, v = p - t, p * (1 - p)
            for i in range(k):
                g[i] += e * r[i]
                vi = v * r[i]
                hi = h[i]
                for j in range(i, k):
                    hi[j] += vi * r[j]
        for i in range(k):
            for j in range(i):
                h[i][j] = h[j][i]
            if i:
                g[i] += lam * w[i]
                h[i][i] += lam
        step = _solve(h, g)
        w = [a - b for a, b in zip(w, step)]
        if max(abs(s) for s in step) < 1e-9:
            break
    return w


def predict(w: Sequence[float], x: Sequence[Sequence[float]]) -> List[float]:
    return [_sig(w[0] + sum(a * b for a, b in zip(w[1:], r))) for r in x]


# ------------------------------------------------------------------ olcumler
def logloss(p: Sequence[float], y: Sequence[int]) -> float:
    eps = 1e-12
    return -sum(t * math.log(max(eps, q)) + (1 - t) * math.log(max(eps, 1 - q)) for q, t in zip(p, y)) / len(y)


def brier(p: Sequence[float], y: Sequence[int]) -> float:
    return sum((q - t) ** 2 for q, t in zip(p, y)) / len(y)


def auc(p: Sequence[float], y: Sequence[int]) -> Optional[float]:
    pos = sum(y)
    neg = len(y) - pos
    if not pos or not neg:
        return None
    order = sorted(range(len(p)), key=lambda i: p[i])
    ranks = [0.0] * len(p)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and p[order[j + 1]] == p[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return (sum(r for r, t in zip(ranks, y) if t) - pos * (pos + 1) / 2) / (pos * neg)


def calibration(p: Sequence[float], y: Sequence[int], bins: int = 5) -> Dict:
    order = sorted(range(len(p)), key=lambda i: p[i])
    out = []
    for b in range(bins):
        idx = order[round(b * len(order) / bins):round((b + 1) * len(order) / bins)]
        if idx:
            out.append({"n": len(idx), "pred": sum(p[i] for i in idx) / len(idx), "real": sum(y[i] for i in idx) / len(idx)})
    base = sum(y) / len(y)
    return {"bins": out, "brier": brier(p, y), "brier_base": brier([base] * len(y), y), "auc": auc(p, y),
            "logloss": logloss(p, y), "base_rate": base, "n": len(y)}


# ------------------------------------------------------------------ egitim: lambda secimi (ileriye yuruyen CV) + PBO
def folds(n: int, k: int = CV_FOLDS) -> List[Tuple[int, int]]:
    e = [round(i * n / k) for i in range(k + 1)]
    return [(e[i], e[i + 1]) for i in range(k)]


def walk_forward(raw: Sequence[Sequence[Optional[float]]], y: Sequence[int], lam: float) -> Tuple[List[float], List[bool], int]:
    """Dilim 2..5 icin: onceki dilimlerle (on isleme dahil) kur, sonrakini tahmin et.
    Donus: (tahminler, tut kararlari, ilk tahmin edilen satir)."""
    fs = folds(len(raw))
    preds: List[float] = []
    keeps: List[bool] = []
    for a, b in fs[1:]:
        prep = Prep(raw[:a])
        xt = [prep(r) for r in raw[:a]]
        w = fit(xt, y[:a], lam)
        cut = _q(predict(w, xt), DROP_Q)
        pv = predict(w, [prep(r) for r in raw[a:b]])
        preds += pv
        keeps += [q >= cut for q in pv]
    return preds, keeps, fs[1][0]


def cscv(sums: List[List[float]], cnts: List[List[int]], blocks: int) -> Dict:
    """sums[c][b], cnts[c][b]: yapilandirma c, blok b. Ortalama = toplam / sayi (tutulanlar)."""
    n_cfg = len(sums)
    lam, over = [], 0
    for ins in itertools.combinations(range(blocks), blocks // 2):
        oos = [b for b in range(blocks) if b not in ins]

        def m(c, bs):
            k = sum(cnts[c][b] for b in bs)
            return sum(sums[c][b] for b in bs) / k if k else -math.inf
        is_m = [m(c, ins) for c in range(n_cfg)]
        oos_m = [m(c, oos) for c in range(n_cfg)]
        star = max(range(n_cfg), key=lambda c: (is_m[c], -c))
        below = sum(1 for v in oos_m if v < oos_m[star])
        eq = sum(1 for v in oos_m if v == oos_m[star]) - 1
        w = (below + 1 + eq / 2) / (n_cfg + 1)
        x = math.log(w / (1 - w))
        lam.append(x)
        over += x <= 0
    return {"pbo": over / len(lam), "splits": len(lam), "configs": n_cfg, "blocks": blocks}


def train_model(train: Sequence[dict], key: str) -> Dict:
    raw = [transform(r) for r in train]
    y = [1 if r[key] > 0 else 0 for r in train]
    cv, wf = {}, {}
    for lam in LAMBDAS:
        p, k, start = walk_forward(raw, y, lam)
        cv[lam] = logloss(p, y[start:])
        wf[lam] = (p, k, start)
    best = min(cv.values())
    lam = max(l_ for l_, v in cv.items() if abs(v - best) <= 1e-12)
    prep = Prep(raw)
    xt = [prep(r) for r in raw]
    w = fit(xt, y, lam)
    cut = _q(predict(w, xt), DROP_Q)
    # PBO: lambda yapilandirmalari, ileriye yuruyen tahminler uzerinde, tutulanlarin ortalama R'si
    start = wf[LAMBDAS[0]][2]
    rs = [r[key] for r in train[start:]]
    e = [round(i * len(rs) / PBO_BLOCKS) for i in range(PBO_BLOCKS + 1)]
    sums = [[sum(x for x, kk in zip(rs[e[b]:e[b + 1]], wf[lm][1][e[b]:e[b + 1]]) if kk) for b in range(PBO_BLOCKS)]
            for lm in LAMBDAS]
    cnts = [[sum(1 for kk in wf[lm][1][e[b]:e[b + 1]] if kk) for b in range(PBO_BLOCKS)] for lm in LAMBDAS]
    p, _k, start = wf[lam]
    return {"lambda": lam, "cv_logloss": {f"{k:g}": v for k, v in cv.items()}, "w": w, "prep": prep, "cut": cut,
            "coef": dict(zip(("sabit",) + COLS, w)), "pbo": cscv(sums, cnts, PBO_BLOCKS),
            "calib_train_wf": calibration(p, y[start:]), "train_max_ts": max(r["bar_ts"] for r in train),
            "n_train": len(train)}


def scorer(model: Dict):
    def score(rec: dict) -> float:
        return predict(model["w"], [model["prep"](transform(rec))])[0]
    return score


def negative_control(train: Sequence[dict], valid: Sequence[dict], key: str, lam: float, seed: int = 29) -> Optional[float]:
    """Egitim etiketleri karistirilarak kurulan modelin dogrulama AUC'si (~0.5 beklenir)."""
    raw = [transform(r) for r in train]
    y = [1 if r[key] > 0 else 0 for r in train]
    random.Random(seed).shuffle(y)  # nosec B311 - istatistiksel negatif kontrol
    prep = Prep(raw)
    w = fit([prep(r) for r in raw], y, lam)
    pv = predict(w, [prep(transform(r)) for r in valid])
    return auc(pv, [1 if r[key] > 0 else 0 for r in valid])


# ------------------------------------------------------------------ veri
def load(conn: sqlite3.Connection, min_qv: float, holdout_open: bool = False) -> Dict:
    info: dict = {}
    recs = baseline.load(conn, min_qv=min_qv, holdout_open=holdout_open, stats=info)
    recs, n_bad = A3.drop_bad(recs, A3.bad_bars(conn))
    _fx, st = L.schemes()
    extra = {}
    for sym, bt, entry, sld, fxx, fxr, stx, str_, close in conn.execute(
            "SELECT s.symbol, s.bar_ts, s.entry, s.sl_dist, s.fx_exit, s.fx_reason, s.st_exit, s.st_reason, k.close "
            "FROM signals s LEFT JOIN klines k ON k.symbol = s.symbol AND k.tf = ? AND k.open_time = s.bar_ts", (TF,)):
        extra[(sym, bt)] = (entry, sld, fxx, fxr, stx, str_, close)
    for r in recs:
        entry, sld, fxx, fxr, stx, str_, close = extra[(r["symbol"], r["bar_ts"])]
        if close is None:
            raise ValueError(f"{r['symbol']} {r['bar_ts']}: sinyal mumunun kapanisi yok")
        r["blocked"] = sld / close * 100 > st.max_sl_pct
        for s, x, why in (("fx", fxx, fxr), ("st", stx, str_)):
            r[f"{s}_slip"] = slip_r(r[f"{s}_fee"], entry, x, why, st)
    return {"recs": recs, "no_funding": info["no_funding"], "bad_excluded": n_bad}


def slip_r(fee_r: float, entry: Optional[float], exit_: Optional[float], reason: Optional[str], cfg) -> float:
    """Kayma x2 ek maliyeti (R). Miktar komisyondan geri cozulur: q*(giris+cikis) = komisyon / fr.
    Bir kayma daha: giriste her zaman, cikista yalnizca stop turu cikislarda (hedef limit emirdir)."""
    if not entry or not exit_ or not cfg.fee_rate:
        return 0.0
    q = fee_r * cfg.sl_loss_usdt / cfg.fee_rate / (entry + exit_)
    return cfg.slippage_pct / 100 * q * (entry + (exit_ if reason in STOP_REASONS else 0.0)) / cfg.sl_loss_usdt


def universe(recs: Sequence[dict], eid: str) -> List[dict]:
    return [r for r in recs if not r["blocked"]] if SCHEME[eid] == "st" else list(recs)


# ------------------------------------------------------------------ calistirma
def train_only(conn: sqlite3.Connection, min_qv: float = 20e6) -> Dict:
    d = load(conn, min_qv)
    out = {}
    for eid in FAMILY:
        key = f"{SCHEME[eid]}_r"
        train = [r for r in universe(d["recs"], eid) if W.split_of(r["bar_ts"]) == "egitim"]
        m = train_model(train, key)
        out[eid] = {k: v for k, v in m.items() if k not in ("w", "prep")}
    return out


def slip_stress(recs: Sequence[dict], keep, scheme: str) -> Dict:
    v = [r for r in recs if W.split_of(r["bar_ts"]) == "dogrulama"]
    xs = [r[f"{scheme}_r"] - r[f"{scheme}_slip"] for r in v]
    mask = [bool(keep(r)) for r in v]
    kept = [x for x, m in zip(xs, mask) if m]
    km = sum(kept) / len(kept) if kept else None
    return {"delta": (km - sum(xs) / len(xs)) if kept else None, "kept_mean": km}


def portfolio(conn: sqlite3.Connection, recs: Sequence[dict], keep, scheme: str, reps: int, progress=lambda s: None) -> Dict:
    lo, hi = W.VALID
    pol = P.Policy(scheme=scheme)
    allowed = {(r["symbol"], r["bar_ts"]): bool(keep(r)) for r in recs if W.split_of(r["bar_ts"]) == "dogrulama"}
    sigs = [s for s in P.load(conn, scheme, pol.min_qv, since=lo, until=hi) if (s.symbol, s.bar_ts) in allowed]
    paths = P.Paths(conn, chunk=60)
    out = {}
    for name, ss in (("taban", sigs), ("tutulan", [s for s in sigs if allowed[(s.symbol, s.bar_ts)]])):
        real = P.stats_of(P.simulate(ss, pol, paths), pol)
        out[name] = {"signals": len(ss), "real": real,
                     "mc": P.monte_carlo(ss, pol, lo, hi, reps, paths=paths) if reps else None}
        progress(f"  portfoy {scheme} {name}: {len(ss)} sinyal, gercek sira bitis {real['end']:.0f}$")
    return out


def run(conn: sqlite3.Connection, min_qv: float = 20e6, reps: int = 500, progress=lambda s: None) -> Dict:
    d = load(conn, min_qv)
    progress(f"{len(d['recs'])} sinyal; hatali mum yuzunden {d['bad_excluded']}, funding'i bilinmeyen "
             f"{d['no_funding']} disarida; bakis-ileri testi...")
    leak = A3.leak_errors(conn)
    results = {}
    for eid in FAMILY:
        scheme = SCHEME[eid]
        key = f"{scheme}_r"
        rs = universe(d["recs"], eid)
        train = [r for r in rs if W.split_of(r["bar_ts"]) == "egitim"]
        valid = [r for r in rs if W.split_of(r["bar_ts"]) == "dogrulama"]
        m = train_model(train, key)
        progress(f"{eid}: egitim n={len(train)}, lambda={m['lambda']:g}, PBO {m['pbo']['pbo']:.3f}")
        score = scorer(m)
        sc = {(r["symbol"], r["bar_ts"]): score(r) for r in rs}

        def keep(r, sc=sc, cut=m["cut"]):
            return sc[(r["symbol"], r["bar_ts"])] >= cut
        fit_leak = [] if m["train_max_ts"] < W.TRAIN[1] else ["model egitim disi satirla kuruldu"]
        res = E.evaluate_filter(rs, keep, scheme=scheme, features=USED, bad_coins=[], leak_errors=leak + fit_leak,
                                no_funding=d["no_funding"], bad_excluded=d["bad_excluded"])
        res["kind"] = "meta"
        pv = [sc[(r["symbol"], r["bar_ts"])] for r in valid]
        yv = [1 if r[key] > 0 else 0 for r in valid]
        res["model"] = {k: v for k, v in m.items() if k not in ("w", "prep")}
        res["calib_valid"] = calibration(pv, yv)
        res["negative_control_auc"] = negative_control(train, valid, key, m["lambda"])
        res["slip2"] = slip_stress(rs, keep, scheme)
        res["portfolio"] = portfolio(conn, rs, keep, scheme, reps, progress)
        results[eid] = res
    raw = {eid: (r["splits"].get("dogrulama") or {}).get("perm_p") for eid, r in results.items()}
    adj = S.holm({k: (1.0 if v is None else v) for k, v in raw.items()})
    for eid, r in results.items():
        v = r["splits"].get("dogrulama") or {}
        ci = v.get("delta_ci")
        r["family"], r["raw_p"], r["holm_p"] = ",".join(FAMILY), raw[eid], adj[eid]
        r["checks"]["taban"] = E._c(bool(ci and ci[0] > 0 and adj[eid] < ALPHA),
                                    f"fark {E._fmt(v.get('delta'))}R %95 {E._fmt_ci(ci)}, ham p={E._fmt(raw[eid], '.4f')}, "
                                    f"Holm p={adj[eid]:.4f} (sinir {ALPHA})")
        extra = []
        s2 = r["slip2"]
        if not (s2["delta"] is not None and s2["delta"] > 0 and s2["kept_mean"] is not None and s2["kept_mean"] > 0):
            extra.append(f"kayma x2: fark {E._fmt(s2['delta'])}R, tutulan ort {E._fmt(s2['kept_mean'])}R")
        pbo_v = r["model"]["pbo"]["pbo"]
        if pbo_v >= PBO_MAX:
            extra.append(f"PBO {pbo_v:.3f} >= {PBO_MAX}")
        pt, pk = r["portfolio"]["taban"]["mc"], r["portfolio"]["tutulan"]["mc"]
        if pt and pk:
            if not pk["end_p50"] > pt["end_p50"]:
                extra.append(f"portfoy MC medyan bitis {pk['end_p50']:.0f}$ <= taban {pt['end_p50']:.0f}$")
            if pk["p_halt"] > pt["p_halt"] + HALT_SLACK:
                extra.append(f"alt sinira inme %{100 * pk['p_halt']:.0f} > taban %{100 * pt['p_halt']:.0f} + "
                             f"{100 * HALT_SLACK:.0f} puan")
        else:
            extra.append("portfoy Monte Carlo calistirilmadi")
        r["extra_fails"] = extra
        r["gate"] = E.promising_failures(r) + extra
        ch = r["checks"]
        if ch["veri"]["status"] == E.FAIL or ch["sizinti"]["status"] == E.FAIL:
            r["decision"] = ("REJECTED", "veri/sizinti kontrolu kaldi: " + "; ".join(r["gate"]))
        else:
            r["decision"] = ("PROMISING", "R4 motor kapisi gecildi") if not r["gate"] else ("FAILED", "; ".join(r["gate"]))
    return results


def holdout(conn: sqlite3.Connection, eid: str, min_qv: float = 20e6) -> Dict:
    """Yalnizca kayitta 2026 acilmis E023 icin. Model ayni egitimle yeniden kurulur (deterministik)."""
    d = load(conn, min_qv, holdout_open=True)
    scheme = SCHEME[eid]
    rs = universe(d["recs"], eid)
    train = [r for r in rs if W.split_of(r["bar_ts"]) == "egitim"]
    m = train_model(train, f"{scheme}_r")
    score = scorer(m)
    res = E.holdout_check(rs, lambda r: score(r) >= m["cut"], scheme)
    res["lambda"], res["cut"] = m["lambda"], m["cut"]
    return res


def text(results: Dict[str, Dict]) -> str:
    f = E._fmt
    out = ["R4 meta-etiketleme (E022-E023) · model yalnizca egitimde · en zayif %30 elenir", ""]
    for eid, r in results.items():
        m = r["model"]
        v = r["splits"].get("dogrulama") or {}
        cv, cl = m["calib_train_wf"], r["calib_valid"]
        out.append(f"{eid} ({SCHEME[eid]}) · egitim n={m['n_train']} · lambda {m['lambda']:g} (CV log-kayip "
                   f"{', '.join(f'{k}:{x:.4f}' for k, x in m['cv_logloss'].items())}) · PBO {m['pbo']['pbo']:.3f}")
        out.append(f"   kalibrasyon egitim (ileriye yuruyen): AUC {f(cv['auc'], '.3f')}, Brier {cv['brier']:.4f} vs taban oran "
                   f"{cv['brier_base']:.4f} · dogrulama: AUC {f(cl['auc'], '.3f')}, Brier {cl['brier']:.4f} vs {cl['brier_base']:.4f}"
                   f" · negatif kontrol AUC {f(r['negative_control_auc'], '.3f')}")
        out.append("   dogrulama kutulari (tahmin -> gercek kazanma): " +
                   " | ".join(f"{b['pred']:.2f}->{b['real']:.2f}" for b in cl["bins"]))
        if v:
            out.append(f"   dogrulama: tutulan {v['n_kept']}/{v['n_all']} · ort {f(v['kept'].get('mean'))}R vs hepsi "
                       f"{f(v['all'].get('mean'))}R · fark {f(v['delta'])}R {E._fmt_ci(v['delta_ci'])} · KF artisi {f(v['pf_gain'])}")
        pt, pk = r["portfolio"]["taban"], r["portfolio"]["tutulan"]
        if pt["mc"]:
            out.append(f"   portfoy MC medyan {pk['mc']['end_p50']:.0f}$ vs taban {pt['mc']['end_p50']:.0f}$ · alt sinir "
                       f"%{100 * pk['mc']['p_halt']:.0f} vs %{100 * pt['mc']['p_halt']:.0f}")
        out.append(f"   kayma x2: fark {f(r['slip2']['delta'])}R, tutulan ort {f(r['slip2']['kept_mean'])}R")
        for k, ch in r["checks"].items():
            out.append(f"   [{ch['status']}] {k}: {ch['detail']}")
        out.append(f"   KARAR: {r['decision'][0]} · {r['decision'][1]}")
        out.append("")
    return "\n".join(out)

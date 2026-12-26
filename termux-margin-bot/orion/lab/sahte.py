"""S3 / E046 (docs/orion/SAHTE_PROMPT.md): sahte kirilimi 1 dk teyit aninda tahmin et; H yolu.

H yolu: 1 dk teyit (T1'in D girisi) aninda olasilik p >= esik ise erken gir (D sonucu), degilse bugunku gibi 2s
kapanisi bekle (A sonucu; sahte ise islem yok). Filtre hatasi teyitli islemi asla kaybettirmez, yalniz erken
giris primini kaybettirir. Model, olculer, esik ve kapilar ON KAYITTA sabit (E046); sonuca bakip degismez.
Donem 2021-03..2025-12 (gorulmus); 2026 okunmaz."""

from __future__ import annotations

import math
import sqlite3
from typing import Dict, List, Optional, Sequence

from . import tetik as G
from . import tetik1dk as T1
from . import walkforward as W
from .k1 import boot_ci

EID = "E046"
LAMBDA = 1.0
ITERS = 400
LR = 0.5
DAY = 86_400_000
TRAIN_FOLDS = [(W._ms(2022, 1), W._ms(2023, 1)), (W._ms(2023, 1), W._ms(2024, 1)), (W._ms(2024, 1), W._ms(2024, 7))]


# ---------- model (saf Python, L2 lojistik) ----------

def _sig(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


class Logit:
    """Standartlastirilmis olculer; amac = ort. log-kayip + (LAMBDA / 2n)·||w||² (kesisim cezasiz)."""

    def __init__(self, names: Sequence[str]):
        self.names = list(names)
        self.mu: List[float] = []
        self.sd: List[float] = []
        self.w: List[float] = []
        self.b = 0.0

    def _z(self, x: Dict[str, float]) -> List[float]:
        return [(x[n] - m) / s for n, m, s in zip(self.names, self.mu, self.sd)]

    def fit(self, X: List[Dict[str, float]], y: List[int]) -> "Logit":
        n, d = len(X), len(self.names)
        self.mu = [sum(x[k] for x in X) / n for k in self.names]
        self.sd = []
        for k, m in zip(self.names, self.mu):
            v = sum((x[k] - m) ** 2 for x in X) / n
            self.sd.append(math.sqrt(v) if v > 1e-18 else 1.0)
        Z = [self._z(x) for x in X]
        w, b = [0.0] * d, math.log((sum(y) + 0.5) / (n - sum(y) + 0.5))
        for _ in range(ITERS):
            gw, gb = [0.0] * d, 0.0
            for z, t in zip(Z, y):
                e = _sig(b + sum(wi * zi for wi, zi in zip(w, z))) - t
                gb += e
                for j in range(d):
                    gw[j] += e * z[j]
            w = [wi - LR * (g / n + LAMBDA * wi / n) for wi, g in zip(w, gw)]
            b -= LR * gb / n
        self.w, self.b = w, b
        return self

    def p(self, x: Dict[str, float]) -> float:
        return _sig(self.b + sum(wi * zi for wi, zi in zip(self.w, self._z(x))))

    def coefs(self) -> Dict[str, float]:
        return dict(zip(self.names, self.w))


def auc(ps: Sequence[float], ys: Sequence[int]) -> Optional[float]:
    pos = sum(ys)
    neg = len(ys) - pos
    if not pos or not neg:
        return None
    order = sorted(range(len(ps)), key=lambda i: ps[i])
    rank, i = [0.0] * len(ps), 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and ps[order[j + 1]] == ps[order[i]]:
            j += 1
        for t in range(i, j + 1):
            rank[order[t]] = (i + j) / 2 + 1
        i = j + 1
    return (sum(r for r, t in zip(rank, ys) if t) - pos * (pos + 1) / 2) / (pos * neg)


# ---------- veri kumesi ----------

def first_k(side: str, T: float, bs: Sequence[tuple]) -> Optional[int]:
    s = 1 if side == "long" else -1
    return next((i for i, b in enumerate(bs) if (b[4] > T if s == 1 else b[4] < T)), None)


def build(conn: sqlite3.Connection, cache: sqlite3.Connection, progress=lambda m: None) -> Dict:
    from ..data import minute as M
    from ..features import breakout as B
    cfg = G._st_cfg()
    slip, fee = cfg.slippage_pct / 100, cfg.fee_rate
    evs = [e for e in G.events(conn, None, progress) if e.get("stop") is not None and e["bar_ts"] < W.HOLDOUT_START]
    by_sym: Dict[str, List[dict]] = {}
    for e in evs:
        by_sym.setdefault(e["symbol"], []).append(e)
    rows, no_data, btc_missing = [], 0, 0
    for n, (sym, es) in enumerate(sorted(by_sym.items())):
        if n % 100 == 0:
            progress(f"olcu {n}/{len(by_sym)} {sym}")
        kl = conn.execute("SELECT open_time, open, high, low, close, volume FROM klines WHERE symbol=? AND tf='2h' "
                          "AND open_time < ? ORDER BY open_time", (sym, W.HOLDOUT_START)).fetchall()
        idx = {r[0]: i for i, r in enumerate(kl)}
        ctx = B.Context(kl)
        for e in es:
            bs = M.bars(cache, sym, e["bar_ts"], T1.BAR_MIN)
            i = idx.get(e["bar_ts"])
            if len(bs) < T1.BAR_MIN * 0.9 or i is None:
                no_data += 1
                continue
            d = T1.way_d(e, bs, slip, fee)
            d2 = T1.way_d(e, bs, slip, 2 * fee)
            base2 = 0.0
            if e["confirmed"]:
                base2 = G.r_of(e["side"], e["entry"], e["exit"], e["stop"], 2 * fee) or 0.0
            k = first_k(e["side"], e["trigger"], bs)
            early = k is not None and d["why"] not in ("son_dk", "1dk_yok_taban", "fitil")
            r = {"symbol": sym, "bar_ts": e["bar_ts"], "side": e["side"], "y": 1 if e["confirmed"] else 0,
                 "a": e["base"], "d": d["d"] or 0.0, "a2": base2, "d2": d2["d"] or 0.0, "early": early,
                 "exit_ts": e.get("exit_ts") or e["bar_ts"] + G.TF_MS, "x": None}
            if early:
                c = ctx.at(i)
                if c is None:
                    no_data += 1
                    continue
                btc = M.bars(cache, "BTC", e["bar_ts"], T1.BAR_MIN) if sym != "BTC" else None
                x = B.features(c, e["side"], e["trigger"], e["plan_sl"], bs, k, btc, is_btc=sym == "BTC")
                btc_missing += 1 if x.pop("btc_missing", False) else 0
                if any(v is None or (isinstance(v, float) and not math.isfinite(v)) for v in x.values()):
                    no_data += 1
                    continue
                r["x"] = x
            rows.append(r)
    return {"rows": rows, "no_data": no_data, "btc_missing": btc_missing, "n_events": len(evs),
            "names": list(B.NAMES)}


# ---------- kural ve degerlendirme ----------

def threshold(fit: List[Dict]) -> Dict:
    conf = [r["d"] - r["a"] for r in fit if r["early"] and r["y"]]
    fake = [-r["d"] for r in fit if r["early"] and not r["y"]]
    prim = sum(conf) / len(conf) if conf else 0.0
    loss = sum(fake) / len(fake) if fake else 0.0
    th = 1.0 if prim <= 0 else (loss / (prim + loss) if prim + loss > 0 else 0.0)
    return {"prim": prim, "kayip": loss, "esik": th}


def fit_model(fit: List[Dict], names: Sequence[str]) -> Dict:
    ex = [r for r in fit if r["early"]]
    m = Logit(names).fit([r["x"] for r in ex], [r["y"] for r in ex])
    return {"model": m, **threshold(fit)}


def apply(rows: List[Dict], fm: Dict, fee2: bool = False) -> List[Dict]:
    """Her olaya h (H yolu R) ve p yazar; kopya doner."""
    out = []
    for r in rows:
        q = dict(r)
        a, d = (r["a2"], r["d2"]) if fee2 else (r["a"], r["d"])
        q["p"] = fm["model"].p(r["x"]) if r["early"] else None
        q["go"] = bool(r["early"] and q["p"] >= fm["esik"])
        q["h"] = d if q["go"] else a
        q["a_"] = a
        out.append(q)
    return out


def diff_ci(rows: List[Dict]):
    g: Dict[int, List[float]] = {}
    for r in rows:
        g.setdefault(r["bar_ts"] // DAY, []).append(r["h"] - r["a_"])
    return boot_ci(g)


def stats(rows: List[Dict]) -> Dict:
    ex = [r for r in rows if r["early"]]
    go = [r for r in rows if r["go"]]
    conf = sorted((r for r in rows if r["y"]), key=lambda r: r["a_"], reverse=True)
    top = conf[:max(1, len(conf) // 10)] if conf else []
    ps = [r["p"] for r in ex]
    return {"n": len(rows), "n_early_possible": len(ex), "n_go": len(go),
            "go_conf_share": (sum(r["y"] for r in go) / len(go)) if go else None,
            "base_conf_share": (sum(r["y"] for r in ex) / len(ex)) if ex else None,
            "auc": auc(ps, [r["y"] for r in ex]) if ex else None,
            "a": sum(r["a_"] for r in rows), "h": sum(r["h"] for r in rows),
            "ci": diff_ci(rows), "top_n": len(top), "top_a": sum(r["a_"] for r in top), "top_h": sum(r["h"] for r in top)}


def calibration(rows: List[Dict], bins: int = 5) -> List[Dict]:
    ex = sorted((r for r in rows if r["early"]), key=lambda r: r["p"])
    out = []
    for b in range(bins):
        part = ex[b * len(ex) // bins:(b + 1) * len(ex) // bins]
        if part:
            out.append({"p_ort": sum(r["p"] for r in part) / len(part), "teyit": sum(r["y"] for r in part) / len(part),
                        "n": len(part), "d_minus_a": sum(r["d"] - r["a"] for r in part)})
    return out


def _purged(rows: List[Dict], start: int) -> List[Dict]:
    return [r for r in rows if r["bar_ts"] < start and r["exit_ts"] <= start - DAY]


def stage1(data: Dict) -> Dict:
    rows = [r for r in data["rows"] if W.split_of(r["bar_ts"]) == "egitim"]
    oof, folds = [], []
    for a, b in TRAIN_FOLDS:
        fit = _purged(rows, a)
        test = [r for r in rows if a <= r["bar_ts"] < b]
        fm = fit_model(fit, data["names"])
        t = apply(test, fm)
        oof += t
        s = stats(t)
        folds.append({"start": a, "end": b, "n_fit": len(fit), "esik": fm["esik"], "prim": fm["prim"],
                      "kayip": fm["kayip"], "a": s["a"], "h": s["h"], "n_go": s["n_go"], "auc": s["auc"],
                      "go_conf_share": s["go_conf_share"]})
    s = stats(oof)
    ci = s["ci"]
    full = fit_model(_purged(rows, W.TRAIN[1]), data["names"])     # betimleme: yalniz egitimle uydurulmus katsayilar
    return {"folds": folds, "oof": s, "calibration": calibration(oof), "coefs_train": full["model"].coefs(),
            "gate": bool(ci and ci[0] is not None and ci[0] > 0)}


def stage2(data: Dict) -> Dict:
    tr = _purged([r for r in data["rows"] if W.split_of(r["bar_ts"]) == "egitim"], W.VALID[0])
    va = [r for r in data["rows"] if W.split_of(r["bar_ts"]) == "dogrulama"]
    fm = fit_model(tr, data["names"])
    v = apply(va, fm)
    v2 = apply(va, fm, fee2=True)
    s, s2 = stats(v), stats(v2)
    quarters = []
    for a, b in W.FOLDS:
        q = [r for r in v if a <= r["bar_ts"] < b]
        quarters.append(sum(r["h"] - r["a_"] for r in q))
    ci = s["ci"]
    fails = []
    if not (ci and ci[0] is not None and ci[0] > 0):
        fails.append(f"GA alt <= 0 ({ci})")
    if sum(1 for q in quarters if q > 0) < 4:
        fails.append(f"ceyrek pozitif {sum(1 for q in quarters if q > 0)}/6 < 4")
    if not s2["h"] - s2["a"] > 0:
        fails.append(f"komisyon x2 fark {s2['h'] - s2['a']:+.1f}R")
    if s["top_h"] < s["top_a"]:
        fails.append(f"en iyi %10 H {s['top_h']:.1f}R < A {s['top_a']:.1f}R")
    if s["n_go"] < 100:
        fails.append(f"erken giris {s['n_go']} < 100")
    return {"valid": s, "fee2": s2, "quarters": quarters, "esik": fm["esik"], "prim": fm["prim"], "kayip": fm["kayip"],
            "coefs": fm["model"].coefs(), "calibration": calibration(v), "fails": fails}


def checks(data: Dict, s1: Dict, s2: Optional[Dict], leak: List[str]) -> Dict:
    from . import evaluate as E
    n = data["n_events"]
    share = data["no_data"] / n if n else 0.0
    c = {"veri": E._c(share < 0.01, f"1 dk/olcu verisi olmayan {data['no_data']}/{n} olay (%{100 * share:.2f}); "
                                    f"BTC verisi eksik {data['btc_missing']}"),
         "sizinti": E._c(not leak, "bakis-ileri testi temiz" if not leak else f"{len(leak)} hata, or. {leak[0]}")}
    if s2 is None:
        ci = s1["oof"]["ci"]
        c["rejim"] = E._c(None, "dogrulama acilmadi")
        c["maliyet"] = E._c(None, "dogrulama acilmadi")
        c["orneklem"] = E._c(None, "dogrulama acilmadi")
        c["taban"] = E._c(False, f"asama 1 kat disi H-A fark/olay GA {ci} alt <= 0")
        return c
    pos = sum(1 for q in s2["quarters"] if q > 0)
    c["rejim"] = E._c(pos >= 4, f"6 ceyrekten {pos} pozitif")
    c["maliyet"] = E._c(s2["fee2"]["h"] - s2["fee2"]["a"] > 0, f"komisyon x2 fark {s2['fee2']['h'] - s2['fee2']['a']:+.1f}R")
    c["orneklem"] = E._c(s2["valid"]["n_go"] >= 100, f"erken giris n={s2['valid']['n_go']} (sinir 100)")
    ci = s2["valid"]["ci"]
    c["taban"] = E._c(bool(ci and ci[0] is not None and ci[0] > 0), f"H-A fark/olay GA {ci}")
    return c


def leak_sample(conn, cache, data: Dict, n: int = 200) -> List[str]:
    """Gercek veride bakis-ileri: ilk n erken giris olayinda olculer kesim sonrasi bozulunca degismemeli."""
    from ..data import minute as M
    from ..features import breakout as B
    errs: List[str] = []
    done = 0
    for r in data["rows"]:
        if not r["early"] or done >= n:
            continue
        kl = conn.execute("SELECT open_time, open, high, low, close, volume FROM klines WHERE symbol=? AND tf='2h' "
                          "AND open_time < ? ORDER BY open_time", (r["symbol"], W.HOLDOUT_START)).fetchall()
        i = next((j for j, q in enumerate(kl) if q[0] == r["bar_ts"]), None)
        e = next((x for x in G.scan([list(q) for q in kl], [True] * len(kl), lo=r["bar_ts"], hi=r["bar_ts"] + 1)), None)
        if i is None or e is None:
            continue
        bs = M.bars(cache, r["symbol"], r["bar_ts"], T1.BAR_MIN)
        k = first_k(e["side"], e["trigger"], bs)
        btc = M.bars(cache, "BTC", r["bar_ts"], T1.BAR_MIN) if r["symbol"] != "BTC" else None
        errs += [f"{r['symbol']} {r['bar_ts']}: {x}" for x in
                 B.lookahead_check(kl, i, e["side"], e["trigger"], e["plan_sl"], bs, k, btc)]
        done += 1
    return errs


def run(conn, cache, progress=lambda m: None) -> Dict:
    data = build(conn, cache, progress)
    progress(f"{len(data['rows'])} olay; bakis-ileri ornegi...")
    leak = leak_sample(conn, cache, data)
    s1 = stage1(data)
    out = {"n_events": data["n_events"], "no_data": data["no_data"], "btc_missing": data["btc_missing"],
           "leak": leak[:10], "stage1": s1, "stage2": None}
    if leak:
        out["decision"] = ("REJECTED", "sizinti: " + "; ".join(leak[:3]))
    elif not s1["gate"]:
        out["decision"] = ("FAILED", f"asama 1: kat disi H-A GA {s1['oof']['ci']} alt <= 0; dogrulama acilmadi")
    else:
        s2 = stage2(data)
        out["stage2"] = s2
        out["decision"] = ("FAILED", "asama 2: " + "; ".join(s2["fails"])) if s2["fails"] else \
            ("PROMISING", "dogrulama kapisi gecildi; ileriye donuk golge ve 2026 kullanici onayiyla")
    out["checks"] = checks(data, s1, out["stage2"], leak)
    return out


def _f(x, k=3):
    return "—" if x is None else f"{x:+.{k}f}"


def text(out: Dict) -> str:
    s1 = out["stage1"]
    o = s1["oof"]
    L = [f"E046 sahte kirilim tahmini · {out['n_events']} dokunus · verisi eksik {out['no_data']} · "
         f"BTC eksik {out['btc_missing']} · sizinti {len(out['leak'])}",
         "Asama 1 egitim, kat disi (2022, 2023, 2024-H1):"]
    for f in s1["folds"]:
        L.append(f"  kat {G._d(f['start'])}: uydurma {f['n_fit']} · esik {f['esik']:.3f} (prim {_f(f['prim'])}, kayip "
                 f"{_f(f['kayip'])}) · AUC {_f(f['auc'])} · erken {f['n_go']} (teyit payi {_f(f['go_conf_share'])}) · "
                 f"A {f['a']:+.1f}R H {f['h']:+.1f}R")
    L.append(f"  TOPLAM: AUC {_f(o['auc'])} · erken {o['n_go']}/{o['n_early_possible']} · teyit payi erken "
             f"{_f(o['go_conf_share'])} / hepsi {_f(o['base_conf_share'])} · A {o['a']:+.1f}R H {o['h']:+.1f}R · "
             f"H-A fark/olay GA [{_f((o['ci'] or (None, None))[0])}, {_f((o['ci'] or (None, None))[1])}]")
    L.append("  katsayilar, yalniz egitim (standart; arti = teyit olasiligini artirir): " +
             ", ".join(f"{k}={w:+.2f}" for k, w in s1["coefs_train"].items()))
    L.append("  kalibrasyon (p dilimi: ort p / gercek teyit / n / D-A):")
    for c in s1["calibration"]:
        L.append(f"    {c['p_ort']:.2f} / {c['teyit']:.2f} / {c['n']} / {c['d_minus_a']:+.1f}R")
    s2 = out["stage2"]
    if s2 is None:
        L.append("Asama 2 dogrulama: ACILMADI")
    else:
        v = s2["valid"]
        L.append(f"Asama 2 dogrulama: esik {s2['esik']:.3f} · AUC {_f(v['auc'])} · erken {v['n_go']} · A {v['a']:+.1f}R "
                 f"H {v['h']:+.1f}R · GA {v['ci']} · ceyrekler {[round(q, 1) for q in s2['quarters']]}")
        L.append("  katsayilar (standart): " + ", ".join(f"{k}={w:+.2f}" for k, w in s2["coefs"].items()))
    L.append(f"KARAR: {out['decision'][0]} — {out['decision'][1]}")
    return "\n".join(L)

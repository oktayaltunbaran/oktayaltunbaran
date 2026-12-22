"""A3: ilk gercek arastirma deneyleri (E001, E002, E004, E006). Kurallar burada, sonuclar gorulmeden
sabitlenmistir; esikler yalnizca EGITIM bolumunden hesaplanir, karar DOGRULAMA bolumunde verilir.
Dokunulmaz test (2026) kilitli kalir.

Filtre deneyleri (her sinyal icin tut / ele):
* E001 zayif katilim : yonle hizali taker payi (long: taker_share, short: 1 - taker_share) egitimdeki
                       alt %33'luk dilimin altindaysa ELE.
* E002 dusuk hacim   : rel_volume (hacim / onceki 50 mum medyani) egitimdeki alt %33'un altindaysa ELE.
* E004 BTC'ye ters   : sinyal yonu BTC 2s Supertrend yonune tersse ELE (BTC'nin kendi sinyali: olcu yok).
Birincil sema: kullanicinin semasi (FX, +%20/-%7); Supertrend iz suren (ST) ikincil olarak raporlanir,
karara girmez.

Davranis deneyi (islem kurali degil):
* E006 sikisma       : bbw_pct <= 10 (Bollinger genisligi onceki 540 mumun en dar %10'unda) olan mumdan
                       sonraki 12 mumun mutlak log getirisi, ayni coinin diger mumlarina gore buyuk mu?
                       Coin basina d = ln(ort|getiri| sikisma / ort|getiri| hepsi); ornek ortusmesin diye
                       her 12. mum. Test: coinler uzerinde tek yonlu isaret cevirme permutasyonu, Holm,
                       esik p < 0.01. Maliyet kontrolu uygulanmaz ("yok") -> PROMISING olamaz; dogrulanirsa
                       islem kurali ayri bir deneyle (parent=E006) test edilir.

Coklu test: dort deneyin birincil p-degerleri tek aile (Holm). Durumlar motor tarafindan yazilir:
kapidan gecen -> PROMISING; veri/sizinti kontrolu kalan -> REJECTED; digerleri -> FAILED.
"""

from __future__ import annotations

import math
import random
import sqlite3
from typing import Dict, List, Optional, Sequence

from .. import TF_MS
from ..features import behavior as B
from . import baseline
from . import labels as L
from . import evaluate as E
from . import stats as S
from . import walkforward as W

FAMILY = ("E001", "E002", "E004", "E006")
ALPHA = {"E001": 0.05, "E002": 0.05, "E004": 0.05, "E006": 0.01, "E010": 0.05, "E011": 0.05, "E012": 0.05,
         "E013": 0.05, "E014": 0.05, "E015": 0.05}
FEATURES = {"E001": ["taker_share"], "E002": ["rel_volume"], "E004": ["btc_st_dir"], "E006": ["bbw_pct"],
            "E010": ["crowd_ls_pct"], "E011": ["top_ls_pct"], "E012": ["smart_vs_crowd"]}
SQUEEZE_PCT = 10.0
HORIZON = 12
TERCILE = 1 / 3
LEAK_COINS = ("BTC", "ETH", "SOL")


def aligned_taker(r: dict) -> Optional[float]:
    t = r["features"].get("taker_share")
    if t is None:
        return None
    return t if r["side"] == "long" else 1.0 - t


def quantile(xs: Sequence[float], q: float) -> Optional[float]:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else None


def rules(recs: Sequence[dict]) -> Dict[str, Dict]:
    """Esikler yalnizca egitim bolumunden. Donus: deney -> {"keep": fn, "rule": metin, "cut": esik}."""
    train = [r for r in recs if W.split_of(r["bar_ts"]) == "egitim"]
    c1 = quantile([x for x in map(aligned_taker, train) if x is not None], TERCILE)
    c2 = quantile([r["features"]["rel_volume"] for r in train if r["features"].get("rel_volume") is not None], TERCILE)

    def k1(r):
        x = aligned_taker(r)
        return None if x is None or c1 is None else x >= c1

    def k2(r):
        x = r["features"].get("rel_volume")
        return None if x is None or c2 is None else x >= c2

    def k4(r):
        d = r["features"].get("btc_st_dir")
        if r["symbol"] == "BTC" or d not in (1, -1):
            return None
        return d == (1 if r["side"] == "long" else -1)

    def cut(x):
        return "YOK (egitimde olcu yok; tum sinyaller 'olcu yok')" if x is None else f"{x:.4f}"

    return {"E001": {"keep": k1, "cut": c1, "rule": f"hizali taker payi >= {cut(c1)} (egitim alt %33 esigi) tut"},
            "E002": {"keep": k2, "cut": c2, "rule": f"rel_volume >= {cut(c2)} (egitim alt %33 esigi) tut"},
            "E004": {"keep": k4, "cut": None, "rule": "sinyal yonu BTC Supertrend yonuyle ayniysa tut"}}


BAD_BAR_SQL = ("SELECT symbol, open_time FROM klines WHERE high < low OR open > high OR open < low OR close > high "
               "OR close < low OR volume < 0 OR taker_buy_volume > volume * (1 + 1e-9)")
LOOKBACK_BARS = 50   # en uzun dogrudan pencere (rel_volume medyani)


def bad_bars(conn: sqlite3.Connection) -> Dict[str, List[int]]:
    """Gecersiz mumlar (kalite raporuyla ayni kurallar): coin -> sirali acilis zamanlari."""
    out: Dict[str, List[int]] = {}
    for sym, t in conn.execute(BAD_BAR_SQL):
        out.setdefault(sym, []).append(t)
    for v in out.values():
        v.sort()
    return out


def touches(bad: Dict[str, List[int]], sym: str, start: int, end: Optional[int]) -> bool:
    import bisect
    ts = bad.get(sym)
    if not ts:
        return False
    j = bisect.bisect_left(ts, start)
    return j < len(ts) and ts[j] <= (end if end is not None else start)


def drop_bad(recs: Sequence[dict], bad: Dict[str, List[int]]) -> tuple:
    keep, n = [], 0
    for r in recs:
        end = max(x for x in (r.get("fx_exit_ts"), r.get("st_exit_ts"), r["bar_ts"]) if x is not None)
        if touches(bad, r["symbol"], r["bar_ts"] - LOOKBACK_BARS * TF_MS, end):
            n += 1
        else:
            keep.append(r)
    return keep, n


def leak_errors(conn: sqlite3.Connection, n: int = 1500) -> List[str]:
    """Gercek veride bakis-ileri testi (BTC, ETH, SOL son n mum; BTC olculeri dahil)."""
    btc = B.load(conn, "BTC")[0]
    errs: List[str] = []
    for c in LEAK_COINS:
        rows, f, oi = B.load(conn, c)
        if len(rows) < 600:
            continue
        rows = rows[-n:]
        t0 = rows[0][0]
        errs += [f"{c}: {e}" for e in B.lookahead_check(rows, [r for r in btc if r[0] >= t0] or None,
                                                         [x for x in f if x[0] >= t0], oi,
                                                         mx=B.load_mx(conn, c, t0))]
    return errs


def run_filters(recs: Sequence[dict], leak: List[str], no_funding: int, bad_excluded: int,
                specs: Optional[Dict[str, Dict]] = None) -> Dict[str, Dict]:
    out = {}
    for eid, spec in (specs if specs is not None else rules(recs)).items():
        kw = dict(features=FEATURES[eid], bad_coins=[], leak_errors=leak, no_funding=no_funding,
                  bad_excluded=bad_excluded)
        res = E.evaluate_filter(recs, spec["keep"], scheme="fx", **kw)
        sec = E.evaluate_filter(recs, spec["keep"], scheme="st", **kw)
        res["rule"], res["cut"] = spec["rule"], spec["cut"]
        res["secondary_st"] = {s: {k: v.get(k) for k in ("n_kept", "n_all", "delta", "delta_ci", "perm_p", "pf_gain")}
                               for s, v in sec["splits"].items()}
        res["secondary_st"]["gate"] = sec["gate"]
        out[eid] = res
    return out


# ------------------------------------------------------------------ E006 davranis deneyi
def squeeze_samples(rows: Sequence[tuple], feats: Sequence[dict], min_qv: float,
                    bad_ts: Sequence[int] = ()) -> Dict[str, List[tuple]]:
    """Her 12. mum: (bar_ts, sikisma mi, |log getiri 12 mum|, BTC yonu, rv_pct). Bolume gore.
    Penceresinde (onceki 540 mum bbw yuzdeligi icin kullanilir; burada dogrudan pencere 20 + ileri 12)
    hatali mum olan ornek '_bad' altinda sayilir, analize girmez."""
    out: Dict[str, List[tuple]] = {"_bad": []}
    badmap = {"X": list(bad_ts)}
    c = [r[4] for r in rows]
    for i in range(0, len(rows) - HORIZON, HORIZON):
        f = feats[i]
        b = f.get("bbw_pct")
        qv = f.get("quote_vol_30d")
        if b is None or c[i] <= 0 or c[i + HORIZON] <= 0 or (min_qv and (qv is None or qv < min_qv)):
            continue
        if rows[i + HORIZON][0] - rows[i][0] != HORIZON * TF_MS:
            continue  # bosluk: getiri 12 mumdan uzun olur
        sp = W.split_of(rows[i][0])
        if sp == "holdout":
            continue
        if bad_ts and touches(badmap, "X", rows[i][0] - 20 * TF_MS, rows[i + HORIZON][0]):
            out["_bad"].append((rows[i][0],))
            continue
        out.setdefault(sp, []).append((rows[i][0], b <= SQUEEZE_PCT, abs(math.log(c[i + HORIZON] / c[i])),
                                       f.get("btc_st_dir"), f.get("rv_pct")))
    return out


def coin_effect(samples: Sequence[tuple]) -> Optional[tuple]:
    sq = [s[2] for s in samples if s[1]]
    al = [s[2] for s in samples]
    if len(sq) < 5 or not al:
        return None
    m_sq, m_al = sum(sq) / len(sq), sum(al) / len(al)
    if m_sq <= 0 or m_al <= 0:
        return None
    return math.log(m_sq / m_al), len(sq), len(al)


def sign_flip_p(ds: Sequence[float], reps: int = 10000, seed: int = 17) -> Optional[float]:
    """Tek yonlu (H1: ortalama > 0) isaret cevirme permutasyon testi."""
    if len(ds) < 2:
        return None
    rng = random.Random(seed)  # nosec B311 - istatistik, kasitli tekrarlanabilir; guvenlik amacli degil
    obs = sum(ds) / len(ds)
    ge = 0
    for _ in range(reps):
        if sum(d if rng.random() < 0.5 else -d for d in ds) / len(ds) >= obs - 1e-12:
            ge += 1
    return (ge + 1) / (reps + 1)


def run_e006(per_coin: Dict[str, Dict[str, List[tuple]]], leak: List[str], vol_cut: float) -> Dict:
    res: Dict = {"kind": "olay", "split": "dogrulama", "features": FEATURES["E006"],
                 "rule": f"bbw_pct <= {SQUEEZE_PCT:g}; {HORIZON} mum sonraki |log getiri|, coin ici oran", "splits": {}}
    for sp in ("egitim", "dogrulama"):
        eff = {c: coin_effect(d[sp]) for c, d in per_coin.items() if d.get(sp)}
        eff = {c: e for c, e in eff.items() if e}
        ds = [e[0] for e in eff.values()]
        res["splits"][sp] = {"coins": len(ds), "n_squeeze": sum(e[1] for e in eff.values()),
                             "n_all": sum(e[2] for e in eff.values()),
                             "mean_log_ratio": sum(ds) / len(ds) if ds else None,
                             "ratio": math.exp(sum(ds) / len(ds)) if ds else None,
                             "ci": S.block_bootstrap_ci(ds, block=1) if len(ds) > 1 else None,
                             "pos_coins": sum(1 for d in ds if d > 0), "p": sign_flip_p(ds)}
    v = res["splits"].get("dogrulama", {})
    # rejim: dogrulama orneklerinde, coin ici oranlarin rejim bazinda ortalamasi
    reg: Dict[str, List[float]] = {}
    for d in per_coin.values():
        groups: Dict[str, List[tuple]] = {}
        for s in d.get("dogrulama", []):
            if s[3] in (1, -1) and s[4] is not None:
                g = f"BTC {'yukari' if s[3] == 1 else 'asagi'} / oynaklik {'yuksek' if s[4] >= vol_cut else 'dusuk'}"
                groups.setdefault(g, []).append(s)
        for g, items in groups.items():
            e = coin_effect(items)
            if e:
                reg.setdefault(g, []).append(e[0])
    res["regimes"] = {g: {"coins": len(x), "mean_log_ratio": sum(x) / len(x)} for g, x in sorted(reg.items())}
    usable = [x for x in res["regimes"].values() if x["coins"] >= E.MIN_REGIME_N]
    pos = sum(1 for x in usable if x["mean_log_ratio"] > 0)
    n_bad = sum(len(d.get("_bad", [])) for d in per_coin.values())
    n_tot = n_bad + sum(len(x) for d in per_coin.values() for k, x in d.items() if k != "_bad")
    res["checks"] = {
        "veri": E._c(n_bad / max(1, n_tot) < E.BAD_SHARE,
                     f"hatali mum yuzunden disarida {n_bad}/{n_tot} ornek (sinir %{E.BAD_SHARE * 100:g})"),
        "sizinti": E._c(not leak, "bakis-ileri testi temiz" if not leak else f"bakis-ileri: {len(leak)} hata"),
        "rejim": E._c(pos >= 2 and pos > len(usable) - pos,
                      f">= {E.MIN_REGIME_N} coinli {len(usable)} rejim: {pos} pozitif"),
        "maliyet": E._c(None, "davranis olcumu, islem kurali degil: maliyet uygulanmaz"),
        "orneklem": E._c(v.get("n_squeeze", 0) >= E.MIN_N, f"dogrulamada sikisma ornegi {v.get('n_squeeze', 0)}"),
        "taban": E._c(None, "Holm sonrasi yazilir"),
    }
    return res


def e006_data(conn: sqlite3.Connection, coins: Sequence[str], min_qv: float, bad: Dict[str, List[int]],
              progress=lambda s: None):
    btc_rows = B.load(conn, "BTC")[0]
    btc = B.btc_maps(btc_rows) if btc_rows else None
    per: Dict[str, Dict[str, List[tuple]]] = {}
    for k, c in enumerate(coins, 1):
        rows, f, oi = B.load(conn, c)
        if len(rows) > 600:
            per[c] = squeeze_samples(rows, B.compute(rows, None, f, oi, btc=btc), min_qv, bad.get(c, ()))
        if k % 100 == 0:
            progress(f"E006 {k}/{len(coins)} coin")
    return per


# ------------------------------------------------------------------ aile + Holm
def apply_holm(results: Dict[str, Dict]) -> Dict[str, float]:
    raw = {}
    for eid, r in results.items():
        v = r["splits"].get("dogrulama") or {}
        p = v.get("perm_p") if r["kind"] == "filtre" else v.get("p")
        raw[eid] = 1.0 if p is None else p
    adj = S.holm(raw)
    for eid, r in results.items():
        r["family"], r["raw_p"], r["holm_p"] = ",".join(sorted(results)), raw[eid], adj[eid]
        v = r["splits"].get("dogrulama") or {}
        ci = v.get("delta_ci") if r["kind"] == "filtre" else v.get("ci")
        ok = bool(ci and ci[0] > 0 and adj[eid] < ALPHA[eid])
        r["checks"]["taban"] = E._c(ok, f"etki %95 {E._fmt_ci(ci)}, ham p={raw[eid]:.4f}, Holm p={adj[eid]:.4f} "
                                        f"(sinir {ALPHA[eid]})")
        r["gate"] = E.promising_failures(r) if r["kind"] == "filtre" else \
            [f"{c}: {r['checks'][c]['status']}" for c in E.CHECKS if r["checks"][c]["status"] != E.PASS]
    return adj


def decide(eid: str, r: Dict) -> tuple:
    """(durum, gerekce) - motor karari."""
    ch = r["checks"]
    if ch["veri"]["status"] == E.FAIL or ch["sizinti"]["status"] == E.FAIL:
        return "REJECTED", "veri/sizinti kontrolu kaldi: " + "; ".join(r["gate"])
    if r["kind"] == "filtre":
        return ("PROMISING", "motor kapisi gecildi") if not r["gate"] else ("FAILED", "; ".join(r["gate"]))
    others = [g for g in r["gate"] if not g.startswith("maliyet")]
    if not others:
        return "TESTING", "davranis dogrulandi (islem kurali degil); islem kurali ayri deneyle (parent E006)"
    return "FAILED", "; ".join(others)


def run(conn: sqlite3.Connection, coins: Sequence[str], min_qv: float = 20e6, progress=lambda s: None) -> Dict:
    info: dict = {}
    recs = baseline.load(conn, min_qv=min_qv, stats=info)
    progress(f"{len(recs)} sinyal (likidite >= {min_qv / 1e6:g}M$, funding'i bilinmeyen {info['no_funding']} disarida)")
    bad = bad_bars(conn)
    recs, n_bad = drop_bad(recs, bad)
    progress(f"hatali mum: {sum(len(v) for v in bad.values())} ({len(bad)} coin) -> {n_bad} sinyal disarida; "
             f"bakis-ileri testi...")
    leak = leak_errors(conn)
    results = run_filters(recs, leak, info["no_funding"], n_bad)
    vol_cut = E.vol_threshold(recs)
    results["E006"] = run_e006(e006_data(conn, coins, min_qv, bad, progress), leak, vol_cut)
    apply_holm(results)
    for eid, r in results.items():
        r["decision"] = decide(eid, r)
        r["universe"] = f"{len(coins)} coin, likidite >= {min_qv / 1e6:g}M$"
        r["label_version"] = L.LABEL_VERSION
    return results


def text(results: Dict[str, Dict], family: Sequence[str] = FAMILY, title: str = "A3 sonuclari") -> str:
    f = E._fmt
    out = [f"{title} · birincil sema her deneyde yazili (FX = sizin sema, ST = Supertrend) · karar dogrulamada", ""]
    for eid in family:
        r = results.get(eid)
        if not r:
            continue
        out.append(f"{eid} · birincil {r.get('scheme', 'fx').upper()} · {r['rule']}")
        for sp in ("egitim", "dogrulama"):
            v = r["splits"].get(sp)
            if not v:
                continue
            if r["kind"] == "filtre":
                st = r.get("secondary_st", {}).get(sp, {})
                other = r.get("secondary", "st").upper()
                out.append(f"  {sp}: tutulan {v['n_kept']}/{v['n_all']} · tutulan ort {f(v['kept'].get('mean'))}R, "
                           f"hepsi {f(v['all'].get('mean'))}R · fark {f(v['delta'])}R {E._fmt_ci(v['delta_ci'])} · "
                           f"KF artisi {f(v['pf_gain'], '+.2f')} · {other} farki {f(st.get('delta'))}R")
            else:
                out.append(f"  {sp}: {v['coins']} coin, {v['n_squeeze']} sikisma · oran x{f(v['ratio'], '.3f')} "
                           f"(log {f(v['mean_log_ratio'])} {E._fmt_ci(v['ci'])}) · pozitif coin {v['pos_coins']}")
        for c in E.CHECKS:
            out.append(f"  [{r['checks'][c]['status']}] {c}: {r['checks'][c]['detail']}")
        out.append(f"  KARAR: {r['decision'][0]} — {r['decision'][1]}")
        out.append("")
    return "\n".join(out)

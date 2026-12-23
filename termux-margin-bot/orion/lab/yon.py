"""Y1-Y2 (docs/orion/YON_PROMPT.md, on kayit ROADMAP §35): "piyasa yonunde islem" ailesi E033-E035.

Kural: sinyal yonu piyasa yonuyle ayniysa TUT, tersse ELE. Piyasa yonu uc tanimla (orion/features/market.py):
  E033 btc_slope  BTC EMA200 egimi > 0 yukari / < 0 asagi (yavas trend)
  E034 breadth    likit coinlerin Supertrend'i yukari olan payi > %50 yukari / < %50 asagi (piyasa genisligi)
  E035 btc_ret24  BTC son 24 saat getirisi > 0 yukari / < 0 asagi (hizli momentum)
E004 (BTC 2s Supertrend yonu) ayni fikrin en basit hali, FAILED; burada TEKRAR edilmez.
Esikler dogal (0 / %50), sabit; veriye bakilarak secilmedi. Birincil sema kullanicinin TP %10 / SL %7 (D2 boru
hatti, yol tekrari + funding); ikincil botun gercek ST modu. Tek Holm ailesi, alfa 0.05. 2026 okunmaz."""

from __future__ import annotations

import sqlite3
from typing import Dict, List

from ..data import universe
from ..features import market as MK
from . import a3 as A3
from . import d1
from . import d2
from . import evaluate as E
from . import labels as L
from . import paths as PT
from . import stats as S
from . import walkforward as W

FAMILY = ("E033", "E034", "E035")
RULES = {"E033": "btc_slope", "E034": "breadth", "E035": "btc_ret24"}
ALPHA = 0.05
LEAK_COINS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "ADA", "LINK", "LTC", "AVAX")


def keep_fn(eid: str):
    name = RULES[eid]
    return lambda r: MK.aligned(name, r["side"], (r.get("mk") or {}).get(name))


def leak_errors(conn: sqlite3.Connection) -> List[str]:
    """Gercek veride bakis-ileri testi (10 buyuk coin, egitim donemi; MIN_QV bu alt kumede de gecerli)."""
    rows = {s: conn.execute("SELECT open_time, high, low, close, quote_volume FROM klines WHERE symbol=? AND tf=? "
                            "AND open_time < ? ORDER BY open_time", (s, "2h", W.TRAIN[1])).fetchall() for s in LEAK_COINS}
    rows = {s: r for s, r in rows.items() if r}
    old = MK.MIN_COINS
    MK.MIN_COINS = 1
    try:
        return MK.lookahead_check(rows)
    finally:
        MK.MIN_COINS = old


def collect(conn: sqlite3.Connection, min_qv: float = 20e6, progress=lambda s: None) -> Dict:
    col = d2.collect(conn, min_qv, progress)
    progress("piyasa genisligi (tum kripto coinler, 2026 oncesi)...")
    b, btc = MK.load(conn, universe.coins(conn), until=W.VALID[1], progress=progress)
    for r in col["recs"]:
        r["mk"] = MK.measure(r, b, btc)
    return col


def describe_training(recs) -> Dict:
    """YALNIZ egitim: olcu kapsami, hizali pay, hizali / ters ortalama R; ayni mumda iki yonlu sinyal tablosu."""
    tr = [r for r in recs if W.split_of(r["bar_ts"]) == "egitim"]
    out: Dict = {"n": len(tr), "measures": {}}
    for eid, name in RULES.items():
        k = keep_fn(eid)
        al = [r for r in tr if k(r) is True]
        ag = [r for r in tr if k(r) is False]
        out["measures"][name] = {
            "cover": (len(al) + len(ag)) / len(tr) if tr else 0.0, "aligned_share": len(al) / max(1, len(al) + len(ag)),
            "fx_aligned": S.summary([r["fx_r"] for r in al]).get("mean"), "fx_against": S.summary([r["fx_r"] for r in ag]).get("mean"),
            "st_aligned": S.summary([r["st_r"] for r in al if not r["blocked"]]).get("mean"),
            "st_against": S.summary([r["st_r"] for r in ag if not r["blocked"]]).get("mean")}
    by_bar: Dict[int, List[dict]] = {}
    for r in tr:
        by_bar.setdefault(r["bar_ts"], []).append(r)
    mixed = [r for rs in by_bar.values() if len({x["side"] for x in rs}) == 2 for r in rs]
    single = [r for rs in by_bar.values() if len({x["side"] for x in rs}) == 1 for r in rs]
    out["two_way"] = {"mixed_n": len(mixed), "mixed_fx": S.summary([r["fx_r"] for r in mixed]).get("mean"),
                      "single_n": len(single), "single_fx": S.summary([r["fx_r"] for r in single]).get("mean")}
    return out


def run(conn: sqlite3.Connection, min_qv: float = 20e6, reps: int = 300, progress=lambda s: None) -> Dict:
    col = collect(conn, min_qv, progress)
    recs, cnt, base = col["recs"], col["counts"], col["base"]
    leak = A3.leak_errors(conn) + d1.leak_errors(conn) + leak_errors(conn)
    results: Dict[str, Dict] = {}
    for eid in FAMILY:
        keep, name = keep_fn(eid), RULES[eid]
        kw = dict(features=[name, "rv_pct", "btc_st_dir"], bad_coins=[], leak_errors=leak,
                  no_funding=cnt["no_funding"], bad_excluded=cnt["bad"])
        res = E.evaluate_filter(recs, keep, scheme="fx", **kw)
        sec = E.evaluate_filter([r for r in recs if not r["blocked"]], keep, scheme="st", **kw)
        res["rule"] = f"{name} yonu ile sinyal yonu ayniysa tut (esik {MK.CUTS[name]:g})"
        res["cut"] = MK.CUTS[name]
        res["scheme_note"] = f"kullanici semasi TP %{d2.TP_ROI:g} / SL %{base.sl_roi_pct:g} ROI, l4 yol tekrari, funding dahil"
        res["secondary_st_real"] = {s: {k: v.get(k) for k in ("n_kept", "n_all", "delta", "delta_ci", "perm_p", "pf_gain")}
                                    for s, v in sec["splits"].items()}
        res["slip2"] = d2.slip_stress(recs, keep)
        progress(f"{eid}: portfoy Monte Carlo ({reps})...")
        res["portfolio"] = d2.portfolio(conn, recs, keep, base, reps, progress)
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
        s2 = r["slip2"]
        if not (s2["delta"] is not None and s2["delta"] > 0 and s2["kept_mean"] is not None and s2["kept_mean"] > 0):
            extra.append(f"kayma x2: fark {E._fmt(s2['delta'])}R, tutulan ort {E._fmt(s2['kept_mean'])}R")
        pf = r["portfolio"]
        if pf["taban"]["mc"] and pf["tutulan"]["mc"] and pf["tutulan"]["mc"]["p_halt"] > pf["taban"]["mc"]["p_halt"]:
            extra.append(f"portfoy: alt sinira inme %{100 * pf['tutulan']['mc']['p_halt']:.0f} > taban "
                         f"%{100 * pf['taban']['mc']['p_halt']:.0f}")
        r["extra_fails"] = extra
        ch = r["checks"]
        if ch["veri"]["status"] == E.FAIL or ch["sizinti"]["status"] == E.FAIL:
            r["decision"] = ("REJECTED", "veri/sizinti kontrolu kaldi: " + "; ".join(r["gate"]))
        elif r["gate"] or extra:
            r["decision"] = ("FAILED", "; ".join(r["gate"] + extra))
        else:
            r["decision"] = ("PROMISING", "motor kapisi gecildi (yalniz golge adayligi; 2026 kullanici onayiyla)")
        r["universe"] = f"likidite >= {min_qv / 1e6:g}M$"
        r["label_version"] = f"{L.LABEL_VERSION}+{PT.PATH_VERSION}+{MK.MARKET_VERSION}"
    return {"results": results, "counts": cnt, "n": len(recs), "training": describe_training(recs)}


def _f(x, spec="+.3f") -> str:
    return "—" if x is None else format(x, spec)


def training_text(d: Dict) -> str:
    L_ = [f"Y1 piyasa yonu · YALNIZ egitim (2021-01..2024-06) · {d['n']} sinyal · birincil sema TP %10 / SL %7",
          "olcu        kapsam  hizali pay  TP10 hizali / ters      ST(gercek mod) hizali / ters"]
    for name, m in d["measures"].items():
        L_.append(f"{name:<11} %{100 * m['cover']:5.1f}   %{100 * m['aligned_share']:5.1f}    "
                  f"{_f(m['fx_aligned'])} / {_f(m['fx_against'])}R      {_f(m['st_aligned'])} / {_f(m['st_against'])}R")
    t = d["two_way"]
    L_.append(f"ayni mumda iki yonlu sinyal: {t['mixed_n']} sinyal ort {_f(t['mixed_fx'])}R · tek yonlu: {t['single_n']} "
              f"sinyal ort {_f(t['single_fx'])}R")
    return "\n".join(L_)


def text(out: Dict) -> str:
    return d2.text({**out, "results": out["results"]}).replace(
        "D2 destek/direnc giris filtreleri E025-E027", "Y2 piyasa yonu filtreleri E033-E035") + "\n" + \
        training_text(out["training"])


PRE = {
    "E033": ("Piyasa yonu: BTC EMA200 egimi (yavas trend)", "btc_slope"),
    "E034": ("Piyasa yonu: piyasa genisligi (likit coinlerin Supertrend cogunlugu)", "breadth"),
    "E035": ("Piyasa yonu: BTC son 24 saat getirisi (hizli momentum)", "btc_ret24"),
}


def preregister(reg) -> List[str]:
    out = []
    for eid in FAMILY:
        title, name = PRE[eid]
        reg.create(eid, parent="E004", title=title,
                   hypothesis=f"Sinyal yonu {name} ile olculen piyasa yonune tersse elenir, ayniysa tutulur; tutulanlarin "
                              "ortalama R'si artar ve kullanici semasinda tutulanlar karli olur",
                   null="Piyasa yonune hizali ve ters sinyallerin ortalama R'si farksiz",
                   metric="tutulan - hepsi ortalama R farki (TP yuzde on / SL yuzde yedi ROI yol tekrari, funding dahil), "
                          "blok bootstrap yuzde doksan bes + permutasyon; Holm ailesi E033-E035",
                   baseline="ayni kumenin tamami (likit sinyaller, kullanici semasi); ikincil botun gercek ST modu",
                   data="sinyal hafizasi l3 + yol l4 + piyasa olculeri m1, likidite >= 20M$; dogrulama E004 ve baska "
                        "olculerle GORULMUS (coklu deneme riski); FX semasi icin 2026 temiz",
                   split="esikler dogal ve sabit (sifir / yuzde elli); egitim yalniz betimleme; karar dogrulama "
                         "2024-07..2025-12; gecerse 2026 dokunulmaz test kullanici onayiyla bir kez",
                   success="A2 alti kontrol + Holm p < 0.05 + KF artisi >= 0.10 + kayma x2 tutulan ort > 0 + portfoy "
                           "alt sinira inme tabandan kotu degil; 2026: TUT n >= 100, fark > 0 ve alt sinir > 0, TUT ort > 0",
                   holdout_required="evet")
        out.append(eid)
    return out

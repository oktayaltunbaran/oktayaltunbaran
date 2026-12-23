"""E036 (on kayit ROADMAP §37): 2026'da sema karsilastirmasi, kullanicinin onayiyla TEK bakis.

Kullanici semasi (TP %10 / SL %7 ROI, sabit marjin) ile botun gercek Supertrend modu (stop <= MAX_SL_PCT,
Supertrend cikisi), ayni sinyal hafizasi, ayni portfoy kurallari (telefon ayarlari: 9 pozisyon, 3000$ baslangic,
2000$ alt sinir, gunluk 200$, 6 seri). Pencere 2026-01-01 .. 2026-12-01 (funding Kasim sonuna kadar biliniyor).

DURUSTLUK NOTU: Botun ST modunun 2026 islem basi sonucu E031'de (hepsi +0,065R) GORULDU; temiz olan TP %10 tarafi
ve portfoy karsilastirmasidir. Karar ne olursa olsun bot ayari degismez; sema secimi kullanicinindir."""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Dict

from . import d2
from . import evaluate as E
from . import portfolio as P
from . import stats as S
from . import walkforward as W


def _ms(y, m, d=1):
    return int(dt.datetime(y, m, d, tzinfo=dt.timezone.utc).timestamp() * 1000)


EID = "E036"
WINDOW = (W.HOLDOUT_START, _ms(2026, 12, 1))
MIN_COVERAGE = 0.95
MIN_N = 100
REPS = 300

PRE = {
    "title": "2026 sema karsilastirmasi: kullanici semasi TP yuzde on / SL yuzde yedi ile botun gercek Supertrend modu",
    "hypothesis": "Ayni sinyallerde ve ayni portfoy kurallariyla botun gercek Supertrend modu 2026'da kullanici semasindan "
                  "daha iyi sonuc verir (portfoy bitis bakiyesi, Monte Carlo medyani, alt sinira inme olasiligi) ve "
                  "islem basi ortalama R'si pozitif kalir",
    "null": "Iki sema 2026'da farksiz ya da kullanici semasi daha iyi",
    "metric": "portfoy gercek sira bitis bakiyesi ve Monte Carlo (otuz gunluk blok, uc yuz tekrar) medyan bitis + alt "
              "sinira inme olasiligi; islem basi ortalama R (blok bootstrap yuzde doksan bes), komisyon x2",
    "baseline": "kullanici semasi TP yuzde on / SL yuzde yedi ROI, telefon ayarlari (dokuz pozisyon, uc bin baslangic, "
                "iki bin alt sinir)",
    "data": "sinyal hafizasi l3 + yol l4, likidite >= 20M$, funding dahil; pencere 2026-01-01..2026-12-01. ST tarafinin "
            "2026 islem basi sonucu E031'de GORULDU; TP yuzde on tarafi 2026'da hic gorulmedi",
    "split": "yalniz 2026 dokunulmaz test, kullanici onayiyla bir kez; once sonucsuz kapsam kontrolu (yuzde doksan bes)",
    "success": "ST gercek sira bitis > kullanici semasi bitis VE ST MC medyani > kullanici semasi MC medyani VE ST alt "
               "sinira inme olasiligi <= kullanicininki VE ST islem basi ort > 0 VE komisyon x2 ST ort > 0, her iki "
               "tarafta n >= 100. Gecerse bile bot ayari degismez; karar kullanicinin",
    "holdout_required": "evet",
}


def preregister(reg) -> None:
    reg.create(EID, parent="E016", **PRE)
    reg.set_status(EID, "TESTING", "E036 motoru (on kayit)", actor="motor")


def collect(conn: sqlite3.Connection, min_qv: float = 20e6, progress=lambda s: None) -> Dict:
    return d2.collect(conn, min_qv, progress, lo=WINDOW[0], hi=WINDOW[1], need_st=False)


def coverage(col: Dict) -> Dict:
    """SONUCSUZ kapsam: penceredeki likit sinyallerin kaci yol + funding ile hesaplanabiliyor (getiri okunmaz)."""
    c = col["counts"]
    ok = len(col["recs"])
    share = ok / c["seen"] if c["seen"] else 0.0
    return {"seen": c["seen"], "usable": ok, "share": share, "counts": c,
            "ok": c["seen"] > 0 and share >= MIN_COVERAGE and not c["label_mismatch"]}


def _side(conn, sigs, pol, base, reps, progress):
    paths = P.Paths(conn, chunk=60)
    real = P.stats_of(P.simulate(sigs, pol, paths, base=base), pol)
    mc = P.monte_carlo(sigs, pol, WINDOW[0], WINDOW[1], reps, paths=paths, base=base) if reps else None
    progress(f"  {pol.scheme}: {len(sigs)} sinyal, gercek sira bitis {real['end']:.0f}$")
    return {"signals": len(sigs), "real": real, "mc": mc}


def _per_trade(xs, fees):
    k = S.summary(xs)
    k["ci"] = S.block_bootstrap_ci(xs, block=max(1, int(len(xs) ** 0.5))) if len(xs) > 1 else None
    k["fee2_mean"] = (sum(x - (E.FEE_MULT - 1) * f for x, f in zip(xs, fees)) / len(xs)) if xs else None
    return k


def run(conn: sqlite3.Connection, col: Dict, reps: int = REPS, progress=lambda s: None) -> Dict:
    """Yalniz kayitta dokunulmaz testi acilmis E036 icin."""
    recs, base = col["recs"], col["base"]
    fx_sigs = [r["sig"] for r in recs]
    st_recs = [r for r in recs if not r["blocked"]]
    st_sigs = P.load(conn, "st", 20e6, holdout_open=True, since=WINDOW[0], until=WINDOW[1])
    keyset = {(r["symbol"], r["bar_ts"]) for r in st_recs}
    st_sigs = [s for s in st_sigs if (s.symbol, s.bar_ts) in keyset]   # ayni kalite/funding suzgeci
    out = {"window": list(WINDOW), "coverage": coverage(col),
           "fx": _side(conn, fx_sigs, P.Policy(scheme="fx"), base, reps, progress),
           "st": _side(conn, st_sigs, P.Policy(scheme="st"), None, reps, progress),
           "trade_fx": _per_trade([r["fx_r"] for r in recs], [r["fx_fee"] for r in recs]),
           "trade_st": _per_trade([r["st_r"] for r in st_recs], [r["st_fee"] for r in st_recs])}
    fx, st = out["fx"], out["st"]
    fails = []
    if st["real"]["end"] <= fx["real"]["end"]:
        fails.append("ST gercek sira bitisi kullanici semasindan iyi degil")
    if not (st["mc"] and fx["mc"] and st["mc"]["end_p50"] > fx["mc"]["end_p50"]):
        fails.append("ST MC medyani kullanici semasindan iyi degil")
    if not (st["mc"] and fx["mc"] and st["mc"]["p_halt"] <= fx["mc"]["p_halt"]):
        fails.append("ST alt sinira inme olasiligi daha yuksek")
    ts = out["trade_st"]
    if ts.get("mean") is None or ts["mean"] <= 0:
        fails.append("ST islem basi ort <= 0")
    if ts.get("fee2_mean") is None or ts["fee2_mean"] <= 0:
        fails.append("komisyon x2 ST ort <= 0")
    if min(len(st_recs), len(recs)) < MIN_N:
        fails.append(f"n < {MIN_N}")
    out["fails"] = fails
    out["decision"] = "st_daha_iyi" if not fails else "dustu"
    return out


def record(reg, out: Dict) -> str:
    cov, ts = out["coverage"], out["trade_st"]
    checks = {
        "veri": E._c(cov["ok"], f"kapsam %{100 * cov['share']:.1f} ({cov['usable']}/{cov['seen']}), etiket kapisi "
                                f"{cov['counts']['label_mismatch']} uyusmazlik"),
        "sizinti": E._c(True, "kural ve esik yok (sema karsilastirmasi); 2026 tek bakis, kullanici onayiyla"),
        "rejim": E._c(None, "tek pencere; rejim kirilimi on kayitta yok"),
        "maliyet": E._c(ts.get("fee2_mean") is not None and ts["fee2_mean"] > 0, "komisyon x2 ST islem basi ort > 0"),
        "orneklem": E._c(min(out["fx"]["signals"], out["st"]["signals"]) >= MIN_N,
                         f"kullanici semasi {out['fx']['signals']}, ST {out['st']['signals']} sinyal (sinir {MIN_N})"),
        "taban": E._c(not out["fails"], "on kayitli bes kosul" if not out["fails"] else "; ".join(out["fails"])),
    }
    reg.add_result(EID, {"kind": "sema", "split": "holdout", **out, "checks": checks})
    if out["decision"] == "st_daha_iyi":
        return f"{EID}: on kayitli kosullar tuttu; durum TESTING kalir, sema karari kullanicinin (bot ayari degismedi)"
    reg.set_status(EID, "FAILED", "2026 sema karsilastirmasi: " + "; ".join(out["fails"]), actor="motor")
    return f"{EID}: FAILED · {'; '.join(out['fails'])}"


def _f(x, spec="+.3f"):
    return "—" if x is None else format(x, spec)


def text(out: Dict) -> str:
    L_ = [f"E036 · 2026 sema karsilastirmasi (2026-01-01..2026-12-01, tek bakis) · kapsam "
          f"%{100 * out['coverage']['share']:.1f}"]
    for nm, lab, tk in (("fx", "Sizin sema TP %10 / SL %7", "trade_fx"), ("st", "Botun gercek ST modu", "trade_st")):
        s, m, t = out[nm], out[nm]["mc"] or {}, out[tk]
        L_.append(f"{lab}: {s['signals']} sinyal · islem {s['real']['n']} · gercek sira bitis {s['real']['end']:.0f}$ "
                  f"(en buyuk dusus {s['real']['max_dd']:.0f}$, KF {_f(s['real']['pf'], '.2f')}) · MC medyan "
                  f"{_f(m.get('end_p50'), '.0f')}$ [%5 {_f(m.get('end_p05'), '.0f')}, %95 {_f(m.get('end_p95'), '.0f')}] · "
                  f"alt sinira inme %{_f(100 * m['p_halt'] if m else None, '.0f')}")
        L_.append(f"   islem basi ort {_f(t.get('mean'))}R %95 {E._fmt_ci(t.get('ci'))} · kazanma %{_f(t.get('win_pct'), '.1f')} "
                  f"· komisyon x2 {_f(t.get('fee2_mean'))}R")
    L_.append(f"KARAR: {out['decision']} · {'; '.join(out['fails']) or 'bes kosul tuttu'}")
    return "\n".join(L_)

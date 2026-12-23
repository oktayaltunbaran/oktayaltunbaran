"""K2 sigorta kurallari E037-E039 (on kayit ROADMAP §41): ayni yon / net yon / mum basina giris sinirlari.

Kural adaylari, botun gercek ST modunda telefon ayarlariyla (taban), 2021-01..2025-12 sinyallerinde, ESLI gun-blok
Monte Carlo ile karsilastirilir: her tekrarda AYNI yeniden orneklenmis sinyal dizisi taban ve uc kurala verilir.

DURUSTLUK NOTU: bu donem GORULMUS (K1/K2 olcumleri dahil; K2'de yigilmali gunlerin kuyrugu goruldu). Sonuc kural
icin KANIT degil on degerlendirmedir: gecerse durum TESTING kalir ve teyit yalniz ileriye donuk olur; bot ayari
degismez, karar kullanicinin. Kalirsa FAILED. Bu kurallar ortalama kari artirmak icin degil kuyruk riskini
azaltmak icindir."""

from __future__ import annotations

import datetime as dt
import random
import sqlite3
from typing import Dict, List

from . import evaluate as E
from . import portfolio as P
from . import walkforward as W

FAMILY = ("E037", "E038", "E039")
RULES = {"E037": {"max_same_side": 5}, "E038": {"max_net": 5}, "E039": {"max_new_per_bar": 3}}
REPS, BLOCK, SEED = 300, 30, 13
END_TOL = 0.10          # medyan esli bitis farki >= -%10 ve gercek sira bitis >= %90 taban
MIN_TRADES = 100
LO, HI = W.TRAIN[0], W.VALID[1]

_COMMON = {
    "metric": "esli gun-blok Monte Carlo (otuz gunluk blok, uc yuz tekrar, tohum on uc): en kotu gun ve en kotu ay "
              "(kapanis gunu/ayi K/Z toplami), en buyuk dusus, alt sinira inme olasiligi, bitis bakiyesi; ayrica gercek sira",
    "baseline": "botun gercek Supertrend modu, telefon ayarlari (dokuz pozisyon, uc bin baslangic, iki bin alt sinir, "
                "gunluk iki yuz, alti seri), kural yok",
    "data": "sinyal hafizasi ST, likidite >= 20M$, funding dahil, 2021-01..2025-12. GORULMUS donem (K1 ve K2 olcumleri, "
            "yigilmali gunlerin kuyrugu dahil); 2026 kullanilmaz (ST icin E031/E036'da harcandi)",
    "split": "egitim + dogrulama birlikte (gorulmus); temiz test yok, teyit yalniz ileriye donuk",
    "success": "HEPSI: (1) gercek sira en kotu gun tabandan iyi VE esli MC medyan en kotu gun farki > 0; (2) ayni kosul en "
               "kotu ay icin; (3) MC alt sinira inme olasiligi <= taban; (4) gercek sira en buyuk dusus <= taban VE esli MC "
               "medyan dusus farki <= 0; (5) esli MC medyan bitis farki >= -yuzde on VE gercek sira bitis >= tabanin yuzde "
               "doksani; islem >= yuz. Gecerse TESTING kalir (gorulmus veri), ileriye donuk teyit + kullanici karari; "
               "kalirsa FAILED. Uc aday ayri ayri; birden fazlasi gecerse secim kullanicinin",
    "holdout_required": "hayir (ST icin dokunulmaz test harcandi; teyit ileriye donuk)",
}
PRE = {
    "E037": {**_COMMON, "title": "K2 sigorta: ayni yonde en cok bes acik pozisyon",
             "hypothesis": "Ayni yonde acik pozisyonu bes ile sinirlamak (ADX sirasinda kurali bozan sinyal atlanir) en "
                           "kotu gun/ay ve dususu kisaltir, bitis bakiyesini anlamli dusurmez",
             "null": "Kural kuyrugu kisaltmaz ya da bitisi yuzde ondan fazla dusurur"},
    "E038": {**_COMMON, "title": "K2 sigorta: net yon (long eksi short) en cok bes",
             "hypothesis": "Ayni yondeki pozisyon sayisinin karsi yondekini en cok bes asmasina izin vermek en kotu gun/ay "
                           "ve dususu kisaltir, bitis bakiyesini anlamli dusurmez",
             "null": "Kural kuyrugu kisaltmaz ya da bitisi yuzde ondan fazla dusurur"},
    "E039": {**_COMMON, "title": "K2 sigorta: ayni mumda en cok uc yeni giris",
             "hypothesis": "Ayni iki saatlik mumda en cok uc yeni giris (ADX sirasiyla) en kotu gun/ay ve dususu kisaltir, "
                           "bitis bakiyesini anlamli dusurmez",
             "null": "Kural kuyrugu kisaltmaz ya da bitisi yuzde ondan fazla dusurur"},
}


def preregister(reg) -> List[str]:
    for eid in FAMILY:
        reg.create(eid, parent="E016", **PRE[eid])
        reg.set_status(eid, "TESTING", "K2 sigorta kurali (on kayit)", actor="motor")
    return list(FAMILY)


def policy(eid=None) -> P.Policy:
    return P.Policy(scheme="st", min_equity=2000.0, **(RULES[eid] if eid else {}))


def _month(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts / 1000, dt.timezone.utc).strftime("%Y-%m")


def metrics(res: P.Result) -> Dict:
    days: Dict[int, float] = {}
    months: Dict[str, float] = {}
    for t in res.trades:
        if t["exit_ts"] is None:
            continue
        days[P._day(t["exit_ts"])] = days.get(P._day(t["exit_ts"]), 0.0) + t["pnl"]
        months[_month(t["exit_ts"])] = months.get(_month(t["exit_ts"]), 0.0) + t["pnl"]
    return {"end": res.equity, "max_dd": res.max_dd, "halt": res.halted_at is not None, "n": len(res.trades),
            "worst_day": min(days.values(), default=0.0), "worst_month": min(months.values(), default=0.0),
            "skipped_rule": res.skipped_rule}


def _med(xs):
    xs = sorted(xs)
    n = len(xs)
    return None if not n else (xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2)


def judge(real_b: Dict, real_r: Dict, mc_b: List[Dict], mc_r: List[Dict]) -> Dict:
    """On kayitli bes kosul (+ orneklem). mc_*: ayni tekrar sirasiyla esli olculer."""
    pair = lambda k: [r[k] - b[k] for b, r in zip(mc_b, mc_r)]  # noqa: E731
    rel_end = [(r["end"] - b["end"]) / b["end"] for b, r in zip(mc_b, mc_r)]
    d = {"d_worst_day": _med(pair("worst_day")), "d_worst_month": _med(pair("worst_month")),
         "d_max_dd": _med(pair("max_dd")), "d_end_rel": _med(rel_end),
         "p_halt_base": sum(b["halt"] for b in mc_b) / len(mc_b), "p_halt_rule": sum(r["halt"] for r in mc_r) / len(mc_r)}
    fails = []
    if not (real_r["worst_day"] > real_b["worst_day"] and d["d_worst_day"] > 0):
        fails.append("en kotu gun iyilesmedi")
    if not (real_r["worst_month"] > real_b["worst_month"] and d["d_worst_month"] > 0):
        fails.append("en kotu ay iyilesmedi")
    if d["p_halt_rule"] > d["p_halt_base"]:
        fails.append("alt sinira inme olasiligi artti")
    if not (real_r["max_dd"] <= real_b["max_dd"] and d["d_max_dd"] <= 0):
        fails.append("en buyuk dusus kotulesti")
    if not (d["d_end_rel"] >= -END_TOL and real_r["end"] >= (1 - END_TOL) * real_b["end"]):
        fails.append("bitis bakiyesi yuzde ondan fazla dustu")
    if real_r["n"] < MIN_TRADES:
        fails.append(f"islem < {MIN_TRADES}")
    return {**d, "fails": fails, "decision": "gecti" if not fails else "dustu"}


def run(conn: sqlite3.Connection, reps: int = REPS, progress=lambda s: None) -> Dict:
    sigs = P.load(conn, "st", 20e6, holdout_open=False, since=LO, until=HI)
    paths = P.Paths(conn, chunk=60)
    names = [None, *FAMILY]
    real = {n: metrics(P.simulate(sigs, policy(n), paths)) for n in names}
    rng = random.Random(SEED)  # nosec B311 - istatistiksel yeniden ornekleme, guvenlik degil
    mc: Dict = {n: [] for n in names}
    for k in range(reps):
        rs = P.day_block_resample(sigs, LO, HI, BLOCK, rng)
        for n in names:
            mc[n].append(metrics(P.simulate(rs, policy(n), paths)))
        if (k + 1) % 25 == 0:
            progress(f"  esli monte carlo {k + 1}/{reps}")
    out = {"signals": len(sigs), "reps": reps, "real": {str(n): real[n] for n in names}, "rules": {}}
    for eid in FAMILY:
        j = judge(real[None], real[eid], mc[None], mc[eid])
        j["mc_rule"] = _summ(mc[eid])
        out["rules"][eid] = j
    out["mc_base"] = _summ(mc[None])
    return out


def _summ(ms: List[Dict]) -> Dict:
    def q(k, p):
        xs = sorted(m[k] for m in ms)
        return xs[min(len(xs) - 1, int(p * len(xs)))]
    return {"end_p50": q("end", 0.5), "end_p05": q("end", 0.05), "dd_p50": q("max_dd", 0.5), "dd_p95": q("max_dd", 0.95),
            "worst_day_p50": q("worst_day", 0.5), "worst_day_p05": q("worst_day", 0.05),
            "worst_month_p50": q("worst_month", 0.5), "worst_month_p05": q("worst_month", 0.05),
            "p_halt": sum(m["halt"] for m in ms) / len(ms)}


def record(reg, out: Dict) -> List[str]:
    msgs = []
    for eid in FAMILY:
        j, r = out["rules"][eid], out["real"][eid]
        checks = {
            "veri": E._c(out["signals"] > 0, f"{out['signals']} ST sinyali, 2021-01..2025-12, gorulmus donem"),
            "sizinti": E._c(True, "kural yalniz giris anindaki acik pozisyonlari ve ayni mumun adaylarini kullanir"),
            "rejim": E._c(None, "rejim kirilimi on kayitta yok"),
            "maliyet": E._c(None, "komisyon ve funding taban ile ayni; kural maliyet degistirmez"),
            "orneklem": E._c(r["n"] >= MIN_TRADES, f"{r['n']} islem (sinir {MIN_TRADES}), {out['reps']} esli tekrar"),
            "taban": E._c(not j["fails"], "on kayitli bes kosul" if not j["fails"] else "; ".join(j["fails"])),
        }
        reg.add_result(eid, {"kind": "sigorta", "split": "gorulmus_2021_2025", "real_base": out["real"]["None"],
                             "real_rule": r, "mc_base": out["mc_base"], **j, "checks": checks})
        if j["fails"]:
            reg.set_status(eid, "FAILED", "K2 sigorta: " + "; ".join(j["fails"]), actor="motor")
            msgs.append(f"{eid}: FAILED · {'; '.join(j['fails'])}")
        else:
            msgs.append(f"{eid}: kosullar tuttu; TESTING kalir (gorulmus veri, ileriye donuk teyit + kullanici karari)")
    return msgs


def text(out: Dict) -> str:
    b, mb = out["real"]["None"], out["mc_base"]
    L = [f"K2 sigorta kurallari · ST modu, telefon ayarlari, 2021-01..2025-12 (GORULMUS) · {out['signals']} sinyal · "
         f"{out['reps']} esli MC tekrari",
         f"Taban: gercek sira bitis {b['end']:.0f}$ · dusus {b['max_dd']:.0f}$ · en kotu gun {b['worst_day']:+.0f}$ · "
         f"en kotu ay {b['worst_month']:+.0f}$ · {b['n']} islem | MC medyan bitis {mb['end_p50']:.0f}$ · dusus %95 "
         f"{mb['dd_p95']:.0f}$ · en kotu gun medyan {mb['worst_day_p50']:+.0f}$ · en kotu ay medyan {mb['worst_month_p50']:+.0f}$ "
         f"· alt sinir %{100 * mb['p_halt']:.0f}"]
    for eid in FAMILY:
        r, j, m = out["real"][eid], out["rules"][eid], out["rules"][eid]["mc_rule"]
        L.append(f"{eid} {PRE[eid]['title']}: {'GECTI' if j['decision'] == 'gecti' else 'DUSTU'}")
        L.append(f"  gercek sira: bitis {r['end']:.0f}$ · dusus {r['max_dd']:.0f}$ · en kotu gun {r['worst_day']:+.0f}$ · "
                 f"en kotu ay {r['worst_month']:+.0f}$ · {r['n']} islem · kuralla atlanan {r['skipped_rule']}")
        L.append(f"  esli MC medyan fark: en kotu gun {j['d_worst_day']:+.1f}$ · en kotu ay {j['d_worst_month']:+.1f}$ · "
                 f"dusus {j['d_max_dd']:+.1f}$ · bitis {100 * j['d_end_rel']:+.1f}% · alt sinir %{100 * j['p_halt_rule']:.0f} "
                 f"(taban %{100 * j['p_halt_base']:.0f}) · MC medyan bitis {m['end_p50']:.0f}$")
        if j["fails"]:
            L.append("  kalan kosul: " + "; ".join(j["fails"]))
    L.append("Gecse bile: gorulmus veri, kanit degil; bot ayari degismez, karar kullanicinin.")
    return "\n".join(L)

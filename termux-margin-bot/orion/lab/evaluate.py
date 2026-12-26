"""A2: oz degerlendirme kapisi. Bir filtre deneyinin ("su kosuldaki sinyaller daha iyi") sonucu
kayda yazilmadan once 6 maddelik kontrol listesi MOTOR tarafindan hesaplanir; insan ya da ajan
"gecti" yazamaz, yalnizca bu modulun urettigi sonucu kayda ekler.

Kontroller (her biri gecti / kaldi / yok + detay):
* veri     : (1) tutulan sinyallerin `bad_coins` listesindeki coinlerden gelen payi < %1 ve
             (2) hatali mum yuzunden onceden disarida birakilan sinyallerin (`bad_excluded`) payi < %1.
             A3 mum duzeyinde calisir: hatali mum yalnizca onu kullanan sinyalleri dusurur.
             funding'i bilinmeyen (disarida birakilan) sinyal sayisi raporlanir.
* sizinti  : kullanilan olculer bilinen Faz 3 olculeri; gercek veride lookahead_check temiz;
             dokunulmaz test (2026) verisi ornekte yok.
* rejim    : BTC yonu (Supertrend) x oynaklik = 4 rejim. Oynaklik esigi = EGITIM bolumundeki
             sinyallerin rv_pct medyani (sinyaller zaten oynak donemlerde olustugu icin sabit 0.5
             rejimleri bos birakir; esik yalnizca egitimden, dogrulamaya sizinti yok). n >= 30 olan rejimlerde
             fark en az 2 rejimde pozitif VE pozitifler negatiflerden fazla.
* maliyet  : komisyon 2 katina ciksa da (dogrulama) fark > 0 ve tutulan sinyallerin ort. R'si > 0.
* orneklem : dogrulamada tutulan sinyal n >= 100.
* taban    : dogrulamada fark (ort. tutulan - ort. hepsi) blok bootstrap %95 alt siniri > 0 ve
             permutasyon p < 0.05 (ayni boyutta rastgele secimden iyi mi). Coklu deney ailesinde
             Holm duzeltmesi A3'te uygulanir (`holm_p` alani).

PROMISING kapisi = 6 kontrolun hepsi "gecti" + KF artisi >= 0.10 (ROADMAP onceden yazili kriter).
Sonuclar gorulerek tasarlanan deneylerde (create alani holdout_required="evet") ayrica dokunulmaz
test (2026) sonucu gerekir: `holdout_check` (fark > 0, tutulan ort > 0, n >= 100).
SHADOW_TESTING / PAPER_TRADING kapisi: onceki asamanin "golge" / "paper" sonucu n >= 30, >= 28 gun.
"""

from __future__ import annotations

from typing import Callable, Dict, Iterable, List, Optional, Sequence

from . import stats as S
from . import walkforward as W

CHECKS = ("veri", "sizinti", "rejim", "maliyet", "orneklem", "taban")
PASS, FAIL, NA = "gecti", "kaldi", "yok"
MIN_N = 100
MIN_REGIME_N = 30
FEE_MULT = 2.0
PF_GAIN = 0.10
BAD_SHARE = 0.01
P_MAX = 0.05
LIVE_MIN_N = 30
LIVE_MIN_DAYS = 28


class GateError(ValueError):
    pass


def validate_checks(checks) -> None:
    """Kontrol listesi eksiksiz mi (deger dogrulugu degil; o motorun isi)."""
    from .registry import RegistryError
    if not isinstance(checks, dict):
        raise RegistryError("kontrol listesi (checks) zorunlu: " + ", ".join(CHECKS))
    miss = [c for c in CHECKS if c not in checks]
    if miss:
        raise RegistryError("kontrol listesi eksik: " + ", ".join(miss))
    for c in CHECKS:
        v = checks[c]
        if not isinstance(v, dict) or v.get("status") not in (PASS, FAIL, NA) or not str(v.get("detail", "")).strip():
            raise RegistryError(f"kontrol '{c}' gecersiz (status gecti|kaldi|yok + detail gerekli)")


def _c(ok: Optional[bool], detail: str) -> Dict[str, str]:
    return {"status": NA if ok is None else (PASS if ok else FAIL), "detail": detail}


def _mean(xs: Sequence[float]) -> Optional[float]:
    return sum(xs) / len(xs) if xs else None


def _delta(items: Sequence[tuple]) -> Optional[float]:
    kept = [x for x, k in items if k]
    if not kept or len(kept) == len(items):
        return None
    return sum(kept) / len(kept) - sum(x for x, _ in items) / len(items)


def _block(n: int) -> int:
    return max(5, int(round(n ** (1 / 3))))


def regime_of(rec: dict, vol_cut: float = 50.0) -> Optional[str]:
    f = rec["features"]
    d, v = f.get("btc_st_dir"), f.get("rv_pct")
    if d not in (1, -1) or v is None:
        return None
    return f"BTC {'yukari' if d == 1 else 'asagi'} / oynaklik {'yuksek' if v >= vol_cut else 'dusuk'}"


def vol_threshold(recs: Sequence[dict]) -> float:
    vs = sorted(r["features"]["rv_pct"] for r in recs
                if W.split_of(r["bar_ts"]) == "egitim" and r["features"].get("rv_pct") is not None)
    return vs[len(vs) // 2] if vs else 50.0  # rv_pct 0..100 yuzdelik


def split_stats(recs: Sequence[dict], mask: Sequence[bool], key: str, fee_key: str) -> Dict:
    xs = [r[key] for r in recs]
    kept = [x for x, k in zip(xs, mask) if k]
    items = list(zip(xs, mask))
    a, k = S.summary(xs), S.summary(kept)
    out = {"n_all": len(xs), "n_kept": len(kept), "all": a, "kept": k,
           "coins_kept": len({r["symbol"] for r, m in zip(recs, mask) if m}),
           "delta": _delta(items),
           "delta_ci": S.block_bootstrap_stat(items, _delta, block=_block(len(items))) if kept else None,
           "kept_ci": S.block_bootstrap_ci(kept, block=_block(len(kept))) if len(kept) > 1 else None,
           "perm_p": S.permutation_filter_p(xs, mask),
           "pf_gain": (k["pf"] - a["pf"]) if kept and k.get("pf") is not None and a.get("pf") is not None else None}
    extra = [(r[key] - (FEE_MULT - 1) * r.get(fee_key, 0.0), m) for r, m in zip(recs, mask)]
    out["fee2"] = {"delta": _delta(extra), "kept_mean": _mean([x for x, m in extra if m])}
    return out


def evaluate_filter(recs: Sequence[dict], keep: Callable[[dict], Optional[bool]], scheme: str = "fx",
                    features: Iterable[str] = (), bad_coins: Optional[Iterable[str]] = None,
                    leak_errors: Optional[List[str]] = None, no_funding: int = 0, bad_excluded: int = 0) -> Dict:
    """recs: baseline.load ciktisi (zaman sirali, dokunulmaz test haric). keep(rec): True tut / False ele /
    None olcu yok (o sinyal karsilastirmaya girmez, sayisi raporlanir). Sonuc kayda yazilabilir bicimde."""
    from ..features.behavior import NAMES as _B
    from ..features.levels import NAMES as _LV
    from ..features.market import NAMES as _MK
    NAMES = tuple(_B) + tuple(_LV) + tuple(_MK) + ("dom_rel", "dom_regime", "daily_st")   # + B1 dominans vekili + F4 gunluk yon (E045); B1 dominans vekili; bilinen olculer: Faz 3 + D1 destek/direnc + Y1 piyasa yonu (hepsinin bakis-ileri testi var)
    if scheme not in ("fx", "st"):
        raise GateError("scheme fx ya da st")
    key, fee_key = f"{scheme}_r", f"{scheme}_fee"
    rows, mask, no_feat = [], [], 0
    for r in recs:
        k = keep(r)
        if k is None:
            no_feat += 1
            continue
        rows.append(r)
        mask.append(bool(k))
    holdout_rows = sum(1 for r in rows if W.split_of(r["bar_ts"]) == "holdout")
    res: Dict = {"kind": "filtre", "split": "dogrulama", "scheme": scheme, "features": sorted(features), "no_feature": no_feat,
                 "no_funding": no_funding, "splits": {}}
    for split in ("egitim", "dogrulama"):
        idx = [i for i, r in enumerate(rows) if W.split_of(r["bar_ts"]) == split]
        if idx:
            res["splits"][split] = split_stats([rows[i] for i in idx], [mask[i] for i in idx], key, fee_key)
    v = res["splits"].get("dogrulama")

    # rejim kirilimi (dogrulama)
    reg: Dict[str, Dict] = {}
    if v:
        vrows = [(r, m) for r, m in zip(rows, mask) if W.split_of(r["bar_ts"]) == "dogrulama"]
        groups: Dict[str, List[tuple]] = {}
        cut = vol_threshold(rows)
        res["vol_cut"] = cut
        for r, m in vrows:
            g = regime_of(r, cut)
            if g:
                groups.setdefault(g, []).append((r[key], m))
        for g, items in sorted(groups.items()):
            nk = sum(1 for _, m in items if m)
            reg[g] = {"n_kept": nk, "n_all": len(items), "delta": _delta(items)}
    res["regimes"] = reg

    # kontroller
    checks: Dict[str, Dict] = {}
    kept_coins = [r["symbol"] for r, m in zip(rows, mask) if m]
    if bad_coins is None:
        checks["veri"] = _c(None, "kalite raporu bu deney icin calistirilmadi")
    else:
        bad = set(bad_coins)
        share = sum(1 for c in kept_coins if c in bad) / len(kept_coins) if kept_coins else 0.0
        ex = bad_excluded / (len(recs) + bad_excluded) if (len(recs) + bad_excluded) else 0.0
        checks["veri"] = _c(share < BAD_SHARE and ex < BAD_SHARE,
                            f"sorunlu coin payi %{share * 100:.2f}; hatali mum yuzunden disarida {bad_excluded} sinyal "
                            f"(%{ex * 100:.2f}); sinir %{BAD_SHARE * 100:g}; funding'i bilinmeyen {no_funding} "
                            f"sinyal disarida; olcusu bos {no_feat}")
    unknown = sorted(set(features) - set(NAMES))
    if unknown:
        checks["sizinti"] = _c(False, "bilinmeyen olcu: " + ", ".join(unknown))
    elif holdout_rows:
        checks["sizinti"] = _c(False, f"ornekte {holdout_rows} dokunulmaz test sinyali var")
    elif leak_errors is None:
        checks["sizinti"] = _c(None, "gercek veride bakis-ileri testi calistirilmadi")
    else:
        checks["sizinti"] = _c(not leak_errors, "bakis-ileri testi temiz" if not leak_errors
                               else f"bakis-ileri: {len(leak_errors)} hata, or. {leak_errors[0]}")
    usable = {g: x for g, x in reg.items() if x["n_kept"] >= MIN_REGIME_N and x["delta"] is not None}
    pos = sum(1 for x in usable.values() if x["delta"] > 0)
    neg = len(usable) - pos
    checks["rejim"] = _c(None if not v else (pos >= 2 and pos > neg),
                         f"n>={MIN_REGIME_N} olan {len(usable)} rejim: {pos} pozitif, {neg} negatif" if v else "dogrulama yok")
    if v:
        f2 = v["fee2"]
        ok = f2["delta"] is not None and f2["delta"] > 0 and f2["kept_mean"] is not None and f2["kept_mean"] > 0
        checks["maliyet"] = _c(ok, f"komisyon x{FEE_MULT:g}: fark {_fmt(f2['delta'])}R, tutulan ort {_fmt(f2['kept_mean'])}R")
        checks["orneklem"] = _c(v["n_kept"] >= MIN_N, f"dogrulamada tutulan n={v['n_kept']} (sinir {MIN_N})")
        ci, p = v["delta_ci"], v["perm_p"]
        checks["taban"] = _c(bool(ci and ci[0] > 0 and p is not None and p < P_MAX),
                             f"fark {_fmt(v['delta'])}R %95 {_fmt_ci(ci)}, permutasyon p={_fmt(p, '.3f')} (sinir {P_MAX})")
    else:
        for c in ("maliyet", "orneklem", "taban"):
            checks[c] = _c(None, "dogrulama bolumunde sinyal yok")
    res["checks"] = checks
    res["gate"] = promising_failures(res)
    return res


def _fmt(x, spec: str = "+.3f") -> str:
    return "-" if x is None else format(x, spec)


def _fmt_ci(ci) -> str:
    return "-" if not ci else f"[{ci[0]:+.3f}, {ci[1]:+.3f}]"


def holdout_check(recs: Sequence[dict], keep: Callable[[dict], Optional[bool]], scheme: str) -> Dict:
    """Dokunulmaz test (2026) degerlendirmesi: ayni kural, ayni sema; yalnizca holdout sinyalleri."""
    key, fee_key = f"{scheme}_r", f"{scheme}_fee"
    rows, mask = [], []
    for r in recs:
        if W.split_of(r["bar_ts"]) != "holdout":
            continue
        k = keep(r)
        if k is None:
            continue
        rows.append(r)
        mask.append(bool(k))
    res: Dict = {"kind": "holdout", "split": "holdout", "scheme": scheme}
    if not rows:
        res.update({"holdout_ok": False, "holdout_fails": ["2026'da olculebilen sinyal yok"]})
        return res
    st = split_stats(rows, mask, key, fee_key)
    fails = []
    if st["n_kept"] < MIN_N:
        fails.append(f"n={st['n_kept']} < {MIN_N}")
    if st["delta"] is None or st["delta"] <= 0:
        fails.append(f"fark {_fmt(st['delta'])}R <= 0")
    km = st["kept"].get("mean")
    if km is None or km <= 0:
        fails.append(f"tutulan ort {_fmt(km)}R <= 0")
    res.update({"stats": st, "holdout_ok": not fails, "holdout_fails": fails})
    return res


def promising_failures(result: Dict) -> List[str]:
    """Bos liste = PROMISING kapisindan gecer."""
    fails = []
    checks = result.get("checks") or {}
    for c in CHECKS:
        st = (checks.get(c) or {}).get("status")
        if st != PASS:
            fails.append(f"{c}: {st or 'eksik'}")
    v = (result.get("splits") or {}).get("dogrulama")
    if not v:
        fails.append("dogrulama sonucu yok")
    elif v.get("pf_gain") is None or v["pf_gain"] < PF_GAIN:
        fails.append(f"KF artisi {_fmt(v.get('pf_gain'))} < {PF_GAIN}")
    return fails


def gate_failures(exp: Dict, target: str) -> List[str]:
    """Kayit (registry) gecisleri icin motor karari. exp: Registry.get() ciktisi."""
    res = exp.get("results") or []
    if target == "PROMISING":
        cand = [r for r in res if r.get("kind") in ("filtre", "cikis", "meta") and r.get("split") == "dogrulama"]
        if not cand:
            return ["dogrulama bolumunden motor sonucu (kind=filtre/cikis/meta) yok"]
        fails = promising_failures(cand[-1])
        if cand[-1].get("kind") in ("cikis", "meta"):   # R3/R4 on kaydi: ek kosullar motor tarafindan
            extra = cand[-1].get("extra_fails")
            fails += [f"{cand[-1]['kind']} sonucunda ek kosullar (PBO, portfoy) yok"] if extra is None else list(extra)
        if str(exp.get("holdout_required", "")).strip() == "evet":
            hold = [r for r in res if r.get("split") == "holdout"]
            if not hold:
                fails.append("bu deney dokunulmaz test (2026) onayi ister; holdout sonucu yok")
            elif hold[-1].get("holdout_ok") is not True:
                fails.append("dokunulmaz testte tutmadi: " + "; ".join(hold[-1].get("holdout_fails", [])))
        return fails
    need = {"SHADOW_TESTING": None, "PAPER_TRADING": "golge", "APPROVED_FOR_HUMAN_REVIEW": "paper"}[target]
    if need is None:
        return []
    cand = [r for r in res if r.get("split") == need]
    if not cand:
        return [f"'{need}' sonucu yok"]
    r = cand[-1]
    fails = []
    if (r.get("n") or 0) < LIVE_MIN_N:
        fails.append(f"{need} n={r.get('n')} < {LIVE_MIN_N}")
    if (r.get("days") or 0) < LIVE_MIN_DAYS:
        fails.append(f"{need} {r.get('days')} gun < {LIVE_MIN_DAYS}")
    if r.get("delta") is None or r["delta"] <= 0:
        fails.append(f"{need} farki pozitif degil ({r.get('delta')})")
    return fails

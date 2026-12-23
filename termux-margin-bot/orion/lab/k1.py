"""K1 (docs/EKIP_PROMPT.md): risk kilitleri buyuk kazananlari kaciriyor mu? SAYIM, karar degil.

Botun gercek Supertrend modu, telefon ayarlariyla, 2021-01..2025-12 (egitim + dogrulama; 2026 KULLANILMAZ) gercek sirayla
simule edilir; her sinyalin kaderi kaydedilir: alindi / acik (coin zaten acik) / ayni_mum / slot_dolu / slot_adx
(ayni mumda ADX sirasinda geride kaldi) / gunluk / seri / bakiye / sermaye / red (strateji: ST risk motoru reddi).

Her sinyalin "tek basina" R'si = etiket sonucu (3000$ bakiyede plan, gercek funding varsa dahil) / 21$. En iyi %10
esigi, alinabilir (red olmayan, sonucu bilinen) TUM sinyaller uzerinden. Bir kilit tarafsizsa kacirdigi sinyallerin
~%10'u en iyi dilimdendir; daha fazlasi = kilit kazanani kesiyor, daha azi = kilit kaybedenden koruyor.

SINIRLAR: kacirilan sinyaller zamanda cakisir ve sermaye paylasir; R'leri toplanip "kaybedilen kar" denemez.
Giris gecikmesi olculemez (arsivde yalniz 2s mum). Bu doneme defalarca bakildi: buradan cikan kural ancak ileriye
donuk gozlemle (ya da on kayitli karsi-olgusal deney + ileriye donuk teyit) dogrulanabilir."""

from __future__ import annotations

import datetime as dt
import random
import sqlite3
from typing import Dict, List, Optional

from . import labels as L
from . import portfolio as P
from . import walkforward as W

FATES = ("alindi", "acik", "ayni_mum", "slot_dolu", "slot_adx", "gunluk", "seri", "bakiye", "sermaye", "red")
TOP_Q = 0.90
RISK = 21.0


def _ms(y, m, d):
    return int(dt.datetime(y, m, d, tzinfo=dt.timezone.utc).timestamp() * 1000)


def solo_r(s: P.Sig) -> Optional[float]:
    if s.reason == L.REJECTED or s.entry is None or s.pnl is None:
        return None
    return (s.pnl + (s.funding or 0.0)) / RISK


def fates(res: P.Result) -> Dict[int, str]:
    out = {id(s): "alindi" for s in res.taken}
    for s, why in res.skips:
        out[id(s)] = why
    return out


def _q(xs: List[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def boot_ci(groups: Dict[int, List[float]], reps: int = 2000, seed: int = 7):
    """Gun-kume bootstrap: ayni gunun sinyalleri birlikte cekilir (es hareket eden sinyaller bagimsiz sayilmaz)."""
    gs = [g for g in groups.values() if g]
    if len(gs) < 2:
        return None, None
    rng = random.Random(seed)  # nosec B311 - istatistik, tekrarlanabilir
    ms = []
    for _ in range(reps):
        tot = n = 0
        for _ in gs:
            g = gs[rng.randrange(len(gs))]
            tot += sum(g)
            n += len(g)
        ms.append(tot / n)
    ms.sort()
    return ms[int(0.025 * reps)], ms[int(0.975 * reps)]


def tabulate(sigs: List[P.Sig], fate: Dict[int, str], lo: int, hi: int, cut: float) -> Dict:
    rows = {f: {"n": 0, "solo_n": 0, "top": 0, "rs": [], "days": {}} for f in FATES}
    for s in sigs:
        if not (lo <= s.bar_ts < hi):
            continue
        f = fate.get(id(s))
        if f is None:
            raise ValueError(f"{s.symbol} {s.bar_ts}: kaderi kayitsiz sinyal")
        r = solo_r(s)
        row = rows[f]
        row["n"] += 1
        if r is not None:
            row["solo_n"] += 1
            row["rs"].append(r)
            row["days"].setdefault(P._day(s.bar_ts), []).append(r)
            row["top"] += r >= cut
    out = {}
    for f, row in rows.items():
        rs, days = row.pop("rs"), row.pop("days")
        row["mean_r"] = sum(rs) / len(rs) if rs else None
        row["top_rate"] = row["top"] / row["solo_n"] if row["solo_n"] else None
        row["top_sum_r"] = sum(r for r in rs if r >= cut)
        row["ci"] = boot_ci(days) if len(rs) >= 20 else (None, None)
        out[f] = row
    return out


def run(conn: sqlite3.Connection, progress=lambda s: None) -> Dict:
    lo, hi = W.TRAIN[0], W.VALID[1]
    sigs = P.load(conn, "st", 20e6, holdout_open=False, since=lo, until=hi)
    solo = [r for r in (solo_r(s) for s in sigs) if r is not None]
    cut = _q(solo, TOP_Q)
    out = {"signals": len(sigs), "solo": len(solo), "cut_r": cut,
           "solo_mean": sum(solo) / len(solo), "top_share_r": sum(r for r in solo if r >= cut), "solo_sum_r": sum(solo),
           "policies": {}}
    paths = P.Paths(conn, chunk=60)
    for name, floor in (("telefon (alt sinir 2000$)", 2000.0),):
        progress(f"simulasyon: {name}")
        pol = P.Policy(scheme="st", min_equity=floor, log_skips=True)
        res = P.simulate(sigs, pol, paths)
        fate = fates(res)
        out["policies"][name] = {
            "equity": res.equity, "max_dd": res.max_dd, "halted_at": res.halted_at, "trades": len(res.trades),
            "periods": {"egitim": tabulate(sigs, fate, W.TRAIN[0], W.TRAIN[1], cut),
                        "dogrulama": tabulate(sigs, fate, W.VALID[0], W.VALID[1], cut),
                        "tumu": tabulate(sigs, fate, lo, hi, cut)}}
    return out


def _f(x, fmt="{:+.3f}"):
    return "—" if x is None else fmt.format(x)


def text(r: Dict) -> str:
    L_ = ["K1 — kilitler ve buyuk kazananlar (ST modu, 2021-01..2025-12, >= 20M$; 2026 kullanilmadi)",
          f"Sinyal {r['signals']} · sonucu bilinen {r['solo']} · tek basina ort {r['solo_mean']:+.3f}R",
          f"En iyi %10 esigi: >= {r['cut_r']:+.2f}R · en iyi %10'un toplami {r['top_share_r']:+.1f}R "
          f"(tum sinyallerin toplami {r['solo_sum_r']:+.1f}R)"]
    for name, p in r["policies"].items():
        L_.append("")
        L_.append(f"== {name}: bitis {p['equity']:.0f}$ · en buyuk dusus {p['max_dd']:.0f}$ · {p['trades']} islem"
                  + (f" · alt sinira indi {dt.datetime.fromtimestamp(p['halted_at'] / 1000, dt.timezone.utc):%Y-%m-%d}"
                     if p["halted_at"] else ""))
        for per in ("tumu", "egitim", "dogrulama"):
            L_.append(f"  [{per}]  kader       n   sonuclu  ort R    %95 GA (gun-kume)  en iyi %10 payi  topR")
            for f, row in p["periods"][per].items():
                if not row["n"]:
                    continue
                lo, hi = row["ci"]
                ci = f"[{_f(lo)}, {_f(hi)}]" if lo is not None else "—"
                L_.append(f"    {f:<10} {row['n']:>6} {row['solo_n']:>7}  {_f(row['mean_r'])}  {ci:<18} "
                          f"{_f(row['top_rate'], '{:.1%}'):>7}        {row['top_sum_r']:+.1f}")
    L_.append("")
    L_.append("Not: kacirilan sinyaller zamanda cakisir ve ayni sermayeyi paylasir; topR toplanip 'kaybedilen kar' "
              "denemez. Tarafsiz kilit ~%10 en iyi dilim kacirir. Giris gecikmesi burada olculemez (2s arsiv).")
    return "\n".join(L_)

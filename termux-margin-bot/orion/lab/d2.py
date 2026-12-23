"""D2 (docs/orion/SR_PROMPT.md, on kayit ROADMAP §26): destek/direnc giris filtreleri E025-E027.

Birincil sema = kullanicinin telefondaki semasi (TP %10 / SL %7 ROI): l4 mum yolundan `paths.replay_fx`
ile yeniden oynatilir, gercek funding eklenir. Ikincil (karara girmez): sinyal hafizasinin Supertrend
cikisi, yalniz botun gercek ST modunun gorecegi sinyaller (stop <= MAX_SL_PCT). Esikler D1'deki egitim
tercilleri (sinyal tablosu, likidite >= 20M$); sonuca bakilarak degistirilmez. 2026 okunmaz."""

from __future__ import annotations

import json
import sqlite3
from typing import Dict, List, Sequence

from bot.config import Settings
from bot.risk import RiskReject, size_fixed

from .. import TF, TF_MS
from ..features import levels as LV
from . import a3 as A3
from . import d1
from . import evaluate as E
from . import labels as L
from . import paths as PT
from . import portfolio as P
from . import stats as S
from . import walkforward as W
from .baseline import fee_of

FAMILY = ("E025", "E026", "E027")
ALPHA = 0.05
TP_ROI = 10.0        # kullanicinin telefondaki hedefi (22.12.2026'dan beri)
# kural: (olcu, "ust" = esik ve ustu ELENIR / "alt" = esigin alti ELENIR)
RULES = {"E025": ("ext_atr", "ust"), "E026": ("room_atr", "alt"), "E027": ("sup_atr", "ust")}


def user_cfg():
    b = Settings()
    b.tp_roi_pct = TP_ROI
    return L.schemes(b)[0], b


def cuts_from_training(conn: sqlite3.Connection, min_qv: float) -> Dict[str, float]:
    """D1 ile ayni hesap (yalniz egitim, sonucsuz)."""
    r = d1.run(conn, min_qv)
    return {eid: r["cuts"][name][1 if how == "ust" else 0] for eid, (name, how) in RULES.items()}


def keep_fn(eid: str, cut: float):
    name, how = RULES[eid]

    def keep(r):
        v = (r.get("lv") or {}).get(name)
        if v is None:
            return None
        return v < cut if how == "ust" else v >= cut
    return keep


def collect(conn: sqlite3.Connection, min_qv: float = 20e6, progress=lambda s: None,
            lo: int = W.TRAIN[0], hi: int = W.VALID[1], need_st: bool = True) -> Dict:
    """lo/hi varsayilani egitim+dogrulama; 2026 yalniz dokunulmaz testi acilmis deney (E036) verir.
    need_st=False: ST etiketi RED (risk motoru ST'de reddetti) ya da funding'i bilinmeyen sinyal FX tarafinda KALIR;
    o sinyalde st_r None ve blocked True (ST botunda islem yok). Varsayilan eski davranis (D2/Y2 ile ayni)."""
    fx, base = user_cfg()
    _fx, st = L.schemes()
    risk = Settings().sl_loss_usdt
    fr = fx.fee_rate
    bad = A3.bad_bars(conn)
    q = ("SELECT p.symbol, p.bar_ts, p.side, p.entry_ts, p.entry, p.sl_dist, p.n, p.end_reason, p.blob, "
         "s.st_pnl, s.st_funding, s.st_exit, s.features, k.close, s.fx_pnl, s.fx_exit_ts FROM paths p JOIN signals s USING (symbol, bar_ts) "
         "LEFT JOIN klines k ON k.symbol = p.symbol AND k.tf = ? AND k.open_time = p.bar_ts "
         "WHERE p.path_version = ? AND p.bar_ts >= ? AND p.bar_ts < ? ORDER BY p.symbol, p.bar_ts")
    cnt = {"seen": 0, "cut": 0, "bad": 0, "rejected": 0, "open": 0, "no_funding": 0, "no_level": 0,
           "label_mismatch": 0}
    recs: List[Dict] = []
    cur, fund, fts, opens, lvs = None, [], [], {}, {}
    rows = conn.execute(q, (TF, PT.PATH_VERSION, lo, hi)).fetchall()
    by_sym: Dict[str, List[tuple]] = {}
    for r in rows:
        by_sym.setdefault(r[0], []).append((r[1], r[2]))
    gate_cfg = L.schemes()[0]       # kapi: TP %20 tekrari = sinyal hafizasi etiketi (l3) birebir
    for (sym, bt, side, ets, entry, sld, n, endr, blob, stp, stf, stx, feats, close, fxp, fxe) in rows:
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
            lvs = LV.for_signals(kl, by_sym[sym])
            progress(f"  {sym} · {len(recs)} sinyal")
        lv = lvs.get((bt, side))
        try:
            qty = size_fixed(fx, side, entry, 1.0, L._a2p, None, 5.0, fx.paper_start_equity).base_qty
        except RiskReject:
            cnt["rejected"] += 1
            continue
        g = PT.replay_fx(PT.decode(blob), entry, side, fx, fx.paper_start_equity)
        if g is None or g == "RED":
            cnt["open" if g is None else "rejected"] += 1
            continue
        g20 = PT.replay_fx(PT.decode(blob), entry, side, gate_cfg, gate_cfg.paper_start_equity)
        if isinstance(g20, tuple) and fxp is not None and not (
                ets + (g20[0] + 1) * TF_MS == fxe and abs(g20[3] - fxp) <= 1e-6 * max(1.0, abs(fxp))):
            cnt["label_mismatch"] += 1
        j, x, why, pnl = g
        xt = ets + (j + 1) * TF_MS
        fu = L.funding_pnl(side, qty, ets, xt, fund, fts, opens)
        if fu is None or (need_st and stf is None):
            cnt["no_funding"] += 1
            continue
        if lv is None:
            cnt["no_level"] += 1
        if close is None:
            raise ValueError(f"{sym} {bt}: sinyal mumunun kapanisi yok")
        recs.append({"symbol": sym, "bar_ts": bt, "side": side, "features": f, "lv": lv,
                     "fx_r": (pnl + fu) / risk, "fx_fee": fee_of(side, entry, x, pnl, fr) / risk,
                     "st_r": None if stp is None or stf is None else (stp + stf) / risk,
                     "st_fee": None if stp is None else fee_of(side, entry, stx, stp, fr) / risk,
                     "blocked": stp is None or stf is None or sld / close * 100 > st.max_sl_pct,
                     "sig": P.Sig(sym, bt, side, ets, entry, sld, -1.0 if f.get("adx") is None else f["adx"],
                                  xt, x, why, pnl, fu)})
    recs.sort(key=lambda r: (r["bar_ts"], r["symbol"]))
    return {"recs": recs, "counts": cnt, "base": base}


def portfolio(conn: sqlite3.Connection, recs: Sequence[Dict], keep, base: Settings, reps: int,
              progress=lambda s: None) -> Dict:
    lo, hi = W.VALID
    pol = P.Policy(scheme="fx")
    paths = P.Paths(conn, chunk=60)
    valid = [r for r in recs if W.split_of(r["bar_ts"]) == "dogrulama" and keep(r) is not None]
    out = {}
    for name, rs in (("taban", valid), ("tutulan", [r for r in valid if keep(r)])):
        ss = [r["sig"] for r in rs]
        real = P.stats_of(P.simulate(ss, pol, paths, base=base), pol)
        out[name] = {"signals": len(ss), "real": real,
                     "mc": P.monte_carlo(ss, pol, lo, hi, reps, paths=paths, base=base) if reps else None}
        progress(f"  portfoy {name}: {len(ss)} sinyal, gercek sira bitis {real['end']:.0f}$")
    return out


def slip_stress(recs: Sequence[Dict], keep) -> Dict:
    """Kayma x2: her islemde giris+cikista ek kayma (fiyat payi x nominal / risk) duser."""
    fx, _b = user_cfg()
    extra = 2 * fx.slippage_pct / 100 * fx.fixed_margin_usdt * fx.leverage / Settings().sl_loss_usdt
    v = [(r["fx_r"] - extra, keep(r)) for r in recs if W.split_of(r["bar_ts"]) == "dogrulama" and keep(r) is not None]
    kept = [x for x, k in v if k]
    allm = sum(x for x, _ in v) / len(v) if v else None
    km = sum(kept) / len(kept) if kept else None
    return {"extra_r": extra, "delta": None if km is None else km - allm, "kept_mean": km}


def run(conn: sqlite3.Connection, min_qv: float = 20e6, reps: int = 300, progress=lambda s: None) -> Dict:
    progress("toplama (TP %10 yol tekrari + funding + seviye olculeri)...")
    col = collect(conn, min_qv, progress)
    recs, cnt, base = col["recs"], col["counts"], col["base"]
    progress(f"{len(recs)} sinyal · sayilar {cnt}")
    cuts = cuts_from_training(conn, min_qv)
    leak = A3.leak_errors(conn) + d1.leak_errors(conn)
    results: Dict[str, Dict] = {}
    for eid in FAMILY:
        keep = keep_fn(eid, cuts[eid])
        name, how = RULES[eid]
        kw = dict(features=[name, "rv_pct", "btc_st_dir"], bad_coins=[], leak_errors=leak,
                  no_funding=cnt["no_funding"], bad_excluded=cnt["bad"])
        res = E.evaluate_filter(recs, keep, scheme="fx", **kw)
        real = [r for r in recs if not r["blocked"]]
        sec = E.evaluate_filter(real, keep, scheme="st", **kw)
        res["rule"] = f"{name} {'>=' if how == 'ust' else '<'} {cuts[eid]:+.4f} -> ele"
        res["cut"] = cuts[eid]
        res["scheme_note"] = f"kullanici semasi TP %{TP_ROI:g} / SL %{base.sl_roi_pct:g} ROI, l4 yol tekrari, funding dahil"
        res["secondary_st_real"] = {s: {k: v.get(k) for k in ("n_kept", "n_all", "delta", "delta_ci", "perm_p", "pf_gain")}
                                    for s, v in sec["splits"].items()}
        res["slip2"] = slip_stress(recs, keep)
        progress(f"{eid}: portfoy Monte Carlo ({reps})...")
        res["portfolio"] = portfolio(conn, recs, keep, base, reps, progress)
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
        r["label_version"] = f"{L.LABEL_VERSION}+{PT.PATH_VERSION}+{LV.LEVELS_VERSION}"
    return {"results": results, "counts": cnt, "cuts": cuts, "n": len(recs)}


def _f(x, spec="+.3f") -> str:
    return "—" if x is None else format(x, spec)


def text(out: Dict) -> str:
    L_ = [f"D2 destek/direnc giris filtreleri E025-E027 · {out['n']} sinyal · sayilar {out['counts']}",
          "Birincil: sizin sema (TP %10 / SL %7 ROI), funding dahil. Karar dogrulamada (2024-07..2025-12).", ""]
    for eid, r in out["results"].items():
        L_.append(f"{eid}  kural: {r['rule']}")
        for sp in ("egitim", "dogrulama"):
            v = r["splits"].get(sp)
            if not v:
                continue
            L_.append(f"  {sp}: hepsi n={v['n_all']} ort {_f(v['all'].get('mean'))}R · tutulan n={v['n_kept']} "
                      f"ort {_f(v['kept'].get('mean'))}R · fark {_f(v['delta'])}R %95 {E._fmt_ci(v['delta_ci'])} · "
                      f"KF artisi {_f(v['pf_gain'])}")
        sec = r["secondary_st_real"].get("dogrulama") or {}
        L_.append(f"  ikincil (botun ST modu, dogrulama): fark {_f(sec.get('delta'))}R %95 {E._fmt_ci(sec.get('delta_ci'))}")
        pf = r["portfolio"]
        for nm in ("taban", "tutulan"):
            m = pf[nm]["mc"] or {}
            L_.append(f"  portfoy {nm}: {pf[nm]['signals']} sinyal · gercek sira bitis {pf[nm]['real']['end']:.0f}$ · "
                      f"MC medyan {_f(m.get('end_p50'), '.0f')}$ · alt sinira inme %{_f(100 * m['p_halt'] if m else None, '.0f')}")
        L_.append(f"  Holm p={r['holm_p']:.4f} · kontroller: " +
                  ", ".join(f"{c}={r['checks'][c]['status']}" for c in E.CHECKS))
        L_.append(f"  KARAR: {r['decision'][0]} — {r['decision'][1]}")
        L_.append("")
    return "\n".join(L_)

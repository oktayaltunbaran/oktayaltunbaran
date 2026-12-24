"""U1 (docs/orion/USTA_PROMPT.md): F1 piramit + F2 boyut kurallari, YALNIZ egitim donemi sayimi.

Tanimlar sonuclar gorulmeden USTA_PROMPT U1'de sabitlendi; burada degistirilmez (degisiklik = yeni deney).
Bu modul emir gondermez, bot ayarina dokunmaz; yalnizca olcer.
"""
from __future__ import annotations

import dataclasses
import sqlite3
from typing import Dict, List, Optional, Tuple

from bot.risk import realized_pnl

from .. import TF_MS
from . import k1
from . import portfolio as P
from . import walkforward as W

KS = (1.0, 2.0)                 # F1a, F1b: ek bacak tetigi (R)
UNIVERSES = (20e6, 5e6)         # birincil kanit, telefon evreni
ADDON_RISK = 21.0               # ek bacagin riski ($) = RISK_PER_TRADE_USDT
MAX_NOTIONAL = 1500.0           # MARGIN_USDT x kaldirac


def addon(s: P.Sig, k: float, paths: P.Paths, cfg, funding: bool = True) -> Optional[Dict]:
    """F1: tek ek bacak. Donus None (tetik olmadi / veri yok) ya da {pnl, add_ts, add_px, exit_ts, exit_px, why, qty}.
    pnl dolar, ek bacagin kendi miktariyla (etiket miktarindan bagimsiz: risk sabit 21 $)."""
    if s.exit_ts is None or s.exit is None or s.entry is None or not s.sl_dist:
        return None
    d = 1 if s.side == "long" else -1
    slip = cfg.slippage_pct / 100
    trig = s.entry + d * k * s.sl_dist
    stop = s.entry
    armed, add_px, add_ts, qty = False, None, None, 0.0
    # labels._simulate: exit_ts = cikis mumunun KAPANIS zamani; o mumun acilisi exit_ts - TF_MS
    for ts, o, hi, lo, c in paths.candles(s.symbol, s.entry_ts):
        if ts >= s.exit_ts:
            break
        if add_px is None:
            if armed:
                px = o * (1 + d * slip)
                if d * (px - stop) <= 0:
                    return None                       # bosluk: fiyat stopun otesinde acildi, ek yok
                qty = min(ADDON_RISK / abs(px - stop), MAX_NOTIONAL / px)
                add_px, add_ts = px, ts
            elif (c - trig) * d >= 0:
                armed = True                          # kapanis tetikte: SONRAKI mum acilisinda gir
                continue
            else:
                continue
        if (lo <= stop) if d == 1 else (hi >= stop):  # ek bacak acik: bu mumda stopu (fitil) degdi mi
            xp = stop * (1 - d * slip)
            if ts + TF_MS >= s.exit_ts:                # ayni mumda ST cikisi da var: kotu olan (kotumser)
                xp = min(xp, s.exit) if d == 1 else max(xp, s.exit)
            return _fin(s, qty, add_px, add_ts, min(ts + TF_MS, s.exit_ts), xp, "stop", paths, cfg, funding)
    if add_px is None:
        return None
    return _fin(s, qty, add_px, add_ts, s.exit_ts, s.exit, "st", paths, cfg, funding)


def _fin(s, qty, add_px, add_ts, x_ts, xp, why, paths, cfg, funding):
    pnl, _ = realized_pnl(s.side, add_px, xp, qty, cfg.fee_rate)
    fund = paths.funding(s.symbol, s.side, qty, add_ts, x_ts) if funding else None
    return {"pnl": pnl + (fund or 0.0), "fund_known": fund is not None or not funding, "add_ts": add_ts,
            "add_px": add_px, "exit_ts": x_ts, "exit_px": xp, "why": why, "qty": qty}


def _day(ts: int) -> int:
    return ts // P.DAY_MS


def _pol(mq: float, **kw) -> P.Policy:
    return P.Policy(scheme="st", max_positions=27, start_equity=10000.0, max_daily_loss=200.0,
                    max_consecutive_losses=6, min_equity=2000.0, min_qv=mq, **kw)


def _stats(res: P.Result, pol: P.Policy) -> Dict:
    st = P.stats_of(res, pol)
    st["net_dd"] = (st["net"] / st["max_dd"]) if st["max_dd"] else None
    return st


def run(conn: sqlite3.Connection, progress=lambda m: None) -> Dict:
    cfg = P.scheme_cfg("st")
    paths = P.Paths(conn, chunk=120)
    out: Dict = {"period": "2021-01..2024-07 (egitim)", "universes": {}}
    for mq in UNIVERSES:
        sigs = P.load(conn, "st", mq, since=W.TRAIN[0], until=W.TRAIN[1])
        progress(f">= {mq / 1e6:g}M$: {len(sigs)} ST sinyali")
        base_pol = _pol(mq)
        base = _stats(P.simulate(sigs, base_pol, paths), base_pol)
        u: Dict = {"signals": len(sigs), "base": base, "f1": {}, "f2": {}}
        for k in KS:
            adds: List[Tuple[P.Sig, Dict]] = []
            for s in sigs:
                a = addon(s, k, paths, cfg)
                if a is not None:
                    adds.append((s, a))
            by_id = {id(s): a for s, a in adds}
            # Sig.addon etiket miktarinda tanimli; ek bacak kendi riskiyle (21 $) boyutlu oldugundan simulator
            # yalniz ilk bacak yeniden boyutlanirsa (bakiye yetmezse) onu ayni oranda olcekler.
            mod = [dataclasses.replace(s, addon=by_id[id(s)]["pnl"]) if id(s) in by_id else s for s in sigs]
            pol = _pol(mq)
            st = _stats(P.simulate(mod, pol, paths), pol)
            groups: Dict[int, List[float]] = {}
            for s, a in adds:
                groups.setdefault(_day(s.bar_ts), []).append(a["pnl"] / ADDON_RISK)
            rs = [x for g in groups.values() for x in g]
            lo, hi = k1.boot_ci(groups)
            u["f1"][f"k{k:g}"] = {"adds": len(adds), "stops": sum(1 for _, a in adds if a["why"] == "stop"),
                                  "mean_r": (sum(rs) / len(rs)) if rs else None, "ci": (lo, hi),
                                  "total_r": sum(rs), "no_funding": sum(1 for _, a in adds if not a["fund_known"]),
                                  "port": st,
                                  "gate": bool(lo is not None and lo > 0 and mq == 20e6
                                               and st["net_dd"] is not None and base["net_dd"] is not None
                                               and st["net_dd"] >= base["net_dd"])}
            progress(f"  F1 k={k:g}: {len(adds)} ek bacak")
        for name, rule in (("isi", "isi"), ("yon", "yon")):
            pol = _pol(mq, size_rule=rule)
            st = _stats(P.simulate(sigs, pol, paths), pol)
            u["f2"][name] = {"port": st,
                             "gate": bool(mq == 20e6 and base["max_dd"] and st["max_dd"] <= 0.85 * base["max_dd"]
                                          and st["net_dd"] is not None and base["net_dd"] is not None
                                          and st["net_dd"] > base["net_dd"])}
        out["universes"][f"{mq / 1e6:g}M"] = u
    return out


def _p(st: Dict) -> str:
    nd = "—" if st.get("net_dd") is None else f"{st['net_dd']:.2f}"
    return (f"{st['n']} islem, net {st['net']:+.0f} $, ort {st['r_mean']:+.3f}R, KF {st['pf']:.2f}, "
            f"dusus {st['max_dd']:.0f} $, net/dusus {nd}, seri {st['max_loss_streak']}")


def text(r: Dict) -> str:
    lines = [f"U1 (F1 piramit + F2 boyut), donem {r['period']} — gorulmus veri, kar tahmini degil"]
    for uk, u in r["universes"].items():
        lines += ["", f">= {uk}$  ({u['signals']} sinyal)", f"  Taban (27 poz):   {_p(u['base'])}"]
        for k, f in u["f1"].items():
            lo, hi = f["ci"]
            ci = "—" if lo is None else f"[{lo:+.3f}, {hi:+.3f}]"
            mr = "—" if f["mean_r"] is None else f"{f['mean_r']:+.3f}R"
            lines.append(f"  F1 {k}: {f['adds']} ek bacak ({f['stops']} stop), ek bacak ort {mr} GA {ci}, "
                         f"toplam {f['total_r']:+.1f}R; funding yok {f['no_funding']}")
            lines.append(f"        portfoy: {_p(f['port'])}  kapi: {'GECTI' if f['gate'] else 'gecmedi'}")
        for name, f in u["f2"].items():
            lab = {"isi": "F2a isi <= 9R", "yon": "F2b yon 5/(n+1)"}[name]
            lines.append(f"  {lab}: {_p(f['port'])}  kapi: {'GECTI' if f['gate'] else 'gecmedi'}")
    lines += ["", "Kapi yalniz >= 20M$'da degerlendirilir (USTA_PROMPT U1). Ek bacagin marjini slot/bakiyeye girmez."]
    return "\n".join(lines)

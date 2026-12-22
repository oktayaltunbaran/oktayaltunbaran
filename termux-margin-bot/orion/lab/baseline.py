"""A1 / E000: taban cizgisi — ayni sinyallerde kullanici semasi (FX) vs Supertrend iz suren stop (ST).

* Birim R = net K/Z / SL_LOSS_USDT (ikisinde de islem basi hedef zarar ayni).
* Ornekler sinyal zamanina gore siralanir; guven araligi blok bootstrap.
* ESLESTIRILMIS fark: ayni sinyalde ST_R - FX_R. Iki semanin farkli islem sayisi/ornegi olmadigi icin
  en adil kiyas budur.
* Likidite filtresi sinyal ANINDAKI 30 gunluk ortalama gunluk hacme gore (bugunku hacim degil).
* Dokunulmaz test (2026+) kilitli; acilmadikca rapora girmez.
* Portfoy etkileri (9 pozisyon siniri, coin basina tek pozisyon, bakiye) burada YOK: bu sinyal basina
  beklenen degerdir. Portfoy sonucu backtest'le ayrica olculur.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Dict, List, Optional

from bot.config import Settings

from . import stats as S
from . import walkforward as W


def fee_of(side: str, entry: Optional[float], exit_: Optional[float], pnl: float, fee_rate: float) -> float:
    """Islemin odedigi komisyon ($), net K/Z'den geri cozulur (bot.risk.realized_pnl'in tersi):
    pnl = d*(cikis-giris)*q - fr*(giris+cikis)*q  ->  q, sonra komisyon = fr*(giris+cikis)*q.
    Maliyet duyarliligi (komisyon x2) icin; etiket tablosu degismez."""
    if not entry or not exit_:
        return 0.0
    d = 1 if side == "long" else -1
    den = d * (exit_ - entry) - fee_rate * (entry + exit_)
    if abs(den) < 1e-12 * entry:
        return 0.0
    return fee_rate * (entry + exit_) * (pnl / den)


def load(conn: sqlite3.Connection, min_qv: float = 0.0, holdout_open: bool = False,
         symbols: Optional[List[str]] = None, with_funding: bool = True, stats: Optional[dict] = None) -> List[dict]:
    """with_funding: R = (K/Z + gerceklesen funding) / risk; funding'i bilinmeyen islem DISARIDA (sayisi
    `stats['no_funding']`). with_funding=False: eski (l1) hesap, funding yok sayilir."""
    from .labels import ensure
    ensure(conn)
    risk = Settings().sl_loss_usdt
    fr = Settings().fee_rate
    q = "SELECT symbol, bar_ts, side, fx_pnl, st_pnl, fx_exit_ts, st_exit_ts, features, fx_funding, st_funding, " \
        "entry, fx_exit, st_exit FROM signals WHERE fx_pnl IS NOT NULL AND st_pnl IS NOT NULL"
    out = []
    st = stats if stats is not None else {}
    st.setdefault("no_funding", 0)
    for sym, bt, side, fx, stp, fxe, ste, feats, fxf, stf, entry, fxx, stx in conn.execute(q + " ORDER BY bar_ts, symbol"):
        fees = (fee_of(side, entry, fxx, fx, fr) / risk, fee_of(side, entry, stx, stp, fr) / risk)
        if symbols and sym not in symbols:
            continue
        f = json.loads(feats)
        qv = f.get("quote_vol_30d")
        if min_qv and (qv is None or qv < min_qv):
            continue
        if not with_funding:
            fxf = stf = None
        else:
            if fxf is None or stf is None:
                if bt < W.HOLDOUT_START or holdout_open:
                    st["no_funding"] += 1
                continue
            fx, stp = fx + fxf, stp + stf
        out.append({"symbol": sym, "bar_ts": bt, "side": side, "fx_r": fx / risk, "st_r": stp / risk,
                    "fx_f": (fxf or 0.0) / risk, "st_f": (stf or 0.0) / risk, "fx_fee": fees[0], "st_fee": fees[1],
                    "fx_exit_ts": fxe, "st_exit_ts": ste, "features": f})
    return W.guard(out, holdout_open)


def _block(n: int) -> int:
    return max(5, int(round(n ** (1 / 3))))


def report(recs: List[dict]) -> Dict:
    out: Dict = {}
    for split in ("egitim", "dogrulama", "holdout"):
        rs = [r for r in recs if W.split_of(r["bar_ts"]) == split]
        if not rs:
            continue
        row = {}
        for key in ("fx_r", "st_r"):
            xs = [r[key] for r in rs]
            row[key] = {**S.summary(xs), "ci": S.block_bootstrap_ci(xs, block=_block(len(xs)))}
        row["funding"] = {"fx": sum(r["fx_f"] for r in rs) / len(rs), "st": sum(r["st_f"] for r in rs) / len(rs)}
        diff = [r["st_r"] - r["fx_r"] for r in rs]
        row["diff"] = {"mean": sum(diff) / len(diff), "ci": S.block_bootstrap_ci(diff, block=_block(len(diff)))}
        row["coins"] = len({r["symbol"] for r in rs})
        out[split] = row
    folds = []
    for a, b in W.FOLDS:
        rs = [r for r in recs if a <= r["bar_ts"] < b]
        if rs:
            folds.append({"start": a, "n": len(rs), "fx": sum(r["fx_r"] for r in rs) / len(rs),
                          "st": sum(r["st_r"] for r in rs) / len(rs)})
    out["folds"] = folds
    return out


def text(rep: Dict, title: str) -> str:
    import time as _t
    f = lambda v: "-" if v is None else f"{v:+.3f}"  # noqa: E731
    ci = lambda c: "-" if not c else f"[{c[0]:+.3f}, {c[1]:+.3f}]"  # noqa: E731
    lines = [title, "R = net K/Z / islem basi stop tutari. Sinyal basina; portfoy siniri yok."]
    if rep.get("no_funding"):
        lines.append(f"Funding verisi olmayan {rep['no_funding']} sinyal disarida (uydurulmadi).")
    for split in ("egitim", "dogrulama", "holdout"):
        if split not in rep:
            continue
        r = rep[split]
        lines.append(f"\n{split.upper()} · {r['fx_r']['n']} sinyal · {r['coins']} coin")
        for key, name in (("fx_r", "Sizin sema (+%20/-%7)"), ("st_r", "Supertrend iz suren")):
            s = r[key]
            pf = "-" if s["pf"] is None else f"{s['pf']:.2f}"
            lines.append(f"  {name:<22} ort {f(s['mean'])}R %95 {ci(s['ci'])} · kazanma %{s['win_pct']:.1f} · "
                         f"KF {pf} · toplam {s['sum']:+.0f}R · en uzun kayip serisi {s['max_loss_streak']}")
        lines.append(f"  Fark (ST - sizin, ayni sinyal) ort {f(r['diff']['mean'])}R %95 {ci(r['diff']['ci'])}")
        fu = r.get("funding")
        if fu and (fu["fx"] or fu["st"]):
            lines.append(f"  Funding payi (dahil): sizin {f(fu['fx'])}R · ST {f(fu['st'])}R")
    if rep.get("folds"):
        lines.append("\nDogrulama katlari (3 ay):")
        for k in rep["folds"]:
            lines.append(f"  {_t.strftime('%Y-%m', _t.gmtime(k['start'] / 1000))}  n={k['n']:<5} "
                         f"sizin {f(k['fx'])}R  ST {f(k['st'])}R")
    return "\n".join(lines)

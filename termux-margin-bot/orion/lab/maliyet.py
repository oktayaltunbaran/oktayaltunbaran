"""Maliyet dokumu (sayim, deney degil; kullanici 26.12.2026: "kazanci artirmak icin ne deneyebiliriz").

Botun gercek Supertrend modu (stop <= MAX_SL_PCT, e031.load ile ayni secim), 2021-2025 (2026 okunmaz):
islem basina brut R, komisyon, kayma, funding. Etiketler bot/backtest.py ile birebir; orada ST donus cikisi
(mum kapanisinda) KAYMASIZ hesaplaniyor, oysa paper (bot/execution.py close_position) ve canlida piyasa emri kaymali.
Bu eksik kayma ayrica "eksik_kayma" olarak gosterilir (etiket degismez)."""

from __future__ import annotations

import sqlite3
from typing import Dict, List

from bot.config import Settings

from . import walkforward as W

STOP_REASONS = ("SL", "IZ-STOP")
FEES = (0.0006, 0.0005, 0.00045, 0.0004, 0.0002)     # tek yon: bot varsayimi, Binance VIP0 taker, BNB indirimli, ...


def breakdown(side: str, entry: float, exit_: float, reason: str, pnl: float, funding: float,
              fr: float, slip: float, risk: float) -> Dict:
    """Tek islem, $ cinsinden (pozitif = maliyet; funding pozitif = odeme)."""
    d = 1 if side == "long" else -1
    den = d * (exit_ - entry) - fr * (entry + exit_)
    q = pnl / den if abs(den) > 1e-12 * entry else 0.0
    fee = fr * (entry + exit_) * q
    open_px = entry / (1 + d * slip)
    s_in = abs(entry - open_px) * q
    if reason in STOP_REASONS:
        s_out = abs(exit_ / (1 - d * slip) - exit_) * q
        miss = 0.0
    else:
        s_out = 0.0
        miss = exit_ * slip * q
    gross = pnl + fee + s_in + s_out
    return {"gross": gross / risk, "fee": fee / risk, "slip": (s_in + s_out) / risk, "funding": -funding / risk,
            "net": (pnl + funding) / risk, "miss": miss / risk, "notional": (entry + exit_) * q / risk}


def collect(conn: sqlite3.Connection, min_qv: float = 20e6) -> Dict:
    from . import e031
    d = e031.load(conn, min_qv)
    keys = {(r["symbol"], r["bar_ts"]) for r in d["recs"]}
    cfg = Settings()
    fr, slip, risk = cfg.fee_rate, cfg.slippage_pct / 100, cfg.sl_loss_usdt
    rows: List[Dict] = []
    q = ("SELECT symbol, bar_ts, side, entry, st_exit, st_reason, st_pnl, st_funding FROM signals "
         "WHERE st_pnl IS NOT NULL AND st_funding IS NOT NULL AND bar_ts < ?")
    for sym, bt, side, entry, ex, why, pnl, fu in conn.execute(q, (W.HOLDOUT_START,)):
        if (sym, bt) not in keys or not entry or not ex:
            continue
        b = breakdown(side, entry, ex, why, pnl, fu, fr, slip, risk)
        b.update({"bar_ts": bt, "side": side, "reason": why, "split": W.split_of(bt)})
        rows.append(b)
    return {"rows": rows, "fee_rate": fr, "slip": slip, "risk": risk, "min_qv": min_qv}


def summarize(rows: List[Dict], fr: float) -> Dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    m = {k: sum(r[k] for r in rows) / n for k in ("gross", "fee", "slip", "funding", "net", "miss", "notional")}
    m["n"] = n
    m["stop_share"] = sum(1 for r in rows if r["reason"] in STOP_REASONS) / n
    m["net_fixed"] = m["net"] - m["miss"]
    # komisyon senaryolari: ayni islemler, tek yon oran f (nominal * f)
    m["fees"] = {f: m["net_fixed"] + m["fee"] - m["notional"] * f for f in FEES}
    m["fees"][fr] = m["net_fixed"]
    winners = sorted(rows, key=lambda r: r["net"], reverse=True)
    top = winners[:max(1, n // 10)]
    m["top10_share"] = sum(r["net"] for r in top) / (m["net"] * n) if m["net"] else None
    return m


def run(conn: sqlite3.Connection) -> Dict:
    out = {}
    for qv in (20e6, 5e6):
        c = collect(conn, qv)
        out[f"{int(qv / 1e6)}M"] = {sp: summarize([r for r in c["rows"] if r["split"] == sp], c["fee_rate"])
                                    for sp in ("egitim", "dogrulama")}
        out[f"{int(qv / 1e6)}M"]["hepsi"] = summarize(c["rows"], c["fee_rate"])
        out["fee_rate"], out["slip"] = c["fee_rate"], c["slip"]
    return out


def text(out: Dict) -> str:
    L = [f"MALIYET DOKUMU · botun Supertrend modu · 2021-2025 (2026 okunmadi) · komisyon tek yon %{out['fee_rate'] * 100:.3f}, "
         f"kayma %{out['slip'] * 100:.2f} · birim R (21 $)"]
    for band in ("20M", "5M"):
        L.append(f"Evren >= {band}$:")
        for sp in ("egitim", "dogrulama", "hepsi"):
            m = out[band][sp]
            if not m.get("n"):
                continue
            g = m["gross"]
            L.append(f"  {sp:9s} n={m['n']:5d} · brut {g:+.3f} · komisyon -{m['fee']:.3f} (%{100 * m['fee'] / g:.0f}) · kayma "
                     f"-{m['slip']:.3f} (%{100 * m['slip'] / g:.0f}) · funding {-m['funding']:+.3f} · NET {m['net']:+.3f}"
                     if g > 0 else f"  {sp:9s} n={m['n']} · brut {g:+.3f} (pozitif degil) · net {m['net']:+.3f}")
            L.append(f"            ST donus cikisinda eksik kayma -{m['miss']:.3f} -> duzeltilmis net {m['net_fixed']:+.3f} · "
                     f"stopla cikis %{100 * m['stop_share']:.0f} · en iyi %10 islem = net toplamin %"
                     f"{100 * (m['top10_share'] or 0):.0f}")
            L.append("            komisyon senaryosu (tek yon -> duzeltilmis net R/islem): " +
                     ", ".join(f"%{f * 100:.3f} {v:+.3f}" for f, v in sorted(m["fees"].items(), reverse=True)))
    L.append("Not: sayim; gorulmus veri. Komisyon senaryosu ayni islemleri varsayar (limit emir dolmazsa islem kacar, "
             "bu sayilmadi).")
    return "\n".join(L)

"""Telegram ve panelin ORTAK hesaplari (P4, docs/PANEL_PARITY.md).

Gosterilen her sayi burada bir kez hesaplanir; Telegram metni (bot/fmt.py) ve panel JSON'u
(dashboard/api.py) ayni fonksiyonu cagirir. Bicim kurallari bot/fmt.py = dashboard/static/fmt.js.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Optional

from .storage import Trade


def _by_close(trades: Iterable[Trade]) -> List[Trade]:
    return sorted(trades, key=lambda t: (t.closed_at or 0, t.id or 0))


def stats(trades: Iterable[Trade]) -> Dict[str, Any]:
    """Kapanmis islem istatistigi. Kar faktoru kayip yoksa None (Telegram ve panel '— (kayip yok)')."""
    ts = _by_close(trades)
    pnls = [t.pnl_usdt or 0.0 for t in ts]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gp, gl = sum(wins), -sum(losses)
    eq = peak = mdd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    return {
        "trades": len(ts), "wins": len(wins), "losses": len(losses),
        "win_rate": (len(wins) / len(ts) * 100) if ts else None,
        "profit_factor": (gp / gl) if gl > 0 else None,
        "net": sum(pnls), "max_dd": mdd,
        "avg_win": (gp / len(wins)) if wins else None,
        "avg_loss": (-gl / len(losses)) if losses else None,
    }


def day_pnl(closed_today: Iterable[Trade]) -> float:
    return sum(t.pnl_usdt or 0.0 for t in closed_today)


def loss_streak(recent_closed: Iterable[Trade]) -> int:
    """Sondan geriye ust uste zararli islem sayisi (risk motoru ve panel ayni sayiyi kullanir)."""
    streak = 0
    for t in reversed(_by_close(recent_closed)):
        if (t.pnl_usdt or 0.0) < 0:
            streak += 1
        else:
            break
    return streak


def roi_at(t: Trade, price: Optional[float], leverage: int) -> Optional[float]:
    """Pozisyonun verilen fiyattaki BRUT ROI'si (% marjin, komisyon haric). Hedef/stop icin."""
    if not price or price <= 0 or not t.notional_usdt or leverage <= 0:
        return None
    margin = t.notional_usdt / leverage
    return t.direction * (price - t.entry_price) * t.base_qty / margin * 100


def armed_symbols(analyses: Dict[str, Dict[str, Any]], cfg, n: int) -> List[str]:
    """G2 hizli giris: son taramada tetigi HAZIR coinler (EMA200 sarti tamam, tahmini stop <= MAX_SL_PCT; panel
    'Takip' karti ile ayni kural), fiyata en yakin n tanesi. analyses = engine.live['analyses'] (analysis_to_dict)."""
    rows = []
    for sym, d in (analyses or {}).items():
        p = d.get("plan")
        if d.get("signal") or not p or not p.get("trigger") or p.get("sl") is None or not d.get("close"):
            continue
        if p.get("waiting_for"):
            continue
        trig = float(p["trigger"])
        dist = max(abs(trig - float(p["sl"])), 0.5 * float(d.get("atr") or 0), trig * cfg.min_sl_pct / 100)
        if not cfg.fixed and dist / trig * 100 > cfg.max_sl_pct:
            continue
        rows.append((abs(trig - d["close"]) / d["close"], sym))
    rows.sort()
    return [s for _, s in rows[:n]]


def close_now(t: Trade, mark: Optional[float], fee_rate: float, slip_pct: float) -> Optional[float]:
    """Pozisyon SIMDI piyasadan kapatilsa NET K/Z: botun paper kapanis formulu (cikis fiyatina kayma, iki bacak
    komisyon; execution.PaperBroker.close_position + fee_for). Canlida gercek dolum farkli olabilir (tahmin)."""
    if not mark:
        return None
    from .risk import realized_pnl
    s = slip_pct / 100
    px = mark * (1 - s) if t.side == "long" else mark * (1 + s)
    return realized_pnl(t.side, t.entry_price, px, t.base_qty, fee_rate)[0]


def position_rows(trades: Iterable[Trade], price_of: Callable[[str], Optional[float]], leverage: int,
                  fee_rate: Optional[float] = None, slip_pct: float = 0.0) -> List[Dict[str, Any]]:
    """Acik pozisyon satirlari. price_of(sembol) -> anlik fiyat ya da None (uydurulmaz).
    upnl = brut (giris fiyatina gore); upnl_net = simdi kapatilsa (fee_rate verilirse; komisyon + kayma);
    roi_* = marjine gore yuzde (marjin = acilis nominali / kaldirac)."""
    rows = []
    for t in trades:
        try:
            mark = price_of(t.symbol)
        except Exception:  # noqa: BLE001
            mark = None
        upnl = t.direction * (mark - t.entry_price) * t.base_qty if mark else None
        net = close_now(t, mark, fee_rate, slip_pct) if fee_rate is not None else None
        margin = t.notional_usdt / leverage if t.notional_usdt and leverage > 0 else None
        rows.append({
            "id": t.id, "symbol": t.symbol, "side": t.side, "mode": t.mode, "entry": t.entry_price, "mark": mark,
            "sl": t.sl, "tp": t.tp or None, "liq": t.liq_price, "qty": t.base_qty, "notional": t.notional_usdt,
            "upnl": upnl, "upnl_net": net,
            "roi_pct": upnl / margin * 100 if upnl is not None and margin else None,
            "roi_net_pct": net / margin * 100 if net is not None and margin else None,
            "risk": t.risk_usdt, "opened_at": t.opened_at, "breakeven": bool(t.breakeven_done),
            "tp_roi": roi_at(t, t.tp, leverage) if t.tp and t.tp > 0 else None,
            "sl_roi": roi_at(t, t.sl, leverage),
        })
    return rows


def scheme_text(cfg) -> str:
    """Sabit sema ozeti (Telegram /ayarlar ve panel Ayarlar ayni metni gosterir)."""
    from .fmt import g, money
    if not cfg.fixed:
        return f"risk bazli · islem basi risk {g(cfg.risk_per_trade_usdt)}$"
    sl = (f"-%{g(cfg.sl_roi_pct)} ROI (~{g(cfg.sl_loss_usdt)}$ net)" if cfg.sl_roi_pct > 0
          else f"-{g(cfg.sl_loss_usdt)}$ net")
    return (f"{g(cfg.fixed_margin_usdt)}$ x {cfg.leverage} = {money(cfg.fixed_margin_usdt * cfg.leverage)}$ nominal · "
            f"hedef +%{g(cfg.tp_roi_pct)} ROI (~{g(cfg.fixed_margin_usdt * cfg.tp_roi_pct / 100)}$ net) · stop {sl}")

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


def position_rows(trades: Iterable[Trade], price_of: Callable[[str], Optional[float]], leverage: int) -> List[Dict[str, Any]]:
    """Acik pozisyon satirlari. price_of(sembol) -> anlik fiyat ya da None (uydurulmaz)."""
    rows = []
    for t in trades:
        try:
            mark = price_of(t.symbol)
        except Exception:  # noqa: BLE001
            mark = None
        upnl = t.direction * (mark - t.entry_price) * t.base_qty if mark else None
        rows.append({
            "id": t.id, "symbol": t.symbol, "side": t.side, "mode": t.mode, "entry": t.entry_price, "mark": mark,
            "sl": t.sl, "tp": t.tp or None, "liq": t.liq_price, "qty": t.base_qty, "notional": t.notional_usdt,
            "upnl": upnl, "risk": t.risk_usdt, "opened_at": t.opened_at, "breakeven": bool(t.breakeven_done),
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

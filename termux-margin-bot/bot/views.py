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


DAY_MS = 86_400_000
WEEKLY_NOTE = "Gecmis haftalar kar garantisi degildir; ~1.700 islem olmadan kesin sonuc yok."


def weekly_report(trades: Iterable[Trade], start_ms: int, end_ms: int, risk_per_trade: Optional[float] = None,
                  equity_now: Optional[float] = None, reset_in_window: bool = False,
                  max_daily_loss: Optional[float] = None, mode: str = "", drift: Optional[Dict[str, Any]] = None,
                  drift_warn: bool = False, backup_on: bool = False,
                  backup_last_day: Optional[int] = None) -> Dict[str, Any]:
    """S4 haftalik rapor (ag yok). trades = botun modundaki kapanan islemler (en az onceki haftanin basindan
    bugune). Pencere [start_ms, end_ms); onceki hafta ayni uzunlukta hemen oncesi. Sayilar stats() ile (panel =
    Telegram). risk_per_trade yalniz risk modunda verilir (R). equity_now = simdiki bakiye; pencereden sonra kapanan
    islemlerin K/Z'si cikarilip hafta sonu bakiyesi, ondan haftanin net'i cikarilip hafta basi bulunur (paper'da
    birebir; pencerede sim-sifirla varsa bas bakiye bilinmez -> None). Bilinmeyen = None (uydurulmaz)."""
    ts = [t for t in trades if t.pnl_usdt is not None and t.closed_at is not None]
    span = end_ms - start_ms
    week = _by_close(t for t in ts if start_ms <= t.closed_at < end_ms)
    prev = [t for t in ts if start_ms - span <= t.closed_at < start_ms]
    after = sum(t.pnl_usdt for t in ts if t.closed_at >= end_ms)
    st, pst = stats(week), stats(prev)
    best = max(week, key=lambda t: t.pnl_usdt) if week else None
    worst = min(week, key=lambda t: t.pnl_usdt) if week else None
    eq_end = equity_now - after if equity_now is not None else None
    days: Dict[int, List[Trade]] = {}
    for t in week:
        days.setdefault(t.closed_at // DAY_MS, []).append(t)
    lim_days = (sum(1 for d in days.values() if day_pnl(d) <= -max_daily_loss)
                if max_daily_loss is not None and max_daily_loss > 0 else None)
    return {
        "mode": mode, "start_ms": start_ms, "end_ms": end_ms,
        "trades": st["trades"], "wins": st["wins"], "win_rate": st["win_rate"], "net": st["net"],
        "net_r": st["net"] / risk_per_trade if week and risk_per_trade and risk_per_trade > 0 else None,
        "max_dd": st["max_dd"] if week else None,
        "best": {"symbol": best.symbol, "pnl": best.pnl_usdt} if best else None,
        "worst": {"symbol": worst.symbol, "pnl": worst.pnl_usdt} if worst else None,
        "equity_end": eq_end,
        "equity_start": eq_end - st["net"] if eq_end is not None and not reset_in_window else None,
        "prev_trades": pst["trades"], "prev_net": pst["net"],
        "diff_trades": st["trades"] - pst["trades"], "diff_net": st["net"] - pst["net"],
        "daily_limit_days": lim_days,
        "drift": drift, "drift_warn": bool(drift_warn),
        "backup_on": bool(backup_on), "backup_last_day": backup_last_day,
    }


def weekly_text(r: Dict[str, Any], extra_sections: Optional[Iterable[Optional[str]]] = None) -> str:
    """Haftalik rapor metni (Telegram HTML, Turkce sayi bicimi). extra_sections: istege bagli ek bolumler (or. F1b
    golge ozeti); bos/None olanlar atlanir. Uyari cumlesi hep en sonda."""
    from datetime import datetime, timezone

    from .drift import LABEL
    from .fmt import money, num, usd
    from .telegram_api import esc

    def day(ms: int, f: str = "%d.%m") -> str:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime(f)

    mode = f" · {esc(r['mode'].upper())}" if r.get("mode") else ""
    L = [f"📅 <b>Haftalik rapor</b>{mode} · {day(r['start_ms'])}–{day(r['end_ms'] - 1)} (son 7 gun, UTC)"]
    rr = f" ({num(r['net_r'], 2, sign=True)}R)" if r.get("net_r") is not None else ""
    wr = "—" if r["win_rate"] is None else "%" + num(r["win_rate"], 0)
    L.append(f"Kapanan islem {r['trades']} · kazanan {wr} · net <b>{usd(r['net'])} USDT</b>{rr}")

    def tr(x):
        return "—" if not x else f"{esc(x['symbol'])} {usd(x['pnl'])}"
    L.append(f"En iyi: {tr(r['best'])} · En kotu: {tr(r['worst'])}")
    L.append("Haftalik en buyuk dusus: " + ("—" if r["max_dd"] is None else money(r["max_dd"]) + " USDT"))
    eb, ee = r["equity_start"], r["equity_end"]
    ap = "~" if r.get("mode") == "live" else ""   # canli: funding/transfer dahil degil (gerceklesen K/Z'den geri hesap)
    L.append(f"Bakiye: {'—' if eb is None else ap + money(eb)} → {'—' if ee is None else ap + money(ee)} USDT")
    L.append(f"Onceki haftaya gore: islem {r['diff_trades']:+d} · net {usd(r['diff_net'])} USDT "
             f"(onceki: {r['prev_trades']} islem, {usd(r['prev_net'])})")
    if r.get("daily_limit_days") is not None:
        L.append(f"Gunluk kayip limitine ulasilan gun: {r['daily_limit_days']} (kapanislardan hesap)")
    d = r.get("drift")
    if d is None:
        L.append("🧭 Sapma bekcisi: yalniz Supertrend modunda")
    elif r.get("drift_warn"):
        L.append("🧭 Sapma bekcisi: ⚠️ referans pozisyon sayisi farkli, karsilastirma gecersiz (/sapma)")
    else:
        L.append(f"🧭 Sapma bekcisi: {LABEL.get(d.get('status'), esc(str(d.get('status'))))} "
                 f"(ST islem {d.get('n', 0)}) · ayrinti /sapma")
    if r.get("backup_on"):
        last = r.get("backup_last_day")
        L.append(f"💾 Son yedek: {'—' if last is None else day(int(last), '%d.%m.%Y')} · "
                 "Bu hafta en yeni .orionbak dosyasini Google Drive'a yukleyin.")
    for s in extra_sections or ():
        if s:
            L.append("")
            L.append(s)
    L.append(f"<i>{WEEKLY_NOTE}</i>")
    return "\n".join(L)

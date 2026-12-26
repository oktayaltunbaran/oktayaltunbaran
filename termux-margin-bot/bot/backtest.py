"""Basit ama durust geriye donuk test (yalnizca TEKNIK kurallar).

Varsayimlar (bilerek kotumser):
* Sinyal mum KAPANISINDA olusur, giris bir SONRAKI mumun ACILISINDAN + kayma.
* Ayni mumda hem SL hem TP'ye degildiyse SL kabul edilir.
* supertrend: stop fitilde (kotumser), cikis 2s kapanista ST donusu; stop
  yalnizca mum kapanisindan sonra ve lehte tasinir (bakis-ileri yok).
* Breakeven tetiklendigi mumda degil, bir sonraki mumdan itibaren gecerlidir.
* Komisyon her iki bacakta FEE_RATE, kayma SLIPPAGE_PCT (giriste ve stopta). Trend donusu cikisi mumun kapanis
  fiyatindandir, kayma sayilmaz: simulasyon islemine gore ~0,006R/islem iyimser (2021-2025 olcumu). Degistirilirse
  ORION etiket surumu artmali; calisan E044 golgesi de bu motoru kullanir.
* Turev filtresi (funding/OI/baz) gecmis veride uygulanmaz -> canli davranis
  bundan daha secici olur.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, List, Optional

from .config import Settings
from .fmt import money, num, px, usd
from .risk import RiskReject, realized_pnl, size_fixed, size_position
from .strategy import Strategy


@dataclass
class BTTrade:
    side: str
    entry_ts: int
    entry: float
    sl: float
    tp: float
    qty: float
    r: float = 0.0  # ilk stop mesafesi (fiyat)
    initial_sl: float = 0.0
    exit_ts: int = 0
    exit: float = 0.0
    reason: str = ""
    pnl: float = 0.0

    @property
    def r_mult(self) -> float:
        risk = self.r * self.qty
        return self.pnl / risk if risk > 0 else 0.0


def fetch_history(ex, symbol: str, timeframe: str, days: int) -> List[List[float]]:
    from .exchanges import PAGE, pages

    name = "binance" if str(ex.id).startswith("binance") else str(ex.id)
    page = PAGE.get(name, 300)
    tf_ms = int(ex.parse_timeframe(timeframe) * 1000)
    now = ex.milliseconds()
    out = pages(ex, name, symbol, timeframe, now - days * 86_400_000, now, page, days * 86_400_000 // tf_ms // page + 3)
    return [c for c in out if c[0] + tf_ms <= now]


@dataclass
class BTResult:
    trades: List[BTTrade]
    end_equity: float
    rejected: int  # risk/asgari tutar nedeniyle acilamayan sinyal sayisi
    candles: List[List[float]]


def run_backtest(
    cfg: Settings,
    candles: List[List[float]],
    symbol: str = "SYM",
    contract_size: float = 1.0,
    amount_to_precision: Optional[Callable[[float], float]] = None,
    min_amount: Optional[float] = None,
    min_cost: Optional[float] = 5.0,
) -> BTResult:
    """Borsanin gercek kontrat buyuklugu / hassasiyet / asgari tutarlari
    verilirse canlidaki gibi boyutlandirir (or. BTC'de 100 USDT asgari)."""
    a2p = amount_to_precision or (lambda x: math.floor(x * 1e5) / 1e5)
    rejected = 0
    strat = Strategy(cfg)
    ind = strat.compute(candles)  # tek seferde, nedensel
    equity = cfg.paper_start_equity
    trades: List[BTTrade] = []
    pos: Optional[BTTrade] = None
    be_armed = False
    be_pending = False
    entry_idx = 0
    tf_ms = cfg.timeframe_ms
    start = max(strat.min_bars - 1, 1)
    i = start
    n = len(candles)
    while i < n - 1:
        if pos is None:
            an = strat.evaluate(symbol, ind, i, None, None, require_market=False)
            if an.signal is None:
                i += 1
                continue
            s = an.signal
            nxt = candles[i + 1]
            slip = cfg.slippage_pct / 100
            entry = nxt[1] * (1 + slip) if s.side == "long" else nxt[1] * (1 - slip)
            d = 1 if s.side == "long" else -1
            sl = entry - d * s.sl_dist
            tp = 0.0 if cfg.trailing else entry + d * s.sl_dist * cfg.tp_r_mult
            try:
                if cfg.fixed:
                    plan = size_fixed(cfg, s.side, entry, contract_size, a2p, min_amount, min_cost, equity)
                    sl, tp = plan.sl, plan.tp
                else:
                    plan = size_position(cfg, s.side, entry, sl, tp, contract_size, a2p, min_amount, min_cost, equity)
            except RiskReject:
                rejected += 1
                i += 1
                continue
            pos = BTTrade(s.side, nxt[0], entry, sl, tp, plan.base_qty, r=abs(entry - sl), initial_sl=sl)
            be_armed = False
            be_pending = False
            entry_idx = i + 1
            i += 1
            continue

        # --- acik pozisyon: mum i'yi isle ---
        c = candles[i]
        hi, lo, cl = c[2], c[3], c[4]
        if cfg.trailing:
            d = 1 if pos.side == "long" else -1
            exit_px = None
            if (lo <= pos.sl) if d == 1 else (hi >= pos.sl):  # borsadaki stop (fitil)
                exit_px = pos.sl * (1 - d * cfg.slippage_pct / 100)
                reason = "IZ-STOP" if pos.sl != pos.initial_sl else "SL"
            elif ind["std"][i] is not None and ind["std"][i] != d:  # 2s kapanis ST donusu
                exit_px, reason = cl * (1 - d * cfg.slippage_pct / 100), "ST-DONUS"   # piyasa emri: kaymali
            else:  # stopu yalnizca lehte tasi (sonraki mumdan gecerli)
                if ind["std"][i] == d and ind["stl"][i] is not None and ind["atr"][i] is not None:
                    ns = strat.st_stop(ind["stl"][i], ind["atr"][i], pos.side)
                    if d * (ns - pos.sl) > 0:
                        pos.sl = ns
            if exit_px is not None:
                pnl, _ = realized_pnl(pos.side, pos.entry, exit_px, pos.qty, cfg.fee_rate)
                pos.exit_ts, pos.exit, pos.reason, pos.pnl = c[0] + tf_ms, exit_px, reason, pnl
                equity += pnl
                trades.append(pos)
                pos = None
            i += 1
            continue
        if be_pending:
            be_armed, be_pending = True, False
            pos.sl = pos.entry * (1 + (1 if pos.side == "long" else -1) * 2 * cfg.fee_rate)
        exit_px = None
        reason = ""
        if pos.side == "long":
            if lo <= pos.sl:
                exit_px, reason = pos.sl * (1 - cfg.slippage_pct / 100), "BE" if be_armed else "SL"
            elif hi >= pos.tp:
                exit_px, reason = pos.tp, "TP"
        else:
            if hi >= pos.sl:
                exit_px, reason = pos.sl * (1 + cfg.slippage_pct / 100), "BE" if be_armed else "SL"
            elif lo <= pos.tp:
                exit_px, reason = pos.tp, "TP"
        if exit_px is None and not cfg.fixed and cfg.max_hold_candles > 0 and i - entry_idx + 1 >= cfg.max_hold_candles:
            dd = 1 if pos.side == "long" else -1
            exit_px, reason = cl * (1 - dd * cfg.slippage_pct / 100), "ZAMAN"   # piyasa emri: kaymali
        if exit_px is None and not cfg.fixed and cfg.breakeven_at_r > 0 and not be_armed:
            r = pos.r
            fav = (hi - pos.entry) if pos.side == "long" else (pos.entry - lo)
            if r > 0 and fav / r >= cfg.breakeven_at_r:
                be_pending = True
        if exit_px is not None:
            pnl, _ = realized_pnl(pos.side, pos.entry, exit_px, pos.qty, cfg.fee_rate)
            pos.exit_ts, pos.exit, pos.reason, pos.pnl = c[0] + tf_ms, exit_px, reason, pnl
            equity += pnl
            trades.append(pos)
            pos = None
        i += 1
    return BTResult(trades, equity, rejected, candles)


def _stats(trades: List[BTTrade], start_equity: float) -> dict:
    pnls = [t.pnl for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gl = -sum(losses)
    eq, peak, mdd = start_equity, start_equity, 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        mdd = max(mdd, (peak - eq) / peak * 100)
    return {
        "n": len(trades),
        "win": len(wins) / len(trades) * 100 if trades else 0.0,
        "pf": (sum(wins) / gl) if gl > 0 else float("inf"),
        "net": sum(pnls),
        "mdd": mdd,
        "avg_win": sum(wins) / len(wins) if wins else 0.0,
        "avg_loss": sum(losses) / len(losses) if losses else 0.0,
    }


def _d(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%d.%m.%y")


def report_lines(res: BTResult, start_equity: float, symbol: str, timeframe: str, last_n: int = 5) -> List[str]:
    """Duz metin rapor satirlari (Telegram'da <pre> icinde gosterilir)."""
    c = res.candles
    if not c:
        return [f"{symbol}: veri yok"]
    days = (c[-1][0] - c[0][0]) / 86_400_000
    bh = (c[-1][4] - c[0][4]) / c[0][4] * 100
    out = [
        f"{symbol} {timeframe} | {_d(c[0][0])} - {_d(c[-1][0])} ({days:.0f} gün, {len(c)} mum)",
    ]
    tr = res.trades
    if not tr:
        out.append("Bu dönemde kurallara uyan işlem olmadı.")
        if res.rejected:
            out.append(f"Asgari tutar/risk nedeniyle açılamayan sinyal: {res.rejected}")
        out.append(f"Al-tut (fiyat değişimi): %{num(bh, 1, True)}")
        return out
    st = _stats(tr, start_equity)
    ret = (res.end_equity - start_equity) / start_equity * 100
    pf = "sonsuz" if st["pf"] == float("inf") else num(st["pf"])
    hold_h = sum((t.exit_ts - t.entry_ts) for t in tr) / len(tr) / 3_600_000
    out += [
        f"Sermaye   {money(start_equity)} -> {money(res.end_equity)} USDT ({num(ret, 1, True)}%)",
        f"İşlem     {st['n']} (ayda ~{num(st['n'] / max(days / 30, 1e-9), 1)}) | İsabet %{num(st['win'], 1)}",
        f"Kâr fakt. {pf} | Maks. düşüş %{num(st['mdd'], 1)}",
        f"Ort.kazanç {usd(st['avg_win'])} | Ort.kayıp {usd(st['avg_loss'])} | Ort.süre {num(hold_h, 0)} sa",
        f"İşlem başı {num(sum(t.r_mult for t in tr) / len(tr), 2, True)}R (R = stopta riske edilen tutar)",
    ]
    for side in ("long", "short"):
        sub = [t for t in tr if t.side == side]
        if sub:
            ss = _stats(sub, start_equity)
            out.append(f"{side.upper():<5}     {ss['n']} işlem | isabet %{num(ss['win'], 0)} | net {usd(ss['net'])}")
    by: dict = {}
    for t in tr:
        by[t.reason] = by.get(t.reason, 0) + 1
    out.append("Çıkış     " + ", ".join(f"{k} {v}" for k, v in sorted(by.items())))
    if res.rejected:
        out.append(f"Açılamayan sinyal (asgari tutar/risk): {res.rejected}")
    out.append(f"Al-tut    fiyat %{num(bh, 1, True)}")
    out.append("")
    out.append(f"Son {min(last_n, len(tr))} işlem (giriş -> çıkış):")
    for t in tr[-last_n:]:
        out.append(f"{_d(t.entry_ts)} {t.side[0].upper()} {px(t.entry)} -> {px(t.exit)} {t.reason:<5} {usd(t.pnl)}")
    return out


def summarize(trades: List[BTTrade], start_equity: float, end_equity: float) -> str:
    if not trades:
        return "İşlem yok."
    st = _stats(trades, start_equity)
    return (
        f"İşlem: {st['n']}  İsabet: %{num(st['win'], 1)}  Kâr faktörü: {num(st['pf'])}\n"
        f"Net: {usd(st['net'])} USDT  Başlangıç {money(start_equity)} -> Bitiş {money(end_equity)}\n"
        f"Maks. düşüş: %{num(st['mdd'], 1)}"
    )


def backtest_symbol(cfg: Settings, ex, symbol: str, days: int) -> List[str]:
    """Borsadan gecmis veriyi indirir, borsanin gercek asgari tutarlariyla test eder."""
    from .exchanges import perp_symbol

    psym = perp_symbol(symbol)
    if ex.markets is None:
        ex.load_markets()
    m = ex.market(psym)
    lim = m.get("limits") or {}
    candles = fetch_history(ex, psym, cfg.timeframe, days)
    res = run_backtest(
        cfg, candles, symbol,
        contract_size=float(m.get("contractSize") or 1.0),
        amount_to_precision=lambda x: float(ex.amount_to_precision(psym, x)),
        min_amount=(lim.get("amount") or {}).get("min"),
        min_cost=(lim.get("cost") or {}).get("min"),
    )
    return report_lines(res, cfg.paper_start_equity, symbol, cfg.timeframe)

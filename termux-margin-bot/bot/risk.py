"""Pozisyon buyuklugu, likidasyon guvenligi ve gunluk risk korumalari.

Temel ilke: KALDIRAC RISK DEGILDIR. 5x yalnizca bir UST SINIRDIR
(30 USDT * 5 = en fazla 150 USDT nominal). Gercek risk stop mesafesiyle
tanimlanir:

    nominal = RISK_PER_TRADE / (SL% + 2*komisyon + kayma)
    nominal = min(nominal, MARGIN_USDT * LEVERAGE)

Boylece stop calistiginda kayip (komisyon dahil) RISK_PER_TRADE_USDT'yi asmaz.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, List, Optional

from .config import Settings
from .fmt import g, money, px, qty as qty_txt
from .storage import Trade


class RiskReject(Exception):
    """Islem risk kurallarina takildi (hata degil, bilincli red)."""


@dataclass
class SizePlan:
    qty: float  # kontrat adedi (borsa birimi)
    contract_size: float
    entry: float
    sl: float
    tp: float  # 0 = sabit hedef yok
    notional: float
    margin: float
    loss_at_sl: float  # komisyon + kayma dahil tahmini kayip
    liq_est: float
    capped_by_leverage: bool

    @property
    def base_qty(self) -> float:
        return self.qty * self.contract_size


def liquidation_estimate(side: str, entry: float, leverage: int, mmr: float) -> float:
    """Izole, dogrusal (USDT-M) kontrat icin yaklasik likidasyon fiyati.
    Gercek deger kademeli MMR ve komisyonlara bagli; pozisyon acilinca borsanin
    bildirdigi deger kullanilir. Bu tahmin yalnizca on-kontrol icindir."""
    if side == "long":
        return entry * (1 - 1 / leverage + mmr)
    return entry * (1 + 1 / leverage - mmr)


def size_position(
    cfg: Settings,
    side: str,
    entry: float,
    sl: float,
    tp: float,
    contract_size: float,
    amount_to_precision: Callable[[float], float],
    min_amount: Optional[float],
    min_cost: Optional[float],
    free_balance: Optional[float],
) -> SizePlan:
    if entry <= 0 or sl <= 0 or contract_size <= 0:
        raise RiskReject("Geçersiz fiyat/kontrat verisi")
    if (side == "long" and not sl < entry) or (side == "short" and not entry < sl):
        raise RiskReject("Stop giriş fiyatının yanlış tarafında")
    if tp > 0 and ((side == "long" and not tp > entry) or (side == "short" and not tp < entry)):
        raise RiskReject("Hedef giriş fiyatının yanlış tarafında")

    sl_frac = abs(entry - sl) / entry
    cost_frac = sl_frac + 2 * cfg.fee_rate + cfg.slippage_pct / 100
    notional_by_risk = cfg.risk_per_trade_usdt / cost_frac
    cap = cfg.max_notional_usdt
    capped = notional_by_risk > cap
    notional_target = min(notional_by_risk, cap)

    if free_balance is not None:
        # Izole marjin + komisyon icin %3 tampon
        max_by_balance = free_balance * cfg.leverage * 0.97
        if notional_target > max_by_balance:
            notional_target = max_by_balance
            capped = True

    raw_qty = notional_target / (entry * contract_size)
    try:
        qty = float(amount_to_precision(raw_qty))  # ccxt: TRUNCATE (asagi yuvarlar)
    except Exception:  # noqa: BLE001  ccxt sifira yuvarlaninca InvalidOrder firlatir
        qty = 0.0
    if qty <= 0 or math.isnan(qty):
        raise RiskReject(
            f"Hesaplanan miktar borsanın hassasiyetine göre 0'a yuvarlandı (nominal {money(notional_target)} USDT)"
        )
    notional = qty * contract_size * entry
    if min_amount is not None and qty < min_amount:
        raise RiskReject(f"Miktar {qty_txt(qty)} < borsa min {qty_txt(min_amount)}")
    if min_cost is not None and notional < min_cost:
        raise RiskReject(
            f"Nominal {money(notional)} USDT < borsa min {g(min_cost)} USDT. "
            f"Risk limiti ({g(cfg.risk_per_trade_usdt)} USDT) bu sembol için çok düşük."
        )

    loss = notional * cost_frac
    # Yuvarlama sadece asagi oldugu icin loss <= risk olmali; yine de dogrula
    if loss > cfg.risk_per_trade_usdt * 1.0001:
        raise RiskReject(f"Tahmini kayıp {money(loss)} > risk limiti {g(cfg.risk_per_trade_usdt)}")

    liq = liquidation_estimate(side, entry, cfg.leverage, cfg.maint_margin_rate)
    liq_dist = abs(entry - liq)
    if abs(entry - sl) >= 0.7 * liq_dist:
        raise RiskReject(
            f"SL ({px(sl)}) likidasyona ({px(liq)}) çok yakın; stop likidasyondan önce çalışmayabilir"
        )

    return SizePlan(
        qty=qty,
        contract_size=contract_size,
        entry=entry,
        sl=sl,
        tp=tp,
        notional=notional,
        margin=notional / cfg.leverage,
        loss_at_sl=loss,
        liq_est=liq,
        capped_by_leverage=capped,
    )


def size_fixed(
    cfg: Settings,
    side: str,
    entry: float,
    contract_size: float,
    amount_to_precision: Callable[[float], float],
    min_amount: Optional[float],
    min_cost: Optional[float],
    free_balance: Optional[float],
) -> SizePlan:
    """Kullanici semasi: FIXED_MARGIN_USDT x LEVERAGE nominal; stopta net SL_LOSS_USDT zarar, hedefte marjinin net
    %TP_ROI_PCT'si kar. Bakiye yetmezse nominal kuculur ama dolar tutarlari ayni kalir (stop ve hedef uzaklasir)."""
    if entry <= 0 or contract_size <= 0:
        raise RiskReject("Geçersiz fiyat/kontrat verisi")
    slf, tpf = cfg.fixed_fracs()
    if slf <= 0:
        raise RiskReject("Stop mesafesi komisyondan küçük")
    target = cfg.fixed_margin_usdt * cfg.leverage
    capped = False
    if free_balance is not None and target > free_balance * cfg.leverage * 0.97:
        target = free_balance * cfg.leverage * 0.97
        capped = True
    try:
        qty = float(amount_to_precision(target / (entry * contract_size)))
    except Exception:  # noqa: BLE001
        qty = 0.0
    if qty <= 0 or math.isnan(qty):
        raise RiskReject(f"Bakiye/hassasiyet nedeniyle miktar 0 (hedef nominal {money(target)} USDT)")
    notional = qty * contract_size * entry
    if min_amount is not None and qty < min_amount:
        raise RiskReject(f"Miktar {qty_txt(qty)} < borsa min {qty_txt(min_amount)}")
    if min_cost is not None and notional < min_cost:
        raise RiskReject(f"Nominal {money(notional)} USDT < borsa min {g(min_cost)} USDT")
    # Stop/hedef GERCEK nominale gore: net zarar tam SL_LOSS_USDT, net kar en az
    # FIXED_MARGIN_USDT * TP_ROI_PCT (bakiye/komisyon nedeniyle nominal biraz kucuk olsa bile)
    cost = notional * (2 * cfg.fee_rate + cfg.slippage_pct / 100)
    slf = (cfg.sl_loss_usdt - cost) / notional
    tpf = fixed_tp_frac(cfg, notional)
    if slf <= 0:
        raise RiskReject("Nominal çok küçük: stop komisyonun içinde kalıyor")
    d = 1 if side == "long" else -1
    sl = entry * (1 - d * slf)
    tp = entry * (1 + d * tpf)
    loss = notional * slf + cost
    liq = liquidation_estimate(side, entry, cfg.leverage, cfg.maint_margin_rate)
    if abs(entry - sl) >= 0.7 * abs(entry - liq):
        raise RiskReject("Stop likidasyona çok yakın")
    return SizePlan(qty=qty, contract_size=contract_size, entry=entry, sl=sl, tp=tp, notional=notional,
                    margin=notional / cfg.leverage, loss_at_sl=loss, liq_est=liq, capped_by_leverage=capped)


def fixed_tp_frac(cfg, notional: float) -> float:
    """Sabit sema hedef fiyat orani: net kar = FIXED_MARGIN_USDT * TP_ROI_PCT/100 (komisyon+kayma dahil).
    Yeni islem (size_fixed) ve acik pozisyon hedef guncellemesi (Engine.retarget_open_tps) ayni formul."""
    cost = notional * (2 * cfg.fee_rate + cfg.slippage_pct / 100)
    return (cfg.fixed_margin_usdt * cfg.tp_roi_pct / 100 + cost) / notional


def implied_tp_roi(cfg, t) -> float:
    """Kayitli hedef fiyatin karsiligi olan net ROI (%) — hedef ayari bilinmeyen eski islemler icin."""
    cost = t.notional_usdt * (2 * cfg.fee_rate + cfg.slippage_pct / 100)
    return (abs(t.tp - t.entry_price) * t.base_qty - cost) / cfg.fixed_margin_usdt * 100


def realized_pnl(side: str, entry: float, exit_: float, base_qty: float, fee_rate: float) -> tuple:
    """(net_pnl, fees). Komisyon her iki bacak icin nominal uzerinden."""
    direction = 1 if side == "long" else -1
    gross = direction * (exit_ - entry) * base_qty
    fees = (entry * base_qty + exit_ * base_qty) * fee_rate
    return gross - fees, fees


def utc_day_start_ms(now_ms: Optional[int] = None) -> int:
    now = datetime.fromtimestamp((now_ms or time.time() * 1000) / 1000, tz=timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(start.timestamp() * 1000)


@dataclass
class GuardState:
    allowed: bool
    reason: str = ""


def check_guards(
    cfg: Settings, closed_today: List[Trade], recent_closed: List[Trade], equity: Optional[float], paused: bool
) -> GuardState:
    if paused:
        return GuardState(False, "Bot duraklatıldı (/devam ile sürdürün)")
    if equity is not None and equity < cfg.min_equity_usdt:
        return GuardState(
            False, f"Bakiye {money(equity)} < MIN_EQUITY_USDT {g(cfg.min_equity_usdt)}: işlem durduruldu"
        )
    from .views import day_pnl as _day_pnl, loss_streak  # panel ile ayni hesap (P4)
    day_pnl = _day_pnl(closed_today)
    if day_pnl <= -cfg.max_daily_loss_usdt:
        return GuardState(False, f"Günlük kayıp limiti doldu ({money(day_pnl)} USDT). Türkiye saatiyle 03:00'te sıfırlanır")
    streak = loss_streak(recent_closed)
    if streak >= cfg.max_consecutive_losses:
        return GuardState(False, f"Üst üste {streak} kayıp: bot otomatik duraklatıldı (/devam)")
    return GuardState(True)

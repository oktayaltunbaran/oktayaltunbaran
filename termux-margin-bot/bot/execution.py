"""Emir yurutme: PaperBroker (simulasyon) ve LiveBroker (ccxt, gercek emir).

LiveBroker guvenlik ilkeleri
----------------------------
1. Tek yonlu (one-way / net) pozisyon modu, IZOLE marjin, sabit kaldirac.
2. Giristen hemen sonra pozisyon borsadan okunur; GERCEK giris fiyati,
   miktar, likidasyon fiyati ve marjin modu dogrulanir.
3. Stop-loss BORSADA (sunucu tarafli, reduceOnly, mark fiyat tetikli) durur.
   Telefon kapansa / Termux oldurulse bile stop calisir.
4. Stop-loss konamazsa pozisyon DERHAL piyasa emriyle kapatilir: korumasiz
   (naked) pozisyon asla birakilmaz.
5. Stop tasima (breakeven): once YENI stop konur, sonra eskisi iptal edilir;
   arada korumasiz an olmaz. Ikisi de reduceOnly oldugundan cift tetiklenme
   ters pozisyon acamaz.
6. Pozisyon kapaninca kalan tetik (SL/TP) emirleri temizlenir (yetim emir yok).
"""

from __future__ import annotations

import logging
import time
import secrets
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import ccxt

from .config import Settings
from .exchanges import MarketData, make_client, perp_symbol
from .risk import SizePlan, realized_pnl
from .storage import Trade

log = logging.getLogger("bot.execution")


class ExecutionError(Exception):
    pass


class UnprotectedPosition(ExecutionError):
    """Giris yapildi ama pozisyon ne guvenle korunabildi ne de kapatilabildi. `res` = open_position sonucu:
    motor islemi KAYDEDER (meta.must_close) ve izleme kapanana kadar her turda yeniden dener."""

    def __init__(self, msg: str, res: Dict[str, Any]):
        super().__init__(msg)
        self.res = res


@dataclass
class MarketInfo:
    symbol: str  # perp birlesik sembol
    contract_size: float
    min_amount: Optional[float]
    min_cost: Optional[float]
    ex: ccxt.Exchange

    def amount_to_precision(self, x: float) -> float:
        return float(self.ex.amount_to_precision(self.symbol, x))

    def price_to_precision(self, x: float) -> float:
        return float(self.ex.price_to_precision(self.symbol, x))


@dataclass
class PositionStatus:
    open: bool
    mark: Optional[float] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    fees: Optional[float] = None
    notes: List[str] = field(default_factory=list)  # kullaniciya bildirilecek olaylar


def _market_info(ex: ccxt.Exchange, symbol: str) -> MarketInfo:
    psym = perp_symbol(symbol)
    if ex.markets is None:
        ex.load_markets()
    m = ex.market(psym)
    if not m.get("active", True):
        raise ExecutionError(f"{psym} borsada aktif değil")
    if not m.get("linear"):
        raise ExecutionError(f"{psym} doğrusal (USDT-M) kontrat değil")
    lim = m.get("limits") or {}
    return MarketInfo(
        symbol=psym,
        contract_size=float(m.get("contractSize") or 1.0),
        min_amount=(lim.get("amount") or {}).get("min"),
        min_cost=(lim.get("cost") or {}).get("min"),
        ex=ex,
    )


def _exit_reason(t: Trade, exit_price: float) -> str:
    if t.tp > 0 and abs(exit_price - t.tp) < abs(exit_price - t.sl):
        return "TP"
    if t.breakeven_done:
        return "BE"
    return "IZ-STOP" if t.tp <= 0 and t.sl != t.initial_sl else "SL"


# ============================================================== PAPER
def reset_paper_equity(st, new: float) -> str:
    """Simulasyon bakiyesini yeni degerden baslat (acik pozisyon kontrolu cagirana aittir)."""
    prev = float(st.get("paper_equity", new))
    st.set("paper_equity", float(new))
    st.set("paper_start", float(new))
    st.set("paper_reset_at", int(time.time() * 1000))
    st.log_signal("-", None, "paper_reset", {"from": prev, "to": float(new)})
    return f"Simülasyon bakiyesi {prev:.2f} -> {float(new):g} USDT olarak yeniden başlatıldı."


# Baslangici kaydetmeyen eski surumlerin tek degeri (varsayilan 3000'e cekilmeden once)
LEGACY_PAPER_START = 30.0

class PaperBroker:
    """Gercek piyasa verisiyle simulasyon. 1 dakikalik mumlarla SL/TP fitil
    kontrolu yapar; ayni dakikada ikisi de degdiyse KOTUMSER varsayim (SL)."""

    mode = "paper"

    def __init__(self, cfg: Settings, md: MarketData, storage):
        self.cfg = cfg
        self.md = md
        self.ex = md.swap[cfg.exec_exchange]
        self.storage = storage
        self.venue_of = lambda symbol: cfg.exec_exchange  # Engine coklu borsa tablosunu baglar
        self.reset_note: Optional[str] = None
        self.reset_pending = False
        self._sync_start_equity()

    def apply_pending_reset(self) -> Optional[str]:
        """Acik pozisyon yuzunden ertelenen bakiye degisikligini, pozisyonlar kapaninca uygula."""
        if not self.reset_pending:
            return None
        self.reset_note = None
        self._sync_start_equity()
        return None if self.reset_pending else self.reset_note

    def _sync_start_equity(self) -> None:
        """PAPER_START_EQUITY degistiyse simulasyon bakiyesini yeni degerden baslat.
        Acik simulasyon pozisyonu varken DOKUNULMAZ (bir sonraki acilista tekrar denenir)."""
        st, new = self.storage, float(self.cfg.paper_start_equity)
        if st.get("paper_equity") is None:
            st.set("paper_equity", new)
            st.set("paper_start", new)
            return
        raw = st.get("paper_start")
        # Eski surumler baslangici kaydetmezdi; o zamanlar tek deger varsayilandi (30)
        old = float(raw) if raw is not None else LEGACY_PAPER_START
        if old == new:
            if raw is None:
                st.set("paper_start", new)
            return
        if any(t.mode == "paper" for t in st.open_trades()):
            self.reset_pending = True
            self.reset_note = (f"PAPER_START_EQUITY {new:g} oldu ama açık simülasyon pozisyonu var; "
                               "bakiye bu pozisyon kapanınca otomatik olarak yeniden başlatılacak.")
            return
        self.reset_pending = False
        self.reset_note = reset_paper_equity(st, new)

    @property
    def name(self) -> str:
        return f"{self.cfg.exec_exchange} (paper)"

    def ex_for(self, symbol: str):
        ex = self.md.swap.get(self.venue_of(symbol)) or self.ex
        self.md._ensure(ex)
        return ex

    def prepare(self, symbol: str) -> None:
        self.ex_for(symbol)

    def market_info(self, symbol: str) -> MarketInfo:
        return _market_info(self.ex_for(symbol), symbol)

    def equity(self) -> float:
        return float(self.storage.get("paper_equity", self.cfg.paper_start_equity))

    def free_balance(self) -> float:
        used = sum(t.notional_usdt / self.cfg.leverage for t in self.storage.open_trades() if t.mode == "paper")
        return self.equity() - used

    def last_price(self, symbol: str) -> float:
        return float(self.ex_for(symbol).fetch_ticker(perp_symbol(symbol))["last"])

    def open_position(self, symbol: str, side: str, plan: SizePlan, sl_dist: float, tp_dist: float) -> Dict[str, Any]:
        px = self.last_price(symbol)
        slip = self.cfg.slippage_pct / 100
        entry = px * (1 + slip) if side == "long" else px * (1 - slip)
        d = 1 if side == "long" else -1
        mi = self.market_info(symbol)
        return {
            "entry": entry,
            "qty": plan.qty,
            "sl": mi.price_to_precision(entry - d * sl_dist),
            "tp": mi.price_to_precision(entry + d * tp_dist) if tp_dist > 0 else 0.0,
            "liq": plan.liq_est,
            "sl_order_id": "paper-sl",
            "tp_order_id": "paper-tp" if tp_dist > 0 else None,
        }

    def check(self, t: Trade) -> PositionStatus:
        psym = perp_symbol(t.symbol)
        since = int(t.meta.get("paper_checked_ms", t.opened_at))
        ex = self.md.swap.get(t.exchange) or self.ex_for(t.symbol)  # pozisyonun acildigi borsa
        candles = ex.fetch_ohlcv(psym, "1m", since=since, limit=500)
        for c in candles:
            # Giris dakikasi (giristen onceki fiyatlari da icerir) ve oncesi atlanir
            if c[0] < t.opened_at:
                continue
            hi, lo = float(c[2]), float(c[3])
            sl = self._stop_at(t, int(c[0]))
            hit_sl = lo <= sl if t.side == "long" else hi >= sl
            # Hedef sonradan guncellendiyse (retarget) yeni hedef yalniz degisiklik dakikasindan SONRAKI mumlara
            # uygulanir; oncesi eski hedefle degerlendirilir (geriye donuk kar yok).
            tp = t.tp if c[0] >= int(t.meta.get("tp_since_ms", 0)) else float(t.meta.get("tp_prev", t.tp))
            hit_tp = tp > 0 and (hi >= tp if t.side == "long" else lo <= tp)
            if hit_sl:  # kotumser: ayni mumda ikisi de varsa SL
                slip = self.cfg.slippage_pct / 100
                ex_px = sl * (1 - slip) if t.side == "long" else sl * (1 + slip)
                reason = _exit_reason(t, sl) if sl == t.sl else (
                    "IZ-STOP" if t.tp <= 0 and sl != t.initial_sl else "SL")
                return PositionStatus(False, exit_price=ex_px, exit_reason=reason)
            if hit_tp:
                return PositionStatus(False, exit_price=tp, exit_reason="TP")
        # Son (henuz kapanmamis olabilecek) dakikayi bir sonraki turda yeniden tara;
        # 500 mumdan fazla birikmisse kaldigi yerden devam eder (veri atlanmaz).
        if len(candles) >= 2:
            t.meta["paper_checked_ms"] = done = max(since, int(candles[-1][0]))
            if t.meta.get("sl_moves"):  # taranmis donemin tasimalari artik gerekmez
                t.meta["sl_moves"] = [m for m in t.meta["sl_moves"] if m[0] > done]
        mark = float(candles[-1][4]) if candles else self.last_price(t.symbol)
        return PositionStatus(True, mark=mark)

    @staticmethod
    def _stop_at(t: Trade, candle_ms: int) -> float:
        """O dakikanin basinda gecerli olan stop. Yeni stop yalniz tasindiktan SONRA baslayan mumlara uygulanir
        (hedefteki tp_since_ms ile ayni kural); once'ki mumlar o anki stopla degerlendirilir."""
        for ts, old in t.meta.get("sl_moves") or []:
            if candle_ms < ts:
                return float(old)
        return t.sl

    def move_stop(self, t: Trade, new_sl: float) -> str:
        t.meta.setdefault("sl_moves", []).append([int(time.time() * 1000), t.sl])
        return "paper-sl"

    def retarget_tp(self, t: Trade, new_tp: float) -> Optional[str]:
        """Simulasyon: yeni hedef su andan itibaren gecerli (oncesi eski hedefle, bkz. check)."""
        t.meta["tp_prev"], t.meta["tp_since_ms"] = t.tp, int(time.time() * 1000)
        t.tp = new_tp
        return None

    def close_position(self, t: Trade) -> PositionStatus:
        """Piyasadan kapat. Son izlemeden sonraki dakikalarda stop/hedef zaten calistiysa sonuc odur: gercek borsada
        pozisyon o anda kapanmis olurdu. 1 dk mumlari alinamazsa kapatma yine yapilir."""
        try:
            seen = None
            while t.meta.get("paper_checked_ms", 0) != seen:  # 500 mumluk sayfa: uzun kapali kalmada birkac kez
                seen = t.meta.get("paper_checked_ms", 0)
                st = self.check(t)
                if not st.open:
                    return st
                if time.time() * 1000 - t.meta.get("paper_checked_ms", 0) < 10 * 60_000:
                    break
        except Exception as e:  # noqa: BLE001
            log.warning("kapatma oncesi stop kontrolu %s: %s", t.symbol, e)
        px = self.last_price(t.symbol)
        slip = self.cfg.slippage_pct / 100
        ex_px = px * (1 - slip) if t.side == "long" else px * (1 + slip)
        return PositionStatus(False, exit_price=ex_px, exit_reason="MANUEL")

    def on_closed(self, t: Trade) -> None:
        self.storage.set("paper_equity", self.equity() + (t.pnl_usdt or 0.0))

    def fee_for(self, t: Trade, exit_price: float) -> tuple:
        return realized_pnl(t.side, t.entry_price, exit_price, t.base_qty, self.cfg.fee_rate)


# ============================================================== LIVE
_BENIGN = (
    "no need to change",  # binance -4046/-4059
    "not modified",  # bybit 110043/110025/110026
    "-4046",
    "-4059",
    "110025",
    "110026",
    "110043",
    "59000",  # okx: ayar zaten ayni / degistirilemez durumda
)


_IMMEDIATE = ("-2021", "immediately trigger", "110092", "110093", "51277", "51278", "51279")


def _immediate_trigger(e: Exception) -> bool:
    """Stop/hedef fiyati zaten gecilmis: emir 'hemen tetiklenir' diye reddedildi."""
    s = str(e).lower()
    return any(x in s for x in _IMMEDIATE)


def _benign(e: Exception) -> bool:
    s = str(e).lower()
    return any(b in s for b in _BENIGN)


class VaultLocked(RuntimeError):
    pass


class LockedBroker:
    """Canli mod, kasa henuz acilmadi: borsa cagrilari anahtar olmadan yapilamaz.
    Acik pozisyonlarin stoplari borsada durur; kasa acilinca LiveBroker ile degistirilir."""
    mode = "live"

    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.exname = cfg.exec_exchange

    @property
    def name(self) -> str:
        return f"{self.exname} (kasa kilitli)"

    def __getattr__(self, item):
        if item.startswith("__"):
            raise AttributeError(item)
        raise VaultLocked("Kasa kilitli: borsa işlemi için panelden (Sistem → Kasa) kilidi açın")


class LiveBroker:
    mode = "live"

    def __init__(self, cfg: Settings, storage):
        self.cfg = cfg
        self.storage = storage
        self.exname = cfg.exec_exchange
        self.ex = make_client(self.exname, "swap", cfg.keys.get(self.exname), testnet=cfg.use_testnet)
        self._prepared: Dict[str, bool] = {}
        self.hedged = False  # OKX long/short modunda kalirsa True

    @property
    def name(self) -> str:
        return f"{self.exname}{' (demo)' if self.cfg.use_testnet else ''}"

    # ---------- hazirlik ----------
    def withdraw_enabled(self) -> Optional[bool]:
        """Anahtarda CEKIM izni var mi? True/False; dogrulanamazsa None.
        Bot cekim yapmaz; izin varsa anahtar calinirsa bakiye bosaltilabilir."""
        try:
            if self.exname == "binance":
                r = self.ex.sapi_get_account_apirestrictions()
                return bool((r or {}).get("enableWithdrawals"))
            if self.exname == "bybit":
                r = self.ex.private_get_v5_user_query_api()
                perms = ((r or {}).get("result") or {}).get("permissions") or {}
                return any("Withdraw" in (v or []) for v in perms.values())
            if self.exname == "okx":
                r = self.ex.private_get_account_config()
                perm = ((((r or {}).get("data") or [{}])[0]) or {}).get("perm", "")
                return "withdraw" in [x.strip() for x in str(perm).split(",")]
        except Exception as e:  # noqa: BLE001
            log.warning("cekim izni dogrulanamadi: %s", e)
        return None

    def self_test(self) -> str:
        """Anahtar ve izin dogrulamasi (baslangicta)."""
        self.ex.load_markets()
        bal = self.free_balance()
        return f"{self.name}: bağlantı OK, serbest USDT = {bal:.2f}"

    def prepare(self, symbol: str) -> None:
        psym = perp_symbol(symbol)
        if self._prepared.get(psym):
            return
        if self.ex.markets is None:
            self.ex.load_markets()
        ex = self.ex
        # 1) tek yonlu pozisyon modu
        try:
            if self.exname == "bybit":
                ex.set_position_mode(False, psym)
            else:
                ex.set_position_mode(False)
        except Exception as e:  # noqa: BLE001
            if not _benign(e):
                log.warning("set_position_mode: %s", e)
                if self.exname == "okx":
                    self.hedged = self._okx_is_hedged()
        # 2) izole marjin
        if self.exname in ("binance", "bybit"):
            try:
                if self.exname == "bybit":
                    ex.set_margin_mode("isolated", psym, {"leverage": self.cfg.leverage})
                else:
                    ex.set_margin_mode("isolated", psym)
            except Exception as e:  # noqa: BLE001
                if not _benign(e):
                    log.warning("set_margin_mode: %s", e)
        # 3) kaldirac
        try:
            if self.exname == "okx":
                sides = ["long", "short"] if self.hedged else ["net"]
                for ps in sides:
                    ex.set_leverage(self.cfg.leverage, psym, {"marginMode": "isolated", "posSide": ps})
            else:
                ex.set_leverage(self.cfg.leverage, psym)
        except Exception as e:  # noqa: BLE001
            if not _benign(e):
                raise ExecutionError(f"Kaldıraç ayarlanamadı: {e}") from e
        self._prepared[psym] = True

    def _okx_is_hedged(self) -> bool:
        try:
            r = self.ex.privateGetAccountConfig()
            mode = r["data"][0].get("posMode", "net_mode")
            return mode == "long_short_mode"
        except Exception as e:  # noqa: BLE001
            log.warning("OKX posMode okunamadi: %s", e)
            return False

    def market_info(self, symbol: str) -> MarketInfo:
        return _market_info(self.ex, symbol)

    # ---------- hesap ----------
    def free_balance(self) -> float:
        b = self.ex.fetch_balance()
        return float((b.get("free") or {}).get("USDT") or 0.0)

    def equity(self) -> float:
        b = self.ex.fetch_balance()
        return float((b.get("total") or {}).get("USDT") or 0.0)

    def last_price(self, symbol: str) -> float:
        return float(self.ex.fetch_ticker(perp_symbol(symbol))["last"])

    def _order_params(self, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        p: Dict[str, Any] = {}
        if self.exname == "okx":
            p["marginMode"] = "isolated"
            if self.hedged:
                p["hedged"] = True
        if extra:
            p.update(extra)
        return p

    def _fetch_position(self, psym: str, side: str) -> Optional[Dict[str, Any]]:
        for p in self.ex.fetch_positions([psym]):
            if p.get("symbol") != psym:
                continue
            c = float(p.get("contracts") or 0.0)
            if c <= 0:
                continue
            pside = p.get("side")
            if pside in (None, side):
                return p
        return None

    def _place_stop(self, psym: str, side: str, qty: float, sl: float) -> str:
        close_side = "sell" if side == "long" else "buy"
        extra: Dict[str, Any] = {"stopLossPrice": sl, "reduceOnly": True}
        if self.exname == "binance":
            extra["workingType"] = "MARK_PRICE"
        elif self.exname == "bybit":
            extra["triggerBy"] = "MarkPrice"
        elif self.exname == "okx":
            extra["slTriggerPxType"] = "mark"
        o = self.ex.create_order(psym, "market", close_side, qty, None, self._order_params(extra))
        return str(o["id"])

    def _place_tp(self, psym: str, side: str, qty: float, tp: float) -> str:
        close_side = "sell" if side == "long" else "buy"
        extra: Dict[str, Any] = {"takeProfitPrice": tp, "reduceOnly": True}
        o = self.ex.create_order(psym, "market", close_side, qty, None, self._order_params(extra))
        return str(o["id"])

    def retarget_tp(self, t: Trade, new_tp: float) -> Optional[str]:
        """Canli: once yeni hedef emri kurulur, basariliysa eskisi iptal edilir (pozisyon hedefsiz kalmaz).
        Fiyat yeni hedefi zaten gecmisse eski emir iptal edilir ve stop bekcisi bir sonraki turda kari alir.
        Baska hata: istisna; eski hedef ve emri aynen kalir."""
        psym = perp_symbol(t.symbol)
        old_id = t.tp_order_id
        try:
            new_id = self._place_tp(psym, t.side, float(t.qty), new_tp)
        except Exception as e:  # noqa: BLE001
            if not _immediate_trigger(e):
                raise
            self._cancel(psym, old_id)
            t.tp, t.tp_order_id = new_tp, None
            return "fiyat yeni hedefi geçmiş; stop bekçisi bir sonraki turda kârı alır"
        self._cancel(psym, old_id)
        t.tp, t.tp_order_id = new_tp, new_id
        return None

    def _cancel(self, psym: str, order_id: Optional[str]) -> None:
        if not order_id:
            return
        # Binance/OKX: tetik emirleri ayri (algo) endpoint'te -> trigger=True sart.
        # Bybit linear: kosullu emir normal id ile iptal edilir; ekstra parametre
        # ham istege eklenecegi icin gonderilmez.
        params = {} if self.exname == "bybit" else {"trigger": True}
        try:
            self.ex.cancel_order(order_id, psym, params)
        except ccxt.OrderNotFound:
            pass
        except Exception as e:  # noqa: BLE001
            log.warning("iptal %s %s: %s", psym, order_id, e)

    def cleanup_orders(self, psym: str) -> int:
        """Semboldeki tum acik tetik (SL/TP) emirlerini iptal eder."""
        params: Dict[str, Any] = {"trigger": True}
        if self.exname == "okx":
            params["ordType"] = "conditional"
        n = 0
        try:
            for o in self.ex.fetch_open_orders(psym, None, None, params):
                self._cancel(psym, str(o["id"]))
                n += 1
        except Exception as e:  # noqa: BLE001
            log.warning("cleanup %s: %s", psym, e)
        return n

    def _market_close(self, psym: str, side: str, qty: float) -> Dict[str, Any]:
        close_side = "sell" if side == "long" else "buy"
        return self.ex.create_order(psym, "market", close_side, qty, None, self._order_params({"reduceOnly": True}))

    # ---------- giris ----------
    def open_position(self, symbol: str, side: str, plan: SizePlan, sl_dist: float, tp_dist: float) -> Dict[str, Any]:
        psym = perp_symbol(symbol)
        self.prepare(symbol)
        mi = self.market_info(symbol)
        if self._fetch_position(psym, side) is not None or self._fetch_position(psym, "short" if side == "long" else "long"):
            raise ExecutionError(f"{psym} için borsada zaten açık pozisyon var; bot üst üste binmez")
        self.cleanup_orders(psym)  # eski yetim tetik emirleri

        order_side = "buy" if side == "long" else "sell"
        cid = "mb" + secrets.token_hex(8)  # izlenebilir, borsaya ozgu sinirlara uygun (<=32 alfanumerik)
        try:
            order = self.ex.create_order(psym, "market", order_side, plan.qty, None,
                                         self._order_params({"clientOrderId": cid}))
        except (ccxt.NetworkError, ccxt.RequestTimeout) as e:
            # Emir borsaya ulasmis olabilir: KORUMASIZ pozisyon birakmamak icin pozisyonu ara,
            # ASLA kor bir sekilde yeniden gonderme (cift giris riski).
            log.error("Giris emrinde ag hatasi (%s); pozisyon kontrol ediliyor (cid=%s)", e, cid)
            order = {"id": None, "clientOrderId": cid}
            if not any(self._fetch_position(psym, side) is not None for _ in self._retry_sleep(6, 1.5)):
                raise ExecutionError(f"Giriş emri belirsiz sonuçlandı ve pozisyon bulunamadı ({cid}). Borsayı kontrol edin.") from e
        log.info("Giris emri: %s %s %s qty=%s id=%s cid=%s", self.exname, psym, order_side, plan.qty, order.get("id"), cid)

        pos = None
        for _ in range(8):
            time.sleep(1.0)
            try:
                pos = self._fetch_position(psym, side)
            except Exception as e:  # noqa: BLE001 - emir gitti: okuma hatasi girisi yarida birakmasin (stop konmali)
                log.warning("giris sonrasi pozisyon okunamadi: %s", e)
                continue
            if pos is not None:
                break
        if pos is None:
            raise ExecutionError("Emir gönderildi ama pozisyon görünmüyor! Borsayı elle kontrol edin.")

        qty = float(pos["contracts"])
        entry = float(pos.get("entryPrice") or order.get("average") or plan.entry)
        liq = pos.get("liquidationPrice")
        liq = float(liq) if liq else None
        mmode = (pos.get("marginMode") or "").lower()
        d = 1 if side == "long" else -1
        sl = mi.price_to_precision(entry - d * sl_dist)
        tp = mi.price_to_precision(entry + d * tp_dist) if tp_dist > 0 else 0.0

        problems: List[str] = []
        if self.cfg.require_isolated and mmode and mmode != "isolated":
            problems.append(f"marjin modu '{mmode}' (izole bekleniyordu)")
        if liq:
            if (side == "long" and not liq < sl) or (side == "short" and not liq > sl):
                problems.append(f"likidasyon {liq} stop {sl}'in önünde")
            elif abs(entry - sl) >= 0.7 * abs(entry - liq):
                problems.append(f"stop likidasyona çok yakın (liq {liq})")
        res = {"entry": entry, "qty": qty, "sl": sl, "tp": tp, "liq": liq, "sl_order_id": None, "tp_order_id": None}
        if problems:
            err = self._emergency_close(psym, side, qty)
            if err is not None:
                try:  # kapatilamadi: hic degilse stop konsun
                    res["sl_order_id"] = self._place_stop(psym, side, qty, sl)
                except Exception as e:  # noqa: BLE001
                    log.error("guvensiz pozisyona stop konamadi: %s", e)
                raise UnprotectedPosition("Pozisyon güvenlik kontrolünden geçemedi (" + "; ".join(problems)
                                          + f") ve KAPATILAMADI: {err}", res)
            raise ExecutionError("Pozisyon güvenlik kontrolünden geçemedi ve kapatıldı: " + "; ".join(problems))

        sl_id = None
        last_err: Optional[Exception] = None
        for attempt in range(3):
            try:
                sl_id = self._place_stop(psym, side, qty, sl)
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
                log.error("SL denemesi %d basarisiz: %s", attempt + 1, e)
                if _immediate_trigger(e):
                    break  # fiyat stopu zaten gecti: beklemeden kapat
                time.sleep(1.5)
        if sl_id is None:
            err = self._emergency_close(psym, side, qty)
            if err is not None:
                raise UnprotectedPosition(f"Stop-loss konamadı ({last_err}) ve pozisyon KAPATILAMADI: {err}", res)
            raise ExecutionError(f"Stop-loss konamadı, pozisyon kapatıldı: {last_err}")

        tp_id = None
        if tp > 0:
            try:
                tp_id = self._place_tp(psym, side, qty, tp)
            except Exception as e:  # noqa: BLE001
                log.error("TP konamadi (SL aktif, izlemede tekrar denenecek): %s", e)

        return {**res, "sl_order_id": sl_id, "tp_order_id": tp_id}

    @staticmethod
    def _retry_sleep(n: int, delay: float):
        for _ in range(n):
            time.sleep(delay)
            yield None

    def _flatten(self, psym: str, side: str, qty: float) -> Optional[str]:
        """reduceOnly piyasa emriyle kapatir; SL/TP emirlerini ancak borsa pozisyonun kapandigini gosterince siler.
        None = kapandi; metin = kapanmadi (neden) ve koruma emirlerine DOKUNULMADI."""
        err: Optional[Exception] = None
        try:
            o = self._market_close(psym, side, qty)
            log.info("Kapatma emri %s %s", psym, o.get("id"))
        except Exception as e:  # noqa: BLE001
            err = e
        # Ag hatasinda emir yine de ulasmis olabilir: sonucu emirden degil pozisyondan oku.
        tries = 4 if err is None or isinstance(err, ccxt.NetworkError) else 1
        for _ in self._retry_sleep(tries, 1.0):
            try:
                if self._fetch_position(psym, side) is None:
                    self.cleanup_orders(psym)
                    return None
            except Exception as e:  # noqa: BLE001 - okunamadi: "kapandi" sayilmaz
                err = err or e
        return f"{type(err).__name__}: {str(err)[:150]}" if err else "emir gönderildi ama pozisyon borsada hâlâ açık"

    def _emergency_close(self, psym: str, side: str, qty: float) -> Optional[str]:
        """_flatten; basarisizsa neden metni doner (cagiran 'kapatildi' DEMEZ)."""
        err = self._flatten(psym, side, qty)
        if err is not None:
            log.critical("ACIL KAPATMA BASARISIZ %s: %s", psym, err)
        return err

    CLOSE_ALARM_SEC = 600

    def _close_failed(self, t: Trade, notes: List[str], why: str) -> None:
        """Kapatilamayan pozisyon: islem acik kalir, sonraki izlemede hemen yeniden denenir; uyari en sik 10 dk'da bir."""
        t.meta["guard_ts"] = 0
        now = time.time()
        if now - float(t.meta.get("close_alarm_ts", 0)) >= self.CLOSE_ALARM_SEC:
            t.meta["close_alarm_ts"] = now
            notes.append(f"🚨🚨 {t.symbol}: pozisyon KAPATILAMADI ({why}). Bot denemeye devam ediyor; "
                         "borsa uygulamasından elle kontrol edin!")

    def _guard_closed(self, psym: str, t: Trade, reason: str) -> PositionStatus:
        exit_px, fees = self._exit_from_fills(psym, t)
        return PositionStatus(False, exit_price=exit_px or self.last_price(t.symbol), exit_reason=reason, fees=fees)

    # ---------- izleme ----------
    def check(self, t: Trade) -> PositionStatus:
        psym = perp_symbol(t.symbol)
        pos = self._fetch_position(psym, t.side)
        if pos is not None:
            notes: List[str] = []
            now = time.time()
            if t.meta.get("must_close"):  # acilista guvensiz bulundu, kapatilamamisti: kapanana kadar dene
                err = self._emergency_close(psym, t.side, float(pos["contracts"]))
                if err is None:
                    done = self._guard_closed(psym, t, "KORUMA")
                    done.notes = [f"✅ {t.symbol}: güvensiz pozisyon sonunda kapatıldı"]
                    return done
                self._close_failed(t, notes, err)
            if now - float(t.meta.get("guard_ts", 0)) >= self.guard_interval_sec:
                t.meta["guard_ts"] = now
                closed = self._ensure_protection(t, pos, notes)
                if closed is not None:
                    closed.notes = notes
                    return closed
            mark = pos.get("markPrice")
            return PositionStatus(True, mark=float(mark) if mark else None, notes=notes)
        # Pozisyon kapanmis -> cikis fiyatini islemlerden bul
        exit_px, fees = self._exit_from_fills(psym, t)
        self.cleanup_orders(psym)
        if exit_px is None:
            exit_px = self.last_price(t.symbol)
        return PositionStatus(False, exit_price=exit_px, exit_reason=_exit_reason(t, exit_px), fees=fees)

    guard_interval_sec = 60

    @staticmethod
    def _order_trigger(o: Dict[str, Any]) -> Optional[float]:
        for k in ("stopLossPrice", "takeProfitPrice", "triggerPrice", "stopPrice"):
            v = o.get(k)
            if v:
                try:
                    return float(v)
                except (TypeError, ValueError):
                    pass
        return None

    def _open_triggers(self, psym: str) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {"trigger": True}
        if self.exname == "okx":
            params["ordType"] = "conditional"
        return self.ex.fetch_open_orders(psym, None, None, params)

    def _ensure_protection(self, t: Trade, pos: Dict[str, Any], notes: List[str]) -> Optional[PositionStatus]:
        """Stop bekcisi (Freqtrade stoploss_on_exchange benzeri): borsada SL (ve varsa TP)
        emri duruyor mu? Yoksa/yanlissa yeniden kur; SL kurulamiyorsa pozisyonu kapat.
        Emir listesi alinamazsa HICBIR sey yapma (eksik veri = 'emir yok' demek degildir)."""
        psym = perp_symbol(t.symbol)
        try:
            orders = self._open_triggers(psym)
        except Exception as e:  # noqa: BLE001
            log.warning("stop bekcisi: emirler okunamadi (%s); bu tur atlandi", e)
            return None
        qty = float(pos["contracts"])
        by_id = {str(o.get("id")): o for o in orders}

        def _find(order_id: Optional[str], price: float) -> Optional[str]:
            if order_id and str(order_id) in by_id:
                return str(order_id)
            for o in orders:  # kimlik degismis olabilir (or. elle yeniden kuruldu): fiyata gore eslestir
                trig = self._order_trigger(o)
                if trig and abs(trig - price) <= price * 0.001:
                    return str(o.get("id"))
            return None

        sl_id = _find(t.sl_order_id, t.sl)
        if sl_id is not None:
            t.sl_order_id = sl_id
        else:
            placed, last = False, None
            for _ in range(2):
                try:
                    t.sl_order_id = self._place_stop(psym, t.side, qty, t.sl)
                    placed = True
                    notes.append(f"🛡 {t.symbol}: borsada stop bulunamadı, yeniden kuruldu ({t.sl:.6g})")
                    break
                except Exception as e:  # noqa: BLE001
                    last = e
                    if _immediate_trigger(e):
                        break
                    time.sleep(1.0)
            if not placed:
                err = self._emergency_close(psym, t.side, qty)
                if err is not None:
                    self._close_failed(t, notes, f"stop da kurulamadı: {last}; {err}")
                    return None
                notes.append(f"🚨 {t.symbol}: stop kurulamadı ({last}); pozisyon piyasadan KAPATILDI")
                return self._guard_closed(psym, t, "KORUMA")
        if t.tp > 0 and _find(t.tp_order_id, t.tp) is None:
            try:
                t.tp_order_id = self._place_tp(psym, t.side, qty, t.tp)
                notes.append(f"🎯 {t.symbol}: hedef emri yeniden kuruldu ({t.tp:.6g})")
            except Exception as e:  # noqa: BLE001
                if _immediate_trigger(e):  # fiyat hedefi zaten gecti -> kar al
                    err = self._flatten(psym, t.side, qty)
                    if err is None:
                        return self._guard_closed(psym, t, "TP")
                    self._close_failed(t, notes, f"hedef geçildi; {err}")  # stop borsada duruyor
                    return None
                log.warning("TP yeniden kurulamadi: %s", e)
        return None

    def all_positions(self) -> List[Dict[str, Any]]:
        """Hesaptaki TUM acik pozisyonlar (uzlastirma icin). Hata -> istisna (asla bos liste varsayma)."""
        out = []
        for p in self.ex.fetch_positions():
            c = float(p.get("contracts") or 0.0)
            if c > 0 and p.get("symbol"):
                out.append({"symbol": p["symbol"].split(":")[0], "side": p.get("side"), "contracts": c})
        return out

    def _exit_from_fills(self, psym: str, t: Trade):
        close_side = "sell" if t.side == "long" else "buy"
        try:
            fills = self.ex.fetch_my_trades(psym, since=t.opened_at)
        except Exception as e:  # noqa: BLE001
            log.warning("fetch_my_trades: %s", e)
            return None, None
        qty = 0.0
        val = 0.0
        fees = 0.0
        for f in fills:
            if f.get("side") != close_side or f.get("timestamp", 0) < t.opened_at:
                continue
            a = float(f.get("amount") or 0.0)
            qty += a
            val += a * float(f.get("price") or 0.0)
            fee = f.get("fee") or {}
            if fee.get("currency") in ("USDT", None) and fee.get("cost") is not None:
                fees += abs(float(fee["cost"]))
        if qty <= 0:
            return None, None
        return val / qty, fees

    def move_stop(self, t: Trade, new_sl: float) -> str:
        psym = perp_symbol(t.symbol)
        pos = self._fetch_position(psym, t.side)
        if pos is None:
            raise ExecutionError("Pozisyon yok, stop taşınmadı")
        new_sl = self.market_info(t.symbol).price_to_precision(new_sl)
        new_id = self._place_stop(psym, t.side, float(pos["contracts"]), new_sl)  # once yeni
        self._cancel(psym, t.sl_order_id)  # sonra eski
        return new_id

    def close_position(self, t: Trade) -> PositionStatus:
        psym = perp_symbol(t.symbol)
        pos = self._fetch_position(psym, t.side)
        if pos is None:
            self.cleanup_orders(psym)
        else:
            err = self._flatten(psym, t.side, float(pos["contracts"]))
            if err is not None:  # kapandi deme; islem acik, SL/TP emirleri borsada duruyor
                raise ExecutionError(f"{psym} kapatılamadı, pozisyon açık (stop emrine dokunulmadı): {err}")
        exit_px, fees = self._exit_from_fills(psym, t)
        if exit_px is None:
            exit_px = self.last_price(t.symbol)
        return PositionStatus(False, exit_price=exit_px, exit_reason="MANUEL", fees=fees)

    def on_closed(self, t: Trade) -> None:
        pass

    def fee_for(self, t: Trade, exit_price: float) -> tuple:
        return realized_pnl(t.side, t.entry_price, exit_price, t.base_qty, self.cfg.fee_rate)

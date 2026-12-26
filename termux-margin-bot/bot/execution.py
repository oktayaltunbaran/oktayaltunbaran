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
6. Tek bos pozisyon listesi "kapandi" SAYILMAZ (borsa arada yanlislikla bos donebilir). Kapanis, listede yok + kapatma
   dolumlari pozisyonun tamamini karsiliyor demektir; SL/TP emirleri ancak bu kayit gorulunce silinir.
"""

from __future__ import annotations

import logging
import time
import secrets
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional

import ccxt

from .clock import elapsed
from .config import Settings
from .exchanges import MarketData, make_client, perp_symbol
from .fmt import g, money, px as px_txt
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


class EntryPending(ExecutionError):
    """Giris emri gitti (ya da gitmis olabilir) ama pozisyon henuz gorunmuyor. Emir LiveBroker.entries()'te kayitli;
    motor sonuc kesinlesene kadar izler, pozisyon cikarsa stopunu koyup kaydeder."""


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
    foreign: bool = False  # canli: botun islemi kapanmis ama coinde kullanicinin kendi pozisyonu var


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
    return f"Simülasyon bakiyesi {money(prev)} -> {money(new)} USDT olarak yeniden başlatıldı."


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
            self.reset_note = (f"PAPER_START_EQUITY {g(new)} oldu ama açık simülasyon pozisyonu var; "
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

    def close_position(self, t: Trade, auto: bool = False) -> PositionStatus:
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


# "Azaltilacak pozisyon yok" retleri. Binance -2022 ve Bybit 110017 baska azaltma emirleriyle cakismada da gelebilir:
# tek basina kapanis kaniti DEGILDIR, stop bununla silinmez.
_NOTHING_TO_REDUCE = ("-2022", "110017", "51169", "51023")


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
        self._prepared: Dict[str, float] = {}         # coin -> marjin turu ve kaldiracin son ayarlandigi an
        # OKX hesabi long/short modunda mi (iki yon ayri pozisyon)? None: henuz sorulmadi (yeniden baslatma)
        self.hedged: Optional[bool] = None if self.exname == "okx" else False
        self._known: Dict[Optional[int], float] = {}  # islem no -> pozisyonun botun oldugu en son ne zaman goruldu, bkz. _whose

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
        return f"{self.name}: bağlantı OK, serbest USDT = {money(bal)}"

    PREPARED_SEC = 600   # bundan sonraki giriste yeniden ayarlanir: kullanici borsa uygulamasindan degistirmis olabilir

    def _check_isolated(self, psym: str, err: Exception) -> None:
        """Borsa izole ayarini reddetti: coin zaten izole degilse (ya da okunamiyorsa) emir GONDERILMEZ. Giristen sonraki
        denetim yetmez: Bybit pozisyonun marjin turunu bildirmez, digerinde de acip kapatmak komisyon yakar."""
        if not self.cfg.require_isolated:
            return
        try:
            mode = self.ex.fetch_margin_mode(psym).get("marginMode")
        except Exception as e:  # noqa: BLE001
            log.warning("marjin turu okunamadi %s: %s", psym, e)
            mode = None
        if mode != "isolated":
            raise ExecutionError(f"İzole marjin ayarlanamadı: {err}") from err

    def prepare(self, symbol: str) -> None:
        psym = perp_symbol(symbol)
        if elapsed(self._prepared.get(psym, 0.0)) < self.PREPARED_SEC:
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
            self.hedged = False
        except Exception as e:  # noqa: BLE001
            if not _benign(e):
                log.warning("set_position_mode: %s", e)
            if self.exname == "okx":  # acik pozisyon varken mod degismez (59000): hesap cift yonlu kalmis olabilir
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
                    self._check_isolated(psym, e)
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
        self._prepared[psym] = time.time()

    def _okx_is_hedged(self) -> bool:
        """Okunamazsa istisna: yanlis modda gonderilen emir reddedilir, ters yondeki pozisyon botunki sanilir."""
        return self.ex.privateGetAccountConfig()["data"][0].get("posMode") == "long_short_mode"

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

    def _fetch_position(self, psym: str, side: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Tek okuma (side=None: iki yon). None = bu yanitta yok; "kapandi" demek DEGILDIR, bkz. _closing."""
        if self.hedged is None:
            self.hedged = self._okx_is_hedged()
        for p in self.ex.fetch_positions([psym]):
            if p.get("symbol") != psym:
                continue
            c = float(p.get("contracts") or 0.0)
            if c <= 0:
                continue
            pside = p.get("side")
            if side is None or pside in (None, side):
                return p
        return None

    def _find_position(self, psym: str, side: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """_fetch_position; bossa iki kez daha bakar. None = ust uste uc okumada da yok."""
        for i in range(3):
            if i:
                time.sleep(1.0)
            pos = self._fetch_position(psym, side)
            if pos is not None:
                return pos
        return None

    # ---------- kapanis kaniti ----------
    WEEK_MS = 7 * 86_400_000
    SINCE_SLACK_MS = 120_000    # meta.pos_ts'i olmayan (eski surumde acilmis) islem: kayit giristen en cok bu kadar sonra yazilir
    BYBIT_FORCED = ("BustTrade", "AdlTrade", "Settle", "Delivery")   # likidasyon, ADL, listeden cikma: ayri sorulur

    def _server_ms(self, ms: float) -> int:
        """Telefon saati -> borsa saati (farki ccxt load_markets'te olcer; dolumlar borsa saatiyle damgalidir)."""
        return int(ms - ((getattr(self.ex, "options", None) or {}).get("timeDifference") or 0))

    def _entered_at(self, pos: Dict[str, Any], sent: int) -> int:
        """Giris ani, borsa saatiyle = yeni pozisyonun borsadaki son degisme ani. sent = emrin gonderildigi an (telefon
        saati). Borsa bu ani vermezse, deger baska anlamdaysa (Bybit createdTime = coindeki ILK pozisyon) ya da pozisyon bot
        gormeden elle degistirilmis olabilirse gonderme ani: giris dolumu da kayitta kalmali."""
        ts, lo = int(pos.get("lastUpdateTimestamp") or pos.get("timestamp") or 0), self._server_ms(sent)
        return ts if -60_000 <= ts - lo <= 2_000 else lo - 5_000

    def _since(self, t: Trade) -> int:
        """Islemin baslangici, borsa saatiyle: bundan onceki dolumlar bu islemin kapanisi olamaz."""
        return int(t.meta.get("pos_ts") or self._server_ms(t.opened_at) - self.SINCE_SLACK_MS)

    def _my_trades(self, psym: str, since: int, extra: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Hesabin bu coindeki dolumlari, since'ten bugune. Binance ve Bybit tek istekte en cok 7 gun verir: eski islem
        haftalik pencerelerle okunur (en cok 12 hafta; borsalar daha eskisini garanti etmiyor). Dolu gelen sayfa eksik
        olabilir (kullanici ayni coinde cok islem yapmis): aralik ikiye bolunup yeniden sorulur."""
        now, limit = self._server_ms(time.time() * 1000), 1000 if self.exname == "binance" else 100
        since = max(since, now - 12 * self.WEEK_MS)
        todo: List[tuple] = []
        while self.exname != "okx" and since + self.WEEK_MS < now:
            todo.append((since, since + self.WEEK_MS - 1))
            since += self.WEEK_MS
        todo.append((since, None))
        rows: List[Dict[str, Any]] = []
        while todo:
            a, b = todo.pop(0)
            got = self.ex.fetch_my_trades(psym, a, limit, {**extra, "until": b} if b else extra)
            if len(got) < limit:
                rows += got
                continue
            mid = (a + (b or now)) // 2
            if mid <= a:
                raise ExecutionError("dolum kaydı eksik geldi")  # eksik kayit kanit degildir
            todo[:0] = [(a, mid), (mid + 1, b)]
        return rows

    def _closing(self, psym: str, side: str, since: int, qty: float, pos: Optional[Dict[str, Any]] = None) -> tuple:
        """(kanit, kesin mi). Kanit: since'ten sonraki kapatma dolumlari pozisyonun tamamini (qty, sonradan eklenenlerle)
        karsiliyor; (ortalama cikis fiyati, komisyon) ya da None = kayit yok, eksik veya okunamadi.
        Kesin: kayit, borsada gorunen durumu (pos) da acikliyor. Kesin degilken stopa DOKUNULMAZ."""
        try:
            done, left = self._replay(psym, side, since, qty)
            return done, done is not None and self._fits(psym, side, pos, left, qty)
        except Exception as e:  # noqa: BLE001 - okunamayan kayit kanit degildir
            log.warning("dolumlar okunamadi %s: %s", psym, e)
            return None, False

    def _fits(self, psym: str, side: str, pos: Optional[Dict[str, Any]], left: float, qty: float) -> bool:
        """Dolumlara gore coinde simdi olmasi gereken pozisyon (left: + ayni yon, - ters yon) gorunenle ayni mi? Degilse bir dolum
        henuz kayitta yok. pos None: bu yonde listede yok; ters yondeki gorunmeli, liste bossa ayni yondeki eksik sayilmaz."""
        dust = 1e-6 * qty
        if pos is None:
            pos = self._fetch_position(psym, side if self.hedged else None)
            if pos is None:
                return left >= -dust
        have = float(pos["contracts"]) * (1 if pos.get("side") in (None, side) else -1)
        return abs(have - left) <= 1e-3 * abs(left) + dust

    def _replay(self, psym: str, side: str, since: int, qty: float) -> tuple:
        """(kapanis kaniti ya da None, dolumlara gore coinde simdi acik olan miktar). Dolumlar okunamazsa istisna."""
        rows: List[Dict[str, Any]] = []
        left = qty
        for kind in [{}] + [{"execType": k} for k in self.BYBIT_FORCED if self.exname == "bybit"]:
            try:
                got = self._my_trades(psym, since - 5_000, kind)
            except Exception as e:  # noqa: BLE001
                if not kind:
                    raise  # ag/borsa sorunu: digerlerini de sorup beklemeyelim
                log.warning("dolumlar okunamadi %s %s: %s", psym, kind, e)
                continue
            if self.hedged:  # OKX cift yonlu hesap: ters yondeki pozisyonun dolumlari karismasin
                got = [f for f in got if (f.get("info") or {}).get("posSide") in (None, side)]
            rows += got
            done, left = self._covered(rows, side, since, qty)
            if done is not None:
                break
        return done, left

    @staticmethod
    def _covered(rows: List[Dict[str, Any]], side: str, since: int, qty: float) -> tuple:
        """Dolumlari zaman sirasiyla oynatir: kapatmalar o ana kadarki pozisyonun tamamina ulasinca islem bitmistir; sonraki
        dolumlar (ornegin kullanicinin ayni coindeki yeni islemi) ona ait degildir. (kanit, coinde kalan: + ayni yon, - ters yon)"""
        opening = "buy" if side == "long" else "sell"
        opened = closed = val = fees = 0.0
        done, left = None, 0.0
        for f in sorted(rows, key=lambda f: f.get("timestamp") or 0):
            amount = float(f.get("amount") or 0.0)
            if done is not None:
                left += amount if f.get("side") == opening else -amount
            elif f.get("side") == opening:
                opened += amount
            elif (f.get("timestamp") or 0) > since:
                need = max(qty, opened)
                part = min(amount, need - closed)
                left = need - closed - amount
                closed += part
                val += part * float(f.get("price") or 0.0)
                fee = f.get("fee") or {}
                if fee.get("currency") in ("USDT", None) and fee.get("cost") is not None:
                    fees += abs(float(fee["cost"]))
                if need - closed <= 1e-3 * qty and val > 0:
                    done = val / closed, fees
        return done, left if done is not None else max(qty, opened) - closed

    # ---------- pozisyon kimin? ----------
    # Dolumlar okunabildigi halde gorunen durumu bu kadar suredir aciklamiyor: pozisyon degismisse kayitta yazana uyulur, hic
    # degismemisse botun sayilir (kendini aciklayamayan kayit yuzunden pozisyon stopsuz birakilmaz).
    UNSURE_SEC = 600
    KNOWN_SEC = 300         # pozisyona bu kadar suredir bakilamadiysa (telefon kapali, ag yok) "ayni" gorunmesi yetmez

    def _whose(self, t: Trade, pos: Optional[Dict[str, Any]], gone: Iterable[str] = (), ask: bool = False) -> tuple:
        """Coinde gorunen pozisyon botun mu? Botun islemi kapandiktan sonra kullanici ayni coinde kendi islemini acmis olabilir.
        (None, None): botun. (kanit, None): botun islemi kapanmis, gorunen pozisyon kullanicinin. (None, neden): gorunen durumu
        dolumlar aciklamiyor -> bu turda DOKUNMA.
        Kesintisiz izlenen, degismemis pozisyonda istek atilmaz. Kullanici birebir aynisini (miktar, fiyat) yeniden acmis da
        olabilir; bu yuzden dolumlara yine bakilir: botun emri listede yok (gone: "sl", "tp"), pozisyon arada gorunmedi, uzun
        suredir bakilamadi ya da kapatma emrinin sonucu belirsiz (_known), simdi emir gonderilecek (ask).
        pos=None (bu yonde listede yok): kapanis kaydi yoksa islem yine botun sayilir."""
        psym = perp_symbol(t.symbol)
        entry, qty = t.meta.get("pos_seen") or (t.entry_price, float(t.qty))
        have, px = (float(pos["contracts"]), float(pos.get("entryPrice") or entry)) if pos else (0.0, 0.0)
        same = pos is not None and abs(have - qty) <= 1e-6 * qty and abs(px - entry) <= 5e-4 * entry
        known = time.time() - self._known.pop(t.id, 0.0) <= self.KNOWN_SEC
        if same and known and not gone and not ask:
            self._known[t.id] = time.time()
            t.meta.pop("unsure", None)
            return None, None
        try:
            done, left = self._replay(psym, t.side, self._since(t), float(t.qty))
            if done is None and pos is None:
                t.meta.pop("unsure", None)
                other = None if self.hedged else self._fetch_position(psym)
                if other is not None and other.get("side") not in (None, t.side):  # tek yonlu hesapta ikisi birden acik olamaz
                    return None, "coinde ters yönde pozisyon var ama kapanış kaydı henüz yok"
                return None, None
            sure = self._fits(psym, t.side, pos, left, float(t.qty))
        except Exception as e:  # noqa: BLE001
            log.warning("dolumlar okunamadi %s: %s", t.symbol, e)
            t.meta.pop("unsure", None)  # sure yalniz okunabilen kayitla isler
            if same and "sl" in gone and "missing_ts" not in t.meta:  # hic kaybolmamis ayni pozisyon stopsuz birakilmaz
                return None, None
            return None, f"dolum kaydı okunamadı ({type(e).__name__})"
        if done is None:  # degismediyse botun; degistiyse kullanici eklemis ya da azaltmis olmali
            sure = same or (sure and abs(left - qty) > 1e-3 * qty)
        if not sure:
            closed, at = t.meta.get("unsure") or (None, 0.0)
            if closed != (done is not None):  # kayittan cikan sonuc degisti: sure yeniden baslar
                at = time.time()
                t.meta["unsure"] = [done is not None, at]
            if time.time() - at < self.UNSURE_SEC:
                return None, "dolum kaydı görünen pozisyonu henüz açıklamıyor"
            done = None if same else done
        t.meta.pop("unsure", None)
        if done is None:
            self._known[t.id] = time.time()
            if not same:
                t.meta["pos_seen"] = [px, have]
        return done, None

    def _mine(self, t: Trade) -> Dict[str, Any]:
        """Islemin borsadaki pozisyonu (yeni SL/TP emrinden once). Bota ait oldugu kesin degilse istisna: emir gonderilmez."""
        pos = self._find_position(perp_symbol(t.symbol), t.side)
        if pos is None:
            raise ExecutionError("Pozisyon borsada görünmüyor, emir değiştirilmedi (eskisi duruyor)")
        done, doubt = self._whose(t, pos, ask=True)
        if done is not None or doubt:
            raise ExecutionError("Emir değiştirilmedi, borsadaki pozisyon size ait olabilir: "
                                 + (doubt or "botun işlemi borsada kapanmış"))
        return pos

    def _ended(self, t: Trade, done: tuple, reason: Optional[str] = None, foreign: bool = False) -> PositionStatus:
        """Kaniti gorulmus kapanis: botun bu islemdeki emirleri silinir."""
        self.cleanup_orders(perp_symbol(t.symbol), (t.sl_order_id, t.tp_order_id, *t.meta.get("lost_ids", [])))
        notes = [f"ℹ️ {t.symbol}: botun işlemi borsada kapanmış. Şu an görünen {t.side.upper()} pozisyon size ait: bot ona "
                 "dokunmaz, stop da koymaz."] if foreign else []
        return PositionStatus(False, exit_price=done[0], fees=done[1], exit_reason=reason or _exit_reason(t, done[0]),
                              notes=notes, foreign=foreign)

    OWN = "mb"      # botun emirlere verdigi numaranin basi (borsanin emir numarasi rakam ya da UUID'dir, boyle baslamaz)

    def _new_id(self) -> str:
        return self.OWN + secrets.token_hex(8)  # izlenebilir, borsaya ozgu sinirlara uygun (<=32 alfanumerik)

    def _ours(self, o: Dict[str, Any]) -> bool:
        """Listedeki emri bot mu koydu? Borsa, botun verdigi numarayi (_new_id) emirle geri yazar; ccxt OKX tetik emrindekini
        cevirmez. Uzunluga da bakilir: borsanin rastgele numarasi da "mb" ile baslayabilir."""
        cid = str(o.get("clientOrderId") or (o.get("info") or {}).get("algoClOrdId") or "")
        return cid.startswith(self.OWN) and len(cid) == len(self.OWN) + 16

    def _put(self, meta: Dict[str, Any], place: Callable[..., str], *args: Any) -> str:
        """SL/TP emri koyar (place = _place_stop | _place_tp). Yanit kaybolursa (ag) emir borsada olabilir: numarasi meta'ya
        yazilir; asil emir yerine oturunca ya da islem bitince o da silinir (yeniden denemeler borsada stop biriktirmez)."""
        cid = self._new_id()
        try:
            return place(*args, cid)
        except Exception as e:  # noqa: BLE001
            if not self._rejected(e):
                meta.setdefault("lost_ids", []).append(cid)
            raise

    def _trigger_params(self, cid: str, extra: Dict[str, Any]) -> Dict[str, Any]:
        """OKX tetik emrinde numara alani algoClOrdId'dir; ccxt bunu kendisi cevirmez."""
        return self._order_params({**extra, "algoClOrdId" if self.exname == "okx" else "clientOrderId": cid})

    def _place_stop(self, psym: str, side: str, qty: float, sl: float, cid: str) -> str:
        close_side = "sell" if side == "long" else "buy"
        extra: Dict[str, Any] = {"stopLossPrice": sl, "reduceOnly": True}
        if self.exname == "binance":
            extra["workingType"] = "MARK_PRICE"
        elif self.exname == "bybit":
            extra["triggerBy"] = "MarkPrice"
        elif self.exname == "okx":
            extra["slTriggerPxType"] = "mark"
        o = self.ex.create_order(psym, "market", close_side, qty, None, self._trigger_params(cid, extra))
        return str(o["id"])

    def _place_tp(self, psym: str, side: str, qty: float, tp: float, cid: str) -> str:
        close_side = "sell" if side == "long" else "buy"
        extra: Dict[str, Any] = {"takeProfitPrice": tp, "reduceOnly": True}
        o = self.ex.create_order(psym, "market", close_side, qty, None, self._trigger_params(cid, extra))
        return str(o["id"])

    def retarget_tp(self, t: Trade, new_tp: float) -> Optional[str]:
        """Canli: once yeni hedef emri kurulur, basariliysa eskisi iptal edilir (pozisyon hedefsiz kalmaz).
        Fiyat yeni hedefi zaten gecmisse eski emir iptal edilir ve stop bekcisi bir sonraki turda kari alir.
        Baska hata: istisna; eski hedef ve emri aynen kalir."""
        psym = perp_symbol(t.symbol)
        old_id = t.tp_order_id
        self._mine(t)
        try:
            new_id = self._put(t.meta, self._place_tp, psym, t.side, float(t.qty), new_tp)
        except Exception as e:  # noqa: BLE001
            if not _immediate_trigger(e):
                raise
            self._drop(psym, [old_id])
            t.tp, t.tp_order_id = new_tp, None
            return "fiyat yeni hedefi geçmiş; stop bekçisi bir sonraki turda kârı alır"
        self._drop(psym, [old_id])
        t.tp, t.tp_order_id = new_tp, new_id
        return None

    def _cancel(self, psym: str, order_id: str) -> bool:
        """False: silinip silinmedigi bilinmiyor (ag, anahtar); emir borsada duruyor olabilir."""
        # Binance/OKX: tetik emirleri ayri (algo) endpoint'te -> trigger=True sart.
        # Bybit linear: kosullu emir normal id ile iptal edilir; ekstra parametre
        # ham istege eklenecegi icin gonderilmez.
        params: Dict[str, Any] = {} if self.exname == "bybit" else {"trigger": True}
        lost = order_id.startswith(self.OWN)  # yaniti kaybolmus emir: borsanin numarasi yok, bizim verdigimizle silinir
        if lost:
            params["orderLinkId" if self.exname == "bybit" else "clientOrderId"] = order_id
        try:
            self.ex.cancel_order(None if lost else order_id, psym, params)
        except ccxt.OrderNotFound:
            pass
        except Exception as e:  # noqa: BLE001
            log.warning("iptal %s %s: %s", psym, order_id, e)
            return self._rejected(e) and not isinstance(e, ccxt.AuthenticationError)
        return True

    LEFT_KEY = "live:leftover"

    def _drop(self, psym: str, ids: Iterable[Optional[str]]) -> bool:
        """Botun artik gecersiz emirlerini siler. Silindigi bilinmeyen emir diske yazilir ve her izlemede yeniden denenir:
        borsada unutulan bot stopu, kullanicinin o coinde sonradan acacagi pozisyonu kapatabilir. False: kalan var."""
        old = self.storage.get(self.LEFT_KEY, {}) or {}
        left, ids = dict(old), [x for x in ids if x]
        for oid in ids:
            if self._cancel(psym, oid):
                left.pop(oid, None)
            else:
                left[oid] = psym
        if left != old:
            if left:
                self.storage.set(self.LEFT_KEY, left)
            else:
                self.storage.unset(self.LEFT_KEY)
        return not any(x in left for x in ids)

    def drop_leftovers(self) -> None:
        for oid, psym in (self.storage.get(self.LEFT_KEY, {}) or {}).items():
            if not self._drop(psym, [oid]):
                break  # ag hala bozuk: digerlerini de sorup izlemeyi bekletme

    def _opens(self, o: Dict[str, Any]) -> bool:
        """Yeni pozisyon ACAN tetik emri (kullanicinin bekleyen girisi): botun SL/TP emri olamaz. Bot emirlerini hep reduceOnly
        gonderir; OKX cift yonlu hesapta bu alan yoktur, yon + posSide belirler."""
        info = o.get("info") or {}
        if self.hedged:
            return (o.get("side"), info.get("posSide")) in (("buy", "long"), ("sell", "short"))
        whole = any(str(info.get(k) or "").lower() in ("true", "1") for k in ("closePosition", "closeOnTrigger", "closeFraction"))
        return o.get("reduceOnly") is False and not whole

    def cleanup_orders(self, psym: str, own: Iterable[Optional[str]] = ()) -> None:
        """Biten islemin tetik (SL/TP) emirlerini siler: own (numarasi bilinenler, listede gorunmese de) ve listede botun
        numarasini tasiyanlar. Baskasinin emrine DOKUNULMAZ: coin bos gorunse de kullanicinin yeni pozisyonunun stopu olabilir."""
        own = [x for x in own if x]
        self._drop(psym, own)
        try:
            rest = [str(o["id"]) for o in self._open_triggers(psym) if self._ours(o)]
        except Exception as e:  # noqa: BLE001
            log.warning("cleanup %s: %s", psym, e)
            return
        self._drop(psym, [x for x in rest if x not in own])

    def _clear_coin(self, psym: str) -> None:
        """Yeni giristen once coinde kalmis BUTUN koruma emirleri silinir (yoksa botun yeni pozisyonunu kapatirlar); yalniz
        coinde hic pozisyon yokken, varsa istisna. Kullanicinin bekleyen giris emirlerine dokunulmaz."""
        try:
            rest = [str(o["id"]) for o in self._open_triggers(psym) if not self._opens(o)]
            busy = bool(rest) and self._find_position(psym) is not None
        except Exception as e:  # noqa: BLE001 - okunamadi: kullanicinin stopu olabilir, dokunma
            log.warning("cleanup %s: %s", psym, e)
            return
        if busy:
            raise ExecutionError(self.BUSY.format(psym))
        self._drop(psym, rest)

    def _market_close(self, psym: str, side: str, qty: float) -> Dict[str, Any]:
        close_side = "sell" if side == "long" else "buy"
        return self.ex.create_order(psym, "market", close_side, qty, None, self._order_params({"reduceOnly": True}))

    # ---------- giris ----------
    BUSY = "{} için borsada zaten açık pozisyon var; bot üst üste binmez"
    PENDING_KEY = "live:entries"
    ENTRY_SETTLE_SEC = 120      # borsa "boyle emir yok" dese bile bu sureden once vazgecilmez (gecikmeli kayit)
    GIVE_UP_SEC = 86_400        # bir gun boyunca ne pozisyon ne kapanis kaydi: ancak o zaman vazgecilir

    def entries(self) -> Dict[str, Dict[str, Any]]:
        """Sonucu kesinlesmemis giris emirleri (cid -> kayit). Diskte durur: bot kapansa da unutulmaz."""
        return self.storage.get(self.PENDING_KEY, {}) or {}

    def _save_entries(self, d: Dict[str, Dict[str, Any]]) -> None:
        if d:
            self.storage.set(self.PENDING_KEY, d)
        else:
            self.storage.unset(self.PENDING_KEY)

    def entry_done(self, cid: Optional[str]) -> None:
        """Emir kesinlesti (islem kaydedildi ya da emir gerceklesmedi)."""
        d = self.entries()
        if d.pop(cid, None) is not None:
            self._save_entries(d)

    def entry_alarm(self, cid: str, ts: int) -> None:
        d = self.entries()
        if cid in d:
            d[cid]["alarm"] = ts
            self._save_entries(d)

    def _give_up(self, cid: str) -> bool:
        """Gerceklesmis giris emrinin borsadaki durumu, toplam bir gun bakildigi halde aciklanamadi mi? Telefon kapaliyken gecen
        sure sayilmaz: donusteki bir iki bos ya da eksik yanit yetmez."""
        d, now = self.entries(), int(time.time() * 1000)
        e = d.get(cid, {})
        spent, last = e.get("stuck") or (0, now)
        e["stuck"] = [spent + min(now - last, 600_000), now]
        self._save_entries(d)
        return e["stuck"][0] >= self.GIVE_UP_SEC * 1000

    def close_when_found(self) -> int:
        """Acil durdurma / tumunu kapat: belirsiz emirden pozisyon cikarsa acik birakilmaz, hemen kapatilir."""
        d = self.entries()
        for e in d.values():
            e["close"] = True
        self._save_entries(d)
        return len(d)

    def open_position(self, symbol: str, side: str, plan: SizePlan, sl_dist: float, tp_dist: float,
                      info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """info: motorun islem kaydi icin gereken sinyal bilgisi; giris belirsiz kalirsa emirle birlikte saklanir."""
        psym = perp_symbol(symbol)
        self.prepare(symbol)
        mi = self.market_info(symbol)
        if self._fetch_position(psym) is not None or self._fetch_position(psym) is not None:  # iki okuma, iki yon da
            raise ExecutionError(self.BUSY.format(psym))
        self._clear_coin(psym)  # eski yetim tetik emirleri

        order_side = "buy" if side == "long" else "sell"
        cid = self._new_id()
        # Emirden ONCE diske yazilir: ag hatasi, gec gorunen pozisyon ya da botun tam o anda kapanmasi emri unutturmaz.
        rec = {"symbol": symbol, "side": side, "qty": plan.qty, "entry": plan.entry, "sl_dist": sl_dist, "tp_dist": tp_dist,
               "order_id": None, "at": int(time.time() * 1000), "info": info or {}}
        self._save_entries({**self.entries(), cid: rec})
        sent_err: Optional[Exception] = None
        try:
            order = self.ex.create_order(psym, "market", order_side, plan.qty, None,
                                         self._order_params({"clientOrderId": cid}))
        except Exception as e:  # noqa: BLE001
            if self._rejected(e):
                self.entry_done(cid)  # borsa emri acikca reddetti: pozisyon olusmaz
                raise
            # Emir borsaya ulasmis olabilir: KORUMASIZ pozisyon birakmamak icin pozisyonu ara,
            # ASLA kor bir sekilde yeniden gonderme (cift giris riski).
            log.error("Giris emri belirsiz (%s); pozisyon kontrol ediliyor (cid=%s)", e, cid)
            order, sent_err = {"id": None, "clientOrderId": cid}, e
        if order.get("id"):
            rec["order_id"] = str(order["id"])
            self._save_entries({**self.entries(), cid: rec})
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
            raise EntryPending("Giriş emrinin sonucu belirsiz (ağ hatası)" if sent_err is not None
                               else "Emir kabul edildi ama pozisyon henüz görünmüyor")
        return self._protect(psym, side, pos, cid, rec, mi, order.get("average"))

    @staticmethod
    def _rejected(e: Exception) -> bool:
        """Borsa emri kesin reddetti mi? Ag hatasi, bozuk yanit ve borsanin 'sonuc bilinmiyor' kodlari ret SAYILMAZ."""
        return isinstance(e, ccxt.ExchangeError) and not any(c in str(e) for c in ("-1006", "-1007"))

    def _entry_state(self, psym: str, cid: str, order_id: Optional[str]) -> tuple:
        """Borsadaki emir: (durum, dolan miktar). 'none' (kayit yok), 'dead' (hic dolmadan bitti), 'filled', 'open'.
        Okunamazsa istisna."""
        if self.exname == "bybit":  # birlesik hesapta fetch_order kisitli: once guncel, sonra gecmis emirler
            q = {"orderLinkId": cid}
            rows = self.ex.fetch_open_orders(psym, None, None, q) or self.ex.fetch_canceled_and_closed_orders(psym, None, None, q)
            o = next((x for x in rows if x.get("clientOrderId") in (None, cid)), None)
        else:
            try:
                o = self.ex.fetch_order(order_id, psym, {"clientOrderId": cid})
            except ccxt.OrderNotFound:
                o = None
        if o is None:
            return "none", 0.0
        filled = float(o.get("filled") or 0.0)
        if filled > 0:
            return "filled", filled
        # 'closed' ama dolum miktari okunamadi: dolmus say (pozisyon aranmaya devam eder)
        done = {"canceled": "dead", "rejected": "dead", "expired": "dead", "closed": "filled"}
        return done.get(str(o.get("status")), "open"), 0.0

    def resolve_entry(self, cid: str, rec: Dict[str, Any]) -> tuple:
        """Belirsiz giris emrini sonuclandirir: ('found', res) | ('gone', neden) | ('wait', None).
        Yalniz okuyarak karar verir, yeni giris emri ASLA gondermez. Okunamayan veri 'yok' sayilmaz (istisna).
        Pozisyon bulunduysa stopu konur; UnprotectedPosition / ExecutionError anlami open_position ile ayni."""
        psym = perp_symbol(rec["symbol"])
        if self.ex.markets is None:
            self.ex.load_markets()
        pos = self._fetch_position(psym, rec["side"])
        filled, age = 0.0, time.time() - rec["at"] / 1000
        if pos is None:
            state, filled = self._entry_state(psym, cid, rec.get("order_id"))
            if state == "open" or (state != "dead" and age < self.ENTRY_SETTLE_SEC):
                return "wait", None
            pos = self._find_position(psym, rec["side"])  # iki okuma arasinda dolmus olabilir
            if pos is None and state != "filled":
                return "gone", "emir borsada gerçekleşmemiş"
            if pos is None:  # emir gerceklesti: kapanis kaydi gorulmeden "artik yok" denmez (pozisyon stopsuz olabilir)
                if self._closing(psym, rec["side"], self._server_ms(rec["at"]) - 5_000, filled)[1]:
                    return "gone", "emir gerçekleşti, pozisyon bot görmeden kapanmış (kapanış kaydı borsada var)"
                if not self._give_up(cid):
                    return "wait", None
                return "gone", "emir gerçekleşti ama bir gündür borsada ne pozisyon ne kapanış kaydı var; elle kontrol edin"
        else:
            try:  # pozisyon var ama gercekten bu emirden mi? (kullanici ayni coini elle acmis olabilir)
                state, filled = self._entry_state(psym, cid, rec.get("order_id"))
            except Exception as e:  # noqa: BLE001 - emir okunamadi: korumasiz birakmaktansa stop konur
                log.warning("giris emri okunamadi %s: %s", cid, e)
                state = "filled"
            if state == "dead" or (state == "none" and age >= self.ENTRY_SETTLE_SEC):
                return "gone", "emir borsada gerçekleşmemiş; görünen pozisyon bota ait değil, bot dokunmadı"
            if filled > 0 and abs(float(pos["contracts"]) - filled) > 1e-3 * filled:
                done, sure = self._closing(psym, rec["side"], self._server_ms(rec["at"]), filled, pos)
                if done is not None and not sure and not self._give_up(cid):
                    return "wait", None
                if done is not None:
                    return "gone", "emrin pozisyonu kapanmış; şu an görünen pozisyon size ait, bot dokunmadı"
        if float(pos["contracts"]) > float(rec["qty"]) * 1.01:
            return "gone", "borsadaki pozisyon botun emrinden büyük; elle açılmış olabilir, bot dokunmadı. Stopunu elle kontrol edin!"
        try:  # bot stopu koyup kaydedemeden kapandiysa eski emirler (yenileri kurulunca silinir)
            stale = [str(o["id"]) for o in self._open_triggers(psym) if self._ours(o)]
        except Exception as e:  # noqa: BLE001 - liste okunamadi: yine de stop konur, fazlalik reduceOnly oldugu icin zararsiz
            log.warning("eski tetik emirleri okunamadi %s: %s", psym, e)
            stale = []
        res = self._protect(psym, rec["side"], pos, cid, rec, self.market_info(rec["symbol"]), None)
        self._drop(psym, stale)
        return "found", res

    def _protect(self, psym: str, side: str, pos: Dict[str, Any], cid: str, rec: Dict[str, Any], mi: MarketInfo,
                 average: Optional[float]) -> Dict[str, Any]:
        """Borsada gorunen yeni pozisyonu denetler, stop/hedef emirlerini koyar; olmuyorsa kapatir."""
        sl_dist, tp_dist = rec["sl_dist"], rec["tp_dist"]
        qty = float(pos["contracts"])
        entry = float(pos.get("entryPrice") or average or rec["entry"])
        liq = pos.get("liquidationPrice")
        liq = float(liq) if liq else None
        mmode = (pos.get("marginMode") or "").lower()
        d = 1 if side == "long" else -1
        sl = mi.price_to_precision(entry - d * sl_dist)
        tp = mi.price_to_precision(entry + d * tp_dist) if tp_dist > 0 else 0.0

        problems: List[str] = ["tümünü kapat istenmişti"] if rec.get("close") else []
        if self.cfg.require_isolated and mmode and mmode != "isolated":
            problems.append(f"marjin modu '{mmode}' (izole bekleniyordu)")
        if liq:
            if (side == "long" and not liq < sl) or (side == "short" and not liq > sl):
                problems.append(f"likidasyon {liq} stop {sl}'in önünde")
            elif abs(entry - sl) >= 0.7 * abs(entry - liq):
                problems.append(f"stop likidasyona çok yakın (liq {liq})")
        since = self._entered_at(pos, rec["at"])
        res = {"entry": entry, "qty": qty, "sl": sl, "tp": tp, "liq": liq, "sl_order_id": None, "tp_order_id": None, "cid": cid,
               "pos_ts": since}
        if problems:
            done, err = self._emergency_close(psym, side, qty, since, qty)
            if done is None:
                try:  # kapatilamadi: hic degilse stop konsun
                    res["sl_order_id"] = self._put(res, self._place_stop, psym, side, qty, sl)
                except Exception as e:  # noqa: BLE001
                    log.error("guvensiz pozisyona stop konamadi: %s", e)
                raise UnprotectedPosition("Pozisyon güvenlik kontrolünden geçemedi (" + "; ".join(problems)
                                          + f") ve KAPATILAMADI: {err}", res)
            self.cleanup_orders(psym)
            self.entry_done(cid)
            raise ExecutionError("Pozisyon güvenlik kontrolünden geçemedi ve kapatıldı: " + "; ".join(problems))

        sl_id = None
        last_err: Optional[Exception] = None
        for attempt in range(3):
            try:
                sl_id = self._put(res, self._place_stop, psym, side, qty, sl)
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
                log.error("SL denemesi %d basarisiz: %s", attempt + 1, e)
                if _immediate_trigger(e):
                    break  # fiyat stopu zaten gecti: beklemeden kapat
                time.sleep(1.5)
        if sl_id is None:
            done, err = self._emergency_close(psym, side, qty, since, qty)
            if done is None:
                raise UnprotectedPosition(f"Stop-loss konamadı ({last_err}) ve pozisyon KAPATILAMADI: {err}", res)
            self.cleanup_orders(psym, res.get("lost_ids", ()))
            self.entry_done(cid)
            raise ExecutionError(f"Stop-loss konamadı, pozisyon kapatıldı: {last_err}")

        tp_id = None
        if tp > 0:
            try:
                tp_id = self._put(res, self._place_tp, psym, side, qty, tp)
            except Exception as e:  # noqa: BLE001
                log.error("TP konamadi (SL aktif, izlemede tekrar denenecek): %s", e)

        return {**res, "sl_order_id": sl_id, "tp_order_id": tp_id}

    @staticmethod
    def _retry_sleep(n: int, delay: float):
        for _ in range(n):
            time.sleep(delay)
            yield None

    NO_RECORD = "borsa kapatılacak pozisyon olmadığını söylüyor ama kapanış kaydı bulunamadı"

    def _flatten(self, psym: str, side: str, qty: float, since: int, need: float) -> tuple:
        """reduceOnly piyasa emriyle kapatir (qty = emir miktari; since/need: bkz. _closing). SL/TP emirlerine DOKUNMAZ.
        (kanit, None): pozisyon listede yok VE kapanis kaydi kesin. (None, neden): kapandigi dogrulanamadi."""
        err: Optional[Exception] = None
        try:
            o = self._market_close(psym, side, qty)
            log.info("Kapatma emri %s %s", psym, o.get("id"))
        except Exception as e:  # noqa: BLE001
            err = e
        # Ag hatasinda emir yine de ulasmis olabilir: sonucu emirden degil borsadaki kayittan oku.
        rejected = err is not None and self._rejected(err)
        nothing = rejected and any(c in str(err) for c in _NOTHING_TO_REDUCE)  # stop tam bu sirada calismis olabilir
        gone, t0 = False, time.time()
        for i, _ in enumerate(self._retry_sleep(1 if rejected and not nothing else 8, 1.0)):
            gone = False
            try:
                gone = self._fetch_position(psym, side) is None
            except Exception as e:  # noqa: BLE001 - okunamadi: "kapandi" sayilmaz
                err = err or e
            if gone:
                done, sure = self._closing(psym, side, since, need)
                if sure:
                    return done, None
            if (not gone and i >= 3) or time.time() - t0 > 30:  # yavas ag: toplu kapatmada siradaki pozisyon beklemesin
                break
        if nothing and gone:
            return None, self.NO_RECORD
        if err is not None:
            return None, f"{type(err).__name__}: {str(err)[:150]}"
        return None, "emir gönderildi ama " + ("kapanış kaydı henüz görülmedi" if gone else "pozisyon borsada hâlâ açık")

    def _emergency_close(self, psym: str, side: str, qty: float, since: int, need: float) -> tuple:
        """_flatten; basarisizsa neden metni doner (cagiran 'kapatildi' DEMEZ)."""
        done, err = self._flatten(psym, side, qty, since, need)
        if done is None:
            log.critical("ACIL KAPATMA BASARISIZ %s: %s", psym, err)
        return done, err

    CLOSE_ALARM_SEC = 600

    def _close_failed(self, t: Trade, notes: List[str], why: str) -> None:
        """Kapatilamayan pozisyon: islem acik kalir, sonraki izlemede hemen yeniden denenir; uyari en sik 10 dk'da bir."""
        t.meta["guard_ts"] = 0
        now = time.time()
        if now - float(t.meta.get("close_alarm_ts", 0)) >= self.CLOSE_ALARM_SEC:
            t.meta["close_alarm_ts"] = now
            notes.append(f"🚨🚨 {t.symbol}: pozisyon KAPATILAMADI ({why}). Bot denemeye devam ediyor; "
                         "borsa uygulamasından elle kontrol edin!")

    # ---------- izleme ----------
    MISSING_SEC = 120       # pozisyon bu kadar suredir gorunmuyor ve kapanis kaydi yoksa kullaniciya haber verilir

    def _missing(self, t: Trade, notes: List[str]) -> None:
        """Borsa pozisyonu gostermiyor ama kapanis kaydi da yok: islem acik sayilir, stop emrine dokunulmaz."""
        now = time.time()
        first = float(t.meta.setdefault("missing_ts", now))
        if now - first >= self.MISSING_SEC and now - float(t.meta.get("missing_alarm_ts", 0)) >= self.CLOSE_ALARM_SEC:
            t.meta["missing_alarm_ts"] = now
            notes.append(f"🚨 {t.symbol}: borsa bu pozisyonu göstermiyor ama kapanış kaydı da yok. İşlem açık sayılıyor, stop "
                         "emrine dokunulmadı. Borsa uygulamasından kontrol edin; pozisyon gerçekten yoksa /kapat ile kapatın.")

    def _unsure(self, t: Trade, notes: List[str], why: str) -> None:
        """Gorunen pozisyonun kimin oldugu anlasilamadi: hicbir emir gonderilmez; surerse haber verilir."""
        now = time.time()
        if now - float(t.meta.setdefault("doubt_ts", now)) >= self.MISSING_SEC \
                and now - float(t.meta.get("doubt_alarm_ts", 0)) >= self.CLOSE_ALARM_SEC:
            t.meta["doubt_alarm_ts"] = now
            notes.append(f"⚠️ {t.symbol}: borsadaki pozisyonun botun işlemi olduğu doğrulanamadı, {why}. Size ait olabilir diye bot "
                         "şimdilik dokunmuyor. Stopunu borsa uygulamasından kontrol edin. /kapat, görünen pozisyonu kapatır.")

    def check(self, t: Trade) -> PositionStatus:
        psym, since = perp_symbol(t.symbol), self._since(t)
        notes: List[str] = []
        forced = "KORUMA" if t.meta.get("must_close") else None  # acilista guvensiz bulundu, kapatilamamisti
        # Zaten "gorunmuyor" durumundaki islemde tek okuma yeter: borsa uzun sure bos donerse izleme tikanmasin.
        pos = (self._fetch_position if "missing_ts" in t.meta else self._find_position)(psym, t.side)
        guard = pos is not None and time.time() - float(t.meta.get("guard_ts", 0)) >= self.guard_interval_sec
        orders = self._read_triggers(psym) if guard else None
        done, doubt = self._whose(t, pos, {"sl"} if forced else self._gone(t, orders))
        if done is not None:
            return self._ended(t, done, forced, foreign=pos is not None)
        if doubt and pos is not None:
            self._unsure(t, notes, doubt)
            return PositionStatus(True, notes=notes)
        t.meta.pop("doubt_ts", None)
        if forced and not doubt:  # kapanana kadar dene (gorunmese de)
            done, err = self._emergency_close(psym, t.side, float(pos["contracts"] if pos else t.qty), since, float(t.qty))
            if done is not None:
                st = self._ended(t, done, forced)
                st.notes.append(f"✅ {t.symbol}: güvensiz pozisyon sonunda kapatıldı")
                return st
            self._close_failed(t, notes, err)
        if pos is None:
            self._missing(t, notes)
            return PositionStatus(True, notes=notes)
        if t.meta.pop("missing_ts", None) is not None and t.meta.pop("missing_alarm_ts", None) is not None:
            notes.append(f"✅ {t.symbol}: pozisyon borsada yeniden görünüyor")
        if guard:
            t.meta["guard_ts"] = time.time()
            closed = self._ensure_protection(t, pos, orders, notes) if orders is not None else None
            if closed is not None:
                closed.notes = notes
                return closed
        mark = pos.get("markPrice")
        return PositionStatus(True, mark=float(mark) if mark else None, notes=notes)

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

    def _read_triggers(self, psym: str) -> Optional[List[Dict[str, Any]]]:
        """Emir listesi alinamazsa None: stop bekcisi HICBIR sey yapmaz (eksik veri = 'emir yok' demek degildir)."""
        try:
            return self._open_triggers(psym)
        except Exception as e:  # noqa: BLE001
            log.warning("stop bekcisi: emirler okunamadi (%s); bu tur atlandi", e)
            return None

    @staticmethod
    def _gone(t: Trade, orders: Optional[List[Dict[str, Any]]]) -> set:
        """Botun listede olmayan emirleri: "sl", "tp" (calismis ya da silinmis). Liste okunamadiysa bilinmiyor: bos."""
        if orders is None:
            return set()
        ids = {str(o.get("id")) for o in orders}
        gone = set() if str(t.sl_order_id) in ids else {"sl"}
        return gone | {"tp"} if t.tp > 0 and t.tp_order_id and str(t.tp_order_id) not in ids else gone

    def _ensure_protection(self, t: Trade, pos: Dict[str, Any], orders: List[Dict[str, Any]],
                           notes: List[str]) -> Optional[PositionStatus]:
        """Stop bekcisi (Freqtrade stoploss_on_exchange benzeri): borsada SL (ve varsa TP)
        emri duruyor mu? Yoksa/yanlissa yeniden kur; SL kurulamiyorsa pozisyonu kapat."""
        psym = perp_symbol(t.symbol)
        qty = float(pos["contracts"])
        by_id = {str(o.get("id")): o for o in orders}
        before = [t.sl_order_id, t.tp_order_id]

        def _find(order_id: Optional[str], price: float) -> Optional[str]:
            if order_id and str(order_id) in by_id:
                return str(order_id)
            if t.meta.get("lost_ids"):  # yaniti kaybolan deneme benimsenmez: yenisi konur, o asagida silinir
                return None
            for o in orders:  # kimlik degismis olabilir (or. elle yeniden kuruldu): fiyata gore eslestir
                trig = self._order_trigger(o)
                if trig and abs(trig - price) <= price * 0.001 and not self._opens(o):
                    return str(o.get("id"))
            return None

        sl_id = _find(t.sl_order_id, t.sl)
        if sl_id is not None:
            t.sl_order_id = sl_id
        else:
            placed, last = False, None
            for _ in range(2):
                try:
                    t.sl_order_id = self._put(t.meta, self._place_stop, psym, t.side, qty, t.sl)
                    placed = True
                    notes.append(f"🛡 {t.symbol}: borsada stop bulunamadı, yeniden kuruldu ({px_txt(t.sl)})")
                    break
                except Exception as e:  # noqa: BLE001
                    last = e
                    if _immediate_trigger(e):
                        break
                    time.sleep(1.0)
            if not placed:
                done, err = self._emergency_close(psym, t.side, qty, self._since(t), float(t.qty))
                if done is None:
                    self._close_failed(t, notes, f"stop da kurulamadı: {last}; {err}")
                    return None
                notes.append(f"🚨 {t.symbol}: stop kurulamadı ({last}); pozisyon piyasadan KAPATILDI")
                return self._ended(t, done, "KORUMA")
        tp_id = _find(t.tp_order_id, t.tp) if t.tp > 0 else None
        if tp_id is not None:
            t.tp_order_id = tp_id
        elif t.tp > 0:
            try:
                t.tp_order_id = self._put(t.meta, self._place_tp, psym, t.side, qty, t.tp)
                notes.append(f"🎯 {t.symbol}: hedef emri yeniden kuruldu ({px_txt(t.tp)})")
            except Exception as e:  # noqa: BLE001
                if _immediate_trigger(e):  # fiyat hedefi zaten gecti -> kar al
                    done, err = self._flatten(psym, t.side, qty, self._since(t), float(t.qty))
                    if done is not None:
                        return self._ended(t, done, "TP")
                    self._close_failed(t, notes, f"hedef geçildi; {err}")  # stop borsada duruyor
                    return None
                log.warning("TP yeniden kurulamadi: %s", e)
        # Stop yerinde. Numarasi degisen (liste bos gelmisti) ve yaniti kaybolan denemelerden kalan fazlalik silinir.
        self._drop(psym, [x for x in before if x not in (t.sl_order_id, t.tp_order_id)] + t.meta.pop("lost_ids", []))
        return None

    def all_positions(self, expect: Iterable[str] = ()) -> List[Dict[str, Any]]:
        """Hesaptaki TUM acik pozisyonlar (uzlastirma icin). Hata -> istisna (asla bos liste varsayma).
        expect: listede olmasi beklenen coinler; biri yoksa iki kez daha bakilir (tek bos okuma 'kapandi' degildir)."""
        out: Dict[tuple, Dict[str, Any]] = {}
        for i in range(3):
            if i:
                time.sleep(1.0)
            for p in self.ex.fetch_positions():
                c = float(p.get("contracts") or 0.0)
                if c > 0 and p.get("symbol"):
                    sym = p["symbol"].split(":")[0]
                    out[sym, p.get("side")] = {"symbol": sym, "side": p.get("side"), "contracts": c}
            if set(expect) <= {sym for sym, _ in out}:
                break
        return list(out.values())

    def move_stop(self, t: Trade, new_sl: float) -> str:
        psym = perp_symbol(t.symbol)
        pos = self._mine(t)
        new_sl = self.market_info(t.symbol).price_to_precision(new_sl)
        new_id = self._put(t.meta, self._place_stop, psym, t.side, float(pos["contracts"]), new_sl)  # once yeni
        self._drop(psym, [t.sl_order_id, *t.meta.pop("lost_ids", [])])  # sonra eski
        return new_id

    def close_position(self, t: Trade, auto: bool = False) -> PositionStatus:
        """auto: botun kendi karari (Supertrend cikisi, zaman stopu). Pozisyonun kimin oldugu okunamiyorsa bot kendi karariyla
        kapatmaz, kanitsiz kayit da kapatmaz (izleme yeniden dener); kullanicinin acik istegi (/kapat, acil durdurma) ikisini
        de yapar."""
        psym, since = perp_symbol(t.symbol), self._since(t)
        pos = self._find_position(psym, t.side)
        done, doubt = self._whose(t, pos, ask=auto)
        if done is not None:  # bizden once kapanmis (stop, hedef ya da elle)
            return self._ended(t, done, foreign=pos is not None)
        if doubt and auto:
            raise ExecutionError(f"{psym} kapatılmadı, " + ("pozisyon borsada görünmüyor" if pos is None else
                                                            "borsadaki pozisyon size ait olabilir") + f": {doubt}")
        # Listede gorunmese de emir gonderilir: reduceOnly oldugu icin pozisyon yoksa ters pozisyon acamaz.
        self._known.pop(t.id, None)  # sonuc belirsiz kalirsa bir sonraki bakista dolumlar sorulur
        done, err = self._flatten(psym, t.side, float(pos["contracts"] if pos else t.qty), since, float(t.qty))
        if done is not None:
            return self._ended(t, done, "MANUEL")
        away = time.time() - float(t.meta.get("missing_ts") or time.time()) if pos is None else 0.0
        if auto or away < (self.MISSING_SEC if err == self.NO_RECORD else self.GIVE_UP_SEC):  # kapandi deme; SL/TP duruyor
            raise ExecutionError(f"{psym} kapandığı doğrulanamadı, işlem açık sayılıyor (stop emrine dokunulmadı): {err}")
        # Kaniti hic bulunamayan kapanis: kayit kapanir ama stop borsada BIRAKILIR (yaniliyorsak pozisyon korumasiz kalmaz).
        t.meta["exit_estimated"] = 1
        try:
            px = self.last_price(t.symbol)
        except Exception as e:  # noqa: BLE001 - listeden cikmis coin olabilir
            log.warning("son fiyat okunamadi %s: %s", psym, e)
            px = t.sl
        return PositionStatus(False, exit_price=px, exit_reason="MANUEL", notes=[
            f"⚠️ {t.symbol}: borsada ne pozisyon ne kapanış kaydı bulundu. İşlem tahmini fiyatla kapatıldı, kâr/zarar yaklaşık. "
            "Stop emri borsada bırakıldı; uygulamada pozisyon yoksa onu da silin, yoksa bu coinde açacağınız işlemi kapatabilir."])

    def on_closed(self, t: Trade) -> None:
        pass

    def fee_for(self, t: Trade, exit_price: float) -> tuple:
        return realized_pnl(t.side, t.entry_price, exit_price, t.base_qty, self.cfg.fee_rate)

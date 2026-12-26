"""Yapilandirma: ``.env`` dosyasindan okunur, tip ve aralik kontrolu yapilir.

python-dotenv bagimliligi yok; basit ve deterministik bir ayristirici kullanilir.
Ortam degiskenleri (os.environ) .env'deki degerleri EZER.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

SUPPORTED_EXCHANGES = ("binance", "bybit", "okx")
TIMEFRAME_MS = {
    "15m": 15 * 60_000,
    "30m": 30 * 60_000,
    "1h": 60 * 60_000,
    "2h": 2 * 60 * 60_000,
    "4h": 4 * 60 * 60_000,
}


class ConfigError(ValueError):
    pass


def parse_env_file(path: Path) -> Dict[str, str]:
    """KEY=VALUE satirlari. ``#`` ile baslayan satirlar ve bos satirlar atlanir.
    Degerin etrafindaki tek/cift tirnaklar soyulur. Satir sonu yorumlarina (`` #``) izin verilir."""
    data: Dict[str, str] = {}
    if not path.exists():
        return data
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise ConfigError(f"{path}:{lineno}: '=' bulunamadı")
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        quoted = re.fullmatch(r"""(["'])(.*?)\1(\s*#.*)?""", val)
        if quoted:
            val = quoted[2]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        data[key] = val
    return data


def _bool(v: str) -> bool:
    s = v.strip().lower()
    if s in ("1", "true", "yes", "on", "evet"):
        return True
    if s in ("0", "false", "no", "off", "hayir", ""):
        return False
    raise ConfigError(f"Geçersiz boolean: {v!r}")


@dataclass
class ExchangeKeys:
    api_key: str = ""
    secret: str = ""
    password: str = ""  # OKX passphrase

    @property
    def present(self) -> bool:
        return bool(self.api_key and self.secret)


@dataclass
class Settings:
    # Telegram
    telegram_token: str = ""
    telegram_chat_id: int = 0

    # Calisma modu
    mode: str = "paper"  # paper | live
    auto_trade: bool = False  # False: her sinyal Telegram'dan onay ister
    exec_exchange: str = "binance"
    # SYMBOLS=TOP30 -> islem listesi 24s hacme gore Top-N coin (stablecoin haric), borsada
    # USDT perpetual'i olanlar; "Riskli" etiketli meme coinler haric. Liste alinamazsa
    # fallback_symbols kullanilir.
    auto_symbols: bool = True
    # SYMBOLS=VOL100 -> borsadaki USDT vadeli ciftlerden 24s hacmi en yuksek N tanesi
    # (VOLUME_MIN_USD alti elenir). CoinGecko'dan bagimsiz; liste 30 dk'da bir yenilenir.
    volume_symbols: bool = True  # varsayilan SYMBOLS=VOL100
    volume_count: int = 100
    volume_min_usd: float = 20_000_000.0
    # Sinyal icin fiyati dogrulayan en az borsa sayisi (tek borsada listeli coinler icin 1)
    min_price_sources: int = 2
    universe_size: int = 30
    meme_count: int = 30
    universe_refresh_min: int = 360
    meme_refresh_min: int = 30
    security_ttl_min: int = 60
    coins_enabled: bool = True
    cmc_api_key: str = ""
    coingecko_api_key: str = ""
    data_exchanges: List[str] = field(default_factory=lambda: list(SUPPORTED_EXCHANGES))
    use_testnet: bool = False
    symbols: List[str] = field(default_factory=lambda: [
        "BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT", "DOGE/USDT",
        "ADA/USDT", "AVAX/USDT", "LINK/USDT", "LTC/USDT",
    ])
    timeframe: str = "2h"
    candle_close_delay_sec: int = 20
    confirm_timeout_min: int = 15
    cycle_report: bool = False  # her 2s mumda kisa ozet gonder
    # G2 hizli giris (docs/orion/TETIK_PROMPT.md, kullanici 24.12.2026): kapanista once tetigi hazir coinler
    # taranir, sinyalleri hemen acilir; kural ayni. YALNIZ paper (canlida kapali).
    fast_entry: bool = False
    fast_entry_n: int = 40
    # Bos yerden fazla sinyal varsa / hizli grubun tarama sirasi: adx (en guclu trend once, varsayilan) ya da
    # hacim (borsalarin toplam 24s hacmi buyuk olan once). Kullanici 24.12.2026; ROADMAP §48.
    entry_priority: str = "adx"
    # BTC + BTC.D matrisi (kullanici 24.12.2026; docs/orion/DOMINANS_PROMPT.md, E041/E042): kapali | matris | alt.
    # matris: R1/R2 yalniz long, R3/R4 yalniz short; alt: ayrica R1'de altcoin long da elenir. YALNIZ paper.
    dom_filter: str = "kapali"

    # Sermaye ve risk
    # risk_mode: "fixed" -> her islem FIXED_MARGIN_USDT x LEVERAGE nominal, stop = SL_LOSS_USDT
    #            net zarar, hedef = TP_ROI_PCT net kar (marjine gore). Kullanici tercihi.
    #            "risk"  -> nominal stop mesafesinden hesaplanir (RISK_PER_TRADE_USDT).
    risk_mode: str = "fixed"
    fixed_margin_usdt: float = 300.0
    tp_roi_pct: float = 20.0
    sl_loss_usdt: float = 21.0  # = 300 x %7 (SL_ROI_PCT varsayilaniyla tutarli)
    # >0 ise stop marjine gore yuzde: SL_LOSS_USDT = FIXED_MARGIN_USDT * SL_ROI_PCT / 100 (net)
    sl_roi_pct: float = 7.0
    margin_usdt: float = 30.0
    leverage: int = 5
    risk_per_trade_usdt: float = 1.0
    max_open_positions: int = 9
    max_daily_loss_usdt: float = 200.0  # en az bir stop (21$) kadar olmali
    max_consecutive_losses: int = 6
    min_equity_usdt: float = 20.0
    paper_start_equity: float = 3000.0
    require_isolated: bool = True
    fee_rate: float = 0.0006  # taker, tek yon, muhafazakar
    slippage_pct: float = 0.05  # yuzde
    maint_margin_rate: float = 0.005

    # Strateji: "supertrend" (varsayilan, 4 yillik testte secildi) | "pullback" (eski)
    strategy: str = "supertrend"
    st_len: int = 10
    st_mult: float = 3.0
    # Esneme payi (kullanici 25.12.2026): 2s kapanis cizgiye bu % kadar yaklasinca da donus sayilir. 0 = kapali
    # (TradingView ile birebir). YALNIZ arastirma (orion esneme); E043 FAILED oldugu icin .env'den AYARLANAMAZ
    # (ROADMAP §52). Canlida her zaman 0.
    st_tol_pct: float = 0.0
    st_tol_atr: float = 0.0   # ayni pay ATR cinsinden; yalniz E044 golge defteri kullanir (.env'den ayarlanamaz)
    st_stop_atr: float = 1.0  # borsadaki felaket stopu = Supertrend cizgisi -/+ bu kadar ATR
    ema_fast: int = 21
    ema_mid: int = 50
    ema_slow: int = 200
    rsi_len: int = 14
    atr_len: int = 14
    adx_len: int = 14
    adx_min: float = 20.0
    rsi_long_min: float = 45.0
    rsi_long_max: float = 70.0
    rsi_short_min: float = 30.0
    rsi_short_max: float = 55.0
    atr_sl_mult: float = 1.5
    tp_r_mult: float = 2.0
    breakeven_at_r: float = 1.0  # 0 = kapali
    max_hold_candles: int = 24
    min_sl_pct: float = 0.4
    max_sl_pct: float = 6.0
    funding_limit: float = 0.0005  # 8 saatlik esdegerde %0.05
    max_price_divergence_pct: float = 0.5
    max_basis_pct: float = 0.5

    # Izleme
    monitor_interval_sec: int = 30
    # Servis bekcisi (S3): bu kadar dk ilerleme yoksa servis altinda yeniden baslar; 0 = kapali, 5..120
    watchdog_min: int = 20

    # Akilli tarayici (arka plan)
    scanner_enabled: bool = True
    scan_interval_min: int = 15
    scan_timeframe: str = "1h"
    scan_min_volume_usd: float = 10_000_000.0
    scan_max_pairs: int = 150
    scan_oi_top: int = 15
    scan_watchlist: List[str] = field(default_factory=list)
    scan_alerts: bool = True
    scan_alert_min_score: float = 5.0

    # Mobil panel (yalnizca 127.0.0.1)
    dashboard_enabled: bool = True
    dashboard_port: int = 8000

    # Anahtarlar
    keys: Dict[str, ExchangeKeys] = field(default_factory=dict)

    # Dosyalar
    data_dir: Path = Path("data")

    # ---- turetilmis ----
    @property
    def timeframe_ms(self) -> int:
        return TIMEFRAME_MS[self.timeframe]

    @property
    def max_notional_usdt(self) -> float:
        return self.margin_usdt * self.leverage

    @property
    def trailing(self) -> bool:
        """True: sabit hedef (TP) yok; cikis Supertrend donusu + iz suren stop."""
        return self.strategy == "supertrend" and self.risk_mode != "fixed"

    @property
    def fixed(self) -> bool:
        return self.risk_mode == "fixed"

    def fixed_fracs(self) -> tuple:
        """(stop_fiyat_orani, hedef_fiyat_orani) — komisyon+kayma dahil NET degerlere gore.
        stop: net zarar = SL_LOSS_USDT ; hedef: net kar = marjin * TP_ROI_PCT/100."""
        notional = self.fixed_margin_usdt * self.leverage
        cost = notional * (2 * self.fee_rate + self.slippage_pct / 100)
        sl = (self.sl_loss_usdt - cost) / notional
        tp = (self.fixed_margin_usdt * self.tp_roi_pct / 100 + cost) / notional
        return sl, tp

    @property
    def st_tol(self) -> float:
        """Esneme payi orani; canlida her zaman 0 (paper dogrulanmadan canliya gecmez)."""
        return 0.0 if self.is_live else self.st_tol_pct / 100

    @property
    def st_tol_atr_eff(self) -> float:
        return 0.0 if self.is_live else self.st_tol_atr

    @property
    def is_live(self) -> bool:
        return self.mode == "live"

    @property
    def vault_file(self) -> Path:
        return Path(self.data_dir) / "credentials.enc"

    def validate(self) -> None:
        errs: List[str] = []
        if not self.telegram_token or ":" not in self.telegram_token:
            errs.append("TELEGRAM_BOT_TOKEN eksik/geçersiz (BotFather'dan alın)")
        if self.telegram_chat_id == 0:
            errs.append("TELEGRAM_CHAT_ID eksik (README: chat id öğrenme)")
        if self.mode not in ("paper", "live"):
            errs.append("MODE paper veya live olmalı")
        if self.exec_exchange not in SUPPORTED_EXCHANGES:
            errs.append(f"EXEC_EXCHANGE {SUPPORTED_EXCHANGES} içinden olmalı")
        bad = [x for x in self.data_exchanges if x not in SUPPORTED_EXCHANGES]
        if bad:
            errs.append(f"DATA_EXCHANGES geçersiz: {bad}")
        if self.exec_exchange not in self.data_exchanges:
            errs.append("EXEC_EXCHANGE, DATA_EXCHANGES listesinde olmalı")
        if len(self.data_exchanges) < 2:
            errs.append("Çapraz doğrulama için DATA_EXCHANGES en az 2 borsa içermeli")
        if self.strategy not in ("supertrend", "pullback"):
            errs.append("STRATEGY supertrend veya pullback olmalı")
        if not (0 <= self.st_tol_pct <= 2):
            errs.append("ST_TOL_PCT 0..2 olmalı")
        if self.st_len < 2 or self.st_mult <= 0 or self.st_stop_atr < 0:
            errs.append("ST_LEN >= 2, ST_MULT > 0, ST_STOP_ATR >= 0 olmalı")
        if self.timeframe not in TIMEFRAME_MS:
            errs.append(f"TIMEFRAME {list(TIMEFRAME_MS)} içinden olmalı")
        if not self.symbols:
            errs.append("SYMBOLS boş olamaz")
        for s in self.symbols:
            if not s.endswith("/USDT") or s.count("/") != 1:
                errs.append(f"Sembol 'BASE/USDT' formatında olmalı: {s}")
        if not (1 <= self.leverage <= 20):
            errs.append("LEVERAGE 1..20 aralığında olmalı (bu bot yüksek kaldıracı bilerek engeller)")
        if self.margin_usdt <= 0:
            errs.append("MARGIN_USDT > 0 olmalı")
        if self.risk_per_trade_usdt <= 0:
            errs.append("RISK_PER_TRADE_USDT > 0 olmalı")
        if self.risk_per_trade_usdt > self.margin_usdt:
            errs.append("RISK_PER_TRADE_USDT, MARGIN_USDT'den büyük olamaz")
        if self.entry_priority not in ("adx", "hacim"):
            errs.append("ENTRY_PRIORITY adx veya hacim olmalı")
        if self.dom_filter not in ("kapali", "matris", "alt"):
            errs.append("DOM_FILTER kapali, matris veya alt olmalı")
        if self.risk_mode not in ("fixed", "risk"):
            errs.append("RISK_MODE fixed veya risk olmalı")
        if self.risk_mode == "fixed":
            slf, tpf = self.fixed_fracs()
            if slf <= 0:
                errs.append("SL_LOSS_USDT komisyon+kaymadan büyük olmalı")
            elif slf * 100 >= 0.7 * (100.0 / self.leverage - self.maint_margin_rate * 100):
                errs.append("SL_LOSS_USDT likidasyona çok yakın bir stop üretiyor")
            if self.tp_roi_pct <= 0:
                errs.append("TP_ROI_PCT > 0 olmalı")
            if self.fixed_margin_usdt <= 0:
                errs.append("FIXED_MARGIN_USDT > 0 olmalı")
        if not (5 <= self.universe_size <= 60) or not (5 <= self.meme_count <= 60):
            errs.append("TOP liste ve MEME_COUNT 5..60 aralığında olmalı")
        if self.scan_timeframe not in TIMEFRAME_MS:
            errs.append(f"SCAN_TIMEFRAME {list(TIMEFRAME_MS)} içinden olmalı")
        if self.scan_interval_min < 5:
            errs.append("SCAN_INTERVAL_MIN en az 5 olmalı (pil ve istek limiti)")
        if not (10 <= self.scan_max_pairs <= 400):
            errs.append("SCAN_MAX_PAIRS 10..400 olmalı")
        if not (1024 <= self.dashboard_port <= 65535):
            errs.append("DASHBOARD_PORT 1024..65535 olmalı")
        if not (5 <= self.fast_entry_n <= 200):
            errs.append("FAST_ENTRY_N 5..200 olmalı")
        # Canli: en cok 10. Paper (kullanici karari 24.12.2026, "27 islem acabilsin, coklu testi daha iyi goruruz"):
        # en cok 30 — yalniz simulasyon; canliya gecerken 10'a inmeden dogrulama gecmez.
        mx = 10 if self.is_live else 30
        if not (1 <= self.max_open_positions <= mx):
            errs.append(f"MAX_OPEN_POSITIONS 1..{mx} olmalı" + (" (canlı modda en çok 10)" if self.is_live else ""))
        if self.volume_symbols and not (10 <= self.volume_count <= 1000):
            errs.append("SYMBOLS=VOLn için n 10..1000 olmalı (tümü: SYMBOLS=ALL)")
        if self.min_price_sources not in (1, 2, 3):
            errs.append("MIN_PRICE_SOURCES 1, 2 veya 3 olmalı")
        if self.sl_roi_pct < 0 or self.sl_roi_pct >= 100:
            errs.append("SL_ROI_PCT 0..100 aralığında olmalı")
        if self.max_daily_loss_usdt < (self.sl_loss_usdt if self.risk_mode == "fixed" else self.risk_per_trade_usdt):
            errs.append("MAX_DAILY_LOSS_USDT en az RISK_PER_TRADE_USDT kadar olmalı")
        if not (0 < self.min_sl_pct < self.max_sl_pct):
            errs.append("0 < MIN_SL_PCT < MAX_SL_PCT olmalı")
        # Stop, likidasyondan once tetiklenmeli: max SL < likidasyon mesafesinin %70'i
        liq_pct = (1.0 / self.leverage - self.maint_margin_rate) * 100
        if self.max_sl_pct >= 0.7 * liq_pct:
            from .fmt import num
            errs.append(f"MAX_SL_PCT (%{num(self.max_sl_pct, 1)}) likidasyon mesafesine (~%{num(liq_pct, 1)}) çok yakın; "
                        f"%{num(0.7 * liq_pct, 1)} altında olmalı")
        if self.tp_r_mult <= 0:
            errs.append("TP_R_MULT > 0 olmalı")
        if self.breakeven_at_r < 0:
            errs.append("BREAKEVEN_AT_R >= 0 olmalı")
        if not (self.ema_fast < self.ema_mid < self.ema_slow):
            errs.append("EMA_FAST < EMA_MID < EMA_SLOW olmalı")
        if self.watchdog_min != 0 and not (5 <= self.watchdog_min <= 120):
            errs.append("WATCHDOG_MIN 0 (kapalı) veya 5..120 olmalı")
        if self.max_consecutive_losses < 1:
            errs.append("MAX_CONSECUTIVE_LOSSES en az 1 olmalı")
        if self.confirm_timeout_min < 1:
            errs.append("CONFIRM_TIMEOUT_MIN en az 1 olmalı")
        if not (0 <= self.candle_close_delay_sec <= 300):
            errs.append("CANDLE_CLOSE_DELAY_SEC 0..300 olmalı")
        if min(self.fee_rate, self.slippage_pct, self.maint_margin_rate, self.volume_min_usd) < 0:
            errs.append("FEE_RATE, SLIPPAGE_PCT, MAINT_MARGIN_RATE ve VOLUME_MIN_USD negatif olamaz")
        if min(self.ema_fast, self.rsi_len, self.atr_len, self.adx_len) < 1:
            errs.append("EMA_FAST, RSI_LEN, ATR_LEN ve ADX_LEN en az 1 olmalı")
        if min(self.universe_refresh_min, self.meme_refresh_min, self.security_ttl_min) < 1:
            errs.append("UNIVERSE_REFRESH_MIN, MEME_REFRESH_MIN ve SECURITY_TTL_MIN en az 1 olmalı (istek limiti)")
        if self.monitor_interval_sec < 10:
            errs.append("MONITOR_INTERVAL_SEC >= 10 olmalı (rate-limit)")
        if self.is_live and not self.vault_file.exists():  # kasa varsa anahtarlar acilista cozulur
            k = self.keys.get(self.exec_exchange, ExchangeKeys())
            if not k.present:
                errs.append(f"MODE=live için {self.exec_exchange.upper()}_API_KEY/SECRET gerekli")
            if self.exec_exchange == "okx" and not k.password:
                errs.append("OKX için OKX_API_PASSWORD (passphrase) gerekli")
        if errs:
            raise ConfigError("Yapılandırma hataları:\n  - " + "\n  - ".join(errs))


_FLOAT_FIELDS = {
    "MARGIN_USDT": "margin_usdt",
    "RISK_PER_TRADE_USDT": "risk_per_trade_usdt",
    "MAX_DAILY_LOSS_USDT": "max_daily_loss_usdt",
    "MIN_EQUITY_USDT": "min_equity_usdt",
    "PAPER_START_EQUITY": "paper_start_equity",
    "FEE_RATE": "fee_rate",
    "SLIPPAGE_PCT": "slippage_pct",
    "MAINT_MARGIN_RATE": "maint_margin_rate",
    "ADX_MIN": "adx_min",
    "RSI_LONG_MIN": "rsi_long_min",
    "RSI_LONG_MAX": "rsi_long_max",
    "RSI_SHORT_MIN": "rsi_short_min",
    "RSI_SHORT_MAX": "rsi_short_max",
    "ATR_SL_MULT": "atr_sl_mult",
    "TP_R_MULT": "tp_r_mult",
    "BREAKEVEN_AT_R": "breakeven_at_r",
    "MIN_SL_PCT": "min_sl_pct",
    "MAX_SL_PCT": "max_sl_pct",
    "FUNDING_LIMIT": "funding_limit",
    "MAX_PRICE_DIVERGENCE_PCT": "max_price_divergence_pct",
    "MAX_BASIS_PCT": "max_basis_pct",
    "ST_MULT": "st_mult",
    "FIXED_MARGIN_USDT": "fixed_margin_usdt",
    "TP_ROI_PCT": "tp_roi_pct",
    "SL_LOSS_USDT": "sl_loss_usdt",
    "SL_ROI_PCT": "sl_roi_pct",
    "VOLUME_MIN_USD": "volume_min_usd",
    "ST_STOP_ATR": "st_stop_atr",
    "SCAN_MIN_VOLUME_USD": "scan_min_volume_usd",
    "SCAN_ALERT_MIN_SCORE": "scan_alert_min_score",
}
_INT_FIELDS = {
    "LEVERAGE": "leverage",
    "MAX_CONSECUTIVE_LOSSES": "max_consecutive_losses",
    "MAX_OPEN_POSITIONS": "max_open_positions",
    "MIN_PRICE_SOURCES": "min_price_sources",
    "CANDLE_CLOSE_DELAY_SEC": "candle_close_delay_sec",
    "CONFIRM_TIMEOUT_MIN": "confirm_timeout_min",
    "EMA_FAST": "ema_fast",
    "EMA_MID": "ema_mid",
    "EMA_SLOW": "ema_slow",
    "RSI_LEN": "rsi_len",
    "ATR_LEN": "atr_len",
    "ADX_LEN": "adx_len",
    "MAX_HOLD_CANDLES": "max_hold_candles",
    "MONITOR_INTERVAL_SEC": "monitor_interval_sec",
    "WATCHDOG_MIN": "watchdog_min",
    "MEME_COUNT": "meme_count",
    "UNIVERSE_REFRESH_MIN": "universe_refresh_min",
    "MEME_REFRESH_MIN": "meme_refresh_min",
    "SECURITY_TTL_MIN": "security_ttl_min",
    "ST_LEN": "st_len",
    "DASHBOARD_PORT": "dashboard_port",
    "SCAN_INTERVAL_MIN": "scan_interval_min",
    "SCAN_MAX_PAIRS": "scan_max_pairs",
    "SCAN_OI_TOP": "scan_oi_top",
    "FAST_ENTRY_N": "fast_entry_n",
}
_BOOL_FIELDS = {
    "AUTO_TRADE": "auto_trade",
    "USE_TESTNET": "use_testnet",
    "REQUIRE_ISOLATED": "require_isolated",
    "CYCLE_REPORT": "cycle_report",
    "FAST_ENTRY": "fast_entry",
    "COINS_ENABLED": "coins_enabled",
    "DASHBOARD_ENABLED": "dashboard_enabled",
    "SCANNER_ENABLED": "scanner_enabled",
    "SCAN_ALERTS": "scan_alerts",
}


def load_settings(env_path: Optional[Path] = None, validate: bool = True) -> Settings:
    base = Path(__file__).resolve().parent.parent
    env_path = env_path or base / ".env"
    raw = parse_env_file(env_path)
    raw.update({k: v for k, v in os.environ.items() if k in _known_keys()})

    s = Settings()
    s.data_dir = base / "data"
    try:
        s.telegram_token = raw.get("TELEGRAM_BOT_TOKEN", "").strip()
        s.telegram_chat_id = int(raw.get("TELEGRAM_CHAT_ID", "0") or 0)
        s.mode = raw.get("MODE", s.mode).strip().lower()
        s.exec_exchange = raw.get("EXEC_EXCHANGE", s.exec_exchange).strip().lower()
        s.timeframe = raw.get("TIMEFRAME", s.timeframe).strip()
        s.strategy = raw.get("STRATEGY", s.strategy).strip().lower()
        s.risk_mode = raw.get("RISK_MODE", s.risk_mode).strip().lower()
        s.entry_priority = raw.get("ENTRY_PRIORITY", s.entry_priority).strip().lower()
        s.dom_filter = raw.get("DOM_FILTER", s.dom_filter).strip().lower()
        if raw.get("DATA_EXCHANGES"):
            s.data_exchanges = [x.strip().lower() for x in raw["DATA_EXCHANGES"].split(",") if x.strip()]
        if raw.get("SYMBOLS"):
            val = raw["SYMBOLS"].strip().upper()
            auto = re.fullmatch(r"(VOL|TOP)(\d*)", val)  # tam eslesme: 'VOLT/USDT,...' sabit listedir
            if val == "ALL":  # uc borsadaki tum USDT vadeli ciftler (VOLUME_MIN_USD ustu)
                s.auto_symbols = True
                s.volume_symbols = True
                s.volume_count = 1000
            elif auto:
                s.auto_symbols = True
                s.volume_symbols = auto[1] == "VOL"
                if auto[2]:
                    setattr(s, "volume_count" if s.volume_symbols else "universe_size", int(auto[2]))
            else:
                s.auto_symbols = False
                s.volume_symbols = False
                s.symbols = [x.strip().upper() for x in val.split(",") if x.strip()]
        s.cmc_api_key = raw.get("CMC_API_KEY", "").strip()
        s.scan_timeframe = raw.get("SCAN_TIMEFRAME", s.scan_timeframe).strip() or s.scan_timeframe
        if raw.get("SCAN_WATCHLIST"):
            s.scan_watchlist = [x.strip().upper() for x in raw["SCAN_WATCHLIST"].split(",") if x.strip()]
        s.coingecko_api_key = raw.get("COINGECKO_API_KEY", "").strip()
        for env, attr in _FLOAT_FIELDS.items():
            if env in raw and raw[env] != "":
                v = float(raw[env])
                if not math.isfinite(v):  # nan hicbir sinira takilmaz: kayip limiti sessizce kapanirdi
                    raise ValueError(f"{env}={raw[env]}")
                setattr(s, attr, v)
        for env, attr in _INT_FIELDS.items():
            if env in raw and raw[env] != "":
                setattr(s, attr, int(raw[env]))
        for env, attr in _BOOL_FIELDS.items():
            if env in raw:
                setattr(s, attr, _bool(raw[env]))
        if raw.get("SL_LOSS_USDT", "") != "" and raw.get("SL_ROI_PCT", "") == "":
            s.sl_roi_pct = 0.0  # yalnizca dolar stop verilmis: varsayilan %7 ROI onu ezmesin
        if s.sl_roi_pct > 0:  # stop marjine gore: SL_LOSS_USDT'yi gecersiz kilar
            s.sl_loss_usdt = round(s.fixed_margin_usdt * s.sl_roi_pct / 100, 4)
        if raw.get("DATA_DIR"):
            s.data_dir = Path(raw["DATA_DIR"]).expanduser()
    except ValueError as e:
        raise ConfigError(f"Sayısal değer okunamadı: {e}") from e

    for ex in SUPPORTED_EXCHANGES:
        p = ex.upper()
        s.keys[ex] = ExchangeKeys(
            api_key=raw.get(f"{p}_API_KEY", "").strip(),
            secret=raw.get(f"{p}_API_SECRET", "").strip(),
            password=raw.get(f"{p}_API_PASSWORD", "").strip(),
        )
    if validate:
        s.validate()
    return s


def _known_keys() -> set:
    keys = set(_FLOAT_FIELDS) | set(_INT_FIELDS) | set(_BOOL_FIELDS)
    keys |= {"TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "MODE", "EXEC_EXCHANGE", "TIMEFRAME", "SYMBOLS", "DATA_DIR", "DATA_EXCHANGES", "STRATEGY", "RISK_MODE", "ENTRY_PRIORITY", "DOM_FILTER", "CMC_API_KEY", "COINGECKO_API_KEY", "SCAN_TIMEFRAME", "SCAN_WATCHLIST"}
    for ex in SUPPORTED_EXCHANGES:
        p = ex.upper()
        keys |= {f"{p}_API_KEY", f"{p}_API_SECRET", f"{p}_API_PASSWORD"}
    return keys

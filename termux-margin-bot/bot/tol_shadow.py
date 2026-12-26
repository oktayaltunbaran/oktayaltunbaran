"""E044 esneme payi golge defteri (kullanici 25.12.2026: "golge testini kur"; ROADMAP §53).

Soru: 2s kapanis Supertrend cizgisine 0,1 x ATR kadar yaklasinca da donus saymak (giris + cikis ayni gosterge)
ILERIYE DONUK veride botun bugunku kuralindan iyi mi? Gecmis (E043, %1 sabit pay) FAILED; bu kucuk ve oynakliga
gore pay doğrulama donemi gorulmus oldugu icin yalniz ileriye donuk olculur.

Nasil: her tur sonunda (islemler acildiktan SONRA) likit coinlerde botun mum onbelleginden (ek borsa istegi YOK) iki
sistem ayni backtest motoruyla calistirilir: taban (pay 0) ve esneme (st_tol_atr = TOL_ATR). Yalniz golge baslangicindan
sonra GIRILIP KAPANMIS islemler bir kez yazilir (INSERT OR IGNORE, sonra degismez). Her iki sisteme ayni suzgec:
giriste 30 g ort. gunluk hacim >= 20M$ ve Supertrend bandi (3 x ATR) >= fiyatin %1'i (donmus coin korumasi).
Gercek bakiyeye, emirlere, risk kilitlerine DOKUNMAZ; hata yalniz loglanir. Ara ozet getiri GOSTERMEZ (tek bakis)."""

from __future__ import annotations

import copy
import logging
import sqlite3
import time
from typing import Callable, Dict, List, Optional, Sequence

log = logging.getLogger("bot.tol_shadow")

EID = "E044"
TOL_ATR = 0.1               # onceden sabit (kayit E044); degisirse yeni deney kimligi
MIN_QV = 20e6               # gunluk ortalama USDT hacmi (30 g)
MIN_BAND_PCT = 1.0          # 3 x ATR / fiyat >= %1
READY_DAYS = 180            # karar: en erken 6 ay
READY_N = 300               # ve esnemede en az 300 kapanan islem
START_KEY = "tol_shadow:start"
SCHEMA = """
CREATE TABLE IF NOT EXISTS tol_shadow (
    symbol   TEXT NOT NULL,
    variant  TEXT NOT NULL,          -- taban | esneme
    entry_ts INTEGER NOT NULL,
    side     TEXT NOT NULL,
    entry    REAL NOT NULL,
    exit_ts  INTEGER NOT NULL,
    exit     REAL NOT NULL,
    reason   TEXT,
    r        REAL NOT NULL,          -- net K/Z / ilk risk (komisyon + kayma dahil, funding yok)
    fee_r    REAL NOT NULL,          -- iki bacak komisyon (R)
    created  INTEGER NOT NULL,
    PRIMARY KEY (symbol, variant, entry_ts)
);
"""


def enabled_for(cfg) -> bool:
    return (not cfg.is_live) and cfg.strategy == "supertrend" and cfg.risk_mode == "risk"


def variant_cfg(cfg, tol_atr: float):
    c = copy.copy(cfg)
    c.st_tol_pct = 0.0
    c.st_tol_atr = tol_atr
    return c


def daily_qv(rows: Sequence[Sequence[float]], i: int, tf_ms: int) -> Optional[float]:
    """i. mum kapanisinda onceki 30 gunun (i dahil) gunluk ort. USDT hacmi (hacim x kapanis, yaklasik; OKX vadeli
    mumlarinda hacim kontrat adedi olabilir -> yalniz o borsadan gelen coinlerde kaba). Bosluklu veri: None."""
    bars = 30 * 86_400_000 // tf_ms
    if i + 1 < bars or i >= len(rows) or rows[i][0] - rows[i - bars + 1][0] != (bars - 1) * tf_ms:
        return None
    return sum((r[5] or 0.0) * (r[4] or 0.0) for r in rows[i - bars + 1:i + 1]) / 30


def liquid_ok(rows: Sequence[Sequence[float]], i: int, tf_ms: int) -> bool:
    qv = daily_qv(rows, i, tf_ms)
    return qv is not None and qv >= MIN_QV


def trades_for(cfg, rows: List[List[float]], symbol: str, since_ms: int) -> List[dict]:
    """Bir sistemin, since_ms'ten sonra girilip KAPANMIS islemleri (suzgecten gecenler)."""
    from . import indicators as ind
    from .backtest import run_backtest
    res = run_backtest(cfg, rows, symbol)
    if not res.trades:
        return []
    tf = cfg.timeframe_ms
    idx = {r[0]: k for k, r in enumerate(rows)}
    atr = ind.atr([r[2] for r in rows], [r[3] for r in rows], [r[4] for r in rows], cfg.st_len)
    out = []
    for t in res.trades:
        if not t.exit_ts or t.entry_ts < since_ms:
            continue
        i = idx.get(t.entry_ts - tf)                    # sinyal mumu
        if i is None or atr[i] is None or not rows[i][4]:
            continue
        if 3 * atr[i] / rows[i][4] * 100 < MIN_BAND_PCT or not liquid_ok(rows, i, tf):
            continue
        risk = abs(t.entry - t.initial_sl) * t.qty
        if risk <= 0:
            continue
        out.append({"entry_ts": t.entry_ts, "side": t.side, "entry": t.entry, "exit_ts": t.exit_ts, "exit": t.exit,
                    "reason": t.reason, "r": t.pnl / risk, "fee_r": abs(t.entry) * t.qty * cfg.fee_rate * 2 / risk})
    return out


class TolShadow:
    def __init__(self, cfg, storage, candles: Callable[[str], List[list]], now: Callable[[], int] = None):
        self.cfg = cfg
        self.storage = storage
        self.candles = candles
        self.now = now or (lambda: int(time.time() * 1000))
        self.storage.conn.executescript(SCHEMA)
        if self.storage.get(START_KEY) is None:
            self.storage.set(START_KEY, self.now())
        self.done: Dict[str, int] = {}     # sembol -> islenen son kapanmis mum (ayni mum iki kez islenmez)
        self.base = variant_cfg(cfg, 0.0)
        self.var = variant_cfg(cfg, TOL_ATR)

    @property
    def start(self) -> int:
        return int(self.storage.get(START_KEY))

    def tick(self, symbols: Sequence[str]) -> int:
        """Her tur sonu. Donus: yeni yazilan islem sayisi."""
        t0, n, since = time.time(), 0, self.start
        rows_written = []
        for sym in symbols:
            try:       # bir coinin hatasi digerlerinin kaydini durdurmaz; o coin sonraki turda yeniden denenir
                rows = self.candles(sym)
                if len(rows) < 400 or rows[-1][0] < since or self.done.get(sym) == rows[-1][0]:
                    continue
                qv = daily_qv(rows, len(rows) - 1, self.cfg.timeframe_ms)
                found = []
                if qv is not None and qv >= MIN_QV / 2:  # telefon yuku: belirgin illikit coin hic calistirilmaz (iki sisteme ayni)
                    for name, c in (("taban", self.base), ("esneme", self.var)):
                        found += [(sym, name, t["entry_ts"], t["side"], t["entry"], t["exit_ts"], t["exit"], t["reason"], t["r"],
                                   t["fee_r"], self.now()) for t in trades_for(c, rows, sym, since)]
                rows_written += found      # iki sistem birlikte: biri yazilip digeri eksik kalmaz
                self.done[sym] = rows[-1][0]
            except Exception as e:  # noqa: BLE001
                log.warning("E044 golge %s: %s: %s", sym, type(e).__name__, e)
        if rows_written:
            cur = self.storage.conn.executemany(
                "INSERT OR IGNORE INTO tol_shadow(symbol,variant,entry_ts,side,entry,exit_ts,exit,reason,r,fee_r,created) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows_written)
            n = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            self.storage.conn.commit()
        log.info("E044 golge: %d coin, %d yeni islem, %.1f sn", len(symbols), n, time.time() - t0)
        return n


def progress(conn: sqlite3.Connection, now_ms: Optional[int] = None) -> Dict:
    """Hazirlik sayaci: kapanan esneme islemi ve baslangictan beri gun. Getiri OKUNMAZ (on kayit)."""
    try:
        row = conn.execute("SELECT value FROM kv WHERE key=?", (START_KEY,)).fetchone()
        n = conn.execute("SELECT COUNT(*) FROM tol_shadow WHERE variant='esneme'").fetchone()[0]
    except sqlite3.Error:
        row, n = None, 0
    start = int(row[0]) if row else None
    now = int(time.time() * 1000) if now_ms is None else now_ms
    return {"n": n, "need_n": READY_N, "start": start, "days": max(0, (now - start) // 86_400_000) if start else 0,
            "need_days": READY_DAYS}


def ready(conn: sqlite3.Connection, now_ms: Optional[int] = None) -> bool:
    """Hazirlik tamam mi (yalniz sayi; getiri okunmaz)."""
    p = progress(conn, now_ms)
    return bool(p["start"]) and p["n"] >= READY_N and p["days"] >= READY_DAYS


def summary(conn: sqlite3.Connection, now_ms: Optional[int] = None) -> str:
    """Ara ozet: YALNIZ sayilar (E044 on kaydi: getiri hazirlik dolunca tek bakista)."""
    head = "E044 esneme gölgesi (0,1 x ATR payı, ileriye dönük)"
    try:
        start = conn.execute("SELECT value FROM kv WHERE key=?", (START_KEY,)).fetchone()
        rows = conn.execute("SELECT variant, COUNT(*) FROM tol_shadow GROUP BY variant").fetchall()
    except sqlite3.Error:
        return f"{head}: henüz kayıt yok."
    if not start:
        return f"{head}: henüz başlamadı."
    import json
    st = int(json.loads(start[0]))
    now = int(time.time() * 1000) if now_ms is None else now_ms
    days = max(0, (now - st) // 86_400_000)
    cnt = dict(rows)
    tb, es = cnt.get("taban", 0), cnt.get("esneme", 0)
    return (f"{head}\nkapanan işlem: taban {tb}, esneme {es} · hazırlık {min(days, READY_DAYS)}/{READY_DAYS} gün, "
            f"{min(es, READY_N)}/{READY_N} işlem" + (" · TEK BAKIŞ hazır: python -m orion e044 --karar" if ready(conn, now) else "")
            + "\nGetiri hazırlık dolana kadar gösterilmez (ön kayıt). Gerçek işlemlere dokunmaz.")

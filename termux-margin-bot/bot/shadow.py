"""Sema deneyi (yalnizca paper): gercek paper islemler kullanicinin sabit semasiyla
(RISK_MODE=fixed: +%TP / -%SL ROI) acilir; AYNI sinyallerde Supertrend'in kendi cikisi
(iz suren stop + yon donusu) bakiyeye dokunmayan "golge" islemler olarak izlenir.
/karne ve panel ikisini yan yana gosterir.

Kurallar (sonucu sisirmemek icin, backtest ile ayni):
* Giris: sinyal aninda son fiyat + aleyhte kayma; stop = sinyalin Supertrend stopu.
* Boyut: islem basi risk = gercek semanin stop tutari (SL_LOSS_USDT, or. 21$), nominal en fazla
  FIXED_MARGIN_USDT x LEVERAGE; golge bakiyede bos marjin yoksa islem acilmaz.
* Stop: 1 dk mumlarla, fitil degerse stop fiyatindan + aleyhte kayma.
* Cikis: 2s kapanista Supertrend ters donerse kapanis fiyatindan (+ kayma); aksi halde stop
  yalnizca lehte tasinir. Ayni mumda kapanan coinde yeni golge giris yok.
* Komisyon her iki bacakta FEE_RATE. Funding dahil degil (gercek paper'da da yok).
* En fazla MAX_OPEN_POSITIONS acik golge islem, coin basina bir tane.
* Golge islemler gercek bakiyeyi, risk kilitlerini ve emirleri ASLA etkilemez.

Iki bagimsiz defter (`book` sutunu; slotlari, bakiyeleri ve baslangiclari ayri):
* `st`      : tum sinyallerde Supertrend cikisi (ilk deney).
* `st_real` : botun GERCEK Supertrend modu (ORION R5 / E024). Strateji risk modunda stop yuzdesi
              MAX_SL_PCT'yi asan sinyali hic uretmez; bu defter de o sinyalleri yok sayar.
              Durdurma kurali onceden yazili (docs/orion/ROADMAP.md §24): ilk kez >= 30 kapanan islem
              ve >= 28 gun saglandiginda fark (golge - gercek paper, net $) <= 0 ise aday duser.
"""

from __future__ import annotations

import copy
import logging
import sqlite3
import time
from typing import Any, Callable, Dict, List, Optional

from .risk import RiskReject, realized_pnl, size_position

log = logging.getLogger("bot.shadow")

SCHEMA = """
CREATE TABLE IF NOT EXISTS shadow_trades (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    book        TEXT NOT NULL DEFAULT 'st',
    symbol      TEXT NOT NULL,
    side        TEXT NOT NULL,
    bar_ts      INTEGER NOT NULL,   -- sinyal mumunun acilisi (ms)
    entry_ts    INTEGER NOT NULL,
    entry       REAL NOT NULL,
    qty         REAL NOT NULL,
    sl          REAL NOT NULL,
    initial_sl  REAL NOT NULL,
    status      TEXT NOT NULL,      -- open | closed
    exit_ts     INTEGER,
    exit        REAL,
    reason      TEXT,
    pnl         REAL,
    checked_ms  INTEGER,
    managed_bar INTEGER
);
CREATE INDEX IF NOT EXISTS ix_shadow_status ON shadow_trades(status);
"""
START_KEY = "shadow_start_ms"
MIN_SAMPLE = 30
NAME_REAL = "Sizin sema (gercek paper)"
NAME_SHADOW = "Supertrend (golge)"
NAME_REAL_ST = "Botun gercek Supertrend modu (golge, stop <= max)"
BOOK_ST, BOOK_REAL = "st", "st_real"
R5_MIN_N, R5_MIN_DAYS, R5_MAX_DAYS = 30, 28, 180
DAY_MS = 86_400_000


def _num(v, d, sign=False):
    from bot.fmt import num  # Turkce bicim (panel ile ayni, P4)
    return num(v, d, sign)


def start_key(book: str) -> str:
    return START_KEY if book == BOOK_ST else f"{START_KEY}:{book}"


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA.split("CREATE INDEX")[0])
    cols = [r[1] for r in conn.execute("PRAGMA table_info(shadow_trades)")]
    if "book" not in cols:  # eski tablo: mevcut satirlar ilk deneyin (st) defteri
        conn.execute("ALTER TABLE shadow_trades ADD COLUMN book TEXT NOT NULL DEFAULT 'st'")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_shadow_status ON shadow_trades(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_shadow_book ON shadow_trades(book, status)")
    conn.commit()


def enabled_for(cfg) -> bool:
    """Deney yalnizca paper'da ve gercek sema sabit TP/SL iken anlamlidir."""
    return (not cfg.is_live) and cfg.strategy == "supertrend" and cfg.fixed


def shadow_cfg(cfg):
    """Supertrend cikisli karsilastirma ayari: ayni stop tutari (R), ayni nominal tavan."""
    c = copy.copy(cfg)
    c.risk_mode = "risk"
    c.risk_per_trade_usdt = cfg.sl_loss_usdt
    c.margin_usdt = cfg.fixed_margin_usdt
    return c


class ShadowBook:
    def __init__(self, cfg, storage, strategy, price: Callable[[str], float],
                 market_info: Callable[[str], Any], candles_1m: Callable[[str, int], List[list]],
                 now: Callable[[], float] = time.time, book: str = BOOK_ST):
        if book not in (BOOK_ST, BOOK_REAL):
            raise ValueError(f"bilinmeyen golge defteri: {book}")
        self.book = book
        self.cfg = cfg
        self.scfg = shadow_cfg(cfg)
        self.storage = storage
        self.conn = storage.conn
        self.strategy = strategy
        self.price = price
        self.market_info = market_info
        self.candles_1m = candles_1m
        self.now = now
        self.last_check = 0.0
        ensure(self.conn)
        if storage.get(start_key(book)) is None:
            storage.set(start_key(book), int(now() * 1000))

    # ------------------------------------------------------------ yardimcilar
    def _open(self) -> List[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM shadow_trades WHERE status='open' AND book=? ORDER BY id",
                                 (self.book,)).fetchall()

    def _equity(self) -> float:
        row = self.conn.execute("SELECT COALESCE(SUM(pnl),0) FROM shadow_trades WHERE status='closed' AND book=?",
                                (self.book,)).fetchone()
        return float(self.cfg.paper_start_equity) + float(row[0])

    def _close(self, row: sqlite3.Row, exit_px: float, reason: str, ts_ms: int) -> None:
        pnl, _ = realized_pnl(row["side"], row["entry"], exit_px, row["qty"], self.cfg.fee_rate)
        self.conn.execute("UPDATE shadow_trades SET status='closed', exit=?, exit_ts=?, reason=?, pnl=? WHERE id=?",
                          (exit_px, ts_ms, reason, pnl, row["id"]))
        self.conn.commit()
        log.info("golge[%s] %s %s kapandi (%s): %+.2f", self.book, row["symbol"], row["side"], reason, pnl)

    # ------------------------------------------------------------ giris
    def on_signal(self, an) -> Optional[int]:
        s = an.signal
        if s is None:
            return None
        if self.book == BOOK_REAL:
            pct = getattr(s, "sl_pct", None)
            if pct is None:
                pct = s.sl_dist / an.close * 100
            if pct > self.scfg.max_sl_pct:  # gercek ST modunda strateji bu sinyali uretmez
                return None
        rows = self._open()
        if any(r["symbol"] == s.symbol for r in rows) or len(rows) >= self.cfg.max_open_positions:
            return None
        just = self.conn.execute("SELECT 1 FROM shadow_trades WHERE symbol=? AND status='closed' AND exit_ts>=? "
                                 "AND book=?", (s.symbol, an.bar_ts, self.book)).fetchone()
        if just:  # backtest gibi: ayni mumda cikilan coinde ters yone aninda donme yok
            return None
        try:
            px = float(self.price(s.symbol))
            slip = self.cfg.slippage_pct / 100
            d = 1 if s.side == "long" else -1
            entry = px * (1 + d * slip)
            sl = entry - d * s.sl_dist
            mi = self.market_info(s.symbol)
            free = self._equity() - sum(r["entry"] * r["qty"] for r in rows) / self.cfg.leverage
            plan = size_position(self.scfg, s.side, entry, sl, 0.0, mi.contract_size, mi.amount_to_precision,
                                 mi.min_amount, mi.min_cost, free)
        except RiskReject as e:
            log.info("golge[%s] %s atlandi: %s", self.book, s.symbol, e)
            return None
        ts = int(self.now() * 1000)
        cur = self.conn.execute(
            "INSERT INTO shadow_trades(book,symbol,side,bar_ts,entry_ts,entry,qty,sl,initial_sl,status,checked_ms)"
            " VALUES(?,?,?,?,?,?,?,?,?,'open',?)",
            (self.book, s.symbol, s.side, an.bar_ts, ts, entry, plan.base_qty, sl, sl, ts))
        self.conn.commit()
        return int(cur.lastrowid)

    # ------------------------------------------------------------ 2s kapanis yonetimi
    def on_analysis(self, an) -> None:
        if an.st_dir is None or an.st_line is None:
            return
        for r in self._open():
            if r["symbol"] != an.symbol or an.bar_ts <= r["bar_ts"] or r["managed_bar"] == an.bar_ts:
                continue
            d = 1 if r["side"] == "long" else -1
            self.conn.execute("UPDATE shadow_trades SET managed_bar=? WHERE id=?", (an.bar_ts, r["id"]))
            if an.st_dir != d:
                px = an.close * (1 - d * self.cfg.slippage_pct / 100)
                self._close(r, px, "ST-DONUS", int(self.now() * 1000))
                continue
            ns = self.strategy.st_stop(an.st_line, an.atr, r["side"])
            if d * (ns - r["sl"]) > 0:
                self.conn.execute("UPDATE shadow_trades SET sl=? WHERE id=?", (ns, r["id"]))
            self.conn.commit()

    # ------------------------------------------------------------ stop (1 dk mumlar)
    def check_stops(self, min_interval_s: float = 60.0) -> None:
        if self.now() - self.last_check < min_interval_s:
            return
        self.last_check = self.now()
        for r in self._open():
            since = int(r["checked_ms"] or r["entry_ts"])
            try:
                candles = self.candles_1m(r["symbol"], since)
            except Exception as e:  # noqa: BLE001 - golge hata verse de gercek islem etkilenmez
                log.warning("golge izleme %s: %s", r["symbol"], e)
                continue
            d = 1 if r["side"] == "long" else -1
            closed = False
            for c in candles:
                if c[0] < r["entry_ts"] - 59_999:  # giris dakikasindan once
                    continue
                hi, lo = float(c[2]), float(c[3])
                if (lo <= r["sl"]) if d == 1 else (hi >= r["sl"]):
                    px = r["sl"] * (1 - d * self.cfg.slippage_pct / 100)
                    reason = "IZ-STOP" if r["sl"] != r["initial_sl"] else "SL"
                    self._close(r, px, reason, int(c[0]) + 60_000)
                    closed = True
                    break
            if not closed and len(candles) >= 2:
                self.conn.execute("UPDATE shadow_trades SET checked_ms=? WHERE id=?",
                                  (max(since, int(candles[-1][0])), r["id"]))
                self.conn.commit()


# ---------------------------------------------------------------- rapor
def _stats(pnls: List[float], n_open: int) -> Dict[str, Any]:
    n = len(pnls)
    w = sum(1 for p in pnls if p > 0)
    gw = sum(p for p in pnls if p > 0)
    gl = -sum(p for p in pnls if p <= 0)
    cum = peak = mdd = 0.0
    streak = best = 0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        mdd = max(mdd, peak - cum)
        streak = streak + 1 if p <= 0 else 0
        best = max(best, streak)
    return {"n": n, "open": n_open, "win_pct": round(w / n * 100, 1) if n else None,
            "net": round(sum(pnls), 2), "pf": round(gw / gl, 2) if gl else None,
            "max_dd": round(mdd, 2), "max_loss_streak": best, "enough": n >= MIN_SAMPLE}


def r5_decision(n: int, days: float, diff: Optional[float]) -> Optional[str]:
    """On kayitli durdurma (E024): None = henuz karar yok; dustu / aday_insana / yetersiz."""
    if n >= R5_MIN_N and days >= R5_MIN_DAYS:
        return "dustu" if diff is None or diff <= 0 else "aday_insana"
    if days >= R5_MAX_DAYS:
        return "yetersiz"
    return None


def _kv_int(conn, key) -> Optional[int]:
    row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return int(row[0]) if row and row[0] is not None else None


def _real(conn, mode, start):
    closed = conn.execute("SELECT pnl_usdt FROM trades WHERE status='closed' AND mode=? AND opened_at>=? "
                          "ORDER BY closed_at", (mode, start)).fetchall()
    n_open = conn.execute("SELECT COUNT(*) FROM trades WHERE status='open' AND mode=? AND opened_at>=?",
                          (mode, start)).fetchone()[0]
    return _stats([float(r[0] or 0) for r in closed], int(n_open))


def _book(conn, book):
    closed = conn.execute("SELECT pnl FROM shadow_trades WHERE status='closed' AND book=? ORDER BY exit_ts, id",
                          (book,)).fetchall()
    n_open = conn.execute("SELECT COUNT(*) FROM shadow_trades WHERE status='open' AND book=?", (book,)).fetchone()[0]
    return _stats([float(r[0] or 0) for r in closed], int(n_open))


def report(conn: sqlite3.Connection, mode: str = "paper", now_ms: Optional[int] = None) -> Dict[str, Any]:
    """Defterlerin baslangicindan beri sonuclari + R5 (E024) durumu. Tablo yoksa bos rapor."""
    try:
        start = _kv_int(conn, START_KEY)
        if start is None:
            return {"active": False, "since": None, "rows": []}
        cols = [r[1] for r in conn.execute("PRAGMA table_info(shadow_trades)")]
        if "book" not in cols:  # bot henuz yeni surumle baslamadi: eski tek defter
            sh = conn.execute("SELECT pnl FROM shadow_trades WHERE status='closed' ORDER BY exit_ts, id").fetchall()
            sh_open = conn.execute("SELECT COUNT(*) FROM shadow_trades WHERE status='open'").fetchone()[0]
            return {"active": True, "since": start, "rows": [
                {"name": NAME_REAL, **_real(conn, mode, start)},
                {"name": NAME_SHADOW, **_stats([float(r[0] or 0) for r in sh], int(sh_open))}], "r5": None}
        rows = [{"name": NAME_REAL, **_real(conn, mode, start)}, {"name": NAME_SHADOW, **_book(conn, BOOK_ST)}]
        r5 = None
        s5 = _kv_int(conn, start_key(BOOK_REAL))
        if s5 is not None:
            real5, sh5 = _real(conn, mode, s5), _book(conn, BOOK_REAL)
            rows.append({"name": NAME_REAL_ST, **sh5})
            now = int(time.time() * 1000) if now_ms is None else now_ms
            days = (now - s5) / DAY_MS
            diff = round(sh5["net"] - real5["net"], 2)
            r5 = {"since": s5, "days": round(days, 1), "real": real5, "shadow": sh5, "diff": diff,
                  "min_n": R5_MIN_N, "min_days": R5_MIN_DAYS, "max_days": R5_MAX_DAYS,
                  "decision": r5_decision(sh5["n"], days, diff)}
    except sqlite3.OperationalError:
        return {"active": False, "since": None, "rows": []}
    return {"active": True, "since": start, "rows": rows, "r5": r5}


def report_text(rep: Dict[str, Any], esc=lambda s: s, ts_str=None, live: bool = False) -> str:
    lines = ["\n⚖️ <b>Sema deneyi</b> (ayni sinyaller, yalnizca paper)"]
    if live:
        lines.append("Canli modda kapali.")
        return "\n".join(lines)
    if not rep.get("active"):
        lines.append("Deney baslamadi (paper modda ve RISK_MODE=fixed iken bot acilinca baslar).")
        return "\n".join(lines)
    since = ts_str(rep["since"]) if ts_str else str(rep["since"])
    lines.append(f"Baslangic {esc(since)}")
    for r in rep["rows"]:
        if not r["n"]:
            lines.append(f"{esc(r['name'])}: kapanan islem yok · acik {r['open']}")
            continue
        pf = f"{_num(r['pf'], 2)}" if r["pf"] is not None else "-"
        warn = "" if r["enough"] else " ⚠️ az ornek"
        lines.append(f"{esc(r['name'])}: n={r['n']} · kazanma %{_num(r['win_pct'], 0)} · net {_num(r['net'], 2, True)}$ · "
                     f"KF {pf} · en buyuk dusus {_num(r['max_dd'], 2)}$ · en uzun kayip serisi {r['max_loss_streak']}"
                     f" · acik {r['open']}{warn}")
    r5 = rep.get("r5")
    if r5:
        verdict = {None: "karar icin bekleniyor", "dustu": "ADAY DUSTU (fark <= 0)",
                   "aday_insana": "fark > 0: karar sizin (ayar degismez)", "yetersiz": "180 gunde yeterli islem yok"}
        lines.append(f"R5 (E024) gercek ST modu - sizin sema: fark {_num(r5['diff'], 2, True)}$ · golge kapanan "
                     f"{r5['shadow']['n']}/{r5['min_n']} · {_num(r5['days'], 0)}/{r5['min_days']} gun · "
                     f"{verdict.get(r5['decision'], r5['decision'])}")
    lines.append(f"<i>Golge islemler bakiyeyi etkilemez. {MIN_SAMPLE} islemden azi istatistik degildir; "
                 "gecmis sonuc gelecegi garanti etmez.</i>")
    return "\n".join(lines)

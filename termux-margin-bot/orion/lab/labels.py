"""A1: sinyal hafizasi. Her Supertrend sinyali (botun stratejisi, ayni ayarlar) icin:
* o anki davranis olculeri (Faz 3, sinyal mumunun KAPANISINDA bilinen),
* iki cikis semasinin gercek sonucu: FX = kullanici semasi (sabit +%TP / -%SL ROI),
  ST = Supertrend iz suren stop + yon donusu,
* (l2) her islemin acik kaldigi surede GERCEKLESEN funding odemeleri.

Cikis mantigi `bot/backtest.py` ile birebir aynidir (giris bir sonraki mum acilisi + kayma, ayni mumda
once stop, stop fitille, ST donusu kapanista). Fark: backtest coin basina tek pozisyon tasir ve acik
pozisyon varken gelen sinyali atlar; burada HER sinyal bagimsiz etiketlenir (meta-etiketleme).
`*_pnl` backtest ile ayni kalir (funding haric); funding ayri `*_funding` sutununda.

Funding kurali: Binance'te oran pozitifse long oder, short alir. Odeme ani `ts` icin
giris_zamani <= ts < cikis_mumu_kapanisi olan her funding sayilir; nominal = miktar x o anki mumun
acilis fiyati. Islem suresi funding verisiyle kapsanmiyorsa (veri yok / ay henuz yayinlanmadi) NULL;
raporlar bu islemleri ayrica sayar, uydurmaz.

Kismi yeniden hesap: coin icin daha once etiket varsa yalnizca son etiketlenmis mumdan ve son
PENDING_DAYS gundeki hala acik / funding'i henuz yayinlanmamis islemlerden itibaren hesaplanir (daha
eski bir bosluk kalirsa `etiketle --tam` kapatir). Gecmise bagli gostergeler (EMA200, ADX, Supertrend) icin
WARMUP_BARS mumluk isinma payi kullanilir; tam hesapla esitligi testte dogrulanir.
`build(full=True)` her seyi bastan kurar.

R birimi: net K/Z / SL_LOSS_USDT (ikisinde de islem basi hedef zarar ayni, or. 21$).
"""

from __future__ import annotations

import bisect
import copy
import json
import math
import sqlite3
from typing import Dict, List, Optional, Sequence, Tuple

from bot.config import Settings
from bot.risk import RiskReject, realized_pnl, size_fixed, size_position
from bot.strategy import Strategy

from .. import TF_MS
from ..features import behavior as B

LABEL_VERSION = "l5"   # l5: ST donus cikisi kaymali (bot/backtest.py ile ayni; l3: olcu surumu f2)
WARMUP_BARS = 3000           # ~250 gun: EMA200 tohum etkisi e^-30 duzeyinde
FUNDING_GAP_MS = 9 * 3_600_000   # en seyrek (8s) funding araligi + pay
PENDING_DAYS = 90            # kismi hesapta geri bakilan bekleyen (acik / funding'i gelmemis) islem penceresi
REJECTED = "RED"             # risk motoru pozisyonu reddetti (islem yok; acik islem sanilmasin)

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
    symbol TEXT NOT NULL, bar_ts INTEGER NOT NULL, side TEXT NOT NULL,
    label_version TEXT NOT NULL, feature_version TEXT NOT NULL,
    entry_ts INTEGER, entry REAL, sl_dist REAL,
    fx_exit_ts INTEGER, fx_exit REAL, fx_reason TEXT, fx_pnl REAL,
    st_exit_ts INTEGER, st_exit REAL, st_reason TEXT, st_pnl REAL,
    features TEXT, fx_funding REAL, st_funding REAL,
    PRIMARY KEY (symbol, bar_ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS label_runs (symbol TEXT PRIMARY KEY, label_version TEXT, last_bar INTEGER, n INTEGER);
"""
COLS = ("symbol", "bar_ts", "side", "label_version", "feature_version", "entry_ts", "entry", "sl_dist",
        "fx_exit_ts", "fx_exit", "fx_reason", "fx_pnl", "st_exit_ts", "st_exit", "st_reason", "st_pnl",
        "features", "fx_funding", "st_funding")


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    if "mx_n" not in {r[1] for r in conn.execute("PRAGMA table_info(label_runs)")}:
        conn.execute("ALTER TABLE label_runs ADD COLUMN mx_n INTEGER")
    have = {r[1] for r in conn.execute("PRAGMA table_info(signals)")}
    for col in ("fx_funding", "st_funding"):  # l1 veritabanlari (telefon) icin
        if col not in have:
            conn.execute(f"ALTER TABLE signals ADD COLUMN {col} REAL")  # nosec B608 - sabit sutun adi


def schemes(base: Optional[Settings] = None):
    """(FX, ST) ayarlari: kodun varsayilanlari = kullanicinin semasi."""
    fx = copy.copy(base or Settings())
    fx.risk_mode = "fixed"
    st = copy.copy(fx)
    st.risk_mode = "risk"
    st.risk_per_trade_usdt = fx.sl_loss_usdt
    st.margin_usdt = fx.fixed_margin_usdt
    return fx, st


def _a2p(x: float) -> float:
    return math.floor(x * 1e5) / 1e5


def _simulate(cfg, strat, ind, candles, i: int, side: str, sl_dist: float):
    """i: sinyal mumu. Donus (entry_ts, entry, exit_ts, exit, reason, pnl, qty); veri bittiyse exit None."""
    nxt = candles[i + 1]
    slip = cfg.slippage_pct / 100
    d = 1 if side == "long" else -1
    entry = nxt[1] * (1 + d * slip)
    try:
        if cfg.fixed:
            plan = size_fixed(cfg, side, entry, 1.0, _a2p, None, 5.0, cfg.paper_start_equity)
            sl, tp = plan.sl, plan.tp
        else:
            sl = entry - d * sl_dist
            plan = size_position(cfg, side, entry, sl, 0.0, 1.0, _a2p, None, 5.0, cfg.paper_start_equity)
            tp = 0.0
    except RiskReject:
        return None
    qty, initial = plan.base_qty, sl
    for j in range(i + 1, len(candles)):
        c = candles[j]
        hi, lo, cl = c[2], c[3], c[4]
        exit_px = None
        if cfg.trailing:
            if (lo <= sl) if d == 1 else (hi >= sl):
                exit_px = sl * (1 - d * slip)
                reason = "IZ-STOP" if sl != initial else "SL"
            elif ind["std"][j] is not None and ind["std"][j] != d:
                exit_px, reason = cl * (1 - d * slip), "ST-DONUS"   # l5: piyasa emri kaymali
            elif ind["std"][j] == d and ind["stl"][j] is not None and ind["atr"][j] is not None:
                ns = strat.st_stop(ind["stl"][j], ind["atr"][j], side)
                if d * (ns - sl) > 0:
                    sl = ns
        else:
            if (lo <= sl) if d == 1 else (hi >= sl):
                exit_px, reason = sl * (1 - d * slip), "SL"
            elif (hi >= tp) if d == 1 else (lo <= tp):
                exit_px, reason = tp, "TP"
        if exit_px is not None:
            pnl, _ = realized_pnl(side, entry, exit_px, qty, cfg.fee_rate)
            return nxt[0], entry, c[0] + TF_MS, exit_px, reason, pnl, qty
    return nxt[0], entry, None, None, None, None, qty


def funding_pnl(side: str, qty: float, entry_ts: int, exit_ts: Optional[int], funding: Sequence[Tuple[int, float]],
                fts: Sequence[int], open_at: Dict[int, float]) -> Optional[float]:
    """Islem suresince funding K/Z'si ($). Pozitif oranda long oder (negatif deger)."""
    if exit_ts is None or not fts:
        return None
    if fts[0] > entry_ts or fts[-1] < exit_ts - FUNDING_GAP_MS:
        return None  # sure funding verisiyle kapsanmiyor
    d = 1 if side == "long" else -1
    total = 0.0
    for k in range(bisect.bisect_left(fts, entry_ts), bisect.bisect_left(fts, exit_ts)):
        ts, rate = funding[k]
        px = open_at.get(ts - ts % TF_MS)
        if px is None:
            return None  # o anin fiyati yok: uydurma
        total -= d * qty * px * rate
    return total


def label_symbol(rows: Sequence[tuple], btc_rows=None, funding=(), oi=None, base: Optional[Settings] = None,
                 btc: Optional[tuple] = None, from_bar: int = 0, mx: Optional[Dict] = None) -> List[Dict]:
    """rows: orion kline satirlari (sirali). from_bar verilirse yalnizca bar_ts >= from_bar sinyalleri."""
    fx, st = schemes(base)
    strat = Strategy(fx)
    candles = [[r[0], r[1], r[2], r[3], r[4], r[5]] for r in rows]
    if len(candles) < strat.min_bars + 2:
        return []
    ind = strat.compute(candles)
    feats = B.compute(rows, btc_rows, funding, oi, btc=btc, mx=mx)
    fts = [f[0] for f in funding]
    open_at = {r[0]: r[1] for r in rows}
    out = []
    first = max(strat.min_bars - 1, 1)
    if from_bar:
        first = max(first, bisect.bisect_left([c[0] for c in candles], from_bar))
    for i in range(first, len(candles) - 1):
        try:
            an = strat.evaluate("X", ind, i, None, None, require_market=False)
        except ValueError:
            continue
        s = an.signal
        if s is None:
            continue
        a = _simulate(fx, strat, ind, candles, i, s.side, s.sl_dist)
        b = _simulate(st, strat, ind, candles, i, s.side, s.sl_dist)
        if a is None and b is None:
            continue
        f = {k: v for k, v in feats[i].items() if k != "t"}
        rec = {"bar_ts": candles[i][0], "side": s.side, "sl_dist": s.sl_dist, "features": f,
               "entry_ts": (a or b)[0], "entry": (a or b)[1]}
        for pre, res in (("fx", a), ("st", b)):
            rec.update({f"{pre}_exit_ts": res and res[2], f"{pre}_exit": res and res[3],
                        f"{pre}_reason": res[4] if res else REJECTED, f"{pre}_pnl": res and res[5],
                        f"{pre}_funding": res and funding_pnl(s.side, res[6], res[0], res[2], funding, fts, open_at)})
        out.append(rec)
    return out


def store(conn: sqlite3.Connection, symbol: str, recs: List[Dict], from_bar: int = 0) -> None:
    """from_bar=0: coinin tum etiketleri degisir; aksi halde yalnizca bar_ts >= from_bar olanlar."""
    ensure(conn)
    conn.execute("DELETE FROM signals WHERE symbol=? AND bar_ts>=?", (symbol, from_bar))
    conn.executemany(
        f"INSERT OR REPLACE INTO signals ({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))})",  # nosec B608
        [(symbol, r["bar_ts"], r["side"], LABEL_VERSION, B.FEATURE_VERSION, r["entry_ts"], r["entry"], r["sl_dist"],
          r["fx_exit_ts"], r["fx_exit"], r["fx_reason"], r["fx_pnl"], r["st_exit_ts"], r["st_exit"], r["st_reason"],
          r["st_pnl"], json.dumps(r["features"], separators=(",", ":")), r["fx_funding"], r["st_funding"])
         for r in recs])


def _resume_point(conn: sqlite3.Connection, symbol: str, last_bar: int) -> int:
    """Yeniden hesabin baslayacagi sinyal zamani: son etiketlenen mum ya da hala acik / funding'i
    henuz bilinmeyen en eski islem (sonra gelen veriyle tamamlanabilir)."""
    row = conn.execute("SELECT MIN(bar_ts) FROM signals WHERE symbol=? AND bar_ts>=? AND ("
                       "(fx_exit_ts IS NULL AND IFNULL(fx_reason,'')!=?) OR (st_exit_ts IS NULL AND IFNULL(st_reason,'')!=?) "
                       "OR (fx_pnl IS NOT NULL AND fx_funding IS NULL) OR (st_pnl IS NOT NULL AND st_funding IS NULL))",
                       (symbol, last_bar - PENDING_DAYS * 86_400_000, REJECTED, REJECTED)).fetchone()
    return min(last_bar, row[0]) if row and row[0] is not None else last_bar


def build(conn: sqlite3.Connection, symbols: Sequence[str], progress=lambda s: None,
          full: bool = False) -> Dict[str, int]:
    """Sinyal hafizasini kurar. Ayni etiket surumu ve son mum degismediyse coini atlar; degistiyse
    yalnizca yeni kismi hesaplar (full=True: her coini bastan)."""
    ensure(conn)
    btc_rows = B.load(conn, "BTC")[0]
    btc = B.btc_maps(btc_rows) if btc_rows else None
    done = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT symbol, label_version, last_bar FROM label_runs")}
    mx_done = {r[0]: r[1] for r in conn.execute("SELECT symbol, mx_n FROM label_runs")}

    def mx_count(sym: str, upto: int) -> int:
        return conn.execute("SELECT COUNT(*) FROM metrics2h WHERE symbol=? AND bucket<=?", (sym, upto)).fetchone()[0]
    st = {"coins": 0, "partial": 0, "skipped": 0, "signals": 0}
    for k, sym in enumerate(symbols, 1):
        last = conn.execute("SELECT MAX(open_time) FROM klines WHERE symbol=?", (sym,)).fetchone()[0]
        if last is None:
            continue
        prev = done.get(sym)
        # etiketlenmis donemde metrics (trader verisi) sonradan indiyse eski sinyallerin olculeri eskidir -> bastan
        mx_stale = bool(prev) and (mx_done.get(sym) or 0) != mx_count(sym, prev[1])
        if not full and prev == (LABEL_VERSION, last) and not mx_stale:
            st["skipped"] += 1
            continue
        from_bar = 0
        if not full and prev and prev[0] == LABEL_VERSION and not mx_stale:
            from_bar = _resume_point(conn, sym, prev[1])
            since = from_bar - WARMUP_BARS * TF_MS
            rows, fund, oi = B.load(conn, sym, since_ms=since)
            mx = B.load_mx(conn, sym, since)
            st["partial"] += 1
        else:
            rows, fund, oi = B.load(conn, sym)
            mx = B.load_mx(conn, sym)
        recs = label_symbol(rows, None, fund, oi, btc=btc, from_bar=from_bar, mx=mx)
        store(conn, sym, recs, from_bar)
        n = conn.execute("SELECT COUNT(*) FROM signals WHERE symbol=?", (sym,)).fetchone()[0]
        conn.execute("INSERT OR REPLACE INTO label_runs (symbol, label_version, last_bar, n, mx_n) VALUES (?,?,?,?,?)",
                     (sym, LABEL_VERSION, last, n, mx_count(sym, last)))
        conn.commit()
        st["coins"] += 1
        st["signals"] += len(recs)
        if k % 50 == 0:
            progress(f"{k}/{len(symbols)} coin · {st['signals']} sinyal")
    return st

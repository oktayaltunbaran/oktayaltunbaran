"""A1: sinyal hafizasi. Her Supertrend sinyali (botun stratejisi, ayni ayarlar) icin:
* o anki davranis olculeri (Faz 3, sinyal mumunun KAPANISINDA bilinen),
* iki cikis semasinin gercek sonucu: FX = kullanici semasi (sabit +%TP / -%SL ROI),
  ST = Supertrend iz suren stop + yon donusu.

Cikis mantigi `bot/backtest.py` ile birebir aynidir (giris bir sonraki mum acilisi + kayma, ayni mumda
once stop, stop fitille, ST donusu kapanista). Fark: backtest coin basina tek pozisyon tasir ve acik
pozisyon varken gelen sinyali atlar; burada HER sinyal bagimsiz etiketlenir (meta-etiketleme).
`tests/test_orion_labels.py` backtest'in actigi islemlerin buradaki etiketlerle ayni oldugunu dogrular.

R birimi: net K/Z / SL_LOSS_USDT (ikisinde de islem basi hedef zarar ayni, or. 21$).
"""

from __future__ import annotations

import copy
import json
import math
import sqlite3
from typing import Dict, List, Optional, Sequence

from bot.config import Settings
from bot.risk import RiskReject, realized_pnl, size_fixed, size_position
from bot.strategy import Strategy

from .. import TF_MS
from ..features import behavior as B

LABEL_VERSION = "l1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
    symbol TEXT NOT NULL, bar_ts INTEGER NOT NULL, side TEXT NOT NULL,
    label_version TEXT NOT NULL, feature_version TEXT NOT NULL,
    entry_ts INTEGER, entry REAL, sl_dist REAL,
    fx_exit_ts INTEGER, fx_exit REAL, fx_reason TEXT, fx_pnl REAL,
    st_exit_ts INTEGER, st_exit REAL, st_reason TEXT, st_pnl REAL,
    features TEXT,
    PRIMARY KEY (symbol, bar_ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS label_runs (symbol TEXT PRIMARY KEY, label_version TEXT, last_bar INTEGER, n INTEGER);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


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
    """i: sinyal mumu. Donus (entry_ts, entry, exit_ts, exit, reason, pnl) ya da veri bitti ise exit None."""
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
                exit_px, reason = cl, "ST-DONUS"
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
            return nxt[0], entry, c[0] + TF_MS, exit_px, reason, pnl
    return nxt[0], entry, None, None, None, None


def label_symbol(rows: Sequence[tuple], btc_rows=None, funding=(), oi=None,
                 base: Optional[Settings] = None) -> List[Dict]:
    """rows: orion kline satirlari (sirali). Her sinyal icin bir sozluk."""
    fx, st = schemes(base)
    strat = Strategy(fx)
    candles = [[r[0], r[1], r[2], r[3], r[4], r[5]] for r in rows]
    if len(candles) < strat.min_bars + 2:
        return []
    ind = strat.compute(candles)
    feats = B.compute(rows, btc_rows, funding, oi)
    out = []
    for i in range(max(strat.min_bars - 1, 1), len(candles) - 1):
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
                        f"{pre}_reason": res and res[4], f"{pre}_pnl": res and res[5]})
        out.append(rec)
    return out


def store(conn: sqlite3.Connection, symbol: str, recs: List[Dict]) -> None:
    ensure(conn)
    conn.execute("DELETE FROM signals WHERE symbol=? AND label_version=?", (symbol, LABEL_VERSION))
    conn.executemany(
        "INSERT OR REPLACE INTO signals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(symbol, r["bar_ts"], r["side"], LABEL_VERSION, B.FEATURE_VERSION, r["entry_ts"], r["entry"], r["sl_dist"],
          r["fx_exit_ts"], r["fx_exit"], r["fx_reason"], r["fx_pnl"], r["st_exit_ts"], r["st_exit"], r["st_reason"],
          r["st_pnl"], json.dumps(r["features"], separators=(",", ":"))) for r in recs])


def build(conn: sqlite3.Connection, symbols: Sequence[str], progress=lambda s: None) -> Dict[str, int]:
    """Sinyal hafizasini (yeniden) kurar. Ayni etiket surumu ve son mum degismediyse coini atlar."""
    ensure(conn)
    btc = B.load(conn, "BTC")[0] or None
    done = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT symbol, label_version, last_bar FROM label_runs")}
    st = {"coins": 0, "skipped": 0, "signals": 0}
    for k, sym in enumerate(symbols, 1):
        rows, fund, oi = B.load(conn, sym)
        if not rows:
            continue
        if done.get(sym) == (LABEL_VERSION, rows[-1][0]):
            st["skipped"] += 1
            continue
        recs = label_symbol(rows, btc, fund, oi)
        store(conn, sym, recs)
        conn.execute("INSERT OR REPLACE INTO label_runs VALUES (?,?,?,?)", (sym, LABEL_VERSION, rows[-1][0], len(recs)))
        conn.commit()
        st["coins"] += 1
        st["signals"] += len(recs)
        if k % 50 == 0:
            progress(f"{k}/{len(symbols)} coin · {st['signals']} sinyal")
    return st

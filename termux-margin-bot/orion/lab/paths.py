"""R2: yol etiketleri (l4). Her sinyal icin giristen itibaren mum mum fiyat yolu + MFE/MAE.

Amac: R3'teki cikis ailelerini mumlari yeniden okumadan, birebir ayni kurallarla sinamak.

Mum basina 5 deger (float64, sikistirilmis blob):
  high, low, close  : ham fiyat
  stop              : o mumun KAPANISINDA hesaplanan Supertrend stop seviyesi (sinyalin yonu icin,
                      strat.st_stop). Kodlama: Supertrend sinyal yonunde ise sayi; ters yone donduyse
                      NaN (ST-DONUS); yonde ama cizgi/ATR yoksa +inf; yon bilinmiyorsa -inf.
  atr               : o mumun kapanisindaki ATR
Her deger yalnizca o mumun kapanisina kadar bilinen veriden gelir (bakis-ileri testi).

Yol uzunlugu: giris mumundan iki cikisin (FX, ST) sonuncusundan PAD_BARS sonrasina kadar, en az
PAD_BARS mum, en cok MAX_BARS. Veri bittiyse yol kisadir ve `end_reason="veri"` (sonra uzatilir).

MFE / MAE (sinyal yonunde kesirli getiri, giris fiyatina gore): FX islemi suresince, ST islemi
suresince ve ilk 12 / 48 / 120 mumda. Mum ici sira bilinmez: ayni mumdaki yuksek ve dusuk ikisi de sayilir.
"""

from __future__ import annotations

import json
import math
import sqlite3
import zlib
from array import array
from typing import Dict, List, Optional, Sequence, Tuple

from bot.risk import RiskReject, realized_pnl, size_fixed, size_position
from bot.strategy import Strategy

from .. import TF, TF_MS
from . import labels as L

PATH_VERSION = "l4"
PAD_BARS = 120
MAX_BARS = 1000
HORIZONS = (12, 48, 120)
FIELDS = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS paths (
    symbol TEXT NOT NULL, bar_ts INTEGER NOT NULL, path_version TEXT NOT NULL,
    side TEXT NOT NULL, entry_ts INTEGER NOT NULL, entry REAL NOT NULL, sl_dist REAL NOT NULL,
    n INTEGER NOT NULL, end_reason TEXT NOT NULL, blob BLOB NOT NULL, exc TEXT NOT NULL,
    PRIMARY KEY (symbol, bar_ts)) WITHOUT ROWID;
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def encode(vals: Sequence[float]) -> bytes:
    return zlib.compress(array("d", vals).tobytes(), 6)


def decode(blob: bytes) -> List[Tuple[float, float, float, float, float]]:
    a = array("d")
    a.frombytes(zlib.decompress(blob))
    return [tuple(a[i:i + FIELDS]) for i in range(0, len(a), FIELDS)]  # type: ignore[misc]


def _stop_code(strat: Strategy, ind: dict, j: int, side: str) -> float:
    d = 1 if side == "long" else -1
    sd = ind["std"][j]
    if sd is None:
        return -math.inf
    if sd != d:
        return math.nan
    if ind["stl"][j] is None or ind["atr"][j] is None:
        return math.inf
    return strat.st_stop(ind["stl"][j], ind["atr"][j], side)


def excursions(path: Sequence[tuple], entry: float, side: str, upto: Dict[str, Optional[int]]) -> Dict:
    """upto: ad -> son mum indeksi (dahil) ya da None. Kesirli getiri, sinyal yonunde."""
    d = 1 if side == "long" else -1
    out = {}
    for name, last in upto.items():
        if last is None or last < 0:
            out[name] = None
            continue
        seg = path[:last + 1]
        fav = [d * ((p[0] if d == 1 else p[1]) / entry - 1) for p in seg]
        adv = [d * ((p[1] if d == 1 else p[0]) / entry - 1) for p in seg]
        k = max(range(len(fav)), key=fav.__getitem__)
        out[name] = {"mfe": max(fav), "mae": min(adv), "mfe_bar": k, "bars": len(seg)}
    return out


def build_symbol(rows: Sequence[tuple], sigs: Sequence[tuple], base=None) -> List[Dict]:
    """rows: orion kline satirlari; sigs: (bar_ts, side, entry_ts, entry, sl_dist, fx_exit_ts, st_exit_ts[, (fx_red, st_red)]).
    Risk motorunun reddettigi (RED) cikisin zamani yoktur; yol bu yuzden "veri" (kesik) sayilmaz."""
    fx, _st = L.schemes(base)
    strat = Strategy(fx)
    candles = [[r[0], r[1], r[2], r[3], r[4], r[5]] for r in rows]
    if len(candles) < strat.min_bars + 2:
        return []
    ind = strat.compute(candles)
    idx = {c[0]: i for i, c in enumerate(candles)}
    out = []
    for sig in sigs:
        bar_ts, side, ets, entry, sld, fxe, ste = sig[:7]
        red = sig[7] if len(sig) > 7 else (False, False)
        j0 = idx.get(ets)
        if j0 is None:
            continue
        ex = [(e - TF_MS - ets) // TF_MS for e in (fxe, ste) if e is not None]   # cikis mumunun yoldaki indeksi
        want = max([PAD_BARS - 1] + [x + PAD_BARS for x in ex])
        want = min(want, MAX_BARS - 1)
        last = min(j0 + want, len(candles) - 1)
        vals: List[float] = []
        for j in range(j0, last + 1):
            c = candles[j]
            vals += [c[2], c[3], c[4], _stop_code(strat, ind, j, side), ind["atr"][j] if ind["atr"][j] is not None else math.nan]
        path = [tuple(vals[i:i + FIELDS]) for i in range(0, len(vals), FIELDS)]
        n = len(path)
        complete = (fxe is not None or red[0]) and (ste is not None or red[1]) and n >= want + 1
        fx_j = None if fxe is None else (fxe - TF_MS - ets) // TF_MS
        st_j = None if ste is None else (ste - TF_MS - ets) // TF_MS
        upto = {"fx": fx_j, "st": st_j, **{f"h{h}": (h - 1 if n >= h else None) for h in HORIZONS}}
        out.append({"bar_ts": bar_ts, "side": side, "entry_ts": ets, "entry": entry, "sl_dist": sld, "n": n,
                    "end_reason": "tam" if complete else "veri", "blob": encode(vals),
                    "exc": excursions(path, entry, side, upto)})
    return out


def build(conn: sqlite3.Connection, symbols: Sequence[str], min_qv: float = 20e6, full: bool = False,
          progress=lambda s: None) -> Dict:
    """Artimli: yalnizca yolu olmayan ya da yolu veri bitimiyle kesilmis sinyaller hesaplanir."""
    from ..features import behavior as B
    L.ensure(conn)
    ensure(conn)
    st = {"coins": 0, "paths": 0, "skipped": 0}
    for k, sym in enumerate(symbols, 1):
        have = {} if full else dict(conn.execute(
            "SELECT bar_ts, end_reason FROM paths WHERE symbol=? AND path_version=?", (sym, PATH_VERSION)))
        todo = []
        for bt, side, ets, entry, sld, fxe, ste, fxr, str_, feats in conn.execute(
                "SELECT bar_ts, side, entry_ts, entry, sl_dist, fx_exit_ts, st_exit_ts, fx_reason, st_reason, features FROM signals "
                "WHERE symbol=? AND entry IS NOT NULL ORDER BY bar_ts", (sym,)):
            q = json.loads(feats).get("quote_vol_30d")
            if min_qv and (q is None or q < min_qv):
                continue
            if have.get(bt) == "tam":
                continue
            todo.append((bt, side, ets, entry, sld, fxe, ste, (fxr == L.REJECTED, str_ == L.REJECTED)))
        if not todo:
            st["skipped"] += 1
            continue
        rows = B.load(conn, sym, TF, max(0, todo[0][0] - L.WARMUP_BARS * TF_MS))[0]
        recs = build_symbol(rows, todo)
        conn.executemany("INSERT OR REPLACE INTO paths VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         [(sym, r["bar_ts"], PATH_VERSION, r["side"], r["entry_ts"], r["entry"], r["sl_dist"],
                           r["n"], r["end_reason"], r["blob"], json.dumps(r["exc"], sort_keys=True)) for r in recs])
        conn.commit()
        st["coins"] += 1
        st["paths"] += len(recs)
        if k % 50 == 0:
            progress(f"{k}/{len(symbols)} coin · {st['paths']} yol")
    return st


# ------------------------------------------------------------------ yoldan cikis (bot/backtest.py ile ayni)
def replay_fx(path, entry: float, side: str, cfg, free: float):
    """Sabit hedef: once stop (fitil + kayma), sonra hedef. (j, cikis, neden, K/Z) ya da yol bittiyse None."""
    try:
        plan = size_fixed(cfg, side, entry, 1.0, L._a2p, None, 5.0, free)
    except RiskReject:
        return "RED"
    d = 1 if side == "long" else -1
    slip = cfg.slippage_pct / 100
    for j, (hi, lo, _c, _s, _a) in enumerate(path):
        x = None
        if (lo <= plan.sl) if d == 1 else (hi >= plan.sl):
            x, why = plan.sl * (1 - d * slip), "SL"
        elif (hi >= plan.tp) if d == 1 else (lo <= plan.tp):
            x, why = plan.tp, "TP"
        if x is not None:
            return j, x, why, realized_pnl(side, entry, x, plan.base_qty, cfg.fee_rate)[0]
    return None


def replay_st(path, entry: float, side: str, sl_dist: float, cfg, free: float):
    """Supertrend: borsadaki stop (fitil), 2s kapanista donus, stop yalnizca lehte (sonraki mumdan)."""
    d = 1 if side == "long" else -1
    try:
        plan = size_position(cfg, side, entry, entry - d * sl_dist, 0.0, 1.0, L._a2p, None, 5.0, free)
    except RiskReject:
        return "RED"
    sl = initial = entry - d * sl_dist
    slip = cfg.slippage_pct / 100
    for j, (hi, lo, cl, stop, _a) in enumerate(path):
        x = None
        if (lo <= sl) if d == 1 else (hi >= sl):
            x, why = sl * (1 - d * slip), ("IZ-STOP" if sl != initial else "SL")
        elif math.isnan(stop):
            x, why = cl * (1 - d * slip), "ST-DONUS"
        elif math.isfinite(stop) and d * (stop - sl) > 0:
            sl = stop
        if x is not None:
            return j, x, why, realized_pnl(side, entry, x, plan.base_qty, cfg.fee_rate)[0]
    return None


def check(conn: sqlite3.Connection, symbols: Optional[Sequence[str]] = None) -> Dict:
    """R2 kapisi: yoldan yeniden oynatilan FX ve ST cikislari l3 etiketleriyle birebir ayni mi."""
    fx, st = L.schemes()
    out = {"checked": 0, "fx_bad": 0, "st_bad": 0, "open": 0, "examples": []}
    q = ("SELECT p.symbol, p.bar_ts, p.side, p.entry, p.sl_dist, p.entry_ts, p.blob, s.fx_exit_ts, s.fx_reason, "
         "s.fx_pnl, s.st_exit_ts, s.st_reason, s.st_pnl FROM paths p JOIN signals s USING (symbol, bar_ts) "
         "WHERE p.path_version=?")
    for sym, bt, side, entry, sld, ets, blob, fxe, fxr, fxp, ste, str_, stp in conn.execute(q, (PATH_VERSION,)):
        if symbols and sym not in symbols:
            continue
        path = decode(blob)
        out["checked"] += 1
        for name, got, (e, r, p) in (("fx", replay_fx(path, entry, side, fx, fx.paper_start_equity), (fxe, fxr, fxp)),
                                     ("st", replay_st(path, entry, side, sld, st, st.paper_start_equity), (ste, str_, stp))):
            if r == L.REJECTED:
                ok = got == "RED"
            elif e is None:
                ok = got is None or got == "RED"
                out["open"] += got is None
            else:
                ok = (isinstance(got, tuple) and ets + got[0] * TF_MS + TF_MS == e and got[2] == r
                      and abs(got[3] - p) <= 1e-9 * max(1.0, abs(p)))
            if not ok:
                out[f"{name}_bad"] += 1
                if len(out["examples"]) < 5:
                    out["examples"].append((sym, bt, name, got, (e, r, p)))
    return out


# ------------------------------------------------------------------ ozet (YALNIZCA egitim)
def summary(conn: sqlite3.Connection) -> Dict:
    """MFE/MAE dagilimlari, birim = stratejinin stop mesafesi (R_st = getiri * giris / sl_dist).
    Yalnizca EGITIM donemi: dogrulama R3 on kaydina kadar kapali (veri butcesi), 2026 kilitli."""
    from . import walkforward as W
    lo, hi = W.TRAIN
    rows = conn.execute("SELECT p.entry, p.sl_dist, p.exc, s.fx_reason FROM paths p JOIN signals s USING (symbol, bar_ts) "
                        "WHERE p.path_version=? AND p.bar_ts>=? AND p.bar_ts<?", (PATH_VERSION, lo, hi)).fetchall()
    win: Dict[str, Dict[str, List[float]]] = {}
    fx_sl_mfe: List[float] = []
    for entry, sld, exc, fxr in rows:
        unit = sld / entry
        e = json.loads(exc)
        for k, v in e.items():
            if v:
                w = win.setdefault(k, {"mfe": [], "mae": []})
                w["mfe"].append(v["mfe"] / unit)
                w["mae"].append(v["mae"] / unit)
        if fxr == "SL" and e.get("fx"):
            fx_sl_mfe.append(e["fx"]["mfe"] / unit)

    def q(xs, p):
        xs = sorted(xs)
        return xs[min(len(xs) - 1, int(p * (len(xs) - 1)))] if xs else None
    out = {"split": "egitim", "n": len(rows), "windows": {}}
    for k, w in win.items():
        out["windows"][k] = {m: {"p25": q(v, .25), "p50": q(v, .5), "p75": q(v, .75), "p90": q(v, .9)}
                             for m, v in w.items()} | {"n": len(w["mfe"])}
    out["fx_sl_losers"] = {"n": len(fx_sl_mfe), **{f"mfe_ge_{t}": (sum(x >= t for x in fx_sl_mfe) / len(fx_sl_mfe))
                                                   if fx_sl_mfe else None for t in (0.5, 1, 2)}}
    return out


def summary_text(s: Dict) -> str:
    f = lambda x: "-" if x is None else f"{x:+.2f}"  # noqa: E731
    out = [f"Yol etiketleri ozeti (l4) · YALNIZCA EGITIM donemi · {s['n']} sinyal · birim R_st = stratejinin stop mesafesi",
           "Mum ici sira bilinmez: ayni mumdaki yuksek ve dusuk ikisi de sayilir.", ""]
    names = {"fx": "FX islemi suresince", "st": "ST cikisina kadar", "h12": "ilk 12 mum (1 gun)",
             "h48": "ilk 48 mum (4 gun)", "h120": "ilk 120 mum (10 gun)"}
    for k in ("fx", "st", "h12", "h48", "h120"):
        w = s["windows"].get(k)
        if not w:
            continue
        out.append(f"{names[k]:<22} n={w['n']:<6} MFE %25/%50/%75/%90 = {f(w['mfe']['p25'])} / {f(w['mfe']['p50'])} / "
                   f"{f(w['mfe']['p75'])} / {f(w['mfe']['p90'])} · MAE %50/%25 = {f(w['mae']['p50'])} / {f(w['mae']['p25'])}")
    x = s["fx_sl_losers"]
    if x["n"]:
        out.append("")
        out.append(f"FX'te stopla kapanan {x['n']} islemin stoptan ONCE gordugu en iyi seviye: >= 0.5 R_st %{100 * x['mfe_ge_0.5']:.0f} · "
                   f">= 1 R_st %{100 * x['mfe_ge_1']:.0f} · >= 2 R_st %{100 * x['mfe_ge_2']:.0f}")
    return "\n".join(out)

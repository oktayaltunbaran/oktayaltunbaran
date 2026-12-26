"""G1 (docs/orion/TETIK_PROMPT.md): tetikten giris olcumu. SAYIM, karar degil; bot ayari/stratejisi degismez.

Kullanici 24.12.2026: "Islem tetik fiyatindan girmeli, giris yukarda kaliyor, makas cok". Bot Supertrend donusunu
2s KAPANISTA teyit eder ve kapanisa yakin fiyattan girer (backtest: sonraki mumun acilisi + kayma; telefonda ek
gecikme). Tetik T = bir onceki mumun ST cizgisi (donus kosulu `close > T` / `close < T`, T mum acilmadan bilinir).

Uc giris yolu, ayni sinyaller ve AYNI cikis yolu (botun ST cikisi, sinyal hafizasi `_simulate`) ile:
  A  taban      : kapanis teyidi, sonraki acilis + kayma (botun bugunku kurali).
  B  stop-giris : mum icinde fiyat T'ye degince stop emri (uzun: T'nin ustune ciktiginda al). Acilis T'yi
                  asmissa acilistan. Mum T'yi gecip teyitsiz kapanirsa ("sahte kirilim") kapanista piyasadan
                  cikilir. Mumda stop seviyesi de goruldiyse sira bilinmez -> stop yenildi sayilir (kotumser).
  C  geri-test  : teyitten sonra T'ye LIMIT emir, en cok RETEST_BARS mum beklenir; dolmazsa islem yok.
Not: uzun pozisyonda fiyat T'nin ALTINDAyken T'ye limit alis hemen dolar (piyasa emri gibi); kirilimda T'den
almak ancak stop(-limit) emriyle olur. Kullanicinin "limit" dedigi iki ayri sey: B (kirilimda) ve C (geri testte).

Birim R = (fiyat farki - komisyon) / (giris - stop fiyati), boyut sinirsiz (her yol kendi stop mesafesiyle).
Piyasa filtreleri (funding/baz) yok sayilir (sinyal hafizasi gibi). Portfoy slotlari yok (tek tek, K1 gibi).
Donem 2021-01..2025-12, >= 20M$ (gorulmus veri; yalniz hipotez uretir). 2026 kullanilmaz."""

from __future__ import annotations

import copy
import datetime as dt
import sqlite3
from typing import Dict, List, Optional, Sequence

from bot.strategy import Strategy

from .. import TF
from . import labels as L
from . import walkforward as W
from .k1 import boot_ci

LO, HI = W.TRAIN[0], W.VALID[1]
MIN_QV = 20e6
RETEST_BARS = 3
QV_BARS = 360                 # 30 gun x 12 mum (behavior.quote_vol_30d ile ayni)
TF_MS = 2 * 3_600_000


def _st_cfg():
    return copy.copy(L.schemes()[1])


def r_of(side: str, entry: float, exit_: float, stop: float, fee: float) -> Optional[float]:
    """Birim basina net R (boyut sinirsiz): (yonlu fark - iki bacak komisyon) / stop mesafesi."""
    d = 1 if side == "long" else -1
    risk = d * (entry - stop)
    if risk <= 0:
        return None
    return (d * (exit_ - entry) - fee * (entry + exit_)) / risk


def scan(candles: List[List[float]], qv_ok: Sequence[bool], cfg=None, lo: int = LO, hi: int = HI) -> List[Dict]:
    """candles: [ts, o, h, l, c, v]. qv_ok[i]: o mumda likidite filtresi. Doner: silahli tetik olaylari."""
    cfg = cfg or _st_cfg()
    strat = Strategy(cfg)
    if len(candles) < strat.min_bars + 2:
        return []
    ind = strat.compute(candles)
    slip, fee = cfg.slippage_pct / 100, cfg.fee_rate
    out: List[Dict] = []
    prev = None
    for i in range(max(strat.min_bars - 1, 1), len(candles) - 1):
        try:
            an = strat.evaluate("X", ind, i, None, None, require_market=False)
        except ValueError:
            prev = None
            continue
        p, prev = prev, an
        ts = candles[i][0]
        if p is None or p.plan is None or not (lo <= ts < hi) or not qv_ok[i]:
            continue
        pl = p.plan
        T, side = pl.trigger, pl.side
        d = 1 if side == "long" else -1
        if pl.waiting_for or not T or abs(T - pl.sl) / T * 100 > cfg.max_sl_pct:
            continue                                  # bot bu tetige emir koymazdi (EMA200 / genis stop)
        _t, o, h, lw, c = candles[i][:5]
        if not ((h >= T) if d == 1 else (lw <= T)):
            continue                                  # tetige dokunulmadi
        fill = (max(o, T) if d == 1 else min(o, T)) * (1 + d * slip)
        sig = an.signal if an.signal is not None and an.signal.side == side else None
        ev = {"bar_ts": ts, "side": side, "trigger": T, "fill": fill, "confirmed": sig is not None,
              "plan_sl": pl.sl}                       # mumdan ONCE bilinen tahmini stop (E046 olcu x7)
        if sig is None:                               # sahte kirilim (ya da teyit var ama bot reddetti)
            stop = pl.sl
            hit = (lw <= stop) if d == 1 else (h >= stop)
            ex = stop * (1 - d * slip) if hit else c * (1 - d * slip)
            ev.update(base=0.0, stop_entry=r_of(side, fill, ex, stop, fee), retest=0.0, stop_hit=hit,
                      stop=stop, close=c)        # stop/close: 1 dk teyit yolu (orion/lab/tetik1dk.py)
            out.append(ev)
            continue
        res = L._simulate(cfg, strat, ind, candles, i, side, sig.sl_dist)
        if res is None or res[3] is None:
            continue                                  # boyutlanamadi / veri bitti
        e_ts, entry, x_ts, x, *_ = res
        stop = entry - d * sig.sl_dist                # botun stop FIYATI (yollar arasinda ayni)
        hit = (lw <= stop) if d == 1 else (h >= stop)
        ev["gap_r"] = d * (entry - fill) / sig.sl_dist   # tetik ile taban giris arasi makas (R)
        ev["gap_pct"] = d * (entry - fill) / fill * 100
        ev["base"] = r_of(side, entry, x, stop, fee)
        ev["stop_entry"] = r_of(side, fill, stop * (1 - d * slip), stop, fee) if hit else r_of(side, fill, x, stop, fee)
        ev["stop_hit"] = hit
        ev.update(entry=entry, entry_ts=e_ts, stop=stop, exit=x, exit_ts=x_ts)   # 1 dk girisi (orion/lab/dakika.py)
        ev["retest"] = 0.0
        ev["retest_fill"] = False
        for j in range(i + 1, min(i + 1 + RETEST_BARS, len(candles))):
            if candles[j][0] + TF_MS > x_ts:
                break                                 # taban islem bu mumda bitti: geri test gelmeden
            oj, hj, lj = candles[j][1], candles[j][2], candles[j][3]
            if (lj <= T) if d == 1 else (hj >= T):
                lf = min(oj, T) if d == 1 else max(oj, T)
                if (lj <= stop) if d == 1 else (hj >= stop):
                    ev["retest"] = r_of(side, lf, stop * (1 - d * slip), stop, fee)
                else:
                    ev["retest"] = r_of(side, lf, x, stop, fee)
                ev["retest_fill"] = True
                break
        out.append(ev)
    return out


def qv_flags(rows: Sequence[tuple]) -> List[bool]:
    """rows: (ts, o, h, l, c, v, qv). behavior.quote_vol_30d >= MIN_QV (30 gun ardisik mum sarti dahil)."""
    out, s = [], 0.0
    for i, r in enumerate(rows):
        s += r[6] or 0.0
        if i >= QV_BARS:
            s -= rows[i - QV_BARS][6] or 0.0
        ok = i >= QV_BARS - 1 and rows[i][0] - rows[i - QV_BARS + 1][0] == (QV_BARS - 1) * TF_MS
        out.append(ok and s / 30 >= MIN_QV)
    return out


def run(conn: sqlite3.Connection, symbols: Optional[Sequence[str]] = None, progress=lambda m: None) -> Dict:
    return summarize(events(conn, symbols, progress))


def events(conn: sqlite3.Connection, symbols: Optional[Sequence[str]] = None, progress=lambda m: None) -> List[Dict]:
    syms = symbols or [r[0] for r in conn.execute("SELECT DISTINCT symbol FROM signals ORDER BY symbol")]
    evs: List[Dict] = []
    for k, sym in enumerate(syms):
        rows = conn.execute("SELECT open_time, open, high, low, close, volume, quote_volume FROM klines "
                            "WHERE symbol=? AND tf=? ORDER BY open_time", (sym, TF)).fetchall()
        if k % 50 == 0:
            progress(f"{k}/{len(syms)} {sym}")
        if not rows or rows[-1][0] < LO:
            continue
        flags = qv_flags(rows)
        for e in scan([list(r[:6]) for r in rows], flags):
            e["symbol"] = sym
            evs.append(e)
    return evs


def summarize(evs: List[Dict]) -> Dict:
    conf = [e for e in evs if e["confirmed"]]
    fake = [e for e in evs if not e["confirmed"]]
    gaps = sorted(e["gap_r"] for e in conf)
    gpct = sorted(e["gap_pct"] for e in conf)

    def tot(key, xs):
        return sum(e[key] or 0.0 for e in xs)

    def ci(key):
        g: Dict[int, List[float]] = {}
        for e in evs:
            g.setdefault(e["bar_ts"] // 86_400_000, []).append((e[key] or 0.0) - e["base"])
        return boot_ci(g)

    top = sorted(conf, key=lambda e: e["base"], reverse=True)[:max(1, len(conf) // 10)] if conf else []
    return {
        "n_armed": len(evs), "n_confirmed": len(conf), "n_fake": len(fake),
        "gap_median": gaps[len(gaps) // 2] if gaps else None, "gap_mean": sum(gaps) / len(gaps) if gaps else None,
        "gap_p90": gaps[int(len(gaps) * 0.9)] if gaps else None,
        "gap_pct_median": gpct[len(gpct) // 2] if gpct else None, "gap_pct_p90": gpct[int(len(gpct) * 0.9)] if gpct else None,
        "base_r": tot("base", evs), "stop_r": tot("stop_entry", evs), "retest_r": tot("retest", evs),
        "stop_conf_r": tot("stop_entry", conf), "stop_fake_r": tot("stop_entry", fake),
        "fake_stop_hits": sum(1 for e in fake if e["stop_hit"]),
        "retest_fill": sum(1 for e in conf if e.get("retest_fill")),
        "top_n": len(top), "top_retest_missed": sum(1 for e in top if not e.get("retest_fill")),
        "top_base_r": tot("base", top), "top_retest_r": tot("retest", top),
        "ci_stop": ci("stop_entry"), "ci_retest": ci("retest"),
        "first": min((e["bar_ts"] for e in evs), default=None), "last": max((e["bar_ts"] for e in evs), default=None),
    }


def _d(ms) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m") if ms else "—"


def text(r: Dict) -> str:
    def f(v, k=2):
        return "—" if v is None else f"{v:+.{k}f}"

    n = max(r["n_armed"], 1)
    nc = max(r["n_confirmed"], 1)
    ci_s, ci_r = r["ci_stop"], r["ci_retest"]
    return "\n".join([
        f"G1 tetikten giris (SAYIM, gorulmus {_d(r['first'])}..{_d(r['last'])}, >= 20M$, ST modu, tek tek, R net)",
        f"Silahli tetik + mum ici dokunus: {r['n_armed']} · teyitli (kapanis) {r['n_confirmed']} "
        f"(%{100 * r['n_confirmed'] / n:.0f}) · sahte kirilim {r['n_fake']} (%{100 * r['n_fake'] / n:.0f})",
        f"Makas (tetik -> taban giris), R: ortanca {f(r['gap_median'])} · ortalama {f(r['gap_mean'])} · "
        f"%90 {f(r['gap_p90'])} · fiyat: ortanca %{f(r['gap_pct_median'])} · %90 %{f(r['gap_pct_p90'])}",
        f"A taban (kapanista gir)       : toplam {f(r['base_r'], 1)}R · islem basi {f(r['base_r'] / nc, 3)}R",
        f"B stop-giris (tetikte gir)    : toplam {f(r['stop_r'], 1)}R = teyitli {f(r['stop_conf_r'], 1)} + "
        f"sahte {f(r['stop_fake_r'], 1)} (sahtelerde stop {r['fake_stop_hits']}) · fark/olay GA "
        f"[{f(ci_s[0], 3)}, {f(ci_s[1], 3)}]",
        f"C geri-test limiti ({RETEST_BARS} mum): toplam {f(r['retest_r'], 1)}R · dolan {r['retest_fill']}/"
        f"{r['n_confirmed']} · fark/olay GA [{f(ci_r[0], 3)}, {f(ci_r[1], 3)}]",
        f"  En iyi %10 ({r['top_n']} islem, taban {f(r['top_base_r'], 1)}R): geri testte KACAN "
        f"{r['top_retest_missed']} · C ile {f(r['top_retest_r'], 1)}R",
        "Gorulmus veri: yalniz hipotez. Karar = on kayitli deney + temiz veri + kullanici onayi.",
    ])

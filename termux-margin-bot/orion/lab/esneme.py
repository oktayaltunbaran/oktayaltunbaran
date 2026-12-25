"""E043 esneme payi (kullanici 25.12.2026: "tetige yakin %1'lik fiyat esneme payi olmali, 0.10 cent ile isleme
giremeyebiliyor"). docs/orion/ESNEME_PROMPT.md, ROADMAP §52.

Kural: Supertrend donusu, 2s kapanis cizgiye %1 yaklasinca da sayilir (bot.indicators.supertrend tol=0.01). Giris VE
cikis ayni gostergeden (ayni pay). Sema botun gercek ST modu (labels.schemes()[1], stop > MAX_SL_PCT sinyal yok).
Olcum botun kendi backtest motoruyla (bot.backtest.run_backtest), coin basina tek pozisyon, ucret + kayma, funding yok.
Islem yalniz giris aninda likitse sayilir (30 g ort. gunluk hacim >= 20M$, orion.features.dominance tanimi).
Karsilastirma esli aylik: her ay (esneme - taban) toplam R; ay-blok bootstrap %95 GA. 2026 okunmaz."""

from __future__ import annotations

import copy
import random
import sqlite3
from typing import Dict, List, Sequence

from bot.backtest import run_backtest

from .. import TF
from ..data import universe
from ..features import dominance as DM
from . import labels as L
from . import walkforward as W

EID = "E043"
TOL = 1.0          # % (kullanicinin onerdigi; onceden sabit)
MONTH_MS = 30 * 86_400_000


def cfg_for(tol_pct: float):
    st = copy.copy(L.schemes()[1])
    st.st_tol_pct = tol_pct
    return st


def coin_trades(conn: sqlite3.Connection, sym: str, tol_pct: float, until: int) -> List[dict]:
    rows = conn.execute("SELECT open_time, open, high, low, close, volume, quote_volume FROM klines WHERE symbol=? AND "
                        "tf=? AND open_time < ? ORDER BY open_time", (sym, TF, until)).fetchall()
    if len(rows) < 400:
        return []
    liq = {t: w for t, _, w in DM.coin_returns([(r[0], r[4], r[6]) for r in rows])}
    cfg = cfg_for(tol_pct)
    res = run_backtest(cfg, [list(r[:6]) for r in rows], sym)
    out = []
    for t in res.trades:
        if t.exit_ts is None:
            continue
        sig_bar = t.entry_ts - cfg.timeframe_ms     # sinyal mumu
        if liq.get(sig_bar, 0.0) <= 0:
            continue
        risk = abs(t.entry - t.initial_sl) * t.qty
        if risk <= 0:
            continue
        out.append({"symbol": sym, "ts": t.entry_ts, "r": t.pnl / risk, "side": t.side,
                    "fee": abs(t.entry) * t.qty * cfg.fee_rate * 2 / risk})
    return out


def collect(conn: sqlite3.Connection, tol_pct: float, until: int, progress=lambda s: None) -> List[dict]:
    coins = universe.coins(conn)
    out: List[dict] = []
    for k, sym in enumerate(coins):
        out += coin_trades(conn, sym, tol_pct, until)
        if k % 50 == 0:
            progress(f"  esneme %{tol_pct:g}: {k}/{len(coins)} coin, {len(out)} islem")
    return out


def summary(trades: Sequence[dict], split: str) -> Dict:
    xs = [t for t in trades if W.split_of(t["ts"]) == split]
    rs = [t["r"] for t in xs]
    return {"n": len(xs), "sum": sum(rs), "mean": sum(rs) / len(rs) if rs else None,
            "win": sum(1 for r in rs if r > 0) / len(rs) if rs else None,
            "sum_fee2": sum(t["r"] - t["fee"] for t in xs)}


def monthly_diff(base: Sequence[dict], var: Sequence[dict], split: str, key: str = "r", reps: int = 2000) -> Dict:
    def by_month(ts_):
        m: Dict[int, float] = {}
        for t in ts_:
            if W.split_of(t["ts"]) == split:
                m[t["ts"] // MONTH_MS] = m.get(t["ts"] // MONTH_MS, 0.0) + (t["r"] if key == "r" else t["r"] - t["fee"])
        return m
    mb, mv = by_month(base), by_month(var)
    months = sorted(set(mb) | set(mv))
    d = [mv.get(m, 0.0) - mb.get(m, 0.0) for m in months]
    if not d:
        return {"months": 0, "total": 0.0, "ci": None}
    rnd = random.Random(43)  # nosec B311 - istatistiksel yeniden ornekleme, tekrarlanabilir; guvenlik degil
    boots = sorted(sum(rnd.choice(d) for _ in d) for _ in range(reps))
    return {"months": len(d), "total": sum(d), "ci": (boots[int(0.025 * reps)], boots[int(0.975 * reps)]),
            "pos_months": sum(1 for x in d if x > 0)}


def run(conn: sqlite3.Connection, splits=("egitim",), progress=lambda s: None) -> Dict:
    until = W.VALID[1] if "dogrulama" in splits else W.TRAIN[1]
    base = collect(conn, 0.0, until, progress)
    var = collect(conn, TOL, until, progress)
    out = {"tol": TOL, "splits": {}}
    for sp in splits:
        out["splits"][sp] = {"base": summary(base, sp), "var": summary(var, sp),
                             "diff": monthly_diff(base, var, sp), "diff_fee2": monthly_diff(base, var, sp, "fee2")}
    return out


def decide(out: Dict) -> tuple:
    v = out["splits"].get("dogrulama")
    if not v:
        return ("TESTING", "yalniz egitim")
    fails = []
    ci = v["diff"]["ci"]
    if not (ci and ci[0] > 0):
        fails.append(f"aylik fark GA {ci} alt sinir > 0 degil")
    if not v["diff_fee2"]["total"] > 0:
        fails.append("komisyon x2'de fark <= 0")
    if not (v["var"]["mean"] or 0) > 0:
        fails.append("esneme ortalama R <= 0")
    return ("FAILED", "; ".join(fails)) if fails else ("PROMISING", "dogrulama kapisi gecildi; 2026 kullanici onayiyla")


def record(reg, out: Dict) -> tuple:
    from . import evaluate as E
    st, why = decide(out)
    v = out["splits"]["dogrulama"]
    ci = v["diff"]["ci"]
    tr = out["splits"].get("egitim", {}).get("diff", {})
    checks = {
        "veri": E._c(True, "botun backtest motoru (bot.backtest.run_backtest), arsiv 2s, likidite giriste >= 20M$"),
        "sizinti": E._c(True, "esik onceden sabit (%1); gosterge nedensel (supertrend yalniz kapanmis mumdan)"),
        "rejim": E._c(bool(tr.get("total", 0) > 0) == bool(v["diff"]["total"] > 0),
                      f"egitim fark {tr.get('total', 0):+.1f}R, dogrulama fark {v['diff']['total']:+.1f}R (ayni isaret mi)"),
        "maliyet": E._c(v["diff_fee2"]["total"] > 0, f"komisyon x2 fark {v['diff_fee2']['total']:+.1f}R"),
        "orneklem": E._c(min(v["base"]["n"], v["var"]["n"]) >= E.MIN_N,
                         f"taban {v['base']['n']}, esneme {v['var']['n']} islem (sinir {E.MIN_N})"),
        "taban": E._c(bool(ci and ci[0] > 0), f"aylik fark {v['diff']['total']:+.1f}R, GA {ci}"),
    }
    if reg.get(EID)["status"] == "RESEARCHING":
        reg.set_status(EID, "TESTING", "esneme motoru", actor="motor")
    reg.add_result(EID, {"kind": "kural", "split": "dogrulama", "tol": out["tol"], "splits": out["splits"],
                         "checks": checks, "decision": [st, why]})
    reg.set_status(EID, st, why, actor="motor")
    return st, why


def _f(x, s="+.3f"):
    return "—" if x is None else format(x, s)


def text(out: Dict) -> str:
    L_ = [f"E043 esneme payi %{out['tol']:g} · botun gercek ST modu · coin basina tek pozisyon · likit (>= 20M$)"]
    for sp, v in out["splits"].items():
        b, e, d, d2 = v["base"], v["var"], v["diff"], v["diff_fee2"]
        L_.append(f"{sp}: taban {b['n']} islem, toplam {b['sum']:+.1f}R, ort {_f(b['mean'])}R, kazanan %{100 * (b['win'] or 0):.0f}")
        L_.append(f"{'':{len(sp)}}  esneme {e['n']} islem, toplam {e['sum']:+.1f}R, ort {_f(e['mean'])}R, kazanan %{100 * (e['win'] or 0):.0f}")
        ci = d["ci"]
        L_.append(f"{'':{len(sp)}}  fark {d['total']:+.1f}R ({d['months']} ay, artida {d.get('pos_months', 0)}), aylik blok GA "
                  f"[{ci[0]:+.1f}, {ci[1]:+.1f}]R; komisyon x2 fark {d2['total']:+.1f}R" if ci else "  fark yok")
    return "\n".join(L_)


def preregister(reg) -> str:
    reg.create(EID, parent="E004", title="Esneme payi: 2s kapanis Supertrend cizgisine %1 yaklasinca da donus (giris+cikis)",
               hypothesis="Cizgiye cok az kala donemeyen mumlar kacirilan girislerdir; %1 esneme ile toplam R artar",
               null="Esneme payi toplam R'yi artirmaz",
               metric="ayni coin ve donemde esli aylik toplam R farki (esneme - taban), ay-blok bootstrap yuzde doksan "
                      "bes; botun backtest motoru, botun gercek ST modu, coin basina tek pozisyon",
               baseline="esneme 0 (TradingView Supertrend), ayni coinler",
               data="arsiv tum kripto USDT-M 2s, islem giris aninda 30 g ort. hacim >= 20M$; funding yok",
               split="pay onceden %1 (kullanicinin onerisi), degismez; egitim 2021-01..2024-06 yalniz betimleme; karar "
                     "dogrulama 2024-07..2025-12 (gorulmus veri); gecerse 2026 kullanici onayiyla bir kez",
               success="dogrulamada aylik fark GA alt sinir > 0, komisyon x2 fark > 0, esneme ortalama R > 0",
               holdout_required="evet")
    return EID

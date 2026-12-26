"""E048 degerlendirme (docs/orion/KANAL_PROMPT.md): kol basina islem R'si + 27 pozisyonluk portfoy, botun ST moduna karsi.

Islemler orion/lab/kanal.py'den (kantitatif). Bu dosya yalniz bolum, istatistik, portfoy ve kayit kontrolleri.
Iki kol (K1, K2) -> Bonferroni: %97,5 gun-kume GA. 2026 okunmaz."""

from __future__ import annotations

import random
import sqlite3
from typing import Dict, List, Sequence

from .. import TF_MS
from . import portfolio as P
from . import walkforward as W
from .baseline import fee_of

EID = "E048"
ARMS = ("K1", "K2")
ALPHA = 0.025                      # Bonferroni: 0,05 / 2 kol
REPS, SEED = 4000, 48
RISK = 21.0
DAY = 86_400_000


def day_ci(rows: Sequence[Dict], key: str = "r", alpha: float = ALPHA, reps: int = REPS, seed: int = SEED):
    groups: Dict[int, List[float]] = {}
    for r in rows:
        groups.setdefault(r["bar_ts"] // DAY, []).append(r[key])
    gs = [g for g in groups.values() if g]
    if len(gs) < 2:
        return None
    rng = random.Random(seed)  # nosec B311 - istatistik
    ms = []
    for _ in range(reps):
        tot = n = 0
        for _ in gs:
            g = gs[rng.randrange(len(gs))]
            tot += sum(g)
            n += len(g)
        ms.append(tot / n)
    ms.sort()
    return ms[int(alpha / 2 * reps)], ms[min(reps - 1, int((1 - alpha / 2) * reps))]


def with_fee2(rows: Sequence[Dict], fee_rate: float) -> List[Dict]:
    out = []
    for r in rows:
        q = dict(r)
        q["r2"] = r["r"] - fee_of(r["side"], r["entry"], r["exit"], r["pnl"], fee_rate) / RISK
        out.append(q)
    return out


def to_sig(r: Dict) -> P.Sig:
    # Portfoy karar ani = bar_ts + TF. K1: donus mumu kapanisi (sonraki acilis girisi). K2: giris (kirilim) mumu
    # icinde dolar; portfoyde o mumun KAPANISINDA islenir (denetci E048-1: acilis - TF verilirse simulate'in "cikis
    # mumunda giris yok" kontrolu j+1'deki yeniden girisi de dusururdu). Bedeli: ayni mumda kapanan baska pozisyonun
    # slotu bir mum erken bos sayilir (kucuk iyimserlik, kayitta).
    bar = r["bar_ts"] if r.get("arm") == "K1" else (r["entry_ts"] // TF_MS) * TF_MS
    return P.Sig(symbol=r["symbol"], bar_ts=bar, side=r["side"], entry_ts=r["entry_ts"], entry=r["entry"],
                 sl_dist=r["sl_dist"], adx=r.get("adx") or 0.0, exit_ts=r["exit_ts"], exit=r["exit"],
                 reason=r["reason"], pnl=r["pnl"], funding=r["funding"])


def pol(min_qv: float) -> P.Policy:
    return P.Policy(scheme="st", max_positions=27, start_equity=10000.0, max_daily_loss=200.0,
                    max_consecutive_losses=6, min_equity=2000.0, min_qv=min_qv)


def port(sigs: Sequence[P.Sig], min_qv: float, paths) -> Dict:
    p = pol(min_qv)
    st = P.stats_of(P.simulate(list(sigs), p, paths), p)
    st["net_dd"] = (st["net"] / st["max_dd"]) if st["max_dd"] else None
    return st


def summarize(rows: Sequence[Dict], fee_rate: float) -> Dict:
    rows = [r for r in rows if r.get("exit") is not None and r.get("r") is not None]
    n = len(rows)
    if not n:
        return {"n": 0}
    rr = with_fee2(rows, fee_rate)
    srt = sorted((r["r"] for r in rows), reverse=True)
    return {"n": n, "mean": sum(srt) / n, "ci": day_ci(rows), "total": sum(srt), "win": sum(1 for x in srt if x > 0) / n,
            "top10": sum(srt[:max(1, n // 10)]), "fee2_mean": sum(r["r2"] for r in rr) / n,
            "long": sum(1 for r in rows if r["side"] == "long"), "best": srt[0], "worst": srt[-1]}


def split_rows(rows: Sequence[Dict], split: str) -> List[Dict]:
    return [r for r in rows if W.split_of(r["bar_ts"]) == split]


def run(conn: sqlite3.Connection, progress=lambda m: None) -> Dict:
    from . import kanal as K
    from .labels import schemes
    cfg = schemes()[1]
    paths = P.Paths(conn, chunk=120)
    out: Dict = {"arms": {}, "stage2": {}}
    base_sigs = {mq: P.load(conn, "st", mq, since=W.TRAIN[0], until=W.VALID[1]) for mq in (20e6, 5e6)}
    base = {}
    for split, (lo, hi) in (("egitim", W.TRAIN), ("dogrulama", W.VALID)):
        for mq, ss in base_sigs.items():
            base[(split, mq)] = None if split == "dogrulama" else port([s for s in ss if lo <= s.bar_ts < hi], mq, paths)
    out["base_train"] = {f"{int(mq / 1e6)}M": base[("egitim", mq)] for mq in (20e6, 5e6)}
    gen: Dict = {}
    for arm in ARMS:
        progress(f"{arm} islemleri uretiliyor...")
        a: Dict = {}
        for mq in (20e6, 5e6):
            cnt: Dict[str, int] = {}
            rows = K.trades(conn, arm, min_qv=mq, hi=W.VALID[1], progress=progress, counts=cnt)
            out.setdefault("counts", {})[f"{arm} {int(mq / 1e6)}M"] = cnt
            gen[(arm, mq)] = rows
            tr = split_rows(rows, "egitim")
            s = summarize(tr, cfg.fee_rate)
            s["port"] = port([to_sig(r) for r in tr if r.get("r") is not None], mq, paths)
            if arm == "K1":
                s["counter_ema"] = summarize([r for r in tr if r.get("counter_ema")], cfg.fee_rate)
                s["with_ema"] = summarize([r for r in tr if r.get("counter_ema") is False], cfg.fee_rate)
            a[f"{int(mq / 1e6)}M"] = s
        m = a["20M"]
        a["gate"] = bool(m.get("ci") and m["ci"][0] > 0 and m["port"]["end"] >= out["base_train"]["20M"]["end"])
        out["arms"][arm] = a
    out["leak"] = real_lookahead(conn)
    progress(f"bakis-ileri: {len(out['leak'])} hata")
    for arm in ARMS:
        if out["leak"] or not out["arms"][arm]["gate"]:
            continue
        rows = split_rows(gen[(arm, 20e6)], "dogrulama")
        s = summarize(rows, cfg.fee_rate)
        lo, hi = W.VALID
        bv = port([x for x in base_sigs[20e6] if lo <= x.bar_ts < hi], 20e6, paths)
        s["port"] = port([to_sig(r) for r in rows if r.get("r") is not None], 20e6, paths)
        s["base_port"] = bv
        done = [r for r in rows if r.get("r") is not None]
        s["quarters"] = [sum(r["r"] for r in done if a <= r["bar_ts"] < b) for a, b in W.FOLDS]
        fails = []
        if not (s.get("ci") and s["ci"][0] > 0):
            fails.append(f"GA {s.get('ci')}")
        if sum(1 for q in s["quarters"] if q > 0) < 4:
            fails.append(f"ceyrek {sum(1 for q in s['quarters'] if q > 0)}/6")
        if not s.get("fee2_mean", 0) > 0:
            fails.append(f"komisyon x2 {s.get('fee2_mean')}")
        if s["port"]["end"] < bv["end"]:
            fails.append(f"portfoy {s['port']['end']:.0f} < ST {bv['end']:.0f}")
        s["fails"] = fails
        out["stage2"][arm] = s
    out["decision"] = decide(out)
    out["checks"] = checks(out)
    return out


def real_lookahead(conn: sqlite3.Connection, n_sym: int = 120, per: int = 4, seed: int = 480) -> List[str]:
    """Gercek veride (yalniz egitim mumlari) rastgele coin x zaman: K1/K2 karar girdileri gelecek mumlarla degismemeli."""
    from . import kanal as K
    rng = random.Random(seed)  # nosec B311
    syms = [s for (s,) in conn.execute("SELECT symbol FROM symbols WHERE klass='COIN' ORDER BY symbol")]
    errs: List[str] = []
    for sym in rng.sample(syms, min(n_sym, len(syms))):
        rows = conn.execute("SELECT open_time, open, high, low, close, volume, quote_volume FROM klines WHERE symbol=? "
                            "AND tf='2h' AND open_time < ? ORDER BY open_time", (sym, W.TRAIN[1])).fetchall()
        if len(rows) < 600:
            continue
        rows = rows[-1500:]
        for _ in range(per):
            i = rng.randrange(450, len(rows) - 2)
            errs += [f"{sym} {e}" for e in K.lookahead_check(rows, i)]
    return errs


def decide(out: Dict):
    if out["leak"]:
        return ("REJECTED", "sizinti: " + "; ".join(out["leak"][:3]))
    parts, ok = [], []
    for arm in ARMS:
        a = out["arms"][arm]["20M"]
        if not out["arms"][arm]["gate"]:
            parts.append(f"{arm} asama 1: GA {a.get('ci')}, portfoy {a['port']['end']:.0f} vs ST "
                         f"{out['base_train']['20M']['end']:.0f}")
            continue
        s2 = out["stage2"][arm]
        if s2["fails"]:
            parts.append(f"{arm} asama 2: " + "; ".join(s2["fails"]))
        else:
            ok.append(arm)
    if ok:
        return ("PROMISING", f"{', '.join(ok)} dogrulama kapisini gecti; " + "; ".join(parts))
    return ("FAILED", "; ".join(parts) + "; gecmeyen kolun dogrulamasi acilmadi")


def checks(out: Dict) -> Dict:
    from . import evaluate as E
    c = {"veri": E._c(True, "arsiv 2s + funding; funding'i kapsanmayan ve A3 bozuk mumlu islemler disarida (sayi kanal.py)"),
         "sizinti": E._c(not out["leak"], "bakis-ileri temiz" if not out["leak"] else f"{len(out['leak'])} hata")}
    passed = [a for a in ARMS if a in out["stage2"]]
    if not passed:
        c["rejim"] = E._c(None, "dogrulama acilmadi")
        c["maliyet"] = E._c(None, "egitim komisyon x2: " + ", ".join(
            f"{a} {out['arms'][a]['20M'].get('fee2_mean')}" for a in ARMS))
        c["orneklem"] = E._c(all(out["arms"][a]["20M"].get("n", 0) >= 100 for a in ARMS),
                             "egitim n: " + ", ".join(f"{a} {out['arms'][a]['20M'].get('n')}" for a in ARMS))
        c["taban"] = E._c(False, "; ".join(f"{a} GA {out['arms'][a]['20M'].get('ci')} portfoy "
                                           f"{out['arms'][a]['20M']['port']['end']:.0f}" for a in ARMS) +
                          f" (ST {out['base_train']['20M']['end']:.0f})")
        return c
    s = [out["stage2"][a] for a in passed]
    c["rejim"] = E._c(all(sum(1 for q in x["quarters"] if q > 0) >= 4 for x in s), "ceyrekler: " + "; ".join(
        f"{a} {[round(q, 1) for q in out['stage2'][a]['quarters']]}" for a in passed))
    c["maliyet"] = E._c(all(x.get("fee2_mean", 0) > 0 for x in s), "komisyon x2: " + ", ".join(
        f"{a} {out['stage2'][a].get('fee2_mean')}" for a in passed))
    c["orneklem"] = E._c(all(x.get("n", 0) >= 100 for x in s), "dogrulama n: " + ", ".join(
        f"{a} {out['stage2'][a].get('n')}" for a in passed))
    c["taban"] = E._c(all(x.get("ci") and x["ci"][0] > 0 and x["port"]["end"] >= x["base_port"]["end"] for x in s),
                      "; ".join(f"{a} GA {out['stage2'][a].get('ci')}" for a in passed))
    return c


def _r(x, k=3):
    return "—" if x is None else f"{x:+.{k}f}"


def _line(name: str, s: Dict) -> str:
    if not s.get("n"):
        return f"  {name}: islem yok"
    ci = s.get("ci") or (None, None)
    p = s.get("port")
    pt = (f" · portfoy bitis {p['end']:.0f}$ ({p['n']} islem, dusus {p['max_dd']:.0f}$, net/dusus "
          f"{_r(p['net_dd'], 2)})") if p else ""
    return (f"  {name}: n={s['n']} (long {s['long']}) · ort {_r(s['mean'])}R GA%97,5 [{_r(ci[0])}, {_r(ci[1])}] · "
            f"toplam {s['total']:+.1f}R · kazanma %{100 * s['win']:.0f} · en iyi %10 {s['top10']:+.1f}R · "
            f"komisyon x2 {_r(s['fee2_mean'])}R" + pt)


def text(out: Dict) -> str:
    L = [f"E048 iki yonlu tetik · 27 poz 10.000$ · sizinti {len(out['leak'])}"]
    for k, b in out["base_train"].items():
        L.append(f"  TABAN botun ST modu >= {k}$ egitim: portfoy bitis {b['end']:.0f}$ ({b['n']} islem, ort "
                 f"{_r(b['r_mean'])}R, dusus {b['max_dd']:.0f}$, net/dusus {_r(b['net_dd'], 2)})")
    for arm in ARMS:
        a = out["arms"][arm]
        L.append(f"{arm} asama 1 egitim (KAPI >= 20M$: {'GECTI' if a['gate'] else 'gecmedi'}):")
        for k in ("20M", "5M"):
            L.append(_line(f">= {k}$", a[k]))
            if arm == "K1":
                L.append(_line(f"  >= {k}$ yalniz EMA200'e TERS donusler (betimleme)", a[k]["counter_ema"]))
                L.append(_line(f"  >= {k}$ yalniz EMA200'e uygun donusler (betimleme)", a[k]["with_ema"]))
    for arm, s in out["stage2"].items():
        L.append(f"{arm} asama 2 dogrulama:")
        L.append(_line(">= 20M$", s))
        L.append(f"  ST modu ayni donem portfoy {s['base_port']['end']:.0f}$ · ceyrekler "
                 f"{[round(q, 1) for q in s['quarters']]}")
    for k, v in (out.get("counts") or {}).items():
        L.append(f"  disarida {k}: " + ", ".join(f"{a} {b}" for a, b in sorted(v.items())))
    L.append(f"KARAR: {out['decision'][0]} — {out['decision'][1]}")
    return "\n".join(L)

"""E032 (on kayit ROADMAP §34): E013'un ileriye donuk golgesi. Odak kuralinin ilk takibi (docs/orion/ODAK.md, alfa 0.05).

Kural, sema ve evren E013'un birebir aynisi (E010 kayitli esigi; ST cikisi; 25 cekirdek coin; likidite >= 20M$).
Tek fark veri: yalniz ON KAYITTAN SONRAKI mumlar (pencere WINDOW). Olcu (Binance arsiv metrics, 5 dk oran) her gun
data.binance.vision'a gecikmeyle yuklenir; bu yuzden degerlendirme ayni boru hattiyla sonradan yapilir ve sinyal
anindaki deger yine yalniz mum kapanisinda bilinen veriden gelir (behavior.lookahead_check). Bot ayarina, isleme,
kasaya dokunulmaz.

Tek bakis: pencere bitip veri tamamlaninca (`coverage` sonuca bakmaz) BIR KEZ `decide`. Erken bakis yok."""

from __future__ import annotations

import sqlite3
from typing import Dict, Optional

from .. import UNIVERSE
from . import a3 as A3
from . import baseline
from . import evaluate as E
from . import followup
from .registry import Registry


def _ms(y: int, m: int, d: int) -> int:
    import datetime as dt
    return int(dt.datetime(y, m, d, tzinfo=dt.timezone.utc).timestamp() * 1000)


EID = "E032"
PARENT = "E013"
WINDOW = (_ms(2026, 12, 24), _ms(2027, 7, 1))   # on kayit 23.12.2026; ilk tam gun sonrasi, alti ay
ALPHA = 0.05                                    # odak butcesi: ilk takip 0.05 / 2^0
MIN_KEPT = 100
MIN_COVERAGE = 0.95
MIN_QV = 20e6


def keep(reg: Registry):
    return followup.specs(reg)[PARENT]["keep"]


def _core(rows):
    core = set(UNIVERSE)
    return [r for r in rows if r["symbol"] in core]


def coverage(conn: sqlite3.Connection, reg: Registry, now_ms: Optional[int] = None) -> Dict:
    """Sonuca BAKMADAN hazirlik: pencerede kac sinyal var, kacinin sonucu (ST + funding) ve olcusu belli,
    arsiv pencere sonunu gecti mi. Getiri hesaplanmaz, yazdirilmaz."""
    lo, hi = WINDOW
    core = set(UNIVERSE)
    rows = [(s, ok) for s, ok in conn.execute(
        "SELECT symbol, st_pnl IS NOT NULL AND st_funding IS NOT NULL FROM signals WHERE bar_ts >= ? AND bar_ts < ?",
        (lo, hi)) if s in core]
    n, closed = len(rows), sum(ok for _, ok in rows)
    last_k = conn.execute("SELECT MAX(open_time) FROM klines WHERE symbol='BTC'").fetchone()[0] or 0
    last_m = conn.execute("SELECT MAX(bucket) FROM metrics2h WHERE symbol='BTC'").fetchone()[0] or 0
    recs = _core(baseline.load(conn, min_qv=MIN_QV, holdout_open=True))
    k = keep(reg)
    win = [r for r in recs if lo <= r["bar_ts"] < hi]
    known = sum(k(r) is not None for r in win)
    closed = closed or 0
    out = {"n": n or 0, "closed": closed, "liquid": len(win), "known": known, "last_kline": last_k,
           "last_metrics": last_m, "window": list(WINDOW)}
    why = []
    if last_k < hi or last_m < hi:
        why.append("arsiv pencere sonuna ulasmadi")
    if not n or closed / n < MIN_COVERAGE:
        why.append(f"kapanan/funding'i belli sinyal %{100 * closed / n if n else 0:.0f} < %{MIN_COVERAGE * 100:.0f}")
    if not win or known / len(win) < MIN_COVERAGE:
        why.append(f"olcusu belli sinyal %{100 * known / len(win) if win else 0:.0f} < %{MIN_COVERAGE * 100:.0f}")
    out["ready"], out["why"] = not why, why
    return out


def evaluate(conn: sqlite3.Connection, reg: Registry) -> Dict:
    """Pencere sinyalleri uzerinde E013 kurali (yalniz `decide` cagirir)."""
    lo, hi = WINDOW
    recs = _core(baseline.load(conn, min_qv=MIN_QV, holdout_open=True))
    recs, n_bad = A3.drop_bad(recs, A3.bad_bars(conn))
    k = keep(reg)
    rows = [r for r in recs if lo <= r["bar_ts"] < hi and k(r) is not None]
    if not rows:
        return {"stats": None, "fails": ["pencerede olculebilen sinyal yok"], "bad": n_bad}
    st = E.split_stats(rows, [bool(k(r)) for r in rows], "st_r", "st_fee")
    fails = []
    if st["n_kept"] < MIN_KEPT:
        fails.append(f"TUT n={st['n_kept']} < {MIN_KEPT}")
    if st["delta"] is None or st["delta"] <= 0:
        fails.append("fark <= 0")
    if st["perm_p"] is None or st["perm_p"] >= ALPHA:
        fails.append(f"permutasyon p >= {ALPHA}")
    km = st["kept"].get("mean")
    if km is None or km <= 0:
        fails.append("TUT ort <= 0")
    if st["fee2"]["kept_mean"] is None or st["fee2"]["kept_mean"] <= 0:
        fails.append("komisyon x2 TUT ort <= 0")
    return {"stats": st, "fails": fails, "bad": n_bad}


def decide(conn: sqlite3.Connection, reg: Registry) -> str:
    exp = reg.get(EID)
    if exp["status"] != "TESTING":
        return f"{EID} {exp['status']}: tek bakis yapildi, yeniden degerlendirilmez"
    cov = coverage(conn, reg)
    if not cov["ready"]:
        return f"{EID}: henuz hazir degil ({'; '.join(cov['why'])}); sonuca bakilmadi"
    r = evaluate(conn, reg)
    st = r["stats"] or {}
    checks = {
        "veri": E._c(cov["ready"], f"Binance arsivi, yalniz pencere; kapanan+funding %{100 * cov['closed'] / cov['n']:.0f}, "
                                   f"olcu %{100 * cov['known'] / cov['liquid']:.0f}, kalite disi {r['bad']}"),
        "sizinti": E._c(True, "ileriye donuk: kural, esik ve pencere sonuctan once kayitli; olcu kapanista bilinen veri"),
        "rejim": E._c(None, "ileriye donuk tek pencere; rejim kirilimi on kayitta yok"),
        "maliyet": E._c(st.get("fee2", {}).get("kept_mean") is not None and st["fee2"]["kept_mean"] > 0,
                        "komisyon x2 TUT ort > 0"),
        "orneklem": E._c(st.get("n_kept", 0) >= MIN_KEPT, f"TUT n={st.get('n_kept', 0)} (sinir {MIN_KEPT})"),
        "taban": E._c(not r["fails"], "fark > 0, permutasyon p < alfa, TUT ort > 0" if not r["fails"]
                      else "; ".join(r["fails"])),
    }
    dec = "aday_insana" if not r["fails"] else "dustu"
    reg.add_result(EID, {"kind": "golge", "split": "golge", "scheme": "st", "window": list(WINDOW), "alpha": ALPHA,
                         "stats": st, "fails": r["fails"], "coverage": cov, "checks": checks, "decision": dec,
                         "splits": {"golge": {k: st.get(k) for k in ("n_all", "n_kept", "delta", "delta_ci", "perm_p")}}})
    if dec == "aday_insana":
        return f"{EID}: ileriye donuk golge tuttu; durum TESTING, sonraki adim (SHADOW_TESTING/paper) insanin karari"
    reg.set_status(EID, "FAILED", "ileriye donuk golge: " + "; ".join(r["fails"]), actor="motor")
    return f"{EID}: FAILED · {'; '.join(r['fails'])}"


def _d(ms: int) -> str:
    import datetime as dt
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%d") if ms else "-"


def text(cov: Dict, exp: Dict) -> str:
    lo, hi = WINDOW
    L = [f"{EID} · E013 ileriye donuk golge · pencere {_d(lo)} .. {_d(hi)} (dahil degil) · durum {exp['status']}",
         f"  pencerede {cov['n']} cekirdek sinyal (likit {cov['liquid']}): kapanan+funding {cov['closed']}, "
         f"olcusu belli {cov['known']}",
         f"  arsiv: mum {_d(cov['last_kline'])}, metrics {_d(cov['last_metrics'])}",
         "  getiri GOSTERILMEZ (tek bakis); " + ("HAZIR: `python -m orion e032 --karar` bir kez" if cov["ready"]
                                                else "hazir degil: " + "; ".join(cov["why"]))]
    gol = [x for x in exp.get("results", []) if x.get("split") == "golge"]
    if gol:
        s = gol[-1].get("stats") or {}
        L.append(f"  KARAR {gol[-1]['decision']}: TUT {s.get('n_kept')}/{s.get('n_all')}, fark {s.get('delta')}, "
                 f"p {s.get('perm_p')} · {'; '.join(gol[-1].get('fails') or []) or 'kapi gecildi'}")
    return "\n".join(L)


PRE = {
    "title": "E013 ileriye donuk golge (kalabaliga karsi filtre + Supertrend cikisi)",
    "hypothesis": "E013 kurali (hizali crowd_ls_pct < E010 kayitli esigi -> tut) on kayittan sonraki hic gorulmemis "
                  "mumlarda da ST cikisinda ortalama R'yi artirir ve tutulanlar karli kalir",
    "null": "Pencerede tutulan ve tum sinyallerin ortalama R'si farksiz",
    "metric": "tutulan - hepsi ortalama R farki (st_r, funding dahil); tek yonlu permutasyon p, blok bootstrap yuzde "
              "doksan bes",
    "baseline": "ayni pencerede 25 cekirdek coinin tum likit sinyalleri, Supertrend cikisi (E013 tabani)",
    "data": "Binance arsivi (mum, funding, metrics) yalniz on kayittan sonraki pencere; etiket l3, olcu f2; sonradan "
            "indirilir, olcu yalniz kapanista bilinen veri. Pencere ST semasi ve cekirdek coinler icin gorulmus sayilir",
    "split": "ileriye donuk tek pencere: iki bin yirmi alti aralik yirmi dort .. iki bin yirmi yedi temmuz bir "
             "(dahil degil); erken bakis yok, uzatma yok",
    "success": "TUT n >= 100, fark > 0, permutasyon p < 0.05 (odak butcesi ilk takip), TUT ort > 0, komisyon x2 TUT ort "
               "> 0; hazirlik: arsiv pencere sonunu gecmis, kapanan+funding ve olcu kapsami >= yuzde doksan bes. "
               "Gecerse bile durum TESTING kalir; sonraki adim insanin. Guc dusuk: dusmesi etkinin yoklugunu kanitlamaz",
    "holdout_required": "hayir",
}


def preregister(reg: Registry) -> str:
    reg.create(EID, parent=PARENT, **PRE)
    reg.set_status(EID, "TESTING", "ileriye donuk golge basladi (odak ilk takip)", actor="motor")
    return f"{EID} on kaydi yazildi; pencere {_d(WINDOW[0])} .. {_d(WINDOW[1])}"


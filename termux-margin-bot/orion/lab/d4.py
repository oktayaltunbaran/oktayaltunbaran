"""D4 / E030 raporu: E027 kuralinin ileriye donuk golgesi (on kayit ROADMAP §30). Bot veritabanini SALT OKUNUR
acar; emir gondermez, ayar degistirmez. Tek bakis: karar kosulu ilk saglandiginda bir kez kayda yazilir."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Dict, Optional

from bot import level_shadow as LS

from . import evaluate as E

EID = LS.EID


def read(path: Path, now_ms: Optional[int] = None) -> Optional[Dict]:
    if not path.exists():
        return None
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return LS.report(conn, mode="paper", now_ms=now_ms)
    finally:
        conn.close()


def _f(x, spec="+.2f") -> str:
    return "—" if x is None else format(x, spec)


def text(r: Optional[Dict]) -> str:
    if not r:
        return ("D4 (E030): seviye golgesi kaydi yok. Bot yeni surumle paper + RISK_MODE=fixed iken ilk taze sinyalde "
                "baslar (bash termux/update.sh, sonra sv -w 30 restart marginbot).")
    verdict = {None: "karar icin bekleniyor (tek bakis)", "dustu": "KURAL DUSTU: fark <= 0 ya da TUT ortalamasi <= 0",
               "aday_insana": "fark > 0 ve TUT ortalamasi > 0: sonuc insana (bot ayari degismez; n=30 kanit degil)",
               "yetersiz": "180 gunde 30 TUT islemi olmadi: yetersiz ornek"}[r["decision"]]
    L = [f"D4 (E030) destek yakinligi golgesi · baslangictan {r['days']:.1f} gun (sinir {r['min_days']}) · on kayit ROADMAP §30",
         f"  Gercek paper islemler (golgeden sonra acilan): {r['trades']} · kapanan {r['closed']} · acik {r['open']}",
         f"  Hepsi : n={r['all']['n']} · ort {_f(r['all']['mean'])}$ · toplam {_f(r['all']['sum'])}$",
         f"  TUT   : n={r['keep']['n']}/{r['min_n']} · ort {_f(r['keep']['mean'])}$ · toplam {_f(r['keep']['sum'])}$",
         f"  ELE   : n={r['drop']['n']} · ort {_f(r['drop']['mean'])}$ · toplam {_f(r['drop']['sum'])}$"
         + (f" · olcu yok {r['no_measure']}" if r["no_measure"] else ""),
         f"  Fark (TUT ort - hepsi ort): {_f(r['diff'])}$/islem -> {verdict}", "  Aylar (esik o aydan onceki veriden):"]
    for m in r["months"]:
        L.append(f"    {m['month']}: esik {m['cut']:+.3f} ATR ({m['source']}, havuz {m['pool']}) · sinyal {m['signals']} "
                 f"(TUT {m['keep']}) · kapanan islem {m['closed']} (TUT {m['keep_closed']}) · ort hepsi "
                 f"{_f(m['all_mean'])}$ / TUT {_f(m['keep_mean'])}$")
    return "\n".join(L)


def record(reg, r: Dict) -> str:
    exp = reg.get(EID)
    if exp["status"] != "TESTING":
        return f"{EID} zaten {exp['status']}: yeniden yazilmaz (tek bakis)"
    if any(x.get("split") == "golge" for x in exp.get("results", [])):
        return f"{EID}: golge sonucu zaten kayitli (tek bakis); karar insanin"
    dec = r["decision"]
    if dec is None:
        return (f"{EID}: kosul saglanmadi (TUT {r['keep']['n']}/{r['min_n']} islem, {r['days']:.0f}/{r['min_days']} gun); "
                "kayda yazilmadi")
    checks = {
        "veri": E._c(True, "telefondaki bot veritabani, salt okunur; gercek paper islemler"),
        "sizinti": E._c(True, "ileriye donuk: tahmin ve esik sonuctan once yazildi (level_shadow, level_cuts)"),
        "rejim": E._c(None, "golgede rejim kirilimi on kayitta yok"),
        "maliyet": E._c(None, "gercek paper maliyetleri; x2 stres yok"),
        "orneklem": E._c(r["keep"]["n"] >= r["min_n"], f"TUT kapanan n={r['keep']['n']} (sinir {r['min_n']}), {r['days']:.0f} gun"),
        "taban": E._c(dec == "aday_insana", f"fark {_f(r['diff'])}$/islem, TUT ort {_f(r['keep']['mean'])}$"),
    }
    reg.add_result(EID, {"kind": "golge", "split": "golge", "n": r["keep"]["n"], "days": r["days"],
                         "delta": r["diff"], "d4": r, "checks": checks, "decision": dec})
    if dec == "aday_insana":
        return f"{EID}: fark > 0 kaydedildi; durum TESTING, karar insanin (ayar degismedi)"
    why = "fark <= 0 ya da TUT ort <= 0 (on kayitli kural)" if dec == "dustu" else "180 gunde 30 TUT islemi olmadi"
    reg.set_status(EID, "FAILED", why, actor="motor")
    return f"{EID}: FAILED · {why}"

"""R5 (E024): botun gercek Supertrend modu golgesi vs gercek paper (on kayit: ROADMAP §24).

Botun veritabanini SALT OKUNUR acar (sqlite mode=ro); emir gondermez, ayar degistirmez.
Hesap bot/shadow.report ile ayni (tek kaynak). Durdurma kurali TEK BAKIS: karar kosulu ilk saglandiginda
sonuc kayda yazilir; E024 kayitta TESTING disindaysa (karar verilmis) yeniden yazilmaz.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Dict, Optional

from bot import shadow

from . import evaluate as E

EID = "E024"


def read(path: Path, now_ms: Optional[int] = None) -> Optional[Dict]:
    if not path.exists():
        return None
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rep = shadow.report(conn, mode="paper", now_ms=now_ms)
    finally:
        conn.close()
    return rep.get("r5")


def text(r5: Optional[Dict]) -> str:
    if not r5:
        return ("R5 (E024): gercek ST modu golge defteri yok. Bot yeni surumle paper + RISK_MODE=fixed iken "
                "baslayinca baslar (bash termux/update.sh, sonra sv restart marginbot).")
    a, b = r5["shadow"], r5["real"]
    verdict = {None: "karar icin bekleniyor (tek bakis)", "dustu": "ADAY DUSTU: fark <= 0",
               "aday_insana": "fark > 0: sonuc insana (ayar degismez; n=30 kanit degil, oldurme anahtari)",
               "yetersiz": "180 gunde 30 islem olmadi: yetersiz ornek"}[r5["decision"]]
    return "\n".join([
        f"R5 (E024) · baslangictan {r5['days']:.1f} gun (sinir {r5['min_days']}) · on kayit ROADMAP §24",
        f"  Gercek ST modu (golge): kapanan {a['n']}/{r5['min_n']} · net {a['net']:+.2f}$ · KF {a['pf']} · "
        f"en buyuk dusus {a['max_dd']:.2f}$ · en uzun kayip serisi {a['max_loss_streak']} · acik {a['open']}",
        f"  Sizin sema (gercek paper): kapanan {b['n']} · net {b['net']:+.2f}$ · KF {b['pf']} · "
        f"en buyuk dusus {b['max_dd']:.2f}$ · acik {b['open']}",
        f"  Fark (golge - gercek): {r5['diff']:+.2f}$ -> {verdict}"])


def record(reg, r5: Dict) -> str:
    """Karar kosulu saglandiysa E024'e bir kez yazar. Donus: ne yapildigi."""
    exp = reg.get(EID)
    if exp["status"] != "TESTING":
        return f"{EID} zaten {exp['status']}: yeniden yazilmaz (tek bakis)"
    if any(r.get("split") == "golge" for r in exp.get("results", [])):
        return f"{EID}: golge sonucu zaten kayitli (tek bakis); karar insanin"
    dec = r5["decision"]
    if dec is None:
        return f"{EID}: kosul saglanmadi ({r5['shadow']['n']}/{r5['min_n']} islem, {r5['days']:.0f}/{r5['min_days']} gun); kayda yazilmadi"
    a = r5["shadow"]
    checks = {
        "veri": E._c(True, "telefondaki bot veritabani, salt okunur; funding yok (iki tarafta da)"),
        "sizinti": E._c(True, "ileriye donuk golge: sinyal aninda bilinen veriyle acildi"),
        "rejim": E._c(None, "golgede rejim kirilimi on kayitta yok"),
        "maliyet": E._c(None, "komisyon ve kayma golgede gercek paper ile ayni; x2 stres yok"),
        "orneklem": E._c(a["n"] >= r5["min_n"], f"golge kapanan n={a['n']} (sinir {r5['min_n']}), {r5['days']:.0f} gun"),
        "taban": E._c(r5["diff"] > 0, f"fark {r5['diff']:+.2f}$ (golge {a['net']:+.2f}$ - gercek {r5['real']['net']:+.2f}$)"),
    }
    reg.add_result(EID, {"kind": "golge", "split": "golge", "n": a["n"], "days": r5["days"], "delta": r5["diff"],
                         "r5": r5, "checks": checks, "decision": dec})
    if dec == "aday_insana":
        return f"{EID}: fark > 0 kaydedildi; durum TESTING, karar insanin (ayar degismedi)"
    why = "fark <= 0 (on kayitli oldurme kurali)" if dec == "dustu" else "180 gunde 30 islem olmadi (yetersiz ornek)"
    reg.set_status(EID, "FAILED", why, actor="motor")
    return f"{EID}: FAILED · {why}"

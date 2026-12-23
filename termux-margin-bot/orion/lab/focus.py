"""Odak motoru (kullanici istegi 23.12.2026: "Bir kazanc faktoru buldugunda bu alana odaklanmali"). Kurallar
docs/orion/ODAK.md. Deterministik ve YALNIZ ONERI: deney calistirmaz, kayit acmaz, 2026'yi acmaz, bot ayarina dokunmaz.
Girdi yalniz deney kaydi (motorun yazdigi durum ve sonuclar); ajan yorumu kanit sayilmaz.

Kanit seviyesi (deney basina):
  3 ileriye donuk kanit: golge sonucu "aday_insana" ya da durum SHADOW_TESTING ve otesi
  2 kapidan gecti: PROMISING (dogrulama kapisi + gerekiyorsa 2026 tuttu)
  1 zayif ipucu: FAILED ama dogrulama farkinin %95 alt siniri > 0 -> ODAK SAYILMAZ (E027 -> E031 dersi)
  0 diger
Alan = parent zincirinin koku. Odak alani = en az bir deneyi seviye >= 2 olan ve dusmemis alan.
Odak butcesi: kazanc bulunduktan SONRA acilan takip deneyleri en fazla MAX_FOLLOWUPS; k. takibin alfasi
ALPHA / 2**k (alfa harcama); ust uste FAIL_STOP takip duserse odak biter.
"""

from __future__ import annotations

from typing import Dict, List, Optional

ALPHA = 0.05
MAX_FOLLOWUPS = 3
FAIL_STOP = 2
LIVE = ("SHADOW_TESTING", "PAPER_TRADING", "APPROVED_FOR_HUMAN_REVIEW")
DEAD = ("FAILED", "REJECTED")

# Izinli takip turleri (sirayla); veriden yeni esik secmek ve ilgisiz olcuyle birlestirmek YOK.
FOLLOWUP_KINDS = (
    ("golge", "ileriye donuk golge (gecmis veri harcamaz; ilk tercih)"),
    ("evren", "ayni kural, baska coin evreni (esik degismez)"),
    ("sema", "ayni kural, baska cikis semasi (esik degismez)"),
    ("komsu", "parametre komsulugu: kayitli esigin bir ust ve bir alt dilimi, hepsi raporlanir"),
)


def _dval(r: Dict) -> Dict:
    return (r.get("splits") or {}).get("dogrulama") or {}


def level(e: Dict) -> int:
    st = e["status"]
    res = e.get("results") or []
    if any(r.get("split") == "golge" and r.get("decision") == "aday_insana" for r in res) and st not in DEAD:
        return 3
    if st in LIVE:
        return 3
    if st == "PROMISING":
        return 2
    if st in DEAD:
        for r in res:
            ci = _dval(r).get("delta_ci")
            if ci and ci[0] > 0:
                return 1
    return 0


def root(exps: Dict[str, Dict], eid: str) -> str:
    seen = set()
    while exps[eid].get("parent") and exps[eid]["parent"] in exps and eid not in seen:
        seen.add(eid)
        eid = exps[eid]["parent"]
    return eid


def _found_ts(e: Dict) -> Optional[int]:
    for h in e.get("history") or []:
        if h.get("status") in ("PROMISING",) + LIVE:
            return h.get("ts")
    return None


def _evidence(e: Dict) -> Dict:
    res = e.get("results") or []
    v = next((_dval(r) for r in reversed(res) if _dval(r)), {})
    h = next((r.get("stats") or {} for r in reversed(res) if r.get("split") == "holdout"), {})
    return {"valid_delta": v.get("delta"), "valid_ci": v.get("delta_ci"),
            "holdout_delta": h.get("delta"), "holdout_ci": h.get("delta_ci")}


def analyze(exps: Dict[str, Dict]) -> Dict:
    areas: Dict[str, List[str]] = {}
    for eid in sorted(exps):
        areas.setdefault(root(exps, eid), []).append(eid)
    focus, hints = [], []
    for rt, members in areas.items():
        lv = {m: level(exps[m]) for m in members}
        top = max(lv.values())
        # capa = en yuksek seviyede ILK bulunan deney (sonraki takipler onun butcesinden harcar)
        best = min((m for m in members if lv[m] == top),
                   key=lambda m: (_found_ts(exps[m]) or exps[m].get("created") or 0, m))
        if top == 1:
            hints.extend(m for m in members if lv[m] == 1)
            continue
        if lv[best] < 2:
            continue
        t0 = _found_ts(exps[best]) or 0
        follow = sorted((m for m in members if m != best and (exps[m].get("created") or 0) > t0),
                        key=lambda m: exps[m].get("created") or 0)
        done = [m for m in follow if exps[m]["status"] in DEAD]
        streak = 0
        for m in reversed(follow):
            if exps[m]["status"] in DEAD:
                streak += 1
            else:
                break
        k = len(follow)
        stopped = streak >= FAIL_STOP
        pending = [m for m in follow if exps[m]["status"] not in DEAD]
        if stopped:
            nxt = "odak bitti: ust uste iki takip dustu; yeni ileriye donuk veri gelmeden bu alanda yeni deney yok"
        elif k >= MAX_FOLLOWUPS:
            nxt = "takip butcesi doldu: once ileriye donuk golge sonucu"
        elif pending:
            nxt = f"bekleyen takip: {', '.join(pending)} (sonuc gelmeden yeni takip acilmaz)"
        else:
            kind = "golge" if not any("golge" in (exps[m].get("title") or "").lower() for m in follow) else "evren"
            nxt = f"siradaki takip: {dict(FOLLOWUP_KINDS)[kind]} · alfa {ALPHA / 2 ** k:g} · on kayit + kullanici onayi"
        focus.append({"area": rt, "title": exps[rt].get("title"), "best": best, "level": lv[best],
                      "status": exps[best]["status"], "evidence": _evidence(exps[best]), "followups": follow,
                      "failed_followups": done, "budget_left": max(0, MAX_FOLLOWUPS - k), "stopped": stopped,
                      "next_alpha": None if stopped or k >= MAX_FOLLOWUPS else ALPHA / 2 ** k, "next": nxt})
    focus.sort(key=lambda f: (-f["level"], f["stopped"], -(_lo(f["evidence"]["holdout_ci"]) or -9),
                              -(_lo(f["evidence"]["valid_ci"]) or -9)))
    waiting = sorted(m for m, e in exps.items() if e["status"] == "TESTING" and level(e) < 2)
    return {"focus": focus, "weak_hints": sorted(hints), "testing": waiting, "n": len(exps)}


def _lo(ci) -> Optional[float]:
    return ci[0] if ci else None


def _ci(ci) -> str:
    return "—" if not ci else f"[{ci[0]:+.3f}, {ci[1]:+.3f}]"


def text(a: Dict) -> str:
    L = [f"ORION odak · {a['n']} deney · kurallar docs/orion/ODAK.md (yalniz oneri; calistirmak kullanicinin onayiyla)"]
    if not a["focus"]:
        L.append("Odak alani yok: hicbir deney kapidan gecmedi (PROMISING ya da ileriye donuk kanit yok).")
    for i, f in enumerate(a["focus"], 1):
        ev = f["evidence"]
        L += [f"{i}. ODAK {f['area']} ({f['title']}) · en iyi {f['best']} {f['status']} · seviye {f['level']}",
              f"   dogrulama fark {ev['valid_delta'] if ev['valid_delta'] is None else format(ev['valid_delta'], '+.3f')}R "
              f"%95 {_ci(ev['valid_ci'])} · 2026 fark "
              f"{'—' if ev['holdout_delta'] is None else format(ev['holdout_delta'], '+.3f')}R %95 {_ci(ev['holdout_ci'])}",
              f"   takipler {', '.join(f['followups']) or 'yok'} · kalan butce {f['budget_left']}/{MAX_FOLLOWUPS}",
              f"   -> {f['next']}"]
        if ev["holdout_ci"] and ev["holdout_ci"][0] <= 0:
            L.append("   uyari: 2026 guven araligi sifiri kapsiyor; etki kanitlanmis degil")
    if a["weak_hints"]:
        L.append("Zayif ipuclari (odak SAYILMAZ, kapidan gecmedi): " + ", ".join(a["weak_hints"]))
    if a["testing"]:
        L.append("Sonuc bekleyen (TESTING): " + ", ".join(a["testing"]))
    return "\n".join(L)

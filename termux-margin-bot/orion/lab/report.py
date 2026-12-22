"""A2: 12 baslikli deney raporu. Sayilar yalnizca kayittaki motor sonuclarindan yazilir; insan/ajan
yorumlari (`Registry.add_comment`) ilgili basligin altina kim yazdiysa o etiketle eklenir.

Basliklar (AGENT_PROMPT.md): arastirma sorusu · hipotez · piyasa kaniti · veri kalitesi · yontem ·
taban cizgisi kiyasi · backtest sonuclari · risk ve belirsizlik · olasi zayifliklar · sonuc ·
onerilen sonraki deney · durum.
"""

from __future__ import annotations

import json
import time
from typing import Dict, List

from .evaluate import CHECKS, _fmt, _fmt_ci, promising_failures
from .registry import SECTIONS, is_hypothesis

TITLES = dict(zip(SECTIONS, (
    "1. Arastirma sorusu", "2. Hipotez", "3. Piyasa kaniti", "4. Veri kalitesi", "5. Yontem",
    "6. Taban cizgisi kiyasi", "7. Backtest sonuclari", "8. Risk ve belirsizlik", "9. Olasi zayifliklar",
    "10. Sonuc", "11. Onerilen sonraki deney", "12. Durum")))

STANDARD_WEAKNESSES = (
    "Sinyal basina olcum: portfoy siniri (en fazla 9 pozisyon), bakiye ve risk kilitleri yok.",
    "Tek borsa (Binance USDT-M) arsivi; OKX/Bybit davranisi farkli olabilir.",
    "Kayma sabit %0.05 varsayildi; dusuk hacimli coinlerde gercek kayma daha yuksek olabilir.",
    "Gecmis sonuc gelecegi garanti etmez; dokunulmaz test (2026) acilmadan karar verilmez.",
)


def _f(x, spec="+.3f"):
    return "-" if x is None else format(x, spec)


def _ci(c):
    return "-" if not c else f"[{c[0]:+.3f}, {c[1]:+.3f}]"


def _filter_lines(r: Dict) -> Dict[str, List[str]]:
    sec: Dict[str, List[str]] = {k: [] for k in SECTIONS}
    ch = r.get("checks", {})
    for name, split in (("Egitim", "egitim"), ("Dogrulama", "dogrulama")):
        s = r.get("splits", {}).get(split)
        if not s:
            continue
        a, k = s["all"], s["kept"]
        sec["sonuclar"].append(
            f"{name}: tutulan {s['n_kept']}/{s['n_all']} sinyal ({s['coins_kept']} coin) · ort {_f(k.get('mean'))}R "
            f"%95 {_ci(s['kept_ci'])} · KF {_f(k.get('pf'), '.2f')} · en uzun kayip serisi {k.get('max_loss_streak', '-')}")
        sec["taban"].append(f"{name}: hepsi ort {_f(a.get('mean'))}R (KF {_f(a.get('pf'), '.2f')}) -> fark "
                            f"{_f(s['delta'])}R %95 {_ci(s['delta_ci'])} · permutasyon p={_f(s['perm_p'], '.3f')}"
                            f" · KF artisi {_f(s['pf_gain'], '+.2f')}")
        sec["risk"].append(f"{name}: komisyon x2 ile fark {_f(s['fee2']['delta'])}R, tutulan ort "
                           f"{_f(s['fee2']['kept_mean'])}R · en buyuk dusus {_f(k.get('max_dd'), '.1f')}R")
    for g, x in r.get("regimes", {}).items():
        sec["kanit"].append(f"{g}: tutulan {x['n_kept']}/{x['n_all']} · fark {_f(x['delta'])}R")
    for c in CHECKS:
        v = ch.get(c, {})
        line = f"[{v.get('status', 'eksik')}] {c}: {v.get('detail', '')}"
        sec["veri" if c in ("veri", "sizinti") else "yontem"].append(line)
    if "holm_p" in r:
        sec["taban"].append(f"Holm duzeltilmis p={_f(r['holm_p'], '.3f')} (aile: {r.get('family', '-')})")
    for c in CHECKS:
        if ch.get(c, {}).get("status") != "gecti":
            sec["zayiflik"].append(f"Kontrol '{c}' gecmedi: {ch.get(c, {}).get('detail', 'eksik')}")
    return sec


def _reference_lines(r: Dict) -> List[str]:
    """E000 gibi referans olcum sonuclari: bolum basina iki sema + fark; bilinmeyen bicim JSON."""
    head = f"[{time.strftime('%Y-%m-%d', time.gmtime(r['ts']))} · {r.get('split')}] {r.get('source', '')}"
    if r.get("kind") == "portfoy":
        from .portfolio import text as ptext
        return [head] + ["  " + ln for ln in ptext(r.get("runs", [])).splitlines() if ln.strip()]
    parts = [(k, r[k]) for k in ("egitim", "dogrulama") if isinstance(r.get(k), dict) and "fx" in r[k]]
    if not parts:
        body = {k: v for k, v in r.items() if k not in ("ts", "split", "source")}
        return [head, "  " + json.dumps(body, ensure_ascii=False, sort_keys=True)]
    out = [head + (f" · {r['unit']}" if r.get("unit") else "")]
    for name, x in parts:
        d = x.get("diff_st_minus_fx", {})
        out.append(f"  {name} n={x.get('n')}: sizin {_f(x['fx'].get('mean'))}R {_ci(x['fx'].get('ci'))} · "
                   f"ST {_f(x['st'].get('mean'))}R {_ci(x['st'].get('ci'))} · fark {_f(d.get('mean'))}R {_ci(d.get('ci'))}")
    for k in ("conclusion", "open_issue"):
        if r.get(k):
            out.append(f"  {r[k]}")
    return out


def build(exp: Dict) -> str:
    sec: Dict[str, List[str]] = {k: [] for k in SECTIONS}
    sec["soru"].append(exp["title"])
    sec["hipotez"] += [f"H1: {exp['hypothesis']}", f"H0: {exp['null']}", f"Olcut: {exp['metric']}",
                       f"Onceden yazili basari kriteri: {exp['success']}"]
    sec["veri"].append(f"Veri: {exp['data']}")
    sec["yontem"] += [f"Bolumler: {exp['split']}",
                      "Walk-forward (3 aylik katlar, arindirma + 1 gun ambargo), dairesel blok bootstrap %95, "
                      "permutasyon testi (ayni boyutta rastgele secim), coklu deneyde Holm."]
    sec["taban"].append(f"Taban cizgileri: {exp['baseline']}")
    results = exp.get("results", [])
    filt = [r for r in results if r.get("kind") == "filtre"]
    if filt:
        last = filt[-1]
        for k, v in _filter_lines(last).items():
            sec[k] += v
        fails = promising_failures(last)
        sec["sonuc"].append("Motor karari: PROMISING kapisindan GECER." if not fails else
                            "Motor karari: PROMISING kapisindan gecmez -> " + "; ".join(fails))
        for h in [r for r in results if r.get("kind") == "holdout"][-1:]:
            st = h.get("stats") or {}
            k, a = st.get("kept", {}), st.get("all", {})
            if st:
                sec["sonuclar"].append(
                    f"Dokunulmaz test 2026 ({h.get('scheme', 'fx').upper()}): tutulan {st['n_kept']}/{st['n_all']} · "
                    f"ort {_fmt(k.get('mean'))}R {_fmt_ci(st.get('kept_ci'))} · KF {_fmt(k.get('pf'), '.2f')} · "
                    f"en uzun kayip serisi {k.get('max_loss_streak')} · hepsi {_fmt(a.get('mean'))}R -> fark "
                    f"{_fmt(st.get('delta'))}R {_fmt_ci(st.get('delta_ci'))} · permutasyon p={_fmt(st.get('perm_p'), '.3f')}")
                sec["risk"].append(f"Dokunulmaz test 2026: en buyuk dusus {_fmt(k.get('max_dd'), '.1f')}R · "
                                   f"komisyon x2 ile tutulan ort {_fmt((st.get('fee2') or {}).get('kept_mean'))}R")
            sec["sonuc"].append("Dokunulmaz test (onceden yazili olcut): " + (
                "TUTTU" if h.get("holdout_ok") else "TUTMADI -> " + "; ".join(h.get("holdout_fails", []))))
    elif results:
        for r in results:
            sec["sonuclar"] += _reference_lines(r)
        if not is_hypothesis(exp):
            sec["sonuc"].append("Referans olcum: hipotez testi degil, kontrol listesi uygulanmaz.")
    else:
        sec["sonuclar"].append("Henuz sonuc yok.")
    sec["zayiflik"] += list(STANDARD_WEAKNESSES)
    sec["durum"].append(f"{exp['status']}" + (f" (onceki deney {exp['parent']})" if exp.get("parent") else ""))
    for h in exp.get("history", []):
        sec["durum"].append(f"{time.strftime('%Y-%m-%d', time.gmtime(h['ts']))} -> {h['status']} ({h['actor']}): {h['note']}")
    if exp.get("holdout"):
        sec["durum"].append(f"Dokunulmaz test acildi: {exp['holdout']['note']}")
    for c in exp.get("comments", []):
        sec[c["section"]].append(f"Yorum ({c['actor']}): {c['text']}")
    out = [f"DENEY RAPORU {exp['id']} — {exp['title']}", "Sayilar motor tarafindan kayittan yazildi; "
           "yorumlar yazanin etiketiyle. Kar garantisi yoktur.", ""]
    for k in SECTIONS:
        out.append(TITLES[k])
        out += [f"  {ln}" for ln in (sec[k] or ["-"])]
        out.append("")
    return "\n".join(out).rstrip() + "\n"

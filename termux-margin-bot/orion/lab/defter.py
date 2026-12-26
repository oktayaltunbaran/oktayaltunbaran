"""research/experiments.csv: deney kaydindan (registry.jsonl) TURETILEN tablo (research/AGENT.md).

Kaynak tek: orion/experiments/registry.jsonl (yalniz eklenebilir). CSV elle duzenlenmez; her ajan turunda
`python -m orion defter` ile yeniden yazilir. Basarisiz deneyler dahil HER deney bir satirdir.
Sayilar yalniz kayitli sonuclardan; sonucu olmayan hucre bos kalir (uydurulmaz)."""

from __future__ import annotations

import csv
import io
import time
from typing import Dict, List, Optional

COLS = ("deneme_no", "id", "tarih", "durum", "ebeveyn", "hipotez", "parametreler", "egitim_fark_R", "egitim_GA95",
        "dogrulama_fark_R", "dogrulama_GA95", "dokunulmaz_2026", "karar_notu")


def _num(x) -> str:
    return "" if x is None else f"{x:+.4f}"


def _ci(ci) -> str:
    return "" if not ci else f"[{ci[0]:+.3f}; {ci[1]:+.3f}]"


def _split(res: Dict, name: str) -> Dict:
    return ((res or {}).get("splits") or {}).get(name) or {}


def _last_note(e: Dict) -> str:
    hist = e.get("history") or []
    return str(hist[-1].get("note", "")) if hist else ""


def rows(exps: Dict[str, Dict]) -> List[List[str]]:
    out = []
    for i, (eid, e) in enumerate(sorted(exps.items(), key=lambda kv: int(kv[1].get("created") or 0)), start=1):
        res: Optional[Dict] = (e.get("results") or [None])[-1]
        tr, va = _split(res, "egitim"), _split(res, "dogrulama")
        created = int(e.get("created") or 0)
        params = (res or {}).get("rule") or e.get("split", "")
        out.append([str(i), eid, time.strftime("%Y-%m-%d", time.gmtime(created)) if created else "", e.get("status", ""),
                    e.get("parent") or "", e.get("title", ""), str(params)[:240],
                    _num(tr.get("delta")), _ci(tr.get("delta_ci")), _num(va.get("delta")), _ci(va.get("delta_ci")),
                    "acildi" if e.get("holdout") else "kapali", _last_note(e)[:240]])
    return out


def to_csv(exps: Dict[str, Dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(COLS)
    w.writerows(rows(exps))
    return buf.getvalue()

"""Deney kaydi: yalnizca EKLENEBILIR (JSON Lines). Silme islemi yoktur.

Her satir bir olaydir: create | status | result | holdout. Durum olaylardan yeniden kurulur.
* create: hipotez, sifir hipotezi, olcut, taban cizgisi, veri bolumu ve ONCEDEN yazilmis basari
  kriteri zorunludur (sonuca gore kriter uydurulmasin diye).
* Durum: planned -> running -> accepted | rejected | inconclusive. Son durumlar degismez; yeniden
  test yeni bir deneydir (`parent` ile baglanir).
* holdout: dokunulmaz test verisi deney basina YALNIZCA BIR KEZ acilir; acilis zamani kaydedilir.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

REQUIRED = ("title", "hypothesis", "null", "metric", "baseline", "data", "split", "success")
STATUSES = ("planned", "running", "accepted", "rejected", "inconclusive")
FINAL = ("accepted", "rejected", "inconclusive")
NEXT = {"planned": ("running", "rejected"), "running": FINAL}


class RegistryError(ValueError):
    pass


class Registry:
    def __init__(self, path: Path, now=time.time):
        self.path = Path(path)
        self.now = now

    # ---------------------------------------------------------------- okuma
    def events(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        for i, ln in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if ln.strip():
                try:
                    out.append(json.loads(ln))
                except json.JSONDecodeError as e:
                    raise RegistryError(f"kayit bozuk, satir {i}: {e}") from None
        return out

    def experiments(self) -> Dict[str, Dict[str, Any]]:
        exps: Dict[str, Dict[str, Any]] = {}
        for ev in self.events():
            op, eid = ev.get("op"), ev.get("id")
            if op == "create":
                exps[eid] = {**ev["fields"], "id": eid, "status": "planned", "created": ev["ts"],
                             "results": [], "history": [], "holdout": None}
            elif eid in exps:
                e = exps[eid]
                if op == "status":
                    e["status"] = ev["status"]
                    e["history"].append({"ts": ev["ts"], "status": ev["status"], "note": ev.get("note", "")})
                elif op == "result":
                    e["results"].append({"ts": ev["ts"], **ev["result"]})
                elif op == "holdout":
                    e["holdout"] = {"ts": ev["ts"], "note": ev.get("note", "")}
        return exps

    def get(self, eid: str) -> Dict[str, Any]:
        e = self.experiments().get(eid)
        if e is None:
            raise RegistryError(f"deney yok: {eid}")
        return e

    # ---------------------------------------------------------------- yazma (yalnizca ekleme)
    def _append(self, ev: Dict[str, Any]) -> None:
        ev = {"ts": int(self.now()), **ev}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n")

    def create(self, eid: str, **fields) -> None:
        if not eid or not eid.replace("-", "").isalnum():
            raise RegistryError("gecersiz deney kimligi")
        if eid in self.experiments():
            raise RegistryError(f"{eid} zaten var (kayitlar degistirilmez; yeni kimlik kullanin)")
        miss = [k for k in REQUIRED if not str(fields.get(k, "")).strip()]
        if miss:
            raise RegistryError("eksik alan: " + ", ".join(miss))
        if fields.get("parent") and fields["parent"] not in self.experiments():
            raise RegistryError("parent deney yok")
        self._append({"op": "create", "id": eid, "fields": fields})

    def set_status(self, eid: str, status: str, note: str = "") -> None:
        cur = self.get(eid)["status"]
        if status not in STATUSES:
            raise RegistryError(f"gecersiz durum: {status}")
        if status not in NEXT.get(cur, ()):
            raise RegistryError(f"{eid}: {cur} -> {status} gecisine izin yok")
        if status in FINAL and not note.strip():
            raise RegistryError("sonuc durumu gerekcesiz yazilamaz")
        self._append({"op": "status", "id": eid, "status": status, "note": note})

    def add_result(self, eid: str, result: Dict[str, Any]) -> None:
        e = self.get(eid)
        if e["status"] in FINAL:
            raise RegistryError(f"{eid} kapandi; yeni sonuc yeni deneydir")
        if not result.get("split"):
            raise RegistryError("sonucun hangi veri bolumunden geldigi (split) zorunlu")
        if result["split"] == "holdout" and not e["holdout"]:
            raise RegistryError("dokunulmaz test acilmadan holdout sonucu yazilamaz")
        self._append({"op": "result", "id": eid, "result": result})

    def open_holdout(self, eid: str, note: str) -> None:
        e = self.get(eid)
        if e["holdout"]:
            raise RegistryError(f"{eid}: dokunulmaz test zaten acildi ({e['holdout']['ts']})")
        if e["status"] != "running":
            raise RegistryError("dokunulmaz test yalnizca calisan deneyde acilir")
        self._append({"op": "holdout", "id": eid, "note": note})


def summary_text(exps: Dict[str, Dict[str, Any]], detail: Optional[str] = None) -> str:
    icon = {"planned": "⏳", "running": "🔬", "accepted": "✅", "rejected": "❌", "inconclusive": "❔"}
    if detail:
        e = exps.get(detail)
        if not e:
            return f"Deney yok: {detail}"
        out = [f"{icon[e['status']]} {e['id']} — {e['title']} [{e['status']}]",
               f"Hipotez: {e['hypothesis']}", f"Sifir hipotezi: {e['null']}", f"Olcut: {e['metric']}",
               f"Taban cizgisi: {e['baseline']}", f"Veri: {e['data']} · Bolum: {e['split']}",
               f"Basari kriteri: {e['success']}"]
        if e.get("parent"):
            out.append(f"Onceki deney: {e['parent']}")
        for r in e["results"]:
            out.append("Sonuc: " + json.dumps(r, ensure_ascii=False))
        for h in e["history"]:
            out.append(f"Durum -> {h['status']}: {h['note']}")
        if e["holdout"]:
            out.append(f"Dokunulmaz test acildi: {e['holdout']['note']}")
        return "\n".join(out)
    return "\n".join(f"{icon[e['status']]} {e['id']:<5} {e['status']:<12} {e['title']}"
                     for e in sorted(exps.values(), key=lambda e: e["id"]))

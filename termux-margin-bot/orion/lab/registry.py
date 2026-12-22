"""Deney kaydi: yalnizca EKLENEBILIR (JSON Lines). Silme islemi yoktur.

Her satir bir olaydir: create | status | result | holdout | comment. Durum olaylardan yeniden kurulur.
* create: hipotez, sifir hipotezi, olcut, taban cizgisi, veri bolumu ve ONCEDEN yazilmis basari
  kriteri zorunludur (sonuca gore kriter uydurulmasin diye).
* Durum modeli (A2):
      RESEARCHING -> TESTING -> FAILED | REJECTED
                             -> PROMISING -> SHADOW_TESTING -> PAPER_TRADING -> APPROVED_FOR_HUMAN_REVIEW
  Eski durumlar (planned/running/accepted/rejected/inconclusive) dosyada aynen kalir, okunurken
  eslenir. Son durumlar degismez; yeniden test yeni bir deneydir (`parent` ile baglanir).
* Oz degerlendirme kapisi: hipotez deneyine (sifir hipotezi olan) sonuc ancak 6 maddelik kontrol
  listesiyle (orion.lab.evaluate.CHECKS) yazilir. PROMISING ve sonrasi motorun kapisindan gecer;
  APPROVED_FOR_HUMAN_REVIEW yalnizca insan (`actor="insan"`) tarafindan ve uretime gecis DEGILDIR.
* holdout: dokunulmaz test verisi deney basina YALNIZCA BIR KEZ acilir; acilis zamani kaydedilir.
* comment: 12 baslikli rapora yorum. Ajan yorumunda rakam olamaz (sayilari motor yazar).
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

REQUIRED = ("title", "hypothesis", "null", "metric", "baseline", "data", "split", "success")
STATUSES = ("RESEARCHING", "TESTING", "FAILED", "REJECTED", "PROMISING", "SHADOW_TESTING", "PAPER_TRADING",
            "APPROVED_FOR_HUMAN_REVIEW")
FINAL = ("FAILED", "REJECTED", "APPROVED_FOR_HUMAN_REVIEW")
NEXT = {"RESEARCHING": ("TESTING", "REJECTED"),
        "TESTING": ("FAILED", "REJECTED", "PROMISING"),
        "PROMISING": ("SHADOW_TESTING", "FAILED", "REJECTED"),
        "SHADOW_TESTING": ("PAPER_TRADING", "FAILED", "REJECTED"),
        "PAPER_TRADING": ("APPROVED_FOR_HUMAN_REVIEW", "FAILED", "REJECTED")}
LEGACY = {"planned": "RESEARCHING", "running": "TESTING", "accepted": "PROMISING", "rejected": "FAILED",
          "inconclusive": "FAILED"}
RESULT_OK = ("TESTING", "PROMISING", "SHADOW_TESTING", "PAPER_TRADING")
ACTORS = ("insan", "motor", "ajan")
SECTIONS = ("soru", "hipotez", "kanit", "veri", "yontem", "taban", "sonuclar", "risk", "zayiflik", "sonuc",
            "sonraki", "durum")


def norm_status(st: str) -> str:
    return LEGACY.get(st, st)


def is_hypothesis(e: Dict[str, Any]) -> bool:
    """Referans olcum (E000 gibi; sifir hipotezi '-') kontrol listesi istemez."""
    return str(e.get("null", "")).strip() not in ("", "-")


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
                exps[eid] = {**ev["fields"], "id": eid, "status": "RESEARCHING", "created": ev["ts"],
                             "results": [], "history": [], "holdout": None}
            elif eid in exps:
                e = exps[eid]
                if op == "status":
                    e["status"] = norm_status(ev["status"])
                    e["history"].append({"ts": ev["ts"], "status": e["status"], "note": ev.get("note", ""),
                                         "actor": ev.get("actor", "insan")})
                elif op == "result":
                    e["results"].append({"ts": ev["ts"], **ev["result"]})
                elif op == "holdout":
                    e["holdout"] = {"ts": ev["ts"], "note": ev.get("note", "")}
                elif op == "comment":
                    e.setdefault("comments", []).append({"ts": ev["ts"], "section": ev["section"],
                                                         "text": ev["text"], "actor": ev.get("actor", "insan")})
        for e in exps.values():
            e.setdefault("comments", [])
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

    def set_status(self, eid: str, status: str, note: str = "", actor: str = "insan") -> None:
        e = self.get(eid)
        cur, status = e["status"], norm_status(status)
        if actor not in ACTORS:
            raise RegistryError(f"gecersiz aktor: {actor}")
        if status not in STATUSES:
            raise RegistryError(f"gecersiz durum: {status}")
        if status not in NEXT.get(cur, ()):
            raise RegistryError(f"{eid}: {cur} -> {status} gecisine izin yok")
        if status != "TESTING" and not note.strip():
            raise RegistryError("bu durum gerekcesiz yazilamaz")
        if status == "APPROVED_FOR_HUMAN_REVIEW" and actor != "insan":
            raise RegistryError("APPROVED_FOR_HUMAN_REVIEW yalnizca insan onayiyla")
        if status in ("PROMISING", "SHADOW_TESTING", "PAPER_TRADING", "APPROVED_FOR_HUMAN_REVIEW"):
            from .evaluate import gate_failures
            fails = gate_failures(e, status)
            if fails:
                raise RegistryError(f"{eid} -> {status} kapidan gecmedi: " + "; ".join(fails))
        self._append({"op": "status", "id": eid, "status": status, "note": note, "actor": actor})

    def add_result(self, eid: str, result: Dict[str, Any]) -> None:
        e = self.get(eid)
        if e["status"] not in RESULT_OK:
            raise RegistryError(f"{eid} {e['status']} durumunda; sonuc yalnizca {', '.join(RESULT_OK)} iken yazilir")
        if not result.get("split"):
            raise RegistryError("sonucun hangi veri bolumunden geldigi (split) zorunlu")
        if result["split"] == "holdout" and not e["holdout"]:
            raise RegistryError("dokunulmaz test acilmadan holdout sonucu yazilamaz")
        if is_hypothesis(e):
            from .evaluate import validate_checks
            validate_checks(result.get("checks"))
        self._append({"op": "result", "id": eid, "result": result})

    def add_comment(self, eid: str, section: str, text: str, actor: str = "insan") -> None:
        self.get(eid)
        if section not in SECTIONS:
            raise RegistryError(f"gecersiz rapor basligi: {section} (izinli: {', '.join(SECTIONS)})")
        if actor not in ACTORS:
            raise RegistryError(f"gecersiz aktor: {actor}")
        if not text.strip() or len(text) > 4000:
            raise RegistryError("yorum bos ya da cok uzun")
        if actor == "ajan" and re.search(r"\d", text):
            raise RegistryError("ajan yorumunda rakam olamaz: sayilari motor yazar")
        self._append({"op": "comment", "id": eid, "section": section, "text": text.strip(), "actor": actor})

    def open_holdout(self, eid: str, note: str) -> None:
        e = self.get(eid)
        if e["holdout"]:
            raise RegistryError(f"{eid}: dokunulmaz test zaten acildi ({e['holdout']['ts']})")
        if e["status"] != "TESTING":
            raise RegistryError("dokunulmaz test yalnizca TESTING durumundaki deneyde acilir")
        self._append({"op": "holdout", "id": eid, "note": note})


ICON = {"RESEARCHING": "⏳", "TESTING": "🔬", "FAILED": "❌", "REJECTED": "⛔", "PROMISING": "🌱",
        "SHADOW_TESTING": "👥", "PAPER_TRADING": "📝", "APPROVED_FOR_HUMAN_REVIEW": "🧑‍⚖️"}


def summary_text(exps: Dict[str, Dict[str, Any]], detail: Optional[str] = None) -> str:
    if detail:
        e = exps.get(detail)
        if not e:
            return f"Deney yok: {detail}"
        out = [f"{ICON[e['status']]} {e['id']} — {e['title']} [{e['status']}]",
               f"Hipotez: {e['hypothesis']}", f"Sifir hipotezi: {e['null']}", f"Olcut: {e['metric']}",
               f"Taban cizgisi: {e['baseline']}", f"Veri: {e['data']} · Bolum: {e['split']}",
               f"Basari kriteri: {e['success']}"]
        if e.get("parent"):
            out.append(f"Onceki deney: {e['parent']}")
        for r in e["results"]:
            out.append("Sonuc: " + json.dumps(r, ensure_ascii=False))
        for h in e["history"]:
            out.append(f"Durum -> {h['status']} ({h['actor']}): {h['note']}")
        if e["holdout"]:
            out.append(f"Dokunulmaz test acildi: {e['holdout']['note']}")
        out.append(f"12 baslikli rapor: python -m orion rapor {e['id']}")
        return "\n".join(out)
    return "\n".join(f"{ICON[e['status']]} {e['id']:<5} {e['status']:<15} {e['title']}"
                     for e in sorted(exps.values(), key=lambda e: e["id"]))

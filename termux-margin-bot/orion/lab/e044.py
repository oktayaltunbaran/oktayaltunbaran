"""E044: esneme payi (0,1 x ATR) ileriye donuk golge karari (kullanici 25.12.2026: "golge testini kur"; ROADMAP §53).

Veri yalniz botun `tol_shadow` tablosundan (bot/tol_shadow.py; telefonda yazilir). Bu modul SALT OKUR. Hazirlik
(READY_DAYS gun + READY_N esneme islemi) dolmadan getiri hesaplamaz; dolunca TEK bakis, kayda bir kez yazilir."""

from __future__ import annotations

import json
import random
import sqlite3
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

from bot import tol_shadow as T

EID = T.EID
REPS = 4000


def preregister(reg) -> str:
    reg.create(EID, parent="E043", title="Esneme payi 0,1 x ATR (donmus coin korumali), ileriye donuk golge",
               hypothesis="2s kapanis Supertrend cizgisine 0,1 x ATR kadar yaklasinca da donus saymak (giris + cikis) "
                          "ileriye donuk veride toplam R'yi artirir",
               null="Esneme payi toplam R'yi artirmaz",
               metric="ayni coin ve donemde esli aylik toplam R farki (esneme - taban), ay-blok bootstrap yuzde doksan "
                      "bes; botun backtest motoru (bot.backtest), botun gercek ST modu, coin basina tek pozisyon",
               baseline="pay 0 (botun bugunku kurali), ayni coinler, ayni suzgec",
               data="telefon botunun 2s mum onbellegi (borsa canli verisi), golge baslangicindan sonra girilip kapanan "
                    "islemler; suzgec: giriste 30 g ort. gunluk hacim >= 20M$ ve 3 x ATR >= fiyatin %1'i; funding yok",
               split="pay onceden 0,1 x ATR, degismez; yalniz ileriye donuk (baslangic = botun tol_shadow:start); "
                     f"hazirlik >= {T.READY_DAYS} gun VE >= {T.READY_N} esneme islemi; ara ozet getiri gostermez; tek bakis",
               success="aylik fark GA alt sinir > 0, komisyon x2 fark > 0, esneme ortalama R > 0",
               holdout_required="hayir (ileriye donuk veri zaten gorulmemis)")
    reg.set_status(EID, "TESTING", "ileriye donuk golge basladi (bot/tol_shadow.py)", actor="motor")
    return EID


def _month(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m")


def load(conn: sqlite3.Connection) -> Dict:
    st = conn.execute("SELECT value FROM kv WHERE key=?", (T.START_KEY,)).fetchone()
    rows = conn.execute("SELECT variant, entry_ts, r, fee_r FROM tol_shadow").fetchall()
    return {"start": int(json.loads(st[0])) if st else None, "rows": [tuple(r) for r in rows]}


def readiness(d: Dict, now_ms: Optional[int] = None) -> Dict:
    now = int(time.time() * 1000) if now_ms is None else now_ms
    days = 0 if d["start"] is None else max(0, (now - d["start"]) // 86_400_000)
    n = {"taban": 0, "esneme": 0}
    for v, *_ in d["rows"]:
        n[v] = n.get(v, 0) + 1
    return {"days": days, "n": n, "ready": days >= T.READY_DAYS and n["esneme"] >= T.READY_N}


def monthly_diff(rows: List[tuple], fee_mult: float = 1.0, reps: int = REPS) -> Dict:
    """fee_mult 2 = komisyon iki kat (r - fee_r)."""
    by: Dict[str, Dict[str, float]] = {}
    for v, ts, r, fee in rows:
        m = by.setdefault(_month(ts), {"taban": 0.0, "esneme": 0.0})
        m[v] += r - (fee_mult - 1) * fee
    d = [m["esneme"] - m["taban"] for _, m in sorted(by.items())]
    if not d:
        return {"months": 0, "total": 0.0, "ci": None}
    rnd = random.Random(44)  # nosec B311 - istatistiksel yeniden ornekleme, tekrarlanabilir; guvenlik degil
    boots = sorted(sum(rnd.choice(d) for _ in d) for _ in range(reps))
    return {"months": len(d), "total": sum(d), "ci": (boots[int(0.025 * reps)], boots[int(0.975 * reps) - 1])}


def decide(d: Dict) -> tuple:
    rows = d["rows"]
    diff, fee2 = monthly_diff(rows), monthly_diff(rows, 2.0)
    es = [r for v, _, r, _ in rows if v == "esneme"]
    fails = []
    if not (diff["ci"] and diff["ci"][0] > 0):
        fails.append(f"aylik fark GA {diff['ci']} alt sinir > 0 degil")
    if not fee2["total"] > 0:
        fails.append("komisyon x2'de fark <= 0")
    if not (es and sum(es) / len(es) > 0):
        fails.append("esneme ortalama R <= 0")
    return ("FAILED" if fails else "PROMISING"), ("; ".join(fails) or "on kayitli uc kosul tuttu"), diff, fee2


def text(d: Dict, now_ms: Optional[int] = None) -> str:
    rd = readiness(d, now_ms)
    head = (f"E044 esneme golgesi: {rd['days']}/{T.READY_DAYS} gun, esneme {rd['n']['esneme']}/{T.READY_N} islem "
            f"(taban {rd['n']['taban']})")
    if not rd["ready"]:
        return head + "\nHazirlik dolmadi: getiri gosterilmez (on kayit, tek bakis)."
    st, why, diff, fee2 = decide(d)
    return (head + f"\nfark {diff['total']:+.1f}R ({diff['months']} ay), GA {diff['ci']}; komisyon x2 fark "
            f"{fee2['total']:+.1f}R\nKarar: {st} ({why})")


def record(reg, d: Dict, now_ms: Optional[int] = None) -> str:
    """Tek bakis: hazirlik doluysa kayda bir kez yazar; degilse getiriye bakmaz."""
    from . import evaluate as E
    exp = reg.get(EID)
    if exp["status"] != "TESTING":
        return f"{EID} {exp['status']}: tek bakis yapildi, yeniden degerlendirilmez"
    rd = readiness(d, now_ms)
    if not rd["ready"]:
        return f"{EID}: henuz hazir degil ({rd['days']}/{T.READY_DAYS} gun, {rd['n']['esneme']}/{T.READY_N}); sonuca bakilmadi"
    st, why, diff, fee2 = decide(d)
    checks = {
        "veri": E._c(True, f"telefon botu mum onbellegi; taban {rd['n']['taban']}, esneme {rd['n']['esneme']} kapanan islem"),
        "sizinti": E._c(True, "ileriye donuk: pay, suzgec ve hazirlik sonuctan once kayitli; gosterge yalniz kapanmis mum"),
        "rejim": E._c(None, "ileriye donuk tek pencere; rejim kirilimi on kayitta yok"),
        "maliyet": E._c(fee2["total"] > 0, f"komisyon x2 fark {fee2['total']:+.1f}R"),
        "orneklem": E._c(rd["n"]["esneme"] >= T.READY_N, f"esneme {rd['n']['esneme']} islem (sinir {T.READY_N})"),
        "taban": E._c(st != "FAILED", why),
    }
    reg.add_result(EID, {"kind": "golge", "split": "golge", "diff": diff, "fee2": fee2, "readiness": rd,
                         "checks": checks, "decision": [st, why]})
    if st == "FAILED":
        reg.set_status(EID, "FAILED", "ileriye donuk golge: " + why, actor="motor")
        return f"{EID}: FAILED · {why}"
    return f"{EID}: ileriye donuk golge tuttu; durum TESTING, sonraki adim insanin karari (bot ayari degismez)"

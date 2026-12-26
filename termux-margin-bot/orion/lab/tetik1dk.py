"""T1 (docs/orion/TETIK1DK_PROMPT.md): tetikte 1 dk KAPANIS teyidiyle piyasa girisi. SAYIM, karar degil; bot degismez.

Olaylar orion/lab/tetik.events (silahli tetik + 2s mum icinde dokunus; teyitli ve sahte). 1 dk mumlar Binance
gunluk arsivinden yalniz dokunus gunleri (orion/lab/dakika.fetch, ayni onbellek). Yollar on kayitli:
  A taban: 2s kapanis teyidi, sonraki acilis.
  D 1dk  : ilk 1 dk kapanis T'nin otesinde -> sonraki 1 dk acilisi + kayma; mum bitene kadar 1 dk stop kontrolu;
           2s teyit varsa A'nin cikis yolu, yoksa 2s kapanistan cikis; hic 1 dk kapanis yoksa islem yok.
Donem 2021..2025 (gorulmus; yalniz hipotez). 2026 kullanilmaz."""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Callable, Dict, List, Optional, Sequence

from ..data import archive as A
from . import dakika as K
from . import tetik as G
from . import walkforward as W
from .k1 import boot_ci

BAR_MIN = 120


def day_of(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts / 1000, dt.timezone.utc).date().isoformat()


def way_d(e: Dict, bs: Sequence[tuple], slip: float, fee: float) -> Dict:
    """bs: 2s mumun 1 dk mumlari (bar_ts'ten itibaren, en cok 120). Doner: d (R), min (giris dakikasi), fill, why."""
    side, T = e["side"], e["trigger"]
    s = 1 if side == "long" else -1
    stop = e["stop"]
    k = next((i for i, b in enumerate(bs) if (b[4] > T if s == 1 else b[4] < T)), None)
    if k is None:
        if e["confirmed"]:                  # 2s kapanis = son 1 dk kapanis; veri tutarsizsa taban
            return {"d": e["base"], "min": None, "fill": None, "why": "1dk_yok_taban"}
        return {"d": 0.0, "min": None, "fill": None, "why": "fitil"}
    if k + 1 >= len(bs):                    # teyit son dakikada: giris sonraki 2s acilisi = taban
        return {"d": e["base"] if e["confirmed"] else 0.0, "min": BAR_MIN, "fill": e.get("entry"), "why": "son_dk"}
    fill = bs[k + 1][1] * (1 + s * slip)
    if s * (fill - stop) <= 0:
        return {"d": 0.0, "min": k + 1, "fill": fill, "why": "stop_otesi"}
    for b in bs[k + 1:]:
        if (b[3] <= stop) if s == 1 else (b[2] >= stop):
            return {"d": G.r_of(side, fill, stop * (1 - s * slip), stop, fee), "min": k + 1, "fill": fill,
                    "why": "stop"}
    if e["confirmed"]:
        return {"d": G.r_of(side, fill, e["exit"], stop, fee), "min": k + 1, "fill": fill, "why": "teyitli"}
    return {"d": G.r_of(side, fill, e["close"] * (1 - s * slip), stop, fee), "min": k + 1, "fill": fill,
            "why": "sahte"}


def run(conn: sqlite3.Connection, cache: sqlite3.Connection, symbols: Optional[Sequence[str]] = None,
        getter: Callable[[str], bytes] = A.http_get, progress=lambda m: None) -> Dict:
    cfg = G._st_cfg()
    evs = [e for e in G.events(conn, symbols, progress) if e.get("stop") is not None and e["bar_ts"] < W.HOLDOUT_START]
    progress(f"{len(evs)} dokunus olayi; 1 dk arsivi indiriliyor...")
    K.fetch(cache, [(e["symbol"], day_of(e["bar_ts"])) for e in evs], getter, progress=progress)
    rows, no_data = [], 0
    for e in evs:
        bs = K.bars(cache, e["symbol"], e["bar_ts"], BAR_MIN)
        if len(bs) < BAR_MIN * 0.9:
            no_data += 1
            continue
        r = way_d(e, bs, cfg.slippage_pct / 100, cfg.fee_rate)
        r.update(symbol=e["symbol"], bar_ts=e["bar_ts"], side=e["side"], confirmed=e["confirmed"],
                 base=e["base"], entry=e.get("entry"), stop_b=e["stop_entry"] or 0.0, d=r["d"] or 0.0)
        rows.append(r)
    return summarize(rows, no_data)


def _part(rows: List[Dict]) -> Dict:
    conf = [r for r in rows if r["confirmed"]]
    fake = [r for r in rows if not r["confirmed"]]
    g: Dict[int, List[float]] = {}
    for r in rows:
        g.setdefault(r["bar_ts"] // 86_400_000, []).append(r["d"] - r["base"])
    early = sorted(BAR_MIN - r["min"] for r in conf if r["min"] is not None)
    s = lambda r: 1 if r["side"] == "long" else -1   # noqa: E731
    px = sorted(s(r) * (r["entry"] - r["fill"]) / r["entry"] * 100 for r in conf if r["fill"] and r["entry"])
    top = sorted(conf, key=lambda r: r["base"], reverse=True)[:max(1, len(conf) // 10)] if conf else []
    return {"n": len(rows), "n_conf": len(conf), "n_fake": len(fake),
            "fake_entered": sum(1 for r in fake if r["why"] in ("sahte", "stop")),
            "fake_wick": sum(1 for r in fake if r["why"] == "fitil"),
            "base": sum(r["base"] for r in rows), "d": sum(r["d"] for r in rows), "b": sum(r["stop_b"] for r in rows),
            "d_conf": sum(r["d"] for r in conf), "d_fake": sum(r["d"] for r in fake),
            "ci": boot_ci(g), "early_median": early[len(early) // 2] if early else None,
            "px_median": px[len(px) // 2] if px else None,
            "top_n": len(top), "top_base": sum(r["base"] for r in top), "top_d": sum(r["d"] for r in top)}


def summarize(rows: List[Dict], no_data: int = 0) -> Dict:
    out = {"all": _part(rows), "no_data": no_data,
           "first": min((r["bar_ts"] for r in rows), default=None), "last": max((r["bar_ts"] for r in rows), default=None)}
    for sp in ("egitim", "dogrulama"):
        out[sp] = _part([r for r in rows if W.split_of(r["bar_ts"]) == sp])
    ci = out["all"]["ci"]
    out["gate"] = bool(ci and ci[0] is not None and ci[0] > 0)
    return out


def text(r: Dict) -> str:
    def f(v, k=1):
        return "—" if v is None else f"{v:+.{k}f}"

    a = r["all"]
    lines = [f"T1 tetikte 1 dk kapanis teyidi + piyasa girisi (SAYIM, gorulmus {G._d(r['first'])}..{G._d(r['last'])}, "
             f">= 20M$, ST modu, tek tek, R net)",
             f"Dokunus {a['n']} (1 dk verisi yok: {r['no_data']}) · 2s teyitli {a['n_conf']} · sahte {a['n_fake']}: "
             f"D'nin girdigi {a['fake_entered']}, fitil oldugu icin elenen {a['fake_wick']}",
             f"Teyitlilerde D girisi: ortanca {a['early_median'] if a['early_median'] is not None else '—'} dk erken, "
             f"fiyat tabana gore ortanca %{f(a['px_median'], 2)} (arti = D daha iyi fiyat)"]
    for name, x in (("TUMU", a), ("egitim", r["egitim"]), ("dogrulama", r["dogrulama"])):
        ci = x["ci"] or (None, None)
        lines.append(f"{name:<9}: A {f(x['base'])}R · D {f(x['d'])}R (teyitli {f(x['d_conf'])} + sahte {f(x['d_fake'])})"
                     f" · B dokunusta {f(x['b'])}R · D-A fark/olay GA [{f(ci[0], 3)}, {f(ci[1], 3)}]")
    lines.append(f"En iyi %10 ({a['top_n']} islem): A {f(a['top_base'])}R · D {f(a['top_d'])}R")
    lines.append("KAPI (D-A GA alt > 0): " + ("GECTI -> on kayit + ileriye donuk golge onerilebilir" if r["gate"]
                                              else "GECMEDI -> bot kurali degismez"))
    lines.append("Gorulmus veri: yalniz hipotez. Karar = on kayitli deney + ileriye donuk veri + kullanici onayi.")
    return "\n".join(lines)

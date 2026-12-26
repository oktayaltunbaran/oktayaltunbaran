"""K0 sapma bekcisi (docs/EKIP_PROMPT.md): telefondaki Supertrend modu paper sonuclari gecmis bandin icinde mi?

Referans `bot/drift_ref.json` (`python -m orion k0 --yaz`): ayni ayarlarla 2021-2026 arsivinde ardisik N islemlik tum
pencerelerin kumulatif R / en buyuk dusus (R) / en uzun kayip serisi yuzdelikleri. Burada SON N islem (N = n'yi
asmayan en buyuk izgara degeri) ayni olculerle karsilastirilir; tek karsilastirma (coklu alarm yok).

Yalniz OLCER ve UYARIR: islem acmaz/kapatmaz, ayar degistirmez. Bandin altinda olmak modelin bozuldugunu kanitlamaz
(gecmiste de %5 olasilikla oldu); bandin icinde olmak karliligi kanitlamaz (~1.700 islem gerekir)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .fmt import num, usd


def _r(v: float) -> str:
    return num(v, 1, True)

REF_PATH = Path(__file__).resolve().parent / "drift_ref.json"
MIN_N = 5
STATE_KEY = "drift:state"


def load_ref(path: Path = REF_PATH) -> Optional[Dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def st_trades(trades, mode: str) -> List:
    """Supertrend (risk) moduyla ACILMIS kapanan islemler, kapanis sirasiyla. Eski sabit sema islemleri haric."""
    out = [t for t in trades if t.mode == mode and t.status == "closed" and t.pnl_usdt is not None
           and (t.meta or {}).get("risk_mode") == "risk"]
    return sorted(out, key=lambda t: (t.closed_at or 0, t.id or 0))


def window_stats(rs: Sequence[float]) -> Dict[str, float]:
    cum = peak = dd = 0.0
    streak = best = 0
    for r in rs:
        cum += r
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
        streak = streak + 1 if r < 0 else 0
        best = max(best, streak)
    return {"cum_r": cum, "dd_r": dd, "streak": best}


def evaluate(ref: Optional[Dict], rs: Sequence[float]) -> Dict:
    n = len(rs)
    out: Dict = {"n": n, "status": "yok", "reasons": []}
    if not ref or not ref.get("grid"):
        out["status"] = "referans_yok"
        return out
    grid = sorted(int(k) for k in ref["grid"])
    usable = [g for g in grid if g <= n]
    if n < MIN_N or not usable:
        out["status"] = "az"
        out["next_n"] = grid[0]
        return out
    N = usable[-1]
    b = ref["grid"][str(N)]
    w = window_stats(rs[-N:])
    out.update({"N": N, "window": w, "band": b})
    low = []
    if w["cum_r"] < b["cum_r"]["p05"]:
        low.append(f"son {N} işlem {_r(w['cum_r'])}R < geçmiş %5 ({_r(b['cum_r']['p05'])}R)")
    if w["dd_r"] > b["dd_r"]["p95"]:
        low.append(f"düşüş {num(w['dd_r'], 1)}R > geçmiş %95 ({num(b['dd_r']['p95'], 1)}R)")
    if w["streak"] > b["streak"]["p95"]:
        low.append(f"kayıp serisi {w['streak']} > geçmiş %95 ({b['streak']['p95']:.0f})")
    if low:
        out["status"], out["reasons"] = "alt", low
    elif w["cum_r"] > b["cum_r"]["p95"]:
        out["status"] = "ust"
        out["reasons"] = [f"son {N} işlem {_r(w['cum_r'])}R > geçmiş %95 ({_r(b['cum_r']['p95'])}R)"]
    else:
        out["status"] = "bant"
    return out


def report(trades, mode: str, risk_per_trade: float, ref: Optional[Dict] = None) -> Dict:
    ts = st_trades(trades, mode)
    rs = [t.pnl_usdt / risk_per_trade for t in ts] if risk_per_trade > 0 else []
    r = evaluate(ref if ref is not None else load_ref(), rs)
    r["mode"], r["total_r"], r["total_usdt"] = mode, sum(rs), sum(t.pnl_usdt for t in ts)
    return r


LABEL = {"bant": "✅ geçmiş bandın içinde", "alt": "⚠️ geçmiş bandın ALTINDA", "ust": "ℹ️ geçmiş bandın üstünde",
         "az": "⏳ henüz az işlem", "referans_yok": "❔ referans dosyası yok", "yok": "—"}


def text(r: Dict, esc=lambda s: s) -> str:
    L = [f"🧭 <b>Sapma bekçisi</b> (Supertrend modu, {esc(r['mode'])})",
         f"Kapanan ST işlemi: {r['n']} · toplam {_r(r['total_r'])}R ({usd(r['total_usdt'])}$)",
         f"Durum: {LABEL.get(r['status'], r['status'])}"]
    if r["status"] == "az":
        L.append(f"Karşılaştırma {r['next_n']} işlemden sonra başlar.")
    if "window" in r:
        w, b = r["window"], r["band"]
        L.append(f"Son {r['N']} işlem: {_r(w['cum_r'])}R (geçmiş %5 {_r(b['cum_r']['p05'])} · medyan "
                 f"{_r(b['cum_r']['p50'])} · %95 {_r(b['cum_r']['p95'])}) · düşüş {num(w['dd_r'], 1)}R "
                 f"(%95 {num(b['dd_r']['p95'], 1)}) · seri {w['streak']} (%95 {b['streak']['p95']:.0f})")
    for x in r["reasons"]:
        L.append("• " + esc(x))
    L.append("<i>Yalnız uyarı: işlem/ayar değişmez. Bant içi = kârlılık kanıtı değil; bant altı = bozulma işareti, "
             "kanıt değil. Referans >= 20M$ likit coinler.</i>")
    return "\n".join(L)


def ref_mismatch(cfg, ref: Optional[Dict] = None) -> Optional[str]:
    """Referans baska MAX_OPEN_POSITIONS ile uretildiyse uyari metni (bant karsilastirilamaz)."""
    ref = ref if ref is not None else load_ref()
    n = ((ref or {}).get("policy") or {}).get("max_positions")
    if n is None or n == cfg.max_open_positions:
        return None
    return (f"⚠️ Referans {n} pozisyonla üretilmiş, bot {cfg.max_open_positions} pozisyonla çalışıyor: bant "
            f"karşılaştırması geçersiz, bildirim gönderilmez. Yeniden üret: python -m orion k0 --yaz "
            f"--pozisyon {cfg.max_open_positions}")


def check(storage, cfg, notify, esc=lambda s: s) -> Optional[Dict]:
    """Kapanistan sonra cagrilir. Durum 'alt'a girince ya da 'alt'tan cikinca BIR KEZ bildirir."""
    if cfg.risk_mode != "risk":
        return None
    ref = load_ref()
    if ref_mismatch(cfg, ref):
        return None   # referans baska pozisyon sayisiyla uretilmis: yanlis alarm verme (sapma komutu uyarir)
    r = report(storage.closed_trades(0, mode=cfg.mode), cfg.mode, cfg.risk_per_trade_usdt, ref)
    prev = storage.get(STATE_KEY) or {}
    if r["status"] in ("bant", "alt", "ust"):
        was_alt = prev.get("status") == "alt"
        if (r["status"] == "alt") != was_alt:
            notify(text(r, esc))
        storage.set(STATE_KEY, {"status": r["status"], "n": r["n"]})
    return r

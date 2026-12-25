"""Alim gecikmesi olcumu (kullanici istegi 23.12.2026): sinyal mumu kapanisi -> gercek giris.

Yalniz okur. Her islemde kayitli alanlar: meta.signal_close (sinyal mumunun kapanis fiyati), opened_bar_ts
(mumun acilisi), opened_at / entry_price (gercek giris). Paper girisinde simule kayma (SLIPPAGE_PCT) vardir;
gecikmenin payi kaymadan AYRI gosterilir.

Dikkat (yorum siniri): "kayma $" = ayni miktari mum kapanisinda alsaydik giris fiyati farki x miktar. Bu
islemin K/Z'sine birebir eklenmez: sabit semada TP/SL girise gore kuruldugundan gec giris tum hedefi kaydirir
ve cikis da degisebilir. Gecikme gruplarinin K/Z karsilastirmasi gozlemseldir (nedensellik iddiasi yok).
"""

from __future__ import annotations

import statistics
from typing import Any, Dict, Iterable, List, Optional

from . import fmt

BUCKETS = ((0, 60, "< 1 dk"), (60, 300, "1–5 dk"), (300, 900, "5–15 dk"), (900, 10 ** 9, "≥ 15 dk"))


def trade_row(t, timeframe_ms: int, slippage_pct: float) -> Optional[Dict[str, Any]]:
    ref = (t.meta or {}).get("signal_close")
    if not ref or not t.entry_price or not t.opened_bar_ts or not t.opened_at:
        return None
    d = 1 if t.side == "long" else -1
    qty = t.qty * (t.contract_size or 1.0)
    # paper: kaydedilen giris = piyasa x (1 +/- kayma); piyasa fiyatini geri cikar. Canli: gercek dolum.
    mkt = t.entry_price / (1 + d * slippage_pct / 100) if t.mode == "paper" else t.entry_price
    delay = (t.opened_at - (t.opened_bar_ts + timeframe_ms)) / 1000
    drift = d * (mkt - ref)                       # > 0: gecikme yuzunden daha kotu fiyat
    return {
        "id": t.id, "symbol": t.symbol, "side": t.side, "mode": t.mode, "delay_s": delay,
        "drift_pct": drift / ref * 100, "drift_usd": drift * qty,
        "drift_r": (drift * qty / t.risk_usdt) if t.risk_usdt else None,
        "slip_usd": d * (t.entry_price - mkt) * qty,   # simule kayma (paper) / 0 (canli)
        "pnl": t.pnl_usdt, "closed": t.status == "closed",
    }


def summarize(trades: Iterable, timeframe_ms: int, slippage_pct: float) -> Dict[str, Any]:
    rows = [r for r in (trade_row(t, timeframe_ms, slippage_pct) for t in trades) if r]
    out: Dict[str, Any] = {"n": len(rows), "rows": rows, "buckets": []}
    if not rows:
        return out
    delays = [r["delay_s"] for r in rows]
    closed = [r for r in rows if r["closed"] and r["pnl"] is not None]
    out.update({
        "delay_median_s": statistics.median(delays), "delay_max_s": max(delays),
        "drift_usd_sum": sum(r["drift_usd"] for r in rows),
        "drift_pct_mean": statistics.fmean(r["drift_pct"] for r in rows),
        "adverse": sum(1 for r in rows if r["drift_usd"] > 0),
        "slip_usd_sum": sum(r["slip_usd"] for r in rows),
        "pnl_sum": sum(r["pnl"] for r in closed), "closed": len(closed),
    })
    for lo, hi, label in BUCKETS:
        b = [r for r in rows if lo <= r["delay_s"] < hi]
        bc = [r for r in b if r in closed]
        out["buckets"].append({
            "label": label, "n": len(b),
            "drift_usd_mean": statistics.fmean(r["drift_usd"] for r in b) if b else None,
            "drift_pct_mean": statistics.fmean(r["drift_pct"] for r in b) if b else None,
            "closed": len(bc), "pnl_mean": statistics.fmean(r["pnl"] for r in bc) if bc else None,
            "win": (sum(1 for r in bc if r["pnl"] > 0) / len(bc)) if bc else None,
        })
    return out


def _dur(s: float) -> str:
    return f"{s:.0f} sn" if s < 90 else f"{s / 60:.1f} dk".replace(".", ",")


def report(s: Dict[str, Any], mode: str) -> str:
    if not s["n"]:
        return (f"{mode} modunda sinyal fiyati kayitli islem yok (meta.signal_close). "
                "Olcum icin en az birkac islem gerekir; veri uydurulmaz.")
    L = [f"ALIM GECIKMESI · {mode} · {s['n']} islem ({s['closed']} kapanmis)", "",
         f"Sinyal mumu kapanisindan girise: ortanca {_dur(s['delay_median_s'])}, en uzun {_dur(s['delay_max_s'])}",
         f"Gecikmenin fiyat etkisi (kayma haric): toplam {fmt.usd(-s['drift_usd_sum'])} $ · "
         f"ortalama {fmt.pct(-s['drift_pct_mean'])} · aleyhte {s['adverse']}/{s['n']} islem",
         f"Simule kayma (paper SLIPPAGE_PCT): toplam {fmt.usd(-s['slip_usd_sum'])} $",
         f"Kapanmis islemlerin net K/Z toplami: {fmt.usd(s['pnl_sum'])} $", "",
         "Gecikme grubu | islem | ort. fiyat etkisi | kapanan | ort. K/Z | kazanan"]
    for b in s["buckets"]:
        if not b["n"]:
            continue
        L.append(f"{b['label']} | {b['n']} | {fmt.usd(-b['drift_usd_mean'])} $ ({fmt.pct(-b['drift_pct_mean'])}) | "
                 f"{b['closed']} | " + (f"{fmt.usd(b['pnl_mean'])} $" if b["pnl_mean"] is not None else "—")
                 + " | " + (f"%{b['win'] * 100:.0f}" if b["win"] is not None else "—"))
    L += ["", "Fiyat etkisi: eksi = gecikme yuzunden daha kotu giris, arti = daha iyi giris.",
          "Not: bu fark islemin K/Z'sine birebir eklenmez (TP/SL girise gore kurulur); gruplar arasi K/Z farki",
          "gozlemseldir, az islemde rastlantiyla olusabilir."]
    return "\n".join(L)


def worst(s: Dict[str, Any], n: int = 5) -> List[str]:
    rows = sorted(s["rows"], key=lambda r: r["drift_usd"], reverse=True)[:n]
    return [f"#{r['id']} {r['symbol']} {r['side']} · {_dur(r['delay_s'])} · {fmt.usd(-r['drift_usd'])} $ "
            f"({fmt.pct(-r['drift_pct'])})" for r in rows if r["drift_usd"] > 0]


SINCE_FORMATS = ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%d.%m.%Y %H:%M", "%d.%m.%Y")
TR_OFFSET_MS = 3 * 3600 * 1000   # Turkiye UTC+3 (yaz saati yok); yalniz ekranda bilgi icin


def parse_since(tokens: List[str]) -> Optional[int]:
    """'2026-12-23', '2026-12-23 14:00', '2026-12-23T14:00', '23.12.2026 14:00' -> UTC ms. Gecersizse None."""
    from datetime import datetime, timezone
    txt = " ".join(t.strip() for t in tokens if t.strip())
    for f in SINCE_FORMATS:
        try:
            return int(datetime.strptime(txt, f).replace(tzinfo=timezone.utc).timestamp() * 1000)
        except ValueError:
            continue
    return None


def since_label(ms: int) -> str:
    from datetime import datetime, timezone
    tr = datetime.fromtimestamp((ms + TR_OFFSET_MS) / 1000, tz=timezone.utc).strftime("%d.%m %H:%M")
    return f"{fmt.utc_str(ms)} (Turkiye {tr}) sonrasi acilan islemler"

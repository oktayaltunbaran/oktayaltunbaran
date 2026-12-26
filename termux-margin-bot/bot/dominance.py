"""BTC + BTC.D matrisi, canli (kullanici 24.12.2026; docs/orion/DOMINANS_PROMPT.md, E041/E042).

Iki olcu, ikisi de GERCEK veri (uydurma yok; olcu yoksa None ve filtre uygulanmaz):
  1) Vekil (karar bununla; gecmis testle AYNI tanim, orion/features/dominance.py):
       btc = BTC son 24 saat getirisi (%), alt = likit altcoinlerin (30g ort. gunluk hacim >= 20M$) hacim agirlikli
       24 saat getirisi, rel = btc - alt. Botun zaten cektigi 2s mumlardan (ek borsa istegi YOK).
  2) Gercek BTC.D (yalniz bilgi): CoinGecko /global market_cap_percentage.btc, turda bir istek. 24 saatlik degisim
     botun kendi kayitlarindan (kv dom:hist); 24 saat dolmadan "—".
Her tur sonu durum kv dom:state'e ve signals tablosuna (symbol 'BTC.D', action 'dom') yazilir: ileriye donuk olcum.
Filtre (DOM_FILTER=matris|alt) YALNIZ paper; canlida kapali. Hata islemi ASLA durdurmaz."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from orion.features import dominance as DM  # saf python, ag/numpy yok

from .fmt import g, num

log = logging.getLogger("bot.dominance")

RULE_OF = {"matris": "E041", "alt": "E042"}
HIST_KEEP = 40                   # ~3 gun (2s turlar)
DAY_MS = 86_400_000
CG_URL = "https://api.coingecko.com/api/v3/global"


def base_of(symbol: str) -> str:
    return symbol.split("/")[0].split(":")[0].upper()


def proxy_from_candles(candles: Dict[str, Sequence[Sequence[float]]], tf_ms: int) -> Dict[str, Any]:
    """candles: sembol -> kapanmis mumlar [ts, o, h, l, c, v] (zaman sirali). Gecmis testteki tanimla ayni vekil."""
    bars24 = DAY_MS // tf_ms
    bars30 = 30 * DAY_MS // tf_ms
    btc = None
    acc_w = acc_wr = 0.0
    n = 0
    last_ts = None
    for sym, rows in candles.items():
        if len(rows) < bars24 + 1:
            continue
        c1, c0 = rows[-1], rows[-1 - bars24]
        if c1[0] - c0[0] != bars24 * tf_ms or not c0[4]:
            continue
        ret = (c1[4] / c0[4] - 1) * 100
        last_ts = max(last_ts or 0, c1[0])
        if base_of(sym) == "BTC":
            btc = ret
            continue
        if len(rows) < bars30 or rows[-1][0] - rows[-bars30][0] != (bars30 - 1) * tf_ms:
            continue
        qv = sum((r[5] or 0.0) * (r[4] or 0.0) for r in rows[-bars30:]) / 30   # gunluk ortalama USDT hacmi (yaklasik)
        if qv < DM.MIN_QV:
            continue
        acc_w += qv
        acc_wr += qv * ret
        n += 1
    alt = acc_wr / acc_w if acc_w > 0 and n >= DM.MIN_ALTS else None
    rel = btc - alt if (btc is not None and alt is not None) else None
    return {"btc": btc, "alt": alt, "rel": rel, "n_alts": n, "bar_ts": last_ts, "regime": DM.regime(btc, rel)}


def fetch_global(http_get: Callable[..., Any]) -> Optional[Tuple[float, float]]:
    """(btc_d %, btc_usd). BTC fiyati = toplam piyasa degeri usd / btc (ayni yanittan)."""
    d = (http_get(CG_URL) or {}).get("data") or {}
    pct = (d.get("market_cap_percentage") or {}).get("btc")
    tm = d.get("total_market_cap") or {}
    if pct is None or not tm.get("btc"):
        return None
    return float(pct), float(tm["usd"]) / float(tm["btc"])


def chg24(hist: List[list], now_ms: int) -> Optional[float]:
    """Gercek BTC.D'nin 24 saatlik degisimi (puan): 21-27 saat onceki en yakin kayit; yoksa None."""
    best = None
    for ts, d, _ in hist[:-1]:
        age = now_ms - ts
        if 21 * 3_600_000 <= age <= 27 * 3_600_000 and (best is None or abs(age - DAY_MS) < abs(now_ms - best[0] - DAY_MS)):
            best = (ts, d)
    return None if best is None or not hist else hist[-1][1] - best[1]


def update(storage, candles: Dict[str, Sequence[Sequence[float]]], tf_ms: int, now_ms: int,
           http_get: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    st = proxy_from_candles(candles, tf_ms)
    st["ts"] = now_ms
    hist = list(storage.get("dom:hist", []) or [])
    if http_get is not None:
        try:
            g = fetch_global(http_get)
            if g:
                hist.append([now_ms, g[0], g[1]])
                hist = hist[-HIST_KEEP:]
                storage.set("dom:hist", hist)
        except Exception as e:  # noqa: BLE001 - bilgi olcusu; hata islemi etkilemez
            log.warning("CoinGecko BTC.D: %s", e)
    if hist and now_ms - hist[-1][0] <= 3 * 3_600_000:
        st["btc_d"], st["btc_d_chg24"] = hist[-1][1], chg24(hist, now_ms)
    else:
        st["btc_d"], st["btc_d_chg24"] = None, None
    storage.set("dom:state", st)
    storage.log_signal("BTC.D", None, "dom", st)
    return st


def filter_rule(cfg) -> Optional[str]:
    if getattr(cfg, "is_live", False):
        return None
    return RULE_OF.get(getattr(cfg, "dom_filter", "kapali"))


def decide(cfg, st: Optional[Dict[str, Any]], side: str, symbol: str, now_ms: int, tf_ms: int) -> Optional[bool]:
    """False = ele. Durum bayatsa (> 1 mum) ya da olcu yoksa None (filtre yok)."""
    rule = filter_rule(cfg)
    if rule is None or not st or now_ms - (st.get("ts") or 0) > tf_ms + 600_000:
        return None
    return DM.allowed(rule, st.get("regime"), side, base_of(symbol))


def _f(x, suf="", sign=True) -> str:
    return "—" if x is None else num(x, 2, sign) + suf


def text(cfg, st: Optional[Dict[str, Any]], now_ms: int) -> str:
    if not st:
        return "🧭 <b>BTC + BTC.D</b>\nHenüz ölçüm yok (ilk 2s tur sonunda yazılır)."
    age = (now_ms - (st.get("ts") or now_ms)) / 60_000
    reg = st.get("regime")
    mode = {"kapali": "kapalı (yalnız ölçer)", "matris": "matris (E041)", "alt": "alt odaklı (E042)"}[cfg.dom_filter]
    if cfg.is_live and cfg.dom_filter != "kapali":
        mode += " — canlıda uygulanmaz"
    lines = ["🧭 <b>BTC + BTC.D</b>",
             f"Durum: <b>{reg or '—'}</b> {DM.REGIMES.get(reg, 'ölçü yok')}",
             f"BTC 24s: {_f(st.get('btc'), suf='%')} · alt sepeti 24s: {_f(st.get('alt'), suf='%')} "
             f"({st.get('n_alts', 0)} coin)",
             f"Dominans vekili (BTC − alt): {_f(st.get('rel'), suf=' puan')} (bant ±{g(DM.DOM_BAND)}; BTC bandı ±%{g(DM.BTC_BAND)})",
             f"Gerçek BTC.D (CoinGecko): {_f(st.get('btc_d'), '%', False)} · 24s: {_f(st.get('btc_d_chg24'), suf=' puan')}",
             f"Filtre: {mode}",
             f"<i>Ölçüm {age:.0f} dk önce. Karar vekille (geçmiş testle aynı tanım); gerçek BTC.D stablecoin payını da "
             "içerir, yalnız bilgi. Kâr garantisi yok.</i>"]
    return "\n".join(lines)

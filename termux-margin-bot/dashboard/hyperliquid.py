"""Hyperliquid herkese acik verisi (yalniz okur, anahtar yok, emir yok).

Kaynak: ``POST https://api.hyperliquid.xyz/info`` (23.12.2026'da canli yanitlarla dogrulandi):

- ``metaAndAssetCtxs``: tum coinler icin funding (SAATLIK oran), acik pozisyon (coin adedi), mark/oracle
  fiyati, premium, 24 saat hacim. Listeden cikmis coinler ``isDelisted``.
- ``predictedFundings``: Binance / Hyperliquid / Bybit icin bir sonraki funding orani ve araligi (saat).
- ``clearinghouseState`` + ``user``: herhangi bir cuzdanin acik vadeli pozisyonlari (blokzincir herkese acik).

Balina listesi ``stats-data.hyperliquid.xyz/Mainnet/leaderboard`` dosyasindan secilir. Dosya ~40 MB oldugu icin
panel onu ASLA indirmez; yalniz Termux'ta ``python main.py balina-sec`` ile (tercihen Wi-Fi) bir kez indirilir,
satir satir okunur (bellekte tamami tutulmaz) ve secilen adresler ``data/hl_whales.json``'a yazilir.

Bu veriler GORUNTU icindir: botun karar/risk motoruna girmez. Trader/OI olculeri ORION'da sinyal olarak
denendi ve tutmadi (T1, R4); sinyale sokmak ancak on kayitli deney + ileriye donuk veriyle olur.
"""

from __future__ import annotations

import codecs
import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional

INFO_URL = "https://api.hyperliquid.xyz/info"
LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
VENUES = {"BinPerp": "binance", "HlPerp": "hyperliquid", "BybitPerp": "bybit"}
MIN_VOL = 5e6          # uc deger listelerinde 24 saat hacmi bunun altindaki coinler elenir (botun evren esigi)
WHALES_FILE = "hl_whales.json"
WHALE_N = 20           # izlenen cuzdan sayisi (panel her tazelemede cuzdan basina 1 istek)


def _f(v: Any) -> Optional[float]:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ piyasa: funding + acik pozisyon
def parse_market(raw: Any) -> List[Dict[str, Any]]:
    """metaAndAssetCtxs yanitini satirlara cevirir. Listeden cikmis ve fiyati olmayan coinler atlanir."""
    meta, ctxs = raw[0], raw[1]
    rows = []
    for u, c in zip(meta.get("universe") or [], ctxs or []):
        if u.get("isDelisted"):
            continue
        mark = _f(c.get("markPx"))
        fund = _f(c.get("funding"))
        if not mark or fund is None:
            continue
        oi = _f(c.get("openInterest")) or 0.0
        prev = _f(c.get("prevDayPx"))
        prem = _f(c.get("premium"))
        rows.append({
            "coin": u["name"], "mark": mark, "oracle": _f(c.get("oraclePx")),
            "funding_1h": fund, "funding_8h": fund * 8.0,          # Hyperliquid funding'i saatlik oder
            "oi_coins": oi, "oi_usd": oi * mark,
            "premium_pct": prem * 100 if prem is not None else None,
            "volume_usd": _f(c.get("dayNtlVlm")) or 0.0,
            "change_pct": (mark - prev) / prev * 100 if prev else None,
            "max_leverage": u.get("maxLeverage"),
        })
    return rows


def market_summary(rows: List[Dict[str, Any]], n: int = 8) -> Dict[str, Any]:
    liquid = [r for r in rows if r["volume_usd"] >= MIN_VOL]
    by_f = sorted(liquid, key=lambda r: r["funding_8h"])
    return {
        "coins": len(rows), "liquid": len(liquid),
        "oi_total_usd": sum(r["oi_usd"] for r in rows),
        "volume_total_usd": sum(r["volume_usd"] for r in rows),
        "top_oi": sorted(rows, key=lambda r: r["oi_usd"], reverse=True)[:n],
        "highest_funding": [r for r in by_f[::-1] if r["funding_8h"] > 0][:6],
        "lowest_funding": [r for r in by_f if r["funding_8h"] < 0][:6],
    }


# ------------------------------------------------------------------ borsalar arasi funding
def parse_predicted(raw: Any) -> List[Dict[str, Any]]:
    """predictedFundings -> coin basina 8 saat esdegeri oranlar (araliklar farkli: Hyperliquid 1 sa,
    Binance/Bybit 4 veya 8 sa). En az iki borsada olan coinler; fark = en yuksek - en dusuk."""
    out = []
    for item in raw or []:
        coin, venues = item[0], item[1]
        rates: Dict[str, float] = {}
        for vname, d in venues or []:
            key = VENUES.get(vname)
            r, h = _f((d or {}).get("fundingRate")), _f((d or {}).get("fundingIntervalHours"))
            if key is None or r is None or not h:
                continue
            rates[key] = r * 8.0 / h
        if len(rates) < 2:
            continue
        hi, lo = max(rates, key=rates.get), min(rates, key=rates.get)
        out.append({"coin": coin, "rates_8h": rates, "spread_8h": rates[hi] - rates[lo], "high": hi, "low": lo})
    return out


def predicted_summary(rows: List[Dict[str, Any]], liquid: Optional[set] = None, n: int = 8) -> Dict[str, Any]:
    pool = [r for r in rows if liquid is None or r["coin"] in liquid]
    pool.sort(key=lambda r: r["spread_8h"], reverse=True)
    return {"coins": len(rows), "widest": pool[:n]}


# ------------------------------------------------------------------ balinalar
def iter_leaderboard(fp, chunk: int = 1 << 16) -> Iterator[Dict[str, Any]]:
    """Sira listesini satir satir okur (~40 MB dosyanin tamami bellege alinmaz).
    fp: bayt ya da metin donduren ``read(n)`` nesnesi."""
    dec = json.JSONDecoder()
    utf8 = codecs.getincrementaldecoder("utf-8")("replace")   # ad parca sinirinda bolunebilir (cok baytli harf, emoji)
    buf = ""
    started = False
    eof = False

    def more() -> bool:
        nonlocal buf, eof
        b = fp.read(chunk)
        if not b:
            eof = True
            return False
        buf += utf8.decode(b) if isinstance(b, (bytes, bytearray)) else b
        return True

    while not started:
        i = buf.find('"leaderboardRows"')
        j = buf.find("[", i) if i >= 0 else -1
        if j >= 0:
            buf, started = buf[j + 1:], True
        elif not more():
            return
    while True:
        k = 0
        while k < len(buf) and buf[k] in " \t\r\n,":
            k += 1
        buf = buf[k:]
        if buf.startswith("]"):
            return
        try:
            obj, end = dec.raw_decode(buf)
        except json.JSONDecodeError:
            if eof or not more():
                return
            continue
        buf = buf[end:]
        yield obj


def _window(row: Dict[str, Any], name: str) -> Dict[str, float]:
    for w in row.get("windowPerformances") or []:
        if w and w[0] == name:
            d = w[1] or {}
            return {"pnl": _f(d.get("pnl")) or 0.0, "roi": _f(d.get("roi")) or 0.0, "vlm": _f(d.get("vlm")) or 0.0}
    return {"pnl": 0.0, "roi": 0.0, "vlm": 0.0}


def pick_whales(rows: Iterable[Dict[str, Any]], n: int = WHALE_N, min_value: float = 1e6,
                min_month_vlm: float = 1e7) -> List[Dict[str, Any]]:
    """Son 30 gunde en cok kazanan, aktif (hacimli) ve buyuk hesaplar. En buyuk hesaplarin cogu vadeli
    pozisyon tutmuyor (23.12.2026 olcumu: hesap degerine gore ilk 12'nin hicbirinde pozisyon yok), bu yuzden
    secim hesap degerine degil aylik K/Z'ye gore."""
    best: List[Dict[str, Any]] = []
    for r in rows:
        addr = str(r.get("ethAddress") or "").lower()
        val = _f(r.get("accountValue")) or 0.0
        m = _window(r, "month")
        if not addr.startswith("0x") or len(addr) != 42 or val < min_value or m["vlm"] < min_month_vlm:
            continue
        best.append({"address": addr, "account_value": val, "month_pnl": m["pnl"], "month_roi": m["roi"],
                     "name": r.get("displayName")})
        if len(best) > 4 * n:                               # bellekte kucuk tut
            best.sort(key=lambda x: x["month_pnl"], reverse=True)
            del best[n:]
    best.sort(key=lambda x: x["month_pnl"], reverse=True)
    return best[:n]


def save_whales(data_dir: Path, wallets: List[Dict[str, Any]], scanned: int) -> Path:
    p = Path(data_dir) / WHALES_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"selected_at": int(time.time() * 1000), "scanned": scanned,
                               "criteria": "son 30 gün K/Z en yüksek; hesap >= 1M$, 30 gün hacim >= 10M$",
                               "wallets": wallets}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)
    return p


def load_whales(data_dir: Path) -> Optional[Dict[str, Any]]:
    p = Path(data_dir) / WHALES_FILE
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ws = [w for w in d.get("wallets") or [] if isinstance(w, dict) and str(w.get("address", "")).startswith("0x")]
    return {**d, "wallets": ws[:WHALE_N]}


def parse_positions(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for ap in (state or {}).get("assetPositions") or []:
        p = ap.get("position") or {}
        size = _f(p.get("szi"))
        if not size:
            continue
        lev = p.get("leverage") or {}
        out.append({"coin": p.get("coin"), "side": "long" if size > 0 else "short", "size": abs(size),
                    "value_usd": _f(p.get("positionValue")) or 0.0, "entry": _f(p.get("entryPx")),
                    "upnl": _f(p.get("unrealizedPnl")), "leverage": _f(lev.get("value")),
                    "liq": _f(p.get("liquidationPx"))})
    out.sort(key=lambda x: x["value_usd"], reverse=True)
    return out


def whale_summary(wallets: List[Dict[str, Any]], positions: Dict[str, Optional[List[Dict[str, Any]]]],
                  n: int = 10) -> Dict[str, Any]:
    """Coin basina izlenen cuzdanlarin toplam long/short buyuklugu + cuzdan listesi.
    positions[adres] None = o cuzdan okunamadi (sayilmaz, ayrica belirtilir)."""
    coins: Dict[str, Dict[str, Any]] = {}
    rows = []
    failed = 0
    for rank, w in enumerate(wallets, 1):           # liste 30 gun K/Z'ye gore sirali: 1 = en cok kazanan
        ps = positions.get(w["address"])
        if ps is None:
            failed += 1
            continue
        for p in ps:
            c = coins.setdefault(p["coin"], {"coin": p["coin"], "long_usd": 0.0, "short_usd": 0.0,
                                             "n_long": 0, "n_short": 0})
            c[p["side"] + "_usd"] += p["value_usd"]
            c["n_" + p["side"]] += 1
        rows.append({**w, "rank": rank, "positions": len(ps), "gross_usd": sum(p["value_usd"] for p in ps),
                     "upnl": sum(p["upnl"] or 0.0 for p in ps), "top": ps[:3]})
    for c in coins.values():
        c["net_usd"] = c["long_usd"] - c["short_usd"]
        c["gross_usd"] = c["long_usd"] + c["short_usd"]
    top = sorted(coins.values(), key=lambda c: c["gross_usd"], reverse=True)[:n]
    rows.sort(key=lambda r: r["gross_usd"], reverse=True)
    long_t = sum(c["long_usd"] for c in coins.values())
    short_t = sum(c["short_usd"] for c in coins.values())
    return {"long_usd": long_t, "short_usd": short_t,
            "long_share": long_t / (long_t + short_t) * 100 if long_t + short_t else None,
            "tracked": len(wallets), "read": len(wallets) - failed, "failed": failed,
            "with_positions": sum(1 for r in rows if r["positions"]), "coins": top, "wallets": rows}


# ------------------------------------------------------------------ ag (panel is parcacigi)
class Client:
    """Hyperliquid bilgi ucu. ``post``: (url, govde) -> JSON; testlerde sahtesi verilir."""

    def __init__(self, post: Optional[Callable[[str, Dict[str, Any]], Any]] = None, timeout: float = 10.0):
        self._post = post
        self.timeout = timeout
        self._s = None

    def info(self, body: Dict[str, Any]) -> Any:
        if self._post is not None:
            return self._post(INFO_URL, body)
        if self._s is None:
            import requests
            self._s = requests.Session()
            self._s.headers.update({"User-Agent": "termux-margin-bot/1.0", "Content-Type": "application/json"})
        r = self._s.post(INFO_URL, data=json.dumps(body), timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def market(self) -> Dict[str, Any]:
        rows = parse_market(self.info({"type": "metaAndAssetCtxs"}))
        return {**market_summary(rows), "liquid_coins": [r["coin"] for r in rows if r["volume_usd"] >= MIN_VOL]}

    def predicted(self, liquid: Optional[set] = None) -> Dict[str, Any]:
        return predicted_summary(parse_predicted(self.info({"type": "predictedFundings"})), liquid)

    def whales(self, data_dir: Path) -> Dict[str, Any]:
        lst = load_whales(data_dir)
        if not lst or not lst["wallets"]:
            return {"configured": False, "tracked": 0}
        pos: Dict[str, Optional[List[Dict[str, Any]]]] = {}
        for w in lst["wallets"]:
            try:
                pos[w["address"]] = parse_positions(self.info({"type": "clearinghouseState", "user": w["address"]}))
            except Exception:  # noqa: BLE001 - tek cuzdan hatasi digerlerini durdurmaz; sayida belirtilir
                pos[w["address"]] = None
        return {"configured": True, "selected_at": lst.get("selected_at"), "criteria": lst.get("criteria"),
                **whale_summary(lst["wallets"], pos)}


def select_whales(data_dir: Path, opener: Optional[Callable[[str], Any]] = None, n: int = WHALE_N) -> Dict[str, Any]:
    """Termux komutu: sira listesini indirip (akis halinde) en iyi n cuzdani secer ve kaydeder."""
    if opener is None:
        import requests

        def opener(url):
            r = requests.get(url, stream=True, timeout=60, headers={"User-Agent": "termux-margin-bot/1.0"})
            r.raise_for_status()
            r.raw.decode_content = True
            return r.raw
    fp = opener(LEADERBOARD_URL)
    scanned = [0]

    def counted():
        for row in iter_leaderboard(fp):
            scanned[0] += 1
            yield row
    wallets = pick_whales(counted(), n=n)
    if not wallets:
        raise ValueError("sıra listesinde uygun cüzdan bulunamadı (dosya biçimi değişmiş olabilir)")
    path = save_whales(data_dir, wallets, scanned[0])
    return {"path": str(path), "scanned": scanned[0], "wallets": wallets}

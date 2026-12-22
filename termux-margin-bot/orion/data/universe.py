"""Arastirma evreni: Binance USDT-M arsivindeki TUM sozlesmeler, listeden cikmislar dahil.

Neden cikmislar dahil: yalnizca bugun listede olan coinlerle test, batip listeden cikanlari
gormedigi icin sonuclari iyimser gosterir (hayatta kalanlar yanilgisi).

Sinif (yalnizca COIN arastirmaya girer):
1. Binance exchangeInfo `underlyingType` (telefondan erisilir; bazi bolgelerde 451 doner):
   COIN -> COIN, digeri (or. hisse / emtia / endeks) -> NONCRYPTO.
2. Erisilemezse veya sembol orada yoksa (cok eski, listeden cikmis): asagidaki ELLE DOGRULANMIS
   kripto-disi listede ise NONCRYPTO, degilse COIN. Kaynak her satirda kayitlidir.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.parse
from typing import Callable, Dict, List, Optional, Tuple

LIST_HOST = "s3-ap-northeast-1.amazonaws.com"
LIST_URL = f"https://{LIST_HOST}/data.binance.vision"
INFO_URL = "https://fapi.binance.com/fapi/v1/exchangeInfo"

# Yuksek guvenle kripto OLMAYAN dayanak varliklar (hisse, ETF, emtia, doviz, endeks, sabit coin).
# Emin olunmayan sembol buraya EKLENMEZ; telefonda exchangeInfo siniflandirmasi tamamlar.
NONCRYPTO = set("""
AAPL ABBV ACN ADBE AMAT AMD AMDL AMGN AMZN ARM ASML AVGO BABA BITO BRKB CCJ CEG COIN COST CRCL CRM CRWD
CSCO DDOG DELL DIS DKNG EBAY EWJ EWY EWZ GDX GME GOOGL GS HOOD IBIT IBKR IBM INTC IONQ IWM JNJ JPM KLAC
LLY LRCX MARA MCD MELI META MRK MRNA MRVL MSFT MSTR MU NFLX NIO NKE NVDA NVDL NVO ORCL PANW PDD PFE
PLTR PYPL QCOM QQQ RDDT RIVN SHOP SMCI SNOW SOXL SOXS SPY SQQQ TQQQ TSLA TSLL TSM TXN UBER UNH UVXY
WMT XLE XOM
HK0700 HK0992 HK1810 SAMSUNG SKHYNIX TENCENT XIAOMI
XAU XAG XPD XPT NATGAS COPPER USDBRL
BTCDOM DEFI FOOTBALL BLUEBIRD
USDC
""".split())

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    pair TEXT NOT NULL, kind TEXT NOT NULL, months TEXT NOT NULL, updated INTEGER NOT NULL,
    PRIMARY KEY (pair, kind));
CREATE TABLE IF NOT EXISTS symbols (
    symbol TEXT PRIMARY KEY,      -- taban (BTC, 1000PEPE ...)
    pair TEXT NOT NULL,           -- BTCUSDT
    klass TEXT NOT NULL,          -- COIN | NONCRYPTO
    source TEXT NOT NULL,         -- exchangeInfo:<underlyingType> | liste | varsayilan
    status TEXT,                  -- exchangeInfo durumu (TRADING, SETTLING ...) ya da NULL (orada yok)
    updated INTEGER NOT NULL);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def parse_listing(xml: str, prefix: str) -> Tuple[List[str], Optional[str]]:
    names = re.findall(r"<Prefix>" + re.escape(prefix) + r"([^/<]+)/</Prefix>", xml)
    nxt = None
    if "<IsTruncated>true</IsTruncated>" in xml:
        m = re.findall(r"<NextMarker>([^<]+)</NextMarker>", xml)
        nxt = m[0] if m else None
    return names, nxt


def list_pairs(get_text: Callable[[str], str], max_pages: int = 20) -> List[str]:
    """Arsivdeki USDT vadeli ciftler (cari sozlesme; _YYMMDD vadeli olanlar haric)."""
    prefix = "data/futures/um/monthly/klines/"
    out, marker = [], ""
    for _ in range(max_pages):
        q = urllib.parse.urlencode({"delimiter": "/", "prefix": prefix, "marker": marker})
        names, marker = parse_listing(get_text(f"{LIST_URL}?{q}"), prefix)
        out += names
        if not marker:
            break
    return sorted({p for p in out if p.endswith("USDT") and "_" not in p and len(p) > 4})


def available_months(get_text: Callable[[str], str], pair: str, kind: str) -> set:
    """Arsivde bu cift icin gercekten var olan aylik dosyalar ({'2021-01', ...})."""
    sub = {"klines": f"monthly/klines/{pair}/2h/", "funding": f"monthly/fundingRate/{pair}/"}[kind]
    prefix = f"data/futures/um/{sub}"
    months, marker = set(), ""
    for _ in range(10):
        q = urllib.parse.urlencode({"prefix": prefix, "marker": marker})
        xml = get_text(f"{LIST_URL}?{q}")
        months |= set(re.findall(r"<Key>[^<]*-(\d{4}-\d{2})\.zip</Key>", xml))
        if "<IsTruncated>true</IsTruncated>" not in xml:
            break
        keys = re.findall(r"<Key>([^<]+)</Key>", xml)
        marker = keys[-1] if keys else ""
        if not marker:
            break
    return months


def listings(conn: sqlite3.Connection, coins: List[str], get_text: Callable[[str], str], workers: int = 4,
             max_age_ms: int = 86_400_000, progress: Callable[[str], None] = lambda s: None,
             now_ms: Optional[int] = None) -> Dict[str, Optional[Dict[str, set]]]:
    """Coin basina arsivdeki aylik dosya listesi. 24 saatten yeni liste veritabanindan okunur (devam
    ederken yeniden istek yok). Liste alinamayan coin icin None: o coin listesiz (tum aylar denenerek)
    indirilir; tek bir ag hatasi tum calismayi durdurmaz."""
    import concurrent.futures as cf
    ensure(conn)
    now_ms = now_ms or int(time.time() * 1000)
    kinds = ("klines", "funding")
    cached: Dict[str, Dict[str, set]] = {}
    for pair, kind, months, upd in conn.execute("SELECT pair, kind, months, updated FROM listings"):
        if now_ms - upd <= max_age_ms:
            cached.setdefault(pair, {})[kind] = set(json.loads(months))
    out: Dict[str, Optional[Dict[str, set]]] = {}
    todo = []
    for c in coins:
        got = cached.get(f"{c}USDT", {})
        if all(k in got for k in kinds):
            out[c] = got
        else:
            todo.append(c)

    def one(c):
        try:
            return c, {k: available_months(get_text, f"{c}USDT", k) for k in kinds}
        except Exception:  # noqa: BLE001
            return c, None

    failed = 0
    with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for i, (c, res) in enumerate(ex.map(one, todo), 1):
            out[c] = res
            if res is None:
                failed += 1
            else:
                conn.executemany("INSERT OR REPLACE INTO listings VALUES (?,?,?,?)",
                                 [(f"{c}USDT", k, json.dumps(sorted(v)), now_ms) for k, v in res.items()])
            if i % 100 == 0 or i == len(todo):
                conn.commit()
                progress(f"liste {i}/{len(todo)} coin" + (f" · alinamayan {failed}" if failed else ""))
    conn.commit()
    if len(todo) < len(coins):
        progress(f"liste: {len(coins) - len(todo)} coin onceki calismadan (24 saat icinde)")
    return out


def parse_info(text: str) -> Dict[str, Tuple[str, str]]:
    """pair -> (underlyingType, status). Hata/engel cevabinda bos sozluk."""
    try:
        d = json.loads(text)
    except ValueError:
        return {}
    return {s["symbol"]: (str(s.get("underlyingType") or ""), str(s.get("status") or ""))
            for s in d.get("symbols", []) if isinstance(s, dict) and s.get("symbol")}


def classify(pairs: List[str], info: Dict[str, Tuple[str, str]]) -> List[tuple]:
    rows = []
    for pair in pairs:
        base = pair[:-4]
        if pair in info and info[pair][0]:
            ut, st = info[pair]
            klass = "COIN" if ut.upper() == "COIN" else "NONCRYPTO"
            rows.append((base, pair, klass, f"exchangeInfo:{ut}", st))
        elif base in NONCRYPTO:
            rows.append((base, pair, "NONCRYPTO", "liste", info.get(pair, ("", None))[1]))
        else:
            rows.append((base, pair, "COIN", "varsayilan", info.get(pair, ("", None))[1]))
    return rows


def refresh(conn: sqlite3.Connection, get_text: Callable[[str], str]) -> Dict[str, int]:
    ensure(conn)
    pairs = list_pairs(get_text)
    try:
        info = parse_info(get_text(INFO_URL))
    except Exception:  # noqa: BLE001 - bolge engeli / ag hatasi: elle liste devreye girer
        info = {}
    rows = classify(pairs, info)
    now = int(time.time() * 1000)
    conn.executemany("INSERT OR REPLACE INTO symbols VALUES (?,?,?,?,?,?)", [(*r, now) for r in rows])
    conn.commit()
    return {"pairs": len(pairs), "coin": sum(r[2] == "COIN" for r in rows),
            "noncrypto": sum(r[2] == "NONCRYPTO" for r in rows), "exchange_info": bool(info)}


def coins(conn: sqlite3.Connection) -> List[str]:
    ensure(conn)
    return [r[0] for r in conn.execute("SELECT symbol FROM symbols WHERE klass='COIN' ORDER BY symbol")]

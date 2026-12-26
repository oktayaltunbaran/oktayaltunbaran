"""T2: uc borsadan trader konumlanmasi toplayicisi (yalnizca resmi, herkese acik uc noktalar; anahtar yok).

Neden ileriye toplama: Binance REST yalnizca son 30 gunu, OKX istek basina 100, Bybit 500 kayit verir;
gecmise donuk test icin veri biriktirilmesi gerekir. Saatlik (`period=1h`) olcumler `trader_ratios`
tablosuna eklenir; ayni olcum ikinci kez yazilmaz. Telefon birkac gun kapali kalsa bile bir sonraki
calismada borsanin verdigi kadar geriye doldurulur.

Uc noktalar (kaynak: Binance resmi futures connector, Bybit resmi belge deposu, ccxt 4.5 OKX listesi):
  binance  fapi.binance.com/futures/data/{topLongShortPositionRatio, topLongShortAccountRatio,
           globalLongShortAccountRatio, takerlongshortRatio}?symbol=BTCUSDT&period=1h&limit<=500
  okx      www.okx.com/api/v5/rubik/stat/contracts/{long-short-account-ratio-contract,
           long-short-account-ratio-contract-top-trader, long-short-position-ratio-contract-top-trader}
           ?instId=BTC-USDT-SWAP&period=1H&limit<=100   -> {"code":"0","data":[[ts, oran], ...]}
  bybit    api.bybit.com/v5/market/account-ratio?category=linear&symbol=BTCUSDT&period=1h&limit<=500
           -> {"retCode":0,"result":{"list":[{"buyRatio","sellRatio","timestamp"}]}}

Olcu adlari (hepsi long/short orani, >1 = long agirlikli):
  crowd_ls    tum hesaplar (Binance global, OKX hesap orani, Bybit buy/sell kullanici orani)
  top_acc_ls  en buyuk hesaplarin hesap orani     (Binance, OKX)
  top_pos_ls  en buyuk hesaplarin pozisyon orani  (Binance, OKX)
  taker_ls    taker alim/satim hacim orani        (Binance)

Disaridan gelen yanit GUVENILMEZ veridir: yalnizca beklenen alanlar, sonlu ve makul sayilar alinir;
bicim beklenmedikse olcum yazilmaz, hata sayilir (uydurulmaz).
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
import urllib.error
import urllib.parse
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from . import archive

PERIOD_MS = 3_600_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS trader_ratios (
    exchange TEXT NOT NULL, symbol TEXT NOT NULL, metric TEXT NOT NULL, ts INTEGER NOT NULL,
    value REAL NOT NULL, fetched INTEGER NOT NULL,
    PRIMARY KEY (exchange, symbol, metric, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS trader_state (
    exchange TEXT NOT NULL, symbol TEXT NOT NULL, metric TEXT NOT NULL,
    last_ok INTEGER, last_error TEXT, errors INTEGER NOT NULL DEFAULT 0, skip_until INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (exchange, symbol, metric)) WITHOUT ROWID;
"""

# (borsa, olcu) -> (host, yol)
ENDPOINTS: Dict[Tuple[str, str], Tuple[str, str]] = {
    ("binance", "top_pos_ls"): ("fapi.binance.com", "/futures/data/topLongShortPositionRatio"),
    ("binance", "top_acc_ls"): ("fapi.binance.com", "/futures/data/topLongShortAccountRatio"),
    ("binance", "crowd_ls"): ("fapi.binance.com", "/futures/data/globalLongShortAccountRatio"),
    ("binance", "taker_ls"): ("fapi.binance.com", "/futures/data/takerlongshortRatio"),
    ("okx", "crowd_ls"): ("www.okx.com", "/api/v5/rubik/stat/contracts/long-short-account-ratio-contract"),
    ("okx", "top_acc_ls"): ("www.okx.com", "/api/v5/rubik/stat/contracts/long-short-account-ratio-contract-top-trader"),
    ("okx", "top_pos_ls"): ("www.okx.com", "/api/v5/rubik/stat/contracts/long-short-position-ratio-contract-top-trader"),
    ("bybit", "crowd_ls"): ("api.bybit.com", "/v5/market/account-ratio"),
}
EXCHANGES = ("binance", "okx", "bybit")
MIN_GAP_S = {"fapi.binance.com": 0.15, "www.okx.com": 0.45, "api.bybit.com": 0.15}  # borsa hiz sinirlarinin altinda
SKIP_MISSING_MS = 24 * 3_600_000     # coin o borsada yoksa bir gun sonra yeniden dene
MAX_RATIO = 1000.0


class Unsupported(Exception):
    """Coin bu borsada yok / sembol gecersiz (yeniden deneme anlamsiz)."""


# Binance/Bybit dusuk fiyatli coini carpanla listeler; OKX sade adla (oran sozlesme buyuklugunden bagimsiz).
# Onekler bot.exchanges._MULT_PREFIXES ile ayni (testli); ccxt'yi yuklememek icin burada ayri.
_MULTS = ("1000000", "1M", "100000", "10000", "1000")
_BYBIT_NAMES = {"1000SHIB": "SHIB1000"}    # Bybit'te carpan sonda (bot.exchanges._MULT_NAMES)


def okx_base(symbol: str) -> str:
    for m in _MULTS:
        if symbol.startswith(m) and symbol[len(m):len(m) + 1].isalpha():
            return symbol[len(m):]
    return symbol


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def url_for(exchange: str, metric: str, symbol: str) -> str:
    host, path = ENDPOINTS[(exchange, metric)]
    if exchange == "binance":
        q = {"symbol": f"{symbol}USDT", "period": "1h", "limit": "500"}
    elif exchange == "okx":
        q = {"instId": f"{okx_base(symbol)}-USDT-SWAP", "period": "1H", "limit": "100"}   # kayit Binance adiyla
    else:
        q = {"category": "linear", "symbol": f"{_BYBIT_NAMES.get(symbol, symbol)}USDT", "period": "1h", "limit": "500"}
    return f"https://{host}{path}?{urllib.parse.urlencode(q)}"


def _num(x) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _ok_ratio(v: Optional[float]) -> bool:
    return v is not None and 0 < v < MAX_RATIO


def _ok_ts(t, now_ms: int) -> Optional[int]:
    try:
        t = int(t)
    except (TypeError, ValueError):
        return None
    return t if 1_546_300_800_000 <= t <= now_ms + 86_400_000 else None   # 2019 .. yarin


def parse(exchange: str, metric: str, body: str, now_ms: int) -> List[Tuple[int, float]]:
    """(ts, oran) listesi. Bicim beklenmedikse ValueError; coin yoksa Unsupported."""
    try:
        d = json.loads(body)
    except json.JSONDecodeError:
        raise ValueError("JSON degil") from None
    out: List[Tuple[int, float]] = []
    if exchange == "binance":
        if isinstance(d, dict):
            raise (Unsupported if d.get("code") in (-1121, -1122) else ValueError)(str(d.get("msg", d))[:120])
        if not isinstance(d, list):
            raise ValueError("liste bekleniyordu")
        key = "buySellRatio" if metric == "taker_ls" else "longShortRatio"
        for x in d:
            if isinstance(x, dict):
                t, v = _ok_ts(x.get("timestamp"), now_ms), _num(x.get(key))
                if t is not None and _ok_ratio(v):
                    out.append((t, v))
    elif exchange == "okx":
        if not isinstance(d, dict):
            raise ValueError("nesne bekleniyordu")
        if str(d.get("code")) != "0":
            raise (Unsupported if str(d.get("code")) in ("51001", "51000", "50014") else ValueError)(
                f"okx {d.get('code')}: {str(d.get('msg'))[:100]}")
        for x in d.get("data") or []:
            if isinstance(x, list) and len(x) >= 2:
                t, v = _ok_ts(x[0], now_ms), _num(x[1])
                if t is not None and _ok_ratio(v):
                    out.append((t, v))
    else:
        if not isinstance(d, dict):
            raise ValueError("nesne bekleniyordu")
        if d.get("retCode") != 0:
            raise (Unsupported if d.get("retCode") in (10001, 110023) else ValueError)(
                f"bybit {d.get('retCode')}: {str(d.get('retMsg'))[:100]}")
        for x in (d.get("result") or {}).get("list") or []:
            if isinstance(x, dict):
                t, b, s = _ok_ts(x.get("timestamp"), now_ms), _num(x.get("buyRatio")), _num(x.get("sellRatio"))
                if t is not None and b is not None and s is not None and 0 < b < 1 and 0 < s < 1:
                    out.append((t, b / s))
    return out


def fetch_body(url: str, get: Callable[[str], bytes] = archive.http_get, retries: int = 2,
               sleep: Callable[[float], None] = time.sleep) -> str:
    """Gecici hata (ag, 429, 5xx) artan beklemeyle yeniden denenir; 400/404 hemen doner (coin yok)."""
    for attempt in range(retries + 1):
        try:
            return get(url).decode("utf-8")
        except archive.NotFound:
            raise Unsupported("404") from None
        except urllib.error.HTTPError as e:
            if e.code in (400, 403, 451) and attempt == 0:
                try:
                    return e.read().decode("utf-8")   # borsa hata govdesi (or. gecersiz sembol) -> parse karar verir
                except Exception:  # noqa: BLE001
                    raise ValueError(f"HTTP {e.code}") from None
            if e.code not in (429, 500, 502, 503, 504) or attempt >= retries:
                raise ValueError(f"HTTP {e.code}") from None
        except (urllib.error.URLError, OSError, TimeoutError):
            if attempt >= retries:
                raise
        sleep(2 ** (attempt + 1))
    raise RuntimeError("ulasilamaz")  # pragma: no cover


def collect(conn: sqlite3.Connection, coins: Iterable[str], exchanges: Iterable[str] = EXCHANGES,
            get: Callable[[str], bytes] = archive.http_get, now_ms: Optional[int] = None,
            sleep: Callable[[float], None] = time.sleep, progress=lambda s: None) -> Dict[str, int]:
    ensure(conn)
    now_ms = now_ms or int(time.time() * 1000)
    st = {"requests": 0, "rows": 0, "new": 0, "errors": 0, "unsupported": 0, "skipped": 0}
    last_call: Dict[str, float] = {}
    state = {(e, s, m): (sk or 0) for e, s, m, sk in conn.execute(
        "SELECT exchange, symbol, metric, skip_until FROM trader_state")}
    jobs = [(e, m, c) for e in exchanges for (ee, m) in ENDPOINTS if ee == e for c in coins]
    for i, (ex, metric, coin) in enumerate(jobs, 1):
        if state.get((ex, coin, metric), 0) > now_ms:
            st["skipped"] += 1
            continue
        host = ENDPOINTS[(ex, metric)][0]
        wait = MIN_GAP_S.get(host, 0.2) - (time.monotonic() - last_call.get(host, -1e9))
        if wait > 0:
            sleep(wait)
        last_call[host] = time.monotonic()
        st["requests"] += 1
        err, skip = None, 0
        try:
            rows = parse(ex, metric, fetch_body(url_for(ex, metric, coin), get, sleep=sleep), now_ms)
            before = conn.total_changes
            conn.executemany("INSERT OR IGNORE INTO trader_ratios VALUES (?,?,?,?,?,?)",
                             [(ex, coin, metric, t, v, now_ms) for t, v in rows])
            st["rows"] += len(rows)
            st["new"] += conn.total_changes - before
        except Unsupported as e:
            err, skip = f"yok: {e}"[:200], now_ms + SKIP_MISSING_MS
            st["unsupported"] += 1
        except Exception as e:  # noqa: BLE001 - tek coin/borsa hatasi toplamayi durdurmaz
            err = f"{type(e).__name__}: {e}"[:200]
            st["errors"] += 1
        if err is None:
            conn.execute("INSERT INTO trader_state VALUES (?,?,?,?,NULL,0,0) ON CONFLICT(exchange, symbol, metric) "
                         "DO UPDATE SET last_ok=excluded.last_ok, last_error=NULL, errors=0, skip_until=0",
                         (ex, coin, metric, now_ms))
        else:
            conn.execute("INSERT INTO trader_state VALUES (?,?,?,NULL,?,1,?) ON CONFLICT(exchange, symbol, metric) "
                         "DO UPDATE SET last_error=excluded.last_error, errors=errors+1, skip_until=excluded.skip_until",
                         (ex, coin, metric, err, skip))
        if i % 50 == 0:
            conn.commit()
            progress(f"{i}/{len(jobs)} istek · yeni {st['new']} · hata {st['errors']}")
    conn.commit()
    return st


def status(conn: sqlite3.Connection, now_ms: Optional[int] = None) -> List[Dict]:
    """Borsa x olcu: kac coin, ilk/son olcum, biriken gun, son basarili cekim yasi."""
    ensure(conn)
    now_ms = now_ms or int(time.time() * 1000)
    out = []
    for ex, metric in ENDPOINTS:
        r = conn.execute("SELECT COUNT(DISTINCT symbol), MIN(ts), MAX(ts), COUNT(*) FROM trader_ratios "
                         "WHERE exchange=? AND metric=?", (ex, metric)).fetchone()
        ok = conn.execute("SELECT MAX(last_ok), SUM(CASE WHEN last_error IS NOT NULL AND skip_until=0 THEN 1 ELSE 0 END), "
                          "SUM(CASE WHEN skip_until>0 THEN 1 ELSE 0 END) FROM trader_state "
                          "WHERE exchange=? AND metric=?", (ex, metric)).fetchone()
        out.append({"exchange": ex, "metric": metric, "coins": r[0], "first": r[1], "last": r[2], "rows": r[3],
                    "days": round((r[2] - r[1]) / 86_400_000, 1) if r[1] else 0.0,
                    "last_ok_age_h": round((now_ms - ok[0]) / 3_600_000, 1) if ok[0] else None,
                    "failing": ok[1] or 0, "unsupported": ok[2] or 0})
    return out


def status_text(rows: List[Dict], stale_h: float = 3.0) -> str:
    lines = ["Trader verisi toplayicisi (T2) · saatlik olcum · teste girmesi icin en az 6 ay birikmeli"]
    for r in rows:
        if not r["rows"]:
            lines.append(f"  {r['exchange']:<8}{r['metric']:<11} veri yok")
            continue
        age = r["last_ok_age_h"]
        warn = "" if age is not None and age <= stale_h else "  ⚠️ toplayici durmus olabilir (son basarili cekim "
        warn += "" if not warn else (f"{age} saat once)" if age is not None else "hic)")
        lines.append(f"  {r['exchange']:<8}{r['metric']:<11} {r['coins']} coin · {r['days']} gun birikti · "
                     f"{r['rows']} olcum · hatali {r['failing']}, borsada yok {r['unsupported']}{warn}")
    return "\n".join(lines)

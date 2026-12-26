"""Akilli tarayici servisi: arka plan is parcaciginda periyodik piyasa taramasi.

Akis (mobil donanim icin istek tasarrufu):
  1) TEK istek: borsadaki tum USDT vadeli ciftlerin 24s ozeti (fetch_tickers) ve
     TEK istek: tum funding oranlari. Hacmi SCAN_MIN_VOLUME_USD altindakiler elenir,
     en hacimli SCAN_MAX_PAIRS cift + izleme listesi (her zaman) taranir.
  2) Cift basina mumlar (onbellekli: her taramada ~1 kucuk istek) -> dedektorler.
  3) Bulgu cikan en guclu SCAN_OI_TOP cift icin 24s acik pozisyon gecmisi.

Botun emir/analiz istemcisinden bagimsiz, kendi anahtarsiz ccxt istemcisini kullanir
(is parcaciklari arasinda istemci paylasilmaz). Sonuclar ``latest`` sozlugune YENI
nesne atanarak yayinlanir; Telegram uyarilari kuyruga konur (ana dongu gonderir).
"""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from bot.exchanges import asof, closed_candles, funding_8h, resolve_perp
from bot.venues import quote_volume

from . import scorecard
from .detectors import BEAR, BULL, Params, detect_all, funding_hit, oi_hit

log = logging.getLogger("bot.scanner")


class Scanner:
    def __init__(self, cfg, md_factory: Optional[Callable[[], Any]] = None, now: Callable[[], float] = time.time,
                 db_path: Optional[Path] = None):
        self.cfg = cfg
        self.db_path = db_path  # bulgu karnesi (None: kapali)
        self._conn: Optional[sqlite3.Connection] = None
        self._md_factory = md_factory
        self._md = None
        self.now = now
        self.params = Params(st_len=cfg.st_len, st_mult=cfg.st_mult)
        self.latest: Dict[str, Any] = {"ok": False, "ts": None, "results": [], "error": "henüz tarama yapılmadı"}
        self.alerts: "queue.Queue[str]" = queue.Queue()
        self._alerted: Dict[str, float] = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.running_scan = False

    # ------------------------------------------------------------------ yardimci
    @property
    def md(self):
        if self._md is None:
            if self._md_factory is not None:
                self._md = self._md_factory()
            else:
                from bot.exchanges import MarketData
                self._md = MarketData([self.cfg.exec_exchange])
        return self._md

    def _tf_ms(self, ex) -> int:
        return int(ex.parse_timeframe(self.cfg.scan_timeframe) * 1000)

    # ------------------------------------------------------------------ tarama
    def scan_once(self) -> Dict[str, Any]:
        cfg = self.cfg
        t0 = time.time()
        self.running_scan = True
        try:
            ex = self.md.swap[cfg.exec_exchange]
            self.md._ensure(ex)
            tick = ex.fetch_tickers()
            pairs = []
            for sym, t in tick.items():
                if not sym.endswith("/USDT:USDT"):
                    continue
                qv = quote_volume(t)
                pairs.append({"symbol": sym.split(":")[0], "qv": qv, "last": t.get("last"),
                              "change_24h": t.get("percentage")})
            total = len(pairs)
            liquid = [x for x in pairs if x["qv"] >= cfg.scan_min_volume_usd]
            liquid.sort(key=lambda x: x["qv"], reverse=True)
            chosen = {x["symbol"]: x for x in liquid[: cfg.scan_max_pairs]}
            by_sym = {x["symbol"]: x for x in pairs}
            for w in cfg.scan_watchlist:  # izleme listesi: hacim filtresinden bagimsiz
                found = resolve_perp(ex, w.split("/")[0])
                if found and found[0] in by_sym:
                    chosen.setdefault(found[0], by_sym[found[0]])
            funding: Dict[str, float] = {}
            try:
                for sym, f in ex.fetch_funding_rates().items():
                    r = funding_8h(ex, f, sym)[0]
                    if r is not None and sym.endswith("/USDT:USDT"):
                        funding[sym.split(":")[0]] = r
            except Exception as e:  # noqa: BLE001
                log.info("tarayici funding: %s", e)

            tf_ms = self._tf_ms(ex)
            results: List[Dict[str, Any]] = []
            failed = 0
            for sym, info in chosen.items():
                if self._stop.is_set():
                    break
                try:    # bir coinin hatasi (ag, bozuk veri, yeni listelenmis coin) taramayi dusurmez
                    raw = self.md.ohlcv(cfg.exec_exchange, sym, cfg.scan_timeframe, limit=160)
                    candles = closed_candles(raw, tf_ms, asof(self.md, cfg.exec_exchange, sym, cfg.scan_timeframe))
                    hits = detect_all(candles, self.params)
                    fh = funding_hit(funding.get(sym), self.params)
                    if fh:
                        hits.append(fh)
                    if hits and candles:
                        results.append(self._row(sym, info, candles, hits, funding.get(sym)))
                except Exception as e:  # noqa: BLE001
                    failed += 1
                    log.info("tarayici %s: %s: %s", sym, type(e).__name__, e)

            # Acik pozisyon degisimi: yalnizca en guclu bulgular icin (istek tasarrufu)
            results.sort(key=lambda r: r["score"], reverse=True)
            for r in results[: cfg.scan_oi_top]:
                oi_pct = self._oi_change(ex, r["symbol"])
                h = oi_hit(oi_pct, r["change_24h"], self.params)
                r["oi_change_24h"] = oi_pct
                if h:
                    r["hits"].append(h.to_dict())
                    self._rescore(r)
            results.sort(key=lambda r: r["score"], reverse=True)

            snap = {
                "ok": True, "ts": int(self.now() * 1000), "duration_s": round(time.time() - t0, 1),
                "timeframe": cfg.scan_timeframe, "total_pairs": total, "liquid_pairs": len(liquid),
                "scanned": len(chosen) - failed, "failed": failed, "min_volume": cfg.scan_min_volume_usd,
                "results": results, "error": None, "source": f"{cfg.exec_exchange} vadeli",
            }
            self.latest = snap
            self._queue_alerts(results)
            self._scorecard(results, {p["symbol"]: p["last"] for p in pairs if p.get("last")}, snap["ts"])
            return snap
        except Exception as e:  # noqa: BLE001
            log.warning("tarama basarisiz: %s", e)
            self.latest = {**self.latest, "ok": bool(self.latest.get("results")),
                           "error": f"{type(e).__name__}: {str(e)[:150]}", "failed_at": int(self.now() * 1000)}
            return self.latest
        finally:
            self.running_scan = False

    def _scorecard(self, results: List[Dict[str, Any]], prices: Dict[str, float], ts: int) -> None:
        """Bulgu karnesi: once vadesi gelenleri olc, sonra yeni bulgulari kaydet. Hata taramayi bozmaz."""
        if self.db_path is None:
            return
        try:
            if self._conn is None:
                # Bu is parcacigina ait ayri baglanti (sqlite baglantilari paylasilmaz)
                self._conn = sqlite3.connect(str(self.db_path), timeout=30, check_same_thread=False)
                self._conn.execute("PRAGMA journal_mode=WAL")
                scorecard.ensure(self._conn)
            scorecard.evaluate(self._conn, prices, ts)
            scorecard.record(self._conn, results, ts, self.cfg.scan_timeframe, prices)
        except Exception as e:  # noqa: BLE001
            log.warning("bulgu karnesi: %s", e)
            if self._conn is not None:
                self._conn.rollback()     # yarim yazma acik kalirsa veritabani botun kendisine kilitli kalirdi

    def _row(self, sym: str, info: Dict[str, Any], candles, hits, fund: Optional[float]) -> Dict[str, Any]:
        r = {
            "symbol": sym, "price": candles[-1][4], "bar_ts": int(candles[-1][0]),
            "change_24h": info.get("change_24h"), "quote_volume": info.get("qv"), "funding_8h": fund,
            "hits": [h.to_dict() for h in hits], "oi_change_24h": None,
        }
        self._rescore(r)
        return r

    @staticmethod
    def _rescore(r: Dict[str, Any]) -> None:
        bull = sum(h["score"] for h in r["hits"] if h["direction"] == BULL)
        bear = sum(h["score"] for h in r["hits"] if h["direction"] == BEAR)
        r["score"] = round(sum(h["score"] for h in r["hits"]), 2)
        r["bias"] = BULL if bull > bear * 1.2 else BEAR if bear > bull * 1.2 else "mixed"

    def _oi_change(self, ex, sym: str) -> Optional[float]:
        try:
            hist = ex.fetch_open_interest_history(f"{sym}:USDT", "1h", limit=25)
        except Exception as e:  # noqa: BLE001
            log.info("tarayici OI %s: %s", sym, e)
            return None

        def val(x):
            v = x.get("openInterestValue")
            return float(v) if v is not None else (float(x["openInterestAmount"]) if x.get("openInterestAmount") else None)

        pts = [v for v in (val(x) for x in hist) if v]
        if len(pts) < 2 or pts[0] <= 0:
            return None
        return (pts[-1] - pts[0]) / pts[0] * 100

    def _queue_alerts(self, results: List[Dict[str, Any]]) -> None:
        if not self.cfg.scan_alerts:
            return
        strong = []
        for r in results:
            if r["score"] < self.cfg.scan_alert_min_score:
                continue
            key = f"{r['symbol']}:{r['bar_ts']}:" + ",".join(sorted(h["type"] for h in r["hits"]))
            if key in self._alerted:
                continue
            self._alerted[key] = self.now()
            strong.append(r)
        cutoff = self.now() - 86_400  # eski anahtarlari unut
        self._alerted = {k: v for k, v in self._alerted.items() if v > cutoff}
        if strong:
            self.alerts.put(alert_text(strong[:5], self.cfg.scan_timeframe, len(strong)))

    # ------------------------------------------------------------------ is parcacigi
    def _loop(self) -> None:
        while not self._stop.is_set():
            self.scan_once()
            self._wake.wait(max(60, self.cfg.scan_interval_min * 60))
            self._wake.clear()

    def start(self) -> "Scanner":
        self.thread = threading.Thread(target=self._loop, name="scanner", daemon=True)
        self.thread.start()
        return self

    def trigger(self) -> None:
        """Hemen yeni tarama (or. /tara yenile)."""
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()


def alert_text(rows: List[Dict[str, Any]], tf: str, n_total: int) -> str:
    from bot.fmt import num
    from bot.telegram_api import esc

    lines = [f"🔍 <b>Tarayıcı</b> · {esc(tf)} · {n_total} güçlü bulgu"]
    for r in rows:
        arrow = "🟢" if r["bias"] == BULL else "🔴" if r["bias"] == BEAR else "⚪"
        labels = ", ".join(esc(h["label"]) for h in r["hits"][:4])
        lines.append(f"{arrow} <b>{esc(r['symbol'].split('/')[0])}</b> skor {num(r['score'], 1)} · {labels}")
    lines.append("<i>Tarayıcı bulguları işlem sinyali değildir; ayrıntı: /tara veya panel.</i>")
    return "\n".join(lines)

"""Akilli tarayici: dedektorler (sentetik ornuntuler), servis akisi, uyarilar, panel ve Telegram."""

import random
import time
import unittest

from scanner.detectors import (BEAR, BULL, Params, Series, accumulation, breakout, detect_all, funding_hit,
                               momentum, oi_hit, reversal, rsi_extreme, sweep, vol_expansion, volume_spike)
from scanner.service import Scanner, alert_text
from tests.helpers import make_st_candles, settings

H1 = 3_600_000
P = Params()


def flat(n=160, price=100.0, seed=1, vol=1000.0, noise=0.002, start=0):
    """Dalgali ama yonsuz seri (dedektorleri tetiklememeli)."""
    rnd = random.Random(seed)
    out, p = [], price
    for i in range(n):
        o = p
        p = p * (1 + rnd.gauss(0, noise))
        hi, lo = max(o, p) * (1 + abs(rnd.gauss(0, noise / 2))), min(o, p) * (1 - abs(rnd.gauss(0, noise / 2)))
        out.append([start + i * H1, o, hi, lo, p, vol * (1 + rnd.random() * 0.2)])
    return out


def add(c, o, h, l, cl, v):
    c.append([c[-1][0] + H1, o, h, l, cl, v])
    return c


class TestDetectors(unittest.TestCase):
    def test_quiet_series_mostly_silent(self):
        hits = detect_all(flat(), P)
        types = {h.type for h in hits}
        for t in ("volume_spike", "breakout", "momentum", "sweep"):
            self.assertNotIn(t, types)

    def test_volume_spike(self):
        c = flat()
        last = c[-1][4]
        add(c, last, last * 1.004, last * 0.999, last * 1.003, 6000)
        h = volume_spike(Series(c, P), P)
        self.assertIsNotNone(h)
        self.assertEqual(h.direction, BULL)
        self.assertGreaterEqual(h.evidence["hacim_kati"], 5)

    def test_breakout_up_needs_volume(self):
        c = flat()
        hi = max(x[2] for x in c[-48:])
        add(c, hi * 0.999, hi * 1.02, hi * 0.998, hi * 1.015, 900)  # hacimsiz
        self.assertIsNone(breakout(Series(c, P), P))
        c[-1][5] = 3000
        h = breakout(Series(c, P), P)
        self.assertEqual((h.type, h.direction), ("breakout", BULL))
        self.assertAlmostEqual(h.evidence["seviye"], round(hi, 8))

    def test_breakdown(self):
        c = flat()
        lo = min(x[3] for x in c[-48:])
        add(c, lo * 1.001, lo * 1.002, lo * 0.97, lo * 0.98, 4000)
        self.assertEqual(breakout(Series(c, P), P).direction, BEAR)

    def test_sweep_of_highs(self):
        c = flat()
        hi = max(x[2] for x in c[-48:])
        o = c[-1][4]
        add(c, o, hi * 1.01, o * 0.999, o * 1.0005, 1500)  # uzun ust fitil, kapanis iceride
        h = sweep(Series(c, P), P)
        self.assertEqual((h.type, h.direction), ("sweep", BEAR))
        self.assertGreaterEqual(h.evidence["fitil_orani"], 0.5)

    def test_sweep_of_lows(self):
        c = flat()
        lo = min(x[3] for x in c[-48:])
        o = c[-1][4]
        add(c, o, o * 1.001, lo * 0.99, o * 0.9995, 1500)
        self.assertEqual(sweep(Series(c, P), P).direction, BULL)

    def test_rsi_extremes(self):
        c = flat()
        p = c[-1][4]
        for _ in range(14):
            p *= 0.985
            add(c, p / 0.985, p / 0.985, p, p, 1000)
        h = rsi_extreme(Series(c, P), P)
        self.assertEqual((h.type, h.direction), ("oversold", BULL))

    def test_momentum(self):
        c = flat()
        p = c[-1][4]
        for _ in range(8):
            o = p
            p *= 1.012
            add(c, o, p * 1.001, o * 0.999, p, 1500)
        h = momentum(Series(c, P), P)
        self.assertIsNotNone(h)
        self.assertEqual(h.direction, BULL)
        self.assertGreaterEqual(h.evidence["hareket_atr"], 3)

    def test_reversal_matches_supertrend(self):
        c = make_st_candles(+1)
        h = reversal(Series(c, P), P)
        self.assertEqual((h.type, h.direction), ("reversal", BULL))

    def test_squeeze_release(self):
        c = flat(noise=0.004)
        p = c[-1][4]
        rnd = random.Random(3)
        for _ in range(35):  # uzun sikisma (BB 20 mumluk pencere tamamen dar olmali)
            add(c, p, p * 1.0003, p * 0.9997, p * (1 + rnd.uniform(-1e-4, 1e-4)), 800)
        for k in range(2):  # sert genisleme
            o = c[-1][4]
            add(c, o, o * 1.03, o * 0.999, o * 1.028, 3000)
        h = vol_expansion(Series(c, P), P)
        self.assertIsNotNone(h)
        self.assertEqual(h.direction, BULL)

    def test_accumulation(self):
        c = flat(noise=0.006)
        p = c[-1][4]
        rnd = random.Random(5)
        for k in range(45):  # uzun dar aralik; yukselis mumlarinda yuksek, dususlerde dusuk hacim
            up = k % 2 == 0
            o = p
            p = o * (1.0004 if up else 0.9996)
            add(c, o, max(o, p) * 1.0002, min(o, p) * 0.9998, p, (2000 if up else 500) * (1 + rnd.random() * 0.1))
        h = accumulation(Series(c, P), P)
        self.assertIsNotNone(h)
        self.assertGreaterEqual(h.evidence["obv_net_orani"], 0.15)

    def test_funding_and_oi(self):
        self.assertIsNone(funding_hit(0.0001, P))
        self.assertEqual(funding_hit(0.001, P).direction, BEAR)  # long kalabalik
        self.assertEqual(funding_hit(-0.001, P).direction, BULL)
        self.assertIsNone(oi_hit(5.0, 1.0, P))
        h = oi_hit(35.0, 4.0, P)
        self.assertEqual(h.direction, BULL)
        self.assertIn("ayni yonde", h.evidence["yorum"])

    def test_short_series_returns_nothing(self):
        self.assertEqual(detect_all(flat(50), P), [])


class FakeScanEx:
    def __init__(self):
        now = int(time.time() * 1000)
        # 160 kapanmis mum + (kirilim) + 1 CANLI mum: canli mum su anki saatte baslar, kapanmamistir
        self.start = (now // H1 - 161) * H1
        base = flat(n=161, start=self.start)
        brk = flat(n=160, start=self.start, seed=2)
        hi = max(x[2] for x in brk[-48:])
        add(brk, hi * 0.999, hi * 1.03, hi * 0.998, hi * 1.025, 9000)
        self.series = {"BTC/USDT": list(base), "ETH/USDT": list(brk), "LOW/USDT": [list(x) for x in brk],
                       "BAD/USDT": list(base)}
        # canli (kapanmamis) son mum: atilmali
        for s in self.series.values():
            s.append([s[-1][0] + H1, 1, 1, 1, 1, 1])
        self.markets = {f"{k}:USDT": {"linear": True} for k in self.series}
        self.oi_calls = 0
        self.options, self.id = {}, "fake"

    def parse_timeframe(self, tf):
        return 3600

    def milliseconds(self):
        return int(time.time() * 1000)

    def fetch_tickers(self):
        return {"BTC/USDT:USDT": {"last": 100, "percentage": 1.0, "quoteVolume": 9e9},
                "ETH/USDT:USDT": {"last": 100, "percentage": 6.0, "quoteVolume": 5e8},
                "LOW/USDT:USDT": {"last": 1, "percentage": 50.0, "quoteVolume": 1e5},  # filtrelenir
                "BAD/USDT:USDT": {"last": 1, "percentage": 0.0, "quoteVolume": 4e8},
                "XYZ/BUSD:BUSD": {"last": 1, "percentage": 9.0, "quoteVolume": 9e9}}

    def fetch_funding_rates(self):
        return {"BTC/USDT:USDT": {"fundingRate": 0.002, "interval": "8h"}}

    def fetch_ohlcv(self, sym, tf, since=None, limit=None):
        key = sym.split(":")[0]
        if key == "BAD/USDT":
            raise RuntimeError("borsa hatasi")
        return [c for c in self.series[key] if since is None or c[0] >= since][: limit or 300]

    def fetch_open_interest_history(self, sym, tf, limit=None):
        self.oi_calls += 1
        return [{"openInterestValue": 1e9}, {"openInterestValue": 1.4e9}]


class FakeMD:
    def __init__(self, ex):
        from bot.exchanges import MarketData
        self.swap = {"binance": ex}
        self._candles = {}
        self.ohlcv = MarketData.ohlcv.__get__(self)

    def _ensure(self, ex):
        pass


def scanner(**kw):
    cfg = settings(**kw)
    ex = FakeScanEx()
    return Scanner(cfg, md_factory=lambda: FakeMD(ex)), ex, cfg


class TestScannerService(unittest.TestCase):
    def test_scan_flow(self):
        sc, ex, cfg = scanner(scan_min_volume_usd=1e7)
        snap = sc.scan_once()
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["total_pairs"], 4)  # BUSD cifti haric
        self.assertEqual(snap["liquid_pairs"], 3)  # LOW elendi
        self.assertEqual(snap["failed"], 1)  # BAD hata verdi, tarama devam etti
        syms = [r["symbol"] for r in snap["results"]]
        self.assertIn("ETH/USDT", syms)
        self.assertNotIn("LOW/USDT", syms)
        eth = next(r for r in snap["results"] if r["symbol"] == "ETH/USDT")
        self.assertIn("breakout", [h["type"] for h in eth["hits"]])
        self.assertEqual(eth["bar_ts"], ex.series["ETH/USDT"][-2][0])  # canli mum atildi
        btc = next(r for r in snap["results"] if r["symbol"] == "BTC/USDT")
        self.assertIn("funding", [h["type"] for h in btc["hits"]])
        self.assertAlmostEqual(eth["oi_change_24h"], 40.0)
        self.assertIn("oi_change", [h["type"] for h in eth["hits"]])
        self.assertEqual(snap["results"], sorted(snap["results"], key=lambda r: -r["score"]))

    def test_watchlist_bypasses_volume_filter(self):
        sc, ex, cfg = scanner(scan_min_volume_usd=1e7, scan_watchlist=["LOW"])
        syms = [r["symbol"] for r in sc.scan_once()["results"]]
        self.assertIn("LOW/USDT", syms)

    def test_alerts_deduplicated(self):
        sc, ex, cfg = scanner(scan_min_volume_usd=1e7, scan_alert_min_score=1.0)
        sc.scan_once()
        self.assertEqual(sc.alerts.qsize(), 1)
        msg = sc.alerts.get_nowait()
        self.assertIn("ETH", msg)
        self.assertIn("islem sinyali degildir", msg)
        sc.scan_once()  # ayni mum, ayni bulgular -> yeni uyari yok
        self.assertEqual(sc.alerts.qsize(), 0)

    def test_failure_keeps_previous_results(self):
        sc, ex, cfg = scanner(scan_min_volume_usd=1e7)
        sc.scan_once()
        ex.fetch_tickers = lambda: (_ for _ in ()).throw(RuntimeError("ag yok"))
        snap = sc.scan_once()
        self.assertTrue(snap["results"])  # onceki sonuc korunur
        self.assertIn("ag yok", snap["error"])

    def test_thread_start_stop(self):
        sc, ex, cfg = scanner(scan_min_volume_usd=1e7)
        sc.start()
        for _ in range(50):
            if sc.latest.get("ts"):
                break
            time.sleep(0.1)
        self.assertTrue(sc.latest["ok"])
        sc.stop()
        sc.thread.join(timeout=5)
        self.assertFalse(sc.thread.is_alive())

    def test_alert_text_escapes(self):
        txt = alert_text([{"symbol": "<b>X</b>/USDT", "bias": BULL, "score": 3.0,
                           "hits": [{"label": "Kirilim", "type": "breakout"}]}], "1h", 1)
        self.assertNotIn("<b>X</b>", txt)


class TestEngineAndPanel(unittest.TestCase):
    def test_engine_drain_and_command(self):
        from bot.engine import Engine
        from tests.helpers import FakeTelegram
        sc, ex, cfg = scanner(scan_min_volume_usd=1e7, scan_alert_min_score=1.0)
        sc.scan_once()
        tg = FakeTelegram()
        from bot.storage import Storage
        st = Storage(cfg.data_dir / "s.sqlite3")
        self.addCleanup(st.close)
        eng = Engine(cfg, tg=tg, md=object(), storage=st, broker=type("B", (), {"mode": "paper"})())
        eng.scanner = sc
        eng.drain_scanner_alerts()
        self.assertIn("Tarayici", tg.sent[-1]["text"])
        self.assertTrue(tg.sent[-1]["silent"])
        eng.cmd_tara([])
        self.assertIn("cift tarandi", tg.sent[-1]["text"])

    def test_dashboard_endpoint(self):
        from dashboard.api import DashboardAPI
        sc, ex, cfg = scanner(scan_min_volume_usd=1e7)
        sc.scan_once()
        eng = type("E", (), {"scanner": sc, "live": {}, "broker": type("B", (), {"mode": "paper"})()})()
        d = DashboardAPI(cfg, eng).scanner()
        self.assertEqual(d["kind"], "computed")
        self.assertTrue(d["data"]["enabled"])
        self.assertFalse(d["data"]["stale"])
        self.assertEqual(d["data"]["config"]["timeframe"], cfg.scan_timeframe)
        self.assertTrue(d["data"]["results"])


if __name__ == "__main__":
    unittest.main()

"""Ana sayfa 'Takip: giris seviyeleri' (kullanici 23.12.2026): botun son taramasindaki bir sonraki
Supertrend tetik seviyeleri. Yalniz okur; veri yoksa bos (uydurulmaz)."""
import unittest
from types import SimpleNamespace

from dashboard.api import DashboardAPI
from tests.helpers import settings

TF = 2 * 3600 * 1000


def an(sym, close, trig, sl, side="long", waiting=(), signal=None, atr=1.0):
    return {"symbol": sym, "bar_ts": 10 * TF, "close": close, "atr": atr, "ema200": 90.0, "signal": signal,
            "plan": {"side": side, "trigger": trig, "sl": sl, "distance_pct": (trig - close) / close * 100,
                     "current_trend": "short" if side == "long" else "long", "waiting_for": list(waiting)}}


def api_with(analyses, **kw):
    cfg = settings(strategy="supertrend", **kw)
    for k, v in kw.items():
        setattr(cfg, k, v)
    eng = SimpleNamespace(live={"analyses": {a["symbol"]: a for a in analyses}, "last_cycle_ms": 123})
    return DashboardAPI(cfg, engine=eng)


class TestWatch(unittest.TestCase):
    def test_ready_rows_sorted_by_distance(self):
        rows = [an("A/USDT", 100, 103, 99), an("B/USDT", 100, 101, 99.5),
                an("C/USDT", 100, 100.5, 99, waiting=["Fiyat EMA200'ün ustune geçmeli"]),     # EMA200 bekliyor
                an("D/USDT", 100, 100.2, 80),                                                # stop %20 > 6
                an("E/USDT", 100, 99, 101, signal={"side": "long"}),                         # zaten sinyal
                an("F/USDT", 100, 98, 101, side="short")]
        r = api_with(rows).watch()
        self.assertEqual(r["kind"], "computed")
        d = r["data"]
        self.assertEqual([x["symbol"] for x in d["rows"]], ["B/USDT", "F/USDT", "A/USDT"])
        self.assertEqual(d["ready"], 3)
        self.assertEqual(d["total"], 5)                       # sinyalli coin plan degil
        b = d["rows"][0]
        self.assertEqual(b["side"], "long")
        self.assertAlmostEqual(b["trigger"], 101)
        self.assertAlmostEqual(b["sl_pct"], 1.5 / 101 * 100)
        self.assertEqual(b["closes_at"], 12 * TF)             # calisan 2s mumun kapanisi
        self.assertEqual(d["cycle_ms"], 123)

    def test_min_stop_and_limit(self):
        rows = [an(f"X{i}/USDT", 100, 100 + i * 0.1 + 0.1, 100 + i * 0.1, atr=0.01) for i in range(20)]
        d = api_with(rows).watch()["data"]
        self.assertEqual(len(d["rows"]), DashboardAPI.WATCH_N)
        self.assertAlmostEqual(d["rows"][0]["sl_pct"], 0.4)  # MIN_SL_PCT tabani (strateji ile ayni)

    def test_fixed_scheme_ignores_wide_stop(self):
        d = api_with([an("D/USDT", 100, 100.2, 80)], risk_mode="fixed").watch()["data"]
        self.assertEqual(len(d["rows"]), 1)

    def test_no_engine_is_empty(self):
        d = DashboardAPI(settings()).watch()["data"]
        self.assertEqual(d["rows"], [])
        self.assertIsNone(d["cycle_ms"])


if __name__ == "__main__":
    unittest.main()

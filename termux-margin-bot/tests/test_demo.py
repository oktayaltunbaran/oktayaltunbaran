"""Demo hesap: elle sanal islem ac/kapat, anlik K/Z, stop/hedef/likidasyon, bakiye ekleme, canli modda kapali."""

import unittest

from bot.demo import START_BALANCE, DemoAccount, DemoError
from tests.helpers import settings

M = 60_000
T0 = 1_700_000_040_000  # dakika ortasi


class Clock:
    def __init__(self):
        self.t = T0 / 1000

    def __call__(self):
        return self.t


class Feed:
    def __init__(self, px):
        self.px = dict(px)
        self.candles = {}

    def price(self, sym):
        return self.px[sym]

    def c1m(self, sym, n):
        return self.candles.get(sym, [])[-n:]


def account(px=None, **kw):
    cfg = settings(fee_rate=0.0006, slippage_pct=0.05, **kw)
    feed = Feed(px or {"BTC/USDT": 100.0, "ETH/USDT": 10.0})
    clock = Clock()
    notes = []
    acc = DemoAccount(cfg, cfg.data_dir / "bot.sqlite3", price=feed.price, candles_1m=feed.c1m,
                      resolve=lambda s: (s.split("/")[0] + "/USDT") if s.split("/")[0] in ("BTC", "ETH") else None,
                      notify=notes.append, now=clock)
    return acc, feed, clock, notes


class TestDemo(unittest.TestCase):
    def test_start_balance_and_open_close_math(self):
        acc, feed, clock, _ = account()
        self.assertEqual(acc.cash, START_BALANCE)
        r = acc.open("BTC", "long", 300, 5)
        self.assertTrue(r["ok"])
        p = acc.open_positions()[0]
        self.assertAlmostEqual(p["entry"], 100.05)               # +%0.05 kayma
        self.assertAlmostEqual(p["qty"], 1500 / 100.05)
        self.assertAlmostEqual(p["open_fee"], 1500 * 0.0006)     # 0.90
        self.assertAlmostEqual(acc.cash, 3000 - 0.9)
        self.assertAlmostEqual(acc.free(), 3000 - 0.9 - 300)
        self.assertAlmostEqual(p["liq"], 100.05 * (1 - 0.2 + 0.005))
        feed.px["BTC/USDT"] = 110.0
        snap = acc.snapshot()
        exit_px = 110 * (1 - 0.0005)
        gross = (exit_px - 100.05) * p["qty"]
        u = gross - exit_px * p["qty"] * 0.0006
        self.assertAlmostEqual(snap["unrealized"], u, 6)
        self.assertAlmostEqual(snap["positions"][0]["roi_pct"], u / 300 * 100, 6)
        self.assertAlmostEqual(snap["equity"], acc.cash + u, 6)
        res = acc.close(p["id"])
        self.assertAlmostEqual(res["pnl"], u - 0.9, 6)            # net: iki komisyon + kayma
        self.assertAlmostEqual(acc.cash, 3000 + res["pnl"], 6)
        s = acc.snapshot()
        self.assertEqual(s["stats"]["trades"], 1)
        self.assertAlmostEqual(s["net_pnl"], res["pnl"], 6)
        self.assertEqual(s["positions"], [])

    def test_short_profit_when_price_falls(self):
        acc, feed, *_ = account()
        acc.open("ETH", "short", 100, 10)
        feed.px["ETH/USDT"] = 9.0
        self.assertGreater(acc.close(acc.open_positions()[0]["id"])["pnl"], 0)

    def test_validation(self):
        acc, feed, *_ = account()
        with self.assertRaises(DemoError):
            acc.open("XYZ", "long", 10, 5)          # borsada yok
        with self.assertRaises(DemoError):
            acc.open("BTC", "long", 10, 50)         # kaldirac > 20
        with self.assertRaises(DemoError):
            acc.open("BTC", "long", 0.5, 5)         # marjin < 1
        with self.assertRaises(DemoError):
            acc.open("BTC", "long", 3000, 5)        # marjin + komisyon > bakiye
        with self.assertRaises(DemoError):
            acc.open("BTC", "long", 100, 5, sl=101)  # long stop giris ustunde
        with self.assertRaises(DemoError):
            acc.open("BTC", "long", 100, 5, sl=70)   # stop likidasyonun otesinde (~80.5)
        with self.assertRaises(DemoError):
            acc.open("BTC", "short", 100, 5, tp=105)  # short hedef giris ustunde
        with self.assertRaises(DemoError):
            acc.close(999)
        self.assertEqual(acc.cash, START_BALANCE)    # hicbiri bakiyeye dokunmadi

    def test_liquidation_by_wick_loses_only_margin(self):
        acc, feed, clock, notes = account()
        acc.open("BTC", "long", 300, 5)
        p = acc.open_positions()[0]
        start = (T0 // M + 1) * M
        feed.candles["BTC/USDT"] = [[start, 100, 101, 70, 99, 1]]  # fitil likidasyonun altina
        clock.t = (start + 30_000) / 1000
        events = acc.tick()
        self.assertEqual(len(events), 1)
        self.assertIn("LİKİDASYON", events[0])
        self.assertTrue(notes and "💥" in notes[0])
        s = acc.snapshot()
        self.assertEqual(s["stats"]["liquidations"], 1)
        self.assertAlmostEqual(s["history"][0]["pnl"], -300 - p["open_fee"], 6)
        self.assertAlmostEqual(acc.cash, 3000 - 300 - p["open_fee"], 6)

    def test_candle_before_open_ignored(self):
        acc, feed, clock, _ = account()
        acc.open("BTC", "long", 300, 5)
        feed.candles["BTC/USDT"] = [[(T0 // M) * M, 100, 101, 50, 100, 1]]  # acilis dakikasi: once olmus olabilir
        self.assertEqual(acc.tick(), [])
        self.assertEqual(len(acc.open_positions()), 1)

    def test_stop_and_target_pessimistic(self):
        acc, feed, clock, _ = account()
        acc.open("BTC", "long", 100, 5, sl=98, tp=104)
        start = (T0 // M + 1) * M
        feed.candles["BTC/USDT"] = [[start, 100, 105, 97, 100, 1]]  # ayni mumda ikisi de -> stop
        ev = acc.tick()
        self.assertIn("stop", ev[0])
        self.assertLess(acc.snapshot()["history"][0]["pnl"], 0)
        acc.open("BTC", "long", 100, 5, tp=104)
        feed.candles["BTC/USDT"] = [[start + 5 * M, 100, 105, 99, 104, 1]]
        clock.t = (start + 5 * M + 10_000) / 1000
        self.assertIn("hedef", acc.tick()[0])

    def test_deposit_after_liquidation(self):
        acc, *_ = account()
        r = acc.deposit(5000)
        self.assertTrue(r["ok"])
        self.assertEqual(acc.cash, 8000)
        self.assertEqual(acc.snapshot()["deposits"], 8000)
        for bad in (0, 2_000_000):
            with self.assertRaises(DemoError):
                acc.deposit(bad)

    def test_max_open_positions(self):
        acc, *_ = account()
        for _ in range(10):
            acc.open("BTC", "long", 10, 2)
        with self.assertRaises(DemoError):
            acc.open("BTC", "long", 10, 2)

    def test_disabled_in_live_mode(self):
        acc, *_ = account()
        acc.cfg.mode = "live"
        for fn in (lambda: acc.open("BTC", "long", 10, 2), lambda: acc.deposit(10)):
            with self.assertRaises(DemoError):
                fn()
        self.assertEqual(acc.tick(), [])

    def test_persistence(self):
        acc, feed, clock, _ = account()
        acc.open("BTC", "long", 300, 5)
        acc2 = DemoAccount(acc.cfg, acc.cfg.data_dir / "bot.sqlite3", price=feed.price)
        self.assertEqual(len(acc2.open_positions()), 1)
        self.assertAlmostEqual(acc2.cash, acc.cash)


class TestDemoPanel(unittest.TestCase):
    def test_api_actions_and_state(self):
        from dashboard.api import DashboardAPI
        cfg = settings()
        api = DashboardAPI(cfg, None)
        feed = Feed({"BTC/USDT": 100.0})
        api._demo = DemoAccount(cfg, api.db_path, price=feed.price, resolve=lambda s: "BTC/USDT" if s.startswith("BTC") else None)
        r = api.action("demo_open", {"symbol": "BTC", "side": "long", "margin": "300", "leverage": "5", "sl": "", "tp": ""})
        self.assertTrue(r["data"]["ok"], r)
        r = api.action("demo_open", {"symbol": "NOPE", "side": "long", "margin": "300", "leverage": "5", "sl": "", "tp": ""})
        self.assertFalse(r["data"]["ok"])
        st = api.demo_state()
        self.assertEqual(st["kind"], "simulated")
        pid = st["data"]["positions"][0]["id"]
        self.assertTrue(api.action("demo_close", {"pos_id": str(pid)})["data"]["ok"])
        self.assertTrue(api.action("demo_deposit", {"amount": "1000"})["data"]["ok"])
        cfg.mode = "live"
        self.assertFalse(api.demo_state()["data"]["enabled"])
        self.assertFalse(api.action("demo_deposit", {"amount": "1000"})["data"]["ok"])

    def test_server_rejects_bad_demo_args(self):
        from dashboard.server import ACTION_RULES
        r = ACTION_RULES["demo_open"]
        self.assertTrue(r["symbol"].match("1000PEPE/USDT"))
        for bad in ("btc", "BTC;DROP", "B" * 30):
            self.assertFalse(r["symbol"].match(bad))
        self.assertFalse(r["leverage"].match("25"))
        self.assertFalse(r["margin"].match("-5"))
        self.assertFalse(r["margin"].match("1e9"))
        self.assertTrue(r["sl"].match(""))
        self.assertFalse(ACTION_RULES["demo_deposit"]["amount"].match("99999999"))


if __name__ == "__main__":
    unittest.main()

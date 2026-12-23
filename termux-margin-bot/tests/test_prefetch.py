"""Paralel mum on-cekimi (kullanici onayi 23.12.2026; alim gecikmesi ortanca 11,5 dk olculdu).
Gercek MarketData sahte borsa istemcileriyle: kanal basina ayri istemci, paralellik siniri, onbellekten
istek atmadan okuma, artimli istekte kucuk limit (Binance agirligi), hata -> eski yol; motor: ayni kararlar."""
import concurrent.futures as cf
import threading
import time
import unittest

from bot.exchanges import MarketData
from tests.test_close import SYMS
from tests.test_supertrend import StHarness

TF = 2 * 3600 * 1000


class FakeEx:
    id = "binance"
    lock = threading.Lock()
    active = 0
    peak = 0

    def __init__(self, delay=0.05, fail=()):
        self.markets = None
        self.currencies = None
        self.options = {"defaultType": "swap"}
        self.calls = []
        self.delay, self.fail = delay, set(fail)
        self.now = (int(time.time() * 1000) // TF) * TF + 60_000   # yeni mumun 1. dakikasi

    def load_markets(self, reload=False):
        self.markets = {"X": 1}

    def set_markets(self, markets, currencies=None):
        self.markets = markets

    def parse_timeframe(self, tf):
        return 7200

    def milliseconds(self):
        return self.now

    def fetch_ohlcv(self, psym, tf, since=None, limit=None):
        with FakeEx.lock:
            FakeEx.active += 1
            FakeEx.peak = max(FakeEx.peak, FakeEx.active)
        try:
            self.calls.append((psym, since, limit))
            time.sleep(self.delay)
            if psym.split("/")[0] in self.fail:
                raise RuntimeError("ag")
            first = (self.now // TF) * TF - 1199 * TF
            rows = [[first + k * TF, 1, 2, 0.5, 1.5, 10] for k in range(1200)]
            return [r for r in rows if r[0] >= since][:limit]
        finally:
            with FakeEx.lock:
                FakeEx.active -= 1


def make_md(fail=()):
    md = MarketData(("binance",))
    main = FakeEx()
    md.swap = {"binance": main}
    made = []

    def factory(name, kind):
        c = FakeEx(fail=fail)
        made.append(c)
        return c
    md._client_factory = factory
    return md, main, made


class TestMarketDataPrefetch(unittest.TestCase):
    def setUp(self):
        FakeEx.active = FakeEx.peak = 0

    def test_parallel_own_clients_then_cache_without_requests(self):
        md, main, made = make_md()
        syms = [f"C{i}/USDT" for i in range(16)]
        t0 = time.time()
        futs = md.prefetch([("binance", s, "2h", 1000) for s in syms], workers=4)
        cf.wait(list(futs.values()), timeout=10)
        self.assertLess(time.time() - t0, 16 * 0.05 * 0.6)          # sirali olsa 0,8 sn
        self.assertEqual(FakeEx.peak, 4)                              # en fazla 4 kanal
        self.assertTrue(1 <= len(made) <= 4)                          # kanal basina bir istemci
        self.assertEqual(main.calls, [])                              # botun istemcisi kullanilmadi
        self.assertTrue(all(c.markets == {"X": 1} for c in made))    # piyasa listesi kopyalandi
        for s in syms:
            self.assertEqual(len(md.ohlcv("binance", s, "2h", 1000)), 1000)
        self.assertEqual(main.calls, [])                              # onbellekten, istek yok
        md.ohlcv("binance", syms[0], "2h", 1000)                      # on-cekim tek kullanimlik
        self.assertEqual(len(main.calls), 1)

    def test_incremental_request_uses_small_limit(self):
        md, main, _ = make_md()
        md.ohlcv("binance", "A/USDT", "2h", 1000)
        self.assertEqual(main.calls[0][2], 1000)
        main.now += TF                                                 # bir mum sonra
        md.ohlcv("binance", "A/USDT", "2h", 1000)
        self.assertLessEqual(main.calls[-1][2], 5)                    # Binance agirligi 1 (limit < 100)
        self.assertEqual(len(md._candles[("binance", "A/USDT", "2h")]), 1000)

    def test_failed_prefetch_falls_back_to_request(self):
        md, main, _ = make_md(fail={"BAD"})
        futs = md.prefetch([("binance", s, "2h", 1000) for s in ("OK/USDT", "BAD/USDT")], workers=2)
        cf.wait(list(futs.values()), timeout=10)
        self.assertIsNotNone(futs["BAD/USDT"].exception())
        self.assertEqual(len(md.ohlcv("binance", "BAD/USDT", "2h", 1000)), 1000)   # normal yol
        self.assertEqual(len(main.calls), 1)

    def test_cancel(self):
        md, _, _ = make_md()
        futs = md.prefetch([("binance", f"C{i}/USDT", "2h", 1000) for i in range(40)], workers=1)
        md.cancel_prefetch()
        time.sleep(0.2)
        self.assertGreater(sum(f.cancelled() for f in futs.values()), 30)


class PrefetchMD:
    """FakeMD sarmalayici: on-cekim gecikmeli Future'lar doner (motor bekleme yolunu sinar)."""

    def __init__(self, inner, delay=0.3):
        self.inner, self.delay, self.submitted = inner, delay, []
        self.ex = cf.ThreadPoolExecutor(2)

    def __getattr__(self, k):
        return getattr(self.inner, k)

    def prefetch(self, jobs):
        jobs = list(jobs)
        self.submitted = [j[1] for j in jobs]
        return {j[1]: self.ex.submit(time.sleep, self.delay) for j in jobs}

    def cancel_prefetch(self):
        pass


class TestEngineWithPrefetch(unittest.TestCase):
    def test_same_decisions_as_sequential(self):
        a = StHarness(symbols=SYMS)
        a.eng.run_cycle()
        b = StHarness(symbols=SYMS)
        b.eng.md = PrefetchMD(b.md, delay=0.05)
        b.eng.run_cycle()
        self.assertEqual(b.eng.md.submitted, list(SYMS))              # tur sirasiyla
        key = lambda h: sorted((t.symbol, t.side, round(t.entry_price, 8)) for t in h.st.open_trades())  # noqa: E731
        self.assertEqual(key(a), key(b))
        self.assertEqual(len(key(b)), 3)

    def test_urgent_commands_run_while_waiting_for_candles(self):
        h = StHarness(symbols=SYMS)
        h.eng.run_cycle()
        tid = h.st.open_trades()[0].id
        h.eng.md = PrefetchMD(h.md, delay=1.5)
        out = {}
        th = threading.Thread(target=lambda: out.update(h.eng.submit("close", {"trade_id": tid}, timeout=10)))
        orig = h.eng._wait_prefetch

        def wait_and_check(fut):
            if not th.is_alive() and not out:
                th.start()
            orig(fut)
        h.eng._wait_prefetch = wait_and_check
        t0 = time.time()
        h.eng.run_cycle()
        self.assertTrue(out.get("ok"), out)
        self.assertNotIn(tid, [t.id for t in h.st.open_trades()])
        self.assertLess(time.time() - t0, 6)


if __name__ == "__main__":
    unittest.main()

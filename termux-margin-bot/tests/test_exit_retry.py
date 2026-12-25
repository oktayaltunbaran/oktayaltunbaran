"""Supertrend cikisi hataya denk gelirse (kullanici 25.12.2026: "bu iki acigi da duzelt"): sonraki 2s mum beklenmez, izleme
yeniden dener. Kural AYNI kalir (ayni mum, ayni yon, ayni stop formulu); yalniz gecikme kalkar."""
import random
import time
from unittest import mock

import ccxt

from bot.engine import Engine
from bot.execution import LockedBroker
from tests.helpers import TF
from tests.test_empty_position import EXCHANGES, Live
from tests.test_late_entry import live_engine
from tests.test_own_position import HandExchange
from tests.test_supertrend import StHarness

KOPTU = ccxt.RequestTimeout("ag koptu")


class Retry(Live):
    """Saat gercek 2s mum sinirina oturtulur; `bar` hem saati hem mumlari ilerletir."""

    def setUp(self):
        super().setUp()
        now = time.time()
        self.ahead = now // 7200 * 7200 + 60 - now

    def paper(self, *syms, **kw):
        h = StHarness(symbols=syms or ("X/USDT",), **kw)
        h.eng.run_cycle()
        self.sent0 = len(h.tg.sent)
        return h

    def trade(self, h, sym="X/USDT"):
        return next(t for t in h.st.open_trades() if t.symbol == sym)

    def syms(self, h):
        return sorted(t.symbol[0] for t in h.st.open_trades())

    def bar(self, h, ex=None, **mult):
        """Bir 2s mum: mult[coin] = kapanis carpani (verilmeyen 1.0)."""
        self.ahead += 7200
        for sym, rows in h.c.items():
            o = rows[-1][4]
            p = o * mult.get(sym[0], 1.0)
            rows.append([rows[-1][0] + TF, o, max(o, p) * 1.002, min(o, p) * 0.998, p, 1.0])
            h.md.prices[sym] = p
            if ex is not None:
                ex.price = p

    def flip(self, h, *coins, ex=None):
        """Verilen coinlerde Supertrend islemin tersine doner."""
        self.bar(h, ex, **{c: 0.8 if self.trade(h, f"{c}/USDT").side == "long" else 1.25 for c in coins or ("X",)})

    def no_candles(self, h, *coins, wait=0.0, err=KOPTU):
        """Bu coinlerin mumu alinamaz (her deneme `wait` sn surer). Donus: denenen coinler (sirayla)."""
        real, tried = Engine.analyze_symbol, []

        def analyze(sym, *a, **k):
            tried.append(sym[0])
            if sym[0] in coins:
                self.ahead += wait
                raise err
            return real(h.eng, sym, *a, **k)
        return mock.patch.object(h.eng, "analyze_symbol", analyze), tried

    def reasons(self, h):
        return {t.symbol[0]: t.exit_reason for t in h.st.closed_trades()}


class TestExit(Retry):
    def test_paper_exit_is_retried_within_the_same_bar(self):
        h = self.paper()
        t = self.trade(h)
        self.flip(h)
        began = time.time()
        with mock.patch.object(h.broker, "last_price", side_effect=KOPTU):
            h.eng.run_cycle()
            self.monitor(h, 30)
        self.assertEqual(self.syms(h), ["X"])
        self.assertIn("X/USDT supertrend çıkışı, yeniden denenecek", [e["where"] for e in h.eng.live["errors"]])
        self.assertIn("ag koptu", self.news(h))
        self.monitor(h, 30)
        x, = h.st.closed_trades()
        self.assertEqual((x.id, x.exit_reason), (t.id, "ST-DONUS"))
        self.assertLess(x.closed_at / 1000 - began, 90)           # 2 saat degil
        self.assertEqual(self.news(h).count("Pozisyon kapandı"), 1)

    def test_live_exit_is_retried_and_stop_waits(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.opened(name)
                self.flip(h, ex=b.ex)
                b.ex.close_err = KOPTU
                h.eng.run_cycle()
                self.monitor(h, 30)
                self.assertUntouched(h, b, t)                    # stop bu sirada borsada durur
                b.ex.close_err = None
                self.monitor(h, 30)
                self.assertEqual(self.assertClosed(h, b, t, b.ex.price).exit_reason, "ST-DONUS")
                self.assertEqual(len(b.ex.closes()), 1)

    def test_missed_candles_do_not_skip_the_exit(self):
        """Turda o coinin mumu alinamadi: karar bir sonraki izlemede verilir."""
        h = self.paper("X/USDT", "Y/USDT")
        self.flip(h, "X", "Y")
        broken, _ = self.no_candles(h, "X")
        with broken:
            h.eng.run_cycle()
        self.assertEqual(self.syms(h), ["X"])                    # Y turda kapandi
        self.monitor(h, 30)
        self.assertEqual(self.reasons(h), {"X": "ST-DONUS", "Y": "ST-DONUS"})

    def test_coin_dropped_from_the_scan_list_is_still_managed(self):
        """Hacmi esigin altina inen coin taranmaz; acik isleminin cikisi ve stopu yine yonetilir."""
        h = self.paper("X/USDT", "Y/USDT")
        t = self.trade(h)
        h.eng.symbols = lambda: ["Y/USDT"]
        for _ in range(4):
            self.bar(h, X=1.02 if t.side == "long" else 0.98)
            h.eng.run_cycle()
            self.monitor(h, 30)
        self.assertGreater((self.trade(h).sl - t.sl) * t.direction, 0)
        self.flip(h, "X")
        h.eng.run_cycle()
        self.monitor(h, 30)
        self.assertEqual(self.reasons(h), {"X": "ST-DONUS"})

    def test_exchange_late_with_the_candle(self):
        """Borsa kapanan mumu gec yayinlarsa eski mumla 'bakildi' sayilmaz."""
        h = self.paper()
        self.flip(h)
        late = h.c["X/USDT"].pop()
        h.eng.run_cycle()
        self.monitor(h, 30)
        self.assertEqual(self.syms(h), ["X"])
        h.c["X/USDT"].append(late)
        self.monitor(h, 30)
        self.assertEqual(self.reasons(h), {"X": "ST-DONUS"})

    def test_crashed_tour_leaves_no_trade_behind(self):
        h = self.paper("X/USDT", "Y/USDT")
        self.flip(h, "X", "Y")
        with mock.patch.object(h.eng, "poll_quick", side_effect=RuntimeError("beklenmeyen")), self.assertRaises(RuntimeError):
            h.eng.run_cycle()
        self.assertEqual(self.syms(h), ["X", "Y"])
        self.monitor(h, 30)
        self.assertEqual(self.reasons(h), {"X": "ST-DONUS", "Y": "ST-DONUS"})

    def test_after_a_restart_the_first_tour_does_it(self):
        h = self.paper()
        self.flip(h)
        with mock.patch.object(h.broker, "last_price", side_effect=KOPTU):
            h.eng.run_cycle()
        e = Engine(h.cfg, tg=h.tg, md=h.md, storage=h.st, broker=h.broker)
        e.monitor()                                              # tur henuz baslamadi: once tur bakar
        self.assertEqual(self.syms(h), ["X"])
        e.run_cycle()
        self.assertEqual(self.reasons(h), {"X": "ST-DONUS"})


    def test_tour_skipped_while_the_vault_was_locked(self):
        """Canli: telefon yeniden acildi, mum kapanirken kasa kilitliydi. Parola girilince cikis 2 saat beklemez."""
        h, b, t = self.opened()
        h.eng.broker = LockedBroker(h.cfg)
        self.flip(h, ex=b.ex)
        h.eng.run_cycle()
        self.assertEqual(self.news(h), "")
        self.ahead += 1800
        h.eng.broker, h.eng.reconciled = b, False
        self.assertTrue(h.eng.reconcile())
        self.assertEqual(self.assertClosed(h, b, t, b.ex.price).exit_reason, "ST-DONUS")


class TestTrail(Retry):
    def test_failed_stop_move_is_retried(self):
        h = self.paper()
        t = self.trade(h)
        self.bar(h, X=1.02 if t.side == "long" else 0.98)
        self.bar(h, X=1.02 if t.side == "long" else 0.98)
        with mock.patch.object(h.broker, "move_stop", side_effect=KOPTU):
            h.eng.run_cycle()
        self.assertEqual(self.trade(h).sl, t.sl)
        self.monitor(h, 30)
        moved = self.trade(h)
        self.assertGreater((moved.sl - t.sl) * t.direction, 0)
        self.assertEqual([s[1:] for s in moved.meta["stops"]], [[t.sl, moved.sl]])
        n = len(h.tg.sent)
        self.monitor(h, 30)                                      # yapildi: bir daha denenmez
        self.assertEqual((self.trade(h).sl, len(h.tg.sent)), (moved.sl, n))

    def test_live_stop_is_moved_later_and_old_one_waits(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.opened(name)
                for _ in range(2):
                    self.bar(h, b.ex, X=1.02 if t.side == "long" else 0.98)
                with mock.patch.object(b, "_place_stop", side_effect=KOPTU):
                    h.eng.run_cycle()
                self.assertUntouched(h, b, t)
                self.assertEqual(self.rows(h)[0].sl, t.sl)
                self.monitor(h, 30)
                x, = self.rows(h)
                self.assertGreater((x.sl - t.sl) * t.direction, 0)
                order, = b.ex.open_orders.values()               # eski stop, yenisi konduktan sonra silindi
                self.assertAlmostEqual(order["stopLossPrice"], x.sl, delta=0.01)

    def test_lost_answers_do_not_pile_up_stops(self):
        """Yeni stop borsaya ulasti ama yanit kayboldu: denemeler borsada fazladan stop biriktirmez."""
        class Lossy(HandExchange):
            lose = 0

            def create_order(self, *a, **k):
                o = super().create_order(*a, **k)
                if self.lose > 0 and "stopLossPrice" in a[5]:
                    self.lose -= 1
                    raise KOPTU
                return o
        for name in EXCHANGES:
            for later in (False, True):                          # ayni mumda / bir sonraki mumda (stop fiyati degismis)
                with self.subTest(name=name, later=later):
                    h, b, an = live_engine(Lossy(name))
                    t = h.eng.execute(an)
                    up = 1.02 if t.side == "long" else 0.98
                    self.bar(h, b.ex, X=up)
                    self.bar(h, b.ex, X=up)
                    b.ex.lose = 1
                    h.eng.run_cycle()
                    self.assertEqual((len(b.ex.open_orders), self.rows(h)[0].sl), (2, t.sl))
                    self.assertIn(t.sl_order_id, b.ex.open_orders)
                    if later:
                        self.bar(h, b.ex, X=up)
                        h.eng.run_cycle()
                    for _ in range(3):
                        self.monitor(h, 30)
                    x, = self.rows(h)
                    self.assertEqual(set(b.ex.open_orders), {x.sl_order_id})
                    self.assertAlmostEqual(b.ex.open_orders[x.sl_order_id]["stopLossPrice"], x.sl, delta=0.01)
                    self.assertGreater((x.sl - t.sl) * t.direction, 0)
                    self.assertNotIn("lost_ids", x.meta)


class TestLimits(Retry):
    def test_tour_goes_first(self):
        """Yeni mumda once tur calisir; sirasi gelmemis coine izleme karismaz (islem sirasi degismez)."""
        h = self.paper("X/USDT", "Y/USDT")
        self.flip(h, "X", "Y")
        self.monitor(h, 30)
        self.assertEqual(self.syms(h), ["X", "Y"])
        real, seen = Engine.analyze_symbol, []

        def analyze(sym, *a, **k):
            if not seen:
                h.eng.monitor()                                  # ilk coin islenirken izleme calisir
            seen.append((sym[0], self.syms(h)))
            return real(h.eng, sym, *a, **k)
        with mock.patch.object(h.eng, "analyze_symbol", analyze):
            h.eng.run_cycle()
        self.assertEqual([s for s in seen if s[1] == ["X", "Y"]][0][0], "X")
        self.assertIn(("Y", ["Y"]), seen)                        # Y kendi sirasinda, X'ten sonra
        self.assertEqual(self.syms(h), [])

    def test_failed_coin_does_not_wait_for_the_end_of_the_tour(self):
        """Uzun tur: sirasi gecmis ama yonetilememis coin, tur surerken (siradaki coinden once) yeniden denenir."""
        h = self.paper("X/USDT", "Y/USDT")
        self.flip(h, "X")
        real, seen = Engine.analyze_symbol, []

        def analyze(sym, *a, **k):
            seen.append(sym[0])
            if len(seen) == 1:
                self.ahead += 40                                 # zaman asimi; izleme zamani geldi
                raise KOPTU
            return real(h.eng, sym, *a, **k)
        with mock.patch.object(h.eng, "analyze_symbol", analyze):
            h.eng.run_cycle()
        self.assertEqual((seen, self.reasons(h)), (["X", "X", "Y"], {"X": "ST-DONUS"}))

    def test_no_new_entry_in_the_bar_of_a_retried_exit(self):
        h = self.paper()
        self.flip(h)
        broken, _ = self.no_candles(h, "X")
        with broken:
            h.eng.run_cycle()
        self.monitor(h, 30)
        self.assertEqual(self.reasons(h), {"X": "ST-DONUS"})
        h.eng.run_cycle()                                        # ayni mumda ikinci tur (ag kesintisi sonrasi devam)
        self.assertEqual(self.syms(h), [])

    def test_outage_does_not_block_the_main_loop(self):
        """Ag yokken izleme her coinde zaman asimi beklemez: izleme basina tek deneme, sira hepsine gelir."""
        h = self.paper("X/USDT", "Y/USDT", "Z/USDT")
        self.assertEqual(self.syms(h), ["X", "Y", "Z"])
        self.flip(h, "X", "Y", "Z")
        broken, tried = self.no_candles(h, "X", "Y", "Z", wait=15)
        with broken:
            h.eng.run_cycle()
            tried.clear()
            for n in range(1, 7):
                self.monitor(h, 30)
                self.assertEqual(len(tried), n)
        self.assertEqual((sorted(tried[:3]), tried[3:]), (["X", "Y", "Z"], tried[:3]))
        self.monitor(h, 30)                                      # ag geldi: hepsi tek izlemede
        self.assertEqual(self.reasons(h), dict.fromkeys("XYZ", "ST-DONUS"))

    def test_outage_while_sending_orders(self):
        """Ayni kural emirlerde: kapatma ya da stop tasima gonderilemiyorsa izleme basina tek deneme."""
        for order in ("close_position", "move_stop"):
            with self.subTest(order=order):
                h = self.paper("X/USDT", "Y/USDT", "Z/USDT")
                up = {c: 1.02 if self.trade(h, f"{c}/USDT").side == "long" else 0.98 for c in "XYZ"}
                if order == "move_stop":
                    self.bar(h, **up)
                    self.bar(h, **up)
                else:
                    self.flip(h, "X", "Y", "Z")
                was = {t.symbol: t.sl for t in h.st.open_trades()}
                with mock.patch.object(h.broker, order, side_effect=KOPTU) as tries:
                    h.eng.run_cycle()
                    for n in range(4, 8):
                        self.monitor(h, 30)
                        self.assertEqual(tries.call_count, n)
                self.monitor(h, 30)
                self.assertEqual([t.symbol for t in h.st.open_trades() if t.sl == was[t.symbol]], [])

    def test_slow_retries_do_not_look_like_a_hang(self):
        """Her coinden once yasam isareti verilir: yavas agda uzun suren denemeler servis bekcisini yaniltmaz."""
        h = self.paper("X/USDT", "Y/USDT", "Z/USDT")
        self.flip(h, "X", "Y", "Z")
        broken, _ = self.no_candles(h, "X", "Y", "Z")
        with broken:
            h.eng.run_cycle()
        real, seen = h.eng.analyze_symbol, []
        with mock.patch.object(h.eng, "mark_alive", lambda: seen.append("canli")), \
                mock.patch.object(h.eng, "analyze_symbol", lambda s, **k: (seen.append(s[0]), real(s, **k))[1]):
            self.monitor(h, 30)
        self.assertEqual([(a, b) for a, b in zip(seen, seen[1:]) if b in "XYZ"], [("canli", c) for c in seen if c in "XYZ"])
        self.assertEqual(self.syms(h), [])

    def test_one_broken_coin_does_not_stop_the_others(self):
        h = self.paper("X/USDT", "Y/USDT", "Z/USDT")
        self.flip(h, "X", "Y", "Z")
        with mock.patch.object(h.broker, "last_price", side_effect=KOPTU):
            h.eng.run_cycle()
        broken, tried = self.no_candles(h, "X", wait=15, err=ccxt.BadSymbol("X listeden cikti"))
        with broken:
            for _ in range(3):
                self.monitor(h, 30)
        self.assertEqual(self.syms(h), ["X"])
        self.assertIn("X/USDT", self.news(h))

    def test_nothing_is_asked_when_all_is_done(self):
        """Yeni acilan islemde ya da her sey turda yapildiysa ek istek yok; sabit hedefli islem Supertrend'le hic yonetilmez."""
        h = self.paper("X/USDT", "Y/USDT")
        spy, tried = self.no_candles(h)
        with spy:
            self.monitor(h, 30)
            self.assertEqual(tried, [])
            self.bar(h)
            h.eng.run_cycle()
            tried.clear()
            for _ in range(5):
                self.monitor(h, 30)
            self.assertEqual(tried, [])
            t = self.trade(h)
            t.tp, t.meta["risk_mode"] = t.entry_price * (1.5 if t.side == "long" else 0.5), "fixed"
            h.st.update_trade(t)
            h.eng.symbols = lambda: ["Y/USDT"]
            self.flip(h, "X")
            h.eng.run_cycle()
            tried.clear()
            self.monitor(h, 30)
            self.assertEqual((tried, self.syms(h)), ([], ["X", "Y"]))


class TestSameResult(Retry):
    def play(self, seed, faulty):
        """Ayni fiyat yolu; faulty iken acik islemlerin turdaki kontrolu rastgele hata alir, 30 sn sonra izleme calisir."""
        rnd, bad = random.Random(seed), random.Random(seed + 1)
        coins = "ABCDE"
        h = StHarness(symbols=[f"{c}/USDT" for c in coins], max_open_positions=5)
        h.eng.run_cycle()
        for _ in range(40):
            self.bar(h, **{c: 1 + rnd.choice((-1, 1)) * rnd.uniform(0, 0.035) for c in coins})
            held = self.syms(h)
            cands, brk = [c for c in held if faulty and bad.random() < 0.5], mock.patch.object(h.broker, "last_price", side_effect=KOPTU)
            if faulty and bad.random() < 0.3 and len(held) == len(coins):
                with brk:                                        # cikis emri / fiyat hatasi (yer yok: yeni giris de olamaz)
                    h.eng.run_cycle()
            else:
                broken, _ = self.no_candles(h, *cands)
                with broken:
                    h.eng.run_cycle()
            self.monitor(h, 30)
        return [(t.symbol, t.side, t.opened_bar_ts, round(t.entry_price, 9), t.status, round(t.sl, 9), t.exit_reason,
                 round(t.exit_price or 0, 9), [s[1:] for s in t.meta.get("stops", [])])
                for t in sorted(h.st.closed_trades() + h.st.open_trades(), key=lambda t: t.id)]

    def test_errors_change_nothing_but_seconds(self):
        exits = 0
        for seed in range(6):
            start = self.ahead
            clean = self.play(seed, False)
            self.ahead = start
            with self.subTest(seed=seed):
                shift = [(r[0], r[1], *r[3:]) for r in clean]
                self.assertEqual([(r[0], r[1], *r[3:]) for r in self.play(seed, True)], shift)
            exits += sum(r[6] == "ST-DONUS" for r in clean)
        self.assertGreater(exits, 10)                            # deney gercekten cikis iceriyor

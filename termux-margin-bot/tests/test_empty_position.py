"""Bos pozisyon listesi (kullanici 25.12.2026: "ikinci acigi da duzelt"): borsa acik pozisyonu bir sure gostermezse bot
islemi kapanmis sanip stopunu silmemeli. Kapanis = listede yok + kapatma dolumlari pozisyonun tamamini karsiliyor."""
import json
import random
import time
import unittest
from unittest import mock

import ccxt

from bot.config import ExchangeKeys
from bot.exchanges import make_client
from bot.execution import _NOTHING_TO_REDUCE, ExecutionError
from tests.test_execution import broker, plan
from tests.test_late_entry import EXCHANGES, PSYM, LateExchange, live_engine

DAY = 86_400_000


class BlipExchange(LateExchange):
    """Gercege yakin sahte borsa. blips: siradaki kac pozisyon okumasi YANLISLIKLA bos doner (hidden: hepsi).
    fill_err: dolum listesi okunamaz. diff_ms: telefon saati borsadan bu kadar ileri."""

    def __init__(self, name, **kw):
        super().__init__(name, **kw)
        self.blips, self.fill_err, self.blip_on_close, self.close_err = 0, None, 0, None
        self.options = {"timeDifference": 0}

    def now(self):
        return int(time.time() * 1000) - self.options["timeDifference"]

    def _fill(self, side, amount, price=None, ts=None, kind="Trade"):
        super()._fill(side, amount)
        self.fills[-1].update(timestamp=self.now() if ts is None else ts, price=price or self.price, kind=kind)

    def _moved(self):
        """Borsanin pozisyona yazdigi zaman: Binance'te tek alan; Bybit ve OKX'te `timestamp` cok eski olabilir."""
        self.positions[PSYM]["timestamp" if self.name == "binance" else "lastUpdateTimestamp"] = self.now()
        if self.name != "binance":
            self.positions[PSYM]["timestamp"] = self.now() - 40 * DAY

    def create_order(self, sym, typ, side, amount, price=None, params={}):
        close = params.get("reduceOnly") and "stopLossPrice" not in params and "takeProfitPrice" not in params
        if close and self.close_err is not None:
            raise self.close_err
        o = super().create_order(sym, typ, side, amount, price, params)
        if close:
            self.blips = max(self.blips, self.blip_on_close)
        elif not params.get("reduceOnly"):
            self._moved()
        return o

    def fetch_positions(self, syms=None):
        if self.blips > 0:
            self.blips -= 1
            return []
        return super().fetch_positions(syms)

    def fetch_my_trades(self, sym, since=None, limit=None, params={}):
        """Binance/Bybit tek istekte en cok 7 gun verir; Bybit likidasyonu yalniz ayrica sorulunca gosterir. Sayfa sinirli:
        Binance araligin en ESKI 1000, digerleri en YENI 100 dolumunu verir."""
        if self.fill_err is not None:
            raise self.fill_err
        hi = params.get("until", float("inf"))
        if self.name != "okx":
            assert hi == float("inf") or hi - since < 7 * DAY, "borsa 7 gunden uzun araligi reddeder"
            hi = min(hi, since + 7 * DAY)
        kind = params.get("execType", "Trade")
        rows = [dict(f) for f in self.fills if since <= f["timestamp"] <= hi and (f["kind"] == kind or self.name != "bybit")]
        return rows[:limit] if self.name == "binance" else rows[-100:]

    # borsada olanlar
    def reduce(self, share=1.0, price=None, **kw):
        """Pozisyonun `share` kadari kapanir (stop, likidasyon ya da kullanici eliyle)."""
        p = self.positions[PSYM]
        self._fill("sell" if p["side"] == "long" else "buy", p["contracts"] * share, price, **kw)
        if share >= 1:
            self.positions.pop(PSYM)
        else:
            p["contracts"] *= 1 - share
            self._moved()

    def trigger(self, oid):
        self.reduce(price=self.open_orders.pop(oid)["stopLossPrice"])

    def closes(self):
        """Gonderilen piyasadan kapatma emirleri."""
        return [c for c in self.calls if c[0] == "create_order" and c[5].get("reduceOnly") and "stopLossPrice" not in c[5]]


class Live(unittest.TestCase):
    """Acik bir canli islem + ileri sarilabilen saat."""

    def setUp(self):
        self.ahead, real = 0.0, time.time
        for p in [mock.patch("time.time", lambda: real() + self.ahead), mock.patch("bot.execution.time.sleep", self.sleep)] + [
                mock.patch(f"bot.{m}.log") for m in ("execution", "engine_trades", "engine")]:
            p.start()
            self.addCleanup(p.stop)

    def sleep(self, s):
        self.ahead += s

    def opened(self, name="binance", **kw):
        h, b, an = live_engine(BlipExchange(name, **kw))
        t = h.eng.execute(an)
        self.assertIn(t.sl_order_id, b.ex.open_orders)
        self.sent0 = len(h.tg.sent)
        return h, b, t

    def rows(self, h):
        return [t for t in h.st.open_trades() if t.mode == "live"]

    def news(self, h):
        return "\n".join(m["text"] for m in h.tg.sent[self.sent0:])

    def monitor(self, h, after=0.0):
        self.ahead += after
        h.eng.monitor()

    def assertUntouched(self, h, b, t):
        """Islem hala acik sayiliyor, stop borsada duruyor."""
        self.assertEqual([x.id for x in self.rows(h)], [t.id])
        self.assertIn(self.rows(h)[0].sl_order_id, b.ex.open_orders)

    def assertClosed(self, h, b, t, price=None):
        self.assertEqual((self.rows(h), b.ex.positions, b.ex.open_orders), ([], {}, {}))
        x = next(x for x in h.st.closed_trades() if x.id == t.id)
        if price is not None:
            self.assertAlmostEqual(x.exit_price, price, places=6)
        return x


class TestCheck(Live):
    def test_one_empty_read_changes_nothing(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.opened(name)
                b.ex.blips, n = 1, len(b.ex.calls)
                self.monitor(h)
                self.assertUntouched(h, b, t)
                self.assertEqual(self.news(h), "")
                self.assertEqual([c for c in b.ex.calls[n:] if c[0] in ("create_order", "cancel_order")], [])

    def test_long_empty_list_keeps_the_stop_and_tells_the_user(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.opened(name)
                b.ex.hidden = True
                self.monitor(h)
                self.monitor(h, 60)
                self.assertEqual(self.news(h), "")                       # kisa gecikme kullaniciyi rahatsiz etmez
                self.monitor(h, 70)
                self.assertIn("kapanış kaydı da yok", self.news(h))
                for _ in range(5):
                    self.monitor(h, 30)
                self.assertEqual(self.news(h).count("kapanış kaydı da yok"), 1)
                self.monitor(h, 600)
                self.assertEqual(self.news(h).count("kapanış kaydı da yok"), 2)
                self.assertUntouched(h, b, t)
                b.ex.hidden = False
                self.monitor(h, 30)
                self.assertIn("yeniden görünüyor", self.news(h))
                self.assertUntouched(h, b, t)
                self.assertFalse({"missing_ts", "missing_alarm_ts"} & set(self.rows(h)[0].meta))
                b.ex.trigger(t.sl_order_id)                              # sonra gercekten stop olur
                self.monitor(h, 30)
                self.assertClosed(h, b, t, t.sl)

    def test_restart_while_the_list_is_empty(self):
        h, b, t = self.opened()
        b.ex.hidden, h.eng.reconciled = True, False
        self.assertTrue(h.eng.reconcile())
        self.assertUntouched(h, b, t)

    def test_real_stop_is_recorded_at_its_own_price(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.opened(name)
                b.ex.trigger(t.sl_order_id)
                b.ex.price *= 1.05                                       # sonraki fiyat kayda karismaz
                self.monitor(h, 30)
                self.assertEqual(self.assertClosed(h, b, t, t.sl).exit_reason, "SL")

    def test_waits_for_a_late_or_unreadable_record(self):
        for err in (None, ccxt.NetworkError("koptu"), ccxt.ExchangeError("bakim")):
            with self.subTest(err=err):
                h, b, t = self.opened()
                b.ex.reduce(price=123.0)                                 # kullanici uygulamadan kapatti
                late = b.ex.fills.pop() if err is None else None
                b.ex.fill_err = err
                for _ in range(3):
                    self.monitor(h, 30)
                self.assertUntouched(h, b, t)
                b.ex.fill_err = None
                b.ex.fills += [late] if late else []
                self.monitor(h, 30)
                self.assertClosed(h, b, t, 123.0)

    def test_partial_closes_are_not_proof(self):
        """Kullanici yarisini satti, sonra liste bos geldi: kalan yari stopsuz birakilmaz."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.opened(name)
                self.ahead += 60
                b.ex.reduce(0.5, price=110.0)
                b.ex.hidden = True
                self.monitor(h, 30)
                self.assertUntouched(h, b, t)
                b.ex.reduce(price=100.0)
                self.monitor(h, 30)
                b.ex.hidden = False
                self.assertClosed(h, b, t, 105.0)                        # iki parcanin ortalamasi

    def test_added_by_hand_counts_as_open(self):
        h, b, t = self.opened()
        self.ahead += 60
        opening = "buy" if t.side == "long" else "sell"
        b.ex._fill(opening, t.qty / 2)
        b.ex.positions[PSYM]["contracts"] *= 1.5
        b.ex.reduce(2 / 3)                                               # botun miktari kadar kapandi, eklenen duruyor
        b.ex.hidden = True
        self.monitor(h, 30)
        self.assertUntouched(h, b, t)

    def test_previous_trade_is_not_proof(self):
        """Ayni coinde az once kapanan islemin dolumlari yeni islemin kapanisi sayilmaz; borsa giris anini vermese de."""
        for name in EXCHANGES:
            for stamped in (True, False):
                with self.subTest(name=name, stamped=stamped):
                    h, b, an = live_engine(BlipExchange(name))
                    if not stamped:
                        b.ex._moved = lambda: None
                    opening, closing = ("buy", "sell") if an.signal.side == "long" else ("sell", "buy")
                    b.ex._fill(opening, 1e6, ts=b.ex.now() - 90_000)
                    b.ex._fill(closing, 1e6, ts=b.ex.now() - 20_000)
                    self.ahead += 1
                    t = h.eng.execute(an)
                    b.ex.hidden = True
                    self.monitor(h, 30)
                    self.assertUntouched(h, b, t)
                    b.ex.trigger(t.sl_order_id)
                    self.monitor(h, 30)
                    self.assertClosed(h, b, t, t.sl)

    def test_later_manual_trades_do_not_change_the_exit_price(self):
        h, b, t = self.opened()
        self.ahead += 60
        b.ex.trigger(t.sl_order_id)
        opening, closing = ("buy", "sell") if t.side == "long" else ("sell", "buy")
        for k, side in enumerate((opening, closing)):                    # telefon kapaliyken kullanici kendi islemini yapti
            self.ahead += 60
            b.ex._fill(side, t.qty * 3, price=500.0 + k)
        self.monitor(h, 60)
        self.assertClosed(h, b, t, t.sl)

    def test_trade_older_than_a_week(self):
        """Binance ve Bybit bir istekte 7 gun verir; daha eski islemin kapanisi da bulunur."""
        for name in EXCHANGES:
            for held, ago in ((20, 3), (8, 0), (200, 1)):
                with self.subTest(name=name, held=held, ago=ago):
                    h, b, t = self.opened(name)
                    self.ahead += (held - ago) * 86_400
                    b.ex.trigger(t.sl_order_id)
                    b.ex.price *= 1.1
                    self.monitor(h, ago * 86_400 + 5)
                    self.assertClosed(h, b, t, t.sl)

    def test_wrong_phone_clock(self):
        """Telefon saati borsadan 1 saat ileri/geri: girisin hemen ardindan gelen stop yine taninir."""
        for name in EXCHANGES:
            for diff in (3_600_000, -3_600_000):
                for stamped in (True, False):
                    with self.subTest(name=name, diff=diff, stamped=stamped):
                        ex = BlipExchange(name)
                        ex.options["timeDifference"] = diff
                        h, b, an = live_engine(ex)
                        if not stamped:                                  # borsa pozisyon zamani vermezse
                            ex._moved = lambda: None
                        t = h.eng.execute(an)
                        self.assertLess(abs(t.meta["pos_ts"] - ex.now()), 20_000)
                        self.ahead += 1
                        ex.trigger(t.sl_order_id)
                        self.monitor(h, 5)
                        self.assertClosed(h, b, t, t.sl)

    def test_bybit_liquidation_is_found(self):
        for kind in ("BustTrade", "AdlTrade"):
            with self.subTest(kind=kind):
                h, b, t = self.opened("bybit")
                self.ahead += 60
                b.ex.reduce(price=90.0, kind=kind)
                self.monitor(h, 30)
                self.assertClosed(h, b, t, 90.0)

    def test_unsafe_position_is_closed_even_if_hidden(self):
        """must_close (stopu konamamis) islem: liste bos olsa da kapatma emri gonderilir."""
        h, b, an = live_engine(BlipExchange("binance", fail_sl=99))
        b.ex.close_err = ccxt.NetworkError("koptu")
        t = h.eng.execute(an)
        self.assertTrue(t.meta["must_close"])
        b.ex.close_err, b.ex.hidden = None, True
        self.monitor(h, 30)
        self.assertEqual(self.assertClosed(h, b, t).exit_reason, "KORUMA")


class TestClose(Live):
    def test_close_is_really_sent_when_the_list_is_empty(self):
        """/kapat sirasinda liste bos: 'kapandi' denip pozisyon stopsuz birakilmaz, emir gonderilir."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.opened(name)
                b.ex.hidden = True
                ok, msg = h.eng.close_trade(t.id)
                self.assertTrue(ok, msg)
                self.assertEqual(self.assertClosed(h, b, t, b.ex.price).exit_reason, "MANUEL")

    def test_accepted_but_not_filled_is_not_called_closed(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.opened(name, stuck=True)
                b.ex.blip_on_close = 1                                   # emirden sonraki ilk okuma yanlislikla bos
                ok, msg = h.eng.close_trade(t.id)
                self.assertFalse(ok)
                self.assertIn("doğrulanamadı", msg)
                self.assertUntouched(h, b, t)

    def test_network_error_keeps_the_stop(self):
        h, b, t = self.opened()
        b.ex.hidden, b.ex.close_err = True, ccxt.NetworkError("koptu")
        self.assertFalse(h.eng.close_trade(t.id)[0])
        self.assertUntouched(h, b, t)

    def test_already_stopped_out_reports_the_stop(self):
        h, b, t = self.opened()
        b.ex.trigger(t.sl_order_id)
        b.ex.price *= 1.05
        self.assertTrue(h.eng.close_trade(t.id)[0])
        self.assertEqual(self.assertClosed(h, b, t, t.sl).exit_reason, "SL")
        self.assertEqual(b.ex.closes(), [])

    def test_stop_fires_while_closing(self):
        """Emir gonderilirken stop calisti: borsa 'azaltilacak pozisyon yok' der, sonuc kayittan okunur."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.opened(name)
                send = b._market_close

                def close(*a):
                    b.ex.trigger(t.sl_order_id)
                    return send(*a)
                with mock.patch.object(b, "_market_close", close):
                    self.assertTrue(h.eng.close_trade(t.id)[0])
                self.assertClosed(h, b, t, t.sl)

    def test_gone_without_a_record_needs_time_and_leaves_the_stop(self):
        """Kayit hic bulunamazsa islem sonsuza dek takili kalmaz; ama stop silinmez (yaniliyorsak koruma dursun)."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.opened(name)
                b.ex.positions.clear()                                   # dolum kaydi yok
                self.assertFalse(h.eng.close_trade(t.id)[0])             # tek bakista karar verilmez
                self.monitor(h)
                self.assertFalse(h.eng.close_trade(t.id)[0])
                self.assertUntouched(h, b, t)
                self.monitor(h, 125)
                self.assertIn("/kapat", self.news(h))
                self.assertTrue(h.eng.close_trade(t.id)[0])
                self.assertEqual(self.rows(h), [])
                self.assertIn(t.sl_order_id, b.ex.open_orders)
                self.assertIn("kâr/zarar yaklaşık", self.news(h))
                self.assertEqual(h.st.closed_trades()[0].meta["exit_estimated"], 1)

    def test_the_bots_own_exit_is_never_an_estimate(self):
        """Pozisyon gunlerdir gorunmuyor, kapanis kaydi da yok: Supertrend cikisi islemi tahmini fiyatla kapatmaz."""
        h, b, t = self.opened()
        b.ex.positions.clear()
        self.monitor(h)
        self.ahead += 2 * 86_400
        with self.assertRaises(ExecutionError):
            h.eng._close_now(self.rows(h)[0], "ST-DONUS", auto=True)
        self.assertUntouched(h, b, t)
        self.assertTrue(h.eng.close_trade(t.id)[0])                      # kullanici isterse kapanir

    def test_other_rejections_need_a_day(self):
        """Listeden cikan coin: borsa emri baska nedenle reddeder, fiyat da okunamaz; bir gun sonra /kapat ile kapanir."""
        h, b, t = self.opened()
        b.ex.positions.clear()
        b.ex.close_err = ccxt.OperationRejected('{"code":-4108,"msg":"Symbol is on delivering or delivered or settling"}')
        self.monitor(h)
        self.monitor(h, 80_000)
        self.assertFalse(h.eng.close_trade(t.id)[0])
        self.assertUntouched(h, b, t)
        self.ahead += 7_000
        with mock.patch.object(b.ex, "fetch_ticker", side_effect=ccxt.BadSymbol("yok")):
            self.assertTrue(h.eng.close_trade(t.id)[0])
        self.assertEqual((self.rows(h), h.st.closed_trades()[0].exit_price), ([], t.sl))
        self.assertIn(t.sl_order_id, b.ex.open_orders)

    def test_emergency_close_all_with_empty_list(self):
        h, b, t = self.opened()
        b.ex.hidden = True
        self.assertTrue(h.eng.emergency_stop(True)[0])
        self.assertClosed(h, b, t)


class TestOtherPlaces(Live):
    def test_stop_is_moved_despite_one_empty_read(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.opened(name)
                old, b.ex.blips = t.sl_order_id, 1
                new = b.move_stop(t, t.sl * (1.001 if t.side == "long" else 0.999))
                self.assertEqual(set(b.ex.open_orders), {new})
                self.assertNotEqual(new, old)
                b.ex.hidden, t.sl_order_id = True, new
                with self.assertRaises(ExecutionError):
                    b.move_stop(t, t.sl)
                self.assertEqual(set(b.ex.open_orders), {new})           # gorunmuyorsa eski stop durur

    def test_entry_is_refused_when_users_position_is_hidden(self):
        """Kullanicinin kendi pozisyonu bir (stopu varsa iki) kez gorunmezse: ustune islem acilmaz, onun stopu silinmez."""
        for name, side, blips in [(n, s, k) for n in EXCHANGES for s in ("long", "short") for k in (1, 2)]:
            with self.subTest(name=name, side=side, blips=blips):
                cfg, b = broker(name)
                b.ex = BlipExchange(name)
                b.ex.positions[PSYM] = {"symbol": PSYM, "contracts": 5, "side": side, "entryPrice": 100.0}
                b.ex.open_orders["benim"] = {"stopLossPrice": 95.0}
                b.ex.blips = blips
                with self.assertRaisesRegex(ExecutionError, "zaten açık pozisyon"):
                    b.open_position("X/USDT", "long", plan(cfg, b), 1.5, 3.0)
                self.assertEqual((b.ex.entries_sent, set(b.ex.open_orders), b.entries()), (0, {"benim"}, {}))

    def test_coin_lock_survives_an_empty_list(self):
        h, b, t = self.opened()
        b.ex.positions["Y/USDT:USDT"] = {"symbol": "Y/USDT:USDT", "contracts": 1.0, "side": "short"}
        h.eng.reconcile()
        self.assertEqual(h.st.get("blocked_symbols"), ["Y/USDT"])
        b.ex.blips = 1
        h.eng.reconcile()
        self.assertEqual(h.st.get("blocked_symbols"), ["Y/USDT"])
        self.assertNotIn("kilidi kalktı", self.news(h))
        b.ex.positions.pop("Y/USDT:USDT")
        h.eng.reconcile()
        self.assertEqual(h.st.get("blocked_symbols"), [])


class TestRandomFaults(Live):
    def test_never_unprotected_never_stuck(self):
        """Rastgele arizalar: acik pozisyon hicbir adimda stopsuz ya da kayitsiz kalmaz; ariza bitince her kapanis,
        dogru fiyatla ve arkada emir birakmadan kaydedilir."""
        for seed in range(30):
            name = EXCHANGES[seed % 3]
            with self.subTest(seed=seed, name=name):
                rnd = random.Random(seed)
                h, b, t = self.opened(name)
                ex, late, paid = b.ex, [], None
                for step in range(25):
                    act = rnd.choice(["blip", "hide", "show", "badfills", "goodfills", "netclose", "okclose", "kapat", "stop",
                                      "elle", "gec", "bekle", "bekle", "bekle"])
                    if act == "blip":
                        ex.blips = rnd.randint(1, 4)
                    elif act in ("hide", "show"):
                        ex.hidden = act == "hide"
                    elif act in ("badfills", "goodfills"):
                        ex.fill_err = ccxt.NetworkError("koptu") if act == "badfills" else None
                    elif act in ("netclose", "okclose"):
                        ex.close_err = ccxt.NetworkError("koptu") if act == "netclose" else None
                    elif act == "kapat" and self.rows(h):
                        had = PSYM in ex.positions
                        h.eng.close_trade(t.id)
                        if had and PSYM not in ex.positions:
                            paid = ex.price
                    elif act in ("stop", "elle", "gec") and PSYM in ex.positions:
                        sl = self.rows(h)[0].sl_order_id
                        if act == "stop":
                            paid = ex.open_orders[sl]["stopLossPrice"]
                            ex.trigger(sl)
                        else:
                            paid = ex.price * rnd.uniform(0.9, 1.1)
                            ex.reduce(price=paid)
                            late += [ex.fills.pop()] if act == "gec" else []
                    if rnd.random() < 0.3:
                        ex.fills += late
                        late = []
                    self.monitor(h, rnd.choice((5, 30, 30, 90)))
                    if PSYM in ex.positions:
                        self.assertUntouched(h, b, t)
                ex.hidden, ex.blips, ex.fill_err, ex.close_err = False, 0, None, None
                ex.fills += late
                self.monitor(h, 30)
                if paid is None:
                    self.assertUntouched(h, b, t)
                else:
                    x = next(x for x in h.st.closed_trades() if x.id == t.id)
                    self.assertEqual(self.rows(h), [])
                    if not x.meta.get("exit_estimated"):
                        self.assertClosed(h, b, t, paid)


class TestRealCcxt(Live):
    """Gercek ccxt siniflari, sahte HTTP: istek bicimi, yanitin okunmasi ve hata kodlari."""
    MARKET = {"id": "XUSDT", "symbol": PSYM, "base": "X", "quote": "USDT", "settle": "USDT", "type": "swap", "swap": True,
              "spot": False, "contract": True, "linear": True, "inverse": False, "contractSize": 1.0, "active": True,
              "precision": {"amount": 0.001, "price": 0.01}, "limits": {}}

    def client(self, name):
        _, b = broker(name)
        b.ex = make_client(name, "swap", ExchangeKeys("k", "s", "p"))
        b.ex.set_markets([dict(self.MARKET)])
        b.hedged = False
        return b

    @staticmethod
    def raw(name, side, qty, px, ts):
        if name == "binance":
            return {"symbol": "XUSDT", "id": ts, "orderId": 1, "side": side.upper(), "price": str(px), "qty": str(qty),
                    "commission": "0.01", "commissionAsset": "USDT", "time": ts, "maker": False, "buyer": side == "buy"}
        if name == "bybit":
            return {"symbol": "XUSDT", "execId": str(ts), "orderId": "1", "side": side.capitalize(), "execPrice": str(px),
                    "execQty": str(qty), "execFee": "0.01", "feeCurrency": "USDT", "execTime": str(ts), "isMaker": False}
        return {"instId": "XUSDT", "tradeId": str(ts), "ordId": "1", "side": side, "fillPx": str(px), "fillSz": str(qty),
                "fee": "-0.01", "feeCcy": "USDT", "ts": str(ts), "posSide": "net"}

    def ask(self, b, rows, since, qty=2.0):
        name, asked = b.exname, []

        def fake(path, api="public", method="GET", params={}, *a, **k):
            asked.append(dict(params))
            lo = int(params.get("startTime") or params.get("begin") or 0)
            hi = min(int(params.get("endTime") or params.get("end") or 10**15), lo + 7 * DAY if name != "okx" else 10**15)
            got = [self.raw(name, *r[:4]) for r in rows if lo <= r[3] <= hi and r[4] == params.get("execType", "Trade")
                   or lo <= r[3] <= hi and name != "bybit"]
            got = got[:int(params["limit"])] if name == "binance" else got[-100:]        # sayfa siniri
            return {"binance": got, "bybit": {"retCode": 0, "result": {"category": "linear", "list": got[::-1]}},
                    "okx": {"code": "0", "data": got[::-1]}}[name]
        with mock.patch.object(b.ex, "request", fake), mock.patch.object(b.ex, "fetch_positions", return_value=[]):
            return b._closing(PSYM, "long", since, qty)[0], asked

    def test_records_are_asked_and_read_correctly(self):
        now = int(time.time() * 1000)
        for name in EXCHANGES:
            with self.subTest(name=name):
                b, t0 = self.client(name), now - 3 * DAY
                rows = [("buy", 2, 100.0, t0, "Trade"), ("sell", 1, 90.0, now - 9000, "Trade"), ("sell", 1, 92.0, now - 8000, "Trade")]
                (px, fee), asked = self.ask(b, rows, t0)
                self.assertAlmostEqual(px, 91.0, places=1)
                self.assertGreater(fee, 0)
                self.assertEqual(len(asked), 1)
                self.assertIsNone(self.ask(b, rows[:2], t0)[0])          # yarisi: kanit degil
                self.assertIsNone(self.ask(b, [], t0)[0])
                key = {"binance": "startTime", "bybit": "startTime", "okx": "begin"}[name]
                self.assertEqual(int(asked[0][key]), t0 - 5000)
                self.assertTrue(all(v is not None for v in asked[0].values()), asked)

    def test_a_full_page_is_not_the_whole_record(self):
        """Kullanici ayni coinde yuzlerce islem yapti: botun kapanis kaydi sayfaya sigmasa da bulunur."""
        now = int(time.time() * 1000)
        for name in EXCHANGES:
            with self.subTest(name=name):
                b, t0 = self.client(name), now - 3 * DAY
                n, first = (600, t0 + 60_000) if name == "binance" else (150, now - DAY)
                many = [(side, 0.001, 50.0, first + i * 20_000 + j * 9, "Trade") for i in range(n)
                        for j, side in enumerate(("buy", "sell"))]
                close = ("sell", 2, 90.0, first + n * 20_000 if name == "binance" else first - 60_000, "Trade")
                rows = sorted([("buy", 2, 100.0, t0, "Trade"), close] + many, key=lambda r: r[3])
                (px, _), asked = self.ask(b, rows, t0)
                self.assertAlmostEqual(px, (2 * 90 + n * 0.001 * 50) / (2 + n * 0.001) if name == "binance" else 90.0, places=3)
                self.assertLess(len(asked), 40)
                self.assertIsNone(self.ask(b, [r for r in rows if r != close], t0)[0])

    def test_old_trades_are_read_week_by_week(self):
        now = int(time.time() * 1000)
        for name in EXCHANGES:
            with self.subTest(name=name):
                b, t0 = self.client(name), now - 20 * DAY
                rows = [("buy", 2, 100.0, t0, "Trade"), ("sell", 2, 90.0, now - 2 * DAY, "Trade")]
                done, asked = self.ask(b, rows, t0)
                self.assertEqual(done[0], 90.0)
                self.assertEqual(len(asked), 1 if name == "okx" else 3)
                if name != "okx":                                       # araliklar bitisik ve 7 gunu asmiyor
                    ends = [int(q["startTime"]) for q in asked[1:]]
                    self.assertEqual([int(q["endTime"]) + 1 for q in asked[:-1]], ends)
                    self.assertTrue(all(int(q["endTime"]) - int(q["startTime"]) < 7 * DAY for q in asked[:-1]))

    def test_bybit_asks_liquidation_only_when_needed(self):
        now, b = int(time.time() * 1000), self.client("bybit")
        rows = [("buy", 2, 100.0, now - 90_000, "Trade"), ("sell", 2, 81.0, now - 9000, "BustTrade")]
        done, asked = self.ask(b, rows, now - 90_000)
        self.assertEqual(done[0], 81.0)
        self.assertEqual([q["execType"] for q in asked], ["Trade", "BustTrade"])
        self.assertEqual({q["category"] for q in asked}, {"linear"})

    def test_okx_hedge_account_does_not_mix_sides(self):
        now, b = int(time.time() * 1000), self.client("okx")
        b.hedged = True
        rows = [("buy", 2, 100.0, now - 90_000, "Trade"), ("sell", 2, 90.0, now - 9000, "Trade")]
        for pos_side, found in (("long", True), ("short", False)):
            with self.subTest(pos_side=pos_side), mock.patch.object(
                    TestRealCcxt, "raw", staticmethod(lambda n, *r, raw=TestRealCcxt.raw: {**raw(n, *r), "posSide": pos_side})):
                self.assertEqual(self.ask(b, rows, now - 90_000)[0] is not None, found)

    def test_nothing_to_reduce_codes(self):
        bodies = {"binance": {"code": -2022, "msg": "ReduceOnly Order is rejected."},
                  "bybit": {"retCode": 110017, "retMsg": "current position is zero, cannot fix reduce-only order qty", "result": {}},
                  "okx": {"code": "1", "msg": "", "data": [{"sCode": "51169", "sMsg": "Order failed because you don't have any "
                                                                                    "positions in this contract to reduce or close."}]}}
        url = {"binance": "https://fapi.binance.com/fapi/v1/order", "bybit": "https://api.bybit.com/v5/order/create",
               "okx": "https://www.okx.com/api/v5/trade/batch-orders"}
        for name, body in bodies.items():
            with self.subTest(name=name):
                b = self.client(name)
                with self.assertRaises(ccxt.ExchangeError) as c:
                    b.ex.handle_errors(400 if name == "binance" else 200, "", url[name], "POST", {}, json.dumps(body), body, {}, "")
                self.assertTrue(b._rejected(c.exception))
                self.assertTrue(any(x in str(c.exception) for x in _NOTHING_TO_REDUCE), str(c.exception))

    def test_entry_time_comes_from_the_right_field(self):
        now = int(time.time() * 1000)
        raws = {"binance": {"symbol": "XUSDT", "positionAmt": "2", "entryPrice": "100", "markPrice": "100", "updateTime": now,
                            "notional": "200", "isolatedMargin": "40", "isolatedWallet": "40", "liquidationPrice": "80"},
                "bybit": {"symbol": "XUSDT", "side": "Buy", "size": "2", "avgPrice": "100", "markPrice": "100", "positionValue": "200",
                          "createdTime": str(now - 90 * DAY), "updatedTime": str(now), "leverage": "5"},
                "okx": {"instId": "XUSDT", "pos": "2", "posSide": "net", "avgPx": "100", "markPx": "100", "mgnMode": "isolated",
                        "cTime": str(now - 90 * DAY), "uTime": str(now), "lever": "5"}}
        for name, raw in raws.items():
            with self.subTest(name=name):
                b = self.client(name)
                pos = b.ex.parse_position_risk(raw, b.ex.market(PSYM)) if name == "binance" else b.ex.parse_position(raw)
                self.assertEqual(b._entered_at(pos, now - 2000), now)
                for odd in ({"timestamp": now - 90 * DAY}, {"timestamp": now + DAY}, {}):   # kullanilamaz: gonderme ani
                    self.assertEqual(b._entered_at(odd, now - 2000), now - 7000)


if __name__ == "__main__":
    unittest.main()

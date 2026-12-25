"""Canli giris belirsizligi (kullanici 25.12.2026: "canli emir kodundaki acigi duzelt"): borsa emri kabul eder ama
pozisyon gorunmezse, ag koparsa ya da bot tam o anda kapanirsa pozisyon stopsuz ve kayitsiz kalmamali."""
import dataclasses
import unittest
from unittest import mock

import ccxt

from bot.engine import Engine
from bot.config import ExchangeKeys
from bot.exchanges import make_client
from tests.test_execution import FakeExchange, broker, plan
from tests.test_supertrend import StHarness

EXCHANGES = ("binance", "bybit", "okx")
PSYM = "X/USDT:USDT"


class LateExchange(FakeExchange):
    """hidden: pozisyon listesi bos doner. lost: giris emrinde istisna; reaches=True ise emir yine de borsaya ulasti."""

    def __init__(self, name, hidden=False, lost=None, reaches=True, **kw):
        super().__init__(name, **kw)
        self.markets = {}
        self.hidden, self.lost, self.reaches = hidden, lost, reaches
        self.orders, self.order_err, self.entries_sent = {}, None, 0

    def fetch_positions(self, syms=None):
        return [] if self.hidden else super().fetch_positions(syms)

    def create_order(self, sym, typ, side, amount, price=None, params={}):
        if params.get("reduceOnly"):                             # SL/TP ya da kapatma
            return super().create_order(sym, typ, side, amount, price, params)
        self.entries_sent += 1
        if self.lost is None or self.reaches:
            o = super().create_order(sym, typ, side, amount, price, params)
            self.orders[params["clientOrderId"]] = {"status": "closed", "filled": amount, "clientOrderId": params["clientOrderId"]}
        if self.lost is not None:
            raise self.lost
        return o

    def _find(self, cid):
        if self.order_err:
            raise self.order_err
        return self.orders.get(cid)

    def fetch_order(self, oid, sym=None, params={}):
        o = self._find(params["clientOrderId"])
        if o is None:
            raise ccxt.OrderNotFound("yok")
        return o

    def fetch_open_orders(self, sym, since=None, limit=None, params={}):
        if "orderLinkId" in params:
            return []
        return super().fetch_open_orders(sym, since, limit, params)

    def fetch_canceled_and_closed_orders(self, sym, since=None, limit=None, params={}):
        o = self._find(params["orderLinkId"])
        return [o] if o else []


def live_engine(ex):
    """Canli motor + sahte borsa, sinyali hazir (h, broker, analiz)."""
    h = StHarness(symbols=("X/USDT",))
    _, b = broker(ex.name)
    b.ex = ex
    b.storage = h.st                                        # gercekte ayni veritabani
    h.eng.broker = b
    h.eng.reconciled = True
    an, _, _ = h.eng.analyze_symbol("X/USDT")
    s = an.signal
    ex.price = s.entry_ref
    ex.liq = s.entry_ref * (0.8 if s.side == "long" else 1.2)
    ex.fetch_balance = lambda: {"free": {"USDT": 3000.0}, "total": {"USDT": 3000.0}}
    return h, b, an


@mock.patch("bot.execution.log", mock.MagicMock())
@mock.patch("bot.engine_trades.log", mock.MagicMock())
@mock.patch("bot.engine.log", mock.MagicMock())
@mock.patch("bot.execution.time.sleep", lambda *_: None)
class TestLateEntry(unittest.TestCase):
    def engine(self, name="binance", **kw):
        return live_engine(LateExchange(name, **kw))

    def rows(self, h):
        return [t for t in h.st.open_trades() if t.mode == "live"]

    def age(self, b, sec):
        d = b.entries()
        for e in d.values():
            e["at"] -= sec * 1000
            if "stuck" in e:
                e["stuck"][1] -= sec * 1000
        b._save_entries(d)

    def assertProtected(self, h, b):
        t, = self.rows(h)
        self.assertIn(t.sl_order_id, b.ex.open_orders)
        self.assertEqual(b.ex.open_orders[t.sl_order_id]["stopLossPrice"], t.sl)
        self.assertEqual(b.entries(), {})
        self.assertEqual(b.ex.entries_sent, 1)              # ikinci giris emri asla gonderilmez
        return t

    # ---- asil acik
    def test_accepted_but_invisible_is_protected_when_it_appears(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, an = self.engine(name, hidden=True)
                self.assertIsNone(h.eng.execute(an))
                self.assertEqual(len(b.entries()), 1)
                self.assertIn("Bot emri izliyor", h.tg.texts())
                h.eng.monitor()                             # hala gorunmuyor
                self.assertEqual((self.rows(h), len(b.entries())), ([], 1))
                b.ex.hidden = False
                h.eng.monitor()
                t = self.assertProtected(h, b)
                self.assertEqual(t.opened_bar_ts, an.signal.bar_ts)
                self.assertEqual((t.meta["atr"], t.meta["risk_mode"]), (an.signal.atr, h.eng.cfg.risk_mode))
                self.assertAlmostEqual(abs(t.entry_price - t.sl), an.signal.sl_dist, delta=0.011)

    def test_ambiguous_errors_are_tracked_not_forgotten(self):
        for err in (ccxt.RequestTimeout("t"), ccxt.BadResponse("bozuk"), ccxt.ExchangeError('{"code":-1007}'), KeyError("id")):
            with self.subTest(err=type(err).__name__):
                h, b, an = self.engine(hidden=True, lost=err)
                self.assertIsNone(h.eng.execute(an))
                b.ex.hidden = False
                h.eng.monitor()
                self.assertProtected(h, b)

    def test_clear_rejection_leaves_nothing_pending(self):
        h, b, an = self.engine(lost=ccxt.InsufficientFunds("bakiye"), reaches=False)
        self.assertIsNone(h.eng.execute(an))
        self.assertEqual((b.entries(), b.ex.positions), ({}, {}))

    def test_bot_killed_after_order_is_recovered_on_restart(self):
        """Emir gitti, bot stopu koyamadan/kaydedemeden kapandi."""
        h, b, an = self.engine()
        with mock.patch.object(type(b), "_protect", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                h.eng.execute(an)
        self.assertEqual((self.rows(h), b.ex.open_orders), ([], {}))
        h.eng.reconciled = False
        self.assertTrue(h.eng.reconcile())
        self.assertProtected(h, b)
        self.assertNotIn("bilmediği", h.tg.texts())
        self.assertEqual(h.st.get("blocked_symbols"), [])

    def test_killed_between_stop_and_record_leaves_one_stop(self):
        h, b, an = self.engine()
        with mock.patch.object(Engine, "_record_open", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                h.eng.execute(an)
        old = set(b.ex.open_orders)
        self.assertEqual(len(old), 1)
        h.eng.monitor()
        t = self.assertProtected(h, b)
        self.assertEqual(set(b.ex.open_orders), {t.sl_order_id})
        self.assertNotIn(t.sl_order_id, old)

    def test_killed_between_record_and_mark_is_not_recorded_twice(self):
        h, b, an = self.engine()
        with mock.patch.object(type(b), "entry_done"):
            self.assertIsNotNone(h.eng.execute(an))
        self.assertEqual(len(b.entries()), 1)
        h.eng.monitor()
        self.assertProtected(h, b)

    # ---- emir gerceklesmedi
    def test_never_reached_is_dropped_only_after_settle_time(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, an = self.engine(name, lost=ccxt.NetworkError("koptu"), reaches=False)
                h.eng.execute(an)
                h.eng.monitor()
                self.assertEqual(len(b.entries()), 1)        # borsa gec kaydedebilir
                self.age(b, 130)
                h.eng.monitor()
                self.assertEqual((b.entries(), self.rows(h)), ({}, []))
                self.assertIn("gerçekleşmemiş", h.tg.texts())

    def test_read_errors_never_mean_not_filled(self):
        h, b, an = self.engine(hidden=True)
        h.eng.execute(an)
        self.age(b, 3600)
        b.ex.order_err = ccxt.NetworkError("koptu")
        for _ in range(3):
            h.eng.monitor()
        self.assertEqual(len(b.entries()), 1)
        self.assertEqual(h.tg.texts().count("hâlâ belirsiz"), 1)   # 10 dk'da bir
        b.ex.hidden = False
        h.eng.monitor()                                     # emir okunamiyor ama pozisyon var: stop konur
        self.assertProtected(h, b)

    def test_filled_entry_is_dropped_only_with_a_closing_record(self):
        """Emir gerceklesti, pozisyon gorunmuyor: kapanis kaydi yoksa unutulmaz (stopsuz bir pozisyon olabilir)."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, an = self.engine(name, hidden=True)
                h.eng.execute(an)
                self.age(b, 3600)
                h.eng.monitor()
                self.assertEqual(len(b.entries()), 1)
                self.assertIn("hâlâ belirsiz", h.tg.texts())
                b.ex.create_order(PSYM, "market", "sell" if an.signal.side == "long" else "buy", 1e9, None, {"reduceOnly": True})
                h.eng.monitor()                             # kullanici uygulamadan kapatti: kayit goruldu
                self.assertEqual((b.entries(), self.rows(h)), ({}, []))
                self.assertIn("kapanış kaydı borsada var", h.tg.texts())

    def test_partly_recorded_entry_is_not_dropped(self):
        """Emir tam doldu ama dolum listesi eksik: listedeki kadari kapandi diye pozisyon unutulmaz."""
        h, b, an = self.engine(hidden=True)
        h.eng.execute(an)
        entry = b.ex.fills[-1]
        closing = dict(entry, side="sell" if an.signal.side == "long" else "buy", id="x", timestamp=entry["timestamp"] + 60_000)
        entry["amount"] = closing["amount"] = entry["amount"] * 0.6
        b.ex.fills.append(closing)
        self.age(b, 3600)
        h.eng.monitor()
        self.assertEqual(len(b.entries()), 1)
        self.assertNotIn("kaydedilmedi", h.tg.texts())

    def test_filled_entry_without_any_record_is_given_up_after_a_day(self):
        """Bir gun boyunca bakildiktan sonra vazgecilir. Telefon gunlerce kapali kaldiysa o sure sayilmaz: donusteki bir iki bos
        yanit yetmez."""
        h, b, an = self.engine(hidden=True)
        h.eng.execute(an)
        for sec in [5 * 86_400] * 3 + [600] * 141:
            self.age(b, sec)
            h.eng.monitor()
            self.assertEqual(len(b.entries()), 1)
        self.age(b, 600)
        h.eng.monitor()
        self.assertEqual(b.entries(), {})
        self.assertIn("elle kontrol edin", h.tg.texts())

    def test_visible_position_is_not_left_after_one_strange_record(self):
        """Telefon gunlerce kapali kaldi, donuste gorunen pozisyonu dolumlar henuz aciklamiyor (kullanicinin son dolumu gec geldi):
        ilk bakista birakilmaz, kayit tamamlaninca stopu konur."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, an = self.engine(name, hidden=True)
                h.eng.execute(an)
                ex, qty = b.ex, b.ex.positions[PSYM]["contracts"]
                op, cl = ("buy", "sell") if an.signal.side == "long" else ("sell", "buy")
                ex.fills[-1]["timestamp"] -= 5 * 86_400_000
                at, px = ex.fills[-1]["timestamp"], ex.price
                add = {"side": op, "amount": qty, "price": px, "timestamp": at + 60_000}
                cut = [{"side": cl, "amount": a, "price": px, "timestamp": at + 90_000 + i} for i, a in enumerate((qty, qty / 2))]
                ex.fills += cut                                  # ekleme dolumu henuz kayitta yok: kayit "kapandi" diyor
                ex.positions[PSYM]["contracts"], ex.hidden = qty / 2, False
                self.age(b, 5 * 86_400)
                h.eng.monitor()
                self.assertEqual(len(b.entries()), 1)
                ex.fills.append(add)
                h.eng.monitor()
                self.assertProtected(h, b)

    # ---- kullanicinin kendi pozisyonuna dokunulmaz
    def test_users_own_position_is_not_adopted(self):
        for contracts in (0.001, 10**6):
            with self.subTest(contracts=contracts):
                h, b, an = self.engine(lost=ccxt.NetworkError("koptu"), reaches=False)
                h.eng.execute(an)
                self.age(b, 130)
                b.ex.positions[PSYM] = {"symbol": PSYM, "contracts": contracts, "side": an.signal.side, "entryPrice": b.ex.price}
                h.eng.monitor()
                self.assertEqual((self.rows(h), b.ex.open_orders, b.entries()), ([], {}, {}))
                self.assertIn(PSYM, b.ex.positions)
                h.eng.reconcile()
                self.assertEqual(h.st.get("blocked_symbols"), ["X/USDT"])

    # ---- risk
    def test_pending_blocks_same_coin_and_takes_a_slot(self):
        h, b, an = self.engine(hidden=True)
        h.eng.execute(an)
        self.assertIsNone(h.eng.execute(an))
        h.eng._open_candidates([(an, None, None)])
        self.assertEqual(b.ex.entries_sent, 1)
        d = b.entries()
        next(iter(d.values()))["symbol"] = "Y/USDT"
        b._save_entries(d)
        h.eng.cfg = dataclasses.replace(h.eng.cfg, max_open_positions=1)
        self.assertIsNone(h.eng.execute(an))
        h.eng._open_candidates([(an, None, None)])
        self.assertEqual(b.ex.entries_sent, 1)

    def test_emergency_stop_closes_it_as_soon_as_it_appears(self):
        h, b, an = self.engine(hidden=True)
        h.eng.execute(an)
        h.eng.emergency_stop(True)
        self.assertIn("1 giriş emrinin sonucu bekleniyor", h.tg.texts())
        b.ex.hidden = False
        h.eng.monitor()
        self.assertEqual((b.ex.positions, self.rows(h), b.entries()), ({}, [], {}))

    def test_late_position_that_cannot_be_stopped_or_closed_is_kept(self):
        h, b, an = self.engine(hidden=True, fail_sl=99, stuck=True)
        h.eng.execute(an)
        b.ex.hidden = False
        h.eng.monitor()
        t, = self.rows(h)
        self.assertTrue(t.meta["must_close"])
        self.assertEqual(b.entries(), {})
        self.assertIn("KAPATILAMADI", h.tg.texts())

    def test_normal_entry_leaves_no_mark(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, an = self.engine(name)
                self.assertIsNotNone(h.eng.execute(an))
                self.assertProtected(h, b)
                self.assertIsNone(h.st.conn.execute("SELECT 1 FROM kv WHERE key='live:entries'").fetchone())

    def test_record_is_on_disk_before_the_order(self):
        cfg, b = broker("binance")
        b.ex = LateExchange("binance")
        with mock.patch.object(b.storage, "set", side_effect=OSError("disk dolu")), self.assertRaises(OSError):
            b.open_position("X/USDT", "long", plan(cfg, b), 1.5, 3.0)
        self.assertEqual(b.ex.entries_sent, 0)               # kaydedilemeyen emir gonderilmez

    def test_real_ccxt_asks_by_our_order_mark(self):
        """Gercek ccxt siniflari, sahte HTTP: sorgu botun emir isaretiyle gider, yanit dogru okunur."""
        market = {"id": "XUSDT", "symbol": PSYM, "base": "X", "quote": "USDT", "settle": "USDT", "type": "swap", "swap": True,
                  "spot": False, "contract": True, "linear": True, "inverse": False, "contractSize": 1.0, "active": True,
                  "precision": {"amount": 0.001, "price": 0.01}, "limits": {}}
        found = {"binance": {"orderId": 7, "clientOrderId": "mb1", "status": "FILLED", "executedQty": "1", "origQty": "1", "symbol": "XUSDT"},
                 "okx": {"code": "0", "data": [{"ordId": "7", "clOrdId": "mb1", "state": "filled", "accFillSz": "1", "sz": "1", "instId": "XUSDT"}]},
                 "bybit": {"retCode": 0, "result": {"list": [{"orderId": "7", "orderLinkId": "mb1", "orderStatus": "Filled",
                                                                "cumExecQty": "1", "qty": "1", "symbol": "XUSDT"}]}}}
        empty = {"binance": ccxt.OrderNotFound("-2013"), "okx": ccxt.OrderNotFound("51603"),
                 "bybit": {"retCode": 0, "result": {"list": []}}}
        key = {"binance": "origClientOrderId", "okx": "clOrdId", "bybit": "orderLinkId"}
        for name in EXCHANGES:
            _, b = broker(name)
            ex = make_client(name, "swap", ExchangeKeys("k", "s", "p"))
            ex.set_markets([market])
            b.ex = ex
            for body, want in ((found[name], "filled"), (empty[name], "none")):
                with self.subTest(name=name, want=want):
                    asked = []

                    def fake(path, api="public", method="GET", params={}, *a, **k):
                        asked.append(params)
                        if isinstance(body, Exception):
                            raise body
                        return body
                    with mock.patch.object(ex, "request", fake):
                        self.assertEqual(b._entry_state(PSYM, "mb1", None)[0], want)
                    self.assertTrue(all(q.get(key[name]) == "mb1" for q in asked), asked)
                    self.assertTrue(all(v is not None for q in asked for v in q.values()), asked)


if __name__ == "__main__":
    unittest.main()

"""Kullanicinin kendi islemi (25.12.2026: "bu iki acigi da duzelt"): telefon kapaliyken botun stopu calisir ve kullanici ayni
coinde kendi pozisyonunu acarsa bot o pozisyona ve emirlerine dokunmaz. Kullanicinin botun ISLEMINE eklemesi/azaltmasi ise
pozisyonu botun olmaktan cikarmaz. Sahte borsa; testnette denenmedi."""
import dataclasses
import random
import time
import unittest
from unittest import mock

import ccxt

from bot.config import ExchangeKeys
from bot.engine import Engine
from bot.exchanges import make_client
from bot.execution import ExecutionError, LiveBroker
from bot.storage import Trade
from tests.test_empty_position import EXCHANGES, PSYM, BlipExchange, Live
from tests.test_execution import NOTHING_TO_REDUCE, broker, plan
from tests.test_late_entry import live_engine

KOPTU = ccxt.RequestTimeout("koptu")


class HandExchange(BlipExchange):
    """Ayni hesapta kullanici da islem yapar. Tetik emirleri, ccxt'nin verdigi alanlarla listelenir."""
    orders_err = cancel_err = read_err = None

    def fetch_positions(self, syms=None):
        if self.read_err is not None:
            raise self.read_err
        return super().fetch_positions(syms)

    def create_order(self, sym, typ, side, amount, price=None, params={}):
        p = self.positions.get(sym)
        if params.get("reduceOnly") and "stopLossPrice" not in params and "takeProfitPrice" not in params and p \
                and side == ("buy" if p["side"] == "long" else "sell"):
            self.calls.append(("create_order", sym, typ, side, amount, dict(params)))
            raise NOTHING_TO_REDUCE[self.name]                   # reduceOnly ters yondeki pozisyonu buyutemez
        return super().create_order(sym, typ, side, amount, price, params)

    def fetch_open_orders(self, sym, since=None, limit=None, params={}):
        if self.orders_err is not None:
            raise self.orders_err
        rows = super().fetch_open_orders(sym, since, limit, params)
        for r in rows:
            o = self.open_orders[r["id"]]
            r.update({k: o[k] for k in ("side", "reduceOnly", "stopLossPrice", "takeProfitPrice") if k in o})
            r["info"].update(o.get("info", {}))
        return rows

    def cancel_order(self, oid, sym=None, params={}):
        if self.cancel_err is not None:
            raise self.cancel_err
        super().cancel_order(oid, sym, params)

    def hand(self, side, qty, price=None):
        """Kullanicinin piyasa emri. Tek yonlu hesap: ters emir once pozisyonu kapatir, fazlasi ters yonde acar."""
        px, p, d = price or self.price, self.positions.get(PSYM), 1 if side == "buy" else -1
        have = 0.0 if p is None else p["contracts"] * (1 if p["side"] == "long" else -1)
        new = have + d * qty
        self._fill(side, qty, px)
        if abs(new) < 1e-9:
            self.positions.pop(PSYM)
            return
        entry = px if have * new <= 0 else p["entryPrice"] if have * d < 0 else (abs(have) * p["entryPrice"] + qty * px) / abs(new)
        self.positions[PSYM] = {"symbol": PSYM, "contracts": abs(new), "side": "long" if new > 0 else "short", "entryPrice": entry,
                                "markPrice": self.price, "marginMode": "isolated", "liquidationPrice": None}
        self._moved()

    def sent(self, n=0):
        return [c[1:5] if c[0] == "create_order" else c[1] for c in self.calls[n:] if c[0] in ("create_order", "cancel_order")]


class Own(Live):
    def start(self, name="binance", **kw):
        h, b, an = live_engine(HandExchange(name, **kw))
        t = h.eng.execute(an)
        self.assertIn(t.sl_order_id, b.ex.open_orders)
        self.sent0 = len(h.tg.sent)
        self.opening, self.closing = ("buy", "sell") if t.side == "long" else ("sell", "buy")
        self.monitor(h, 30)
        return h, b, t

    def users(self, b, side, qty=5.0, price=None):
        """Kullanici kendi islemini acar ve stopunu koyar."""
        ex = b.ex
        ex.hand(side, qty, price or ex.price)
        p = ex.positions[PSYM]
        ex.open_orders["benim"] = {"side": "sell" if side == "buy" else "buy", "reduceOnly": True,
                                   "stopLossPrice": round(ex.price * (0.9 if side == "buy" else 1.1), 2)}
        return dict(p), len(ex.calls)

    def away(self, b, t, sec=3600):
        """Telefon kapaliyken botun stopu calisir."""
        self.ahead += 60
        b.ex.trigger(t.sl_order_id)
        self.ahead += sec

    def losing(self, b, n=10 ** 6):
        """Sonraki n stop emri borsaya ulasir ama yaniti kaybolur."""
        real, left = b.ex.create_order, [n]

        def create(*a, **k):
            o = real(*a, **k)
            if "stopLossPrice" in a[5] and left[0] > 0:
                left[0] -= 1
                raise KOPTU
            return o
        return mock.patch.object(b.ex, "create_order", create)

    def assertUsers(self, h, b, mine):
        """Kullanicinin pozisyonu ve stopu aynen duruyor; botun borsada emri kalmadi, bot emir gondermedi."""
        was, n = mine
        self.assertEqual(b.ex.positions[PSYM], was)
        self.assertEqual(set(b.ex.open_orders), {"benim"})
        self.assertEqual([c for c in b.ex.calls[n:] if c[0] == "create_order"], [])
        self.assertEqual(self.rows(h), [])

    def restart(self, h, b):
        """Bot yeniden basladi: yeni motor ve yeni broker, ayni borsa ve veritabani."""
        _, new = broker(b.exname)
        new.ex, new.storage = b.ex, h.st
        h.eng = Engine(h.cfg, tg=h.tg, md=h.md, storage=h.st, broker=new)
        self.assertTrue(h.eng.reconcile())
        return new


class TestUsersPosition(Own):
    def test_opposite_side_keeps_the_users_stop(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                self.away(b, t)
                mine = self.users(b, self.closing)
                for _ in range(4):
                    self.monitor(h, 30)
                self.assertUsers(h, b, mine)
                self.assertAlmostEqual(h.st.closed_trades()[0].exit_price, t.sl, places=6)

    def test_same_side_is_not_adopted(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                self.away(b, t)
                mine = self.users(b, self.opening)
                self.monitor(h, 30)
                self.assertUsers(h, b, mine)
                x = h.st.closed_trades()[0]
                self.assertEqual((x.id, round(x.exit_price, 6)), (t.id, round(t.sl, 6)))
                self.assertIn("size ait", self.news(h))
                h.eng.reconcile()                                # coin kilitlenir: bot ustune islem acmaz
                self.assertEqual(h.st.get("blocked_symbols"), ["X/USDT"])
                for _ in range(4):
                    self.monitor(h, 90)
                self.assertUsers(h, b, mine)

    def test_restart_is_the_usual_way_to_find_out(self):
        """Telefon yeniden acildi: uzlastirma + izleme; coin 15 dk beklemeden, hemen kilitlenir."""
        h, b, t = self.start()
        self.away(b, t)
        mine = self.users(b, self.opening)
        e = Engine(h.cfg, tg=h.tg, md=h.md, storage=h.st, broker=b)
        self.assertTrue(e.reconcile())
        self.assertUsers(h, b, mine)
        self.assertGreaterEqual(time.time() - e._last_reconcile_try, 900)      # ana dongu hemen yeniden uzlastirir
        e.reconcile()
        self.assertEqual(h.st.get("blocked_symbols"), ["X/USDT"])

    def test_user_trades_the_coin_a_lot(self):
        """Yuzlerce dolum: botun kapanis kaydi ilk sayfada degil. Eksik kayda bakip kullanicinin pozisyonu sahiplenilmez."""
        for name, rounds in (("binance", 600), ("bybit", 120), ("okx", 120)):
            with self.subTest(name=name):
                h, b, t = self.start(name)
                before = 600 if name == "binance" else 0         # Binance en eskiden baslar: kapanistan ONCE cok dolum olsun
                for _ in range(before):
                    self.ahead += 2
                    b.ex.hand(self.opening, t.qty * 0.01)
                    b.ex.hand(self.closing, t.qty * 0.01)
                self.away(b, t, 5)
                for _ in range(rounds - before):
                    self.ahead += 20
                    b.ex.hand(self.opening, 1.0)
                    b.ex.hand(self.closing, 1.0)
                self.ahead += 5
                mine = self.users(b, self.opening)
                n = len(b.ex.fills)
                self.assertGreater(n, 1100 if name == "binance" else 200)
                for _ in range(12):
                    self.monitor(h, 90)
                self.assertUsers(h, b, mine)
                share = before * 0.01                            # cikis fiyati = botun islemindeki tum kapatmalarin ortalamasi
                self.assertAlmostEqual(h.st.closed_trades()[0].exit_price, (t.sl + share * b.ex.price) / (1 + share), places=6)

    def test_closed_and_reopened_by_hand(self):
        """Kullanici botun islemini elle kapatip kendisi acti: botun borsada kalan stopu silinir (yoksa onun islemini kapatirdi)."""
        for name in EXCHANGES:
            for side in ("opening", "closing"):
                with self.subTest(name=name, side=side):
                    h, b, t = self.start(name)
                    self.ahead += 600
                    b.ex.hand(self.closing, t.qty, b.ex.price * 1.01)
                    self.ahead += 5
                    mine = self.users(b, getattr(self, side))
                    self.assertIn(t.sl_order_id, b.ex.open_orders)
                    self.monitor(h, 90)
                    self.assertUsers(h, b, mine)
                    self.assertAlmostEqual(h.st.closed_trades()[0].exit_price, b.ex.price * 1.01, places=6)

    def test_reopened_with_the_same_size_and_price(self):
        """Kullanici botun kapanan isleminin aynisini acti (miktar, fiyat, istenirse stop fiyati): pozisyon ayni gorunur, ama botun
        stopu borsada yoktur."""
        for name in EXCHANGES:
            for same_stop in (False, True):
                with self.subTest(name=name, same_stop=same_stop):
                    h, b, t = self.start(name)
                    self.away(b, t)
                    mine = self.users(b, self.opening, t.qty, t.entry_price)
                    if same_stop:
                        b.ex.open_orders["benim"]["stopLossPrice"] = t.sl
                    for _ in range(3):
                        self.monitor(h, 90)
                    self.assertUsers(h, b, mine)
                    self.assertAlmostEqual(h.st.closed_trades()[0].exit_price, t.sl, places=6)

    def test_same_trade_reopened_just_before_the_bots_own_move(self):
        """Yukaridakinin en dar hali: stop bekcisinin sirasi gelmeden Supertrend cikisi ya da stop tasima ani geldi."""
        for name in EXCHANGES:
            for exits in (False, True):
                with self.subTest(name=name, exits=exits):
                    h, b, t = self.start(name)
                    self.away(b, t, 5)
                    mine = self.users(b, self.opening, t.qty, t.entry_price)
                    x = self.rows(h)[0]
                    if exits:
                        h.eng._close_now(x, "ST-DONUS", auto=True)
                    else:
                        with self.assertRaises(ExecutionError):
                            b.move_stop(x, t.sl + t.direction * 0.5)
                        self.assertEqual(b.ex.sent(mine[1]), [])
                        self.monitor(h, 90)
                    self.assertUsers(h, b, mine)

    def test_users_stop_survives_a_blank_list(self):
        """Botun stopu calisti, kullanici kendi islemini acti; borsa bir sure hicbir pozisyonu gostermiyor."""
        for name in EXCHANGES:
            for side in ("opening", "closing"):
                with self.subTest(name=name, side=side):
                    h, b, t = self.start(name)
                    self.away(b, t)
                    mine = self.users(b, getattr(self, side))
                    b.ex.blips = 10 ** 6
                    for _ in range(9):
                        self.monitor(h, 90)
                    self.assertEqual(self.rows(h), [])           # liste duzelmese de en gec 10 dk'da kayitta yazana uyulur
                    b.ex.blips = 0
                    self.monitor(h, 30)
                    self.assertUsers(h, b, mine)
                    self.assertAlmostEqual(h.st.closed_trades()[0].exit_price, t.sl, places=6)

    def test_one_order_that_closes_and_reverses(self):
        h, b, t = self.start()
        self.ahead += 600
        mine = self.users(b, self.closing, t.qty * 3)
        self.assertAlmostEqual(mine[0]["contracts"], t.qty * 2)
        self.monitor(h, 90)
        self.assertUsers(h, b, mine)

    def test_kapat_does_not_close_the_users_position(self):
        """Bot henuz fark etmemisken /kapat, acil durdurma ya da Supertrend cikisi: yalniz botun kaydi kapanir."""
        for name in EXCHANGES:
            for how in ("kapat", "acil", "donus"):
                with self.subTest(name=name, how=how):
                    h, b, t = self.start(name)
                    self.away(b, t)
                    mine = self.users(b, self.opening)
                    if how == "kapat":
                        self.assertTrue(h.eng.close_trade(t.id)[0])
                    elif how == "acil":
                        self.assertTrue(h.eng.emergency_stop(True)[0])
                    else:
                        h.eng._close_now(self.rows(h)[0], "ST-DONUS", auto=True)
                    self.assertUsers(h, b, mine)
                    self.assertEqual(h.st.closed_trades()[0].exit_reason, "SL")
                    self.assertAlmostEqual(h.st.closed_trades()[0].exit_price, t.sl, places=6)

    def test_no_stop_or_target_is_put_on_it(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                self.away(b, t)
                _, n = self.users(b, self.opening)
                for order in (b.move_stop, b.retarget_tp):
                    with self.assertRaises(ExecutionError):
                        order(t, t.sl * 1.001)
                self.assertEqual(b.ex.sent(n), [])

    def test_unsafe_entry_closed_by_the_user(self):
        """Kapatilamayan guvensiz giris (must_close): kullanici kendisi kapatip yeniden acarsa bot onunkini kapatmaz."""
        for same in (False, True):
            with self.subTest(same=same):
                h, b, t = self.start()
                t = self.rows(h)[0]
                t.meta["must_close"] = 1
                h.st.update_trade(t)
                b.ex.hand(self.closing, t.qty)
                self.ahead += 5
                mine = self.users(b, self.opening, *([t.qty, t.entry_price] if same else []))
                self.monitor(h, 20)
                self.assertUsers(h, b, mine)
                self.assertEqual(h.st.closed_trades()[0].exit_reason, "KORUMA")

    def test_forgotten_entry_is_not_mistaken_for_it(self):
        """Bot giris emrini gonderip tam o anda kapandi; kullanici pozisyonu kapatip kendi islemini acti."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, an = live_engine(HandExchange(name))
                with mock.patch.object(type(b), "_protect", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    h.eng.execute(an)
                self.sent0 = len(h.tg.sent)
                self.opening, self.closing = ("buy", "sell") if an.signal.side == "long" else ("sell", "buy")
                self.ahead += 900
                b.ex.hand(self.closing, b.ex.positions[PSYM]["contracts"])
                self.ahead += 60
                mine = self.users(b, self.opening, price=b.ex.price * 1.02)
                self.monitor(h, 30)
                self.assertUsers(h, b, mine)
                self.assertEqual(b.entries(), {})
                self.assertIn("bot dokunmadı", self.news(h))

    def test_forgotten_entry_with_an_incomplete_record(self):
        """Ayni anda kapanan bot; kullanici pozisyona ekleyip azaltti, ekleme kayda gec yansidi: bot vazgecmez, kayit gelince
        stopunu koyar."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, an = live_engine(HandExchange(name))
                with mock.patch.object(type(b), "_protect", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    h.eng.execute(an)
                self.sent0, qty = len(h.tg.sent), b.ex.positions[PSYM]["contracts"]
                side = ("buy", "sell") if an.signal.side == "long" else ("sell", "buy")
                self.ahead += 900
                b.ex.hand(side[0], qty)
                late = b.ex.fills.pop()
                self.ahead += 5
                b.ex.hand(side[1], qty * 1.2)
                self.monitor(h, 30)
                self.assertEqual((len(b.entries()), self.rows(h)), (1, []))
                b.ex.fills.append(late)
                self.monitor(h, 30)
                self.assertEqual(b.entries(), {})
                self.assertUntouched(h, b, self.rows(h)[0])

    def test_users_stop_on_a_forgotten_entry_stays(self):
        """Ayni anda kapanan bot stopunu koymus ama kaydedememis; kullanici stopsuz sanip kendi stopunu da koydu. Bot donunce
        yalniz kendi eski emrini siler."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, an = live_engine(HandExchange(name))
                with mock.patch.object(h.eng, "_record_open", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    h.eng.execute(an)
                old, = b.ex.open_orders
                b.ex.open_orders["benim"] = {"side": "sell", "reduceOnly": True, "stopLossPrice": 1.0}
                self.monitor(h, 600)
                t, = self.rows(h)
                self.assertNotEqual(t.sl_order_id, old)
                self.assertEqual(set(b.ex.open_orders), {t.sl_order_id, "benim"})


class TestSameTradeAgain(Own):
    """Botun islemi bitti ama bot bunu henuz goremedi; kullanici birebir aynisini (miktar, fiyat) yeniden acti. "Ayni gorunuyor"
    demek "botun" demek degildir: bot once dolumlara bakar, okuyamiyorsa bekler."""

    def exits(self, h):
        with self.assertRaises(ExecutionError):
            h.eng._close_now(self.rows(h)[0], "ST-DONUS", auto=True)

    def test_while_the_fills_cannot_be_read(self):
        for name in EXCHANGES:
            for how in ("stop", "elle", "donus"):
                with self.subTest(name=name, how=how):
                    h, b, t = self.start(name)
                    if how == "stop":
                        b.ex.trigger(t.sl_order_id)
                    elif how == "elle":
                        b.ex.hand(self.closing, t.qty)
                    else:                                        # botun cikisi gerceklesti, kaydi goremedi
                        with mock.patch.object(b, "_closing", return_value=(None, False)):
                            self.exits(h)
                    self.assertEqual(b.ex.positions, {})
                    b.ex.fill_err = KOPTU
                    self.monitor(h, 30)
                    self.ahead += 20
                    mine = self.users(b, self.opening, t.qty, t.entry_price)
                    for _ in range(4):
                        self.monitor(h, 60)
                        self.exits(h)
                    self.assertEqual((b.ex.sent(mine[1]), len(self.rows(h))), ([], 1))
                    self.assertEqual(self.news(h).count("Size ait olabilir"), 1)
                    b.ex.fill_err = None
                    self.monitor(h, 30)
                    self.assertUsers(h, b, mine)

    def test_the_bots_own_exit_was_not_confirmed(self):
        """Supertrend cikisi borsaya ulasti ama ag tam o anda koptu: bot pozisyonun kapandigini hic gormedi."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                real = b.ex.create_order

                def drop(*a, **k):
                    real(*a, **k)
                    b.ex.read_err = KOPTU
                    raise KOPTU
                with mock.patch.object(b.ex, "create_order", drop):
                    self.exits(h)
                self.assertEqual(b.ex.positions, {})
                mine = self.users(b, self.opening, t.qty, t.entry_price)
                b.ex.read_err = None
                self.monitor(h, 5)
                self.assertUsers(h, b, mine)

    def test_while_the_phone_was_off(self):
        """Kullanici botun islemini elle kapatip aynisini acti: botun borsada kalan stopu onun islemini kapatirdi."""
        for name in EXCHANGES:
            for restart in (False, True):
                with self.subTest(name=name, restart=restart):
                    h, b, t = self.start(name)
                    b.ex.hand(self.closing, t.qty, b.ex.price * 1.01)
                    self.ahead += 5 if restart else 3600
                    mine = self.users(b, self.opening, t.qty, t.entry_price)
                    self.assertIn(t.sl_order_id, b.ex.open_orders)
                    if restart:
                        self.restart(h, b)
                    self.monitor(h, 5)
                    self.assertUsers(h, b, mine)
                    self.assertAlmostEqual(h.st.closed_trades()[0].exit_price, b.ex.price * 1.01, places=6)

    def test_after_the_target_was_hit(self):
        """Hedefli islem: hedef calisti, kullanici bir dakika dolmadan aynisini acti. Onun pozisyonuna yeni hedef konmaz (dolumlar
        okunamiyorken de)."""
        for name, err in [(n, e) for n in EXCHANGES for e in (None, KOPTU)]:
            with self.subTest(name=name, err=err):
                cfg, b = broker(name)
                ex = b.ex = HandExchange(name)
                r = b.open_position("X/USDT", "long", plan(cfg, b), 1.5, 3.0)
                t = Trade(mode="live", exchange=name, symbol="X/USDT", side="long", qty=r["qty"], contract_size=1.0, opened_bar_ts=0,
                          entry_price=r["entry"], initial_sl=r["sl"], sl=r["sl"], tp=r["tp"], risk_usdt=1.0, opened_at=0,
                          notional_usdt=r["qty"] * r["entry"], sl_order_id=r["sl_order_id"], tp_order_id=r["tp_order_id"],
                          meta={"pos_ts": r["pos_ts"]})
                self.assertTrue(b.check(t).open)
                self.ahead += 20
                ex.reduce(price=ex.open_orders.pop(t.tp_order_id)["takeProfitPrice"])
                mine, n = self.users(b, "buy", t.qty, t.entry_price)
                self.ahead += 45
                if err:
                    ex.fill_err = err
                    self.assertTrue(b.check(t).open)
                    ex.fill_err = None
                st = b.check(t)
                self.assertEqual((st.open, st.exit_reason, st.foreign), (False, "TP", True))
                self.assertEqual((ex.positions[PSYM], set(ex.open_orders)), (mine, {"benim"}))
                self.assertEqual([c for c in ex.calls[n:] if c[0] == "create_order"], [])

    def test_the_bots_own_trade_waits_for_the_record(self):
        """Yeniden baslayan bot dolumlari okuyamiyor: islem kendisinin de olsa emir gondermez (stop yerinde), haber verir;
        kayit okununca cikis yapilir."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                self.restart(h, b)
                b.ex.fill_err = KOPTU
                for _ in range(5):
                    self.monitor(h, 60)
                    self.exits(h)
                self.assertUntouched(h, b, t)
                self.assertEqual((b.ex.closes(), self.news(h).count("doğrulanamadı")), ([], 1))
                b.ex.fill_err = None
                h.eng._close_now(self.rows(h)[0], "ST-DONUS", auto=True)
                self.assertClosed(h, b, t, b.ex.price)


class TestStillTheBots(Own):
    """Kullanici botun pozisyonuna ekler/azaltir: tek yonlu hesapta pozisyon TEK, yonetim botta kalir."""

    def test_added_or_reduced(self):
        for name in EXCHANGES:
            for share in (0.5, -0.4):
                with self.subTest(name=name, share=share):
                    h, b, t = self.start(name)
                    self.ahead += 300
                    b.ex.hand(self.opening if share > 0 else self.closing, t.qty * abs(share), b.ex.price * 1.01)
                    n = len(b.ex.calls)
                    self.monitor(h, 90)
                    self.assertUntouched(h, b, t)
                    self.assertEqual((b.ex.sent(n), self.news(h)), ([], ""))
                    with mock.patch.object(b, "_my_trades", side_effect=AssertionError("gereksiz istek")):
                        for _ in range(4):
                            self.monitor(h, 90)                  # neden bir kez anlasildi: her turda sorulmaz
                    b.ex.open_orders.clear()                     # stop bekcisi de calismaya devam eder
                    self.monitor(h, 90)
                    self.assertUntouched(h, b, self.rows(h)[0])
                    self.assertTrue(h.eng.close_trade(t.id)[0])
                    self.assertClosed(h, b, t)

    def test_changed_before_the_bot_could_see_it(self):
        """Bot tam giriste kapandi, kullanici pozisyonu yariya indirdi; bot donunce sahiplendi. Sonraki ekleme/azaltma, giris
        dolumu da sayildigi icin "islem kapandi" sanilmaz."""
        for name in EXCHANGES:
            for wait in (8, 600):
                with self.subTest(name=name, wait=wait):
                    h, b, an = live_engine(HandExchange(name))
                    with mock.patch.object(type(b), "_protect", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                        h.eng.execute(an)
                    self.sent0, half = len(h.tg.sent), b.ex.positions[PSYM]["contracts"] / 2
                    side = ("buy", "sell") if an.signal.side == "long" else ("sell", "buy")
                    self.ahead += wait
                    b.ex.hand(side[1], half)
                    self.ahead += 300
                    self.monitor(h, 30)
                    t, = self.rows(h)
                    self.assertAlmostEqual(t.qty, half)
                    b.ex.hand(side[0], half)
                    self.ahead += 5
                    b.ex.hand(side[1], half)
                    self.ahead += 3600                           # telefon bir sure kapali: donunce kayda yeniden bakilir
                    for _ in range(10):
                        self.monitor(h, 90)
                    self.assertUntouched(h, b, t)
                    self.assertEqual(self.news(h).count("Size ait olabilir"), 0)

    def test_position_seen_half_filled_at_entry(self):
        """Giriste pozisyon yarisi dolmusken okundu: sonradan buyumesi yabanci pozisyon sayilmaz."""
        h, b, t = self.start()
        t = self.rows(h)[0]
        t.qty *= 0.5
        h.st.update_trade(t)
        for _ in range(3):
            self.monitor(h, 90)
        self.assertUntouched(h, b, t)
        self.assertEqual(self.news(h), "")

    def test_change_without_any_fill_is_not_ignored_forever(self):
        """Borsa giris fiyatini kendisi degistirirse (dolum yok): 10 dk icinde yeniden botun sayilir, yonetim durmaz."""
        h, b, t = self.start()
        b.ex.positions[PSYM]["entryPrice"] *= 1.01
        b.ex.open_orders.clear()
        for _ in range(3):
            self.monitor(h, 90)
        self.assertEqual((b.ex.open_orders, len(self.rows(h))), ({}, 1))        # henuz emin degil: dokunmaz, haber verir
        self.assertIn("doğrulanamadı", self.news(h))
        for _ in range(6):
            self.monitor(h, 90)
        self.assertUntouched(h, b, self.rows(h)[0])


    def test_record_that_makes_no_sense(self):
        """Pozisyon hic degismedi ama dolumlar "kapandi" diyor ve gorunen pozisyonu aciklamiyor (eksik ya da bozuk kayit): bot
        bekler ve haber verir; duzelmezse kendi pozisyonunu birakmaz, stopu da yeniden koyar."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                b.ex.hand(self.closing, t.qty)
                b.ex.positions[PSYM] = {"symbol": PSYM, "contracts": t.qty, "side": t.side, "entryPrice": t.entry_price}
                b.ex.open_orders.clear()
                self.ahead += 3600
                for _ in range(4):
                    self.monitor(h, 90)
                self.assertEqual((len(self.rows(h)), b.ex.open_orders, b.ex.closes()), (1, {}, []))
                self.assertEqual(self.news(h).count("Size ait olabilir"), 1)
                for _ in range(5):
                    self.monitor(h, 90)
                self.assertUntouched(h, b, self.rows(h)[0])


    def test_each_doubt_has_its_own_time(self):
        """Kullanici ayni miktari ekleyip cikardi: miktar ayni, ortalama fiyat degisti (nedeni belirsiz, 10 dk beklenir). Tam o
        sirada bir dolum eksik gelirse "kapandi" gorunen kayda hemen uyulmaz, o da kendi suresini bekler."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                b.ex.hand(self.opening, t.qty, b.ex.price * 1.02)
                self.ahead += 5
                b.ex.hand(self.closing, t.qty)
                for _ in range(6):
                    self.monitor(h, 90)
                late = b.ex.fills.pop(1)
                for _ in range(3):
                    self.monitor(h, 90)
                self.assertUntouched(h, b, t)
                b.ex.fills.append(late)
                for _ in range(9):
                    self.monitor(h, 90)
                self.assertUntouched(h, b, t)
                n = len(b.ex.calls)
                b.move_stop(self.rows(h)[0], t.sl + t.direction * 0.5)               # yeniden botun: yonetim suruyor
                self.assertEqual(len(b.ex.sent(n)), 2)


class TestUnsure(Own):
    """Pozisyon degismis ama nedeni okunamiyor: ne sahiplen ne kapat; okununca karar ver."""

    def test_the_ten_minutes_start_again(self):
        """Suphe suresi yalniz kesintisiz suren suphede isler: kayit okunamadiysa, pozisyon listeden kaybolduysa ya da durum bir ara
        aciklandiysa bastan baslar."""
        h, b, t = self.start()
        now = b.ex.positions[PSYM]

        def whose(left, seen, err=None):
            pos = seen and dict(now, contracts=seen * t.qty)
            with mock.patch.object(b, "_replay", side_effect=err, return_value=(None, left * t.qty)):
                return b._whose(x, pos)
        for cut in ((1, 2, KOPTU), (1, None), (2, 2)):
            with self.subTest(cut=cut):
                x = self.rows(h)[0]
                self.assertIn("açıklamıyor", whose(1, 2)[1])
                self.ahead += 400
                whose(*cut)
                for sec in (0, 400):
                    self.ahead += sec
                    self.assertIn("açıklamıyor", whose(1, 3)[1])
                self.ahead += 201
                self.assertEqual(whose(1, 3), (None, None))

    def test_short_doubt_is_not_reported(self):
        """Dolum kaydi arada bir kisa sure okunamadi: her seferinde bastan sayilir, kullanici bosuna uyarilmaz."""
        h, b, t = self.start()
        for q in (1.0, 0.5):
            b.ex.hand(self.opening, t.qty * q)
            b.ex.fill_err = KOPTU
            self.monitor(h, 30)
            b.ex.fill_err = None
            self.monitor(h, 30)
            self.ahead += 3600
        self.assertEqual(self.news(h), "")
        self.assertNotIn("doubt_ts", self.rows(h)[0].meta)

    def test_more_fills_in_one_moment_than_a_page(self):
        """Kullanicinin tek buyuk emri ayni milisaniyede bir sayfadan cok parcada doldu: kayit tamamlanamaz, kanit sayilmaz."""
        for name, n in (("binance", 1200), ("bybit", 120), ("okx", 120)):
            with self.subTest(name=name):
                h, b, t = self.start(name)
                self.away(b, t)
                part, ts = dict(b.ex.fills[-1], side=self.closing, amount=0.01), b.ex.now()
                mine = self.users(b, self.closing, 0.01 * n)
                b.ex.fills[-1:] = [dict(part, timestamp=ts) for _ in range(n)]
                with self.assertRaises(ExecutionError):
                    b._replay(PSYM, t.side, b._since(t), t.qty)
                self.monitor(h, 30)
                self.assertEqual((b.ex.sent(mine[1]), len(self.rows(h)), b.ex.positions[PSYM]), ([], 1, mine[0]))

    def test_unreadable_or_late_fills(self):
        for name in EXCHANGES:
            for late in (False, True):
                with self.subTest(name=name, late=late):
                    h, b, t = self.start(name)
                    self.away(b, t)
                    mine = self.users(b, self.opening)
                    if late:
                        hold, b.ex.fills = b.ex.fills[1:], b.ex.fills[:1]
                    else:
                        b.ex.fill_err = KOPTU
                    h.eng.manage_trailing(self.rows(h)[0], mock.Mock(st_dir=-t.direction, st_line=1.0, bar_ts=t.opened_bar_ts + 1))
                    for _ in range(5):
                        self.monitor(h, 30)
                    self.assertEqual(b.ex.sent(mine[1]), [])
                    self.assertEqual((b.ex.positions[PSYM], len(self.rows(h))), (mine[0], 1))
                    self.assertEqual(self.news(h).count("Size ait olabilir"), 1)
                    if late:
                        b.ex.fills += hold
                    b.ex.fill_err = None
                    self.monitor(h, 30)
                    self.assertUsers(h, b, mine)

    def test_record_that_does_not_explain_the_position(self):
        """Kullanici botun islemine ekleyip azaltti, ekleme kayda gec yansidi: eldeki dolumlar "kapandi" der ama gorunen
        pozisyonu aciklamaz (o sirada liste bos gelse de). Islem acik, stop yerinde kalir."""
        for name in EXCHANGES:
            for blank in (False, True):
                with self.subTest(name=name, blank=blank):
                    h, b, t = self.start(name)
                    b.ex.hand(self.opening, t.qty)
                    late = b.ex.fills.pop()
                    self.ahead += 5
                    b.ex.hand(self.closing, t.qty * 1.2)
                    n, b.ex.blips = len(b.ex.calls), 10 ** 6 if blank else 0
                    for _ in range(4):
                        self.monitor(h, 60)
                        self.assertUntouched(h, b, t)
                    self.assertEqual(self.news(h).count("göstermiyor" if blank else "Size ait olabilir"), 1)
                    b.ex.fills.append(late)
                    b.ex.blips = 0
                    for _ in range(3):
                        self.monitor(h, 60)
                    self.assertUntouched(h, b, t)
                    self.assertEqual(b.ex.sent(n), [])
                    self.assertTrue(h.eng.close_trade(t.id)[0])
                    self.assertClosed(h, b, t)

    def test_exit_price_waits_for_the_whole_record(self):
        """Kullanici azaltti ve ekledi, eklemenin dolumu gecikti; /kapat pozisyonu kapatir, fiyat kayit tamamlaninca yazilir."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                b.ex.hand(self.closing, t.qty * 0.5, b.ex.price * 1.1)
                self.ahead += 5
                b.ex.hand(self.opening, t.qty)
                late = b.ex.fills.pop()
                self.ahead += 5
                self.assertFalse(h.eng.close_trade(t.id)[0])
                self.assertEqual((b.ex.positions, len(b.ex.closes()), len(self.rows(h))), ({}, 1, 1))
                b.ex.fills.append(late)
                self.monitor(h, 30)
                self.assertClosed(h, b, t, b.ex.price * (0.5 * 1.1 + 1.5) / 2)

    def test_deleted_stop_is_restored_even_if_the_fills_cannot_be_read(self):
        """Pozisyon hic degismemis, stop borsadan silinmis: dolum kaydi beklenmeden yeniden konur (yeniden baslatmada da)."""
        for name in EXCHANGES:
            for restart in (False, True):
                with self.subTest(name=name, restart=restart):
                    h, b, t = self.start(name)
                    b.ex.open_orders.clear()
                    b.ex.fill_err = KOPTU
                    if restart:
                        self.restart(h, b)
                    self.monitor(h, 90)
                    self.assertUntouched(h, b, t)

    def test_blank_order_list_with_an_incomplete_record(self):
        """Bilinen bir pozisyon; dolum kaydinin eskisi eksik geldi ve emir listesi o an bos: stop "calismis" sayilmaz."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                b.ex.hand(self.opening, t.qty)
                self.ahead += 5
                b.ex.hand(self.closing, t.qty * 1.2)
                self.monitor(h, 90)                              # neden anlasildi: pozisyon botun
                late = b.ex.fills.pop(1)
                with mock.patch.object(b.ex, "fetch_open_orders", return_value=[]):
                    self.monitor(h, 90)
                self.assertUntouched(h, b, t)
                b.ex.fills.append(late)
                for _ in range(3):
                    self.monitor(h, 90)
                self.assertUntouched(h, b, t)
                self.assertEqual(len(b.ex.open_orders), 1)

    def test_exit_price_is_not_taken_from_the_users_fill(self):
        """Stopun dolumu gecikti, kullanicinin sonradan actigi ters islemin dolumu gorundu: onun fiyati cikis fiyati sanilmaz."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                self.away(b, t)
                late = b.ex.fills.pop()
                mine = self.users(b, self.closing, t.qty, b.ex.price * 1.05)
                for _ in range(3):
                    self.monitor(h, 90)
                self.assertEqual((len(self.rows(h)), b.ex.sent(mine[1])), (1, []))
                b.ex.fills.append(late)
                self.monitor(h, 30)
                self.assertUsers(h, b, mine)
                self.assertAlmostEqual(h.st.closed_trades()[0].exit_price, t.sl, places=6)

    def test_no_exit_order_while_the_opposite_side_is_open(self):
        """Kullanici ters yone dondu, kapanis kaydi henuz yok. O sirada gelen Supertrend cikisi emir gondermez."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                mine = self.users(b, self.closing, t.qty * 3)
                late = b.ex.fills.pop()
                for _ in range(9):
                    with self.assertRaises(ExecutionError):
                        h.eng._close_now(self.rows(h)[0], "ST-DONUS", auto=True)
                    self.monitor(h, 90)
                self.assertEqual((b.ex.sent(mine[1]), len(self.rows(h))), ([], 1))
                b.ex.fills.append(late)
                self.monitor(h, 30)
                self.assertUsers(h, b, mine)

    def test_unsafe_entry_is_not_closed_in_doubt(self):
        """Yukaridakinin guvensiz giris (must_close) hali: kapanis kaydi gelene kadar kapatma emri gonderilmez."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                x = self.rows(h)[0]
                x.meta["must_close"] = 1
                h.st.update_trade(x)
                mine = self.users(b, self.closing, t.qty * 3)
                late = b.ex.fills.pop()
                for _ in range(3):
                    self.monitor(h, 30)
                self.assertEqual((b.ex.sent(mine[1]), len(self.rows(h))), ([], 1))
                b.ex.fills.append(late)
                self.monitor(h, 30)
                self.assertUsers(h, b, mine)

    def test_time_stop_waits_in_doubt(self):
        """Sabit hedefli islemin suresi (MAX_HOLD_CANDLES) doldu ama gorunen pozisyonun kimin oldugu okunamiyor."""
        h, b, t = self.start()
        x = self.rows(h)[0]
        x.tp = t.entry_price * (2 if t.side == "long" else 0.5)
        h.st.update_trade(x)
        h.eng.cfg = dataclasses.replace(h.eng.cfg, max_hold_candles=1)
        b.ex.hand(self.opening, t.qty)
        b.ex.fill_err, n = KOPTU, len(b.ex.calls)
        self.monitor(h, 3 * 7200)
        self.assertEqual((b.ex.sent(n), len(self.rows(h))), ([], 1))
        self.assertIn("zaman stopu", self.news(h))
        b.ex.fill_err = None
        self.monitor(h, 30)
        self.assertEqual((self.rows(h), b.ex.positions), ([], {}))

    def test_the_user_can_still_close_it(self):
        """Okunamiyorken botun kendi cikisi bekler; kullanicinin /kapat'i calisir."""
        h, b, t = self.start()
        b.ex.hand(self.opening, t.qty)
        b.ex.fill_err = KOPTU
        with self.assertRaises(ExecutionError):
            h.eng._close_now(self.rows(h)[0], "ST-DONUS", auto=True)
        self.assertEqual(b.ex.closes(), [])
        h.eng.close_trade(t.id)
        self.assertEqual((len(b.ex.closes()), b.ex.positions), (1, {}))
        b.ex.fill_err = None
        self.monitor(h, 30)
        self.assertClosed(h, b, t)


class TestOrders(Own):
    """Bot yalniz kendi emirlerini siler."""
    ENTRY = {"side": "buy", "reduceOnly": False, "stopLossPrice": 120.0}

    def test_users_pending_entries_survive(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                cfg, b = broker(name)
                b.ex = HandExchange(name)
                b.ex.open_orders.update(benim=dict(self.ENTRY), yetim={"side": "sell", "reduceOnly": True, "stopLossPrice": 90.0})
                res = b.open_position("X/USDT", "long", plan(cfg, b), 1.5, 3.0)
                self.assertEqual(set(b.ex.open_orders), {"benim", res["sl_order_id"], res["tp_order_id"]})
                h, b, t = self.start(name)
                b.ex.open_orders["benim"] = dict(self.ENTRY)
                self.assertTrue(h.eng.close_trade(t.id)[0])
                self.assertEqual(set(b.ex.open_orders), {"benim"})

    def test_steady_watching_asks_for_nothing_more(self):
        """Kesintisiz izlenen, degismemis pozisyonda dolumlar sorulmaz (27 islem, 30 sn'de bir); emir listesi okunamasa da."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                with mock.patch.object(b.ex, "fetch_my_trades", wraps=b.ex.fetch_my_trades) as asked:
                    for err in (None, KOPTU):
                        b.ex.orders_err = err
                        for _ in range(6):
                            self.monitor(h, 30)
                self.assertEqual(asked.call_count, 0)

    def test_users_entry_order_is_not_taken_for_the_stop(self):
        h, b, t = self.start()
        b.ex.open_orders = {"benim": {"side": self.closing, "reduceOnly": False, "stopLossPrice": t.sl}}
        self.monitor(h, 90)
        self.assertEqual(len(b.ex.open_orders), 2)
        self.assertNotEqual(self.rows(h)[0].sl_order_id, "benim")

    def test_only_its_own_orders_go_when_the_trade_ends(self):
        """Numarasi bilinmese de botun koydugu emir silinir (or. stop konduktan sonra, kaydedilmeden kapanan bot); kullanicinin
        koruma emri coin bos olsa da kalir: numarasi rastgele "mb" ile baslasa ya da ayni uzunlukta olsa bile."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                field = "algoClOrdId" if name == "okx" else "clientOrderId"
                for oid, cid in (("yetim", "mb0123456789abcdef"), ("benim", "mbT58zmV3DSzMBQxc5tAJX"), ("benim2", ""),
                                 ("benim3", "web_0123456789abcd")):
                    b.ex.open_orders[oid] = {"side": self.closing, "reduceOnly": True, "stopLossPrice": 1.0, field: cid}
                self.assertTrue(h.eng.close_trade(t.id)[0])
                self.assertEqual(set(b.ex.open_orders), {"benim", "benim2", "benim3"})

    def test_users_stop_when_both_lists_say_empty(self):
        """Kullanicinin yeni pozisyonu listede gorunmuyor, dolumu da kayitta yok: "coin bos" sanilsa bile stopu silinmez."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                self.away(b, t)
                mine = self.users(b, self.closing)
                b.ex.fills.pop()
                b.ex.blips = 10 ** 6
                self.monitor(h, 30)
                self.assertUsers(h, b, mine)

    def test_own_stop_is_removed_even_if_the_list_fails(self):
        for err in (KOPTU, None):
            with self.subTest(err=err):
                h, b, t = self.start()
                b.ex.orders_err = err
                with mock.patch.object(b.ex, "fetch_open_orders", side_effect=err, return_value=[]):     # hata ya da bos liste
                    self.assertTrue(h.eng.close_trade(t.id)[0])
                self.assertEqual(b.ex.open_orders, {})

    def test_failed_cancel_is_not_forgotten(self):
        """Kapanista silinemeyen bot stopu, kullanicinin sonraki islemini kapatabilirdi: silinene kadar denenir."""
        h, b, t = self.start()
        b.ex.cancel_err = KOPTU
        self.assertTrue(h.eng.close_trade(t.id)[0])
        self.assertEqual(set(b.ex.open_orders), {t.sl_order_id})
        mine = self.users(b, self.opening)
        b.cleanup_orders(PSYM, ["77", "78"])
        with mock.patch.object(b.ex, "cancel_order", wraps=b.ex.cancel_order) as tries:
            self.monitor(h, 30)
        self.assertEqual(tries.call_count, 1)                    # ag yokken hepsi tek tek denenip izleme bekletilmez
        self.assertIn(t.sl_order_id, b.ex.open_orders)
        b.ex.cancel_err = None
        Engine(h.cfg, tg=h.tg, md=h.md, storage=h.st, broker=b).monitor()      # yeniden baslatmada da hatirlanir
        self.assertUsers(h, b, mine)
        n = len(b.ex.calls)
        self.monitor(h, 30)
        self.assertEqual(b.ex.sent(n), [])

    def test_lost_stop_goes_even_if_the_trade_ends_first(self):
        """Stop tasinirken yanit kayboldu (emir borsada, numarasi yok); hemen ardindan islem kapandi, emir listesi okunamiyor ve
        kullanici kendi islemini acti: o stop da silinir, yoksa kullanicinin islemini kapatirdi."""
        for name in EXCHANGES:
            with self.subTest(name=name):
                h, b, t = self.start(name)
                x = self.rows(h)[0]
                with self.losing(b), self.assertRaises(ccxt.NetworkError):
                    b.move_stop(x, t.sl + t.direction * 0.5)
                h.st.update_trade(x)
                self.assertEqual(len(b.ex.open_orders), 2)
                b.ex.orders_err = b.ex.cancel_err = KOPTU
                self.away(b, t, 5)
                mine = self.users(b, self.opening)
                self.monitor(h, 90)
                self.assertEqual((len(b.ex.open_orders), self.rows(h)), (2, []))
                b.ex.orders_err = b.ex.cancel_err = None
                self.monitor(h, 30)
                self.assertUsers(h, b, mine)
                self.assertIsNone(h.st.get(b.LEFT_KEY))

    def test_lost_tries_leave_exactly_one_stop(self):
        """Yaniti kaybolan stop emirleri: giriste, tasirken ve silinmis stop yeniden konurken. Sonunda tek stop kalir, o da
        kayittaki; kapatma da basarisiz olsa kayip denemeler ancak yeni stop konduktan sonra silinir."""
        for name in EXCHANGES:
            with self.subTest(name=name, when="giris"):
                h, b, an = live_engine(HandExchange(name))
                with self.losing(b, 1):
                    t = h.eng.execute(an)
                self.assertEqual(len(b.ex.open_orders), 2)
                self.monitor(h, 90)
                self.assertEqual(set(b.ex.open_orders), {self.rows(h)[0].sl_order_id})
            with self.subTest(name=name, when="tasima"):
                h, b, t = self.start(name)
                x = self.rows(h)[0]
                with self.losing(b), self.assertRaises(ccxt.NetworkError):
                    b.move_stop(x, t.sl + t.direction * 0.5)
                x.sl_order_id = b.move_stop(x, t.sl + t.direction * 0.5)
                self.assertEqual((set(b.ex.open_orders), "lost_ids" in x.meta), ({x.sl_order_id}, False))
            with self.subTest(name=name, when="yeniden kurma"):
                h, b, t = self.start(name)
                b.ex.open_orders.clear()
                b.ex.close_err = KOPTU
                with self.losing(b):
                    self.monitor(h, 90)
                self.assertEqual(len(b.ex.open_orders), 2)
                self.monitor(h, 90)
                self.assertEqual(set(b.ex.open_orders), {self.rows(h)[0].sl_order_id})

    def test_refused_stop_is_not_remembered(self):
        """Borsa emri acikca reddetti: ortada emir yok, silinecek numara da yazilmaz."""
        h, b, t = self.start()
        x = self.rows(h)[0]
        with mock.patch.object(b.ex, "create_order", side_effect=ccxt.ExchangeError("fiyat gecersiz")), self.assertRaises(ccxt.ExchangeError):
            b.move_stop(x, t.sl + t.direction * 0.5)
        self.assertNotIn("lost_ids", x.meta)

    def test_cancel_refused_by_the_exchange_is_final(self):
        h, b, t = self.start()
        b.ex.open_orders.clear()
        for err, left in ((ccxt.OrderNotFound("yok"), 0), (ccxt.ExchangeError("already triggered"), 0),
                          (ccxt.AuthenticationError("anahtar"), 1), (ccxt.RateLimitExceeded("yavas"), 1)):
            with self.subTest(err=type(err).__name__):
                b.ex.cancel_err = err
                b.cleanup_orders(PSYM, ["77"])
                self.assertEqual(len(h.st.get(b.LEFT_KEY, {})), left)
                b.ex.cancel_err = None
                b.drop_leftovers()
                self.assertEqual(h.st.get(b.LEFT_KEY, {}), {})

    def test_okx_two_way_account(self):
        """OKX cift yonlu hesap: kullanicinin ters yondeki pozisyonu ve emirleri ayni anda durabilir."""
        h, b, an = live_engine(HandExchange("okx"))
        self.assertIsNone(b._fetch_position(PSYM))
        b.ex.two_way = True                                      # sonradan degismis; bot tek yonluye ceviremez, durumu okur
        t = h.eng.execute(an)
        self.sent0 = len(h.tg.sent)
        other = "short" if t.side == "long" else "long"
        close = "buy" if other == "short" else "sell"
        b.ex.positions["ters"] = mine = {"symbol": PSYM, "contracts": 3.0, "side": other, "entryPrice": b.ex.price}
        b.ex.open_orders.update(
            benim={"side": close, "reduceOnly": False, "stopLossPrice": 1.0, "info": {"posSide": other}},
            giris={"side": "sell" if other == "short" else "buy", "reduceOnly": False, "info": {"posSide": other}})
        self.monitor(h, 90)
        self.assertEqual([x.id for x in self.rows(h)], [t.id])
        self.assertTrue(h.eng.close_trade(t.id)[0])
        self.assertEqual((b.ex.positions, set(b.ex.open_orders)), ({"ters": mine}, {"benim", "giris"}))
        b.ex.positions.clear()                                   # hic pozisyon yok: koruma emri yetimdir, giris emri degil
        b._clear_coin(PSYM)
        self.assertEqual(set(b.ex.open_orders), {"giris"})

    def test_okx_two_way_account_after_a_restart(self):
        """Acik islem varken yeniden baslayan bot hesabin cift yonlu oldugunu yine bilir: emirler dogru yone gider, kullanicinin
        ters yondeki islemi botunkiyle karismaz."""
        h, b, an = live_engine(HandExchange("okx"))
        ex, ex.two_way = b.ex, True
        t = h.eng.execute(an)
        self.sent0 = len(h.tg.sent)
        other, opening, closing = ("short", "sell", "buy") if t.side == "long" else ("long", "buy", "sell")
        ex.positions["ters"] = mine = {"symbol": PSYM, "contracts": 3.0, "side": other, "entryPrice": ex.price}
        ex.fills.append({"id": "k", "side": opening, "amount": 3.0, "price": ex.price * 1.1, "timestamp": ex.now() + 5, "kind": "Trade",
                         "info": {"posSide": other}})
        ex.open_orders = {"benim": {"side": closing, "reduceOnly": False, "stopLossPrice": 1.0, "info": {"posSide": other}}}
        self.ahead += 600
        _, new = broker("okx")
        new.ex, new.storage = ex, h.st
        e = Engine(h.cfg, tg=h.tg, md=h.md, storage=h.st, broker=new)
        self.assertTrue(e.reconcile())                           # silinmis stop yeniden konur
        self.assertUntouched(h, new, t)
        e._close_now(self.rows(h)[0], "ST-DONUS", auto=True)
        self.assertEqual((ex.positions, set(ex.open_orders), self.rows(h)), ({"ters": mine}, {"benim"}, []))
        self.assertAlmostEqual(h.st.closed_trades()[0].exit_price, ex.price, places=6)


class TestRecord(unittest.TestCase):
    """Dolum kaydindan: botun islemi bitti mi, coinde simdi ne acik olmali (+ ayni yon, - ters yon)?"""

    def test_what_should_be_open_now(self):
        for rows, closed, left in (
                ("+2", False, 2), ("+2 +1", False, 3), ("+2 -0.5", False, 1.5), ("+2 +1 -2", False, 1),
                ("+2 -2", True, 0), ("+2 -1 -1", True, 0), ("+2 +1 -3", True, 0),
                ("+2 -1.9985 -0.0015", True, 0),                 # kapanisin son kirintisi ayri dolum
                ("+2" + " +2 -2" * 1500, False, 2),              # kullanici ustune cok al-sat yapti: 2, toplam hacmin binde biri degil
                ("+2 -5", True, -3),                             # tek emirle ters yone donus
                ("+2 -2 +5", True, 5), ("+2 -2 +5 -8", True, -3), ("+2 -2 -1 +1", True, 0)):
            for side in ("long", "short"):
                with self.subTest(rows=rows, side=side):
                    plus, minus = ("buy", "sell") if side == "long" else ("sell", "buy")
                    fills = [{"side": plus if x[0] == "+" else minus, "amount": float(x[1:]), "price": 90.0, "timestamp": i + 1}
                             for i, x in enumerate(rows.split())]
                    done, now = LiveBroker._covered(fills[::-1], side, 0, 2.0)
                    self.assertEqual(done is not None, closed)
                    self.assertAlmostEqual(now, left)
                    if closed:
                        self.assertAlmostEqual(done[0], 90.0)

    def test_users_trade_just_before_the_entry(self):
        """Kullanici coindeki kendi islemini bot girmeden birkac saniye once kapatti: o dolum botun kapanisi sayilmaz."""
        rows = [{"side": s, "amount": 2.0, "price": 90.0, "timestamp": ts} for s, ts in (("sell", 98_000), ("buy", 100_000))]
        self.assertEqual(LiveBroker._covered(rows, "long", 100_000, 2.0), (None, 2.0))
        done, left = LiveBroker._covered(rows + [dict(rows[0], timestamp=100_001)], "long", 100_000, 2.0)
        self.assertEqual((done, left), ((90.0, 0.0), 0.0))


class TestRandom(Own):
    def test_bot_and_user_on_the_same_coin(self):
        """Rastgele: kullanici ekler, azaltir, kapatir, yeniden acar; stop calisir; ag/kayit bozulur. Botun islemi kapandiktan
        sonra kullanicinin pozisyonuna emir gonderilmez, stopu silinmez; ariza bitince botun kaydi dogru fiyatla kapanir."""
        seen = {"kullanici": 0, "bot": 0}
        for seed in range(60):
            name = EXCHANGES[seed % 3]
            with self.subTest(seed=seed, name=name):
                rnd = random.Random(seed)
                h, b, t = self.start(name)
                ex, exits, hold = b.ex, [], []
                ends = ["kapat", "ters", "stop"] if seed % 4 else []         # dortte birinde botun islemi hic kapanmaz
                for _ in range(20):
                    act = rnd.choice(["ekle", "azalt", "ac", "blip", "kayityok", "kayitvar", "gec", "iptalyok", "iptalvar",
                                      "bekle", "bekle"] + ends)
                    p, ours = ex.positions.get(PSYM), not exits
                    if act == "ekle" and p and ours:
                        ex.hand(self.opening, t.qty * rnd.uniform(0.1, 1), ex.price * rnd.uniform(0.95, 1.05))
                    elif act == "azalt" and p and ours:
                        ex.hand(self.closing, p["contracts"] * rnd.uniform(0.1, 0.8), ex.price * rnd.uniform(0.95, 1.05))
                    elif act in ("kapat", "ters") and p and ours:
                        ex.hand(self.closing, p["contracts"] * (1 if act == "kapat" else 2), ex.price * rnd.uniform(0.95, 1.05))
                        exits.append(1)
                    elif act == "stop" and p and ours and self.rows(h) and self.rows(h)[0].sl_order_id in ex.open_orders \
                            and abs(p["contracts"] - t.qty) < 1e-9:
                        ex.trigger(self.rows(h)[0].sl_order_id)
                        exits.append(1)
                    elif act == "ac" and not p and not ours:
                        self.ahead += 1
                        ex.hand(rnd.choice((self.opening, self.closing)), t.qty * rnd.uniform(0.2, 3), ex.price * rnd.uniform(0.95, 1.05))
                    elif act == "blip":
                        ex.blips = rnd.randint(1, 2)
                    elif act in ("kayityok", "kayitvar"):
                        ex.fill_err = KOPTU if act == "kayityok" else None
                    elif act in ("iptalyok", "iptalvar"):
                        ex.cancel_err = KOPTU if act == "iptalyok" else None
                    elif act == "gec" and len(ex.fills) > 1:
                        hold.append(ex.fills.pop())
                    if rnd.random() < 0.4:
                        ex.fills += hold
                        hold = []
                    if exits and PSYM in ex.positions:
                        ex.open_orders.setdefault("benim", {"side": "x", "reduceOnly": True, "stopLossPrice": 1.0})
                    was, n = dict(ex.positions.get(PSYM) or {}), len(ex.calls)
                    self.monitor(h, rnd.choice((5, 30, 30, 90)))
                    if exits:
                        self.assertEqual((ex.positions.get(PSYM) or {}, [c for c in ex.sent(n) if c == "benim" or isinstance(c, tuple)]),
                                         (was, []))
                    else:
                        self.assertEqual([x.id for x in self.rows(h)], [t.id])
                ex.blips, ex.fill_err, ex.cancel_err = 0, None, None
                ex.fills += hold
                for _ in range(8):
                    self.monitor(h, 90)
                if exits:
                    seen["kullanici"] += PSYM in ex.positions
                    x = next(x for x in h.st.closed_trades() if x.id == t.id)
                    done = b._replay(PSYM, t.side, b._since(t), t.qty)[0]
                    self.assertAlmostEqual(x.exit_price, done[0], places=6)
                    self.assertLessEqual(set(ex.open_orders), {"benim"})
                else:
                    seen["bot"] += 1
                    self.assertUntouched(h, b, t)
        self.assertGreater(min(seen.values()), 8, seen)          # iki durum da gercekten sinandi


class TestRealCcxt(unittest.TestCase):
    """Borsa belgelerindeki alanlarla, gercek ccxt okumasi: koruma emri mi, yeni pozisyon acan emir mi?"""
    MARKET = {"id": "XUSDT", "symbol": PSYM, "base": "X", "quote": "USDT", "settle": "USDT", "type": "swap", "swap": True,
              "spot": False, "contract": True, "linear": True, "inverse": False, "contractSize": 1.0, "active": True,
              "precision": {"amount": 0.001, "price": 0.01}, "limits": {}}

    @staticmethod
    def raw(name, reduce, **kw):
        if name == "binance":
            return {"algoId": 7, "clientAlgoId": "a", "algoType": "CONDITIONAL", "orderType": "STOP_MARKET", "symbol": "XUSDT",
                    "side": "SELL", "positionSide": "BOTH", "quantity": "1", "algoStatus": "NEW", "triggerPrice": "95.00",
                    "price": "0", "closePosition": False, "reduceOnly": reduce, "createTime": 1, "updateTime": 1, **kw}
        if name == "bybit":
            return {"orderId": "7", "orderLinkId": "", "symbol": "XUSDT", "side": "Sell", "orderType": "Market", "qty": "1",
                    "price": "0", "orderStatus": "Untriggered", "stopOrderType": "Stop", "triggerPrice": "95", "reduceOnly": reduce,
                    "closeOnTrigger": False, "createdTime": "1", "updatedTime": "1", **kw}
        return {"algoId": "7", "algoClOrdId": "", "instId": "XUSDT", "instType": "SWAP", "ordType": "conditional", "side": "sell",
                "posSide": "net", "sz": "1", "state": "live", "slTriggerPx": "95", "slOrdPx": "-1", "tpTriggerPx": "",
                "reduceOnly": str(reduce).lower(), "closeFraction": "", "cTime": "1", "uTime": "1", **kw}

    def read(self, name, raw, hedged=False):
        _, b = broker(name)
        b.ex, b.hedged = make_client(name, "swap", ExchangeKeys("k", "s", "p")), hedged
        b.ex.set_markets([dict(self.MARKET)])
        got = {"binance": [raw], "bybit": {"retCode": 0, "result": {"category": "linear", "list": [raw]}},
               "okx": {"code": "0", "data": [raw]}}[name]
        with mock.patch.object(b.ex, "request", lambda *a, **k: got):
            o, = b._open_triggers(PSYM)
        self.assertEqual((o["id"], b._order_trigger(o)), ("7", 95.0))
        return b._opens(o)

    def test_protective_or_opening(self):
        for name in EXCHANGES:
            with self.subTest(name=name):
                self.assertFalse(self.read(name, self.raw(name, True)))
                self.assertTrue(self.read(name, self.raw(name, False)))
        # uygulamadan "pozisyonun tamami" icin konan stop: reduceOnly yazmasa da korumadir
        self.assertFalse(self.read("binance", self.raw("binance", False, closePosition=True)))
        self.assertFalse(self.read("bybit", self.raw("bybit", False, closeOnTrigger=True)))
        self.assertFalse(self.read("okx", self.raw("okx", False, closeFraction="1")))
        # OKX cift yonlu hesapta reduceOnly alani anlamsiz: posSide + yon belirler
        self.assertFalse(self.read("okx", self.raw("okx", False, posSide="long"), hedged=True))
        self.assertTrue(self.read("okx", self.raw("okx", False, posSide="short"), hedged=True))


if __name__ == "__main__":
    unittest.main()

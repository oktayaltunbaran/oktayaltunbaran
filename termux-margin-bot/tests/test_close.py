"""P1 (docs/PANEL_ARGE_PROMPT.md v2): Telegram /kapat — pozisyon bazinda kapatma, analiz turu sirasinda
hemen islenen tek kullanimlik onay, mod filtresi, her zaman sonuc ozeti; panel ayni fonksiyonu kullanir."""
import time
import unittest
from unittest import mock

from bot import fmt
from bot.storage import Trade
from tests.test_supertrend import StHarness

SYMS = ("A/USDT", "B/USDT", "C/USDT")


def opened():
    h = StHarness(symbols=SYMS)
    h.eng.run_cycle()
    assert len(h.st.open_trades()) == 3
    return h


def cmd(h, text):
    h.eng.on_update({"message": {"chat": {"id": h.cfg.telegram_chat_id}, "text": text}})


def press_upd(h, data):
    return {"callback_query": {"id": "cb", "data": data,
                               "message": {"chat": {"id": h.cfg.telegram_chat_id}, "message_id": 7}}}


def press(h, data):
    h.eng.on_update(press_upd(h, data))


def menu(h):
    m = h.tg.sent[-1]
    return [r[0]["callback_data"] for r in m["buttons"]], [r[0]["text"] for r in m["buttons"]]


class TestCloseMenu(unittest.TestCase):
    def test_menu_lists_each_position_and_all(self):
        h = opened()
        cmd(h, "/kapat")
        datas, texts = menu(h)
        self.assertEqual(len(datas), 4)
        ids = {str(t.id) for t in h.st.open_trades()}
        self.assertEqual({d.split(":")[2] for d in datas[:3]}, ids)
        self.assertTrue(datas[3].endswith(":all"))
        self.assertTrue(all(len(d.encode()) <= 64 for d in datas))       # Telegram siniri
        self.assertTrue(any("A" in t for t in texts[:3]))
        self.assertIn("3", texts[3])

    def test_close_one_keeps_others_and_menu_stays_valid(self):
        h = opened()
        cmd(h, "/kapat")
        datas, _ = menu(h)
        press(h, datas[0])
        self.assertEqual(len(h.st.open_trades()), 2)
        press(h, datas[1])                                   # ayni menuden ikinci pozisyon
        self.assertEqual(len(h.st.open_trades()), 1)
        press(h, datas[0])                                   # ayni tusa tekrar: islem yok
        self.assertEqual(len(h.st.closed_trades()), 2)
        self.assertIn("zaten", h.tg.answers[-1][1])

    def test_close_all_summary_and_single_use(self):
        h = opened()
        cmd(h, "/kapat")
        datas, _ = menu(h)
        press(h, datas[3])
        self.assertEqual(h.st.open_trades(), [])
        net = sum(t.pnl_usdt for t in h.st.closed_trades())
        last = h.tg.texts()
        self.assertIn("3/3", last)
        self.assertIn(fmt.usd(net), last)                                # Turkce bicim (P4)
        self.assertTrue(any(mid == 7 for mid, _ in h.tg.edits))          # menu tuslari kaldirildi
        press(h, datas[3])
        self.assertEqual(len(h.st.closed_trades()), 3)

    def test_expiry_counts_from_press_and_close_runs_during_cycle(self):
        """Tur sirasinda gelen /kapat ve onay tusu bekletilmez (60 sn onayi tur yuzunden dolmaz)."""
        h = opened()
        queue = [{"message": {"chat": {"id": h.cfg.telegram_chat_id}, "text": "/kapat"}}]
        h.tg.get_updates = lambda timeout=0: [queue.pop(0)] if queue else []
        h.eng.poll_quick()                                   # analiz turunun icinden cagrilir
        self.assertEqual(h.eng._deferred, [])
        datas, _ = menu(h)
        queue.append(press_upd(h, datas[0]))
        h.eng.poll_quick()
        self.assertEqual(h.eng._deferred, [])
        self.assertEqual(len(h.st.open_trades()), 2)

    def test_mode_filter(self):
        h = opened()
        t = h.st.open_trades()[0]
        live = Trade(**{**t.__dict__, "id": None, "mode": "live", "symbol": "Z/USDT"})
        h.st.insert_trade(live)
        cmd(h, "/kapat")
        datas, texts = menu(h)
        self.assertEqual(len(datas), 4)                      # live pozisyon listelenmez
        self.assertFalse(any("Z/USDT" in x or x.startswith("Z ") for x in texts))
        self.assertIn("live", h.tg.sent[-1]["text"])         # ama varligi soylenir
        press(h, datas[3])
        self.assertEqual([x.symbol for x in h.st.open_trades()], ["Z/USDT"])

    def test_partial_failure_is_always_reported(self):
        h = opened()
        orig = h.broker.close_position

        def close(t):
            if t.symbol == "B/USDT":
                raise RuntimeError("borsa yanit vermedi")
            return orig(t)
        h.broker.close_position = close
        h.eng._last_err_notice = time.time()                 # genel hata bildirimi kisitli olsa bile
        cmd(h, "/kapat")
        datas, _ = menu(h)
        with mock.patch("bot.engine.log"):
            press(h, datas[3])
        txt = h.tg.texts()
        self.assertIn("2/3", txt)
        self.assertIn("B/USDT", txt)
        self.assertIn("borsa yanit vermedi", txt)
        self.assertEqual([x.symbol for x in h.st.open_trades()], ["B/USDT"])

    def test_no_positions(self):
        h = StHarness(symbols=SYMS)
        cmd(h, "/kapat")
        self.assertIn("Acik pozisyon yok", h.tg.sent[-1]["text"])
        self.assertIsNone(h.tg.sent[-1]["buttons"])

    def test_panel_close_all_uses_same_summary(self):
        h = opened()
        ok, msg = h.eng._run_command("close_all", {})
        self.assertTrue(ok)
        self.assertIn("3/3", msg)
        ok, msg = h.eng._run_command("close", {"trade_id": 999})
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()

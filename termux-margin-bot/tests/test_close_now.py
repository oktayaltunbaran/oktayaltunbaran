"""Anlik K/Z ile kapaninca gerceklesen K/Z ayni olsun (kullanici 24.12.2026: "anlik kar zarar farkli").
Gosterilen brut K/Z komisyon + cikis kaymasi icermiyordu; artik 'simdi kapatirsan net' ayni formulle."""
import unittest

from bot import views
from tests.test_close import cmd, opened


class TestCloseNow(unittest.TestCase):
    def test_net_matches_what_closing_realizes(self):
        h = opened()
        t = h.st.open_trades()[0]
        mark = h.broker.last_price(t.symbol)
        row = views.position_rows([t], h.broker.last_price, h.cfg.leverage,
                                  fee_rate=h.cfg.fee_rate, slip_pct=h.cfg.slippage_pct)[0]
        st = h.broker.close_position(t)                       # paper kapanis yolu (kayma)
        net, fees = h.broker.fee_for(t, st.exit_price)        # paper kapanis yolu (iki bacak komisyon)
        self.assertAlmostEqual(row["upnl_net"], net, places=9)
        self.assertAlmostEqual(row["upnl"], t.direction * (mark - t.entry_price) * t.base_qty)
        self.assertLess(row["upnl_net"], row["upnl"])         # maliyet hep dusulur
        margin = t.notional_usdt / h.cfg.leverage
        self.assertAlmostEqual(row["roi_pct"], row["upnl"] / margin * 100)
        self.assertAlmostEqual(row["roi_net_pct"], row["upnl_net"] / margin * 100)

    def test_no_price_no_numbers(self):
        h = opened()
        row = views.position_rows(h.st.open_trades()[:1], lambda s: None, h.cfg.leverage,
                                  fee_rate=h.cfg.fee_rate, slip_pct=h.cfg.slippage_pct)[0]
        self.assertIsNone(row["upnl_net"])
        self.assertIsNone(row["roi_pct"])

    def test_telegram_shows_net_and_roi(self):
        h = opened()
        cmd(h, "/pozisyon")
        txt = h.tg.texts()
        self.assertIn("Simdi kapatirsan", txt)
        self.assertIn("komisyon + kayma dahil", txt)
        self.assertIn("% ROI", txt)


if __name__ == "__main__":
    unittest.main()

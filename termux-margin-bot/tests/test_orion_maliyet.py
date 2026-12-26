"""Maliyet dokumu: tek islem ayristirmasi bot.risk.realized_pnl ile tutarli olmali."""
import unittest

from bot.risk import realized_pnl
from orion.lab import maliyet as M


class TestBreakdown(unittest.TestCase):
    def _case(self, side, reason):
        fr, slip, risk, q = 0.0006, 0.0005, 21.0, 3.0
        d = 1 if side == "long" else -1
        o = 100.0
        entry = o * (1 + d * slip)
        ex = 110.0 if side == "long" else 90.0
        if reason == "SL":
            sl = 95.0 if side == "long" else 105.0
            ex = sl * (1 - d * slip)
        pnl, _ = realized_pnl(side, entry, ex, q, fr)
        return M.breakdown(side, entry, ex, reason, pnl, -1.5, fr, slip, risk), pnl, entry, ex, q, o, risk

    def test_identity_gross_minus_costs_is_net(self):
        for side in ("long", "short"):
            for reason in ("SL", "ST-DONUS"):
                b, pnl, entry, ex, q, o, risk = self._case(side, reason)
                self.assertAlmostEqual(b["gross"] - b["fee"] - b["slip"] - b["funding"], b["net"], places=9)
                self.assertAlmostEqual(b["fee"] * risk, 0.0006 * (entry + ex) * q, places=6)
                self.assertAlmostEqual(b["funding"], 1.5 / risk)       # -1,5 $ funding = maliyet
                if reason == "SL":
                    self.assertEqual(b["miss"], 0.0)
                    self.assertGreater(b["slip"] * risk, abs(entry - o) * q)   # giris + cikis kaymasi
                else:
                    self.assertAlmostEqual(b["slip"] * risk, abs(entry - o) * q, places=6)
                    self.assertAlmostEqual(b["miss"] * risk, ex * 0.0005 * q, places=6)

    def test_gross_is_price_move(self):
        b, pnl, entry, ex, q, o, risk = self._case("long", "ST-DONUS")
        self.assertAlmostEqual(b["gross"] * risk, (ex - o) * q, places=6)

    def test_fee_scenarios(self):
        rows = [dict(gross=1.0, fee=0.1, slip=0.05, funding=0.01, net=0.84, miss=0.02, notional=100.0,
                     reason="ST-DONUS")]
        m = M.summarize(rows, 0.0006)
        self.assertAlmostEqual(m["net_fixed"], 0.82)
        self.assertAlmostEqual(m["fees"][0.0002], 0.82 + 0.1 - 100.0 * 0.0002)


if __name__ == "__main__":
    unittest.main()

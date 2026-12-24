"""G2 hizli giris (docs/orion/TETIK_PROMPT.md; kullanici 24.12.2026: "hizli girisi paper modda kur")."""
import unittest

from bot import views
from tests.test_supertrend import StHarness

SYMS = ("A/USDT", "B/USDT", "C/USDT")


def plan_row(close, trig, sl, waiting=(), atr=0.0):
    return {"close": close, "atr": atr, "signal": None,
            "plan": {"side": "long", "trigger": trig, "sl": sl, "waiting_for": list(waiting)}}


def armed_live(sym="C/USDT"):
    return {sym: plan_row(100.0, 101.0, 97.0)}


def recorder(h):
    ev = []
    an0, hs0 = h.eng.analyze_symbol, h.eng.handle_signal

    def an(sym, *a, **k):
        if not k.get("record_oi"):
            ev.append(("tara", sym))
        return an0(sym, *a, **k)

    def hs(a, *x):
        ev.append(("ac", a.symbol))
        return hs0(a, *x)
    h.eng.analyze_symbol, h.eng.handle_signal = an, hs
    return ev


class TestArmed(unittest.TestCase):
    def test_rule_matches_watch_card(self):
        cfg = StHarness().cfg
        a = {"NEAR/USDT": plan_row(100, 100.5, 97), "FAR/USDT": plan_row(100, 104, 101),
             "EMA/USDT": plan_row(100, 100.1, 97, waiting=["Fiyat EMA200'un ustune gecmeli"]),
             "WIDE/USDT": plan_row(100, 100.2, 80), "SIG/USDT": {**plan_row(100, 100, 97), "signal": {"side": "long"}},
             "NOPLAN/USDT": {"close": 1, "plan": None}}
        self.assertEqual(views.armed_symbols(a, cfg, 10), ["NEAR/USDT", "FAR/USDT"])
        self.assertEqual(views.armed_symbols(a, cfg, 1), ["NEAR/USDT"])


class TestFastEntry(unittest.TestCase):
    def test_armed_coin_scanned_and_opened_first(self):
        h = StHarness(symbols=SYMS, fast_entry=True)
        h.eng.live = {**h.eng.live, "analyses": armed_live("C/USDT")}
        ev = recorder(h)
        h.eng.run_cycle()
        self.assertEqual(ev[:3], [("tara", "C/USDT"), ("ac", "C/USDT"), ("tara", "A/USDT")])
        self.assertEqual(sorted(s for k, s in ev if k == "ac"), sorted(SYMS))
        self.assertEqual(len(h.st.open_trades()), 3)

    def test_off_by_default_keeps_old_order(self):
        h = StHarness(symbols=SYMS)
        self.assertFalse(h.cfg.fast_entry)
        h.eng.live = {**h.eng.live, "analyses": armed_live("C/USDT")}
        ev = recorder(h)
        h.eng.run_cycle()
        self.assertEqual([s for k, s in ev if k == "tara"], list(SYMS))
        self.assertTrue(all(k == "tara" for k, _ in ev[:3]))      # hepsi taranir, sonra acilir

    def test_fast_pass_respects_slots(self):
        h = StHarness(symbols=SYMS, fast_entry=True, max_open_positions=1)
        h.eng.live = {**h.eng.live, "analyses": armed_live("C/USDT")}
        ev = recorder(h)
        h.eng.run_cycle()
        self.assertEqual([s for k, s in ev if k == "ac"], ["C/USDT"])
        self.assertEqual([t.symbol for t in h.st.open_trades()], ["C/USDT"])

    def test_never_in_live_mode_or_without_scan(self):
        h = StHarness(symbols=SYMS, fast_entry=True)
        h.eng.live = {**h.eng.live, "analyses": armed_live("C/USDT")}
        self.assertEqual(h.eng._fast_first(list(SYMS)), (["C/USDT", "A/USDT", "B/USDT"], 1))
        h.cfg.mode = "live"
        try:
            self.assertEqual(h.eng._fast_first(list(SYMS)), (list(SYMS), 0))
        finally:
            h.cfg.mode = "paper"
        h.eng.live = {**h.eng.live, "analyses": {}}               # yeniden baslatma: tarama yok
        self.assertEqual(h.eng._fast_first(list(SYMS)), (list(SYMS), 0))

    def test_setting_validated(self):
        from bot.config import ConfigError
        h = StHarness()
        h.cfg.fast_entry_n = 3
        with self.assertRaisesRegex(ConfigError, "FAST_ENTRY_N"):
            h.cfg.validate()


if __name__ == "__main__":
    unittest.main()

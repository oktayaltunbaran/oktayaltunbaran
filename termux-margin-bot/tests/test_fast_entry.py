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
             "EMA/USDT": plan_row(100, 100.1, 97, waiting=["Fiyat EMA200'ün ustune geçmeli"]),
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


class TestVolumePriority(unittest.TestCase):
    """Kullanici 24.12.2026: "hizli giris grubunu 70 yapalim, en hacimli olanlara giris onceligi versin"."""

    def rows(self, h, vols):
        from types import SimpleNamespace as NS
        h.eng.venues.rows = [NS(symbol=s, total_volume=v) for s, v in vols.items()]

    def test_fast_group_scanned_by_volume(self):
        h = StHarness(symbols=SYMS, fast_entry=True, entry_priority="hacim")
        h.eng.live = {**h.eng.live, "analyses": {"A/USDT": plan_row(100.0, 100.5, 97.0),
                                                   "C/USDT": plan_row(100.0, 102.0, 99.0)}}
        self.rows(h, {"A/USDT": 1e6, "B/USDT": 5e9, "C/USDT": 9e8})
        self.assertEqual(h.eng._fast_first(list(SYMS)), (["C/USDT", "A/USDT", "B/USDT"], 2))
        h.cfg.entry_priority = "adx"                                   # eski: tetige en yakin once
        self.assertEqual(h.eng._fast_first(list(SYMS)), (["A/USDT", "C/USDT", "B/USDT"], 2))

    def test_open_order_by_volume_when_slots_short(self):
        h = StHarness(symbols=SYMS, max_open_positions=1, entry_priority="hacim")
        self.rows(h, {"A/USDT": 1e6, "B/USDT": 5e9, "C/USDT": 9e8})
        h.eng.run_cycle()
        self.assertEqual([t.symbol for t in h.st.open_trades()], ["B/USDT"])

    def test_default_adx_and_validation(self):
        from bot.config import ConfigError, Settings
        self.assertEqual(Settings().entry_priority, "adx")
        h = StHarness()
        h.cfg.entry_priority = "rastgele"
        with self.assertRaisesRegex(ConfigError, "ENTRY_PRIORITY"):
            h.cfg.validate()

    def test_ayar_command(self):
        import io
        import shutil
        from contextlib import redirect_stdout
        from bot.__main__ import cmd_set
        from bot.config import load_settings
        from tests.test_volume_universe import env_with
        d = env_with()
        self.addCleanup(shutil.rmtree, d)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cmd_set(["FAST_ENTRY_N=70", "ENTRY_PRIORITY=hacim"], base=d), 0)
        s = load_settings(d / ".env")
        self.assertEqual((s.fast_entry_n, s.entry_priority), (70, "hacim"))


if __name__ == "__main__":
    unittest.main()

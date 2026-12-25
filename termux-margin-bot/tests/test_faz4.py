"""Faz 4 (docs/YONETICI_PROMPT.md M2, M4): tur icinde izleme, kapatma aninda kacan stop, modullere ayrilan motor."""
import ast
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from bot.engine import Engine
from bot.execution import LockedBroker, PaperBroker
from tests.helpers import TF
from tests.test_supertrend import StHarness

ROOT = Path(__file__).resolve().parent.parent
MIN = 60_000
SYMS = tuple(f"{c}/USDT" for c in "ABCDEFGHIJKL")


class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t


class TestMonitorInsideCycle(unittest.TestCase):
    def cycle(self, h, step=10.0):
        """Her coin `step` sn surer; izleme anlarini dondurur."""
        k, seen = Clock(), []
        orig = h.eng.analyze_symbol

        def slow(sym, **kw):
            k.t += step
            return orig(sym, **kw)
        with mock.patch("time.time", k), mock.patch.object(h.eng, "analyze_symbol", slow), \
                mock.patch.object(h.eng, "monitor", lambda: seen.append(k.t)):
            h.eng.last_monitor = start = k.t
            h.eng.run_cycle()
        return start, seen, k.t

    def test_gap_never_exceeds_interval_plus_one_coin(self):
        h = StHarness(symbols=SYMS, max_open_positions=1)
        start, seen, end = self.cycle(h)
        self.assertGreaterEqual(len(seen), 3)
        marks = [start] + seen + [end]
        self.assertLessEqual(max(b - a for a, b in zip(marks, marks[1:])), h.cfg.monitor_interval_sec + 10)

    def test_not_more_often_than_interval(self):
        start, seen, _ = self.cycle(StHarness(symbols=SYMS, max_open_positions=1), step=1.0)
        self.assertEqual(seen, [])                             # 12 sn'lik tur: ek istek yok

    def test_runs_while_waiting_for_candles(self):
        h = StHarness()
        k, seen, n = Clock(), [], [0]

        def wait(fs, timeout):
            n[0] += 1
            k.t += 10
        fut = types.SimpleNamespace(done=lambda: n[0] >= 9)
        with mock.patch("time.time", k), mock.patch("concurrent.futures.wait", wait), \
                mock.patch.object(h.eng, "monitor", lambda: seen.append(k.t)):
            h.eng.last_monitor = k.t
            h.eng._wait_prefetch(fut)
        self.assertEqual(len(seen), 2)                         # 90 sn bekleme, 30 sn aralik

    def test_monitor_error_does_not_lose_the_signals(self):
        h = StHarness(symbols=SYMS[:3], max_open_positions=5)
        h.eng.last_monitor = 0.0
        with mock.patch.object(h.eng, "monitor", side_effect=RuntimeError("ag")), mock.patch("bot.engine.log"):
            h.eng.run_cycle()
        self.assertEqual(len(h.st.open_trades()), 3)

    def test_locked_vault_is_not_monitored(self):
        h = StHarness()
        h.eng.broker = LockedBroker(h.cfg)
        h.eng.last_monitor = 0.0
        with mock.patch.object(h.eng, "monitor") as m:
            h.eng.monitor_tick()
        m.assert_not_called()

    def test_paper_entries_are_not_delayed_by_monitoring(self):
        """Simulasyonda acilislar arasina izleme girmez (giris gecikmesi artmasin); canlida girer."""
        for live, want in ((False, 0), (True, 2)):
            h = StHarness(symbols=SYMS[:3], max_open_positions=5)
            seen = []
            cand = [h.eng.analyze_symbol(s) for s in SYMS[:3]]
            h.cfg.mode = "live" if live else "paper"
            with mock.patch.object(h.eng, "monitor_tick", lambda: seen.append(1)), \
                    mock.patch.object(h.eng, "handle_signal"):
                h.eng._open_candidates(cand)
            self.assertEqual(len(seen), want)

    def test_symbol_stopped_during_cycle_is_not_reopened_in_same_bar(self):
        h = StHarness()
        cand = h.eng.analyze_symbol("X/USDT")
        h.eng.execute(cand[0])
        h.eng.close_trade(h.st.open_trades()[0].id)            # aday listedeyken pozisyon kapandi
        h.eng._open_candidates([cand])
        self.assertEqual(h.st.open_trades(), [])
        self.assertEqual(h.st.conn.execute("SELECT action FROM signals ORDER BY id DESC LIMIT 1").fetchone()[0],
                         "skipped_just_closed")


class TestStopBeforePaperClose(unittest.TestCase):
    """Son izlemeden sonra stop calistiysa elle/trend kapanisi onu 'kurtaramaz'."""

    def opened(self):
        h = StHarness()
        h.eng.run_cycle()
        t = h.st.open_trades()[0]
        t.opened_at -= 5 * MIN
        h.st.update_trade(t)
        return h, t

    def hit(self, h, t, ago=2):
        now = int(time.time() * 1000) // MIN * MIN
        e = t.entry_price
        lo, hi = (t.sl * 0.999, e) if t.side == "long" else (e, t.sl * 1.001)
        h.md.minute_candles[t.symbol] = [[now - ago * MIN, e, hi, lo, e, 1], [now - (ago - 1) * MIN, e, e, e, e, 1]]

    def test_manual_close_reports_the_stop(self):
        h, t = self.opened()
        self.hit(h, t)
        ok, _ = h.eng.close_trade(t.id)
        c = h.st.closed_trades()[0]
        self.assertTrue(ok)
        self.assertEqual(c.exit_reason, "SL")
        self.assertAlmostEqual(c.exit_price, t.sl * (1 - t.direction * h.cfg.slippage_pct / 100))

    def test_trend_flip_reports_the_stop(self):
        h, t = self.opened()
        self.hit(h, t)
        an = types.SimpleNamespace(st_dir=-t.direction, st_line=1.0, bar_ts=t.opened_bar_ts + TF, atr=0.0, symbol=t.symbol)
        h.eng.manage_trailing(t, an)
        self.assertEqual(h.st.closed_trades()[0].exit_reason, "SL")

    def test_untouched_stop_closes_at_market(self):
        h, t = self.opened()
        h.eng.close_trade(t.id)
        c = h.st.closed_trades()[0]
        self.assertEqual(c.exit_reason, "MANUEL")
        self.assertAlmostEqual(c.exit_price, h.md.prices[t.symbol] * (1 - t.direction * h.cfg.slippage_pct / 100))

    def test_candle_error_never_blocks_closing(self):
        h, t = self.opened()
        with mock.patch.object(PaperBroker, "check", side_effect=RuntimeError("ag")) as m, mock.patch("bot.execution.log"):
            ok, _ = h.eng.close_trade(t.id)
        self.assertTrue(ok)
        self.assertEqual(m.call_count, 1)

    def test_missing_candles_do_not_loop(self):
        h, t = self.opened()
        with mock.patch.object(PaperBroker, "check", wraps=h.eng.broker.check) as m:
            h.eng.broker.close_position(t)
        self.assertLessEqual(m.call_count, 2)


class TestEngineModules(unittest.TestCase):
    FILES = ["engine"] + [f"engine_{n}" for n in ("cycle", "trades", "commands", "upkeep")]

    def test_no_member_silently_overrides_another(self):
        seen = {}
        for f in self.FILES:
            for cls in [n for n in ast.parse((ROOT / "bot" / f"{f}.py").read_text(encoding="utf-8")).body
                        if isinstance(n, ast.ClassDef)]:
                for m in cls.body:
                    if isinstance(m, ast.FunctionDef):
                        self.assertNotIn(m.name, seen, f"{f} ve {seen.get(m.name)}")
                        seen[m.name] = f
        self.assertGreater(len(seen), 90)

    def test_every_command_has_a_handler(self):
        from bot.engine import COMMANDS
        for name, _ in COMMANDS:
            self.assertTrue(callable(getattr(Engine, f"cmd_{name}", None)), name)


if __name__ == "__main__":
    unittest.main()

"""S3 servis bekcisi: yasam isareti (alive_ms), takilma bekcisi ve acilis bildirimi.

Gercek bekleme yok: saatler sahte, os._exit yerine enjekte edilen cikis fonksiyonu.
"""

import tempfile
import threading
import unittest
from pathlib import Path

from bot import watchdog as wd
from bot.config import ConfigError, load_settings
from tests.test_engine import Harness

BASE = "TELEGRAM_BOT_TOKEN=123456:" + "A" * 35 + "\nTELEGRAM_CHAT_ID=42\n"
MIN = 60_000
H = 3_600_000
TF2H = 2 * H


def write(text):
    d = Path(tempfile.mkdtemp())
    (d / ".env").write_text(text, encoding="utf-8")
    return d / ".env"


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class Exit(Exception):
    pass


class TestConfig(unittest.TestCase):
    def test_default_20(self):
        self.assertEqual(load_settings(write(BASE)).watchdog_min, 20)

    def test_allowed(self):
        for v in (0, 5, 60, 120):
            self.assertEqual(load_settings(write(BASE + f"WATCHDOG_MIN={v}\n")).watchdog_min, v)

    def test_rejected(self):
        for v in (1, 4, 121, -1):
            with self.assertRaises(ConfigError):
                load_settings(write(BASE + f"WATCHDOG_MIN={v}\n"))

    def test_env_example_has_key(self):
        ex = Path(__file__).resolve().parent.parent / ".env.example"
        self.assertIn("\nWATCHDOG_MIN=20\n", ex.read_text(encoding="utf-8"))


class TestWatchdog(unittest.TestCase):
    def make(self, minutes=20, supervised=True, notify_ok=True):
        self.clock = FakeClock()
        self.sent, self.exits = [], []

        def notify(text):
            if not notify_ok:
                raise RuntimeError("ag yok")
            self.sent.append(text)

        return wd.Watchdog(minutes, notify=notify, exit_fn=self.exits.append, clock=self.clock,
                           supervised=supervised)

    def test_no_alarm_while_progressing(self):
        w = self.make()
        for _ in range(100):  # 100 x 5 dk = 8+ saat, her 5 dk ilerleme var
            self.clock.t += 300
            w.beat()
            self.assertFalse(w.check())
        self.assertEqual((self.sent, self.exits), ([], []))

    def test_long_cycle_442s_is_not_stall(self):
        w = self.make()
        self.clock.t += 442  # telefonda olculen tur suresi, tur ici ilerleme olmasa bile
        self.assertFalse(w.check())
        self.clock.t += 19 * 60 - 442 - 1
        self.assertFalse(w.check())

    def test_stall_restarts(self):
        w = self.make()
        self.clock.t += 20 * 60
        self.assertTrue(w.check())
        self.assertEqual(self.exits, [1])
        self.assertEqual(len(self.sent), 1)
        self.assertIn("20 dk takildi, yeniden baslatiliyor", self.sent[0])
        self.assertFalse(w.check())  # cikis donmediyse (test) ikinci kez tetiklenmez
        self.assertEqual(self.exits, [1])

    def test_notify_failure_still_exits(self):
        w = self.make(notify_ok=False)
        self.clock.t += 25 * 60
        self.assertTrue(w.check())
        self.assertEqual(self.exits, [1])

    def test_notify_hang_does_not_block_exit(self):
        gate = threading.Event()
        exits = []
        clock = FakeClock()
        w = wd.Watchdog(20, notify=lambda t: gate.wait(5), exit_fn=exits.append, clock=clock,
                        supervised=True, notify_timeout=0.05)
        clock.t += 21 * 60
        self.assertTrue(w.check())
        gate.set()
        self.assertEqual(exits, [1])

    def test_disabled(self):
        w = self.make(minutes=0)
        self.assertFalse(w.enabled)
        self.clock.t += 10 * H
        self.assertFalse(w.check())
        self.assertIsNone(w.start())  # is parcacigi acilmaz
        self.assertEqual(self.exits, [])

    def test_foreground_warns_but_does_not_exit(self):
        w = self.make(supervised=False)
        self.clock.t += 20 * 60
        self.assertTrue(w.check())
        self.assertEqual(self.exits, [])
        self.assertIn("yeniden baslatilmadi", self.sent[0])
        self.assertFalse(w.check())  # tekrar uyarmak icin yeni bir tam pencere gerekir
        self.clock.t += 20 * 60
        self.assertTrue(w.check())
        self.assertEqual(len(self.sent), 2)

    def test_supervised_from_env(self):
        w = wd.Watchdog(20, env={"BOT_SUPERVISED": "1"})
        self.assertTrue(w.supervised)
        self.assertFalse(wd.Watchdog(20, env={}).supervised)

    def test_thread_start_stop(self):
        w = self.make()
        w.check_sec = 0.01
        th = w.start()
        self.assertTrue(th.daemon)
        w.stop()
        th.join(2)
        self.assertFalse(th.is_alive())
        self.assertEqual(self.exits, [])


class TestGapMessage(unittest.TestCase):
    def test_short_gap_silent(self):
        self.assertIsNone(wd.gap_message(10 * H, 10 * H + 14 * MIN, TF2H, "2h"))
        self.assertIsNone(wd.gap_message(None, 10 * H, TF2H, "2h"))
        self.assertIsNone(wd.gap_message(10 * H, 9 * H, TF2H, "2h"))  # saat geri gitti

    def test_long_gap(self):
        prev = 1_766_000_000_000 // TF2H * TF2H + 30 * MIN  # bir 2s mumun 30. dakikasi
        now = prev + 5 * H + 40 * MIN
        msg = wd.gap_message(prev, now, TF2H, "2h")
        self.assertIn("🔁 Bot yeniden basladi", msg)
        self.assertIn("yaklasik 5 sa 40 dk kapaliydi", msg)
        self.assertIn("bu arada kapanan 2s mum: 3", msg)  # +1,5s, +3,5s, +5,5s'te kapanis
        self.assertIn("kacirilan mumlarda yeni islem acilmadi; acik pozisyonlar kontrol ediliyor", msg)
        from datetime import datetime, timedelta, timezone
        hm = datetime.fromtimestamp(prev / 1000, timezone(timedelta(hours=3))).strftime("%H:%M")
        self.assertIn(f"son isaret {hm} TR saati", msg)

    def test_bar_count(self):
        self.assertEqual(wd.closed_bars_between(0, TF2H - 1, TF2H), 0)
        self.assertEqual(wd.closed_bars_between(0, TF2H, TF2H), 1)
        self.assertEqual(wd.closed_bars_between(TF2H - 1, TF2H + 1, TF2H), 1)
        self.assertEqual(wd.tf_label("15m"), "15dk")
        self.assertEqual(wd.tf_label("1d"), "1g")


class TestAliveMark(unittest.TestCase):
    def test_throttled(self):
        h = Harness()
        t = [1_000_000]
        m = wd.AliveMark(h.st, lambda: t[0])
        self.assertTrue(m.tick())
        self.assertEqual(h.st.get("alive_ms"), 1_000_000)
        for _ in range(59):
            t[0] += 1000
            self.assertFalse(m.tick())  # her coinde yazmaz
        self.assertEqual(h.st.get("alive_ms"), 1_000_000)
        t[0] += 1000
        self.assertTrue(m.tick())
        self.assertEqual(h.st.get("alive_ms"), 1_060_000)
        t[0] += 5
        self.assertTrue(m.tick(force=True))
        self.assertEqual(h.st.get("alive_ms"), 1_060_005)
        self.assertIsInstance(h.st.get("alive_ms"), int)

    def test_db_error_never_raises(self):
        class Bad:
            def set(self, k, v):
                raise RuntimeError("disk dolu")
        self.assertFalse(wd.AliveMark(Bad(), lambda: 1).tick())


class TestEngineWiring(unittest.TestCase):
    def setup(self):
        h = Harness()
        t = [1_766_000_000_000]
        h.eng.wall_ms = lambda: t[0]
        return h, t

    def test_progress_writes_alive_and_beats(self):
        h, t = self.setup()
        clock = FakeClock()
        h.eng.watchdog = wd.Watchdog(20, clock=clock, exit_fn=lambda c: None, supervised=True)
        clock.t += 19 * 60
        h.eng.poll_quick()  # tur ici / on-cekim beklerken ilerleme sayilir
        self.assertEqual(h.st.get("alive_ms"), t[0])
        clock.t += 19 * 60
        self.assertFalse(h.eng.watchdog.check())

    def test_run_cycle_beats_per_coin(self):
        h, _ = self.setup()
        beats = []
        h.eng.watchdog = type("W", (), {"beat": lambda self: beats.append(1)})()
        h.eng.run_cycle()
        self.assertGreaterEqual(len(beats), 1)

    def test_startup_notice_after_long_gap(self):
        h, t = self.setup()
        prev = t[0] - 3 * H - 5 * MIN
        h.st.set("alive_ms", prev)
        h.eng.startup_gap_notice(h.st.get("alive_ms"))
        msg = h.tg.sent[-1]
        self.assertIn("yaklasik 3 sa 5 dk kapaliydi", msg["text"])
        self.assertFalse(msg["silent"])
        self.assertEqual(h.st.get("alive_ms"), t[0])  # acilista isaret yenilenir

    def test_startup_no_notice_first_install_or_short(self):
        h, t = self.setup()
        h.eng.startup_gap_notice(None)
        h.st.set("alive_ms", t[0] - 5 * MIN)  # planli sv restart
        h.eng.startup_gap_notice(t[0] - 5 * MIN)
        self.assertEqual(h.tg.sent, [])

    def test_shutdown_mark(self):
        h, t = self.setup()
        h.eng.mark_alive()
        t[0] += 30_000  # 60 sn dolmadan kapanis: yine de yazilir
        h.eng.mark_alive(force=True)
        self.assertEqual(h.st.get("alive_ms"), t[0])


if __name__ == "__main__":
    unittest.main()

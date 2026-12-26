"""Denetim D3 (docs/DENETIM_PROMPT.md): Telegram kesintisi, sir ayiklama, ayar dosyasi, guncelleme, yedek, acilis."""
import contextlib
import io
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from bot import backup, logger, updater, vault
from bot import telegram_api as T
from bot.config import ConfigError, load_settings, parse_env_file
from tests.test_engine import Harness
from tests.test_updater import FakeRunner

BASE_ENV = "TELEGRAM_BOT_TOKEN=1:abc\nTELEGRAM_CHAT_ID=5\n"


class Resp:
    def __init__(self, status, data):
        self.status_code, self.data = status, data

    def json(self):
        return self.data


class Net:
    """Sahte Telegram ve sahte saat. down: istisna sinifi (ulasilamiyor) ya da None."""

    def __init__(self):
        self.t, self.down, self.calls, self.sent, self.updates, self.slept = 1_000_000.0, None, 0, [], [], 0.0
        self.status = None

    def sleep(self, s):
        self.t += s
        self.slept += s

    def post(self, url, json=None, timeout=None):
        self.calls += 1
        if self.down:
            self.t += 5
            raise self.down("yok")
        if self.status and "getUpdates" not in url:
            return self.status
        if url.endswith("getUpdates"):
            if json.get("offset") == -1:
                return Resp(200, {"ok": True, "result": self.updates[-1:]})
            return Resp(200, {"ok": True, "result": [u for u in self.updates if u["update_id"] >= json.get("offset", 0)]})
        self.sent.append(json)
        return Resp(200, {"ok": True, "result": {"message_id": len(self.sent)}})


class TestTelegramOutage(unittest.TestCase):
    def setUp(self):
        self.net = Net()
        for p in (mock.patch("time.time", lambda: self.net.t), mock.patch("time.sleep", self.net.sleep),
                  mock.patch.object(T, "log")):
            p.start()
            self.addCleanup(p.stop)
        self.tg = T.Telegram("1:x", 42, session=self.net)

    def test_outage_does_not_block_the_bot(self):
        """Onceden her yoklama ~20-90 sn bekliyordu: tur icinde coin basina bir kez, tarama saatlerce surerdi."""
        self.net.down = requests.ConnectTimeout
        t0 = self.net.t
        for _ in range(300):  # 300 coinlik turda coin aralarindaki yoklama
            self.tg.get_updates(timeout=0)
            self.net.t += 1
        self.assertLess(self.net.t - t0 - 300, 60)          # toplam bekleme
        self.assertLess(self.net.calls, 10)

    def test_main_loop_pace_when_down(self):
        self.net.down = requests.ConnectionError
        self.tg.get_updates(timeout=3)
        self.net.slept = 0
        self.tg.get_updates(timeout=3)
        self.assertEqual(self.net.slept, 3)                  # bosta donup islemciyi yormaz

    def test_messages_kept_and_delivered_with_time(self):
        self.net.down = requests.ConnectTimeout
        self.assertIsNone(self.tg.send("✅ Pozisyon açıldı A"))
        self.assertIsNone(self.tg.send("🟩 Pozisyon kapandı A"))
        self.assertEqual(self.net.calls, 1)                  # ikinci mesaj icin beklenmedi
        self.net.down = None
        self.net.t += 400
        self.tg.get_updates(timeout=0)
        self.assertEqual(len(self.net.sent), 1)              # birlestirildi
        txt = self.net.sent[0]["text"]
        self.assertLess(txt.index("açıldı A"), txt.index("kapandı A"))
        self.assertEqual(txt.count("Gecikmeli mesaj · 12.01 16:46"), 2)  # olayin zamani, gonderim zamani degil
        self.assertEqual(self.tg.send("yeni"), 2)
        self.assertEqual(self.net.sent[-1]["text"], "yeni")

    def test_buttons_survive_and_order_kept(self):
        self.net.down = requests.ConnectTimeout
        self.tg.send("a")
        self.tg.send("onay?", buttons=[[{"text": "AÇ", "callback_data": "approve:1"}]])
        self.tg.send("b", silent=True)
        self.net.down = None
        self.net.t += 400
        self.tg.send("c")
        self.assertEqual([m["text"].split("\n")[-1] for m in self.net.sent], ["a", "onay?", "b", "c"])
        self.assertIn("inline_keyboard", self.net.sent[1]["reply_markup"])
        self.assertEqual([m["disable_notification"] for m in self.net.sent], [False, False, True, False])

    def test_same_warning_not_piled_up_and_box_bounded(self):
        self.net.down = requests.ConnectTimeout
        for _ in range(50):
            self.tg.send("⚠️ Hata: ag")
            self.net.t += 600
        self.assertEqual(len(self.tg.outbox), 1)
        for i in range(T.Telegram.OUTBOX + 20):
            self.tg.send(f"mesaj {i}")
        self.assertEqual(len(self.tg.outbox), T.Telegram.OUTBOX)

    def test_rest_of_a_long_message_continues_after_cut(self):
        """Uzun mesajin ortasinda baglanti kesilirse giden parca tekrar gonderilmez, kalan kaybolmaz."""
        lines = [f"satir {i}" for i in range(900)]
        post = self.net.post

        def cut(url, json=None, timeout=None):
            if len(self.net.sent) == 1:
                raise requests.ConnectTimeout("kesildi")
            return post(url, json, timeout)
        with mock.patch.object(self.net, "post", cut):
            self.tg.send("\n".join(lines))
        self.net.t += 400
        self.tg.get_updates(timeout=0)
        got = "\n".join(m["text"] for m in self.net.sent)
        self.assertEqual([x for x in got.split("\n") if x.startswith("satir")], lines)

    def test_flood_limit_waits_without_blocking(self):
        self.net.status = Resp(429, {"ok": False, "parameters": {"retry_after": 90}})
        self.assertIsNone(self.tg.send("x"))
        self.assertEqual(self.net.slept, 0)
        self.net.status = None
        self.net.t += 60
        self.tg.get_updates(timeout=0)
        self.assertEqual(self.net.sent, [])                  # sure dolmadan denenmez
        self.net.t += 60
        self.tg.get_updates(timeout=0)
        self.assertEqual(len(self.net.sent), 1)

    def test_short_glitch_retried_at_once(self):
        post, n = self.net.post, []

        def flaky(url, json=None, timeout=None):
            n.append(1)
            if len(n) == 1:
                raise requests.ConnectionError("baglanti kapandi")
            return post(url, json, timeout)
        with mock.patch.object(self.net, "post", flaky):
            self.assertEqual(self.tg.send("x"), 1)

    def test_old_commands_skipped_even_if_network_comes_later(self):
        """Telefon acilisinda bot agdan once baslar: kapaliyken yazilmis /devam ag gelince calismamali."""
        self.net.updates = [{"update_id": 7, "message": {"text": "/devam"}}]
        self.net.down = requests.ConnectionError
        self.tg.skip_pending()
        self.net.down = None
        self.net.t += 400
        self.assertEqual(self.tg.get_updates(timeout=0), [])
        self.net.updates.append({"update_id": 8, "message": {"text": "/durum"}})
        self.assertEqual([u["update_id"] for u in self.tg.get_updates(timeout=0)], [8])

    def test_clock_set_back_does_not_silence_telegram(self):
        self.net.down = requests.ConnectTimeout
        self.tg.send("x")
        self.net.down = None
        self.net.t -= 86_400
        self.assertEqual(self.tg.send("y"), 2)               # 1 = saklanan mesaj

    def test_table_split_keeps_valid_html(self):
        text = "<b>Baslik</b>\n<pre>" + "\n".join(f"{i:04d} satir &lt; 5" for i in range(700)) + "</pre>\nson"
        parts = T.split_text(text)
        self.assertGreater(len(parts), 2)
        for p in parts:
            self.assertEqual(p.count("<pre>"), p.count("</pre>"))
            self.assertLessEqual(len(p), 4096)
        self.assertEqual("".join(T.plain(p) for p in parts).count("satir"), 700)


class TestSecretsStayOut(unittest.TestCase):
    KEY = "AbCdEf0123456789SECRET"

    def setUp(self):
        p = mock.patch.object(logger, "_SECRETS", [])
        p.start()
        self.addCleanup(p.stop)
        logger.register_secrets([self.KEY])

    def test_log_file_and_screen_with_traceback_are_scrubbed(self):
        root = logging.getLogger()
        before, level, d = list(root.handlers), root.level, Path(tempfile.mkdtemp())
        with mock.patch("sys.stderr", io.StringIO()) as screen:
            log = logger.setup_logging(d)
            try:
                raise RuntimeError(f"istek reddedildi: key={self.KEY} https://api.telegram.org/bot123456789:{'a' * 35}/x")
            except RuntimeError:
                log.exception("hata %s", self.KEY)
            finally:
                for h in list(root.handlers):
                    root.removeHandler(h)
                    h.close()
                root.handlers[:] = before
                root.setLevel(level)
        for out in ((d / "bot.log").read_text(encoding="utf-8"), screen.getvalue()):
            self.assertIn("RuntimeError", out)
            self.assertNotIn(self.KEY, out)
            self.assertNotIn("a" * 35, out)

    def test_telegram_panel_and_error_list(self):
        h = Harness()
        h.eng.notify_error("deneme", RuntimeError("apiKey " + self.KEY))
        h.eng.commands.put(item := {"action": "close", "args": {}, "event": __import__("threading").Event(), "result": None})
        with mock.patch.object(h.eng, "_run_command", lambda a, b: (False, "hata " + self.KEY)):
            h.eng.process_commands()
        self.assertIn("[gizli]", h.tg.texts())
        for where in (h.tg.texts(), json.dumps(h.eng.live["errors"]), json.dumps(item["result"])):
            self.assertNotIn(self.KEY, where)

    def test_panel_link_still_works(self):
        h = Harness()
        token = "panel-anahtari-0123456789"
        h.eng.dashboard = type("D", (), {"token": token, "url": "http://127.0.0.1:8765/?t=" + token})()
        logger.register_secrets([token])
        h.cmd("/panel")
        self.assertIn(token, h.tg.texts())


def env(text):
    p = Path(tempfile.mkdtemp()) / ".env"
    p.write_text(BASE_ENV + text, encoding="utf-8")
    return p


class TestConfigGaps(unittest.TestCase):
    def test_nan_cannot_switch_off_a_limit(self):
        for v in ("nan", "inf", "-inf"):
            with self.assertRaises(ConfigError):
                load_settings(env(f"MAX_DAILY_LOSS_USDT={v}\n"))

    def test_values_that_stop_or_break_the_bot(self):
        for line in ("MAX_CONSECUTIVE_LOSSES=0", "CONFIRM_TIMEOUT_MIN=0", "CANDLE_CLOSE_DELAY_SEC=-5",
                     "CANDLE_CLOSE_DELAY_SEC=3600", "FEE_RATE=-0.001", "SLIPPAGE_PCT=-1", "ATR_LEN=0", "RSI_LEN=0",
                     "UNIVERSE_REFRESH_MIN=0"):
            with self.assertRaises(ConfigError, msg=line):
                load_settings(env(line + "\n"))

    def test_coin_names_starting_with_vol_or_top(self):
        s = load_settings(env("SYMBOLS=VOLT/USDT,ETH/USDT\n"))
        self.assertEqual((s.auto_symbols, s.symbols), (False, ["VOLT/USDT", "ETH/USDT"]))
        s = load_settings(env("SYMBOLS=TOPS/USDT\n"))
        self.assertEqual((s.auto_symbols, s.symbols), (False, ["TOPS/USDT"]))
        s = load_settings(env("SYMBOLS=vol50\n"))
        self.assertEqual((s.auto_symbols, s.volume_symbols, s.volume_count), (True, True, 50))
        s = load_settings(env("SYMBOLS=TOP20\n"))
        self.assertEqual((s.auto_symbols, s.volume_symbols, s.universe_size), (True, False, 20))

    def test_quoted_value_with_comment(self):
        got = parse_env_file(env("A=\"deger\" # yorum\nB='x#y'\nC=z # not\nD=\"\n"))
        self.assertEqual([got[k] for k in "ABCD"], ["deger", "x#y", "z", '"'])


class TestEnvAndVault(unittest.TestCase):
    def test_exported_key_lines_are_blanked_too(self):
        p = env("export BINANCE_API_KEY=abcdef\nOKX_API_SECRET = gizli\n# BYBIT_API_KEY=aciklama\n")
        self.assertEqual(vault.scrub_env(p), 2)
        got = parse_env_file(p)
        self.assertEqual((got["BINANCE_API_KEY"], got["OKX_API_SECRET"]), ("", ""))
        self.assertIn("# BYBIT_API_KEY=aciklama", p.read_text())

    def test_env_update_validates_before_writing(self):
        from bot.__main__ import cmd_env_update
        p = env("MODE=live\n")                                # kasa/anahtar yok: yeni dosya dogrulamadan gecmez
        (p.parent / ".env.example").write_text("TELEGRAM_BOT_TOKEN=\nTELEGRAM_CHAT_ID=\nMODE=paper\nLEVERAGE=5\n")
        before = p.read_text()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cmd_env_update(base=p.parent), 3)
        self.assertIn("DEĞİŞMEDİ", out.getvalue())
        self.assertEqual(p.read_text(), before)
        self.assertEqual(sorted(x.name for x in p.parent.iterdir()), [".env", ".env.example"])


class TestBackupCommands(unittest.TestCase):
    PW = "uzun-yedek-parolasi-1"

    def setUp(self):
        self.base = env("").parent
        (self.base / "data").mkdir()
        (self.base / ".env").write_text(BASE_ENV + f"DATA_DIR={self.base / 'data'}\n")

    def test_restore_refused_while_bot_runs(self):
        import fcntl

        from bot.__main__ import cmd_restore
        backup.setup(self.base / "data", self.PW)
        f = backup.create(self.base / "data", self.base / ".env", self.base / "o")["path"]
        with open(self.base / "data" / "bot.lock", "a+") as running, contextlib.redirect_stdout(io.StringIO()) as out:
            fcntl.flock(running, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(cmd_restore([str(f)], ask=lambda _: self.PW, base=self.base), 3)
        self.assertIn("sv -w 30 down marginbot", out.getvalue())
        self.assertEqual([p for p in self.base.iterdir() if "eski" in p.name], [])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cmd_restore([str(f)], ask=lambda _: self.PW, base=self.base), 0)

    def test_broken_key_file_is_explained(self):
        from bot.__main__ import cmd_backup
        backup.key_path(self.base / "data").write_text("{yarim")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cmd_backup(["durum"], base=self.base, out_dir=self.base / "o"), 1)
        self.assertIn("yedek kur", out.getvalue())


class TestUnfinishedUpdate(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()) / "bot"
        (self.root / "tests").mkdir(parents=True)
        (self.root / "tests" / "smoke_list.txt").write_text("tests.test_a\n")
        (self.root / "usr" / "var" / "service" / "marginbot").mkdir(parents=True)

    def run_upd(self, runner):
        out = io.StringIO()
        rc = updater.guncelle(self.root, runner=runner, out=out, prefix=str(self.root / "usr"), which=lambda n: "/bin/" + n)
        return rc, out.getvalue().strip().splitlines()[-1]

    def test_red_update_is_not_reported_as_up_to_date(self):
        """Kod inip test kirmizi kalinca ikinci 'guncelle' "zaten guncel" diyordu; calisan bot ise eskiydi."""
        self.assertEqual(self.run_upd(FakeRunner(full_rc=1))[0], 1)
        same = dict(old="bbbbbbb2222", new="bbbbbbb2222", count="0")
        self.assertEqual(self.run_upd(FakeRunner(full_rc=1, **same))[0], 1)       # hala kirmizi
        rc, last = self.run_upd(r := FakeRunner(**same))
        self.assertIn("sv_restart", r.kinds())
        self.assertEqual((rc, last), (0, "GÜNCELLEME TAMAM: aaaaaaa -> bbbbbbb, 701 test OK, bot yeniden başladı"))
        self.assertIn("zaten güncel", self.run_upd(FakeRunner(**same))[1])        # bitti: isaret silindi

    def test_marker_cleared_without_a_service_too(self):
        (self.root / "usr" / "var" / "service" / "marginbot").rmdir()
        self.assertEqual(self.run_upd(FakeRunner())[0], 0)
        self.assertIn("zaten güncel", self.run_upd(FakeRunner(old="bbbbbbb2222", new="bbbbbbb2222"))[1])


class TestStartupCrash(unittest.TestCase):
    def test_told_once_and_no_tight_restart_loop(self):
        from bot import __main__ as M
        cfg = Harness().cfg
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        sent, slept = [], []

        class Tg:
            def __init__(self, *a):
                pass

            def send(self, text):
                sent.append(text)
        with mock.patch.object(M, "load_settings", lambda: cfg), mock.patch.object(M, "setup_logging"), \
                mock.patch.object(M, "acquire_lock", lambda p: True), mock.patch("bot.telegram_api.Telegram", Tg), \
                mock.patch("bot.engine.Engine", side_effect=RuntimeError("database disk image is malformed")), \
                mock.patch.object(M.time, "sleep", slept.append), mock.patch.dict(os.environ, {"BOT_SUPERVISED": "1"}), \
                self.assertLogs("bot", "ERROR") as logs:
            self.assertEqual([M.cmd_run(), M.cmd_run()], [1, 1])
        self.assertEqual(len(sent), 1)
        self.assertIn("malformed", sent[0])
        self.assertEqual(slept, [60, 60])
        self.assertIn("malformed", logs.output[0])


if __name__ == "__main__":
    unittest.main()

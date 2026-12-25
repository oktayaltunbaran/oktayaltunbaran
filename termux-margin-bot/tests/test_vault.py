"""Sifreli anahtar kasasi: kripto dogrulugu, kurcalama tespiti, CLI akislari,
kilitli canli mod, panelden kilit acma (parola denetim kaydina girmez), cekim izni reddi."""

import contextlib
import io
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path

from bot import engine as engine_mod
from bot import engine_trades, engine_upkeep
from bot import vault
from bot.__main__ import cmd_vault
from bot.config import ExchangeKeys
from bot.engine import Engine
from bot.execution import LockedBroker, VaultLocked
from tests.test_engine import Harness

PW = "dogru-parola-2026!"
K = ExchangeKeys("A" * 64, "S" * 64, "")


class TestCrypto(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "credentials.enc"

    def test_roundtrip_permissions_and_no_plaintext(self):
        vault.save(self.path, {"binance": K, "okx": ExchangeKeys("k" * 20, "s" * 20, "pp-okx")}, PW)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        raw = self.path.read_text()
        self.assertNotIn("AAAAAAAAAAAAAAAA", raw)
        self.assertNotIn("pp-okx", raw)
        keys = vault.load(self.path, PW)
        self.assertEqual(keys["binance"], K)
        self.assertEqual(keys["okx"].password, "pp-okx")
        # her kayitta yeni tuz ve nonce
        vault.save(self.path, {"binance": K}, PW)
        self.assertNotEqual(json.loads(raw)["nonce"], json.loads(self.path.read_text())["nonce"])

    def test_wrong_passphrase(self):
        vault.save(self.path, {"binance": K}, PW)
        with self.assertRaises(vault.WrongPassphrase):
            vault.load(self.path, PW + "x")

    def test_tampering_detected(self):
        vault.save(self.path, {"binance": K}, PW)
        blob = json.loads(self.path.read_text())
        ct = bytearray(vault._unb64(blob["ct"]))
        ct[5] ^= 1
        with self.assertRaises(vault.WrongPassphrase):
            vault.decrypt({**blob, "ct": vault._b64(bytes(ct))}, PW)
        # parametre degisikligi AAD'ye bagli -> acilmaz
        with self.assertRaises(vault.WrongPassphrase):
            vault.decrypt({**blob, "kdf": {**blob["kdf"], "r": 9}}, PW)
        # zayiflatma (dusurme saldirisi) reddedilir
        with self.assertRaises(vault.VaultError):
            vault.decrypt({**blob, "kdf": {**blob["kdf"], "n": 2 ** 10}}, PW)
        with self.assertRaises(vault.VaultError):
            vault.decrypt({**blob, "format": "baska"}, PW)
        with self.assertRaises(vault.VaultError):
            vault.decrypt({"format": vault.FORMAT, "v": 1}, PW)

    def test_weak_passphrase_and_empty_rejected(self):
        for bad in ("kisa", "aaaaaaaaaaaaaaaa", " bosluklu-parola-12 "):
            with self.assertRaises(vault.VaultError):
                vault.save(self.path, {"binance": K}, bad)
        with self.assertRaises(vault.VaultError):
            vault.save(self.path, {"binance": ExchangeKeys()}, PW)
        self.assertFalse(self.path.exists())

    def test_unlock_guard_backoff(self):
        g = vault.UnlockGuard()
        g.fail()
        g.fail()
        self.assertEqual(g.wait_seconds(), 0)
        g.fail()
        self.assertGreaterEqual(g.wait_seconds(), 29)
        g.fail()
        self.assertGreaterEqual(g.wait_seconds(), 59)
        g.ok()
        self.assertEqual(g.wait_seconds(), 0)

    def test_scrub_env(self):
        env = self.path.parent / ".env"
        env.write_text("MODE=live\nBINANCE_API_KEY=abc\n# OKX_API_SECRET=yorum\nOKX_API_PASSWORD=pp\nCMC_API_KEY=x\n")
        self.assertEqual(vault.scrub_env(env), 2)
        self.assertEqual(env.read_text(), "MODE=live\nBINANCE_API_KEY=\n# OKX_API_SECRET=yorum\nOKX_API_PASSWORD=\nCMC_API_KEY=x\n")


class TestCli(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        (self.base / ".env").write_text(f"DATA_DIR={self.base / 'data'}\nEXEC_EXCHANGE=binance\n"
                                        f"BINANCE_API_KEY={'B' * 64}\nBINANCE_API_SECRET={'C' * 64}\n")
        (self.base / ".env.bak").write_text(f"BINANCE_API_KEY={'B' * 64}\n")

    def run_cli(self, args, asks, inps=()):
        asks, inps = list(asks), list(inps)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cmd_vault(args, ask=lambda _p: asks.pop(0), inp=lambda _p: inps.pop(0), base=self.base)
        return rc, out.getvalue()

    def test_create_migrate_scrub_test_change_add_delete(self):
        rc, out = self.run_cli(["olustur"], [PW, PW], ["e"])
        self.assertEqual(rc, 0, out)
        self.assertNotIn("B" * 64, out)  # anahtar ekrana yazilmaz (maskeli)
        self.assertNotIn("B" * 20, (self.base / ".env").read_text())
        self.assertNotIn("B" * 20, (self.base / ".env.bak").read_text())
        path = self.base / "data" / "credentials.enc"
        self.assertEqual(vault.load(path, PW)["binance"].secret, "C" * 64)
        self.assertEqual(self.run_cli(["olustur"], [])[0], 1)  # ikinci kez olusturulmaz
        self.assertEqual(self.run_cli(["test"], ["yanlis-parola-xx"])[0], 1)
        rc, out = self.run_cli(["test"], [PW])
        self.assertIn("binance", out)
        new = "yeni-parola-2027?"
        self.assertEqual(self.run_cli(["parola"], [PW, new, new])[0], 0)
        with self.assertRaises(vault.WrongPassphrase):
            vault.load(path, PW)
        rc, _ = self.run_cli(["ekle", "okx"], [new, "o" * 30, "p" * 30, "okx-pass"])
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(vault.load(path, new)), ["binance", "okx"])
        self.assertEqual(self.run_cli(["sil"], [], ["hayir"])[0], 1)
        self.assertTrue(path.exists())
        self.assertEqual(self.run_cli(["sil"], [], ["SIL"])[0], 0)
        self.assertFalse(path.exists())

    def test_create_with_new_keys_and_validation(self):
        rc, _ = self.run_cli(["olustur"], ["N" * 64, "M" * 64, PW, PW], ["h"])
        self.assertEqual(rc, 0)
        self.assertEqual(vault.load(self.base / "data" / "credentials.enc", PW)["binance"].api_key, "N" * 64)
        self.assertNotIn("B" * 20, (self.base / ".env").read_text())  # tasinmasa da duz metin temizlenir

    def test_bad_key_or_weak_passphrase_leaves_nothing(self):
        with self.assertRaises(SystemExit):
            self.run_cli(["olustur"], ["kisa", "M" * 64], ["h"])
        with self.assertRaises(SystemExit):
            self.run_cli(["olustur"], ["N" * 64, "M" * 64, "zayif", "zayif", "aaaaaaaaaaaaaa", PW, "farkli-parola-99"], ["h"])
        self.assertFalse((self.base / "data" / "credentials.enc").exists())
        self.assertIn("B" * 64, (self.base / ".env").read_text())  # basarisizlikta .env'ye dokunulmaz


class FakeLiveBroker:
    mode = "live"
    withdraw = False
    fail = None

    def __init__(self, cfg, storage):
        self.cfg = cfg
        self.keys = cfg.keys[cfg.exec_exchange]

    name = "binance"

    def self_test(self):
        if FakeLiveBroker.fail:
            raise RuntimeError(FakeLiveBroker.fail)
        return "binance: baglanti OK, serbest USDT = 30.00"

    def withdraw_enabled(self):
        return FakeLiveBroker.withdraw


def live_engine():
    h = Harness(mode="live")
    vault.save(h.cfg.vault_file, {"binance": K}, PW)
    eng = Engine(h.cfg, tg=h.tg, md=h.md, storage=h.st)
    return h, eng


class TestLockedEngine(unittest.TestCase):
    MODS = (engine_mod, engine_trades, engine_upkeep)      # LiveBroker'i kullanan motor modulleri

    def setUp(self):
        self._orig = engine_mod.LiveBroker
        for m in self.MODS:
            m.LiveBroker = FakeLiveBroker
        FakeLiveBroker.withdraw, FakeLiveBroker.fail = False, None

    def tearDown(self):
        for m in self.MODS:
            m.LiveBroker = self._orig

    def test_starts_locked_and_does_not_trade(self):
        h, eng = live_engine()
        self.assertTrue(eng.locked)
        self.assertIsInstance(eng.broker, LockedBroker)
        self.assertEqual(eng.vault_status(), "locked")
        with self.assertRaises(VaultLocked):
            eng.broker.open_position("X/USDT", "long", None, 1, 1)
        self.assertEqual(eng.broker.mode, "live")

    def test_unlock_wrong_then_right_then_lock(self):
        h, eng = live_engine()
        ok, msg = eng.unlock("yanlis-parola-xx")
        self.assertFalse(ok)
        self.assertTrue(eng.locked)
        ok, msg = eng.unlock(PW)
        self.assertTrue(ok, msg)
        self.assertFalse(eng.locked)
        self.assertEqual(eng.cfg.keys["binance"], K)
        self.assertFalse(eng.reconciled)  # acilinca once uzlastirma (fail-closed)
        self.assertIn("Kasa acildi", h.tg.texts())
        self.assertNotIn(PW, h.tg.texts())
        ok, _ = eng.lock()
        self.assertTrue(ok)
        self.assertTrue(eng.locked)
        self.assertFalse(eng.cfg.keys["binance"].present)

    def test_bruteforce_backoff(self):
        h, eng = live_engine()
        for _ in range(3):
            eng.unlock("yanlis-parola-xx")
        ok, msg = eng.unlock(PW)  # dogru parola bile bekleme suresinde reddedilir
        self.assertFalse(ok)
        self.assertIn("sn sonra", msg)
        self.assertIn("3 kez hatali", h.tg.texts())

    def test_withdraw_permission_refused(self):
        FakeLiveBroker.withdraw = True
        h, eng = live_engine()
        ok, msg = eng.unlock(PW)
        self.assertFalse(ok)
        self.assertIn("cekim", msg)
        self.assertTrue(eng.locked)
        self.assertFalse(eng.cfg.keys["binance"].present)

    def test_exchange_failure_keeps_locked(self):
        FakeLiveBroker.fail = "Invalid API-key"
        h, eng = live_engine()
        ok, msg = eng.unlock(PW)
        self.assertFalse(ok)
        self.assertTrue(eng.locked)
        self.assertFalse(eng.cfg.keys["binance"].present)

    def test_panel_unlock_never_logs_passphrase(self):
        h, eng = live_engine()
        out = {}
        th = threading.Thread(target=lambda: out.update(eng.submit("unlock", {"passphrase": PW}, timeout=10)))
        th.start()
        for _ in range(200):
            eng.process_commands()
            if out:
                break
            time.sleep(0.02)
        th.join(10)
        self.assertTrue(out["ok"], out)
        rows = h.st.conn.execute("SELECT * FROM signals").fetchall()
        self.assertNotIn(PW, json.dumps([list(r) for r in rows], default=str))
        self.assertNotIn(PW, h.tg.texts())

    def test_paper_mode_ignores_vault(self):
        h = Harness()
        vault.save(h.cfg.vault_file, {"binance": K}, PW)
        self.assertFalse(h.eng.locked)
        self.assertEqual(h.eng.vault_status(), "present")
        self.assertFalse(h.eng.unlock(PW)[0])

    def test_live_config_without_keys_needs_vault(self):
        from bot.config import ConfigError
        h = Harness(mode="live")
        with self.assertRaises(ConfigError):
            h.cfg.validate()
        vault.save(h.cfg.vault_file, {"binance": K}, PW)
        h.cfg.validate()  # kasa varsa .env'de anahtar gerekmez


if __name__ == "__main__":
    unittest.main()

"""Gunluk sifreli yedek (bot/backup.py; kullanici 24.12.2026: "otomatik gunluk yedegi ekle")."""
import datetime as dt
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from bot import backup as B
from tests.test_supertrend import StHarness

PW = "dogru-at-pil-zimba-42"


def make_env(root: Path):
    data = root / "data"
    (data / "logs").mkdir(parents=True)
    c = sqlite3.connect(data / "s.sqlite3")
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t (x)")
    c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(500)])
    c.commit()                                   # WAL'da: veri -wal dosyasinda olabilir (anlik kopya yakalamali)
    (data / "panel_pin.json").write_text('{"h": 1}')
    (data / "logs" / "bot.log").write_text("log")
    (root / ".env").write_text("TELEGRAM_BOT_TOKEN=1:abc\n")
    return data, c


class TestBackup(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.data, self.conn = make_env(self.root)
        self.out = self.root / "out"

    def tearDown(self):
        self.conn.close()
        self.td.cleanup()

    def test_needs_setup_and_password_rules(self):
        with self.assertRaises(B.BackupError):
            B.create(self.data, self.root / ".env", self.out)
        with self.assertRaises(B.BackupError):
            B.setup(self.data, "kisa")

    def test_key_file_has_no_secret(self):
        info = B.setup(self.data, PW)
        txt = B.key_path(self.data).read_text()
        self.assertNotIn(PW, txt)
        self.assertEqual(set(info), {"format", "version", "kdf", "pub", "created"})

    def test_roundtrip_restores_data_and_env(self):
        B.setup(self.data, PW)
        r = B.create(self.data, self.root / ".env", self.out)
        raw = Path(r["path"]).read_bytes()
        self.assertNotIn(b"1:abc", raw)                       # token sifreli
        self.assertNotIn(b"panel_pin", raw)                   # dosya adlari bile gorunmez
        self.conn.execute("INSERT INTO t VALUES (999)")       # yedekten sonra degisen veri
        self.conn.commit()
        self.conn.close()
        res = B.restore(Path(r["path"]), PW, self.root, self.data)
        c = sqlite3.connect(self.data / "s.sqlite3")
        self.assertEqual(c.execute("SELECT count(*) FROM t").fetchone()[0], 500)
        c.close()
        self.assertEqual((self.root / ".env").read_text(), "TELEGRAM_BOT_TOKEN=1:abc\n")
        self.assertFalse((self.data / "logs").exists())       # loglar yedege girmez
        self.assertEqual(len(res["moved"]), 2)                # eski data/ ve .env silinmedi, tasindi
        old = Path(res["moved"][0])
        c = sqlite3.connect(old / "s.sqlite3")
        self.assertEqual(c.execute("SELECT count(*) FROM t").fetchone()[0], 501)
        c.close()
        self.conn = sqlite3.connect(":memory:")

    def test_wrong_password_and_tamper_refused(self):
        B.setup(self.data, PW)
        p = Path(B.create(self.data, None, self.out)["path"])
        with self.assertRaisesRegex(B.BackupError, "parolası yanlış"):
            B.decrypt_file(p, self.root / "x.zip", "yanlis-parola-12345")
        b = bytearray(p.read_bytes())
        b[-5] ^= 1
        bad = self.root / "bad.orionbak"
        bad.write_bytes(bytes(b))
        with self.assertRaisesRegex(B.BackupError, "bozuk"):
            B.decrypt_file(bad, self.root / "x.zip", PW)
        cut = self.root / "cut.orionbak"
        cut.write_bytes(p.read_bytes()[:200])                    # baslik ortasinda kesik
        with self.assertRaises(B.BackupError):
            B.decrypt_file(cut, self.root / "x.zip", PW)

    def test_multi_chunk_and_truncation(self):
        B.setup(self.data, PW)
        import os
        (self.data / "big.bin").write_bytes(os.urandom(2_300_000))        # sikismaz: ~2,3 MB -> 3 parca
        old = B.CHUNK
        try:
            p = Path(B.create(self.data, None, self.out)["path"])
            h = B.decrypt_file(p, self.root / "x.zip", PW)
            self.assertEqual(h["format"], B.FORMAT)
            raw = p.read_bytes()
            # son parcayi at: "yedek eksik" (sessizce yarim geri yukleme yok)
            import struct
            hl = struct.unpack(">I", raw[10:14])[0]
            pos, parts = 14 + hl, []
            while pos < len(raw):
                n = struct.unpack(">I", raw[pos:pos + 4])[0]
                parts.append(pos)
                pos += 4 + n
            self.assertGreaterEqual(len(parts), 2)
            (self.root / "t.orionbak").write_bytes(raw[:parts[-1]])
            with self.assertRaisesRegex(B.BackupError, "eksik"):
                B.decrypt_file(self.root / "t.orionbak", self.root / "y.zip", PW)
        finally:
            B.CHUNK = old

    def test_rotation_keeps_last_n(self):
        B.setup(self.data, PW)
        t = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
        for d in range(9):
            B.create(self.data, None, self.out, keep=7, now=t + dt.timedelta(days=d))
        names = [p.name for p in B.backups(self.out)]
        self.assertEqual(len(names), 7)
        self.assertEqual(names[0], "orion-yedek-20261203-0000.orionbak")

    def test_backup_dir_inside_data_is_not_backed_up(self):
        B.setup(self.data, PW)
        inside = self.data / "yedekler"
        B.create(self.data, None, inside, now=dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc))
        p = Path(B.create(self.data, None, inside, now=dt.datetime(2026, 1, 2, tzinfo=dt.timezone.utc))["path"])
        import zipfile
        B.decrypt_file(p, self.root / "x.zip", PW)
        with zipfile.ZipFile(self.root / "x.zip") as z:
            self.assertFalse(any("yedekler" in n for n in z.namelist()))

    def test_unsafe_zip_paths_refused(self):
        import zipfile
        zp = self.root / "evil.zip"
        with zipfile.ZipFile(zp, "w") as z:
            z.writestr("../kacis.txt", "x")
        with zipfile.ZipFile(zp) as z, self.assertRaises(B.BackupError):
            B._safe_members(z)


class TestEngineDaily(unittest.TestCase):
    def test_once_per_day_and_only_when_set_up(self):
        h = StHarness()
        h.eng.backup_tick()
        self.assertIsNone(getattr(h.eng, "_backup_th", None))          # kurulmamis: hic calismaz
        B.setup(h.cfg.data_dir, PW)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        out = Path(td.name) / "yd"
        orig = B.default_dir
        B.default_dir = lambda base: out
        try:
            h.eng.backup_tick()
            h.eng._backup_th.join(30)
            h.eng.backup_tick()                                          # sonucu bildirir
            self.assertIn("Günlük yedek alındı", h.tg.texts())
            self.assertEqual(len(B.backups(out)), 1)
            th = h.eng._backup_th
            h.eng.backup_tick()                                          # ayni gun: yeni is yok
            self.assertIs(h.eng._backup_th, th)
            self.assertEqual(len(B.backups(out)), 1)
        finally:
            B.default_dir = orig

    def test_failure_is_reported_not_raised(self):
        h = StHarness()
        B.key_path(h.cfg.data_dir).write_text('{"format": "baska"}')
        h.eng.backup_tick()
        h.eng.backup_tick()
        self.assertIn("Günlük yedek alınamadı", h.tg.texts())


class TestCli(unittest.TestCase):
    def test_setup_status_restore(self):
        from bot.__main__ import cmd_backup, cmd_restore
        repo_key = B.key_path(Path("data"))    # telefonda gercek anahtar olabilir (yedek kur): yalniz dokunulmamali
        before = repo_key.read_bytes() if repo_key.exists() else None
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "data").mkdir()
            (base / ".env").write_text(f"TELEGRAM_BOT_TOKEN=1:abc\nTELEGRAM_CHAT_ID=1\nDATA_DIR={base / 'data'}\n")
            out = base / "o"
            answers = iter([PW, PW])
            self.assertEqual(cmd_backup(["kur"], ask=lambda _: next(answers), base=base, out_dir=out), 0)
            self.assertEqual(len(B.backups(out)), 1)
            time.sleep(0)
            self.assertEqual(cmd_backup(["durum"], base=base, out_dir=out), 0)
            self.assertEqual(cmd_restore([str(B.backups(out)[0])], ask=lambda _: "yanlis-parola-123", base=base), 1)
            self.assertEqual(cmd_restore([str(B.backups(out)[0])], ask=lambda _: PW, base=base), 0)
            self.assertTrue(B.key_path(base / "data").exists())
        self.assertEqual(repo_key.read_bytes() if repo_key.exists() else None, before)   # depoya yazmadi


if __name__ == "__main__":
    unittest.main()

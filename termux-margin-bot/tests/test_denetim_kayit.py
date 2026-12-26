"""Denetim: hata veren bir yazmadan sonra veritabani baglantisi saplanip kalmaz (kilit, dolu disk)."""

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from bot.demo import DemoAccount
from bot.storage import Conn, Storage, connect
from bot.tol_shadow import SCHEMA as TOL_SCHEMA
from scanner.service import Scanner
from tests.helpers import settings
from tests.test_addon_shadow import trade


class Locked(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.db = self.dir / "bot.sqlite3"
        self.st = Storage(self.db)
        self.addCleanup(self.st.close)
        self.st.conn.execute("PRAGMA busy_timeout=20")
        self.other = sqlite3.connect(self.db, timeout=0.02, isolation_level=None)   # baska bir yazar (tarayici, komut)
        self.addCleanup(self.other.close)

    def locked(self, fn, conn=None):
        """Baska biri yazarken fn() 'database is locked' ile dusmeli; sonra kilit kalkar ve baskasi da yazar."""
        self.other.execute("BEGIN IMMEDIATE")
        self.other.execute("INSERT OR REPLACE INTO kv VALUES('baska','1')")
        with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
            fn()
        self.assertFalse((conn or self.st.conn).in_transaction)
        self.other.execute("COMMIT")
        self.st.get("a")                                   # bot bu arada okuyor (eskiden goruntu burada donuyordu)
        self.other.execute("INSERT OR REPLACE INTO kv VALUES('baska','2')")


class TestStorage(Locked):
    def test_bot_can_write_again_after_a_lock(self):
        """Eskiden: bir kez 30 sn kilitli kalan veritabanina bot yeniden baslayana dek HICBIR SEY yazilamiyordu."""
        self.locked(lambda: self.st.set("a", 1))
        self.st.set("a", 2)
        tid = self.st.insert_trade(trade())
        self.assertEqual(self.st.get("a"), 2)
        self.assertEqual(self.st.get("baska"), 2)          # okunan veri de eski degil
        self.assertEqual([t.id for t in self.st.open_trades()], [tid])

    def test_shadow_writes_share_the_connection(self):
        self.st.conn.executescript(TOL_SCHEMA)
        row = ("A/USDT", "taban", 1, "long", 1.0, 2, 1.0, "SL", 0.0, 0.0, 3)
        self.locked(lambda: self.st.conn.executemany("INSERT INTO tol_shadow VALUES (?,?,?,?,?,?,?,?,?,?,?)", [row]))
        self.st.set("a", 3)
        self.assertEqual(self.st.get("a"), 3)

    def test_failed_commit_is_undone_too(self):
        class Bad(Conn):
            fail = False

            def _or_undo(self, fn, *args):
                if self.fail and fn.__name__ == "commit":
                    self.fail = False

                    def fn():
                        raise sqlite3.OperationalError("disk I/O error")
                return super()._or_undo(fn, *args)

        c = sqlite3.connect(self.db, factory=Bad)
        self.addCleanup(c.close)
        c.execute("INSERT INTO kv VALUES('k','1')")
        c.fail = True
        with self.assertRaises(sqlite3.OperationalError):
            c.commit()
        self.assertFalse(c.in_transaction)
        self.st.set("a", 1)                                # yazma kilidi birakildi

    def test_block_is_all_or_nothing_even_if_an_error_is_swallowed_inside(self):
        with self.assertRaisesRegex(RuntimeError, "blok"):
            with self.st.atomic():
                self.st.set("a", 1)
                with self.assertRaises(sqlite3.IntegrityError):
                    self.st.conn.execute("INSERT INTO kv VALUES('b',NULL)")
                self.assertTrue(self.st.conn.in_transaction)   # bloktan once geri alinmaz: karar blogun
                raise RuntimeError("blok")
        self.assertIsNone(self.st.get("a"))
        with self.st.atomic():
            self.st.set("a", 1)
            with self.assertRaises(sqlite3.IntegrityError):
                self.st.conn.execute("INSERT INTO kv VALUES('b',NULL)")
            self.st.set("c", 2)
        self.assertEqual((self.st.get("a"), self.st.get("c")), (1, 2))


class TestDemo(Locked):
    def account(self):
        a = DemoAccount(settings(), self.db, price=lambda _s: 100.0)
        self.addCleanup(a.close_conn)
        a.conn.execute("PRAGMA busy_timeout=20")
        return a

    def test_half_a_close_is_never_saved(self):
        a = self.account()
        pid = a.open("BTC/USDT", "long", 100, 5)["id"]
        cash = a.cash
        real = a._ledger

        def full(*_a, **_k):                               # disk dolu: son satir yazilamadi
            a.conn.execute("INSERT INTO demo_ledger(ts,kind,amount,note) VALUES(NULL,NULL,NULL,NULL)")
        a._ledger = full
        with self.assertRaises(sqlite3.Error):
            a.close(pid)
        a._ledger = real
        a.deposit(50)                                      # eskiden yarim kalan kapanisi da kaydediyordu
        self.assertEqual([p["id"] for p in a.open_positions()], [pid])
        self.assertAlmostEqual(a.cash, cash + 50)

    def test_demo_works_again_after_a_lock(self):
        a = self.account()
        self.locked(lambda: a.deposit(10), a.conn)
        before = a.cash
        a.deposit(10)
        self.assertAlmostEqual(a.cash, before + 10)


class TestScannerConnection(Locked):
    def test_scorecard_uses_the_same_guard(self):
        s = Scanner(settings(), db_path=self.db)
        s._scorecard([], {}, 1)
        self.assertIsInstance(s._conn, Conn)
        s._conn.close()

    def test_every_writer_goes_through_connect(self):
        """Bot veritabanina yeni bir yazar eklenirse o da `storage.connect` kullanmali."""
        root = Path(__file__).resolve().parent.parent
        bad = []
        for p in [*(root / "bot").glob("*.py"), *(root / "scanner").glob("*.py"), *(root / "dashboard").glob("*.py")]:
            for i, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if "sqlite3.connect(" in ln and "mode=ro" not in ln and ":memory:" not in ln:
                    bad.append(f"{p.name}:{i}")
        bad = [b for b in bad if not b.startswith(("storage.py", "backup.py"))]   # yedek: kendi gecici dosyasi
        self.assertEqual(bad, [])
        c = connect(self.dir / "yeni.sqlite3")
        self.addCleanup(c.close)
        self.assertEqual(c.execute("PRAGMA busy_timeout").fetchone()[0], 30_000)
        self.assertEqual(c.execute("PRAGMA journal_mode").fetchone()[0], "wal")


if __name__ == "__main__":
    unittest.main()

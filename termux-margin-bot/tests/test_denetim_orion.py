"""Denetim D7: arastirma katmaninin (orion) komut satiri ve ag kapisi. Ag yok; kayit defterinin kopyasi kullanilir."""

import contextlib
import http.server
import io
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from bot import tol_shadow
from bot.exchanges import _MULT_PREFIXES, split_multiplier
from orion import __main__ as cli
from orion.data import archive, traders


def _no_net(*_a, **_k):
    raise OSError("ag yok")


class CliBase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        reg = self.dir / "registry.jsonl"
        shutil.copy(cli.REGISTRY, reg)
        self.real = cli.REGISTRY.read_bytes()
        for p in (mock.patch.object(cli, "REGISTRY", reg), mock.patch.dict(os.environ, {"ORION_DB": str(self.dir / "o.sqlite3")}),
                  mock.patch("socket.socket.connect", _no_net), mock.patch("socket.create_connection", _no_net),
                  mock.patch.object(archive.http_text, "__defaults__", (3, lambda _s: None))):   # denemeler arasi bekleme yok
            p.start()
            self.addCleanup(p.stop)

    def run_cli(self, *argv):
        """(cikis kodu ya da mesaj, ekrana yazilan). SystemExit disindaki her istisna testi dusurur."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                rc = cli.main(list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue()


class TestCli(CliBase):
    def test_every_command_answers_on_an_empty_archive(self):
        """Bos arsiv + internet yok: hicbir komut Python dokumuyle dusmez; ne yapilacagini soyler."""
        src = Path(cli.__file__).read_text(encoding="utf-8")
        cmds = sorted(set(re.findall(r'add_parser\("([\w-]+)"', src)))
        self.assertGreater(len(cmds), 30)
        none = str(self.dir / "yok.sqlite3")
        extra = {"rapor": ["E001"], "durum": ["E001", "TESTING"], "yorum": ["E001", "soru", "x"], "topla": ["--durum"],
                 "e044": ["--bot-db", none], "golge": ["--bot-db", none], "d4": ["--bot-db", none]}
        for c in cmds:
            with self.subTest(c):
                rc, out = self.run_cli(c, *extra.get(c, []))
                self.assertNotEqual(rc, 2, out[-300:])          # argparse hatasi degil
                self.assertTrue(isinstance(rc, (int, str)), rc)
                self.assertTrue(out.strip() or isinstance(rc, str), "sessiz cikis")
        self.assertEqual(cli_registry_bytes(), self.real)       # asil kayit defterine dokunulmadi

    def test_counting_commands_say_what_to_do_first(self):
        for c in ("dakika", "e032", "k0", "k1", "k2", "k3", "portfoy", "seviye", "tetik", "usta"):
            with self.subTest(c):
                rc, _ = self.run_cli(c)
                self.assertIn("veri-indir", rc)
                self.assertIn("etiketle", rc)
        rc, _ = self.run_cli("esneme")
        self.assertIn("veri-indir", rc)
        self.assertNotIn("etiketle", rc)                        # E043 yalniz mum ister

    def test_locked_archive_is_not_called_empty(self):
        conn = mock.Mock()
        conn.execute.side_effect = sqlite3.OperationalError("database is locked")
        with self.assertRaises(sqlite3.OperationalError):
            cli._need(conn, "signals")

    def test_download_without_internet_says_so(self):
        rc, _ = self.run_cli("veri-indir")
        self.assertIn("ulasilamadi (ag yok)", rc)
        self.assertIn("yeniden calistirin", rc)

    def test_minute_cache_lives_in_the_project_not_in_the_current_folder(self):
        (self.dir / "data").mkdir()
        other = self.dir / "baska"
        other.mkdir()
        c = archive.connect(cli.db_path())
        c.executescript("CREATE TABLE signals (x); INSERT INTO signals VALUES (1);")
        c.close()
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(other)
        where = lambda conn, cache, **k: cache.execute("PRAGMA database_list").fetchone()[2]  # noqa: E731
        with mock.patch.object(cli, "ROOT", self.dir), mock.patch("orion.lab.dakika.run", where), \
                mock.patch("orion.lab.dakika.text", str):
            rc, out = self.run_cli("dakika")
        self.assertEqual(rc, 0)
        self.assertEqual(Path(out.strip()).resolve(), (self.dir / "data" / "orion_1m.sqlite3").resolve())


def cli_registry_bytes() -> bytes:
    return (Path(cli.__file__).resolve().parent / "experiments" / "registry.jsonl").read_bytes()


class TestE044Command(CliBase):
    """E044'un karar komutu: `main()` icindeki yerel `import sqlite3` yuzunden HER cagrida cokuyordu."""

    def _bot_db(self, rows=(), start=None, table=True):
        p = self.dir / "bot.sqlite3"
        c = sqlite3.connect(p)
        c.execute("CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT)")
        if start is not None:
            c.execute("INSERT INTO kv VALUES (?,?)", (tol_shadow.START_KEY, str(start)))
        if table:
            c.executescript(tol_shadow.SCHEMA)
            c.executemany("INSERT INTO tol_shadow VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
        c.commit()
        c.close()
        return str(p)

    def test_reads_the_bots_shadow(self):
        db = self._bot_db([("BTC", "taban", 1, "long", 1.0, 2, 1.1, "SL", 0.5, 0.01, 3)], start=1_797_000_000_000)
        rc, out = self.run_cli("e044", "--bot-db", db)
        self.assertEqual(rc, 0)
        self.assertIn("taban 1", out)
        self.assertIn("getiri gosterilmez", out)
        rc, out = self.run_cli("e044", "--karar", "--bot-db", db)       # hazir degilken sonuca bakilmaz
        self.assertEqual(rc, 0)
        self.assertIn("sonuca bakilmadi", out)

    def test_missing_table_and_missing_file(self):
        rc, _ = self.run_cli("e044", "--bot-db", self._bot_db(table=False))
        self.assertIn("no such table", rc)
        rc, _ = self.run_cli("e044", "--bot-db", str(self.dir / "yok.sqlite3"))
        self.assertIn("Botun veritabani yok", rc)


class TestArchiveGate(unittest.TestCase):
    def test_redirect_out_of_the_allow_list_is_never_requested(self):
        """Izinli adres baska yere yonlendirirse o adrese istek GITMEZ (eskiden yalniz ilk adres denetleniyordu)."""
        seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                seen.append(self.path)
                if self.path in ("/izinli/kotu", "/izinli/iyi"):
                    self.send_response(302)
                    self.send_header("Location", "/sizinti" if self.path.endswith("kotu") else "/izinli/dosya")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"veri")

            def log_message(self, *_a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        with mock.patch.object(archive, "allowed", lambda u: "/izinli/" in u), \
                mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1", "NO_PROXY": "127.0.0.1"}):
            self.assertEqual(archive.http_get(base + "/izinli/iyi", timeout=5), b"veri")
            with self.assertRaises(ValueError) as e:
                archive.http_get(base + "/izinli/kotu", timeout=5)
        self.assertIn("yonlendirme", str(e.exception))
        self.assertNotIn("/sizinti", seen)

    def test_two_writers_wait_for_each_other(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        c = archive.connect(d / "o.sqlite3")
        self.assertEqual(c.execute("PRAGMA busy_timeout").fetchone()[0], 30_000)
        c.close()


class TestOkxName(unittest.TestCase):
    def test_multiplier_prefixes_match_the_bot(self):
        self.assertEqual(list(traders._MULTS), [p for p, _ in _MULT_PREFIXES])
        for s in ("BTC", "1000PEPE", "1000000MOG", "1MBABYDOGE", "10000SATS", "100000X", "1INCH", "1000", "10005X", "4", "币安人生"):
            self.assertEqual(traders.okx_base(s), split_multiplier(s)[0], s)
        self.assertIn("instId=MOG-USDT-SWAP", traders.url_for("okx", "crowd_ls", "1000000MOG"))


if __name__ == "__main__":
    unittest.main()

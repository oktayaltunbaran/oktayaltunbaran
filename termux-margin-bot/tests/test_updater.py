"""S2 tek komut guncelleme + S6 duman listesi.

Gercek git pull / sv / test kosmaz: komutlar sahte calistiriciyla (FakeRunner) yanitlanir.
Gecici kok dizin kullanilir; gercek data/ klasorune yazilmaz.
"""

import io
import tempfile
import unittest
from pathlib import Path

from bot import updater

REPO = Path(__file__).resolve().parent.parent
SMOKE_LIST = REPO / "tests" / "smoke_list.txt"


class TestSmokeList(unittest.TestCase):
    def test_every_entry_resolves_to_real_tests(self):
        names = updater.read_smoke_list(SMOKE_LIST)
        self.assertGreaterEqual(len(names), 10)
        self.assertEqual(len(names), len(set(names)), "tekrarlanan satir")
        loader = unittest.TestLoader()
        for n in names:
            with self.subTest(n=n):
                self.assertTrue(n.startswith("tests.test_"), n)
                suite = loader.loadTestsFromName(n)
                self.assertGreater(suite.countTestCases(), 0, n)
                # Bulunamayan modul/sinif/test unittest'te _FailedTest olarak doner
                ids = [t.id() for t in _flatten(suite)]
                self.assertFalse([i for i in ids if "_FailedTest" in i], n)

    def test_covers_money_and_security_areas(self):
        names = " ".join(updater.read_smoke_list(SMOKE_LIST))
        for area in ("test_config", "test_strategy", "test_risk", "test_engine", "test_execution",
                     "test_vault", "test_backup", "test_dashboard", "test_panel_pin", "test_updater"):
            self.assertIn(area, names)

    def test_parse_comments_and_blank(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "l.txt"
            p.write_text("# baslik\n\ntests.test_a  # aciklama\n  tests.test_b.C.test_x\n", encoding="utf-8")
            self.assertEqual(updater.read_smoke_list(p), ["tests.test_a", "tests.test_b.C.test_x"])


def _flatten(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from _flatten(t)
        else:
            yield t


class FakeRunner:
    """Komut -> (rc, cikti). Anahtar komutu tanimlayan kisa ad."""

    def __init__(self, old="aaaaaaa1111", new="bbbbbbb2222", pull_rc=0, smoke_rc=0, full_rc=0,
                 sv_rc=0, count="3"):
        self.calls = []
        self.heads = [old, new]
        self.pull_rc, self.smoke_rc, self.full_rc, self.sv_rc, self.count = pull_rc, smoke_rc, full_rc, sv_rc, count

    def kind(self, args):
        if args[1:3] == ["rev-parse", "HEAD"]:
            return "head"
        if args[1:2] == ["pull"]:
            return "pull"
        if args[1:2] == ["rev-list"]:
            return "count"
        if "discover" in args:
            return "full"
        if args[1:3] == ["-m", "unittest"]:
            return "smoke"
        if args[1:2] == ["status"]:
            return "sv_status"
        return "sv_restart"

    def __call__(self, args, cwd, timeout):
        self.calls.append(list(args))
        k = self.kind(args)
        if k == "head":
            h = self.heads[0] if len(self.heads) == 1 else self.heads.pop(0)
            return 0, h + "\n"
        if k == "pull":
            return self.pull_rc, "Updating\n" if self.pull_rc == 0 else "fatal: Not possible to fast-forward\n"
        if k == "count":
            return 0, self.count + "\n"
        if k == "smoke":
            return (0, "....\nRan 40 tests in 1.0s\n\nOK\n") if self.smoke_rc == 0 else \
                (1, "FAIL: test_x (tests.test_risk.T.test_x)\nRan 40 tests in 1.0s\n\nFAILED (failures=1)\n")
        if k == "full":
            return (0, "....\nRan 701 tests in 30.0s\n\nOK\n") if self.full_rc == 0 else \
                (1, "ERROR: test_y (tests.test_engine.T.test_y)\nRan 701 tests\n\nFAILED (errors=1)\n")
        if k == "sv_status":
            return 0, "run: marginbot: (pid 123) 2s\n"
        return self.sv_rc, "ok: run: marginbot\n" if self.sv_rc == 0 else "timeout: marginbot\n"

    def kinds(self):
        return [self.kind(c) for c in self.calls]


class TestUpdater(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "bot"
        (self.root / "tests").mkdir(parents=True)
        (self.root / "tests" / "smoke_list.txt").write_text("tests.test_a\ntests.test_b\n", encoding="utf-8")
        self.prefix = Path(self.tmp.name) / "usr"
        (self.prefix / "var" / "service" / "marginbot").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def run_upd(self, runner, force=False, service=True, venv=False, which=True):
        if not service:
            (self.prefix / "var" / "service" / "marginbot").rmdir()
        if venv:
            (self.root / ".venv" / "bin").mkdir(parents=True)
            (self.root / ".venv" / "bin" / "python").write_text("")
        out = io.StringIO()
        rc = updater.guncelle(self.root, force=force, runner=runner, out=out, prefix=str(self.prefix),
                              which=lambda name: f"/bin/{name}" if which else None)
        lines = out.getvalue().strip().splitlines()
        return rc, lines

    def test_green_path_restarts_and_summary_last(self):
        r = FakeRunner()
        rc, lines = self.run_upd(r)
        self.assertEqual(rc, 0)
        self.assertEqual(r.kinds(), ["head", "pull", "head", "count", "smoke", "full", "sv_restart", "sv_status"])
        self.assertEqual(lines[-1], "GUNCELLEME TAMAM: aaaaaaa -> bbbbbbb, 701 test OK, bot yeniden basladi")
        text = "\n".join(lines)
        self.assertIn("3 yeni commit", text)
        self.assertIn("run: marginbot", text)
        self.assertIn("duman testi OK", text)
        # gunlukler gecici kokte
        self.assertIn("Ran 701", (self.root / "data" / "son-test.log").read_text())
        self.assertIn("Ran 40", (self.root / "data" / "son-duman.log").read_text())
        # duman komutu listedeki adlari tasir; sabit arguman listesi
        smoke = next(c for c in r.calls if r.kind(c) == "smoke")
        self.assertEqual(smoke[-2:], ["tests.test_a", "tests.test_b"])
        sv = next(c for c in r.calls if r.kind(c) == "sv_restart")
        self.assertEqual(sv, ["/bin/sv", "-w", "30", "restart", "marginbot"])

    def test_smoke_red_stops_before_full_and_restart(self):
        r = FakeRunner(smoke_rc=1)
        rc, lines = self.run_upd(r)
        self.assertEqual(rc, 1)
        self.assertNotIn("full", r.kinds())
        self.assertNotIn("sv_restart", r.kinds())
        self.assertTrue(lines[-1].startswith("GUNCELLEME DURDU: duman testi"), lines[-1])
        self.assertIn("FAIL: test_x", "\n".join(lines))

    def test_full_red_keeps_old_code_running(self):
        r = FakeRunner(full_rc=1)
        rc, lines = self.run_upd(r)
        self.assertEqual(rc, 1)
        self.assertNotIn("sv_restart", r.kinds())
        text = "\n".join(lines)
        self.assertIn("eski kod calismaya devam ediyor", text)
        self.assertIn("ERROR: test_y", text)
        self.assertTrue(lines[-1].startswith("GUNCELLEME DURDU: tam test"), lines[-1])

    def test_already_up_to_date_does_not_touch_bot(self):
        r = FakeRunner(old="ccccccc3333", new="ccccccc3333", count="0")
        rc, lines = self.run_upd(r)
        self.assertEqual(rc, 0)
        self.assertEqual(r.kinds(), ["head", "pull", "head"])
        self.assertIn("zaten guncel, bot dokunulmadi", lines[-1])
        self.assertTrue(lines[-1].startswith("GUNCELLEME TAMAM:"))

    def test_force_runs_full_flow_without_new_commits(self):
        r = FakeRunner(old="ccccccc3333", new="ccccccc3333", count="0")
        rc, lines = self.run_upd(r, force=True)
        self.assertEqual(rc, 0)
        self.assertIn("sv_restart", r.kinds())
        self.assertIn("zaten guncel", "\n".join(lines))
        self.assertEqual(lines[-1], "GUNCELLEME TAMAM: ccccccc -> ccccccc, 701 test OK, bot yeniden basladi")

    def test_pull_failure_stops(self):
        r = FakeRunner(pull_rc=1)
        rc, lines = self.run_upd(r)
        self.assertEqual(rc, 1)
        self.assertEqual(r.kinds(), ["head", "pull"])
        self.assertTrue(lines[-1].startswith("GUNCELLEME DURDU: git pull"), lines[-1])
        self.assertIn("fast-forward", "\n".join(lines))

    def test_no_service_reports_manual_restart(self):
        r = FakeRunner()
        rc, lines = self.run_upd(r, service=False)
        self.assertEqual(rc, 0)
        self.assertNotIn("sv_restart", r.kinds())
        self.assertIn("servis kurulu degil", lines[-1])
        self.assertTrue(lines[-1].startswith("GUNCELLEME TAMAM: aaaaaaa -> bbbbbbb, 701 test OK"))

    def test_sv_missing_counts_as_no_service(self):
        r = FakeRunner()
        rc, lines = self.run_upd(r, which=False)
        # git de which ile bulunur; git yoksa durmali
        self.assertEqual(rc, 1)
        self.assertEqual(r.calls, [])
        self.assertIn("git bulunamadi", lines[-1])

    def test_restart_failure_is_reported(self):
        r = FakeRunner(sv_rc=1)
        rc, lines = self.run_upd(r)
        self.assertEqual(rc, 1)
        self.assertTrue(lines[-1].startswith("GUNCELLEME DURDU: servis yeniden baslatilamadi"), lines[-1])

    def test_uses_venv_python_when_present(self):
        r = FakeRunner()
        self.run_upd(r, venv=True)
        smoke = next(c for c in r.calls if r.kind(c) == "smoke")
        self.assertEqual(smoke[0], str(self.root / ".venv" / "bin" / "python"))

    def test_missing_smoke_list_stops(self):
        (self.root / "tests" / "smoke_list.txt").unlink()
        r = FakeRunner()
        rc, lines = self.run_upd(r)
        self.assertEqual(rc, 1)
        self.assertNotIn("sv_restart", r.kinds())
        self.assertIn("duman listesi", lines[-1])

    def test_runner_exception_never_restarts(self):
        fake = FakeRunner()

        def boom(args, cwd, timeout):
            if "unittest" in args:
                raise TimeoutError("zaman asimi")
            return fake(args, cwd, timeout)

        calls = []

        def spy(args, cwd, timeout):
            calls.append(args)
            return boom(args, cwd, timeout)

        rc, lines = self.run_upd(spy)
        self.assertEqual(rc, 1)
        self.assertFalse([c for c in calls if "restart" in c])
        self.assertTrue(lines[-1].startswith("GUNCELLEME DURDU:"))


class TestSmokeOnly(unittest.TestCase):
    def test_smoke_only_mode_runs_no_git_or_sv(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "tests").mkdir()
            (root / "tests" / "smoke_list.txt").write_text("tests.test_a\n", encoding="utf-8")
            r = FakeRunner()
            out = io.StringIO()
            rc = updater.duman(root, runner=r, out=out)
            self.assertEqual(rc, 0)
            self.assertEqual(r.kinds(), ["smoke"])
            self.assertIn("duman testi OK", out.getvalue())


class TestCli(unittest.TestCase):
    def test_main_routes_guncelle_and_rejects_unknown_flag(self):
        import contextlib

        from bot.__main__ import main
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["guncelle", "--bilinmeyen"])
        self.assertEqual(rc, 2)
        self.assertIn("guncelle [--zorla]", buf.getvalue())

    def test_update_sh_is_thin_wrapper(self):
        lines = (REPO / "termux" / "update.sh").read_text(encoding="utf-8").splitlines()
        sh = "\n".join(ln for ln in lines if not ln.lstrip().startswith("#"))
        self.assertIn("-m bot guncelle", sh)
        self.assertNotIn("git pull", sh)
        self.assertNotIn("sv -w", sh)


if __name__ == "__main__":
    unittest.main()

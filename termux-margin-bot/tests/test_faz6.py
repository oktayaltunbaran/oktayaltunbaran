"""Faz 6 (docs/YONETICI_PROMPT.md): erisilebilirlik, metin, ucuz coin ekseni, yedekten donus provasi."""
import ast
import contextlib
import io
import re
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from bot import backup as B
from bot import shadow
from scanner import scorecard
from tests.test_backup import PW, make_env
from tests.test_parity import Env

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "dashboard" / "static"
JS = (STATIC / "app.js").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "style.css").read_text(encoding="utf-8")

# Harfsiz yazilinca hemen belli olan, sik gecen kelimeler (Telegram, Termux ve panel sunucu metni)
ASCII_TR = set("""islem islemi islemler acik kapali kapandi acildi acilmadi gunluk gun icin degil bugun dun cikis giris donusu
    kayip kazanc dusus yukselis simdi yalniz yalnizca henuz ayni ust uste gecersiz bulunamadi alinamadi basarisiz calisiyor
    dogrulama guncelleme anahtari sifreli surum degisti dogru yanlis once sonuc sayisi acilis acıl kapatilamaz basabasa yuvarlandi tarafli tarayici golge ozeti yaklasik""".split())
CMD = re.compile(r"main\.py(?: [\w\-]+)*|/\w+|\b\w+(?:-\w+)+|<code>[^<]*</code>|--\w[\w\-]*|\bguncelle\b|DOM_FILTER kapali")


def user_texts(path):
    """Dosyadaki bosluk iceren metinler (docstring, log ve SQL haric)."""
    tree, skip = ast.parse(path.read_text(encoding="utf-8")), set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant):
            skip.add(id(n.value))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and n.func.value.id == "log":
            skip.update(id(m) for m in ast.walk(n))
    parts = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip and (" " in n.value.strip() or id(n) in parts) \
                and not re.search(r"\b(SELECT|INSERT|CREATE|UPDATE|WHERE|ORDER BY)\b", n.value):
            yield n.lineno, n.value


class TestTurkishTexts(unittest.TestCase):
    def test_no_word_without_turkish_letters(self):
        bad = []
        for d in ("bot", "scanner", "dashboard"):
            for p in sorted((ROOT / d).glob("*.py")):
                for line, txt in user_texts(p):
                    hit = {w.replace("I", "ı").lower() for w in re.findall(r"[A-Za-zÇĞİÖŞÜçğıöşü]+", CMD.sub(" ", txt))} & ASCII_TR
                    if hit:
                        bad.append(f"{p.name}:{line} {sorted(hit)} {txt[:60]!r}")
        self.assertEqual(bad, [])

    def test_sql_keywords_stay_ascii(self):
        """Metin cevirisi sorgulara bulasmasin (İS NULL, LİMİT)."""
        for d in ("bot", "scanner", "dashboard"):
            for p in (ROOT / d).glob("*.py"):
                self.assertNotRegex(p.read_text(encoding="utf-8"), r"\b(LİMİT|İNSERT|İNTO|İNDEX|İŞ NOT|İŞ NULL|LİKE)\b", p.name)

    def test_panel_names_match_server_names(self):
        """Panel, karne ve sema satirlarini sunucudaki ada gore cevirir; ad degisirse ceviri sessizce kaybolmasin."""
        ex = re.search(r"const EX_NAMES = \{(.*?)\};", JS, re.S).group(1)
        for name in (shadow.NAME_REAL, shadow.NAME_SHADOW, shadow.NAME_REAL_ST):
            self.assertIn(f'"{name}":', ex)
        src = Path(scorecard.__file__).read_text(encoding="utf-8")
        for key in re.findall(r'"([^"]+)":', re.search(r"const SC_NAMES = \{(.*?)\};", JS).group(1)):
            self.assertIn(key.replace("(+)", "(🟢+🔴)"), src)

    def test_oto_accepts_both_spellings(self):
        e = Env()
        for word, want in (("aç", True), ("kapat", False), ("ac", True)):
            e.tg("/oto " + word)
            self.assertEqual(e.h.st.get("auto_trade"), want, word)


class TestAccessibility(unittest.TestCase):
    def test_tapped_rows_are_buttons(self):
        fn = JS.split("\nfunction asButton(")[1].split("\n}\n")[0]
        for need in ('"role", "button"', '"tabindex", "0"', '"Enter"', '" "'):
            self.assertIn(need, fn)
        self.assertIn('attrs.onclick && tag === "div") asButton(e)', JS)

    def test_dialog_is_named_and_keeps_focus(self):
        tag = re.search(r'<div id="modal"[^>]*>', HTML).group(0)
        for need in ('role="dialog"', 'aria-modal="true"', 'aria-labelledby="modal-title"'):
            self.assertIn(need, tag)
        fn = JS.split("\nfunction confirmSheet(")[1].split("\n}\n")[0]
        self.assertIn("setBehind(true)", fn)
        self.assertIn("setBehind(false)", fn)
        self.assertIn('$("modal-sheet").focus(', fn)          # onay dugmesi kendiliginden odaklanmaz
        self.assertNotRegex(fn, r"\bok\.focus\(")
        self.assertIn('"Escape"', JS)

    def test_page_title_menu_and_notices(self):
        self.assertEqual(len(re.findall(r"<h1\b", HTML)), 1)
        self.assertRegex(HTML, r'<nav class="tabs" aria-label="[^"]+">')
        self.assertIn('"aria-current", "page"', JS)
        self.assertRegex(re.search(r'<div id="toast"[^>]*>', HTML).group(0), r'aria-live="polite"')

    def test_zoom_and_motion_are_respected(self):
        self.assertNotRegex(HTML, r"user-scalable\s*=\s*no|maximum-scale\s*=\s*1\b")
        self.assertIn("prefers-reduced-motion: reduce", CSS)


class TestCheapCoinAxis(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node yok")
    def test_step_follows_price(self):
        fn = "function priceStep(" + JS.split("\nfunction priceStep(")[1].split("\n}\n")[0] + "\n}\n"
        code = fn + """const r=[];for(const p of [97000,100,1.5,0.02,0.00001234,0]){let o=null;
          priceStep({s:{candle:{applyOptions:(x)=>{o=x.priceFormat}}}},[{c:p}]);r.push(o&&o.precision)}console.log(JSON.stringify(r))"""
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.stdout.strip(), "[2,2,4,6,9,null]", out.stderr)


class TestRehearsal(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.data, self.conn = make_env(self.root)
        B.setup(self.data, PW)
        self.file = Path(B.create(self.data, self.root / ".env", self.root / "out")["path"])

    def tearDown(self):
        self.conn.close()
        self.td.cleanup()

    def tree(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in sorted(self.root.rglob("*")) if p.is_file() and "-shm" not in p.name}

    def test_opens_counts_and_touches_nothing(self):
        self.conn.execute("INSERT INTO t VALUES (999)")       # yedekten sonra yazilan kayit
        self.conn.commit()
        before = self.tree()
        r = B.rehearse(self.file, PW, self.data)
        self.assertEqual(self.tree(), before)                 # data/, .env ve yedek aynen
        self.assertTrue(r["ok"] and r["env"])
        self.assertEqual((r["dbs"][0]["rows"]["t"], r["dbs"][0]["now"]["t"]), (500, 501))

    def test_wrong_password_and_broken_db(self):
        with self.assertRaises(B.BackupError):
            B.rehearse(self.file, "yanlis-parola-123", self.data)
        self.conn.close()
        for p in self.data.glob("s.sqlite3*"):
            p.unlink()
        (self.data / "s.sqlite3").write_bytes(b"SQLite format 3\x00" + b"\x07" * 4000)
        with unittest.mock.patch.object(B, "_snapshot", lambda a, b: shutil.copyfile(a, b)):
            bad = Path(B.create(self.data, self.root / ".env", self.root / "out2")["path"])
        self.assertFalse(B.rehearse(bad, PW, self.data)["ok"])

    def test_command_uses_newest_and_never_prints_secret(self):
        from bot.__main__ import cmd_backup
        (self.root / ".env").write_text(f"TELEGRAM_BOT_TOKEN=1:abc\nTELEGRAM_CHAT_ID=1\nDATA_DIR={self.data}\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cmd_backup(["prova"], ask=lambda _: PW, base=self.root, out_dir=self.root / "out"), 0)
            self.assertEqual(cmd_backup(["prova"], ask=lambda _: "yanlis-parola-123", base=self.root, out_dir=self.root / "out"), 1)
            self.assertEqual(cmd_backup(["prvoa"], base=self.root, out_dir=self.root / "out"), 2)      # yanlis yazim yedek almasin
        self.assertIn("YEDEK ÇALIŞIYOR", out.getvalue())
        self.assertNotIn(PW, out.getvalue())
        self.assertNotIn("1:abc", out.getvalue())
        self.assertEqual(len(B.backups(self.root / "out")), 1)

    def test_bot_shows_same_numbers_after_restore(self):
        """Telefon bozuldu senaryosu: yedek -> bos klasore geri donus -> ayni islem ve bakiye."""
        e = Env()
        q = ("SELECT status, COUNT(*), ROUND(SUM(COALESCE(pnl_usdt,0)),6) FROM trades GROUP BY status ORDER BY status",
             "SELECT value FROM kv WHERE key='paper_equity'")
        want = [[tuple(r) for r in e.h.st.conn.execute(x)] for x in q]
        self.assertTrue(want[0])
        src = self.root / "eski" / "data"
        src.mkdir(parents=True)
        d = sqlite3.connect(src / "bot.sqlite3")
        e.h.st.conn.backup(d)
        d.close()
        B.setup(src, PW)
        f = Path(B.create(src, self.root / ".env", self.root / "yeni-yedek")["path"])
        new = self.root / "yeni"
        new.mkdir()
        B.restore(f, PW, new, new / "data")
        c = sqlite3.connect(new / "data" / "bot.sqlite3")
        self.assertEqual([c.execute(x).fetchall() for x in q], want)
        c.close()


if __name__ == "__main__":
    unittest.main()

"""P5: profesyonel ve basit arayuz kurallari (docs/PANEL_ARGE_PROMPT.md v2).

Tarayicisiz kontrol edilebilenler burada; 360 px ekran goruntusu denetimi (dokunma alani olcumu)
gelistirme ortaminda Playwright ile yapilir, telefonda gerekmez.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "dashboard" / "static"
CSS = (STATIC / "style.css").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
JS = (STATIC / "app.js").read_text(encoding="utf-8")


class TestTouchTargets(unittest.TestCase):
    def test_every_control_is_at_least_44px(self):
        block = CSS[CSS.index("/* P5 dokunma alani */"):]
        m = re.search(r"([^{}]+)\{[^}]*min-height:\s*var\(--tap\)", block)
        self.assertIsNotNone(m)
        sel = m.group(1)
        for s in (".btn", "select", ".chip.btn", ".star", ".search", ".btn.small", ".check"):
            self.assertIn(s, sel, s)
        self.assertIn("--tap: 44px", CSS)

    def test_checkbox_has_large_label(self):
        """Acil durdurma onay kutusu: etiketin tamami dokunulabilir."""
        self.assertIn('el("label", { class: "chk check", for: "estop-close" }', JS)


class TestOrder(unittest.TestCase):
    def test_bot_positions_before_demo(self):
        """Telegram /pozisyon ile ayni oncelik: botun pozisyonlari once, elle acilan demo hesap sonra."""
        sec = HTML[HTML.index('id="tab-portfolio"'):HTML.index('id="tab-settings"')]
        self.assertLess(sec.index("Açık pozisyonlar"), sec.index("Demo hesap"))
        self.assertLess(sec.index("Açık pozisyonlar"), sec.index("<h2>Portföy</h2>"))


class TestDataAge(unittest.TestCase):
    def test_meta_shows_age(self):
        self.assertIn("data-ts", JS)
        self.assertIn("TRF.age(", JS)

    def test_age_text(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node yok (telefonda normal)")
        now = 1766377920000
        cases = [(now - 3000, "az önce"), (now - 12000, "12 sn önce"), (now - 180000, "3 dk önce"),
                 (now - 2 * 3600000, "2 sa önce"), (now - 3 * 86400000, "19.12 04:32 UTC"), (now + 5000, "az önce"),
                 (None, "—")]
        js = ("const F=require(%s);console.log(JSON.stringify(%s.map(c=>F.age(c[0],%d))))"
              % (json.dumps(str(STATIC / "fmt.js")), json.dumps(cases), now))
        out = json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout)
        self.assertEqual(out, [c[1] for c in cases])


class TestNoDuplicateLabels(unittest.TestCase):
    def test_risk_mode_shown_once(self):
        """Ayarlar: 'risk · risk bazli' gibi tekrar yok; sema metni tek basina."""
        self.assertNotIn('d.risk_mode + " · " + d.scheme', JS)


if __name__ == "__main__":
    unittest.main()


class TestAppIcon(unittest.TestCase):
    """Ana ekran simgesi ve adi: kullanicinin ORION gorseli (22.12.2026 istegi)."""

    def test_manifest_name_and_icons(self):
        m = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(m["short_name"], "ORION")
        self.assertEqual(m["name"], "ORION")                 # kullanici: uygulama adi "Orion", "Terminal" degil
        from dashboard.server import lock_page
        self.assertIn("<title>ORION".encode(), lock_page(True, ""))
        for ic in m["icons"]:
            p = STATIC / ic["src"].lstrip("/")
            data = p.read_bytes()
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
            w, h = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
            self.assertEqual(f"{w}x{h}", ic["sizes"])
            self.assertLess(len(data), 300_000)
        self.assertIn("<title>ORION</title>", HTML)

    def test_sw_serves_new_icon(self):
        """Simge degisince kabuk surumu artar; telefon eski simgeyi onbellekten gostermez."""
        sw = (STATIC / "sw.js").read_text(encoding="utf-8")
        self.assertIn('"shell-v19"', sw)

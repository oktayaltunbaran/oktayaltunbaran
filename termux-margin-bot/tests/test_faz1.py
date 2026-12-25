"""Faz 1 (docs/YONETICI_PROMPT.md): tek stil katmani, ham kod yok, Turkiye saati, yazili buyuk sayi, simge, geri tusu."""
import re
import unittest
from collections import Counter
from pathlib import Path

from bot import fmt

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "dashboard" / "static"
CSS = re.sub(r"/\*.*?\*/", "", (STATIC / "style.css").read_text(encoding="utf-8"), flags=re.S)
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
JS = (STATIC / "app.js").read_text(encoding="utf-8")
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u2604\u2607-\u27BF\u2B00-\u2BFF]")


class TestNoRawCodes(unittest.TestCase):
    def bot_src(self):
        return "\n".join(p.read_text(encoding="utf-8") for p in sorted((ROOT / "bot").glob("*.py")))

    def test_every_logged_action_has_turkish_text(self):
        """Yeni bir log_signal kodu eklenip cevrilmezse burada duser."""
        src = self.bot_src()
        codes = set(re.findall(r'log_signal\([^"\n]*(?:"-"|"BTC\.D")?[^"\n]*(?<!\[)"([a-z_]+)"', src))
        self.assertGreaterEqual(len(codes), 11, codes)
        from bot.engine import Engine
        codes |= {f"panel:{a}" for a in Engine.PANEL_ACTIONS}
        self.assertEqual(sorted(c for c in codes if c not in fmt.ACTION_TEXT), [])

    def test_unknown_and_failed(self):
        self.assertEqual(fmt.action_text("yeni_kod"), "diğer olay")
        self.assertEqual(fmt.action_text("panel:close_all", {"ok": True}), "panelden tümünü kapatma")
        self.assertEqual(fmt.action_text("panel:close_all", {"ok": False}), "panelden tümünü kapatma (başarısız)")

    def test_every_exit_reason_has_turkish_text(self):
        codes = set(re.findall(r'"(TP|SL|BE|IZ-STOP|ST-DONUS|MANUEL|KORUMA)"', self.bot_src())) | {"ZAMAN"}
        self.assertEqual(len(codes), 8)
        for c in codes:
            self.assertIn(c, fmt.EXIT_TEXT)
        self.assertEqual(fmt.exit_text("ZAMAN (48 mum)"), "süre doldu")
        self.assertEqual(fmt.exit_text(None), "diğer neden")

    def test_no_setting_names_or_short_units_on_screen(self):
        text = HTML + "\n".join(line.split("  //")[0] for line in JS.split("\n"))
        self.assertEqual(re.findall(r"\b[A-Z]{3,}_[A-Z_]+=|\b\d+[MB]\$|update\.sh", text), [])

    def test_api_sends_text_not_code(self):
        from tests.test_parity import Env
        e = Env()
        e.h.st.log_signal("-", None, "panel:close_all", {"ok": True})
        e.h.st.log_signal("A/USDT", "long", "skipped_dominance", {})
        texts = [r["text"] for r in e.api.signals()["data"]["log"]]
        self.assertIn("panelden tümünü kapatma", texts)
        self.assertIn("BTC dominans filtresi eledi", texts)
        self.assertNotIn("x.action] || x.action", JS)
        e.tg("/kapat")
        t = e.h.st.open_trades()[0]
        e.h.eng.close_trade(t.id)
        self.assertEqual(e.api.history()["data"]["trades"][0]["reason"], "elle kapatıldı")


class TestTimeAndBig(unittest.TestCase):
    def test_turkey_time(self):
        self.assertEqual(fmt.ts_str(1766377920000), "22.12 07:32")
        self.assertEqual(fmt.utc_str(1766377920000), "22.12 04:32 UTC")
        self.assertEqual(fmt.ts_str(1767214800000), "01.01 00:00")   # gun ve yil siniri: 31.12 21:00 UTC
        self.assertNotIn("toISOString", JS)
        self.assertNotIn("toLocale", JS)

    def test_big_numbers_written_out(self):
        for v, want in ((9e9, "9,0 milyar $"), (2.5e12, "2,50 trilyon $"), (20e6, "20 milyon $"), (5.4e6, "5,4 milyon $"),
                        (1e5, "100 bin $"), (950, "950 $"), (0, "0 $"), (-3e6, "-3,0 milyon $"), (-0.2, "0 $"), (None, "—")):
            self.assertEqual(fmt.big(v), want)
        for bad in ("1B$", "M$<", '" B $"', '" Mr $"', '" Tn $"'):
            self.assertNotIn(bad, HTML + JS)


class TestStyle(unittest.TestCase):
    def test_one_root_and_no_duplicate_rules(self):
        self.assertEqual(CSS.count(":root"), 1)
        flat = re.sub(r"@(?:media|keyframes)[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", CSS)
        sel = Counter(m.strip() for m in re.findall(r"([^{}]+)\{", flat))
        self.assertEqual([s for s, n in sel.items() if n > 1], [])

    def test_variables_defined_and_used(self):
        defined = set(re.findall(r"(--[\w-]+)\s*:", CSS))
        used = set(re.findall(r"var\((--[\w-]+)", CSS)) | set(re.findall(r'cssVar\("(--[\w-]+)"', JS))
        self.assertEqual(sorted(used - defined), [])
        self.assertEqual(sorted(defined - used), [])

    def test_min_font_12px(self):
        root = dict(re.findall(r"(--fs[\w-]*):\s*(\d+)px", CSS))
        self.assertGreaterEqual(min(map(int, root.values())), 12)
        for v in re.findall(r"font-size:\s*([\d.]+)px", CSS) + re.findall(r"fontSize:\s*(\d+)", JS):
            self.assertGreaterEqual(float(v), 12)

    def test_no_colour_in_js(self):
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{6}\b|rgba?\(", JS), [])

    def test_reduced_motion(self):
        self.assertIn("prefers-reduced-motion", CSS)


class TestIcons(unittest.TestCase):
    def test_no_emoji_in_panel(self):
        self.assertEqual(EMOJI.findall(HTML), [])
        js = "\n".join(line for line in JS.split("\n") if "const noEmoji" not in line)
        self.assertEqual(EMOJI.findall(js), [])

    def test_every_icon_exists(self):
        have = set(re.findall(r'<symbol id="i-(\w+)"', HTML))
        want = set(re.findall(r'href="#i-(\w+)"', HTML)) | set(re.findall(r'\bicon\("(\w+)"', JS))
        for a, b in re.findall(r'\bicon\([\w.]+ \? "(\w+)" : "(\w+)"\)', JS):
            want |= {a, b}
        self.assertEqual(sorted(want - have), [])
        self.assertEqual(sorted(have - want), [])


class TestHelpAndNav(unittest.TestCase):
    def test_help_text_kept_and_opened_by_button(self):
        self.assertGreaterEqual(HTML.count('class="hint help"'), 10)
        self.assertIn("Tetik mum içinde", re.sub(r"\s+", " ", HTML))    # metin kaybolmadi
        self.assertIn("buildHelp();", JS)
        self.assertRegex(CSS, r"\.card \.help \{ display: none")

    def test_back_stack(self):
        """Sira: pencere -> coin -> sekme -> Ana Sayfa -> cikis (davranis Playwright ile de denendi)."""
        body = JS[JS.index('addEventListener("popstate"'):]
        self.assertLess(body.index("state.modalPop"), body.index("showTab("))
        self.assertIn('state.tab === "home" ? "pushState" : "replaceState"', JS)

    def test_pending_not_labelled_estimate_and_pause_place(self):
        from tests.test_parity import Env
        self.assertNotEqual(Env().api.pending()["kind"], "estimate")
        self.assertNotIn("Risk → Kontrol", JS)


if __name__ == "__main__":
    unittest.main()

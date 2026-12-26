"""Faz 5 (docs/YONETICI_PROMPT.md 6.3-6.6): Piyasa, Arastirma, Ayarlar, mobil uygulama."""
import json
import re
import sqlite3
import struct
import unittest
import zlib
from pathlib import Path
from unittest import mock

from bot import addon_shadow, tol_shadow, views
from orion.lab import e032
from tests.helpers import settings
from tests.test_parity import Env

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "dashboard" / "static"
JS = (STATIC / "app.js").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "style.css").read_text(encoding="utf-8")
SW = (STATIC / "sw.js").read_text(encoding="utf-8")
MAN = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))
DAY = 86_400_000
T0 = 1_798_200_000_000


def tab(name):
    return HTML.split(f'id="tab-{name}"')[1].split("</section>")[0]


def order(text, *marks):
    at = [text.index(m) for m in marks]
    return at == sorted(at)


class TestActiveSettings(unittest.TestCase):
    def test_conflict_shown_only_when_both_are_on(self):
        for fast, dom, n in ((True, "matris", 1), (True, "kapali", 0), (False, "matris", 0)):
            d = views.active_settings(settings(fast_entry=fast, dom_filter=dom))
            self.assertEqual(len(d["conflicts"]), n, (fast, dom, d["conflicts"]))

    def test_open_risk_note_uses_real_numbers(self):
        d = views.active_settings(settings(risk_mode="risk", risk_per_trade_usdt=21, max_open_positions=27, max_daily_loss_usdt=200))
        self.assertTrue(any("567 $" in x and "200 $" in x for x in d["notes"]), d["notes"])
        d = views.active_settings(settings(risk_mode="risk", risk_per_trade_usdt=21, max_open_positions=5, max_daily_loss_usdt=200))
        self.assertEqual(d["notes"], [])

    def test_every_row_is_explained_and_no_secret_leaks(self):
        cfg = settings(telegram_token="123:GIZLI", telegram_chat_id="998877")
        d = views.active_settings(cfg)
        self.assertTrue(all(len(r) == 3 and all(r) for r in d["rows"]))
        self.assertNotRegex(json.dumps(d, ensure_ascii=False), "GIZLI|998877")


class TestShadowProgress(unittest.TestCase):
    def conn(self, n, days):
        c = sqlite3.connect(":memory:")
        c.execute("CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT)")
        c.executescript(tol_shadow.SCHEMA)
        c.execute("INSERT INTO kv VALUES(?,?)", (tol_shadow.START_KEY, str(T0 - days * DAY)))
        cols = len(c.execute("PRAGMA table_info(tol_shadow)").fetchall())
        for i in range(n):
            for v in ("esneme", "taban"):
                c.execute(f"INSERT INTO tol_shadow VALUES({','.join('?' * cols)})",
                          (f"C{i}", v, T0 + i, "long", 1, T0, 1, "x", 0.777, 0.01, T0)[:cols])
        return c

    def test_ready_needs_both_days_and_trades(self):
        for n, days, want in ((300, 180, True), (299, 180, False), (300, 179, False), (0, 0, False)):
            self.assertEqual(tol_shadow.ready(self.conn(n, days), T0), want, (n, days))

    def test_counts_only_never_returns(self):
        rows = views.shadow_tests(self.conn(41, 37), settings(strategy="supertrend", timeframe="2h", risk_mode="risk"), T0)
        self.assertEqual([r["id"] for r in rows], ["E044", "E040", "E032"])
        self.assertEqual((rows[0]["n"], rows[0]["days"], rows[0]["state"]), (41, 37, "suruyor"))
        self.assertNotIn("0.777", json.dumps(rows))
        for r in rows:
            self.assertEqual(set(r), {"id", "name", "question", "unit", "n", "need_n", "start", "days", "need_days", "state"})
        fn = JS.split("async function loadShadows()")[1].split("\n}\n")[0]
        self.assertNotRegex(fn, r"fmtUsd|avg_r|pnl|\bR\b")

    def test_e032_window_is_the_registered_one(self):
        self.assertEqual(tuple(views.E032_WINDOW), tuple(e032.WINDOW))
        lo, hi = views.E032_WINDOW
        st = [views.shadow_tests(None, settings(), t)[2]["state"] for t in (lo - 1, lo, hi - 1, hi)]
        self.assertEqual(st, ["bekliyor", "suruyor", "suruyor", "arsiv"])

    def test_missing_tables_are_zero_not_error(self):
        c = sqlite3.connect(":memory:")
        self.assertEqual(tol_shadow.progress(c, T0)["n"], 0)
        self.assertEqual(addon_shadow.progress(c, T0)["n"], 0)


class TestEndpoints(unittest.TestCase):
    def test_settings_and_shadows_never_call_the_exchange(self):
        env = Env()
        boom = mock.Mock(side_effect=AssertionError("borsaya istek"))
        with mock.patch.object(type(env.api), "_cached", boom):
            self.assertTrue(env.api.settings()["data"]["rows"])
            self.assertEqual(len(env.api.shadows()["data"]), 3)

    def test_candles_carry_entry_and_stop_of_the_open_trade(self):
        env = Env()
        t = env.h.st.open_trades()[0]
        bars = [[T0 + i * 7_200_000, 100.0, 101.0, 99.0, 100.0, 5.0] for i in range(400)]
        with mock.patch.object(env.api, "_cached", return_value=(bars, None)), mock.patch.object(env.api, "_venue", return_value="binance"), \
                mock.patch.object(type(env.api.md.swap["binance"]), "parse_timeframe", lambda s, tf: 7200, create=True):
            o = env.api.candles(t.symbol, "2h")["data"]["open"]
            self.assertEqual((o[0]["id"], o[0]["entry"], o[0]["sl"]), (t.id, t.entry_price, t.sl))
            self.assertEqual(env.api.candles("YOK/USDT", "2h")["data"]["open"], [])


class TestScreens(unittest.TestCase):
    def test_menu_names_and_old_addresses(self):
        nav = re.findall(r'data-tab="(\w+)"[^>]*>.*?</svg>(?:<[^>]+>)*([^<]+)', HTML.split('class="tabs"')[1], re.S)
        self.assertEqual([(a, b.strip()) for a, b in nav], [("home", "Ana Sayfa"), ("portfolio", "İşlemler"), ("markets", "Piyasa"),
                                                              ("scanner", "Araştırma"), ("settings", "Ayarlar")])

    def test_market_search_first_list_then_folds(self):
        m = tab("markets")
        self.assertTrue(order(m, 'id="mk-search"', 'id="mk-filter"', 'id="mk-list"', 'id="mk-mov-card"', 'id="mk-deriv-card"', 'id="mk-hl-card"', 'id="mk-whale-card"'))
        for i in ("mk-ov-card", "mk-mov-card", "mk-deriv-card", "mk-hl-card", "mk-whale-card"):
            tag = re.search(rf'<details[^>]*id="{i}"[^>]*>', m)
            self.assertTrue(tag and " open" not in tag.group(0), i)
        self.assertIn("const MK_PAGE = 30;", JS)

    def test_research_and_settings_order(self):
        self.assertTrue(order(tab("scanner"), 'id="pend-card"', 'id="signals"', 'id="scan-list"', 'id="sc-card"', 'id="shadows"', 'id="ex-card"'))
        self.assertTrue(order(tab("settings"), 'id="ctl-card"', 'id="health-card"', 'id="backup-card"', 'id="install"', 'id="vault-card"', 'id="adv-card"'))
        for i in ("pend-card", "ex-card"):
            self.assertRegex(re.search(rf'<\w+[^>]*id="{i}"[^>]*>', HTML).group(0), "hidden", i)
        self.assertIn('$("ex-card").classList.toggle("hidden", !d.fixed', JS)

    def test_emergency_stop_does_not_wait_for_data(self):
        self.assertIn('id="estop"', tab("settings"))
        self.assertRegex(tab("settings"), r'id="estop-close" autocomplete="off"')     # yenilemede isaretli geri gelmesin
        self.assertEqual(JS.count('$("estop").addEventListener('), 1)
        fn = JS.split("async function loadControl()")[1].split("\n}\n")[0]
        self.assertNotIn("estop", fn)                                                 # arka plan yenilemesi dokunmaz
        wire = JS.split('$("estop").addEventListener(')[1].split("\n});")[0]
        self.assertIn("await confirmSheet(", wire)
        self.assertIn('closeAll ? "KAPAT" : null', wire)

    def test_every_id_used_by_code_exists(self):
        ids = set(re.findall(r'id="([\w-]+)"', HTML)) | set(re.findall(r'\bid: "([\w-]+)"', JS))
        used = set(re.findall(r'\$\("([\w-]+)"\)', JS))
        self.assertEqual(used - ids, set())

    def test_late_answer_of_another_coin_is_dropped(self):
        fn = JS.split("async function loadChart()")[1].split("\n}\n")[0]
        self.assertLess(fn.index("blankCoin()"), fn.index('await api("candles"'))
        self.assertIn("if (sym !== state.sym || tf !== state.tf) return;", fn)

    def test_chart_is_at_least_half_the_screen(self):
        vh = re.search(r"\.coin-card \.chart \{ height: max\(\d+px, (\d+)vh\)", CSS)
        self.assertGreaterEqual(int(vh.group(1)), 50)


class TestMobileApp(unittest.TestCase):
    def test_shortcuts_only_open_screens(self):
        self.assertEqual([(s["name"], s["url"]) for s in MAN["shortcuts"]],
                         [("Açık işlemler", "/#portfolio"), ("Neden işlem yok?", "/#why"), ("Sağlık", "/#health")])
        links = re.search(r"const LINKS = \{(.*)\};", JS).group(1)
        self.assertEqual(re.findall(r"(\w+): ", links), ["why", "health"])
        self.assertNotIn("act(", links)

    def test_page_and_worker_carry_the_same_version(self):
        self.assertEqual(re.search(r'VERSION = "([^"]+)"', SW).group(1), re.search(r'APP_SHELL = "([^"]+)"', JS).group(1))

    def test_no_push_promise(self):
        self.assertNotRegex(HTML + JS, r"PushManager|requestPermission|[Pp]anel bildirim")

    def test_maskable_icon_stays_in_safe_circle(self):
        """Android simgeyi daire keser: parlak cizim merkezden %40 yaricap icinde kalmali."""
        w, h, px = png(STATIC / "icons" / "maskable-512.png")
        far = max(((x - w / 2) ** 2 + (y - h / 2) ** 2) ** .5 for y in range(0, h, 2) for x in range(0, w, 2) if max(px(x, y)) > 110)
        self.assertLessEqual(far, w * .4)


def png(path):
    """Kucuk PNG okuyucu (8 bit RGB/RGBA, taramasiz): testte yeni bagimlilik yok."""
    raw, i, data = path.read_bytes(), 8, b""
    while i < len(raw):
        n, kind = struct.unpack(">I4s", raw[i:i + 8])
        body = raw[i + 8:i + 8 + n]
        if kind == b"IHDR":
            w, h, depth, color, _, _, inter = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            data += body
        i += 12 + n
    assert depth == 8 and color in (2, 6) and not inter, (depth, color, inter)
    bpp, flat, rows, prev = (3 if color == 2 else 4), zlib.decompress(data), [], None
    stride = w * bpp
    prev = bytearray(stride)
    for y in range(h):
        f, line = flat[y * (stride + 1)], bytearray(flat[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0
            b, c = prev[x], prev[x - bpp] if x >= bpp else 0
            if f == 1:
                line[x] = (line[x] + a) & 255
            elif f == 2:
                line[x] = (line[x] + b) & 255
            elif f == 3:
                line[x] = (line[x] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(line)
        prev = line
    return w, h, lambda x, y: rows[y][x * bpp:x * bpp + 3]


if __name__ == "__main__":
    unittest.main()

"""Faz 2 (docs/YONETICI_PROMPT.md 6.1): Ana Sayfa — yapilacak karti, 'neden islem yok' hunisi, stopa uzaklik, saglik."""
import re
import sqlite3
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from bot import addon_shadow, fmt, tol_shadow, views
from bot.engine import COMMANDS, Engine
from tests.test_parity import Env
from tests.test_saglik import base_kw, closed

STATIC = Path(__file__).resolve().parent.parent / "dashboard" / "static"
TF = 7_200_000
NOW = 1_766_570_400_000 // TF * TF + 40 * 60_000   # mum acilisindan 40 dk sonra
CFG = types.SimpleNamespace(timeframe_ms=TF, strategy="supertrend", fixed=False)


def db(rows):
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE signals(id INTEGER PRIMARY KEY, ts INTEGER, symbol TEXT, side TEXT, action TEXT, detail TEXT)")
    c.executemany("INSERT INTO signals(ts,symbol,side,action,detail) VALUES(?,?,?,?,?)", sorted(rows, key=lambda r: r[0]))   # bot zaman sirasiyla yazar
    return c


def scan(bar_ago, sym, side=None, fresh=True, blocks="[]", at=60_000):
    return (NOW // TF * TF - bar_ago * TF + at, sym, side, "analyzed", '{"blocks": %s, "fresh": %s}' % (blocks, str(fresh).lower()))


def act(bar_ago, sym, action, at=120_000):
    return (NOW // TF * TF - bar_ago * TF + at, sym, "long", action, "null")


class TestFunnel(unittest.TestCase):
    def why(self, rows, period="24h", cfg=CFG, now=NOW):
        r = views.why_no_trade(db(rows), cfg, period, now)
        self.assertEqual(r["signals"], r["dropped"] + r["opened"] + r["waiting"])   # huni kapali: hic sinyal kaybolmaz
        return r

    def test_every_signal_has_a_fate(self):
        r = self.why([scan(1, "A"), scan(1, "B", "long"), scan(1, "C", "long"), scan(1, "D", "short", fresh=False),
                      scan(1, "E", None, blocks='["Stop %7.10 > max %6 (volatilite çok yüksek)"]'), scan(1, "F", "long"),
                      scan(1, "G", "long"), act(1, "B", "opened"), act(1, "C", "skipped_dominance"),
                      act(1, "G", "awaiting_confirm"), scan(0, "A")])
        self.assertEqual((r["scanned"], r["signals"], r["opened"], r["waiting"], r["dropped"]), (8, 6, 1, 1, 4))
        self.assertEqual({x["why"]: x["n"] for x in r["reasons"]}, {"skipped_dominance": 1, "stale": 1, "wide": 1, "unknown": 1})
        self.assertTrue(all(x["text"] and "_" not in x["text"] for x in r["reasons"] + r["items"]))

    def test_restart_does_not_count_twice(self):
        r = self.why([scan(0, "A"), scan(0, "A", at=900_000), scan(0, "B", "long"), scan(0, "B", "long", at=900_000),
                      act(0, "B", "awaiting_confirm"), act(0, "B", "opened", at=950_000)], "last")
        self.assertEqual((r["scanned"], r["coins"], r["bars"], r["signals"], r["opened"], r["waiting"]), (2, 2, 1, 1, 1, 0))

    def test_outcome_of_other_bar_not_used(self):
        r = self.why([scan(1, "A", "long"), act(0, "A", "opened"), scan(0, "A")])
        self.assertEqual((r["opened"], r["reasons"][0]["why"]), (0, "unknown"))

    def test_no_signal_is_normal_but_no_promise(self):
        r = self.why([scan(k, "A") for k in range(12)])
        self.assertEqual((r["bars"], r["bars_expected"], r["signals"]), (12, 12, 0))
        self.assertIn("trend dönmedi", r["answer"])
        self.assertIn("%63", " ".join(r["notes"]))
        fixed = types.SimpleNamespace(timeframe_ms=TF, strategy="supertrend", fixed=True)
        self.assertEqual(self.why([scan(0, "A")], cfg=fixed)["notes"],
                         ["Bu sürede eksik tarama yok (1 mumun hepsi tarandı)."])   # olcum yalniz ST semasi icin

    def test_missed_bars_are_told(self):
        r = self.why([scan(k, "A") for k in (0, 1, 5, 11)])
        self.assertEqual((r["bars"], r["bars_expected"]), (4, 12))
        self.assertIn("8 tanesi taranmadı", " ".join(r["notes"]))
        r = self.why([scan(1, "A"), scan(2, "A")], now=NOW - 30 * 60_000)   # yeni mum, tarama daha basliyor
        self.assertNotIn("taranmadı", " ".join(r["notes"]))

    def test_no_missed_bar_is_said_too(self):
        """Eksik yoksa kart susmaz (kullanici 25.12.2026: '24 saat'e basinca bir sey cikmiyor')."""
        full = [scan(k, "A") for k in range(12)]
        self.assertIn("eksik tarama yok (12 mumun hepsi", " ".join(self.why(full)["notes"]))
        self.assertNotIn("eksik tarama yok", " ".join(self.why(full[1:5])["notes"]))
        self.assertNotIn("eksik tarama yok", " ".join(self.why(full, "last")["notes"]))

    def test_waiting_card_is_not_blank(self):
        js = (Path(__file__).resolve().parent.parent / "dashboard/static/app.js").read_text(encoding="utf-8")
        body = js[js.index("function loadWhy"):js.index("function renderWhy")]
        self.assertIn('empty("Yükleniyor…")', body)

    def test_empty_db_and_bad_period(self):
        for c in (None, db([]), sqlite3.connect(":memory:")):
            r = views.why_no_trade(c, CFG, "24h", NOW)
            self.assertEqual((r["scanned"], r["answer"]), (0, "Henüz tarama kaydı yok."))
        with self.assertRaises(ValueError):
            views.why_no_trade(None, CFG, "1y", NOW)

    def test_bot_off_whole_day(self):
        r = self.why([scan(30, "A")])
        self.assertEqual(r["scanned"], 0)
        self.assertIn("bot kapalı olabilir", r["answer"])


class TestEngineLogsEveryDrop(unittest.TestCase):
    """Once: kilit, kilitli coin ve yer kalmamasi kayit birakmiyordu; 'neden' cevabi eksik kaliyordu."""

    def an(self, sym):
        return types.SimpleNamespace(symbol=sym, adx=1.0, bar_ts=int(time.time() * 1000), signal=types.SimpleNamespace(side="long"))

    def run_with(self, prep, syms=("X/USDT",)):
        h = Env().h
        h.st.conn.execute("DELETE FROM signals")
        h.eng.cfg.max_open_positions = 30
        prep(h)
        with mock.patch.object(h.eng, "handle_signal") as hs:
            h.eng._open_candidates([(self.an(s), None, None) for s in syms])
        return hs.call_count, [r[0] for r in h.st.conn.execute("SELECT action FROM signals ORDER BY id")]

    def test_drops(self):
        self.assertEqual(self.run_with(lambda h: setattr(h.eng, "reconciled", False)), (0, ["skipped_unreconciled"]))
        self.assertEqual(self.run_with(lambda h: h.st.set("blocked_symbols", ["X/USDT"])), (0, ["skipped_blocked"]))
        self.assertEqual(self.run_with(lambda h: h.st.set("paused", True)), (0, ["skipped_guard"]))
        self.assertEqual(self.run_with(lambda h: None, ("A/USDT",)), (0, ["skipped_open_position"]))

    def test_slots(self):
        def one_slot(h):
            h.eng.cfg.max_open_positions = len(h.st.open_trades()) + 1
        self.assertEqual(self.run_with(one_slot, ("X/USDT", "Y/USDT", "Z/USDT")), (1, ["skipped_max_positions"] * 2))

    def test_failed_order_is_logged(self):
        from bot.execution import ExecutionError
        h = Env().h
        t = h.st.open_trades()[0]
        sig = types.SimpleNamespace(symbol="X/USDT", side="long", sl_dist=t.entry_price * .02, entry_ref=t.entry_price,
                                    bar_ts=t.opened_bar_ts, atr=1.0)
        an = types.SimpleNamespace(symbol="X/USDT", signal=sig, adx=25.0, rsi=50.0)
        with mock.patch.object(h.eng.broker, "last_price", return_value=t.entry_price), \
                mock.patch.object(h.eng, "plan_for"), \
                mock.patch.object(h.eng.broker, "open_position", side_effect=ExecutionError("x")):
            h.eng.cfg.max_open_positions = 30
            self.assertIsNone(h.eng.execute(an))
        self.assertEqual(h.st.conn.execute("SELECT action FROM signals ORDER BY id DESC").fetchone()[0], "open_failed")


class TestTodo(unittest.TestCase):
    def keys(self, kw=None, **extra):
        return [t["key"] for t in views.todo(views.health(**base_kw(**(kw or {}))), **extra)]

    def test_nothing_to_do(self):
        self.assertEqual(self.keys(), [])

    def test_fixed_priority(self):
        worst = dict(must_close=1, vault_locked=True, alive_ms=1, paused=True, backup={"key": False, "files": [], "error": None})
        self.assertEqual(self.keys(worst, pending=2, reconciled=False, shadows_ready=["F1b"]),
                         ["unprotected", "vault", "data", "guard", "pending", "backup", "shadow"])

    def test_each_guard_and_data_problem(self):
        now = base_kw()["now_ms"]
        for kw in ({"paused": True}, {"equity": 1999.0}, {"closed_today": [closed(-200.0, now)]},
                   {"recent_closed": [closed(-1.0, now - i) for i in range(6)]}):
            self.assertEqual(self.keys(kw), ["guard"], kw)
        for kw in ({"alive_ms": now - 31 * 60_000}, {"last_cycle_ms": now - 200 * 60_000}):
            self.assertEqual(self.keys(kw), ["data"], kw)
        self.assertEqual(self.keys({"last_cycle_ms": None}), [])      # yeni acildi: ariza degil

    def test_backup_older_than_three_days(self):
        for name, want in (("20251221-1100", []), ("20251220-0300", ["backup"])):   # NOW = 24.12.2025 10:00 UTC
            self.assertEqual(self.keys({"backup": {"key": True, "files": [f"orion-yedek-{name}.orionbak"], "error": None}}), want)

    def test_every_target_exists_in_panel(self):
        js = (STATIC / "app.js").read_text(encoding="utf-8")
        src = Path(views.__file__).read_text(encoding="utf-8")
        body = src[src.index("def todo("):src.index("# ----", src.index("def todo("))]
        gos = set(re.findall(r'"(portfolio|settings|health|scanner|backup|shadow)"(?:, "\w+")?\)', body))
        self.assertGreaterEqual(len(gos), 5)
        sheets = js[js.index("const SHEETS"):js.index("function renderTodo")]
        for g in gos:
            self.assertTrue(re.search(rf"\b{g}:", sheets) or re.search(rf"\b{g}: load", js), g)


class TestShadowReady(unittest.TestCase):
    def test_counts_only(self):
        day = 86_400_000
        c = sqlite3.connect(":memory:")
        self.assertFalse(addon_shadow.ready(c) or tol_shadow.ready(c))
        c.execute("CREATE TABLE addon_shadow(status TEXT, add_ts INTEGER)")
        c.execute("CREATE TABLE tol_shadow(variant TEXT)")
        c.execute("CREATE TABLE kv(key TEXT, value TEXT)")
        c.executemany("INSERT INTO addon_shadow VALUES('kapali',?)", [(day,)] * addon_shadow.READY_N)
        c.executemany("INSERT INTO tol_shadow VALUES('esneme')", [()] * tol_shadow.READY_N)
        c.execute("INSERT INTO kv VALUES(?,?)", (tol_shadow.START_KEY, str(day)))
        for m in (addon_shadow, tol_shadow):
            self.assertFalse(m.ready(c, day + m.READY_DAYS * day - 1))
            self.assertTrue(m.ready(c, day + m.READY_DAYS * day))


class TestPanelAndTelegram(unittest.TestCase):
    def test_same_numbers(self):
        e = Env()
        now = int(time.time() * 1000)
        e.h.st.conn.execute("DELETE FROM signals")
        for s in ("A/USDT", "B/USDT"):
            e.h.st.log_signal(s, "long" if s[0] == "B" else None, "analyzed", {"fresh": True})
        e.h.st.log_signal("B/USDT", "long", "skipped_guard", "x")
        d = e.api.why("last")["data"]
        self.assertEqual((d["scanned"], d["signals"], d["dropped"]), (2, 1, 1))
        t = e.tg("/neden")
        self.assertIn("2 coin × 1 mum tarandı → 1 sinyal → 1 elendi → 0 açıldı", t)
        self.assertIn("koruma kilidi devredeydi", t)
        self.assertEqual(t.count("Neden yeni işlem yok?"), 3)
        self.assertIn("neden", Engine.QUICK_COMMANDS)
        self.assertIn("neden", [c for c, _ in COMMANDS])
        self.assertLess(d["since"], now + 1)

    def test_home_endpoint_reads_only(self):
        e = Env()
        d = e.api.home()["data"]
        self.assertEqual(d["health"]["open_count"], len(e.h.st.open_trades()))
        self.assertIsNone(d["dom"])
        e.h.st.set("dom:state", {"regime": "R1", "btc": 2.0, "alt": 0.5, "btc_d": 54.6, "ts": 1})
        dom = e.api.home()["data"]["dom"]
        self.assertEqual((dom["text"], dom["stale"]), ("Bitcoin önde", True))     # eski olcum canli gibi gosterilmez

    def test_stop_distance(self):
        e = Env()
        t = next(x for x in e.h.st.open_trades())
        for mark, want in ((t.sl * (1.05 if t.side == "long" else 0.95), None), (t.sl, 0.0), (t.sl * (0.9 if t.side == "long" else 1.1), 0.0)):
            got = views.position_rows([t], lambda s: mark, 5)[0]["stop_dist_pct"]
            self.assertAlmostEqual(got, abs(mark - t.sl) / mark * 100 if want is None else want)
        self.assertIsNone(views.position_rows([t], lambda s: None, 5)[0]["stop_dist_pct"])
        self.assertTrue(all("stop_dist_pct" in p for p in e.api.stream_tick([])["positions"]))


class TestHomeLayout(unittest.TestCase):
    HTML = (STATIC / "index.html").read_text(encoding="utf-8")

    def test_order_and_removed_blocks(self):
        home = self.HTML[self.HTML.index('id="tab-home"'):self.HTML.index('id="tab-markets"')]
        order = [home.index(f'id="{i}"') for i in ("home-equity", "home-todo", "home-pos", "why", "home-watch", "home-btc")]
        self.assertEqual(order, sorted(order))
        for gone in ("qnav", "ai-card", "orion-hero", "ov-trending", "ov-gainers"):
            self.assertNotIn(gone, home)
        for kept in ("ov-trending", "ov-gainers", "ov-global", 'id="watch"', "orion-hero", "ai-card"):
            self.assertIn(kept, self.HTML)                      # silinmedi, tasindi
        self.assertGreaterEqual(home.count("skel"), 5)          # yukleniyor durumu

    def test_offline_does_not_say_all_is_well(self):
        js = (STATIC / "app.js").read_text(encoding="utf-8")
        body = js[js.index("async function homeBlock"):js.index("function go(")]
        self.assertIn("Bota ulaşılamıyor", body)
        self.assertIn("eğri alınamadı", js)

    def test_codes_translated(self):
        for a in views._OUTCOMES:
            self.assertIn(a, fmt.ACTION_TEXT)


if __name__ == "__main__":
    unittest.main()

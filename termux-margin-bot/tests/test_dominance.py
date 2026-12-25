"""BTC + BTC.D matrisi (kullanici 24.12.2026; docs/orion/DOMINANS_PROMPT.md, E041/E042)."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bot import dominance as BD
from bot.storage import Storage
from orion.features import dominance as DM

TF = 2 * 3_600_000


def series(n, start=100.0, step=0.0, qv=30e6 * 12, t0=1_600_000_000_000):
    """orion satirlari (t, close, qv): her mum qv USDT (gunluk = 12 * qv)."""
    return [(t0 + i * TF, start * (1 + step) ** i, qv) for i in range(n)]


def as_candles(rows):
    """bot mum bicimi [t, o, h, l, c, v]; v * c = qv."""
    return [[t, c, c, c, c, qv / c] for t, c, qv in rows]


class TestMatrix(unittest.TestCase):
    def test_regimes_and_bands(self):
        self.assertEqual(DM.regime(2.0, 1.0), "R1")
        self.assertEqual(DM.regime(2.0, -1.0), "R2")
        self.assertEqual(DM.regime(0.5, -1.0), "R2")       # BTC yatay + D asagi
        self.assertEqual(DM.regime(-2.0, 1.0), "R3")
        self.assertEqual(DM.regime(-2.0, -1.0), "R4")
        self.assertEqual(DM.regime(0.5, 1.0), "R0")        # BTC yatay + D yukari: kullanici tanimlamadi
        self.assertEqual(DM.regime(2.0, 0.4), "R0")        # dominans bandi icinde
        self.assertEqual(DM.regime(1.0, -1.0), "R2")       # sinir: %1 yatay sayilir
        self.assertIsNone(DM.regime(None, 1.0))

    def test_allowed_rules(self):
        self.assertTrue(DM.allowed("E041", "R1", "long", "ETH"))
        self.assertFalse(DM.allowed("E041", "R1", "short", "ETH"))
        self.assertFalse(DM.allowed("E041", "R3", "long", "ETH"))
        self.assertTrue(DM.allowed("E041", "R4", "short", "ETH"))
        self.assertFalse(DM.allowed("E042", "R1", "long", "ETH"))   # ralliyi BTC surukler: alt long elenir
        self.assertTrue(DM.allowed("E042", "R1", "long", "BTC"))
        self.assertTrue(DM.allowed("E042", "R2", "long", "ETH"))
        self.assertIsNone(DM.allowed("E041", "R0", "long", "ETH"))
        self.assertIsNone(DM.allowed("E041", None, "long", "ETH"))


class TestProxy(unittest.TestCase):
    def setUp(self):
        n = 400
        self.rows = {"BTC": series(n, step=0.002)}
        for k in range(DM.MIN_ALTS + 2):
            self.rows[f"A{k}"] = series(n, step=-0.001 * (k % 3), qv=(20 + k) * 1e6 / 12 * 1.1)

    def test_weighted_basket_and_rel(self):
        alts, btc = DM.basket({s: DM.coin_returns(r) for s, r in self.rows.items()}), None
        btc = {t: r for t, r, _ in DM.coin_returns(self.rows["BTC"])}
        t = self.rows["BTC"][-1][0]
        m = DM.measure_at(t, alts, btc)
        self.assertAlmostEqual(m["btc"], (1.002 ** 12 - 1) * 100, places=9)
        w = {s: (20 + k) * 1e6 * 1.1 for k, s in enumerate(f"A{k}" for k in range(DM.MIN_ALTS + 2))}
        rets = {s: ((1 - 0.001 * (k % 3)) ** 12 - 1) * 100 for k, s in enumerate(w)}
        exp = sum(w[s] * rets[s] for s in w) / sum(w.values())
        self.assertAlmostEqual(m["alt"], exp, places=6)
        self.assertAlmostEqual(m["rel"], m["btc"] - exp, places=6)

    def test_illiquid_and_short_history_excluded(self):
        self.rows["THIN"] = series(400, step=0.5, qv=1e6)            # < 20M$ gunluk
        self.rows["NEW"] = series(100, step=0.5)                     # 30 gun gecmisi yok
        alts = DM.basket({s: DM.coin_returns(r) for s, r in self.rows.items()})
        t = self.rows["BTC"][-1][0]
        self.assertEqual(alts[t][0], DM.MIN_ALTS + 2)

    def test_no_lookahead(self):
        old = DM.MIN_ALTS
        DM.MIN_ALTS = 1
        try:
            self.assertEqual(DM.lookahead_check(self.rows), [])
        finally:
            DM.MIN_ALTS = old

    def test_live_equals_research_definition(self):
        """Canli vekil (bot mum onbellegi) = gecmis testteki tanim (orion), ayni veride."""
        live = BD.proxy_from_candles({f"{s}/USDT:USDT": as_candles(r) for s, r in self.rows.items()}, TF)
        alts = DM.basket({s: DM.coin_returns(r) for s, r in self.rows.items()})
        btc = {t: r for t, r, _ in DM.coin_returns(self.rows["BTC"])}
        ref = DM.measure_at(self.rows["BTC"][-1][0], alts, btc)
        for k in ("btc", "alt", "rel", "regime"):
            self.assertAlmostEqual(live[k], ref[k], places=6) if k != "regime" else self.assertEqual(live[k], ref[k])
        self.assertEqual(live["n_alts"], DM.MIN_ALTS + 2)

    def test_too_few_alts_no_measure(self):
        live = BD.proxy_from_candles({"BTC/USDT": as_candles(self.rows["BTC"]), "A0/USDT": as_candles(self.rows["A0"])}, TF)
        self.assertIsNone(live["alt"])
        self.assertIsNone(live["regime"])


def cg(pct=56.5, usd=3.0e12, btc=31_000_000.0):
    return {"data": {"market_cap_percentage": {"btc": pct}, "total_market_cap": {"usd": usd, "btc": btc}}}


class TestLiveState(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.st = Storage(Path(d.name) / "s.sqlite3")
        self.addCleanup(self.st.close)

    def test_fetch_global(self):
        pct, px = BD.fetch_global(lambda url: cg())
        self.assertEqual(pct, 56.5)
        self.assertAlmostEqual(px, 3.0e12 / 31e6)
        self.assertIsNone(BD.fetch_global(lambda url: {"data": {}}))

    def test_chg24_needs_24h_history(self):
        now = 10 * 86_400_000
        self.assertIsNone(BD.chg24([[now, 56.0, 1]], now))
        h = [[now - 24 * 3_600_000, 55.0, 1], [now - 2 * 3_600_000, 55.5, 1], [now, 56.0, 1]]
        self.assertAlmostEqual(BD.chg24(h, now), 1.0)
        self.assertIsNone(BD.chg24([[now - 30 * 3_600_000, 50.0, 1], [now, 56.0, 1]], now))

    def test_update_writes_state_and_log_and_survives_http_error(self):
        st = BD.update(self.st, {}, TF, 1_000, http_get=lambda url: cg())
        self.assertEqual(st["btc_d"], 56.5)
        self.assertIsNone(st["regime"])
        self.assertEqual(self.st.get("dom:state")["btc_d"], 56.5)
        n = self.st.conn.execute("SELECT COUNT(*) FROM signals WHERE symbol='BTC.D' AND action='dom'").fetchone()[0]
        self.assertEqual(n, 1)

        def boom(url):
            raise OSError("ag yok")
        st2 = BD.update(self.st, {}, TF, 2_000, http_get=boom)
        self.assertEqual(st2["btc_d"], 56.5)                  # son gercek deger (3 saatten taze)
        st3 = BD.update(self.st, {}, TF, 2_000 + 4 * 3_600_000, http_get=None)
        self.assertIsNone(st3["btc_d"])                       # bayat gercek deger canli gibi gosterilmez

    def test_decide(self):
        cfg = SimpleNamespace(is_live=False, dom_filter="matris")
        st = {"ts": 1_000, "regime": "R3"}
        self.assertFalse(BD.decide(cfg, st, "long", "ETH/USDT", 2_000, TF))
        self.assertTrue(BD.decide(cfg, st, "short", "ETH/USDT", 2_000, TF))
        self.assertIsNone(BD.decide(cfg, st, "long", "ETH/USDT", 1_000 + TF + 700_000, TF))   # bayat durum
        self.assertIsNone(BD.decide(cfg, None, "long", "ETH/USDT", 2_000, TF))
        self.assertIsNone(BD.decide(SimpleNamespace(is_live=True, dom_filter="matris"), st, "long", "E/USDT", 2_000, TF))
        self.assertIsNone(BD.decide(SimpleNamespace(is_live=False, dom_filter="kapali"), st, "long", "E/USDT", 2_000, TF))
        alt = SimpleNamespace(is_live=False, dom_filter="alt")
        self.assertFalse(BD.decide(alt, {"ts": 1_000, "regime": "R1"}, "long", "ETH/USDT:USDT", 2_000, TF))
        self.assertTrue(BD.decide(alt, {"ts": 1_000, "regime": "R1"}, "long", "BTC/USDT:USDT", 2_000, TF))

    def test_text_no_fake_values(self):
        cfg = SimpleNamespace(is_live=False, dom_filter="kapali")
        self.assertIn("Henuz olcum yok", BD.text(cfg, None, 0))
        t = BD.text(cfg, {"ts": 0, "regime": None, "btc": None, "alt": None, "rel": None, "n_alts": 0,
                          "btc_d": None, "btc_d_chg24": None}, 60_000)
        self.assertIn("—", t)
        self.assertIn("garantisi yok", t)


class TestConfig(unittest.TestCase):
    def test_default_off_and_validation(self):
        from bot.config import ConfigError, Settings
        self.assertEqual(Settings().dom_filter, "kapali")
        from tests.test_supertrend import st_settings
        with self.assertRaises(ConfigError):
            st_settings(dom_filter="acik").validate()
        st_settings(dom_filter="alt").validate()


class TestAyarKnowsEveryExampleKey(unittest.TestCase):
    def test_every_env_example_key_settable(self):
        """Telefonda 25.12.2026: `ayar DOM_FILTER=matris` -> "bilinmeyen ayar". .env.example'daki her anahtar bilinmeli."""
        import re

        from bot.config import _known_keys
        example = Path(__file__).resolve().parent.parent / ".env.example"
        keys = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", example.read_text(encoding="utf-8"), flags=re.M))
        self.assertIn("DOM_FILTER", keys)
        self.assertEqual(sorted(keys - _known_keys()), [])

    def test_ayar_dom_filter(self):
        import io
        from contextlib import redirect_stdout

        from bot.__main__ import cmd_set
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        env = Path(d.name) / ".env"
        env.write_text("TELEGRAM_BOT_TOKEN=123456:" + "A" * 35 + "\nTELEGRAM_CHAT_ID=42\n", encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cmd_set(["DOM_FILTER=matris"], base=d.name), 0)
            self.assertNotEqual(cmd_set(["DOM_FILTER=acik"], base=d.name), 0)      # gecersiz deger reddedilir
        self.assertIn("DOM_FILTER=matris", env.read_text(encoding="utf-8"))
        self.assertNotIn("DOM_FILTER=acik", env.read_text(encoding="utf-8"))


class TestEngine(unittest.TestCase):
    SYMS = ("A/USDT", "B/USDT", "C/USDT")       # harness: A long, B short, C long

    def run_with(self, regime, **kw):
        from tests.test_supertrend import StHarness
        h = StHarness(symbols=self.SYMS, **kw)
        fake = {"btc": -2.0, "alt": -1.0, "rel": -1.0, "n_alts": 30, "bar_ts": 0, "regime": regime}
        with mock.patch.object(BD, "proxy_from_candles", return_value=fake):
            h.eng.run_cycle()
        return h

    def test_filter_drops_against_matrix(self):
        h = self.run_with("R4", dom_filter="matris")              # BTC asagi + D asagi -> yalniz short
        self.assertEqual(sorted(t.symbol for t in h.st.open_trades()), ["B/USDT"])
        n = h.st.conn.execute("SELECT COUNT(*) FROM signals WHERE action='skipped_dominance'").fetchone()[0]
        self.assertEqual(n, 2)
        self.assertTrue(any("BTC.D filtresi" in m for m in (x["text"] for x in h.tg.sent)))

    def test_off_only_measures(self):
        h = self.run_with("R4")
        self.assertEqual(len(h.st.open_trades()), 3)
        self.assertEqual(h.st.get("dom:state")["regime"], "R4")

    def test_unknown_regime_no_filter(self):
        h = self.run_with(None, dom_filter="matris")
        self.assertEqual(len(h.st.open_trades()), 3)

    def test_fast_entry_waits_for_bar_state(self):
        from tests.test_fast_entry import armed_live, recorder
        from tests.test_supertrend import StHarness
        h = StHarness(symbols=self.SYMS, fast_entry=True, dom_filter="matris")
        h.eng.live = {**h.eng.live, "analyses": armed_live("C/USDT")}
        ev = recorder(h)
        fake = {"btc": 2.0, "alt": 3.0, "rel": -1.0, "n_alts": 30, "bar_ts": 0, "regime": "R2"}
        with mock.patch.object(BD, "proxy_from_candles", return_value=fake):
            h.eng.run_cycle()
        self.assertEqual([e for e in ev if e[0] == "ac"][0], ("ac", "C/USDT"))
        self.assertGreater(ev.index(("ac", "C/USDT")), ev.index(("tara", "B/USDT")))   # tur sonunda acildi
        self.assertEqual(sorted(t.symbol for t in h.st.open_trades()), ["A/USDT", "C/USDT"])

    def test_command_and_cli_readonly(self):
        h = self.run_with("R2")
        h.eng.cmd_dominans([])
        self.assertIn("R2", h.tg.sent[-1]["text"])
        import io
        from contextlib import redirect_stdout

        from bot.__main__ import cmd_dominance
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cmd_dominance([], cfg=h.cfg, db_path=h.cfg.data_dir / "s.sqlite3"), 0)
        self.assertIn("likidite altcoinlere", out.getvalue())


if __name__ == "__main__":
    unittest.main()

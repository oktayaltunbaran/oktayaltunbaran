"""S1 /saglik (docs/AJAN_EKIBI_PROMPT.md §4): tek mesajda bot sagligi.

Tek hesap yeri bot/views.health (saf fonksiyon); Telegram /saglik, panel /api/health ve
`python main.py saglik` ayni sonucu verir (sayi esligi). Veri yoksa "—", uydurma yok."""
import contextlib
import http.client
import io
import json
import re
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from bot import __main__ as cli
from bot import backup as B
from bot import views
from bot.engine import COMMANDS, Engine
from bot.risk import utc_day_start_ms
from bot.storage import Trade
from dashboard.api import DashboardAPI
from dashboard.server import Dashboard
from tests.test_engine import Harness

NOW = 1_766_570_400_000  # 24.12.2025 10:00 UTC
MIN = 60_000
DAY = 86_400_000


def base_kw(**kw):
    d = dict(now_ms=NOW, mode="paper", auto=True, paused=False, alive_ms=NOW - 2 * MIN,
             last_cycle_ms=NOW - 10 * MIN, cycle_seconds=42.0, next_cycle_ms=NOW + 50 * MIN,
             open_count=3, max_open=27, closed_today=[], recent_closed=[], max_daily_loss=200.0, max_streak=6,
             equity=10_000.0, min_equity=2000.0, drift_state={"status": "bant", "n": 12}, fast_entry=True,
             fast_entry_n=40, backup_last_day=utc_day_start_ms(NOW),
             backup={"key": True, "files": ["orion-yedek-20251224-0300.orionbak"], "error": None},
             vault_locked=False)
    d.update(kw)
    return d


def closed(pnl, at, mode="paper", i=None):
    return Trade(mode=mode, exchange="binance", symbol="X/USDT", side="long", qty=1, contract_size=1, entry_price=100,
                 initial_sl=99, sl=99, tp=0, risk_usdt=1, notional_usdt=100, opened_at=at - 1000, opened_bar_ts=0,
                 status="closed", closed_at=at, exit_price=100, pnl_usdt=pnl, id=i)


def strip(s):
    return re.sub(r"</?[a-z]+>", "", s).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


class TestHealthPure(unittest.TestCase):
    def test_all_good(self):
        h = views.health(**base_kw())
        self.assertEqual(h["warnings"], [])
        self.assertTrue(h["ok"])
        self.assertEqual(h["alive_age_min"], 2)
        self.assertEqual(h["backup_newest"], "orion-yedek-20251224-0300.orionbak")
        self.assertEqual(h["backup_age_days"], 0)
        t = views.health_text(h)
        self.assertIn("Durum: ✅ iyi", t)
        self.assertIn("3/27", t)
        self.assertIn("PAPER", t)
        self.assertIn("N=40", t)

    def test_missing_data_is_dash_not_invented(self):
        h = views.health(**base_kw(alive_ms=None, last_cycle_ms=None, cycle_seconds=None, next_cycle_ms=0,
                                   equity=None, drift_state=None, backup_last_day=None))
        self.assertIsNone(h["alive_age_min"])
        self.assertIsNone(h["cycle_age_min"])
        self.assertIsNone(h["next_cycle_ms"])
        t = views.health_text(h)
        self.assertIn("Yasam isareti: —", t)
        self.assertIn("Son tur: —", t)
        self.assertIn("Bakiye: —", t)
        self.assertIn("Sapma bekcisi: —", t)

    def test_warnings(self):
        h = views.health(**base_kw(alive_ms=NOW - 31 * MIN))
        self.assertFalse(h["ok"])
        self.assertTrue(any("yaşam" in w for w in h["warnings"]))
        h = views.health(**base_kw(last_cycle_ms=NOW - 181 * MIN))
        self.assertTrue(any("son tur" in w for w in h["warnings"]))
        h = views.health(**base_kw(backup={"key": True, "files": ["orion-yedek-20251221-0300.orionbak"],
                                           "error": None}))
        self.assertEqual(h["backup_age_days"], 3)
        self.assertTrue(any("yedek" in w for w in h["warnings"]))
        h = views.health(**base_kw(backup={"key": False, "files": [], "error": None}))
        self.assertTrue(any("yedek" in w for w in h["warnings"]))
        h = views.health(**base_kw(backup={"key": None, "files": None, "error": "PermissionError"}))
        self.assertTrue(any("yedek" in w for w in h["warnings"]))
        self.assertIn("⚠️ dikkat:", views.health_text(h))

    def test_locks_same_rule_as_risk_engine(self):
        h = views.health(**base_kw(paused=True))
        self.assertTrue(any("duraklat" in w for w in h["warnings"]))
        day = [closed(-150, NOW - 2 * MIN), closed(-60, NOW - MIN)]
        h = views.health(**base_kw(closed_today=day, recent_closed=day, max_streak=2))
        self.assertEqual(h["day_pnl"], views.day_pnl(day))
        self.assertEqual(h["loss_streak"], views.loss_streak(day))
        self.assertTrue(any("günlük kayıp" in w for w in h["warnings"]))
        self.assertTrue(any("üst üste kayıp" in w for w in h["warnings"]))
        h = views.health(**base_kw(equity=1999.0))
        self.assertTrue(any("alt sınır" in w for w in h["warnings"]))
        h = views.health(**base_kw(vault_locked=True))
        self.assertTrue(any("kasa" in w for w in h["warnings"]))

    def test_backup_scan_survives_errors(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(B, "backups", side_effect=PermissionError("izin yok")):
                r = views.backup_scan(Path(td), Path(td))
            self.assertIsNone(r["files"])
            self.assertIn("PermissionError", r["error"])
            with mock.patch.object(B, "default_dir", return_value=Path(td) / "yedek"):
                (Path(td) / "yedek").mkdir()
                for n in ("orion-yedek-20251222-0300.orionbak", "orion-yedek-20251223-0300.orionbak"):
                    (Path(td) / "yedek" / n).write_bytes(b"x")
                r = views.backup_scan(Path(td), Path(td))
            self.assertEqual(r["files"][-1], "orion-yedek-20251223-0300.orionbak")
            self.assertFalse(r["key"])


class TestHealthChannels(unittest.TestCase):
    """Telegram = panel = CLI: ayni DB, ayni an, ayni metin/sayilar."""

    def setUp(self):
        self.h = Harness(max_open_positions=27)
        st = self.h.st
        day0 = utc_day_start_ms()
        now = int(time.time() * 1000)
        for i, p in enumerate((-1.0, 2.5, -0.75, -0.5)):
            st.insert_trade(closed(p, max(day0, now - 3_600_000) + i * 1000))
        st.insert_trade(closed(-9.0, day0 - DAY))   # dun: gunluk K/Z'ye girmez
        st.set("alive_ms", now - 5 * MIN)
        st.set("drift:state", {"status": "bant", "n": 4})
        st.set("backup:last_day", day0)
        self.h.eng.live = {**self.h.eng.live, "last_cycle_ms": now - 7 * MIN, "cycle_seconds": 33.2}
        self.h.eng.next_cycle_ms = now + 60 * MIN
        self.now = now
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.p_dir = mock.patch.object(B, "default_dir", return_value=Path(self.td.name) / "yedek")
        self.p_now = mock.patch.object(views, "_now_ms", return_value=now)
        self.p_dir.start()
        self.p_now.start()
        self.addCleanup(self.p_dir.stop)
        self.addCleanup(self.p_now.stop)

    def telegram(self):
        before = len(self.h.tg.sent)
        self.h.cmd("/saglik")
        return self.h.tg.sent[before:]

    def test_command_registered(self):
        self.assertIn("saglik", Engine.QUICK_COMMANDS)
        self.assertIn("saglik", [c for c, _ in COMMANDS])
        sent = self.telegram()
        self.assertEqual(len(sent), 1)
        self.assertIn("Saglik", sent[0]["text"])
        self.assertIn("Durum:", sent[0]["text"])

    def test_quick_during_cycle(self):
        self.h.tg.get_updates = lambda timeout=0: [{"message": {"chat": {"id": 42}, "text": "/saglik"}}]
        self.h.eng._quick_at = 0
        before = len(self.h.tg.sent)
        self.h.eng.poll_quick()
        self.assertEqual(self.h.eng._deferred, [])
        self.assertIn("Saglik", self.h.tg.sent[before]["text"])

    def test_parity_telegram_panel_cli(self):
        tg_text = self.telegram()[0]["text"]
        api = DashboardAPI(self.h.cfg, self.h.eng, db_path=self.h.cfg.data_dir / "e.sqlite3")
        j = api.health()
        self.assertEqual(j["kind"], "computed")
        d = j["data"]
        json.dumps(d)   # JSON'a donusebilir
        self.assertEqual(views.health_text(d), tg_text)
        risk = api.risk()["data"]
        self.assertEqual(d["day_pnl"], risk["day_pnl"])
        self.assertEqual(d["loss_streak"], risk["loss_streak"])
        self.assertEqual(d["open_count"], risk["open_positions"])
        self.assertEqual(d["equity"], risk["equity"])
        self.assertAlmostEqual(d["day_pnl"], 0.25)
        self.assertEqual(d["loss_streak"], 2)
        self.assertEqual(d["alive_age_min"], 5)
        # CLI: calisan surec yok -> tur bilgisi yok; geri kalan her sey ayni
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.cmd_health([], cfg=self.h.cfg, db_path=self.h.cfg.data_dir / "e.sqlite3")
        self.assertEqual(rc, 0)
        c = views.health_from_storage(None, self.h.cfg)  # yalniz ayar tabanli sabitler icin
        self.assertIsNotNone(c)
        cli_txt = out.getvalue()
        self.assertIn("Saglik", cli_txt)
        self.assertNotIn("<b>", cli_txt)
        for line in strip(tg_text).splitlines():
            if line.startswith(("Son tur", "Durum")):
                continue
            self.assertIn(line, cli_txt)

    def test_cli_read_only_and_missing_db(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.cmd_health([], cfg=self.h.cfg, db_path=Path(self.td.name) / "yok.sqlite3")
        self.assertEqual(rc, 3)
        uris = []
        real = sqlite3.connect

        def spy(*a, **k):
            uris.append(a[0])
            return real(*a, **k)
        with mock.patch("sqlite3.connect", side_effect=spy), contextlib.redirect_stdout(io.StringIO()):
            cli.cmd_health([], cfg=self.h.cfg, db_path=self.h.cfg.data_dir / "e.sqlite3")
        self.assertTrue(uris and all("mode=ro" in u for u in uris), uris)

    def test_cli_routing(self):
        with mock.patch.object(cli, "cmd_health", return_value=0) as m:
            self.assertEqual(cli.main(["saglik"]), 0)
            self.assertEqual(cli.main(["health"]), 0)
        self.assertEqual(m.call_count, 2)
        self.assertIn("saglik", cli.__doc__)


class TestHealthHttp(unittest.TestCase):
    def test_auth_and_json(self):
        h = Harness()
        api = DashboardAPI(h.cfg, h.eng, db_path=h.cfg.data_dir / "e.sqlite3")
        dash = Dashboard(h.cfg, api=api, port=0).start()
        try:
            def get(cookie):
                c = http.client.HTTPConnection("127.0.0.1", dash.port, timeout=10)
                hd = {"Host": f"127.0.0.1:{dash.port}"}
                if cookie:
                    hd["Cookie"] = f"mb_auth={dash.token}"
                c.request("GET", "/api/health", headers=hd)
                r = c.getresponse()
                body = r.read()
                c.close()
                return r.status, body
            self.assertEqual(get(False)[0], 401)
            st, body = get(True)
            self.assertEqual(st, 200)
            d = json.loads(body)["data"]
            for k in ("mode", "auto", "paused", "open_count", "max_open", "warnings", "ok"):
                self.assertIn(k, d)
        finally:
            dash.stop()


if __name__ == "__main__":
    unittest.main()

"""Faz 3 (docs/YONETICI_PROMPT.md 6.2): Islemler ekrani — satir, ayrinti, stop tasima kaydi, gecmis, performans."""
import json
import re
import shutil
import subprocess
import types
import unittest
from pathlib import Path
from unittest import mock

from bot import drift, fmt, views
from bot.execution import PaperBroker
from bot.storage import Trade
from tests.test_parity import Env

STATIC = Path(__file__).resolve().parent.parent / "dashboard" / "static"
JS = (STATIC / "app.js").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
TF = 7_200_000
T0 = 1_766_570_400_000


def trade(**k):
    d = dict(mode="paper", exchange="binance", symbol="X/USDT", side="long", qty=10, contract_size=1, entry_price=100.0,
             initial_sl=96.0, sl=96.0, tp=0, risk_usdt=40.0, notional_usdt=1000.0, opened_at=T0 + TF + 600_000,
             opened_bar_ts=T0, liq_price=80.0, id=1)
    d.update(k)
    return Trade(**d)


class TestStopLog(unittest.TestCase):
    def an(self, t, line, bar):
        return types.SimpleNamespace(st_dir=t.direction, st_line=line, bar_ts=bar, atr=0.0, symbol=t.symbol)

    def test_trailing_moves_are_recorded_and_decision_unchanged(self):
        h = Env().h
        t = h.st.open_trades()[0]
        px = h.eng.broker.last_price(t.symbol)
        first, want = t.sl, []
        for k in (1, 2):
            new = t.sl + t.direction * abs(px - t.sl) * 0.2
            with mock.patch.object(h.eng.strategy, "st_stop", return_value=new):
                h.eng.manage_trailing(t, self.an(t, new, t.opened_bar_ts + k * TF))
            want.append(new)
            t = next(x for x in h.st.open_trades() if x.id == t.id)      # DB'den: kalici
            self.assertAlmostEqual(t.sl, new)
        self.assertEqual([round(x[2], 9) for x in t.meta["stops"]], [round(x, 9) for x in want])
        self.assertAlmostEqual(t.meta["stops"][0][1], first)
        self.assertEqual(len(t.meta["sl_moves"]), 2)      # paper kontrolunun kendi kaydi ayni kalir
        worse = t.sl - t.direction * 1e-3
        with mock.patch.object(h.eng.strategy, "st_stop", return_value=worse):
            h.eng.manage_trailing(t, self.an(t, worse, t.opened_bar_ts + 3 * TF))
        self.assertEqual(len(t.meta["stops"]), 2)         # stop yalniz lehte tasinir; tasinmayan yazilmaz

    def test_failed_move_is_not_recorded(self):
        h = Env().h
        t = h.st.open_trades()[0]
        new = t.sl + t.direction * abs(h.eng.broker.last_price(t.symbol) - t.sl) * 0.2
        with mock.patch.object(h.eng.strategy, "st_stop", return_value=new), \
                mock.patch.object(h.eng.broker, "move_stop", side_effect=RuntimeError("ag")):
            h.eng.manage_trailing(t, self.an(t, new, t.opened_bar_ts + TF))
        self.assertNotIn("stops", t.meta)
        self.assertNotEqual(t.sl, new)


class TestTimeline(unittest.TestCase):
    def test_events_in_order(self):
        t = trade(sl=98.0, status="closed", closed_at=T0 + 9 * TF, exit_price=98.0, exit_reason="IZ-STOP",
                  meta={"signal_close": 99.5, "stops": [[T0 + 3 * TF, 96.0, 97.0], [T0 + 5 * TF, 97.0, 98.0]]})
        r = views.trade_events(t, TF)
        self.assertEqual([e["kind"] for e in r["events"]], ["signal", "entry", "stop", "stop", "exit"])
        self.assertEqual((r["events"][0]["ts"], r["events"][0]["price"]), (T0 + TF, 99.5))
        self.assertEqual(r["events"][1]["delay_ms"], 600_000)
        self.assertFalse(r["stops_missing"])

    def test_old_moves_are_not_invented(self):
        r = views.trade_events(trade(sl=98.0), TF)
        self.assertEqual([e["kind"] for e in r["events"]], ["signal", "entry"])
        self.assertTrue(r["stops_missing"])
        self.assertTrue(views.trade_events(trade(sl=98.0, meta={"stops": [[T0, 97.0, 98.0]]}), TF)["stops_missing"])
        self.assertFalse(views.trade_events(trade(), TF)["stops_missing"])

    def test_exit_rule_matches_trade(self):
        self.assertIn("trend dönerse", views.exit_rule(trade()))
        self.assertIn("hedefe", views.exit_rule(trade(tp=110.0)))
        self.assertIn("kapatmayı deniyor", views.exit_rule(trade(meta={"must_close": True})))


class TestNumbers(unittest.TestCase):
    def test_stop_estimate_equals_paper_stop_close(self):
        """'Stop calisirsa' = PaperBroker'in stopta kapatma sonucu (kayma + iki bacak komisyon)."""
        for side, sl in (("long", 96.0), ("short", 104.0)):
            t = trade(side=side, sl=sl, initial_sl=sl)
            r = views.position_rows([t], lambda s: 101.0, 5, fee_rate=0.0006, slip_pct=0.05)[0]
            ex = sl * (1 - 0.0005) if side == "long" else sl * (1 + 0.0005)
            b = PaperBroker.__new__(PaperBroker)
            b.cfg = types.SimpleNamespace(fee_rate=0.0006)
            self.assertAlmostEqual(r["stop_net"], b.fee_for(t, ex)[0])
            self.assertAlmostEqual(r["stop_r"], r["stop_net"] / 40)
            self.assertAlmostEqual(r["r_net"], r["upnl_net"] / 40)
            self.assertLess(r["stop_r"], -1)              # komisyon + kayma: tam -1R'den biraz kotu

    def test_summary_unknown_when_a_price_is_missing(self):
        rows = views.position_rows([trade(), trade(id=2, symbol="Y/USDT")], {"X/USDT": 101.0}.get, 5, 0.0006, 0.05)
        s = views.open_summary(rows)
        self.assertIsNone(s["net"])
        self.assertAlmostEqual(s["all_stop"], 2 * rows[0]["stop_net"])
        self.assertEqual(views.open_summary([]), {"n": 0, "net": 0, "all_stop": 0})

    def test_avg_r_skips_trades_without_risk(self):
        s = views.stats([trade(pnl_usdt=80.0), trade(pnl_usdt=-40.0), trade(pnl_usdt=5.0, risk_usdt=0)])
        self.assertAlmostEqual(s["avg_r"], 0.5)
        self.assertIsNone(views.stats([])["avg_r"])

    def test_close_message_r_equals_history_r(self):
        t = trade(pnl_usdt=-41.3, fees_usdt=1.2, exit_price=96.0, exit_reason="SL", status="closed", closed_at=T0 + 3 * TF)
        self.assertIn(f"({fmt.num(views.closed_row(t)['r'], 2, True)}R)", fmt.trade_close_text(t))

    def test_duration_same_in_python_and_js(self):
        vals = [None, 0, 40_000, 59_999, 60_000, 3_599_000, 3_600_000, 32_700_000, 86_399_000, 86_400_000, 273_600_000, -5]
        self.assertEqual([fmt.dur(v) for v in vals][:5] + [fmt.dur(273_600_000)], ["—", "0 sn", "40 sn", "59 sn", "1 dk", "3 gün 4 sa"])
        node = shutil.which("node")
        if not node:
            self.skipTest("node yok (telefonda normal)")
        js = "const F=require(%s);console.log(JSON.stringify(%s.map(F.dur)))" % (json.dumps(str(STATIC / "fmt.js")), json.dumps(vals))
        out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout
        self.assertEqual(json.loads(out), [fmt.dur(v) for v in vals])


class TestHistory(unittest.TestCase):
    DAY = views.DAY_MS
    NOW = T0 // DAY * DAY + 20 * 3_600_000

    def rows(self):
        d0 = self.NOW // self.DAY * self.DAY
        out = [trade(id=i, symbol=("BTC/USDT", "BTCDOM/USDT", "ETH/USDT")[i % 3], pnl_usdt=(10.0 if i % 2 else -4.0),
                     closed_at=d0 - i * 3_600_000, status="closed", exit_reason="SL") for i in range(1, 121)]
        return out + [trade(id=500, symbol="ETH/USDT", pnl_usdt=7.0, closed_at=d0 + 1, status="closed", exit_reason="ST-DONUS")]

    def test_paging_and_day_totals(self):
        p1 = views.closed_page(self.rows(), now_ms=self.NOW)
        p2 = views.closed_page(self.rows(), offset=50, now_ms=self.NOW)
        p3 = views.closed_page(self.rows(), offset=100, now_ms=self.NOW)
        ids = [r["id"] for p in (p1, p2, p3) for r in p["rows"]]
        self.assertEqual(ids, [500] + list(range(1, 121)))
        self.assertEqual((p1["total"], len(p3["rows"])), (121, 21))
        self.assertEqual(p1["days"][p1["today"]], {"n": 1, "net": 7.0})
        last = p1["rows"][-1]["day"]                       # sayfa ortasinda bolunen gun: toplam iki sayfada da tam
        self.assertEqual(p1["days"][last], p2["days"][last])
        self.assertEqual(p1["days"][last]["n"], 24)

    def test_filters(self):
        w = views.closed_page(self.rows(), result="win", now_ms=self.NOW)
        self.assertEqual((w["total"], w["net"]), (61, 607.0))
        self.assertEqual(views.closed_page(self.rows(), result="loss", now_ms=self.NOW)["total"], 60)
        self.assertEqual({r["symbol"] for r in views.closed_page(self.rows(), coin="btc", now_ms=self.NOW)["rows"]},
                         {"BTC/USDT", "BTCDOM/USDT"})
        self.assertLess(views.closed_page(self.rows(), days=2, now_ms=self.NOW)["total"], 40)
        for bad in ({"result": "x"}, {"days": -1}, {"offset": -1}):
            with self.assertRaises(ValueError):
                views.closed_page([], **bad)


class TestDriftView(unittest.TestCase):
    def test_same_as_sapma(self):
        cfg = types.SimpleNamespace(risk_mode="risk", risk_per_trade_usdt=21.0, max_open_positions=27)
        ts = [trade(id=i, status="closed", pnl_usdt=-21.0, closed_at=T0 + i, meta={"risk_mode": "risk"}) for i in range(60)]
        v, r = views.drift_view(ts, cfg, "paper"), drift.report(ts, "paper", 21.0)
        self.assertEqual((v["status"], v["n"], v["window"]), (r["status"], r["n"], r["N"]))
        self.assertEqual((v["status"], v["proof_n"]), ("alt", 1700))
        self.assertTrue(set(drift.LABEL) <= set(views.DRIFT_TEXT))
        cfg.max_open_positions = 9
        self.assertEqual(views.drift_view(ts, cfg, "paper")["status"], "referans_farkli")
        cfg.risk_mode = "fixed"
        self.assertEqual(views.drift_view(ts, cfg, "paper")["status"], "kapali")


class TestApiAndTelegram(unittest.TestCase):
    def test_panel_telegram_db_same(self):
        e = Env()
        t = e.h.st.open_trades()[0]
        d = e.api.trade(t.id)["data"]
        self.assertEqual((d["status"], d["entry"], d["sl"], d["risk"]), ("open", t.entry_price, t.sl, t.risk_usdt))
        txt = e.tg("/pozisyon")
        for v in (fmt.usd(d["pos"]["upnl_net"]), fmt.usd(d["pos"]["stop_net"]), fmt.num(d["pos"]["r_net"], 1, True) + "R",
                  fmt.usd(e.api.portfolio()["data"]["open_summary"]["all_stop"]),
                  fmt.usd(e.api.portfolio()["data"]["open_summary"]["net"])):
            self.assertIn(v, txt)
        e.h.eng.close_trade(t.id)
        c = e.api.trade(t.id)["data"]
        db = next(x for x in e.h.st.closed_trades(0) if x.id == t.id)
        self.assertEqual((c["status"], c["pos"], c["closed"]["pnl"]), ("closed", None, db.pnl_usdt))
        self.assertEqual(c["events"][-1]["kind"], "exit")
        self.assertEqual(e.api.trades()["data"]["net"], e.api.history()["data"]["stats"]["net"])
        self.assertIn(fmt.num(e.api.history()["data"]["stats"]["avg_r"], 2, True) + "R", e.tg("/rapor"))

    def test_unknown_or_other_mode_trade(self):
        e = Env()
        t = e.h.st.open_trades()[0]
        self.assertEqual(e.api.trade(999_999)["data"], {"found": False})
        t.mode = "live"
        e.h.st.conn.execute("UPDATE trades SET mode='live' WHERE id=?", (t.id,))
        e.h.st.conn.commit()
        self.assertEqual(e.api.trade(t.id)["data"], {"found": False})      # canli islem simulasyonda gosterilmez


class TestPanelCode(unittest.TestCase):
    def test_sections(self):
        sec = HTML[HTML.index('id="tab-portfolio"'):HTML.index('id="tab-trade"')]
        self.assertEqual(re.findall(r'data-sec="(\w+)"', sec), ["open", "history", "perf", "demo"])
        demo = sec[sec.index('data-sec="demo"'):]
        self.assertIn("SANAL PARA", demo)
        self.assertNotIn("demo", sec[:sec.index('data-sec="demo"')].lower())

    def test_row_has_no_close_button(self):
        row = JS[JS.index("function renderPositions"):JS.index("function loadOpen")]
        self.assertNotIn('act("close"', row)
        self.assertIn("openTrade(t.id)", row)

    def test_closed_only_from_record(self):
        """'kapandi' yalniz /api/trade kaydindan (d.closed) yazilir; istek gonderilince degil."""
        self.assertEqual(JS.count('"kapandı"'), 1)
        self.assertIn('c ? "kapandı" : "açık"', JS)
        self.assertIn("Kapatılıyor…", JS)
        self.assertIn("işlem hâlâ açık", JS)


if __name__ == "__main__":
    unittest.main()

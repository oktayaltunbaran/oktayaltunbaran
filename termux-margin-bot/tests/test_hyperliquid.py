"""Hyperliquid herkese acik verisi (dashboard/hyperliquid.py). Ornekler 23.12.2026 canli yanitlarindan
kisaltildi; cuzdan adresleri sahte. Ag kullanilmaz."""
import io
import json
import time
import unittest

from dashboard import hyperliquid as H
from dashboard.api import DashboardAPI
from tests.helpers import settings

META = [{"universe": [{"szDecimals": 5, "name": "BTC", "maxLeverage": 40},
                      {"szDecimals": 2, "name": "SOL", "maxLeverage": 20},
                      {"szDecimals": 1, "name": "MATIC", "maxLeverage": 20, "isDelisted": True},
                      {"szDecimals": 0, "name": "TINY", "maxLeverage": 3}]},
        [{"funding": "0.0000125", "openInterest": "48670.4525", "prevDayPx": "44978.0",
          "dayNtlVlm": "4269170641.14", "premium": "-0.0001709329", "oraclePx": "46802.0", "markPx": "46793.0"},
         {"funding": "-0.0000157277", "openInterest": "4837220.56", "prevDayPx": "56.875",
          "dayNtlVlm": "207079113.37", "premium": "-0.0007709287", "oraclePx": "58.7603", "markPx": "58.725"},
         {"funding": "0.0", "openInterest": "0.0", "prevDayPx": "0.37621", "dayNtlVlm": "0.0", "premium": None,
          "oraclePx": "0.3754", "markPx": "0.37621"},
         {"funding": "0.0001", "openInterest": "10", "prevDayPx": "1", "dayNtlVlm": "1000", "premium": "0",
          "oraclePx": "1", "markPx": "1"}]]
PRED = [["BTC", [["BinPerp", {"fundingRate": "0.0001", "fundingIntervalHours": 8}],
                 ["HlPerp", {"fundingRate": "0.0000125", "fundingIntervalHours": 1}],
                 ["BybitPerp", {"fundingRate": "0.0001", "fundingIntervalHours": 8}]]],
        ["SOL", [["BinPerp", {"fundingRate": "0.00005391", "fundingIntervalHours": 8}],
                 ["HlPerp", {"fundingRate": "-0.0000157245", "fundingIntervalHours": 1}]]],
        ["ONLY", [["HlPerp", {"fundingRate": "0.001", "fundingIntervalHours": 1}]]]]
A1, A2, A3 = "0x" + "1" * 40, "0x" + "2" * 40, "0x" + "3" * 40


def state(*pos):
    return {"marginSummary": {"accountValue": "1"}, "assetPositions": [
        {"type": "oneWay", "position": {"coin": c, "szi": str(sz), "leverage": {"type": "cross", "value": 10},
                                        "entryPx": "100", "positionValue": str(v), "unrealizedPnl": str(u),
                                        "liquidationPx": None}} for c, sz, v, u in pos]}


def lb_row(addr, value, month_pnl, month_vlm):
    return {"ethAddress": addr, "accountValue": str(value), "prize": 0, "displayName": None,
            "windowPerformances": [["day", {"pnl": "1", "roi": "0", "vlm": "1"}],
                                   ["month", {"pnl": str(month_pnl), "roi": "0.1", "vlm": str(month_vlm)}]]}


class TestParse(unittest.TestCase):
    def test_market_hourly_funding_and_oi(self):
        rows = H.parse_market(META)
        self.assertEqual([r["coin"] for r in rows], ["BTC", "SOL", "TINY"])    # listeden cikan atlanir
        btc = rows[0]
        self.assertAlmostEqual(btc["funding_8h"], 0.0000125 * 8)               # saatlik oran -> 8 saat
        self.assertAlmostEqual(btc["oi_usd"], 48670.4525 * 46793.0)
        self.assertAlmostEqual(btc["change_pct"], (46793 - 44978) / 44978 * 100)
        s = H.market_summary(rows)
        self.assertEqual(s["liquid"], 2)                                        # TINY hacmi < 5M$
        self.assertEqual([r["coin"] for r in s["lowest_funding"]], ["SOL"])
        self.assertEqual([r["coin"] for r in s["highest_funding"]], ["BTC"])
        self.assertEqual(s["top_oi"][0]["coin"], "BTC")

    def test_predicted_normalized_to_8h(self):
        rows = {r["coin"]: r for r in H.parse_predicted(PRED)}
        self.assertNotIn("ONLY", rows)                                          # tek borsa: fark yok
        sol = rows["SOL"]
        self.assertAlmostEqual(sol["rates_8h"]["hyperliquid"], -0.0000157245 * 8)
        self.assertAlmostEqual(sol["spread_8h"], 0.00005391 + 0.0000157245 * 8)
        self.assertEqual((sol["high"], sol["low"]), ("binance", "hyperliquid"))
        self.assertEqual([r["coin"] for r in H.predicted_summary(list(rows.values()), {"BTC"})["widest"]], ["BTC"])

    def test_leaderboard_stream_and_pick(self):
        rows = [lb_row(A1, 5e6, 2e6, 5e7), lb_row(A2, 9e9, 1e5, 2e7), lb_row(A3, 5e6, 9e6, 1e3),
                lb_row("0xbad", 9e9, 9e9, 9e9), lb_row(A2.replace("2", "4"), 2e6, 3e6, 2e7)]
        text = json.dumps({"leaderboardRows": rows}, indent=2)
        got = list(H.iter_leaderboard(io.BytesIO(text.encode()), chunk=7))      # kucuk parcalar: yarim nesne
        self.assertEqual(len(got), 5)
        w = H.pick_whales(got, n=2)
        self.assertEqual([x["address"] for x in w], [A2.replace("2", "4"), A1])  # aylik K/Z; hacimsiz/bozuk elenir

    def test_positions_and_summary(self):
        ps = H.parse_positions(state(("BTC", -2, 100000, -500), ("SOL", 10, 600, 20), ("ETH", 0, 0, 0)))
        self.assertEqual([(p["coin"], p["side"]) for p in ps], [("BTC", "short"), ("SOL", "long")])
        s = H.whale_summary([{"address": A1}, {"address": A2}, {"address": A3}],
                            {A1: ps, A2: H.parse_positions(state(("BTC", 1, 50000, 10))), A3: None})
        self.assertEqual((s["tracked"], s["read"], s["failed"], s["with_positions"]), (3, 2, 1, 2))
        btc = s["coins"][0]
        self.assertEqual(btc["coin"], "BTC")
        self.assertEqual((btc["long_usd"], btc["short_usd"], btc["n_long"], btc["n_short"]), (50000, 100000, 1, 1))
        self.assertEqual(btc["net_usd"], -50000)
        self.assertEqual(s["wallets"][0]["address"], A1)
        self.assertEqual((s["long_usd"], s["short_usd"]), (50600, 100000))      # ozet: toplam yon
        self.assertAlmostEqual(s["long_share"], 50600 / 150600 * 100)
        self.assertEqual({w["address"]: w["rank"] for w in s["wallets"]}, {A1: 1, A2: 2})  # kazanc sirasi korunur


class TestApi(unittest.TestCase):
    def fake(self, fail_addr=None):
        calls = []

        def post(url, body):
            calls.append(body["type"])
            self.assertEqual(url, H.INFO_URL)
            if body["type"] == "metaAndAssetCtxs":
                return META
            if body["type"] == "predictedFundings":
                return PRED
            if body.get("user") == fail_addr:
                raise ConnectionError("ağ yok")
            return state(("BTC", 1, 1000, 5))
        return H.Client(post=post), calls

    def test_endpoint_blocks_and_whale_file(self):
        cfg = settings()
        api = DashboardAPI(cfg)
        api._hl, calls = self.fake(fail_addr=A2)
        d = api.hyperliquid()["data"]
        for _ in range(50):                                   # arka plan is parcaciklari
            if all(d[k]["ok"] for k in ("market", "predicted", "whales")):
                break
            time.sleep(0.05)
            d = api.hyperliquid()["data"]
        self.assertEqual(d["market"]["data"]["coins"], 3)
        self.assertFalse(d["whales"]["data"]["configured"])   # liste yok: kurulum ipucu, uydurma yok
        self.assertNotIn("clearinghouseState", calls)
        H.save_whales(cfg.data_dir, [{"address": A1}, {"address": A2}], scanned=2)
        api._blocks.pop("hl_whales")
        api._hl.whales(cfg.data_dir)
        w = api._hl.whales(cfg.data_dir)
        self.assertTrue(w["configured"])
        self.assertEqual((w["read"], w["failed"]), (1, 1))
        self.assertEqual(w["coins"][0]["long_usd"], 1000)

    def test_cli_select(self):
        from bot.__main__ import cmd_whales
        cfg = settings()
        text = json.dumps({"leaderboardRows": [lb_row(A1, 5e6, 2e6, 5e7)]})
        self.assertEqual(cmd_whales(["1"], cfg=cfg, opener=lambda url: io.BytesIO(text.encode())), 0)
        self.assertEqual(H.load_whales(cfg.data_dir)["wallets"][0]["address"], A1)
        self.assertEqual(cmd_whales(["99"], cfg=cfg), 2)
        self.assertEqual(cmd_whales([], cfg=cfg, opener=lambda url: io.BytesIO(b"{}")), 1)   # bos liste: yazilmaz



class TestWhaleCard(unittest.TestCase):
    """Balina karti sadelestirme (Ar-Ge 24.12.2026): tutar birimi acik yazilir ("B $" milyar sanilmasin),
    ozet once, ayrinti katlanir; katlama basligi dokunma hedefi >= 44 px."""
    def test_card_layout_rules(self):
        from pathlib import Path
        st = Path(__file__).resolve().parent.parent / "dashboard" / "static"
        js = (st / "app.js").read_text(encoding="utf-8")
        css = (st / "style.css").read_text(encoding="utf-8")
        body = js[js.index("function renderWhales"):js.index("function lsBar")]
        self.assertNotIn("fmtBig", body)
        self.assertNotIn("fmtVol", body)
        self.assertIn('const usdShort = (v) => TRF.big(v)', js)   # birim yazili: tests/test_faz1.py
        self.assertIn('"%1\'den az"', js)                     # 1 hesap varken "%0" yazmaz
        self.assertIn("sort((a, b) => a.rank - b.rank)", body)
        self.assertRegex(css, r"details\.fold > summary \{ min-height: var\(--tap")

if __name__ == "__main__":
    unittest.main()

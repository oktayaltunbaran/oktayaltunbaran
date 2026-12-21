"""ORION A1: sinyal hafizasi etiketleri, backtest ile tutarlilik, istatistik ve walk-forward kurallari."""

import unittest

from bot.backtest import run_backtest
from orion import TF_MS
from orion.lab import labels as L
from orion.lab import stats as S
from orion.lab import walkforward as W

T0 = 1_640_995_200_000  # 2022-01-01


def eth():
    """Gercek veri: Binance herkese acik arsivinden ETHUSDT 2s, 2023'ten 3000 mum."""
    import gzip
    import json
    from pathlib import Path
    d = json.loads(gzip.decompress((Path(__file__).parent / "fixtures" / "eth_2h_2023.json.gz").read_bytes()))
    return [tuple(r) for r in d["rows"]]


class TestLabelsMatchBacktest(unittest.TestCase):
    def check(self, which):
        rows = eth()
        recs = {r["entry_ts"]: r for r in L.label_symbol(rows)}
        self.assertGreater(len(recs), 20)
        fx, st = L.schemes()
        cfg, pre = (fx, "fx") if which == "fx" else (st, "st")
        candles = [[r[0], r[1], r[2], r[3], r[4], r[5]] for r in rows]
        res = run_backtest(cfg, candles, min_cost=5.0)
        self.assertGreater(len(res.trades), 10)
        for t in res.trades:  # backtest'in actigi her islem, ayni sinyalin etiketiyle birebir ayni
            r = recs[t.entry_ts]
            self.assertEqual((r[f"{pre}_exit_ts"], r[f"{pre}_reason"]), (t.exit_ts, t.reason))
            self.assertAlmostEqual(r[f"{pre}_exit"], t.exit, places=9)
            self.assertAlmostEqual(r[f"{pre}_pnl"], t.pnl, places=9)
        return recs, res

    def test_user_scheme(self):
        recs, res = self.check("fx")
        self.assertGreater(len(recs), len(res.trades))  # hafiza, backtest'in atladigi sinyalleri de tutar
        self.assertTrue({r["fx_reason"] for r in recs.values()} <= {"TP", "SL", None})

    def test_supertrend_scheme(self):
        recs, _ = self.check("st")
        self.assertTrue({r["st_reason"] for r in recs.values()} <= {"SL", "IZ-STOP", "ST-DONUS", None})

    def test_features_attached_and_known_at_signal(self):
        rows = eth()
        rec = L.label_symbol(rows)[5]
        self.assertIn("taker_share", rec["features"])
        self.assertEqual(rec["entry_ts"], rec["bar_ts"] + TF_MS)  # giris bir sonraki mumda

    def test_store_and_rebuild_idempotent(self):
        from orion.data import archive
        conn = archive.connect(":memory:")
        archive.store(conn, "klines", "BTC", eth())
        a = L.build(conn, ["BTC"])
        b = L.build(conn, ["BTC"])
        self.assertEqual((a["coins"], b["skipped"]), (1, 1))
        n = conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
        self.assertEqual(n, a["signals"])


class TestStats(unittest.TestCase):
    def test_summary(self):
        s = S.summary([1, -1, -1, 2, -1])
        self.assertEqual((s["n"], s["max_loss_streak"], s["max_dd"]), (5, 2, 2))
        self.assertAlmostEqual(s["pf"], 1.0)

    def test_bootstrap_contains_mean_and_is_reproducible(self):
        xs = [((i * 37) % 11 - 5) / 5 for i in range(300)]
        ci = S.block_bootstrap_ci(xs)
        m = sum(xs) / len(xs)
        self.assertTrue(ci[0] < m < ci[1])
        self.assertEqual(ci, S.block_bootstrap_ci(xs))

    def test_permutation(self):
        xs = list(range(-50, 50))
        good = [x > 20 for x in xs]
        rand = [i % 2 == 0 for i in range(100)]
        self.assertLess(S.permutation_filter_p(xs, good), 0.01)
        self.assertGreater(S.permutation_filter_p(xs, rand), 0.05)

    def test_holm(self):
        h = S.holm({"a": 0.01, "b": 0.04, "c": 0.03})
        self.assertAlmostEqual(h["a"], 0.03)
        self.assertAlmostEqual(h["c"], 0.06)
        self.assertAlmostEqual(h["b"], 0.06)  # monoton


class TestWalkForward(unittest.TestCase):
    def test_splits_and_guard(self):
        self.assertEqual(W.split_of(W._ms(2023, 5)), "egitim")
        self.assertEqual(W.split_of(W._ms(2025, 5)), "dogrulama")
        self.assertEqual(W.split_of(W._ms(2026, 2)), "holdout")
        recs = [{"bar_ts": W._ms(2025, 1)}, {"bar_ts": W._ms(2026, 3)}]
        self.assertEqual(len(W.guard(recs)), 1)
        self.assertEqual(len(W.guard(recs, holdout_open=True)), 2)
        with self.assertRaises(W.HoldoutLocked):
            W.require_holdout(False)

    def test_purge_and_embargo(self):
        a = W.FOLDS[0][0]
        recs = [{"bar_ts": a - 10 * W.DAY, "st_exit_ts": a - 5 * W.DAY},      # temiz
                {"bar_ts": a - 3 * W.DAY, "st_exit_ts": a + W.DAY},          # test donemine tasiyor -> arindir
                {"bar_ts": a - 2 * W.DAY, "st_exit_ts": a - W.DAY // 2},     # ambargo icinde -> arindir
                {"bar_ts": a + W.DAY, "st_exit_ts": a + 2 * W.DAY}]
        f = W.folds(recs, "st_exit_ts")[0]
        self.assertEqual(len(f["fit"]), 1)
        self.assertEqual(len(f["test"]), 1)
        self.assertEqual(len(W.FOLDS), 6)


if __name__ == "__main__":
    unittest.main()

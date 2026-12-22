"""ORION A1: sinyal hafizasi etiketleri, backtest ile tutarlilik, istatistik ve walk-forward kurallari."""

import json
import math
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
        self.assertTrue({r["fx_reason"] for r in recs.values()} <= {"TP", "SL", None, L.REJECTED})

    def test_supertrend_scheme(self):
        recs, _ = self.check("st")
        self.assertTrue({r["st_reason"] for r in recs.values()} <= {"SL", "IZ-STOP", "ST-DONUS", None, L.REJECTED})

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


def funding_for(rows, rate=0.0001):
    """8 saatte bir sabit oranli funding (00/08/16 UTC), mumlarin kapsadigi sure boyunca."""
    t, end, out = rows[0][0] - rows[0][0] % (8 * 3_600_000), rows[-1][0] + TF_MS, []
    while t < end:
        if t >= rows[0][0]:
            out.append((t, rate))
        t += 8 * 3_600_000
    return out


class TestFunding(unittest.TestCase):
    def test_sign_and_amount(self):
        h = 3_600_000
        rows = [(i * TF_MS, 100.0, 0, 0, 0) for i in range(30)]
        open_at = {r[0]: r[1] for r in rows}
        f = [(8 * h * k, 0.001) for k in range(8)]
        fts = [x[0] for x in f]
        # giris 0, cikis mum kapanisi 24s: 00, 08, 16 -> 3 odeme, nominal 2 x 100 = 200 -> 0.6$
        self.assertAlmostEqual(L.funding_pnl("long", 2.0, 0, 24 * h, f, fts, open_at), -0.6)
        self.assertAlmostEqual(L.funding_pnl("short", 2.0, 0, 24 * h, f, fts, open_at), 0.6)
        neg = [(t, -0.001) for t, _ in f]
        self.assertAlmostEqual(L.funding_pnl("long", 2.0, 0, 24 * h, neg, fts, open_at), 0.6)

    def test_unknown_is_none_not_zero(self):
        h = 3_600_000
        rows = [(i * TF_MS, 100.0, 0, 0, 0) for i in range(30)]
        open_at = {r[0]: r[1] for r in rows}
        f = [(8 * h * k, 0.001) for k in range(3)]   # 00..16; sonrasi yok
        fts = [x[0] for x in f]
        self.assertIsNone(L.funding_pnl("long", 1.0, 0, 48 * h, f, fts, open_at))   # sure kapsanmiyor
        self.assertIsNone(L.funding_pnl("long", 1.0, 0, None, f, fts, open_at))     # islem acik
        self.assertIsNone(L.funding_pnl("long", 1.0, -8 * h, 8 * h, f, fts, open_at))  # once veri yok
        self.assertIsNone(L.funding_pnl("long", 1.0, 0, 8 * h, [], [], open_at))

    def test_pnl_unchanged_and_funding_attached(self):
        rows = eth()
        recs = L.label_symbol(rows, funding=funding_for(rows))
        plain = {r["bar_ts"]: r for r in L.label_symbol(rows)}
        done = [r for r in recs if r["st_exit_ts"] is not None]
        self.assertGreater(len(done), 20)
        for r in done:
            self.assertEqual(r["st_pnl"], plain[r["bar_ts"]]["st_pnl"])   # backtest esitligi bozulmaz
            self.assertIsNotNone(r["st_funding"])
            self.assertEqual(r["st_funding"] < 0, r["side"] == "long")     # pozitif oran: long oder
        # tutar = odeme sayisi x nominal x oran; ST daha uzun tutar ama nominali kucuk (21$/stop mesafesi)
        for r in done:
            n_pay = sum(1 for t, _ in funding_for(rows) if r["entry_ts"] <= t < r["st_exit_ts"])
            if n_pay == 0:
                self.assertEqual(r["st_funding"], 0.0)


class TestFastStdev(unittest.TestCase):
    def test_matches_stdlib(self):
        import random
        import statistics
        from orion.features import behavior as B
        rnd = random.Random(7)  # nosec B311 - test verisi
        for _ in range(200):
            w = [rnd.gauss(0, 0.02) for _ in range(20)]
            self.assertAlmostEqual(B._pstdev(w), statistics.pstdev(w), places=15)
        self.assertEqual(B._pstdev([0.01] * 20), 0.0)


class TestIncremental(unittest.TestCase):
    """Telefonda her guncellemede 682 coinin bastan etiketlenmemesi icin: kismi hesap = tam hesap."""

    def db(self, rows, upto):
        from orion.data import archive
        conn = archive.connect(":memory:")
        archive.store(conn, "klines", "ETH", rows[:upto])
        archive.store(conn, "funding", "ETH", [(*f, None) for f in funding_for(rows) if f[0] < rows[upto - 1][0] + TF_MS])
        return conn

    def dump(self, conn):
        return conn.execute("SELECT * FROM signals ORDER BY bar_ts").fetchall()

    def test_partial_equals_full(self):
        rows = eth()
        conn = self.db(rows, 2600)
        first = L.build(conn, ["ETH"])
        self.assertEqual(first["partial"], 0)
        from orion.data import archive
        archive.store(conn, "klines", "ETH", rows[2600:])
        archive.store(conn, "funding", "ETH", [(*f, None) for f in funding_for(rows)])
        second = L.build(conn, ["ETH"])
        self.assertEqual((second["coins"], second["partial"]), (1, 1))
        self.assertLess(second["signals"], first["signals"])    # yalnizca yeni kisim hesaplandi
        full = self.db(rows, len(rows))
        L.build(full, ["ETH"], full=True)
        a, b = self.dump(conn), self.dump(full)
        self.assertEqual(len(a), len(b))
        for x, y in zip(a, b):
            self.assertEqual(x[:3], y[:3])
            for u, v in zip(x[3:], y[3:]):
                if isinstance(u, float):
                    self.assertAlmostEqual(u, v, places=9)
                elif isinstance(u, str) and u.startswith("{"):
                    fu, fv = json.loads(u), json.loads(v)
                    self.assertEqual(fu.keys(), fv.keys())
                    for k in fu:
                        if isinstance(fu[k], float):
                            self.assertAlmostEqual(fu[k], fv[k], places=6, msg=k)
                        else:
                            self.assertEqual(fu[k], fv[k], k)
                else:
                    self.assertEqual(u, v)
        self.assertEqual(L.build(conn, ["ETH"])["skipped"], 1)

    def test_old_l1_database_is_upgraded(self):
        from orion.data import archive
        conn = archive.connect(":memory:")
        conn.executescript(L.SCHEMA.replace(", fx_funding REAL, st_funding REAL", ""))
        conn.execute("INSERT INTO label_runs VALUES ('ETH','l1',1,1)")
        archive.store(conn, "klines", "ETH", eth()[:2600])
        st = L.build(conn, ["ETH"])
        self.assertEqual(st["partial"], 0)         # surum degisti -> bastan
        self.assertGreater(st["signals"], 10)


def mx_for(rows):
    """Sentetik trader oranlari: her kova icin (top, crowd, taker)."""
    return {r[0]: (1.0 + 0.5 * math.sin(i / 40), 1.2 + 0.3 * math.cos(i / 25), 0.9 + 0.2 * math.sin(i / 7))
            for i, r in enumerate(rows)}


class TestTraderFeatures(unittest.TestCase):
    def test_values_and_no_lookahead(self):
        from orion.features import behavior as B
        rows = eth()[:1500]
        mx = mx_for(rows)
        f = B.compute(rows, mx=mx)
        i = 1000
        self.assertAlmostEqual(f[i]["top_ls"], mx[rows[i][0]][0])
        self.assertAlmostEqual(f[i]["smart_vs_crowd"], math.log(mx[rows[i][0]][0] / mx[rows[i][0]][1]))
        self.assertIsNotNone(f[i]["top_ls_pct"])
        self.assertIsNone(f[100]["top_ls_pct"])                 # yuzdelik icin yeterli gecmis yok
        self.assertEqual(B.lookahead_check(rows, mx=mx), [])
        self.assertIsNone(B.compute(rows)[i]["top_ls"])         # metrics yoksa bos, uydurma yok

    def test_leaky_trader_feature_is_caught(self):
        """Bir sonraki kovanin trader verisini kullanan (sizdiran) hesap lookahead_check'e takilmali."""
        from unittest import mock
        from orion.features import behavior as B
        rows = eth()[:1200]
        real = B.compute

        def leaky(r, b=None, f=(), o=None, btc=None, mx=None):
            nxt = None if mx is None else {k - TF_MS: v for k, v in mx.items()}
            return real(r, b, f, o, btc=btc, mx=nxt)

        with mock.patch.object(B, "compute", leaky):
            errs = B.lookahead_check(rows, mx=mx_for(rows))
        self.assertTrue(any(e.startswith(("top_ls", "crowd_ls", "smart_vs_crowd", "taker_ls")) for e in errs), errs[:3])

    def test_metrics_arriving_later_relabels_old_signals(self):
        from orion.data import archive
        conn = archive.connect(":memory:")
        rows = eth()
        archive.store(conn, "klines", "ETH", rows)
        L.build(conn, ["ETH"])
        self.assertIsNone(json.loads(conn.execute("SELECT features FROM signals LIMIT 1 OFFSET 20").fetchone()[0])["top_ls"])
        conn.executemany("INSERT INTO metrics2h VALUES (?,?,?,?,?,?,?,?)",
                         [("ETH", t, 1.0, 1.0, v[0], v[1], v[2], 1) for t, v in mx_for(rows).items()])
        st = L.build(conn, ["ETH"])
        self.assertEqual((st["coins"], st["partial"]), (1, 0))   # bastan
        self.assertIsNotNone(json.loads(conn.execute("SELECT features FROM signals LIMIT 1 OFFSET 20").fetchone()[0])["top_ls"])
        self.assertEqual(L.build(conn, ["ETH"])["skipped"], 1)


class TestBaselineFunding(unittest.TestCase):
    def test_missing_funding_excluded_and_counted(self):
        from orion.data import archive
        from orion.lab import baseline
        conn = archive.connect(":memory:")
        L.ensure(conn)
        base = W._ms(2023, 3)
        for k, (ff, sf) in enumerate([(-1.0, -2.0), (None, -1.0)]):
            conn.execute("INSERT INTO signals (symbol, bar_ts, side, label_version, feature_version, fx_pnl, st_pnl, "
                         "features, fx_funding, st_funding) VALUES ('X',?,'long','l2','f1',21,21,'{}',?,?)",
                         (base + k, ff, sf))
        info = {}
        recs = baseline.load(conn, stats=info)
        self.assertEqual((len(recs), info["no_funding"]), (1, 1))
        self.assertAlmostEqual(recs[0]["fx_r"], 20 / 21)
        self.assertAlmostEqual(recs[0]["st_r"], 19 / 21)
        off = baseline.load(conn, with_funding=False)
        self.assertEqual(len(off), 2)
        self.assertEqual({r["st_f"] for r in off}, {0.0})       # fundingsiz modda funding payi gosterilmez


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

"""E046 (SAHTE_PROMPT): saf Python lojistik, AUC, ekonomik esik, H yolu ve arindirma."""

import random
import unittest

from orion.lab import sahte as S
from orion.lab import walkforward as W


class TestModel(unittest.TestCase):
    def test_logit_learns_separable_signal(self):
        rnd = random.Random(3)
        X, y = [], []
        for _ in range(400):
            a = rnd.gauss(0, 1)
            X.append({"a": a, "b": rnd.gauss(0, 1)})
            y.append(1 if a + rnd.gauss(0, 0.5) > 0 else 0)
        m = S.Logit(["a", "b"]).fit(X, y)
        c = m.coefs()
        self.assertGreater(c["a"], 1.0)
        self.assertLess(abs(c["b"]), 0.3)
        self.assertGreater(S.auc([m.p(x) for x in X], y), 0.9)

    def test_auc_ties_and_edges(self):
        self.assertEqual(S.auc([0.1, 0.9], [0, 1]), 1.0)
        self.assertEqual(S.auc([0.5, 0.5], [0, 1]), 0.5)
        self.assertIsNone(S.auc([0.1, 0.2], [1, 1]))

    def test_threshold_is_breakeven(self):
        fit = [{"early": True, "y": 1, "d": 1.1, "a": 1.0}] * 3 + [{"early": True, "y": 0, "d": -0.3, "a": 0.0}]
        th = S.threshold(fit)
        self.assertAlmostEqual(th["prim"], 0.1)
        self.assertAlmostEqual(th["kayip"], 0.3)
        self.assertAlmostEqual(th["esik"], 0.75)
        self.assertEqual(S.threshold([{"early": True, "y": 1, "d": 0.5, "a": 1.0}])["esik"], 1.0)   # prim <= 0: hic erken giris yok


class TestRule(unittest.TestCase):
    def test_h_never_loses_confirmed_trade(self):
        class M:
            def p(self, x):
                return 0.0
        rows = [{"early": True, "x": {}, "y": 1, "a": 2.0, "d": 2.2, "a2": 1.9, "d2": 2.1, "bar_ts": 0}]
        out = S.apply(rows, {"model": M(), "esik": 0.5})
        self.assertFalse(out[0]["go"])
        self.assertEqual(out[0]["h"], 2.0)          # bekle -> taban sonucu, islem kaybolmaz

    def test_purge_drops_overlapping_exits(self):
        start = W._ms(2023, 1)
        rows = [{"bar_ts": start - 10 * S.DAY, "exit_ts": start - 2 * S.DAY},
                {"bar_ts": start - 3 * S.DAY, "exit_ts": start + S.DAY},
                {"bar_ts": start + S.DAY, "exit_ts": start + 2 * S.DAY}]
        self.assertEqual(len(S._purged(rows, start)), 1)

    def test_first_k(self):
        bs = [(0, 1, 1, 1, 99.0), (0, 1, 1, 1, 100.5)]
        self.assertEqual(S.first_k("long", 100.0, bs), 1)
        self.assertIsNone(S.first_k("short", 90.0, bs))


if __name__ == "__main__":
    unittest.main()


class TestStopSource(unittest.TestCase):
    """Denetci bulgusu (26.12.2026): x7 teyitli olayda kapanis sonrasi A stopundan hesaplaniyordu (etiket sizintisi)."""

    def test_every_event_carries_plan_stop_known_before_bar(self):
        from orion.lab import tetik as G
        from tests.test_tetik import BIG, armed_series, bar
        ref = None
        for confirmed in (False, True):
            c, T = armed_series()
            last = c[-1][4]
            close = T * 1.006 if confirmed else last
            bar(c, last, T * 1.008, last * 0.999, close)
            for _ in range(30):
                p = c[-1][4]
                bar(c, p, p * 1.001, p * 0.975, p * 0.977)
            e = [x for x in G.scan(c, [True] * len(c), lo=0, hi=BIG) if x["bar_ts"] == c[-31][0]]
            self.assertEqual(len(e), 1)
            e = e[0]
            self.assertEqual(e["confirmed"], confirmed)
            # plan stopu mum kapanisindan bagimsiz: ayni seride sahte ve teyitli olayda ayni deger
            if confirmed:
                self.assertEqual(e["plan_sl"], ref)
                self.assertNotEqual(e["plan_sl"], e["stop"])   # A stopu kapanis sonrasi bilgiden
            else:
                ref = e["plan_sl"]
                self.assertEqual(e["plan_sl"], e["stop"])

    def test_build_uses_plan_stop_for_features(self):
        import inspect
        src = inspect.getsource(S.build) + inspect.getsource(S.leak_sample)
        self.assertNotIn('e["stop"], bs, k', src)
        self.assertIn('e["plan_sl"]', src)

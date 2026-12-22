"""ORION R2: yol etiketleri (l4). Kapi: yoldan yeniden oynatilan cikislar l3 etiketleriyle birebir ayni;
yol degerleri yalnizca o mumun kapanisina kadar bilinen veriden (bakis-ileri testi)."""

import math
import unittest

from orion.data import archive
from orion.lab import labels as L
from orion.lab import paths as PT
from tests.test_orion_labels import eth


class TestPaths(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = archive.connect(":memory:")
        archive.store(cls.conn, "klines", "ETH", eth())
        L.build(cls.conn, ["ETH"])
        cls.stats = PT.build(cls.conn, ["ETH"], min_qv=0)

    def test_replay_equals_labels(self):
        c = PT.check(self.conn)
        n = self.conn.execute("SELECT COUNT(*) FROM signals WHERE entry IS NOT NULL").fetchone()[0]
        self.assertEqual(c["checked"], n)
        self.assertGreater(n, 20)
        self.assertEqual((c["fx_bad"], c["st_bad"]), (0, 0), c["examples"])

    def test_check_catches_a_corrupted_path(self):
        conn = archive.connect(":memory:")
        archive.store(conn, "klines", "ETH", eth())
        L.build(conn, ["ETH"])
        PT.build(conn, ["ETH"], min_qv=0)
        for sym, bt, blob in conn.execute("SELECT symbol, bar_ts, blob FROM paths").fetchall():
            p = [(h * 1.01, lo * 0.99, *rest) if i < 3 else (h, lo, *rest)
                 for i, (h, lo, *rest) in enumerate(PT.decode(blob))]
            conn.execute("UPDATE paths SET blob=? WHERE symbol=? AND bar_ts=?",
                         (PT.encode([x for t in p for x in t]), sym, bt))
        c = PT.check(conn)
        self.assertGreater(c["fx_bad"], 0)              # negatif kontrol: kapi bozuk yolu yakalar
        self.assertGreater(c["st_bad"], 0)

    def test_incremental_and_open_paths_extended(self):
        again = PT.build(self.conn, ["ETH"], min_qv=0)
        open_ = self.conn.execute("SELECT COUNT(*) FROM paths WHERE end_reason='veri'").fetchone()[0]
        self.assertEqual(again["paths"], open_)          # yalnizca veri bitimiyle kesilenler yeniden
        self.assertGreater(open_, 0)

    def test_path_length_and_excursions(self):
        for n, reason, exc, side, entry, blob in self.conn.execute(
                "SELECT n, end_reason, exc, side, entry, blob FROM paths"):
            import json
            e = json.loads(exc)
            p = PT.decode(blob)
            self.assertEqual(len(p), n)
            if reason == "tam":
                self.assertGreaterEqual(n, PT.PAD_BARS)
                self.assertGreaterEqual(n - 1, e["st"]["bars"] - 1 + PT.PAD_BARS)
            for k in ("fx", "st", "h12"):
                if e.get(k):
                    self.assertGreaterEqual(e[k]["mfe"], e[k]["mae"])
            d = 1 if side == "long" else -1
            if e.get("h12"):
                best = max(d * ((x[0] if d == 1 else x[1]) / entry - 1) for x in p[:12])
                self.assertAlmostEqual(e["h12"]["mfe"], best, places=12)

    def test_risk_rejected_exit_does_not_mark_path_as_cut(self):
        rows = eth()
        s = self.conn.execute("SELECT bar_ts, side, entry_ts, entry, sl_dist, fx_exit_ts FROM signals "
                              "ORDER BY bar_ts LIMIT 1").fetchone()
        rec = PT.build_symbol(rows, [(*s, None, (False, True))])[0]     # ST: risk motoru reddetti (RED)
        self.assertEqual(rec["end_reason"], "tam")
        self.assertIsNone(rec["exc"]["st"])

    def test_no_lookahead(self):
        rows = eth()
        sigs = [r[:7] for r in self.conn.execute(
            "SELECT bar_ts, side, entry_ts, entry, sl_dist, fx_exit_ts, st_exit_ts FROM signals ORDER BY bar_ts")]
        s = sigs[len(sigs) // 2]
        full = PT.decode(PT.build_symbol(rows, [s])[0]["blob"])
        ts = [r[0] for r in rows]
        j0 = ts.index(s[2])
        for cut in (j0 + 3, j0 + 20, j0 + 60):          # cut sonrasi mumlari boz: cut'a kadar yol ayni kalmali
            bent = list(rows[:cut + 1]) + [(r[0], r[1] * 3, r[2] * 3, r[3] * 0.3, r[4] * 0.5, *r[5:]) for r in rows[cut + 1:]]
            p = PT.decode(PT.build_symbol(bent, [s])[0]["blob"])
            for a, b in zip(full[:cut - j0 + 1], p[:cut - j0 + 1]):
                for x, y in zip(a, b):
                    self.assertTrue((math.isnan(x) and math.isnan(y)) or x == y)
            self.assertNotEqual(full[cut - j0 + 1], p[cut - j0 + 1])


if __name__ == "__main__":
    unittest.main()

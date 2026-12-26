"""E048 iki yonlu tetik islem ureticileri (docs/orion/KANAL_PROMPT.md, orion/lab/kanal.py). Sentetik veri, ag yok."""
import random
import unittest

from orion import TF_MS
from orion.lab import kanal as K
from orion.lab import labels as L

QV = 1e9          # 360 mumdan sonra 30 gun ort. gunluk hacim cok yuksek -> likidite gecer


def walk(n, seed=3, start=100.0, vol=0.012, drift=0.0):
    rnd = random.Random(seed)
    rows, px = [], start
    for k in range(n):
        o = px
        c = o * (1 + rnd.gauss(drift, vol))
        h = max(o, c) * (1 + abs(rnd.gauss(0, vol / 2)))
        lw = min(o, c) * (1 - abs(rnd.gauss(0, vol / 2)))
        rows.append((k * TF_MS, o, h, lw, c, 1000.0, QV, 10, 500.0, QV / 2))
        px = c
    return rows


def flat(n, px=100.0, band=0.002):
    """Dar yatay seri: kanal [px*(1-band), px*(1+band)]."""
    return [(k * TF_MS, px, px * (1 + band), px * (1 - band), px, 1000.0, QV, 10, 500.0, QV / 2) for k in range(n)]


def add(rows, o, h, lw, c, qv=QV):
    rows.append((rows[-1][0] + TF_MS, o, h, lw, c, 1000.0, qv, 10, 500.0, qv / 2))


class TestRolling(unittest.TestCase):
    def test_matches_brute_force(self):
        rnd = random.Random(1)
        v = [rnd.random() for _ in range(60)]
        for fn in (max, min):
            p, q = K.roll_prev(v, 7, fn), K.roll_incl(v, 7, fn)
            for i in range(60):
                self.assertEqual(p[i], fn(v[i - 7:i]) if i >= 7 else None)
                self.assertEqual(q[i], fn(v[i - 6:i + 1]) if i >= 6 else None)


class TestK2(unittest.TestCase):
    def setUp(self):
        self.cfg = K._cfg()
        self.slip = self.cfg.slippage_pct / 100

    def base(self):
        return flat(400)                                   # >= 360: likidite tanimli

    def test_long_fill_and_channel_exit(self):
        r = self.base()
        H = 100 * 1.002
        add(r, 100.1, 101.0, 100.05, 100.9)                # mum icinde H gecildi -> long, dolum H'den
        for k in range(60):                                # 42 mumdan uzun yukari trend
            add(r, 101 + k * 0.3, 101.3 + k * 0.3, 100.9 + k * 0.3, 101.2 + k * 0.3)
        add(r, r[-1][4], r[-1][4], 90.0, 91.0)             # sert dusus: kanal stopu calisir (i=461)
        add(r, 91, 91.2, 90.8, 91)
        tr = K.k2_symbol(r, self.cfg, min_qv=1e6)
        self.assertEqual(len(tr), 1, tr)
        t = tr[0]
        self.assertEqual(t["side"], "long")
        self.assertAlmostEqual(t["entry"], H * (1 + self.slip))
        self.assertEqual(t["entry_ts"], r[400][0])
        self.assertEqual(t["reason"], "KANAL")
        xlo = min(x[3] for x in r[461 - 42:461])           # cikis mumundan onceki 42 mumun dibi
        self.assertAlmostEqual(t["exit"], xlo * (1 - self.slip))
        self.assertEqual(t["exit_ts"], r[461][0] + TF_MS)
        self.assertGreater(t["pnl"], 0)

    def test_gap_open_fills_at_open_short(self):
        r = self.base()
        add(r, 99.0, 99.1, 98.9, 99.0)                     # L'nin altinda acildi -> acilistan short
        add(r, 99.0, 200.0, 98.9, 150.0)                   # stop cok yukarida vurulur
        tr = K.k2_symbol(r, self.cfg, min_qv=1e6)
        self.assertEqual(tr[0]["side"], "short")
        self.assertAlmostEqual(tr[0]["entry"], 99.0 * (1 - self.slip))

    def test_entry_bar_stop_is_pessimistic(self):
        r = flat(400, band=0.001)
        r[350] = (r[350][0], 100, 103, 97, 100) + r[350][5:]   # kanal genis [97, 103], ATR 50 mumda soner
        add(r, 102.9, 103.5, 102.5, 103.2)                 # H gecildi; ayni mumda dip stopun altinda, L'ye degmedi
        tr = K.k2_symbol(r, self.cfg, min_qv=1e6)
        t = tr[0]
        self.assertEqual(t["side"], "long")
        self.assertAlmostEqual(t["entry"], 103 * (1 + self.slip))
        self.assertEqual((t["reason"], t["exit_ts"]), ("SL", r[400][0] + TF_MS))
        self.assertAlmostEqual(t["exit"], (t["entry"] - t["sl_dist"]) * (1 - self.slip))
        self.assertLess(t["pnl"], 0)

    def test_equal_high_is_not_breakout(self):
        cnt = {}
        self.assertEqual(K.k2_symbol(self.base(), self.cfg, min_qv=1e6, counts=cnt), [])
        self.assertEqual(cnt, {})

    def test_both_sides_same_bar_no_trade(self):
        r = self.base()
        add(r, 100.0, 101.0, 99.0, 100.0)
        cnt = {}
        tr = K.k2_symbol(r, self.cfg, min_qv=1e6, counts=cnt)
        self.assertEqual(tr, [])
        self.assertEqual(cnt.get("iki_yon"), 1)

    def test_wide_stop_and_liquidity_excluded(self):
        r = walk(400, vol=0.08)                            # ATR cok buyuk -> 2xATR > %6
        cnt = {}
        self.assertEqual(K.k2_symbol(r, self.cfg, min_qv=1e6, counts=cnt), [])
        self.assertGreater(cnt.get("genis_stop", 0), 0)
        cnt = {}
        r = self.base()
        add(r, 100.1, 101.0, 100.05, 100.9)
        self.assertEqual(K.k2_symbol(r, self.cfg, min_qv=1e12, counts=cnt), [])
        self.assertEqual(cnt.get("likidite"), 1)

    def test_one_position_and_no_reentry_on_exit_bar(self):
        r = walk(3000, seed=11, vol=0.01)
        tr = K.k2_symbol(r, self.cfg, min_qv=1e6)
        self.assertGreater(len(tr), 5)
        for a, b in zip(tr, tr[1:]):
            self.assertGreater(b["bar_ts"], a["exit_ts"] - TF_MS)   # yeni giris mumu > cikis mumu
        for t in tr:
            self.assertLessEqual(t["sl_dist"] / t["entry"] * 100, self.cfg.max_sl_pct)

    def test_stop_never_moves_against(self):
        r = walk(3000, seed=5, vol=0.01)
        lv = K.k2_levels(r)
        for t in K.k2_symbol(r, self.cfg, min_qv=1e6, lv=lv):
            if t["reason"] == "KANAL":
                d = 1 if t["side"] == "long" else -1
                stop0 = t["entry"] - d * t["sl_dist"]
                self.assertGreater(d * (t["exit"] / (1 - d * self.slip) - stop0), -1e-9)


class TestK1(unittest.TestCase):
    def test_equals_labels_for_ema_aligned(self):
        cfg = K._cfg()
        n_eq = n_cnt = 0
        for seed in (1, 2, 3, 4):
            r = walk(2500, seed=seed, vol=0.01)
            lab = {x["bar_ts"]: x for x in L.label_symbol(r)}
            tr = K.k1_symbol(r, cfg, min_qv=1e6)
            for t in tr:
                self.assertLessEqual(t["sl_dist"] / (t["entry"] / (1 + (1 if t["side"] == "long" else -1)
                                                     * cfg.slippage_pct / 100)) * 100, cfg.max_sl_pct + 1e-6)
                if t["counter_ema"]:
                    n_cnt += 1
                    continue
                x = lab[t["bar_ts"]]
                self.assertEqual((x["side"], x["entry"], x["st_exit_ts"], x["st_exit"], x["st_pnl"]),
                                 (t["side"], t["entry"], t["exit_ts"], t["exit"], t["pnl"]))
                n_eq += 1
            for a, b in zip(tr, tr[1:]):
                self.assertGreater(b["bar_ts"], a["exit_ts"] - TF_MS)
        self.assertGreater(n_eq, 0)
        self.assertGreater(n_cnt, 0)                       # EMA'ya ters donusler de islem


class TestLookahead(unittest.TestCase):
    def test_clean(self):
        r = walk(800, seed=9)
        for i in (300, 450, 700):
            self.assertEqual(K.lookahead_check(r, i), [])

    def test_catches_leaky_level(self):
        def leaky(rows):
            lv = K.k2_levels(rows)
            lv["H"] = K.roll_incl([x[2] for x in rows], K.N_ENTRY, max)   # i mumunu da gorur
            return lv
        r = walk(800, seed=9)
        self.assertTrue(any(e.startswith("K2") for e in K.lookahead_check(r, 450, k2_fn=leaky)))


class TestGuards(unittest.TestCase):
    def test_unknown_arm(self):
        with self.assertRaises(ValueError):
            K.trades(None, "K9")


if __name__ == "__main__":
    unittest.main()


class TestPortfolioReentry(unittest.TestCase):
    """Denetci E048-1: K2'de cikis mumu j'den sonraki j+1 mumunda yeni giris portfoyde dusmemeli."""

    def test_k2_reentry_next_bar_kept(self):
        from orion import TF_MS
        from orion.lab import kanal_run as KR
        from orion.lab import portfolio as P
        t0 = 1_700_000_000_000 // TF_MS * TF_MS

        def tr(i, exit_bar, entry, exit_, pnl):
            return {"arm": "K2", "symbol": "AAA", "bar_ts": t0 + i * TF_MS, "side": "long",
                    "entry_ts": t0 + i * TF_MS, "entry": entry, "sl_dist": 2.0, "adx": 20.0,
                    "exit_ts": t0 + exit_bar * TF_MS + TF_MS, "exit": exit_, "reason": "SL", "pnl": pnl,
                    "funding": 0.0, "r": pnl / 21}
        a = tr(10, 10, 100.0, 98.0, -21.0)          # giris mumunda stop (j = 10)
        b = tr(11, 15, 101.0, 105.0, 30.0)          # j + 1 = 11: yeni kirilim
        c = tr(15, 15, 104.0, 102.0, -21.0)         # cikis mumunda (15) giris: dusmeli
        pol = KR.pol(0.0)
        res = P.simulate([KR.to_sig(x) for x in (a, b, c)], pol)
        self.assertEqual([t["entry_ts"] for t in res.trades], [a["entry_ts"], b["entry_ts"]])

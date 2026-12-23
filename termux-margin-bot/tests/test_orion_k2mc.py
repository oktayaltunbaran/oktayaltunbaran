"""K2 sigorta kurallari (portfolio.Policy.max_* + orion/lab/k2mc.py): kurallar kapaliyken sonuc ayni, her kural dogru
sinyali atlar (slot harcamaz), RED slot harcar ama sayilmaz; olculer; on kayitli bes kosul; kayit defteri akisi."""
import tempfile
import unittest
from pathlib import Path

from orion.lab import k2mc
from orion.lab import labels as L
from orion.lab import portfolio as P
from orion.lab.registry import Registry
from tests.test_orion_portfolio import DAY, H2, POL, T0, sig


def run(sigs, **kw):
    return P.simulate(sigs, P.Policy(**{**POL.__dict__, **kw}))


def syms(r):
    return sorted(t["symbol"] for t in r.trades)


class TestRules(unittest.TestCase):
    def test_same_side_cap(self):
        sigs = [sig(f"L{i}", T0, adx=50.0 - i) for i in range(7)] + [sig("S", T0, side="short", adx=1.0)]
        r = run(sigs, max_same_side=5)
        self.assertEqual(syms(r), ["L0", "L1", "L2", "L3", "L4", "S"])
        self.assertEqual((r.skipped_rule, r.skipped_slots), (2, 0))

    def test_net_cap_counts_open_positions(self):
        sigs = [sig("S0", T0, side="short", exit_after=5)] + [sig(f"L{i}", T0 + H2, adx=50.0 - i) for i in range(8)]
        r = run(sigs, max_net=5)
        self.assertEqual(len([t for t in r.trades if t["side"] == "long"]), 6)   # 6 long - 1 short = 5

    def test_new_per_bar_cap_and_red_uses_slot(self):
        sigs = [sig("R", T0, adx=99.0, reason=L.REJECTED)] + [sig(f"C{i}", T0, adx=50.0 - i) for i in range(6)]
        r = run(sigs, max_new_per_bar=3)
        self.assertEqual(syms(r), ["C0", "C1", "C2"])
        self.assertEqual((r.rejected, r.skipped_rule), (1, 3))

    def test_rule_skips_do_not_use_slots(self):
        sigs = [sig(f"L{i}", T0, adx=60.0 - i) for i in range(10)] + [sig(f"S{i}", T0, side="short", adx=1.0 - i / 10)
                                                                      for i in range(4)]
        r = run(sigs, max_same_side=5)
        self.assertEqual(len(r.trades), 9)                   # 5 long + 4 short: atlanan long slot harcamadi
        self.assertEqual(r.skipped_rule, 5)

    def test_rules_off_identical(self):
        sigs = [sig(f"C{i}", T0 + (i % 3) * H2, adx=float(i), side="long" if i % 2 else "short", pnl=(-1) ** i * 7.0)
                for i in range(30)]
        a, b = run(sigs), run(sigs, max_same_side=0, max_net=0, max_new_per_bar=0)
        self.assertEqual((a.trades, a.skipped_slots), (b.trades, b.skipped_slots))


class TestJudge(unittest.TestCase):
    def m(self, end=4000.0, dd=500.0, wd=-100.0, wm=-300.0, n=500, halt=False):
        return {"end": end, "max_dd": dd, "worst_day": wd, "worst_month": wm, "n": n, "halt": halt, "skipped_rule": 0}

    def test_pass_and_each_failure(self):
        b, good = self.m(), self.m(end=3900.0, dd=450.0, wd=-80.0, wm=-250.0)
        self.assertEqual(k2mc.judge(b, good, [b] * 5, [good] * 5)["decision"], "gecti")
        cases = {"en kotu gun": self.m(end=3900, dd=450, wd=-100, wm=-250),
                 "en kotu ay": self.m(end=3900, dd=450, wd=-80, wm=-300),
                 "dusus": self.m(end=3900, dd=501, wd=-80, wm=-250),
                 "bitis": self.m(end=3500, dd=450, wd=-80, wm=-250),
                 "islem": self.m(end=3900, dd=450, wd=-80, wm=-250, n=50)}
        for word, r in cases.items():
            j = k2mc.judge(b, r, [b] * 5, [r] * 5)
            self.assertEqual(j["decision"], "dustu", word)
            self.assertTrue(any(word in f for f in j["fails"]), (word, j["fails"]))
        j = k2mc.judge(b, good, [b] * 4, [good] * 3 + [self.m(end=3900, dd=450, wd=-80, wm=-250, halt=True)])
        self.assertIn("alt sinira inme olasiligi artti", j["fails"])

    def test_metrics_by_exit_day_and_month(self):
        r = P.Result(equity=3010.0, max_dd=5.0)
        r.trades = [{"exit_ts": T0, "pnl": -5.0}, {"exit_ts": T0 + H2, "pnl": -3.0}, {"exit_ts": T0 + 40 * DAY, "pnl": 18.0}]
        m = k2mc.metrics(r)
        self.assertEqual((m["worst_day"], m["n"]), (-8.0, 3))
        self.assertLessEqual(m["worst_month"], -8.0)


class TestRegistryFlow(unittest.TestCase):
    def test_preregister_and_record(self):
        reg = Registry(Path(tempfile.mkdtemp()) / "r.jsonl")
        reg.create("E016", title="t", hypothesis="h", null="n", metric="m", baseline="b", data="d", split="s",
                   success="x")
        self.assertEqual(k2mc.preregister(reg), ["E037", "E038", "E039"])
        b = TestJudge().m()
        good = TestJudge().m(end=3900.0, dd=450.0, wd=-80.0, wm=-250.0)
        out = {"signals": 10, "reps": 5, "real": {"None": b, "E037": good, "E038": b, "E039": good},
               "mc_base": {}, "rules": {}}
        for eid, r in (("E037", good), ("E038", b), ("E039", good)):
            out["rules"][eid] = k2mc.judge(b, r, [b] * 5, [r] * 5)
        msgs = k2mc.record(reg, out)
        self.assertEqual(reg.get("E037")["status"], "TESTING")
        self.assertEqual(reg.get("E038")["status"], "FAILED")
        self.assertEqual(len(msgs), 3)


if __name__ == "__main__":
    unittest.main()

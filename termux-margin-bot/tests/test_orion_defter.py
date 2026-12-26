"""research/experiments.csv deney kaydindan turetilir: her deney (basarisiz dahil) bir satir, sayi uydurulmaz."""

import csv
import io
import tempfile
import unittest
from pathlib import Path

from orion.lab import defter
from orion.lab.registry import Registry

F = dict(title="t", hypothesis="h", null="n", metric="m", baseline="b", data="d", split="s", success="x")


class TestDefter(unittest.TestCase):
    def test_every_experiment_one_row_blank_when_no_result(self):
        with tempfile.TemporaryDirectory() as d:
            reg = Registry(Path(d) / "r.jsonl", now=iter(range(100, 200)).__next__)
            reg.create("E900", **F)
            reg.create("E901", **{**F, "title": "ikinci"})
            rows = list(csv.reader(io.StringIO(defter.to_csv(reg.experiments()))))
        self.assertEqual(rows[0], list(defter.COLS))
        self.assertEqual([r[1] for r in rows[1:]], ["E900", "E901"])
        self.assertEqual([r[0] for r in rows[1:]], ["1", "2"])
        i = defter.COLS.index("egitim_fark_R")
        self.assertEqual(rows[1][i], "")

    def test_repo_csv_matches_registry(self):
        root = Path(__file__).resolve().parent.parent
        exps = Registry(root / "orion" / "experiments" / "registry.jsonl").experiments()
        got = (root / "research" / "experiments.csv").read_text(encoding="utf-8")
        self.assertEqual(got, defter.to_csv(exps), "python -m orion defter calistirilmamis")


if __name__ == "__main__":
    unittest.main()

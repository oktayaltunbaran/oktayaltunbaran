"""A1: istatistik araclari (saf Python, tekrarlanabilir: sabit tohum).

* block_bootstrap_ci: ortalama icin dairesel blok bootstrap guven araligi. Zamana gore sirali
  ornekte ardisik islemler birbirine bagimli oldugundan tekil yeniden ornekleme araligi daraltir.
* permutation_filter_p: "filtre rastgele elemeden iyi mi" testi. Ayni sayida rastgele altkume
  secilir; gozlenen ortalamadan buyuk-esit olanlarin orani p-degeridir.
* holm: coklu test duzeltmesi (Holm-Bonferroni).
"""

from __future__ import annotations

import math
import random
from typing import Dict, Optional, Sequence


def summary(xs: Sequence[float]) -> Dict:
    n = len(xs)
    if not n:
        return {"n": 0}
    wins = [x for x in xs if x > 0]
    gl = -sum(x for x in xs if x <= 0)
    cum = peak = mdd = 0.0
    streak = worst = 0
    for x in xs:
        cum += x
        peak = max(peak, cum)
        mdd = max(mdd, peak - cum)
        streak = streak + 1 if x <= 0 else 0
        worst = max(worst, streak)
    return {"n": n, "mean": sum(xs) / n, "sum": sum(xs), "win_pct": 100 * len(wins) / n,
            "pf": (sum(wins) / gl) if gl > 0 else None, "max_dd": mdd, "max_loss_streak": worst}


def block_bootstrap_ci(xs: Sequence[float], block: int = 10, reps: int = 2000, alpha: float = 0.05,
                       seed: int = 7) -> Optional[tuple]:
    n = len(xs)
    if n < 2:
        return None
    rng = random.Random(seed)  # nosec B311 - istatistik, kasitli tekrarlanabilir; guvenlik amacli degil
    b = max(1, min(block, n))
    k = math.ceil(n / b)
    means = []
    for _ in range(reps):
        tot = 0.0
        cnt = 0
        for _ in range(k):
            s = rng.randrange(n)
            for j in range(b):
                if cnt == n:
                    break
                tot += xs[(s + j) % n]
                cnt += 1
        means.append(tot / n)
    means.sort()
    lo = means[int(alpha / 2 * reps)]
    hi = means[min(reps - 1, int((1 - alpha / 2) * reps))]
    return lo, hi


def block_bootstrap_stat(items: Sequence, fn, block: int = 10, reps: int = 2000, alpha: float = 0.05,
                         seed: int = 13) -> Optional[tuple]:
    """Genel dairesel blok bootstrap: zamana gore sirali `items` uzerinde fn(ornek) istatistiginin
    %95 araligi (or. filtre farki = ort(tutulan) - ort(hepsi)). fn None donerse o tekrar atlanir."""
    n = len(items)
    if n < 2:
        return None
    rng = random.Random(seed)  # nosec B311 - istatistik, kasitli tekrarlanabilir; guvenlik amacli degil
    b = max(1, min(block, n))
    k = math.ceil(n / b)
    vals = []
    for _ in range(reps):
        smp = []
        for _ in range(k):
            s = rng.randrange(n)
            smp.extend(items[(s + j) % n] for j in range(b))
        v = fn(smp[:n])
        if v is not None:
            vals.append(v)
    if len(vals) < reps // 2:
        return None
    vals.sort()
    m = len(vals)
    return vals[int(alpha / 2 * m)], vals[min(m - 1, int((1 - alpha / 2) * m))]


def permutation_filter_p(all_xs: Sequence[float], kept_mask: Sequence[bool], reps: int = 2000,
                         seed: int = 11) -> Optional[float]:
    """Tek yonlu: H1 = filtrenin tuttuklarinin ortalamasi rastgele ayni boyutlu altkumeden yuksek."""
    xs = list(all_xs)
    m = sum(1 for k in kept_mask if k)
    if m == 0 or m == len(xs):
        return None
    obs = sum(x for x, k in zip(xs, kept_mask) if k) / m
    rng = random.Random(seed)  # nosec B311 - istatistik, kasitli tekrarlanabilir; guvenlik amacli degil
    ge = 0
    for _ in range(reps):
        if sum(rng.sample(xs, m)) / m >= obs - 1e-12:
            ge += 1
    return (ge + 1) / (reps + 1)


def holm(pvals: Dict[str, float]) -> Dict[str, float]:
    """Duzeltilmis p-degerleri (monoton)."""
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    m = len(items)
    out, running = {}, 0.0
    for i, (k, p) in enumerate(items):
        running = max(running, min(1.0, (m - i) * p))
        out[k] = running
    return out

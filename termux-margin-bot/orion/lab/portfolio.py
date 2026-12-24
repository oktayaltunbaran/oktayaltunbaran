"""R1: portfoy simulatoru. Sinyal hafizasini zaman sirasiyla botun kurallariyla oynatir.

Botla (bot/engine.py, bot/risk.py, PaperBroker) ayni olan kurallar:
* Karar ani mum kapanisi T = bar_ts + 2s. Once T'ye kadar kapanan pozisyonlar islenir, sonra sinyaller.
* Ayni coinde ikinci pozisyon yok; o mum icinde kapanan coine ayni mumda yeniden giris yok.
* Bos yer kadar sinyal, ADX'e gore buyukten kucuge (esitlikte coin adi). Sirasi gelen sinyal risk
  kuralina takilirsa yeri bosa gider (motordaki `cand[:slots]` gibi).
* Kilitler (bot/risk.check_guards): gunluk kayip (UTC gunu), ust uste kayip, en dusuk bakiye.
  Ust uste kayip kilidi `/devam` ister: `resume` politikasi bunu modeller ("ertesi_gun" birincil).
* Boyut: bot/risk.size_fixed / size_position, bos bakiye = bakiye - acik pozisyonlarin marjini
  (PaperBroker.free_balance). Bakiye gerceklesen K/Z'dir (acik pozisyonun kagit K/Z'si sayilmaz).
* Bakiye yetmeyip boyut kuculurse kullanici semasinda (FX) stop/hedef fiyati degisir: o islemin yolu
  mumlardan yeniden hesaplanir. Supertrend'de (ST) cikis yolu miktardan bagimsizdir; K/Z yeni
  miktarla yeniden hesaplanir. Funding miktarla olceklenir; FX yolu degistiyse yeniden hesaplanir.

Bilinen fark (ROADMAP §17): motor, onceki mumun kapanisinda Supertrend donusuyle kapanan coine bir
sonraki mumda girmez (kapanis saati o mumun acilisindan sonra); bot/backtest.py girer. Simulator
R1 kapisi icin backtest'i izler.

Bu modul emir gondermez; yalnizca olcer.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from bot.config import Settings
from bot.risk import RiskReject, realized_pnl, size_fixed, size_position

from .. import TF, TF_MS
from . import labels as L
from . import walkforward as W

DAY_MS = 86_400_000
RESUME = ("ertesi_gun", "hemen", "yok")


@dataclass(frozen=True)
class Policy:
    scheme: str = "fx"                 # fx = kullanici semasi, st = Supertrend cikisi
    max_positions: int = 9
    start_equity: float = 3000.0
    max_daily_loss: float = 200.0
    max_consecutive_losses: int = 6
    min_equity: float = 2000.0         # telefondaki ayar; kodun varsayilani 20
    resume: str = "ertesi_gun"         # seri kilidinden sonra /devam: ertesi UTC gunu / hemen / hic
    guards: bool = True
    funding: bool = True
    fee_mult: float = 1.0              # stres: komisyon x2 (yaklasik: stop/hedef fiyatlari ayni kalir)
    min_qv: float = 20e6
    max_same_side: int = 0             # K2/E037: ayni yonde en cok N acik pozisyon (0 = kapali)
    max_net: int = 0                   # K2/E038: |long - short| en cok N (0 = kapali)
    max_new_per_bar: int = 0           # K2/E039: ayni mumda en cok K yeni giris (0 = kapali)
    log_skips: bool = False            # K1: atlanan her sinyali nedeniyle Result.skips'e yaz (sonuc degismez)
    size_rule: str = ""                # U1/F2: "" (kapali) | "isi" (acik risk <= heat_r) | "yon" (ayni yon olcegi)
    heat_r: float = 9.0                # F2a: toplam acik risk tavani (R)
    side_k: int = 5                    # F2b: risk = 1R * min(1, side_k / (ayni yonde acik + 1))


@dataclass
class Sig:
    symbol: str
    bar_ts: int
    side: str
    entry_ts: int
    entry: float
    sl_dist: float
    adx: float
    exit_ts: Optional[int]        # None: veri bitti (acik) ya da RED
    exit: Optional[float]
    reason: str
    pnl: Optional[float]
    funding: Optional[float]
    off: int = 0                  # bootstrap zaman kaydirmasi (yol aramasi orijinal zamanla)
    legs: Optional[Tuple[Tuple[float, float], ...]] = None   # R3 cok bacakli cikis: (fiyat, miktar payi)
    tp_px: Optional[float] = None  # D3: fiyata bagli hedef (yeniden boyutlamada da ayni fiyat); None = sema hedefi
    addon: float = 0.0            # U1/F1: ek bacagin K/Z'si ($, etiket miktarinda); miktarla olceklenir


@dataclass
class Pos:
    sig: Sig
    qty: float
    margin: float
    exit_ts: Optional[int]        # zaman cizelgesinde (off dahil)
    pnl: Optional[float]
    reason: str
    risk_r: float = 1.0           # U1/F2: bu pozisyonun riski (R)


@dataclass
class Result:
    trades: List[dict] = field(default_factory=list)
    equity: float = 0.0
    curve: List[Tuple[int, float]] = field(default_factory=list)
    skipped_slots: int = 0
    skipped_guard: int = 0
    skipped_held: int = 0
    skipped_rule: int = 0               # K2 kurallari (yalniz Policy.max_* acikken)
    rejected: int = 0
    resized: int = 0
    no_funding: int = 0
    open_at_end: int = 0
    halted_at: Optional[int] = None     # bakiye en dusuk sinirin altina indigi an
    max_dd: float = 0.0                 # gerceklesen bakiye egrisinde en buyuk dusus ($)
    guard_hits: Dict[str, int] = field(default_factory=dict)
    skips: List[Tuple["Sig", str]] = field(default_factory=list)   # yalniz Policy.log_skips
    taken: List["Sig"] = field(default_factory=list)                # yalniz Policy.log_skips


def scheme_cfg(scheme: str, base: Optional[Settings] = None) -> Settings:
    fx, st = L.schemes(base)
    return fx if scheme == "fx" else st


def plan(cfg: Settings, s: Sig, free: Optional[float]):
    """Botun boyutlandirmasi (bot/risk). RiskReject firlatabilir."""
    d = 1 if s.side == "long" else -1
    if cfg.fixed:
        return size_fixed(cfg, s.side, s.entry, 1.0, L._a2p, None, 5.0, free)
    return size_position(cfg, s.side, s.entry, s.entry - d * s.sl_dist, 0.0, 1.0, L._a2p, None, 5.0, free)


# ------------------------------------------------------------------ veri
def load(conn: sqlite3.Connection, scheme: str, min_qv: float = 20e6, holdout_open: bool = False,
         since: int = 0, until: Optional[int] = None, stats: Optional[dict] = None) -> List[Sig]:
    L.ensure(conn)
    p = scheme
    if p not in ("fx", "st"):
        raise ValueError("scheme fx ya da st")
    # Sinyal hafizasi sinyalleri sabit semanin stratejisiyle uretir. Supertrend modunda strateji stop
    # mesafesi MAX_SL_PCT'yi asan sinyali ENGELLER (bot/strategy.py): o sinyal ST botunda hic olusmaz.
    max_sl = scheme_cfg(p).max_sl_pct if p == "st" else None
    q = (f"SELECT s.symbol, s.bar_ts, s.side, s.entry_ts, s.entry, s.sl_dist, s.{p}_exit_ts, s.{p}_exit, "  # nosec B608 - fx/st
         f"s.{p}_reason, s.{p}_pnl, s.{p}_funding, s.features, k.close FROM signals s LEFT JOIN klines k "
         f"ON k.symbol = s.symbol AND k.tf = ? AND k.open_time = s.bar_ts WHERE s.bar_ts >= ? ORDER BY s.bar_ts, s.symbol")
    out = []
    blocked = 0
    for sym, bt, side, ets, entry, sld, xts, x, why, pnl, fnd, feats, close in conn.execute(q, (TF, since)):
        if until is not None and bt >= until:
            continue
        if not holdout_open and bt >= W.HOLDOUT_START:
            continue
        f = json.loads(feats)
        qv = f.get("quote_vol_30d")
        if min_qv and (qv is None or qv < min_qv):
            continue
        if max_sl is not None:
            if close is None:
                raise ValueError(f"{sym} {bt}: sinyal mumunun kapanisi yok (ST engel kontrolu yapilamaz)")
            if sld / close * 100 > max_sl:
                blocked += 1
                continue
        adx = f.get("adx")
        out.append(Sig(sym, bt, side, ets, entry, sld, -1.0 if adx is None else adx, xts, x, why or "", pnl, fnd))
    if not holdout_open:
        out = [s for s in out if s.bar_ts < W.HOLDOUT_START]
    if stats is not None:
        stats["st_blocked"] = blocked
    return out


class Paths:
    """FX yeniden hesaplamasi icin mum yolu (orion klines) ve funding; coin+giris basina onbellek."""

    def __init__(self, conn: sqlite3.Connection, chunk: int = 400):
        self.conn, self.chunk = conn, chunk
        self._c: Dict[Tuple[str, int], List[tuple]] = {}

    def candles(self, sym: str, entry_ts: int) -> Iterator[tuple]:
        key = (sym, entry_ts)
        rows = self._c.setdefault(key, [])
        i = 0
        while True:
            if i >= len(rows):
                start = rows[-1][0] + TF_MS if rows else entry_ts
                more = self.conn.execute(
                    "SELECT open_time, open, high, low, close FROM klines WHERE symbol=? AND tf=? AND open_time>=? "
                    "ORDER BY open_time LIMIT ?", (sym, TF, start, self.chunk)).fetchall()
                if not more:
                    return
                rows.extend(more)
            yield rows[i]
            i += 1

    def funding(self, sym: str, side: str, qty: float, entry_ts: int, exit_ts: int) -> Optional[float]:
        lo, hi = entry_ts - L.FUNDING_GAP_MS, exit_ts + L.FUNDING_GAP_MS
        fr = self.conn.execute("SELECT ts, rate FROM funding WHERE symbol=? AND ts BETWEEN ? AND ? ORDER BY ts",
                               (sym, lo, hi)).fetchall()
        opens = {r[0]: r[1] for r in self.conn.execute(
            "SELECT open_time, open FROM klines WHERE symbol=? AND tf=? AND open_time BETWEEN ? AND ?",
            (sym, TF, lo - TF_MS, hi))}
        return L.funding_pnl(side, qty, entry_ts, exit_ts, fr, [f[0] for f in fr], opens)


def fx_path(cfg: Settings, s: Sig, sl: float, tp: float, qty: float, paths: Paths):
    """bot/backtest.py sabit hedef dalinin birebiri: once stop (fitil, kayma), sonra hedef."""
    d = 1 if s.side == "long" else -1
    slip = cfg.slippage_pct / 100
    for ts, _o, hi, lo, _c in paths.candles(s.symbol, s.entry_ts):
        exit_px = None
        if (lo <= sl) if d == 1 else (hi >= sl):
            exit_px, reason = sl * (1 - d * slip), "SL"
        elif (hi >= tp) if d == 1 else (lo <= tp):
            exit_px, reason = tp, "TP"
        if exit_px is not None:
            pnl, _ = realized_pnl(s.side, s.entry, exit_px, qty, cfg.fee_rate)
            return ts + TF_MS, exit_px, reason, pnl
    return None, None, None, None


# ------------------------------------------------------------------ simulasyon
def _day(ts: int) -> int:
    return ts - ts % DAY_MS


def simulate(sigs: Sequence[Sig], pol: Policy, paths: Optional[Paths] = None,
             base: Optional[Settings] = None) -> Result:
    if pol.resume not in RESUME:
        raise ValueError(f"resume {RESUME}")
    cfg = scheme_cfg(pol.scheme, base)
    by_t: Dict[int, List[Sig]] = {}
    for s in sigs:
        by_t.setdefault(s.bar_ts + s.off + TF_MS, []).append(s)
    times = sorted(by_t)
    res = Result(equity=pol.start_equity, curve=[(times[0] if times else 0, pol.start_equity)])
    eq = pol.start_equity
    open_: Dict[str, Pos] = {}
    last_exit: Dict[str, int] = {}
    day_pnl: Dict[int, float] = {}
    streak = 0
    resume_at: Optional[int] = None
    peak, mdd = eq, 0.0
    label_qty: Dict[Tuple[str, int], float] = {}

    def close_until(t: Optional[int]) -> None:
        nonlocal eq, streak, resume_at, peak, mdd
        ready = sorted((p for p in open_.values() if p.exit_ts is not None and (t is None or p.exit_ts <= t)),
                       key=lambda p: (p.exit_ts, p.sig.symbol))
        for p in ready:
            if resume_at is not None and p.exit_ts > resume_at:
                streak, resume_at = 0, None
            del open_[p.sig.symbol]
            eq += p.pnl
            day_pnl[_day(p.exit_ts)] = day_pnl.get(_day(p.exit_ts), 0.0) + p.pnl
            streak = streak + 1 if p.pnl < 0 else 0
            last_exit[p.sig.symbol] = p.exit_ts
            peak = max(peak, eq)
            mdd = max(mdd, peak - eq)
            res.curve.append((p.exit_ts, eq))
            res.trades.append({"symbol": p.sig.symbol, "side": p.sig.side, "entry_ts": p.sig.entry_ts + p.sig.off,
                               "exit_ts": p.exit_ts, "pnl": p.pnl, "qty": p.qty, "reason": p.reason,
                               "r": p.pnl / cfg.sl_loss_usdt})
            if res.halted_at is None and pol.guards and eq < pol.min_equity:
                res.halted_at = p.exit_ts

    def guard(t: int) -> Optional[str]:
        nonlocal streak, resume_at
        if not pol.guards:
            return None
        if resume_at is not None and t >= resume_at:
            streak, resume_at = 0, None
        if eq < pol.min_equity:
            return "bakiye"
        if day_pnl.get(_day(t), 0.0) <= -pol.max_daily_loss:
            return "gunluk"
        if streak >= pol.max_consecutive_losses:
            if resume_at is None:
                resume_at = {"hemen": t, "ertesi_gun": _day(t) + DAY_MS, "yok": 2 ** 62}[pol.resume]
            return "seri"
        return None

    for t in times:
        close_until(t)
        cand = [s for s in by_t[t] if s.symbol not in open_]
        res.skipped_held += len(by_t[t]) - len(cand)
        if pol.log_skips:
            res.skips.extend((s, "acik") for s in by_t[t] if s.symbol in open_)
            res.skips.extend((s, "ayni_mum") for s in cand if last_exit.get(s.symbol, -1) > s.bar_ts + s.off)
        cand = [s for s in cand if last_exit.get(s.symbol, -1) <= s.bar_ts + s.off]   # bu mumda kapanan coin
        if not cand:
            continue
        slots = pol.max_positions - len(open_)
        if slots <= 0:
            res.skipped_slots += len(cand)
            if pol.log_skips:
                res.skips.extend((s, "slot_dolu") for s in cand)
            continue
        g = guard(t)
        if g:
            res.skipped_guard += len(cand)
            res.guard_hits[g] = res.guard_hits.get(g, 0) + 1
            if pol.log_skips:
                res.skips.extend((s, g) for s in cand)
            continue
        cand.sort(key=lambda s: (-s.adx, s.symbol))
        if pol.max_same_side or pol.max_net or pol.max_new_per_bar:
            # K2 kurallari: ADX sirasiyla yururken kurali bozacak sinyal atlanir (slot harcamaz); RED sinyal motordaki
            # gibi slot harcar ve kural sayimina girmez. Kurallar kapaliyken asagidaki cand[:slots] ile ayni.
            n_side = {"long": 0, "short": 0}
            for p_ in open_.values():
                n_side[p_.sig.side] += 1
            chosen, new = [], 0
            for s in cand:
                if len(chosen) >= slots:
                    res.skipped_slots += 1
                    if pol.log_skips:
                        res.skips.append((s, "slot_adx"))
                    continue
                if s.reason != L.REJECTED and s.entry is not None:
                    other = "short" if s.side == "long" else "long"
                    if ((pol.max_same_side and n_side[s.side] + 1 > pol.max_same_side)
                            or (pol.max_net and n_side[s.side] + 1 - n_side[other] > pol.max_net)
                            or (pol.max_new_per_bar and new + 1 > pol.max_new_per_bar)):
                        res.skipped_rule += 1
                        if pol.log_skips:
                            res.skips.append((s, "kural"))
                        continue
                    n_side[s.side] += 1
                    new += 1
                chosen.append(s)
        else:
            chosen = cand[:slots]
            res.skipped_slots += max(0, len(cand) - slots)
            if pol.log_skips:
                res.skips.extend((s, "slot_adx") for s in cand[slots:])
        for s in chosen:
            if s.reason == L.REJECTED or s.entry is None:
                res.rejected += 1
                if pol.log_skips:
                    res.skips.append((s, "red"))
                continue
            scale = 1.0
            if pol.size_rule == "isi":
                scale = min(1.0, pol.heat_r - sum(p_.risk_r for p_ in open_.values()))
                if scale < 0.25:
                    res.skipped_rule += 1
                    if pol.log_skips:
                        res.skips.append((s, "isi"))
                    continue
            elif pol.size_rule == "yon":
                same = sum(1 for p_ in open_.values() if p_.sig.side == s.side)
                scale = min(1.0, pol.side_k / (same + 1))
            elif pol.size_rule:
                raise ValueError(f"size_rule: {pol.size_rule}")
            free = eq - sum(p.margin for p in open_.values())
            try:
                pl = plan(cfg, s, free)
            except RiskReject:
                res.rejected += 1
                if pol.log_skips:
                    res.skips.append((s, "sermaye"))
                continue
            if pol.log_skips:
                res.taken.append(s)
            key = (s.symbol, s.entry_ts)
            if key not in label_qty:
                label_qty[key] = plan(cfg, s, cfg.paper_start_equity).base_qty
            q0, qty = label_qty[key], pl.base_qty
            exit_ts, xp, pnl, why, fund = s.exit_ts, s.exit, s.pnl, s.reason, s.funding
            if abs(qty - q0) > 1e-12:
                res.resized += 1
                if cfg.fixed:          # stop/hedef fiyati yeni nominale gore degisti: yolu yeniden yuru
                    if paths is None:
                        raise ValueError("FX yeniden boyutlama mum yolu ister (paths)")
                    exit_ts, xp, why, pnl = fx_path(cfg, s, pl.sl, pl.tp if s.tp_px is None else s.tp_px, qty, paths)
                    fund = paths.funding(s.symbol, s.side, qty, s.entry_ts, exit_ts) if (
                        exit_ts is not None and pol.funding) else None
                else:                  # ST: cikis yolu miktardan bagimsiz
                    if s.legs:
                        pnl = sum(realized_pnl(s.side, s.entry, px, qty * fr, cfg.fee_rate)[0] for px, fr in s.legs)
                    elif xp is not None:
                        pnl, _ = realized_pnl(s.side, s.entry, xp, qty, cfg.fee_rate)
                    fund = None if s.funding is None else s.funding * qty / q0
            if pnl is not None and s.addon:
                pnl += s.addon * qty / q0
            if pnl is not None:
                if pol.fee_mult != 1.0:
                    legs = s.legs or ((xp, 1.0),)
                    pnl -= (pol.fee_mult - 1.0) * sum((s.entry + px) * qty * fr for px, fr in legs) * cfg.fee_rate
                if pol.funding:
                    if fund is None:
                        res.no_funding += 1
                    else:
                        pnl += fund
            if scale != 1.0:           # F2: ST cikisi miktardan bagimsiz -> K/Z, miktar, marjin dogrusal
                qty, pnl = qty * scale, (None if pnl is None else pnl * scale)
            open_[s.symbol] = Pos(s, qty, pl.notional * scale / cfg.leverage,
                                  None if exit_ts is None else exit_ts + s.off, pnl, why, scale)
    close_until(None)
    res.open_at_end = len(open_)
    res.equity = eq
    res.max_dd = mdd
    return res


# ------------------------------------------------------------------ Monte Carlo + rapor
def day_block_resample(sigs: Sequence[Sig], lo: int, hi: int, block: int, rng) -> List[Sig]:
    """Dairesel gun-blok yeniden ornekleme: [lo, hi) gunleri `block` gunluk bloklar halinde rastgele
    dizilir; ayni gunun tum coinleri birlikte tasinir (coinler arasi es hareket korunur)."""
    days = list(range(_day(lo), _day(hi - 1) + DAY_MS, DAY_MS))
    by_day: Dict[int, List[Sig]] = {}
    for s in sigs:
        by_day.setdefault(_day(s.bar_ts), []).append(s)
    out: List[Sig] = []
    k, n = 0, len(days)
    while k < n:
        start = rng.randrange(n)
        for j in range(block):
            if k >= n:
                break
            src = days[(start + j) % n]
            off = days[k] - src
            out += [Sig(**{**s.__dict__, "off": off}) for s in by_day.get(src, ())]
            k += 1
    return out


def stats_of(res: Result, pol: Policy) -> Dict:
    pn = [t["pnl"] for t in res.trades]
    wins, losses = [p for p in pn if p > 0], [p for p in pn if p <= 0]
    streak = best = 0
    for p in pn:
        streak = streak + 1 if p < 0 else 0
        best = max(best, streak)
    return {"n": len(pn), "end": res.equity, "net": res.equity - pol.start_equity,
            "r_mean": (sum(t["r"] for t in res.trades) / len(pn)) if pn else None,
            "pf": (sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else None,
            "win_pct": 100.0 * len(wins) / len(pn) if pn else None, "max_dd": res.max_dd,
            "max_loss_streak": best, "halted": res.halted_at is not None, "halted_at": res.halted_at,
            "skipped_slots": res.skipped_slots, "skipped_guard": res.skipped_guard, "rejected": res.rejected,
            "resized": res.resized, "no_funding": res.no_funding, "open_at_end": res.open_at_end,
            "guard_hits": dict(res.guard_hits)}


def _pct(xs: List[float], q: float) -> Optional[float]:
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(round(q * (len(xs) - 1)))))]


def monte_carlo(sigs: Sequence[Sig], pol: Policy, lo: int, hi: int, reps: int = 500, block: int = 30,
                seed: int = 13, paths: Optional[Paths] = None, progress=lambda s: None,
                base: Optional[Settings] = None) -> Dict:
    import random
    rng = random.Random(seed)  # nosec B311 - istatistiksel yeniden ornekleme, guvenlik degil
    ends, dds, halts, ns = [], [], 0, []
    for k in range(reps):
        r = simulate(day_block_resample(sigs, lo, hi, block, rng), pol, paths, base=base)
        ends.append(r.equity)
        dds.append(r.max_dd)
        ns.append(len(r.trades))
        halts += r.halted_at is not None
        if (k + 1) % 50 == 0:
            progress(f"  monte carlo {k + 1}/{reps}")
    return {"reps": reps, "block_days": block, "seed": seed,
            "end_p05": _pct(ends, 0.05), "end_p50": _pct(ends, 0.5), "end_p95": _pct(ends, 0.95),
            "p_loss": sum(e < pol.start_equity for e in ends) / reps,
            "dd_p50": _pct(dds, 0.5), "dd_p95": _pct(dds, 0.95),
            "p_halt": halts / reps, "n_p50": _pct(ns, 0.5)}


def run(conn: sqlite3.Connection, pol: Policy, split: str, reps: int = 500, progress=lambda s: None) -> Dict:
    """Bir bolum (egitim / dogrulama) icin gercek sira + Monte Carlo. 2026 kilitli."""
    if split not in ("egitim", "dogrulama"):
        raise ValueError("bolum egitim ya da dogrulama (2026 kilitli)")
    lo, hi = W.TRAIN if split == "egitim" else W.VALID
    info: dict = {}
    sigs = load(conn, pol.scheme, pol.min_qv, since=lo, until=hi, stats=info)
    paths = Paths(conn, chunk=60)
    res = simulate(sigs, pol, paths)
    out = {"split": split, "policy": dict(pol.__dict__), "signals": len(sigs),
           "st_blocked": info.get("st_blocked"), "real": stats_of(res, pol)}
    if reps:
        out["mc"] = monte_carlo(sigs, pol, lo, hi, reps, paths=paths, progress=progress)
    return out


def text(results: Sequence[Dict]) -> str:
    def f(x, spec="+.0f"):
        return "-" if x is None else format(x, spec)
    out = ["Portfoy simulasyonu (R1) · botun kurallari: 9 pozisyon, ADX sirasi, kilitler · 2026 KILITLI",
           "Bakiye = gerceklesen K/Z; acik pozisyonun kagit K/Z'si dususe dahil degil (alt sinir).", ""]
    for r in results:
        p, s = r["policy"], r["real"]
        name = "sizin sema (FX %20/%7)" if p["scheme"] == "fx" else "Supertrend (ST, botun gercek ST modu)"
        out.append(f"{r['split']} · {name} · likidite >= {p['min_qv'] / 1e6:g}M$ · baslangic {p['start_equity']:g}$ · "
                   f"en dusuk bakiye {p['min_equity']:g}$ · seri kilidi sonrasi: {p['resume']}"
                   + (f" · komisyon x{p['fee_mult']:g}" if p["fee_mult"] != 1 else ""))
        blk = f" (ST engeli: {r['st_blocked']} sinyal stop > %6)" if r.get("st_blocked") else ""
        out.append(f"  sinyal {r['signals']}{blk} · islem {s['n']} · yer yok {s['skipped_slots']} · kilit {s['skipped_guard']} "
                   f"· red {s['rejected']} · kuculen {s['resized']}")
        out.append(f"  gercek sira: bitis {f(s['end'], '.0f')}$ (net {f(s['net'])}$) · islem basi {f(s['r_mean'], '+.3f')}R · "
                   f"KF {f(s['pf'], '.2f')} · en buyuk dusus {f(s['max_dd'], '.0f')}$ · en uzun kayip serisi "
                   f"{s['max_loss_streak']}" + (" · BAKIYE ALT SINIRINDA DURDU" if s["halted"] else ""))
        m = r.get("mc")
        if m:
            out.append(f"  Monte Carlo ({m['reps']} tekrar, {m['block_days']} gunluk bloklar): bitis %5/%50/%95 = "
                       f"{f(m['end_p05'], '.0f')} / {f(m['end_p50'], '.0f')} / {f(m['end_p95'], '.0f')}$ · zarar olasiligi "
                       f"%{100 * m['p_loss']:.0f} · dusus medyan {f(m['dd_p50'], '.0f')}$, %95 {f(m['dd_p95'], '.0f')}$ · "
                       f"alt sinira inip durma olasiligi %{100 * m['p_halt']:.0f}")
        out.append("")
    return "\n".join(out)

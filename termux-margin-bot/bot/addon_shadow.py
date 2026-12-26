"""S5 / USTA U3: F1b ileriye donuk golge defteri ("+2R'de ek bacak alsaydik").

Kural `orion.lab.usta.addon(k=2)` ile ayni (arastirma tanimi; burada degistirilmez):
- Yalniz paper + RISK_MODE=risk + meta.risk_mode == "risk" olan acik paper islemleri.
- R = ilk stop mesafesi |entry_price - initial_sl|; tetik = giris +/- 2R (long +, short -).
- Tetik yalniz KAPANMIS 2s mumun kapanisinda; ek bacak SONRAKI mumun acilisi x (1 +/- kayma). Bu acilis o mum
  kapaninca kapanmis mum verisinden okunur (fiyat o an bilinen fiyat: bakis-ileri yok). Acilis stopun otesindeyse
  ek yok ("bosluk"). Islem basina en cok BIR ek bacak.
- Ek bacak: risk = RISK_PER_TRADE_USDT, miktar = risk / |acilis - stop|, nominal <= MARGIN_USDT x LEVERAGE,
  stop = ilk giris fiyati. Stop 2s mum FITILI ile (paper broker 1 dk mum kullanir; golge arastirma tanimiyla ayni
  2s mum); cikis = stop x (1 -/+ kayma). Ayni mumda gercek islem de kapandiysa kotu olan fiyat.
- Gercek islem kapaninca acik ek bacak gercek cikis fiyatiyla kapanir. K/Z bot.risk.realized_pnl (komisyon dahil);
  funding hesaplanmaz (arastirmada gercek funding vardi).

Bakiyeye, kilitlere, emirlere, panel sayilarina dokunmaz; ag istegi YAPMAZ (botun mum onbellegini okur).
Hata yalniz loglanir (Engine._addon_call).
"""
from __future__ import annotations

import logging
import sqlite3
import time
from typing import Any, Callable, Dict, List, Optional

from .fmt import g, num
from .risk import realized_pnl

log = logging.getLogger("bot.addon_shadow")

K = 2.0
NOTE = "k=2; tetik 2s kapanış; stop 2s mum fitili; funding yok"
FINAL = ("kapali", "bosluk")
COLS = ("trade_id", "symbol", "side", "r_dist", "trigger", "add_ts", "add_px", "qty", "stop", "status", "exit_ts",
        "exit_px", "why", "pnl", "funding", "note", "created", "updated")


def enabled_for(cfg) -> bool:
    return (not cfg.is_live) and cfg.risk_mode == "risk"


def cache_source(md, venue: Callable[[str], str], cfg) -> Callable[[str], List[list]]:
    """Botun zaten cektigi 2s mumlar (MarketData._candles onbellegi): EK AG ISTEGI YOK. Onbellekte yoksa bos."""
    from .exchanges import asof, closed_candles

    def get(symbol: str) -> List[list]:
        cache, v = getattr(md, "_candles", None) or {}, venue(symbol)
        raw = cache.get((v, symbol, cfg.timeframe)) or []
        return closed_candles(list(raw), cfg.timeframe_ms, asof(md, v, symbol, cfg.timeframe))
    return get


def walk(side: str, entry: float, r: float, rows, cfg, tf_ms: int, prior: Optional[Dict] = None,
         close: Optional[Dict] = None, k: float = K) -> Dict[str, Any]:
    """Saf hesap. rows: kapanmis mumlar [ts, o, h, l, c, ...] giris mumundan itibaren (sirali).
    prior: daha once acilmis bacak {add_ts, add_px, qty}. close: gercek islem kapandi
    {bar_close: cikis mumunun kapanis ms'i, px: gercek cikis fiyati, ts: kapanis ms}."""
    d = 1 if side == "long" else -1
    slip = cfg.slippage_pct / 100
    stop = entry
    out: Dict[str, Any] = {"trigger": entry + d * k * r, "stop": stop, "status": "tetiklenmedi", "add_ts": None,
                           "add_px": None, "qty": None, "exit_ts": None, "exit_px": None, "why": None}
    if prior:
        out.update(status="acik", add_ts=prior["add_ts"], add_px=prior["add_px"], qty=prior["qty"])
    armed = False
    for row in rows:
        ts, o, hi, lo, c = int(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[4])
        if out["add_px"] is None:
            if armed:
                px = o * (1 + d * slip)
                if d * (px - stop) <= 0:
                    out.update(status="bosluk", add_ts=ts, add_px=px)
                    return out
                qty = min(cfg.risk_per_trade_usdt / abs(px - stop), cfg.max_notional_usdt / px)
                out.update(status="acik", add_ts=ts, add_px=px, qty=qty)
            elif (c - out["trigger"]) * d >= 0:
                armed = True
                continue
            else:
                continue
        if ts < out["add_ts"]:
            continue
        if (lo <= stop) if d == 1 else (hi >= stop):
            xp = stop * (1 - d * slip)
            if close is not None and ts + tf_ms >= close["bar_close"]:
                xp = min(xp, close["px"]) if d == 1 else max(xp, close["px"])   # ayni mum: kotu olan
            out.update(status="kapali", exit_ts=ts + tf_ms, exit_px=xp, why="stop")
            return out
    if close is not None and out["status"] == "acik":
        out.update(status="kapali", exit_ts=close["ts"], exit_px=close["px"], why="islem")
    elif close is not None:
        out["exit_ts"] = close["ts"]          # tetiklenmedi, kesinlesti
    return out


class AddonShadow:
    def __init__(self, cfg, storage, candles: Callable[[str], List[list]]):
        self.cfg, self.storage, self.candles = cfg, storage, candles
        self.tf = cfg.timeframe_ms

    def eligible(self, t) -> bool:
        return t.mode == "paper" and (t.meta or {}).get("risk_mode") == "risk" and t.id is not None

    def _row(self, tid: int) -> Optional[Dict]:
        r = self.storage.conn.execute("SELECT * FROM addon_shadow WHERE trade_id=?", (tid,)).fetchone()
        return None if r is None else dict(r)

    def tick(self, now_ms: Optional[int] = None) -> None:
        now = int(time.time() * 1000) if now_ms is None else now_ms
        for t in self.storage.open_trades():
            if not self.eligible(t):
                continue
            try:
                self._update(t, now, None)
            except Exception as e:  # noqa: BLE001 - bir islemin hatasi digerlerini durdurmaz
                log.warning("F1b golge %s: %s", t.symbol, e)

    def on_close(self, t) -> None:
        if not self.eligible(t) or t.exit_price is None:
            return
        at = int(t.closed_at or time.time() * 1000)
        self._update(t, at, {"bar_close": (at // self.tf) * self.tf, "px": float(t.exit_price), "ts": at})

    def _update(self, t, cutoff: int, close: Optional[Dict]) -> None:
        old = self._row(t.id)
        if old is not None and (old["status"] in FINAL or old["exit_ts"] is not None):
            return                               # kesinlesmis kayit degismez (idempotent)
        r = abs(t.entry_price - t.initial_sl)
        if r <= 0:
            return
        start = t.opened_bar_ts + self.tf        # giris mumu = sinyal mumundan sonraki mum
        rows = [c for c in self.candles(t.symbol) if c[0] >= start and c[0] + self.tf <= cutoff]
        prior = None
        if old is not None and old["status"] == "acik":
            prior = {k: old[k] for k in ("add_ts", "add_px", "qty")}
            rows = [c for c in rows if c[0] >= prior["add_ts"]]
        elif rows and rows[0][0] > start:
            log.info("F1b golge %s: onbellek giris mumunu kapsamiyor (ilk %s)", t.symbol, rows[0][0])
        if not rows and close is None and old is None:
            return                               # mum yok (onbellekte degil): sonraki turda
        res = walk(t.side, t.entry_price, r, rows, self.cfg, self.tf, prior=prior, close=close)
        pnl = None
        if res["status"] == "kapali":
            pnl = realized_pnl(t.side, res["add_px"], res["exit_px"], res["qty"], self.cfg.fee_rate)[0]
        now = int(time.time() * 1000)
        vals = {"trade_id": t.id, "symbol": t.symbol, "side": t.side, "r_dist": r, "trigger": res["trigger"],
                "add_ts": res["add_ts"], "add_px": res["add_px"], "qty": res["qty"], "stop": res["stop"],
                "status": res["status"], "exit_ts": res["exit_ts"], "exit_px": res["exit_px"], "why": res["why"],
                "pnl": pnl, "funding": "funding yok", "note": NOTE,
                "created": old["created"] if old else now, "updated": now}
        if old is not None and all(old.get(k) == vals[k] for k in COLS if k != "updated"):
            return
        q = ",".join("?" for _ in COLS)
        sql = "INSERT OR REPLACE INTO addon_shadow(" + ",".join(COLS) + ") VALUES(" + q + ")"
        self.storage.conn.execute(sql, tuple(vals[k] for k in COLS))
        self.storage.conn.commit()


READY_N = 100                 # E040 on kaydi: en az 100 kapanan ek bacak
READY_DAYS = 90               # ve ilk ek bacaktan en az 3 ay


def progress(conn: sqlite3.Connection, now_ms: Optional[int] = None) -> Dict:
    """Hazirlik sayaci: kapanan ek bacak ve ilk ek bacaktan beri gun. Getiri OKUNMAZ (on kayit)."""
    try:
        n = conn.execute("SELECT COUNT(*) FROM addon_shadow WHERE status='kapali'").fetchone()[0]
        first = conn.execute("SELECT MIN(add_ts) FROM addon_shadow WHERE status IN ('acik','kapali') AND add_ts>0").fetchone()[0]
    except sqlite3.Error:
        n, first = 0, None
    now = int(time.time() * 1000) if now_ms is None else now_ms
    return {"n": n, "need_n": READY_N, "start": first, "days": max(0, (now - first) // 86_400_000) if first else 0,
            "need_days": READY_DAYS}


def ready(conn: sqlite3.Connection, now_ms: Optional[int] = None) -> bool:
    """Hazirlik tamam mi (yalniz sayi; getiri okunmaz)."""
    p = progress(conn, now_ms)
    return bool(p["start"]) and p["n"] >= READY_N and p["days"] >= READY_DAYS


def summary(conn: sqlite3.Connection, risk: float = 21.0, now_ms: Optional[int] = None) -> str:
    """Saf ozet metni (haftalik rapora baglanir). E040 on kaydi geregi ara raporda YALNIZ SAYILAR: getiri ancak
    hazirlik tamamken (>= READY_N kapanan VE ilk ek bacaktan >= READY_DAYS gun) TEK BAKIS icin gosterilir.
    GA burada hesaplanmaz (karar orion tarafinda, bir kez)."""
    head = "F1b gölge (+2R'de ek bacak, ileriye dönük)"
    try:
        rows = [dict(zip(("status", "why", "pnl", "exit_ts", "add_ts"), r)) for r in
                conn.execute("SELECT status, why, pnl, exit_ts, add_ts FROM addon_shadow").fetchall()]
    except sqlite3.Error:
        rows = []
    note = ("İleriye dönük gölge (E040); getiri ancak en az 100 ek bacak + 3 ay dolunca TEK bakışta gösterilir. "
            "funding yok (araştırmada gerçek funding vardı).")
    if not rows:
        return f"{head}: henüz kayıt yok.\n{note}"
    opened = [r for r in rows if r["status"] in ("acik", "kapali")]
    closed = [r for r in rows if r["status"] == "kapali"]
    stops = sum(1 for r in closed if r["why"] == "stop")
    gaps = sum(1 for r in rows if r["status"] == "bosluk")
    no_trig = sum(1 for r in rows if r["status"] == "tetiklenmedi" and r["exit_ts"] is not None)
    waiting = sum(1 for r in rows if r["status"] == "tetiklenmedi" and r["exit_ts"] is None)
    first = min((r["add_ts"] for r in opened if r["add_ts"]), default=None)
    now = int(time.time() * 1000) if now_ms is None else now_ms
    days = int((now - first) // 86_400_000) if first else 0
    out = [head, f"ek bacak {len(opened)} (açık {len(opened) - len(closed)}), kapanan {len(closed)}, stop {stops}",
           f"boşluk {gaps}, tetiklenmeyen işlem {no_trig}, tetik bekleyen açık işlem {waiting}"]
    if ready(conn, now):
        tot = sum(r["pnl"] or 0.0 for r in closed) / risk
        out.append(f"TEK BAKIŞ hazır: toplam {num(tot, 2, True)}R, ortalama {num(tot / len(closed), 3, True)}R (1R = {g(risk)} $); "
                   "karar için GA orion tarafında bir kez hesaplanır")
    else:
        out.append(f"hazırlık {len(closed)}/{READY_N} kapanan, {min(days, READY_DAYS)}/{READY_DAYS} gün")
    out.append(note)
    return "\n".join(out)

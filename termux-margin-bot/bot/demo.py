"""Demo hesap: kullanicinin panelden ELLE actigi/kapattigi sanal vadeli islemler.

* Yalnizca MODE=paper'da calisir; canli modda tum islemler reddedilir (panel de gizler).
* Botun simulasyon bakiyesinden (paper_equity) TAMAMEN ayridir: botun strateji
  sonuclari elle islemlerle karismaz.
* Gercek piyasa fiyati kullanilir (borsanin herkese acik verisi); emir borsaya GITMEZ.
* Izole marjin modeli: pozisyon basina kayip en fazla marjindir. Likidasyon fiyati
  bakim marji oranindan (MMR) hesaplanir; borsanin kademeli MMR/likidasyon ucretine gore
  gercek deger biraz farkli olabilir (tahmin oldugu panelde yazar).
* Komisyon: giris ve cikista taker (FEE_RATE); piyasa emirlerinde aleyhte kayma (SLIPPAGE_PCT).
* Izleme: 1 dakikalik mumlarin en yuksek/en dusuk degerleriyle (iki kontrol arasindaki
  fitiller kacmaz). Ayni mumda hem zarar (stop/likidasyon) hem hedef varsa KOTUMSER: zarar.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .fmt import g, money, num, px as px_txt, usd
from .risk import liquidation_estimate

log = logging.getLogger("bot.demo")

SCHEMA = """
CREATE TABLE IF NOT EXISTS demo_kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS demo_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, kind TEXT NOT NULL,
    amount REAL NOT NULL, note TEXT
);
CREATE TABLE IF NOT EXISTS demo_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL, side TEXT NOT NULL, status TEXT NOT NULL,
    margin REAL NOT NULL, leverage INTEGER NOT NULL, qty REAL NOT NULL,
    entry REAL NOT NULL, sl REAL, tp REAL, liq REAL NOT NULL,
    open_fee REAL NOT NULL, opened_at INTEGER NOT NULL, checked_at INTEGER NOT NULL,
    exit REAL, close_fee REAL, pnl REAL, closed_at INTEGER, reason TEXT
);
CREATE INDEX IF NOT EXISTS ix_demo_pos_status ON demo_positions(status);
"""

START_BALANCE = 3000.0
MAX_OPEN = 10
MIN_MARGIN = 1.0
MAX_DEPOSIT = 1_000_000.0
MAX_LEVERAGE = 20
MIN_LIQ_GAP = 0.0  # stop likidasyonun "icinde" olmali (long: sl > liq)

REASONS = {"manual": "elle kapatıldı", "sl": "stop", "tp": "hedef", "liq": "LİKİDASYON"}


class DemoError(ValueError):
    """Kullaniciya gosterilecek, beklenen hata (gecersiz giris, yetersiz bakiye...)."""


class DemoAccount:
    def __init__(self, cfg, db_path: Path, price: Callable[[str], float],
                 candles_1m: Optional[Callable[[str, int], List[list]]] = None,
                 resolve: Optional[Callable[[str], Optional[str]]] = None,
                 notify: Optional[Callable[[str], None]] = None, now: Callable[[], float] = time.time):
        self.cfg = cfg
        self.price = price
        self.candles_1m = candles_1m
        self.resolve = resolve or (lambda s: s)
        self.notify = notify
        self.now = now
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        if self._get("cash") is None:
            self._deposit(START_BALANCE, "başlangıç bakiyesi")

    # ------------------------------------------------------------ yardimcilar
    @property
    def enabled(self) -> bool:
        return not self.cfg.is_live

    def _check_enabled(self) -> None:
        if not self.enabled:
            raise DemoError("Demo hesap canlı modda kapalıdır.")

    def _ms(self) -> int:
        return int(self.now() * 1000)

    def _get(self, key: str) -> Any:
        row = self.conn.execute("SELECT value FROM demo_kv WHERE key=?", (key,)).fetchone()
        return None if row is None else json.loads(row["value"])

    def _set(self, key: str, value: Any) -> None:
        self.conn.execute("INSERT INTO demo_kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (key, json.dumps(value)))

    def _ledger(self, kind: str, amount: float, note: str = "") -> None:
        self.conn.execute("INSERT INTO demo_ledger(ts,kind,amount,note) VALUES(?,?,?,?)",
                          (self._ms(), kind, float(amount), note))

    def _deposit(self, amount: float, note: str) -> None:
        self._set("cash", float(self._get("cash") or 0.0) + amount)
        self._ledger("deposit", amount, note)
        self.conn.commit()

    @property
    def cash(self) -> float:
        return float(self._get("cash") or 0.0)

    def open_positions(self) -> List[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM demo_positions WHERE status='open' ORDER BY id").fetchall()

    def used_margin(self) -> float:
        return sum(p["margin"] for p in self.open_positions())

    def free(self) -> float:
        return self.cash - self.used_margin()

    # ------------------------------------------------------------ islemler
    def deposit(self, amount: float) -> Dict[str, Any]:
        self._check_enabled()
        if not (1 <= amount <= MAX_DEPOSIT):
            raise DemoError(f"Tutar 1 ile {num(MAX_DEPOSIT, 0)} USDT arasında olmalı.")
        with self.lock:
            self._deposit(amount, "kullanıcı ekledi")
            return {"ok": True, "message": f"Demo hesaba {money(amount)} USDT eklendi. Bakiye {money(self.cash)} USDT."}

    def open(self, symbol: str, side: str, margin: float, leverage: int,
             sl: Optional[float] = None, tp: Optional[float] = None) -> Dict[str, Any]:
        self._check_enabled()
        cfg = self.cfg
        if side not in ("long", "short"):
            raise DemoError("Yön long veya short olmalı.")
        if not (1 <= leverage <= MAX_LEVERAGE):
            raise DemoError(f"Kaldıraç 1-{MAX_LEVERAGE} arasında olmalı.")
        if margin < MIN_MARGIN:
            raise DemoError(f"Marjin en az {g(MIN_MARGIN)} USDT olmalı.")
        sym = self.resolve(symbol)
        if not sym:
            raise DemoError(f"{symbol} için borsada USDT vadeli işlem çifti bulunamadı.")
        with self.lock:
            if len(self.open_positions()) >= MAX_OPEN:
                raise DemoError(f"Aynı anda en fazla {MAX_OPEN} demo pozisyon açılabilir.")
            last = float(self.price(sym))
            if not last or last <= 0:
                raise DemoError("Güncel fiyat alınamadı; tekrar deneyin.")
            d = 1 if side == "long" else -1
            entry = last * (1 + d * cfg.slippage_pct / 100)  # piyasa emri: aleyhte kayma
            notional = margin * leverage
            qty = notional / entry
            fee = notional * cfg.fee_rate
            if margin + fee > self.free() + 1e-9:
                raise DemoError(f"Yetersiz bakiye: kullanılabilir {money(self.free())} USDT, "
                                f"gereken {money(margin + fee)} (marjin + komisyon). Bakiye ekleyebilirsiniz.")
            liq = liquidation_estimate(side, entry, leverage, cfg.maint_margin_rate)
            if sl is not None:
                if d * (entry - sl) <= 0:
                    raise DemoError("Stop, girişin " + ("altında" if side == "long" else "üstünde") + " olmalı.")
                if d * (sl - liq) <= MIN_LIQ_GAP:
                    raise DemoError(f"Stop likidasyon fiyatının ({px_txt(liq)}) ötesinde; stop hiç çalışmaz.")
            if tp is not None and d * (tp - entry) <= 0:
                raise DemoError("Hedef, girişin " + ("üstünde" if side == "long" else "altında") + " olmalı.")
            ts = self._ms()
            cur = self.conn.execute(
                "INSERT INTO demo_positions(symbol,side,status,margin,leverage,qty,entry,sl,tp,liq,open_fee,opened_at,checked_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sym, side, "open", margin, leverage, qty, entry, sl, tp, liq, fee, ts, ts))
            self._set("cash", self.cash - fee)
            self._ledger("fee", -fee, f"#{cur.lastrowid} giriş komisyonu")
            self.conn.commit()
            return {"ok": True, "id": cur.lastrowid,
                    "message": (f"Demo {side.upper()} {sym.split('/')[0]} açıldı: giriş {px_txt(entry)} · "
                                f"{g(margin)}$ x {leverage} = {g(round(notional))}$ · liq ~{px_txt(liq)}")}

    def close(self, pos_id: int, price: Optional[float] = None, reason: str = "manual") -> Dict[str, Any]:
        if reason == "manual":
            self._check_enabled()
        with self.lock:
            p = self.conn.execute("SELECT * FROM demo_positions WHERE id=? AND status='open'", (pos_id,)).fetchone()
            if p is None:
                raise DemoError("Açık demo pozisyon bulunamadı (zaten kapanmış olabilir).")
            d = 1 if p["side"] == "long" else -1
            if reason == "liq":
                exit_, fee = p["liq"], 0.0
                gross = -p["margin"]  # izole: kayip marjinle sinirli
            else:
                if price is None:
                    last = float(self.price(p["symbol"]))
                    if not last or last <= 0:
                        raise DemoError("Güncel fiyat alınamadı; tekrar deneyin.")
                    price = last * (1 - d * self.cfg.slippage_pct / 100)  # piyasa emri: aleyhte kayma
                exit_ = float(price)
                gross = d * (exit_ - p["entry"]) * p["qty"]
                fee = exit_ * p["qty"] * self.cfg.fee_rate
                gross = max(gross, -p["margin"])  # izole marjinde marjinden fazla kayip olmaz
            pnl = gross - fee - p["open_fee"]
            self.conn.execute(
                "UPDATE demo_positions SET status='closed', exit=?, close_fee=?, pnl=?, closed_at=?, reason=? WHERE id=?",
                (exit_, fee, pnl, self._ms(), reason, pos_id))
            self._set("cash", self.cash + gross - fee)
            self._ledger("pnl", gross - fee, f"#{pos_id} {REASONS.get(reason, reason)}")
            self.conn.commit()
            name = p["symbol"].split("/")[0]
            msg = (f"Demo {p['side'].upper()} {name} kapandı ({REASONS.get(reason, reason)}): "
                   f"çıkış {px_txt(exit_)} · net {usd(pnl)} USDT")
            return {"ok": True, "message": msg, "pnl": pnl}

    # ------------------------------------------------------------ izleme
    def tick(self) -> List[str]:
        """Acik pozisyonlari 1 dk mumlarla kontrol et: likidasyon > stop > hedef (kotumser)."""
        if not self.enabled:
            return []
        events: List[str] = []
        with self.lock:
            rows = self.open_positions()
        for p in rows:
            try:
                ev = self._check(p)
            except Exception as e:  # noqa: BLE001 - ag hatasi: bir sonraki turda tekrar
                log.info("demo izleme #%s: %s", p["id"], e)
                continue
            if ev:
                events.append(ev)
                if self.notify:
                    try:
                        self.notify(("🎮💥 " if "LİKİDASYON" in ev else "🎮 ") + ev)
                    except Exception as e:  # noqa: BLE001
                        log.warning("demo bildirimi: %s", e)
        return events

    MAX_GAP_MIN = 14 * 1440   # bundan uzun kapali kalinan surenin yalniz son 14 gunu sorulur

    def _check(self, p: sqlite3.Row) -> Optional[str]:
        d = 1 if p["side"] == "long" else -1
        bars: List[tuple] = []  # (en dusuk, en yuksek), zaman sirasiyla
        since = int(p["checked_at"])
        newest = since
        if self.candles_1m is not None:
            # Son kontrolden beri gecen BUTUN dakikalar: bot kapaliyken gorulen stop/hedef/likidasyon da sayilir
            gap = max(0, self._ms() - since) // 60_000
            for c in self.candles_1m(p["symbol"], min(self.MAX_GAP_MIN, max(10, gap + 2))) or []:
                ts = int(c[0])
                # yalnizca pozisyon acildiktan SONRA baslayan ve tamamlanmis/akan mumlar
                if ts < (int(p["opened_at"]) // 60_000 + 1) * 60_000 or ts + 60_000 <= since:
                    continue
                bars.append((float(c[3]), float(c[2])))
                newest = max(newest, ts)
        last = float(self.price(p["symbol"]))
        if last > 0:
            bars.append((last, last))
        with self.lock:
            still = self.conn.execute("SELECT 1 FROM demo_positions WHERE id=? AND status='open'", (p["id"],)).fetchone()
            if not still:
                return None
            for low, high in bars:  # hangisi once olduysa o; ayni mumda ikisi de varsa zarar (kotumser)
                worst, best = (low, high) if d == 1 else (high, low)
                if d * (worst - p["liq"]) <= 0:
                    return self.close(p["id"], reason="liq")["message"]
                if p["sl"] is not None and d * (worst - p["sl"]) <= 0:
                    fill = p["sl"] * (1 - d * self.cfg.slippage_pct / 100)
                    return self.close(p["id"], price=fill, reason="sl")["message"]
                if p["tp"] is not None and d * (best - p["tp"]) >= 0:
                    return self.close(p["id"], price=p["tp"], reason="tp")["message"]
            self.conn.execute("UPDATE demo_positions SET checked_at=? WHERE id=?", (max(newest, since), p["id"]))
            self.conn.commit()
        return None

    # ------------------------------------------------------------ gorunum
    def snapshot(self, prices: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
        with self.lock:
            rows = self.open_positions()
            hist = self.conn.execute(
                "SELECT * FROM demo_positions WHERE status='closed' ORDER BY closed_at DESC LIMIT 50").fetchall()
            deposits = self.conn.execute(
                "SELECT COALESCE(SUM(amount),0) FROM demo_ledger WHERE kind='deposit'").fetchone()[0]
            cash = self.cash
            agg = self.conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(pnl),0), SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END),"
                " SUM(CASE WHEN reason='liq' THEN 1 ELSE 0 END) FROM demo_positions WHERE status='closed'").fetchone()
        prices = dict(prices or {})
        pos = []
        unreal = 0.0
        price_ok = True
        for p in rows:
            px = prices.get(p["symbol"])
            if px is None:
                try:
                    px = float(self.price(p["symbol"]))
                    prices[p["symbol"]] = px
                except Exception:  # noqa: BLE001
                    px = None
            d = 1 if p["side"] == "long" else -1
            if px:
                # anlik kapatilsa: kayma + cikis komisyonu dahil NET (giris komisyonu zaten odendi)
                exit_px = px * (1 - d * self.cfg.slippage_pct / 100)
                gross = max(d * (exit_px - p["entry"]) * p["qty"], -p["margin"])
                u = gross - exit_px * p["qty"] * self.cfg.fee_rate
                unreal += u
                liq_dist = abs(px - p["liq"]) / px * 100
            else:
                price_ok = False
                u, liq_dist = None, None
            pos.append({
                "id": p["id"], "symbol": p["symbol"], "side": p["side"], "margin": p["margin"],
                "leverage": p["leverage"], "notional": p["margin"] * p["leverage"], "qty": p["qty"],
                "entry": p["entry"], "price": px, "sl": p["sl"], "tp": p["tp"], "liq": p["liq"],
                "liq_dist_pct": liq_dist, "pnl": u, "roi_pct": (u / p["margin"] * 100) if u is not None else None,
                "opened_at": p["opened_at"], "open_fee": p["open_fee"],
            })
        used = sum(p["margin"] for p in rows)
        equity = cash + unreal
        n, realized, wins, liqs = agg[0], agg[1], agg[2] or 0, agg[3] or 0
        return {
            "enabled": self.enabled, "cash": cash, "equity": equity, "used_margin": used,
            "free": cash - used, "unrealized": unreal, "deposits": deposits,
            "net_pnl": equity - deposits, "realized": realized, "price_ok": price_ok,
            "positions": pos,
            "stats": {"trades": n, "wins": wins, "win_rate": (wins / n * 100) if n else None, "liquidations": liqs},
            "history": [{"id": h["id"], "symbol": h["symbol"], "side": h["side"], "margin": h["margin"],
                         "leverage": h["leverage"], "entry": h["entry"], "exit": h["exit"], "pnl": h["pnl"],
                         "roi_pct": h["pnl"] / h["margin"] * 100, "reason": h["reason"],
                         "opened_at": h["opened_at"], "closed_at": h["closed_at"]} for h in hist],
            "limits": {"max_open": MAX_OPEN, "max_leverage": MAX_LEVERAGE, "max_deposit": MAX_DEPOSIT,
                       "fee_rate": self.cfg.fee_rate, "slippage_pct": self.cfg.slippage_pct,
                       "mmr": self.cfg.maint_margin_rate},
        }

    def close_conn(self) -> None:
        self.conn.close()

"""SQLite kalicilik katmani (Python standart kutuphanesi; ek bagimlilik yok).

WAL modu: Android'in sureci aniden oldurmesine karsi daha dayanikli.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trades (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    mode            TEXT NOT NULL,
    exchange        TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    side            TEXT NOT NULL,           -- long | short
    status          TEXT NOT NULL,           -- open | closed
    qty             REAL NOT NULL,           -- kontrat adedi (borsa birimi)
    contract_size   REAL NOT NULL,
    entry_price     REAL NOT NULL,
    initial_sl      REAL NOT NULL,
    sl              REAL NOT NULL,
    tp              REAL NOT NULL,
    risk_usdt       REAL NOT NULL,
    notional_usdt   REAL NOT NULL,
    liq_price       REAL,
    opened_at       INTEGER NOT NULL,        -- ms
    opened_bar_ts   INTEGER NOT NULL,        -- sinyal mumunun acilis ms
    sl_order_id     TEXT,
    tp_order_id     TEXT,
    breakeven_done  INTEGER NOT NULL DEFAULT 0,
    closed_at       INTEGER,
    exit_price      REAL,
    pnl_usdt        REAL,
    fees_usdt       REAL,
    exit_reason     TEXT,
    meta            TEXT
);
CREATE INDEX IF NOT EXISTS ix_trades_status ON trades(status);
CREATE TABLE IF NOT EXISTS oi_snapshots (
    symbol  TEXT NOT NULL,
    ts      INTEGER NOT NULL,
    oi_usd  REAL NOT NULL,
    PRIMARY KEY (symbol, ts)
);
CREATE TABLE IF NOT EXISTS signals (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      INTEGER NOT NULL,
    symbol  TEXT NOT NULL,
    side    TEXT,
    action  TEXT NOT NULL,
    detail  TEXT
);
CREATE INDEX IF NOT EXISTS ix_signals_ts ON signals(ts);
CREATE INDEX IF NOT EXISTS ix_signals_event ON signals(id) WHERE action != 'analyzed';
-- S5 / USTA U3: F1b golge defteri (bot/addon_shadow.py); islem basina tek satir, gercek isleme dokunmaz
CREATE TABLE IF NOT EXISTS addon_shadow (
    trade_id INTEGER PRIMARY KEY,
    symbol   TEXT NOT NULL,
    side     TEXT NOT NULL,
    r_dist   REAL NOT NULL,            -- ilk stop mesafesi (R)
    trigger  REAL NOT NULL,            -- giris +/- 2R
    add_ts   INTEGER,                  -- ek bacak mumunun acilis ms
    add_px   REAL,
    qty      REAL,
    stop     REAL NOT NULL,            -- ilk giris fiyati
    status   TEXT NOT NULL,            -- acik | kapali | bosluk | tetiklenmedi
    exit_ts  INTEGER,
    exit_px  REAL,
    why      TEXT,                     -- stop | islem
    pnl      REAL,                     -- $ (komisyon dahil, funding yok)
    funding  TEXT,
    note     TEXT,
    created  INTEGER NOT NULL,
    updated  INTEGER NOT NULL
);
"""


TRADE_COLUMNS = frozenset({
    "mode", "exchange", "symbol", "side", "status", "qty", "contract_size", "entry_price", "initial_sl", "sl", "tp",
    "risk_usdt", "notional_usdt", "liq_price", "opened_at", "opened_bar_ts", "sl_order_id", "tp_order_id",
    "breakeven_done", "closed_at", "exit_price", "pnl_usdt", "fees_usdt", "exit_reason", "meta",
})


@dataclass
class Trade:
    mode: str
    exchange: str
    symbol: str
    side: str
    qty: float
    contract_size: float
    entry_price: float
    initial_sl: float
    sl: float
    tp: float
    risk_usdt: float
    notional_usdt: float
    opened_at: int
    opened_bar_ts: int
    status: str = "open"
    liq_price: Optional[float] = None
    sl_order_id: Optional[str] = None
    tp_order_id: Optional[str] = None
    breakeven_done: int = 0
    closed_at: Optional[int] = None
    exit_price: Optional[float] = None
    pnl_usdt: Optional[float] = None
    fees_usdt: Optional[float] = None
    exit_reason: Optional[str] = None
    meta: Dict[str, Any] = field(default_factory=dict)
    id: Optional[int] = None

    @property
    def base_qty(self) -> float:
        return self.qty * self.contract_size

    @property
    def direction(self) -> int:
        return 1 if self.side == "long" else -1


class Conn(sqlite3.Connection):
    """Botun veritabanina YAZAN her baglanti (motor, golgeler, demo hesap, bulgu karnesi; bkz. `connect`).

    Python her yazmadan once BEGIN acar; yazma "database is locked" / "disk is full" ile duserse islemi ACIK birakir.
    Baglanti o ana saplanir: sonraki BUTUN yazmalar aninda "database is locked" verir, okumalar eski veriyi gosterir
    ve bot yeniden baslayana dek hicbir islemi kaydedemez. Burada hata veren yazma hemen geri alinir; bir sonraki
    yazma temiz baslar."""

    held = False   # Storage.atomic() icinde: geri almaya blok karar verir (yarisi yazilmasin)

    def _or_undo(self, fn, *args):
        try:
            return fn(*args)
        except sqlite3.Error:
            if self.in_transaction and not self.held:
                self.rollback()
            raise

    def execute(self, *args):
        return self._or_undo(super().execute, *args)

    def executemany(self, *args):
        return self._or_undo(super().executemany, *args)

    def commit(self):
        return self._or_undo(super().commit)


def connect(path, **kw) -> Conn:
    conn = sqlite3.connect(str(path), timeout=30, factory=Conn, **kw)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


class Storage:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    @classmethod
    def reader(cls, conn: sqlite3.Connection) -> "Storage":
        """Salt okunur kopya: motorun sorgu yontemleri (open_trades, closed_trades, get) baska bir baglantiyla.
        Panel esitlik bekcisi Telegram'in kod yolunu bununla calistirir; yazma/sema islemi yapmaz."""
        st = cls.__new__(cls)
        st.path, st.conn = None, conn
        return st

    @contextlib.contextmanager
    def atomic(self):
        """Icindeki yazimlar tek kayit: ya hepsi ya hicbiri (surec arada oldurulse ya da hata ciksa da)."""
        self.conn.held = True
        try:
            yield
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise
        finally:
            self.conn.held = False

    def _commit(self) -> None:
        if not self.conn.held:
            self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---------- kv ----------
    def get(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return default if row is None else json.loads(row["value"])

    def set(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )
        self._commit()

    def unset(self, key: str) -> None:
        self.conn.execute("DELETE FROM kv WHERE key=?", (key,))
        self._commit()

    # ---------- trades ----------
    @staticmethod
    def _trade_fields(t: Trade) -> Dict[str, Any]:
        """SQL'e girecek sutun adlari YALNIZCA sabit izin listesinden (TRADE_COLUMNS) gelir;
        degerler her zaman parametre (?) olarak gider. Kod hatasi bile dinamik SQL uretemez."""
        d = asdict(t)
        d.pop("id")
        d["meta"] = json.dumps(d["meta"])
        unknown = set(d) - TRADE_COLUMNS
        if unknown:
            raise ValueError(f"izin listesinde olmayan sütun: {sorted(unknown)}")
        return d

    def insert_trade(self, t: Trade) -> int:
        d = self._trade_fields(t)
        cols = ",".join(d)
        q = ",".join("?" for _ in d)
        sql = "INSERT INTO trades(" + cols + ") VALUES(" + q + ")"  # nosec B608 - sutunlar izin listesinden
        cur = self.conn.execute(sql, tuple(d.values()))
        self._commit()
        t.id = int(cur.lastrowid)
        return t.id

    def update_trade(self, t: Trade) -> None:
        if t.id is None:
            raise ValueError("id'siz trade güncellenemez")
        tid = t.id
        d = self._trade_fields(t)
        sets = ",".join(f"{k}=?" for k in d)
        sql = "UPDATE trades SET " + sets + " WHERE id=?"  # nosec B608 - sutunlar izin listesinden
        self.conn.execute(sql, (*d.values(), tid))
        self._commit()

    @staticmethod
    def _row_to_trade(r: sqlite3.Row) -> Trade:
        d = dict(r)
        d["meta"] = json.loads(d["meta"] or "{}")
        return Trade(**d)

    def open_trades(self) -> List[Trade]:
        rows = self.conn.execute("SELECT * FROM trades WHERE status='open' ORDER BY id").fetchall()
        return [self._row_to_trade(r) for r in rows]

    def open_exchange(self, symbol: str, mode: str) -> Optional[str]:
        """Bu coindeki acik islemin borsasi (yoksa None)."""
        row = self.conn.execute("SELECT exchange FROM trades WHERE status='open' AND symbol=? AND mode=? LIMIT 1",
                                (symbol, mode)).fetchone()
        return None if row is None else row["exchange"]

    def closed_trades(self, since_ms: int = 0, mode: Optional[str] = None) -> List[Trade]:
        q = "SELECT * FROM trades WHERE status='closed' AND closed_at>=?"
        args: list = [since_ms]
        if mode:
            q += " AND mode=?"
            args.append(mode)
        rows = self.conn.execute(q + " ORDER BY closed_at", args).fetchall()
        return [self._row_to_trade(r) for r in rows]

    # ---------- OI ----------
    def add_oi(self, symbol: str, ts: int, oi_usd: float) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO oi_snapshots(symbol,ts,oi_usd) VALUES(?,?,?)", (symbol, ts, oi_usd)
        )
        cutoff = ts - 14 * 24 * 3600 * 1000
        self.conn.execute("DELETE FROM oi_snapshots WHERE ts<?", (cutoff,))
        self._commit()

    def prev_oi(self, symbol: str, before_ts: int, after_ts: int) -> Optional[float]:
        """[after_ts, before_ts) araligindaki son olcum; daha eskisi kiyas degildir (None)."""
        row = self.conn.execute(
            "SELECT oi_usd FROM oi_snapshots WHERE symbol=? AND ts<? AND ts>=? ORDER BY ts DESC LIMIT 1",
            (symbol, before_ts, after_ts),
        ).fetchone()
        return None if row is None else float(row["oi_usd"])

    # ---------- signals ----------
    def log_signal(self, symbol: str, side: Optional[str], action: str, detail: Any = None) -> None:
        self.conn.execute(
            "INSERT INTO signals(ts,symbol,side,action,detail) VALUES(?,?,?,?,?)",
            (int(time.time() * 1000), symbol, side, action, json.dumps(detail, default=str)),
        )
        self._commit()

    ANALYZED_KEEP_DAYS = 90

    def prune_signals(self, now_ms: int) -> int:
        """Sinyalsiz tarama satirlarini (coin x tur, gunde binlerce) 90 gun sonra siler. Sinyaller ve diger tum
        olaylar (acilan, elenen, sifirlama, panel komutlari) kalicidir. Donus: silinen satir."""
        cur = self.conn.execute("DELETE FROM signals WHERE ts<? AND action='analyzed' AND side IS NULL",
                                (now_ms - self.ANALYZED_KEEP_DAYS * 86_400_000,))
        self._commit()
        return cur.rowcount

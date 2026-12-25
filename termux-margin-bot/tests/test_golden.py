"""Altin kayit (docs/YONETICI_PROMPT.md Faz 4): ayni girdi -> ayni emir, DB kaydi ve mesaj.

tests/golden/engine.json, motor modullere ayrilmadan ONCEKI kodla (ef4c911) uretildi. Test dusuyorsa motorun davranisi
degismis demektir: once nedenini bul. Bilerek yapilan degisiklikte `python -m tests.test_golden --yaz` ile yeniden
uretilir ve fark commit mesajinda aciklanir. Saat sahte, ag yok; kayan noktalar 8 anlamli basamaga yuvarlanir."""
import contextlib
import itertools
import json
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import ccxt

from bot import shadow, venues
from bot.engine import Engine
from bot.execution import PaperBroker
from bot.storage import Storage
from tests.helpers import TF, FakeMD, FakeTelegram, make_candles, make_snapshot, make_st_candles, settings
from tests.test_execution import broker

FILE = Path(__file__).resolve().parent / "golden" / "engine.json"
T0 = 1_760_000_000_000 // TF * TF          # sabit bir 2s mum siniri
MIN = 60_000
COMMANDS = ["yardim", "durum", "pozisyon", "ayarlar", "rapor", "sapma", "karne", "neden", "dominans", "kasa", "analiz",
            "tara", "top30", "meme", "yok_boyle_komut"]

REAL_TIME = time.time


class Clock:
    def __init__(self, ms):
        self.ms = ms

    def time(self):
        return self.ms / 1000

    def sleep(self, s=0):
        self.ms += int(s * 1000)

    def clocked(self, cls):
        """Varsayilan degeri `now=time.time` olan kurucular saati yuklenirken alir; onlara da sahte saat verilir."""
        return tuple(self.time if d is REAL_TIME else d for d in cls.__init__.__defaults__)

    @contextlib.contextmanager
    def on(self):
        ids = itertools.count(1)
        with mock.patch("time.time", self.time), mock.patch("time.sleep", self.sleep), \
                mock.patch("time.monotonic", self.time), \
                mock.patch("secrets.token_hex", lambda n=4: f"{next(ids):0{2 * n}x}"), \
                mock.patch.object(shadow.ShadowBook.__init__, "__defaults__", self.clocked(shadow.ShadowBook)), \
                mock.patch.object(venues.Venues.__init__, "__defaults__", self.clocked(venues.Venues)), \
                mock.patch("bot.execution.log"):
            yield self


def norm(x):
    if isinstance(x, float):
        return float(f"{x:.8g}")
    if isinstance(x, dict):
        return {str(k): norm(v) for k, v in sorted(x.items(), key=lambda kv: str(kv[0]))}
    if isinstance(x, (list, tuple)):
        return [norm(v) for v in x]
    if isinstance(x, str) and x[:1] in "[{":
        try:
            return norm(json.loads(x))
        except ValueError:
            return x
    return x if x is None or isinstance(x, (int, str, bool)) else str(x)


def dump(path):
    """Butun tablolar (golge defterler dahil), eklenme sirasiyla."""
    c = sqlite3.connect(path)
    try:
        names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY 1")]
        out = {}
        for n in names:
            cur = c.execute(f"SELECT * FROM {n} ORDER BY rowid")
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur]
            if rows:
                out[n] = rows
        return out
    finally:
        c.close()


class Rig:
    """Gercek Engine + Storage + broker; sahte borsa verisi, Telegram ve saat."""

    def __init__(self, clock, syms, candles, live=None, **kw):
        self.k, self.syms, self.c = clock, syms, candles
        self.cfg = settings(symbols=list(syms), dashboard_enabled=False, scanner_enabled=False, watchdog_min=0, **kw)
        px = {s: candles[s][-1][4] for s in syms}
        self.md = FakeMD(candles, {s: make_snapshot(px[s], funding=0.0) for s in syms}, px)
        self.md._candles = {("binance", s, "2h"): candles[s] for s in syms}     # golge defterler ve dominans onbellekten okur
        self.tg = FakeTelegram()
        self.wick = {}
        self.path = self.cfg.data_dir / "g.sqlite3"
        self.st = Storage(self.path)
        self.ex = None
        if live:
            _, b = broker(live, price_step=1e-6)
            b.storage.close()
            self.cfg.mode, self.cfg.exec_exchange = "live", live
            b.cfg, b.storage, self.ex = self.cfg, self.st, b.ex
            self.ex.fetch_balance = lambda: {"free": {"USDT": 3000.0}, "total": {"USDT": 3000.0}}
            self.sync_live()
        else:
            b = PaperBroker(self.cfg, self.md, self.st)
        self.eng = Engine(self.cfg, tg=self.tg, md=self.md, storage=self.st, broker=b)
        self.eng.last_monitor = clock.time()

    def sync_live(self):
        self.ex.price = p = self.md.prices[self.syms[0]]
        self.ex.liq = p * 0.8
        for q in self.ex.positions.values():
            q["markPrice"] = p

    def bar(self, mult, step=0):
        """Bir mum ilerlet: 1 dk mumlari + kapanan 2s mum; saat bir sonraki turun 95. saniyesine gelir."""
        start = self.k.ms // TF * TF
        for j, s in enumerate(self.syms):
            o, p = self.c[s][-1][4], self.c[s][-1][4] * mult(j, step)
            mins = self.md.minute_candles.setdefault(s, [])
            for m in range(0, 120, 5):
                a, b = o + (p - o) * m / 120, o + (p - o) * (m + 5) / 120
                w = self.wick.get((step, s), (1, 1)) if m == 60 else (1, 1)          # tek dakikalik fitil (stop / hedef)
                mins.append([start + m * MIN, a, max(a, b) * 1.001 * w[0], min(a, b) * 0.999 * w[1], b, 1.0])
            self.c[s].append([start, o, max(o, p) * 1.002, min(o, p) * 0.998, p, 1e6])
            self.md.prices[s] = p
            self.md.snaps[s] = make_snapshot(p, funding=0.0)
        self.k.ms = start + TF + 95_000
        if self.ex:
            self.sync_live()
        self.eng.monitor()                              # gercekte tur basindan once 30 sn'de bir izlenir
        self.eng._shadow_call("check_stops")
        self.eng.last_monitor = self.k.time()

    def cmd(self, text):
        self.eng.on_update({"message": {"chat": {"id": self.cfg.telegram_chat_id}, "text": text}})

    def press(self, data):
        self.eng.on_update({"callback_query": {"id": "cb", "data": data, "message": {
            "chat": {"id": self.cfg.telegram_chat_id}, "message_id": 7}}})

    def panel(self, action, **args):
        import threading
        item = {"action": action, "args": args, "event": threading.Event(), "result": None}
        self.eng.commands.put(item)
        self.eng.process_commands()
        self.tg.sent.append({"panel": item["result"]})

    def result(self):
        with contextlib.suppress(Exception):
            self.st.close()
        out = {"db": dump(self.path), "sent": self.tg.sent, "edits": self.tg.edits, "answers": self.tg.answers}
        if self.ex:
            out["orders"] = [c for c in self.ex.calls if c[0] != "fetch_open_orders"]
        return norm(out)


def st_series(syms):
    out = {}
    for k, s in enumerate(syms):
        rows = make_st_candles(+1 if k % 2 == 0 else -1, n=330 + 7 * k)
        shift = T0 - TF - rows[-1][0]
        out[s] = [[r[0] + shift] + r[1:5] + [1e6] for r in rows]
    return out


def wave(j, i):
    """Her coine ayri, tekrarlanabilir yol: once lehte, sonra sert donus, sonra yeniden."""
    d = 1 if j % 2 == 0 else -1
    phase = (i + 3 * j) % 14
    return 1 + d * (0.011 if phase < 6 else -0.027 if phase < 9 else 0.019)


def sc_paper(clock, btc=False, **kw):
    syms = [f"{c}/USDT" for c in ((["BTC"] + list("BCDEFGHIJKLMNOPQRSTUVWX")) if btc else "ABCDEF")]
    h = Rig(clock, syms, st_series(syms), strategy="supertrend", auto_trade=True, max_open_positions=4,
            paper_start_equity=3000.0, max_sl_pct=30.0, max_daily_loss_usdt=200.0, max_consecutive_losses=50, **kw)
    h.wick = {(1, "C/USDT"): (1, 0.9), (5, "A/USDT"): (1, 0.9), (2, "B/USDT"): (1.1, 1), (4, "D/USDT"): (1, 0.93),
              (17, "E/USDT"): (1.08, 0.9)}
    h.eng.run_cycle()
    h.eng.monitor()
    for c in COMMANDS:
        h.cmd("/" + c)
    for i in range(24):
        h.bar(wave, i)
        h.eng.run_cycle()
        h.eng.monitor()
        h.eng._shadow_call("check_stops")
        h.eng.publish_pending()
        if i == 3:
            h.cmd("/kapat")
            nonce = next(iter(h.eng.pending_close), None)
            ids = sorted(h.eng.pending_close[nonce]["ids"]) if nonce else []
            for d in ([f"close:{nonce}:{ids[0]}", f"close:{nonce}:{ids[0]}"] if ids else []) + ["close:yok:1"]:
                h.press(d)
        if i == 6:
            h.panel("pause")
            h.panel("close", trade_id=next((t.id for t in h.st.open_trades()), 0))
        if i == 8:
            h.panel("resume")
        if i == 15:
            h.panel("emergency", close_all=True)
        if i == 16:
            h.cmd("/devam")
            h.cmd("/oto ac")
    for c in ("pozisyon", "rapor", "durum", "neden"):
        h.cmd("/" + c)
    h.eng.heartbeat()
    return h.result()


def sc_confirm(clock):
    """Onayli akis + basabas + zaman stopu + sure dolmasi (eski pullback stratejisi)."""
    c = make_candles(+1, n=320, start_ts=T0 - 321 * TF)
    h = Rig(clock, ["X/USDT"], {"X/USDT": c}, max_hold_candles=4)
    h.eng.run_cycle()
    h.eng.publish_pending()
    h.press("open:yok")
    h.press("open:" + next(iter(h.eng.pending)))
    t = h.st.open_trades()[0]
    r = t.entry_price - t.initial_sl
    h.md.minute_candles["X/USDT"] = [[clock.ms + MIN, 1, t.entry_price + 1.2 * r, t.entry_price, t.entry_price + 1.1 * r, 1]]
    clock.ms += 2 * MIN
    h.eng.monitor()
    for i in range(5):
        h.bar(lambda j, i: 1.0005, i)
        h.eng.monitor()
        h.eng.run_cycle()
        for pid in list(h.eng.pending)[:1]:
            h.press("skip:" + pid)
    h.eng.pending["zz"] = {"an": h.eng.analyze_symbol("X/USDT")[0], "created": 0.0, "msg_id": None}
    if h.eng.pending["zz"]["an"].signal is None:
        h.eng.pending.clear()
    h.eng.expire_pending()
    return h.result()


def sc_live(clock, name):
    syms = ["X/USDT"]
    h = Rig(clock, syms, st_series(syms), live=name, strategy="supertrend", auto_trade=True, max_sl_pct=30.0,
            max_daily_loss_usdt=200.0, max_consecutive_losses=50)
    h.eng.reconcile()
    h.eng.run_cycle()
    h.eng.monitor()
    for i in range(14):
        h.bar(lambda j, i: 1.011 if i < 5 else 0.97 if i < 8 else 1.02, i)
        h.eng.run_cycle()
        h.eng.monitor()
        if i == 2:                                           # stop borsada kaybolur: bekci yeniden kurar
            t = h.st.open_trades()[0]
            h.ex.open_orders.pop(t.sl_order_id, None)
            h.k.ms += 61_000
            h.eng.monitor()
        if i == 3:                                           # borsada bilinmeyen pozisyon
            h.ex.positions["Q/USDT:USDT"] = {"symbol": "Q/USDT:USDT", "contracts": 1, "side": "long", "markPrice": 1.0}
            h.eng.reconcile()
            h.ex.positions.pop("Q/USDT:USDT")
            h.eng.reconcile()
    with mock.patch.object(h.ex, "fetch_positions", side_effect=ccxt.NetworkError("ag")), mock.patch("bot.engine.log"):
        h.eng.reconcile()
    h.panel("close_all")
    return h.result()


def sc_run(clock):
    """Ana dongu: acilis, tur, izleme, Telegram ve kapanis sirasi."""
    syms = ["A/USDT", "B/USDT"]
    h = Rig(clock, syms, st_series(syms), strategy="supertrend", auto_trade=True, max_open_positions=2,
            paper_start_equity=3000.0, max_sl_pct=30.0, max_daily_loss_usdt=200.0, max_consecutive_losses=50)
    h.eng.dom_http = lambda url: (_ for _ in ()).throw(RuntimeError("ag yok"))
    n = itertools.count()

    def updates(timeout=5):
        i = next(n)
        if timeout == 0:
            return []
        clock.ms += 20_000
        if i == 6:
            h.bar(wave, 0)
        if i == 9:
            return [{"message": {"chat": {"id": h.cfg.telegram_chat_id}, "text": "/pozisyon"}}]
        if i == 14:
            h.bar(wave, 7)
        if i >= 22:
            h.eng.stop()
        return []
    h.tg.get_updates = updates
    h.eng.weekly_tick = h.eng.backup_tick = lambda: None     # takvime / telefondaki yedek anahtarina bagli
    with mock.patch("signal.signal"):
        h.eng.run()
    return h.result()


SCENARIOS = {
    "paper_supertrend": lambda k: sc_paper(k, risk_mode="risk", risk_per_trade_usdt=21.0, margin_usdt=300.0),
    "paper_hizli": lambda k: sc_paper(k, risk_mode="risk", risk_per_trade_usdt=21.0, margin_usdt=300.0,
                                            fast_entry=True, fast_entry_n=5),
    "paper_dominans": lambda k: sc_paper(k, True, risk_mode="risk", risk_per_trade_usdt=21.0, margin_usdt=300.0,
                                         fast_entry=True, fast_entry_n=5, dom_filter="matris"),
    "paper_sabit": lambda k: sc_paper(k, risk_mode="fixed", fixed_margin_usdt=300.0, tp_roi_pct=10.0, sl_roi_pct=7.0,
                                      sl_loss_usdt=21.0),
    "onayli": sc_confirm,
    "canli_binance": lambda k: sc_live(k, "binance"),
    "canli_bybit": lambda k: sc_live(k, "bybit"),
    "canli_okx": lambda k: sc_live(k, "okx"),
    "ana_dongu": sc_run,
}


def play(name):
    k = Clock(T0 + 95_000)
    with k.on():
        return json.loads(json.dumps(SCENARIOS[name](k), ensure_ascii=False))


def first_diff(a, b, at=""):
    if type(a) is not type(b) or not isinstance(a, (dict, list)):
        return None if a == b else f"{at}: kayit {str(a)[:200]!r} != simdi {str(b)[:200]!r}"
    keys = sorted(set(a) | set(b)) if isinstance(a, dict) else range(max(len(a), len(b)))
    for x in keys:
        try:
            d = first_diff(a[x], b[x], f"{at}/{x}")
        except (KeyError, IndexError):
            d = f"{at}/{x}: yalniz bir tarafta"
        if d:
            return d
    return None


class TestGolden(unittest.TestCase):
    maxDiff = 2000

    def test_same_input_same_orders_and_records(self):
        gold = json.loads(FILE.read_text(encoding="utf-8"))
        self.assertEqual(set(gold), set(SCENARIOS))
        for name in SCENARIOS:
            with self.subTest(name=name):
                self.assertIsNone(first_diff(gold[name], play(name)))

    def test_record_is_not_empty(self):
        """Kayit gercekten is yapan yollari kapsar; bos senaryo sessizce gecmez."""
        gold = json.loads(FILE.read_text(encoding="utf-8"))
        why = {t["exit_reason"] for g in gold.values() for t in g["db"].get("trades", [])}
        self.assertTrue({"ST-DONUS", "MANUEL", "IZ-STOP", "SL", "TP"} <= why, why)
        acts = {s["action"] for g in gold.values() for s in g["db"].get("signals", [])}
        self.assertTrue({"analyzed", "opened", "skipped_max_positions", "panel:emergency"} <= acts, acts)
        kinds = {c[0] for c in gold["canli_binance"]["orders"]}
        self.assertTrue({"create_order", "cancel_order"} <= kinds)


if __name__ == "__main__":
    if "--yaz" in sys.argv:
        FILE.write_text(json.dumps({n: play(n) for n in SCENARIOS}, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
                        + "\n", encoding="utf-8")
        print("yazildi:", FILE, FILE.stat().st_size)
    else:
        unittest.main()

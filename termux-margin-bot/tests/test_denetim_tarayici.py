"""Denetim D6 (docs/DENETIM_PROMPT.md): tarayici, bulgu karnesi, E044 golgesi ve Termux ciktilarindaki sayilar."""
import contextlib
import io
import sqlite3
import time
import unittest
from unittest import mock

from bot import tol_shadow as T
from bot.__main__ import cmd_paper_reset, cmd_whales
from bot.config import ConfigError
from bot.storage import Storage, Trade
from scanner import scorecard
from scanner.detectors import BEAR, BULL, NEUTRAL, Params, detect_all, oi_hit
from scanner.service import Scanner
from tests.helpers import settings
from tests.test_scanner import H1, FakeMD, FakeScanEx, scanner
from tests.test_tol_shadow import T0, TF, Harness, rows

P = Params()


class TestScan(unittest.TestCase):
    def test_one_coin_cannot_stop_the_scan(self):
        """Eskiden bir coinde beklenmeyen veri (hacim alani bos) butun taramayi dusuruyor, o coin durdukca tarama bos kaliyordu."""
        sc, ex, cfg = scanner(scan_min_volume_usd=1e7)
        ex.series["BTC/USDT"][-2][5] = None
        snap = sc.scan_once()
        self.assertIsNone(snap["error"])
        self.assertEqual(snap["failed"], 2)                         # BTC (bozuk) + BAD (ag hatasi)
        self.assertEqual([r["symbol"] for r in snap["results"]], ["ETH/USDT"])

    def test_brand_new_listing_with_extreme_funding(self):
        """Kapanmis mumu olmayan yeni coin + uc funding: IndexError butun taramayi dusururdu."""
        sc, ex, cfg = scanner(scan_min_volume_usd=1e7)
        ex.series["BTC/USDT"] = ex.series["BTC/USDT"][-1:]           # yalniz suren mum
        snap = sc.scan_once()
        self.assertIsNone(snap["error"])
        self.assertEqual((snap["failed"], [r["symbol"] for r in snap["results"]]), (1, ["ETH/USDT"]))

    def test_candle_requested_before_its_close_is_not_final(self):
        """Mum kapanmadan 1 sn once istenen veri, islenirken kapanis gecmis olsa da son mumu kesin saymaz."""
        sc, ex, cfg = scanner(scan_min_volume_usd=1e7)
        close = ex.start + 162 * H1                                  # suren mumun kapanisi
        seen = []
        with mock.patch("scanner.service.detect_all", lambda c, p: seen.append(c[-1][0]) or []), \
                mock.patch.object(ex, "milliseconds", lambda: close - 1000), mock.patch("time.time", lambda: close / 1000 + 5):
            sc.scan_once()
        self.assertEqual(set(seen), {close - 2 * H1})                # suren mum disarida

    def test_flat_price_then_move(self):
        """Fiyat hic oynamamis (bant genisligi 0) coinde sifira bolme."""
        c = [[i * H1, 1.0, 1.0, 1.0, 1.0, 1000.0] for i in range(160)]
        self.assertEqual(detect_all(c, P), [])
        c.append([160 * H1, 1.0, 1.02, 1.0, 1.02, 1000.0])
        self.assertNotIn("sıkışmadan çıkış", str([h.evidence for h in detect_all(c, P)]))

    def test_open_interest_without_price_direction(self):
        """Fiyat degisimi yok ya da bilinmiyorken 'fiyat ters yonde' yazip dususe sayiyordu."""
        for ch in (None, 0, 0.0):
            h = oi_hit(35.0, ch, P)
            self.assertEqual((h.direction, h.evidence["yorum"]), (NEUTRAL, "yeni pozisyon, fiyat yatay ya da bilinmiyor"))
        got = [(oi_hit(*x, P).direction, oi_hit(*x, P).evidence["yorum"]) for x in ((35.0, 4.0), (35.0, -4.0), (-35.0, 4.0), (-35.0, None))]
        self.assertEqual(got, [(BULL, "yeni pozisyon + fiyat aynı yönde"), (BEAR, "yeni pozisyon, fiyat ters yönde"),
                               (NEUTRAL, "pozisyon kapanışı"), (NEUTRAL, "pozisyon kapanışı")])

    def test_tara_shows_whole_seconds(self):
        from tests.test_engine import Harness as E
        h = E()
        h.eng.scanner = mock.Mock(running_scan=False, latest={
            "ok": True, "ts": 1, "duration_s": 12.7, "timeframe": "2h", "scanned": 1, "liquid_pairs": 1, "total_pairs": 1,
            "results": [{"symbol": "BTC/USDT", "bias": BULL, "score": 3.0, "hits": [{"label": "Kırılım"}]}]})
        h.eng.cmd_tara([])
        self.assertTrue(h.tg.sent[-1]["text"].endswith("· 13 sn"), h.tg.sent[-1]["text"])


class TestScorecard(unittest.TestCase):
    def conn(self):
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        scorecard.ensure(c)
        return c

    def test_return_starts_at_the_scan_not_at_the_candle_close(self):
        """Mum 100'de kapandi, tarama fiyat 110 iken gordu: +%10 bulgunun basarisi degil (kaydedilen BTC fiyati da tarama ani)."""
        c = self.conn()
        r = {"symbol": "X/USDT", "bias": BULL, "score": 5.0, "price": 100.0, "hits": []}
        scorecard.record(c, [r, {**r, "symbol": "Y/USDT"}], 0, "2h", {"X/USDT": 110.0, "BTC/USDT": 50.0})
        self.assertEqual(c.execute("SELECT price FROM scan_findings ORDER BY id").fetchall(), [(110.0,), (100.0,)])
        scorecard.evaluate(c, {"X/USDT": 110.0, "Y/USDT": 100.0, "BTC/USDT": 50.0}, 4 * H1)
        rep = scorecard.report(c, 0.2)["horizons"]["4s"]["groups"]["Tümü (🟢+🔴)"]
        self.assertEqual((rep["n"], rep["avg_pct"]), (2, 0.0))

    def test_failed_write_does_not_lock_the_bot_database(self):
        cfg = settings()
        db = cfg.data_dir / "bot.sqlite3"
        st = Storage(db)
        self.addCleanup(st.close)
        sc = Scanner(cfg, md_factory=lambda: FakeMD(FakeScanEx()), db_path=db)
        ok = {"symbol": "X/USDT", "bias": BULL, "score": 5.0, "price": 100.0, "hits": []}
        with self.assertLogs("bot.scanner", "WARNING"):
            sc._scorecard([ok, {**ok, "symbol": "Y/USDT", "score": "bozuk"}], {}, int(time.time() * 1000))
        self.addCleanup(sc._conn.close)
        st.conn.execute("PRAGMA busy_timeout=100")
        st.set("x", 1)                                              # eskiden 'database is locked'
        self.assertEqual(sc._conn.execute("SELECT COUNT(*) FROM scan_findings").fetchone()[0], 0)


class TestTolShadow(Harness):
    def test_one_coin_cannot_stop_the_book(self):
        """Bir coinin hatasi o turdaki BUTUN golge kayitlarini siliyordu; surekli hatada defter hic dolmazdi (E044)."""
        eng, md, st, br = self.engine()
        st.set(T.START_KEY, T0 + 500 * TF)
        tf, live = eng.cfg.timeframe, [[T0 + 1000 * TF, 1, 1, 1, 1, 1]]
        bad = rows(seed=2)
        bad[700] = [bad[700][0], None, None, None, None, None]
        md._candles = {(eng.venue(s), s, tf): r + live for s, r in (("A/USDT", rows(seed=3)), ("X/USDT", bad), ("Z/USDT", rows()))}
        book = eng.tol_shadow
        with self.assertLogs("bot.tol_shadow", "WARNING") as lg:
            self.assertGreater(book.tick(["A/USDT", "X/USDT", "Z/USDT"]), 0)
        self.assertIn("X/USDT", lg.output[0])
        got = {r[0] for r in st.conn.execute("SELECT DISTINCT symbol FROM tol_shadow")}
        self.assertEqual(got, {"A/USDT", "Z/USDT"})
        self.assertNotIn("X/USDT", book.done)                       # sonraki turda yeniden denenir

    def test_illiquid_now_is_skipped(self):
        """On kayitli yuk siniri: son mumda 30 g hacmi 10M$'in altindaki coin iki sistemde de calistirilmaz."""
        eng, md, st, br = self.engine()
        st.set(T.START_KEY, T0 + 500 * TF)
        R = rows()
        for r in R[-360:]:
            r[5] /= 1000
        self.assertTrue(T.trades_for(eng.tol_shadow.base, R, "X/USDT", T0 + 500 * TF))
        md._candles = {(eng.venue("X/USDT"), "X/USDT", eng.cfg.timeframe): R + [[T0 + 1000 * TF, 1, 1, 1, 1, 1]]}
        self.assertEqual(eng.tol_shadow.tick(["X/USDT"]), 0)

    def test_both_systems_or_none(self):
        """Esneme hesabi duserse ayni coinin taban islemleri de o tur yazilmaz: fark olcusu tek tarafli kaymaz."""
        eng, md, st, br = self.engine()
        st.set(T.START_KEY, T0 + 500 * TF)
        md._candles = {(eng.venue("X/USDT"), "X/USDT", eng.cfg.timeframe): rows() + [[T0 + 1000 * TF, 1, 1, 1, 1, 1]]}
        real = T.trades_for

        def half(cfg, *a):
            if cfg.st_tol_atr:
                raise ValueError("x")
            return real(cfg, *a)
        with mock.patch.object(T, "trades_for", half), self.assertLogs("bot.tol_shadow", "WARNING"):
            self.assertEqual(eng.tol_shadow.tick(["X/USDT"]), 0)
        self.assertGreater(eng.tol_shadow.tick(["X/USDT"]), 0)
        self.assertEqual({r[0] for r in st.conn.execute("SELECT DISTINCT variant FROM tol_shadow")}, {"taban", "esneme"})


class TestTermuxNumbers(unittest.TestCase):
    """Termux ciktisindaki sayilar da Turkce (kullanici karari); yazilacak komutlar oldugu gibi."""

    def out(self, f, *a, **k):
        b = io.StringIO()
        with contextlib.redirect_stdout(b):
            f(*a, **k)
        return b.getvalue()

    def test_setting_error(self):
        with self.assertRaises(ConfigError) as e:
            settings(max_sl_pct=15.5).validate()
        self.assertIn("MAX_SL_PCT (%15,5) likidasyon mesafesine (~%19,5) çok yakın; %13,6 altında olmalı", str(e.exception))

    def test_whales(self):
        w = {"scanned": 9, "path": "x", "wallets": [{"address": "0x" + "a" * 40, "account_value": 5_040_000.0, "month_pnl": -1_960_000.0}]}
        with mock.patch("dashboard.hyperliquid.select_whales", return_value=w):
            t = self.out(cmd_whales, [], cfg=settings())
        self.assertIn("hesap 5,0 milyon $  30 gün K/Z -2,0 milyon $", t)

    def test_reset_with_open_trades(self):
        cfg = settings()
        st = Storage(cfg.data_dir / "bot.sqlite3")
        st.insert_trade(Trade("paper", "binance", "X/USDT", "long", 1.0, 1.0, 1.0, 0.9, 0.9, 0.0, 1.0, 1234.0, 1, 1))
        st.close()
        t = self.out(cmd_paper_reset, ["10000", "--acik-kalsin"], cfg=cfg)
        self.assertIn("(marjin 246,80 USDT yeni bakiyeden", t)
        self.assertIn("ayar PAPER_START_EQUITY=10000", t)


if __name__ == "__main__":
    unittest.main()

"""Denetim: canli giristen once marjin turu ve kaldirac (sahte borsa ve ccxt'nin gercek istek bicimi; ag yok)."""

import time
import unittest
from unittest import mock

import ccxt

from bot.execution import ExecutionError
from tests.test_ccxt_wire import SYM, broker_with, patched
from tests.test_execution import broker, plan

REFUSED = {"binance": 'binance {"code":-4168,"msg":"Unable to adjust to isolated-margin mode under the Multi-Assets mode."}',
           "bybit": 'bybit {"retCode":3400045,"retMsg":"Set margin mode failed"}'}


def orders(b):
    return [c for c in b.ex.calls if c[0] == "create_order"]


@mock.patch("bot.execution.time.sleep", lambda *_: None)
class TestIsolated(unittest.TestCase):
    def refusing(self, name, mode):
        """Izole ayarini reddeden borsa; mode: okununca bildirilen tur (istisna sinifi: okunamiyor)."""
        cfg, b = broker(name)

        def refuse(*_a, **_k):
            raise ccxt.ExchangeError(REFUSED[name])

        def read(_sym, params={}):
            if isinstance(mode, Exception):
                raise mode
            return {"marginMode": mode}
        b.ex.set_margin_mode, b.ex.fetch_margin_mode = refuse, read
        return cfg, b

    def test_no_order_is_sent_when_the_coin_stays_in_cross_margin(self):
        """Bybit pozisyonun marjin turunu bildirmez (ccxt None verir): eskiden capraz marjinle acilip fark edilmiyordu."""
        for name in ("binance", "bybit"):
            for mode in ("cross", None, ccxt.NetworkError("ag yok")):
                with self.subTest(name=name, mode=mode):
                    cfg, b = self.refusing(name, mode)
                    p = plan(cfg, b)
                    with self.assertLogs("bot.execution", "WARNING"), \
                            self.assertRaisesRegex(ExecutionError, "İzole marjin ayarlanamadı"):
                        b.open_position("X/USDT", "long", p, 1.5, 3.0)
                    self.assertEqual(orders(b), [])
                    self.assertEqual(b.entries(), {})            # belirsiz giris de birakmaz

    def test_already_isolated_coin_is_traded(self):
        cfg, b = self.refusing("bybit", "isolated")
        with self.assertLogs("bot.execution", "WARNING"):
            res = b.open_position("X/USDT", "long", plan(cfg, b), 1.5, 3.0)
        self.assertIsNotNone(res["sl_order_id"])

    def test_owner_may_switch_the_rule_off(self):
        cfg, b = self.refusing("binance", "cross")
        b.cfg.require_isolated = False
        with self.assertLogs("bot.execution", "WARNING"):
            b.prepare("X/USDT")

    def test_real_replies_are_read(self):
        """Yanitlar borsalarin belge ornekleri biciminde; istek adresi ccxt'nin kendisinden."""
        for name, path, reply in (
                ("binance", "/fapi/v1/symbolConfig", lambda iso: [{
                    "symbol": "ETHUSDT", "marginType": "ISOLATED" if iso else "CROSSED", "isAutoAddMargin": "false",
                    "leverage": 5, "maxNotionalValue": "1000000"}]),
                ("bybit", "/v5/account/info", lambda iso: {"retCode": 0, "retMsg": "OK", "result": {
                    "marginMode": "ISOLATED_MARGIN" if iso else "REGULAR_MARGIN", "updatedTime": "1723481446000",
                    "unifiedMarginStatus": 5}})):
            for iso in (True, False):
                with self.subTest(name=name, iso=iso):
                    ex, _log = patched(name)
                    real, seen = ex.fetch, []

                    def fetch(url, *a, **k):
                        if url.partition("?")[0].endswith(path):
                            seen.append(url)
                            return reply(iso)
                        return real(url, *a, **k)
                    ex.fetch = fetch
                    b = broker_with(ex, name)
                    err = ccxt.ExchangeError(REFUSED[name])
                    if iso:
                        b._check_isolated(SYM, err)
                    else:
                        with self.assertRaises(ExecutionError):
                            b._check_isolated(SYM, err)
                    self.assertEqual(len(seen), 1)


class TestSettingsAreRefreshed(unittest.TestCase):
    def test_leverage_is_set_again_for_a_later_entry(self):
        """Bot haftalarca acik kalir: kullanici kaldiraci borsa uygulamasindan degistirirse sonraki giris yine botun ayariyla."""
        _cfg, b = broker("binance")
        t0 = time.time()
        for at, want in ((0, 1), (300, 1), (601, 2), (650, 2), (-3600, 3)):       # son: telefon saati geri alindi
            with mock.patch("time.time", return_value=t0 + at):
                b.prepare("X/USDT")
            self.assertEqual(len([c for c in b.ex.calls if c[0] == "set_leverage"]), want, at)
            self.assertEqual(len([c for c in b.ex.calls if c[0] == "set_margin_mode"]), want, at)

    def test_failed_leverage_is_not_remembered(self):
        _cfg, b = broker("binance")
        real, b.ex.set_leverage = b.ex.set_leverage, mock.Mock(side_effect=ccxt.NetworkError("ag yok"))
        with self.assertRaisesRegex(ExecutionError, "Kaldıraç"):
            b.prepare("X/USDT")
        b.ex.set_leverage = real
        b.prepare("X/USDT")
        self.assertIn("set_leverage", [c[0] for c in b.ex.calls])


if __name__ == "__main__":
    unittest.main()

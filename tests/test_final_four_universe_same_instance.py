"""
Final integration validation of IntradayScannerPage using ONE page instance across:
1. NSE + All (218)
2. NSE + Nifty 50 (50)
3. NSE + Nifty Bank (14)
4. BSE + All (30)
5. Error recovery (BSE + Nifty 50 -> BSE + All)
6. Rapid double-click protection

Uses real IntradayScannerPage, IntradayScanWorkerObject, QThread,
IntradayScannerService, and ScannerEngine with mocked external market-data/broker boundaries.
"""

import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication
from application.intraday_scanner_service import IntradayScannerService
from ui.pages.intraday_scanner_page import IntradayScannerPage


def _make_candles(count: int = 80, start_price: float = 100.0):
    base_ts = datetime(2026, 11, 26, 9, 15)
    return [
        SimpleNamespace(
            timestamp=base_ts + timedelta(minutes=5 * i),
            open=start_price + i * 0.1,
            high=start_price + i * 0.1 + 0.3,
            low=start_price + i * 0.1 - 0.3,
            close=start_price + i * 0.1,
            volume=10000 + i * 50,
        )
        for i in range(count)
    ]


def _wait_for_cleanup(page: IntradayScannerPage, timeout_s: float = 15.0):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        QCoreApplication.processEvents()
        if getattr(page, "scan_thread", None) is None and getattr(page, "scan_worker", None) is None:
            break
        time.sleep(0.01)
    for _ in range(15):
        QCoreApplication.processEvents()
        time.sleep(0.005)


class TestFinalFourUniverseSameInstance(unittest.TestCase):
    """End-to-end same-instance integration validation across all 4 universes."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.temp_cache_dir = tempfile.TemporaryDirectory(prefix="rahuul_final_val_")
        os.environ["RAHUUL_YAHOO_CACHE_DIR"] = cls.temp_cache_dir.name

    @classmethod
    def tearDownClass(cls):
        cls.temp_cache_dir.cleanup()

    def _build_mock_manager(self, *, cache_hits=10, successful_downloads=0):
        candles = _make_candles(80)
        yahoo_mock = MagicMock()
        yahoo_mock.stats = {
            "cache_hits": 0,
            "cache_misses": 0,
            "successful_downloads": 0,
        }
        yahoo_mock._cache = {}

        mgr = MagicMock()
        mgr.is_connected.return_value = True
        mgr.connect.return_value = True
        mgr.paytm = None
        mgr.yahoo = yahoo_mock
        mgr.last_ohlcv_status = {}

        def _pre_cache(symbols, interval="1d", period="3mo"):
            yahoo_mock.stats["cache_hits"] += cache_hits
            yahoo_mock.stats["successful_downloads"] += successful_downloads
            return {}

        mgr.pre_cache.side_effect = _pre_cache
        mgr.get_ohlcv.return_value = candles
        mgr.get_intraday.return_value = candles
        mgr.get_historical.return_value = candles
        mgr.get_history.return_value = candles
        mgr.get_live_price.return_value = 150.0
        mgr.get_live_quote.return_value = {"volume": 15000}
        return mgr

    def test_same_instance_four_universes_error_recovery_and_double_click(self):
        page = IntradayScannerPage()
        page_id = id(page)

        # Force IntradayEngine to WAIT naturally without altering thresholds
        page.service.intraday_engine = MagicMock()
        page.service.intraday_engine.evaluate.return_value = {"status": "WAIT", "signal": "WAIT"}

        orig_exec = IntradayScannerService.execute_intraday_scan
        captured_calls = []

        def _spy_exec(self_svc, timeframe="5m", progress_callback=None, *, index="All", exchange="NSE"):
            res = orig_exec(self_svc, timeframe, progress_callback, index=index, exchange=exchange)
            captured_calls.append(
                {
                    "timeframe": timeframe,
                    "index": index,
                    "exchange": exchange,
                    "payload": dict(getattr(res, "payload", {}) or {}),
                }
            )
            return res

        # Spy on Paytm get_fno_summary to prove BSE skips F&O lookup while NSE F&O retains it
        paytm_fno_calls = []

        class _PaytmSpy:
            def is_connected(self):
                return False

            def get_fno_summary(self, sym):
                paytm_fno_calls.append(sym)
                return {}

        specs = [
            ("NSE", "All", 218, "NS"),
            ("NSE", "Nifty 50", 50, "NS"),
            ("NSE", "Nifty Bank", 14, "NS"),
            ("BSE", "All", 30, "BO"),
        ]

        mock_mgr = self._build_mock_manager(cache_hits=10, successful_downloads=0)

        with (
            patch.object(IntradayScannerService, "execute_intraday_scan", _spy_exec),
            patch("market.market_data_manager.MarketDataManager", return_value=mock_mgr),
        ):
            # Also attach paytm spy onto ScannerEngine instances via scan_market wrapper
            from scanner.scanner_engine import ScannerEngine

            orig_scan_market = ScannerEngine.scan_market

            def _wrapped_scan_market(self_se, stock_list, mode="INTRADAY", progress_callback=None):
                self_se.paytm_provider = _PaytmSpy()
                return orig_scan_market(self_se, stock_list, mode=mode, progress_callback=progress_callback)

            with patch.object(ScannerEngine, "scan_market", _wrapped_scan_market):
                for exch, idx, expected_count, expected_suffix in specs:
                    self.assertEqual(id(page), page_id)
                    page.combo_exchange.setCurrentText(exch)
                    page.combo_index.setCurrentText(idx)
                    page.run_scan()
                    _wait_for_cleanup(page)

                    self.assertIsNone(page.scan_thread)
                    self.assertIsNone(page.scan_worker)
                    self.assertTrue(page.btn_scan.isEnabled())
                    self.assertEqual(page.btn_scan.text(), "Scan")

                    call = captured_calls[-1]
                    self.assertEqual(call["timeframe"], "5m")
                    self.assertEqual(call["index"], idx)
                    self.assertEqual(call["exchange"], exch)

                    p = call["payload"]
                    self.assertEqual(p["total_universe"], expected_count)
                    self.assertEqual(p["total_scanned"], expected_count)
                    disps = p["symbol_dispositions"]
                    self.assertEqual(len(disps), expected_count)
                    self.assertTrue(all(sym.endswith(f".{expected_suffix}") for sym in disps))

                    acct_sum = (
                        p["elite_buy_count"]
                        + p["elite_watch_count"]
                        + p["elite_sell_count"]
                        + p["rank_limited_count"]
                        + p["wait_count"]
                        + p["pipeline_rejected_count"]
                        + p["no_data_count"]
                        + p["error_count"]
                    )
                    self.assertEqual(acct_sum, expected_count)

                    # UI state matches service response
                    self.assertEqual(page.table.rowCount(), p["qualified_count"])
                    self.assertEqual(page.lbl_stat_total.text(), f"Total Symbols: {p['total_scanned']}")
                    self.assertEqual(page.lbl_stat_buy.text(), f"BUY: {p['elite_buy_count']}")
                    self.assertEqual(page.lbl_stat_watch.text(), f"WATCH: {p['elite_watch_count']}")
                    self.assertEqual(page.lbl_stat_sell.text(), f"SELL: {p['elite_sell_count']}")

                    # Provenance never claims Live
                    health = p["scanner_health"]
                    self.assertEqual(health["primary_provider"], "Yahoo Finance (Cached Historical)")
                    self.assertEqual(health["candle_provenance"], "YAHOO_CACHED_HISTORICAL")
                    self.assertNotIn("Live", health["primary_provider"])

                # Verify NSE F&O called get_fno_summary, BSE .BO never called get_fno_summary
                self.assertEqual(len(paytm_fno_calls), 218 + 50 + 14)
                self.assertFalse(any(s.endswith(".BO") for s in paytm_fno_calls))

        # STEP 7: Error recovery on the SAME page instance (BSE + Nifty 50 -> BSE + All)
        with patch("market.market_data_manager.MarketDataManager") as mdm_cls:
            page.combo_exchange.setCurrentText("BSE")
            page.combo_index.setCurrentText("Nifty 50")
            page.run_scan()
            _wait_for_cleanup(page)
            mdm_cls.assert_not_called()

        self.assertIsNone(page.scan_thread)
        self.assertIsNone(page.scan_worker)
        self.assertTrue(page.btn_scan.isEnabled())
        self.assertIn("No Scan Performed", page.lbl_placeholder.text())
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: --")

        # Now recover with BSE + All on the same instance
        mock_mgr2 = self._build_mock_manager(cache_hits=10, successful_downloads=0)
        with patch("market.market_data_manager.MarketDataManager", return_value=mock_mgr2):
            page.combo_exchange.setCurrentText("BSE")
            page.combo_index.setCurrentText("All")
            page.run_scan()
            _wait_for_cleanup(page)

        self.assertIsNone(page.scan_thread)
        self.assertIsNone(page.scan_worker)
        self.assertTrue(page.btn_scan.isEnabled())
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: 30")

        # STEP 8: Rapid double-click on the SAME page instance
        started_evt = threading.Event()
        release_evt = threading.Event()
        exec_count = {"n": 0}

        def _blocking_exec(timeframe="5m", progress_callback=None, *, index="All", exchange="NSE"):
            exec_count["n"] += 1
            started_evt.set()
            release_evt.wait(timeout=3.0)
            return orig_exec(page.service, timeframe, progress_callback, index=index, exchange=exchange)

        mock_mgr3 = self._build_mock_manager(cache_hits=10, successful_downloads=0)
        with (
            patch.object(page.service, "execute_intraday_scan", side_effect=_blocking_exec),
            patch("market.market_data_manager.MarketDataManager", return_value=mock_mgr3),
        ):
            page.combo_exchange.setCurrentText("NSE")
            page.combo_index.setCurrentText("Nifty Bank")
            page.run_scan()
            self.assertTrue(started_evt.wait(timeout=2.0))
            first_thread = page.scan_thread
            first_worker = page.scan_worker
            self.assertIsNotNone(first_thread)
            self.assertTrue(first_thread.isRunning())

            # Second click while running
            page.run_scan()
            self.assertIs(page.scan_thread, first_thread)
            self.assertIs(page.scan_worker, first_worker)

            release_evt.set()
            _wait_for_cleanup(page)

        self.assertEqual(exec_count["n"], 1)
        self.assertIsNone(page.scan_thread)
        self.assertIsNone(page.scan_worker)
        self.assertTrue(page.btn_scan.isEnabled())
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: 14")


if __name__ == "__main__":
    unittest.main()

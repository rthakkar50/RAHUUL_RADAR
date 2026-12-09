"""
Permanent regression tests for consecutive IntradayScannerPage QThread lifecycle.
"""

import os
import sys
import threading
import time
import unittest
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication
from application.intraday_scanner_service import IntradayScanResultList
from ui.pages.intraday_scanner_page import IntradayScannerPage


def _wait_for_scan_cleanup(page: IntradayScannerPage, timeout_s: float = 5.0):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        QCoreApplication.processEvents()
        if getattr(page, "scan_thread", None) is None and getattr(page, "scan_worker", None) is None:
            break
        time.sleep(0.01)
    for _ in range(10):
        QCoreApplication.processEvents()
        time.sleep(0.005)


class TestIntradayConsecutiveScanLifecycle(unittest.TestCase):
    """Validates repeated scans on the same IntradayScannerPage instance with real QThreads."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_a_b_c_d_four_consecutive_scans_on_same_page_instance(self):
        page = IntradayScannerPage()
        calls = []

        def _fake_exec(timeframe="5m", progress_callback=None, *, index="All", exchange="NSE"):
            calls.append((timeframe, index, exchange))
            if progress_callback:
                progress_callback(100)
            total = {"All": 218, "Nifty 50": 50, "Nifty Bank": 14}[index] if exchange == "NSE" else 30
            return IntradayScanResultList(
                [],
                payload={
                    "total_universe": total,
                    "total_scanned": total,
                    "qualified_count": 0,
                    "elite_buy_count": 0,
                    "elite_watch_count": 0,
                    "elite_sell_count": 0,
                    "exec_time": 0.05,
                },
            )

        mock_service = MagicMock()
        mock_service.execute_intraday_scan.side_effect = _fake_exec
        page.service = mock_service

        expected_totals = [
            ("All", "NSE", 218),
            ("Nifty 50", "NSE", 50),
            ("Nifty Bank", "NSE", 14),
            ("All", "BSE", 30),
        ]
        for idx, exch, total in expected_totals:
            page.combo_index.setCurrentText(idx)
            page.combo_exchange.setCurrentText(exch)
            page.run_scan()
            _wait_for_scan_cleanup(page)

            self.assertIsNone(page.scan_thread)
            self.assertIsNone(page.scan_worker)
            self.assertTrue(page.btn_scan.isEnabled())
            self.assertEqual(page.btn_scan.text(), "Scan")
            self.assertEqual(page.lbl_stat_total.text(), f"Total Symbols: {total}")

        self.assertEqual(
            calls,
            [
                ("5m", "All", "NSE"),
                ("5m", "Nifty 50", "NSE"),
                ("5m", "Nifty Bank", "NSE"),
                ("5m", "All", "BSE"),
            ],
        )

    def test_e_scan_error_cleans_up_and_allows_subsequent_scan(self):
        page = IntradayScannerPage()
        attempt = {"count": 0}

        def _fake_exec(timeframe="5m", progress_callback=None, *, index="All", exchange="NSE"):
            attempt["count"] += 1
            if attempt["count"] == 1:
                raise ValueError("Unsupported index 'Nifty 50' for BSE exchange. BSE supports only index='All'.")
            return IntradayScanResultList(
                [
                    {
                        "Symbol": "RELIANCE.BO",
                        "Signal": "ELITE BUY",
                        "Score": 90,
                        "Price": 2500.0,
                        "Entry": 2500.0,
                        "SL": 2480.0,
                        "Target 1": 2540.0,
                    }
                ],
                payload={
                    "total_universe": 30,
                    "total_scanned": 30,
                    "qualified_count": 1,
                    "elite_buy_count": 1,
                    "elite_watch_count": 0,
                    "elite_sell_count": 0,
                },
            )

        mock_service = MagicMock()
        mock_service.execute_intraday_scan.side_effect = _fake_exec
        page.service = mock_service

        # First scan: error
        page.combo_index.setCurrentText("Nifty 50")
        page.combo_exchange.setCurrentText("BSE")
        page.run_scan()
        _wait_for_scan_cleanup(page)

        self.assertIsNone(page.scan_thread)
        self.assertIsNone(page.scan_worker)
        self.assertTrue(page.btn_scan.isEnabled())
        self.assertIn("No Scan Performed", page.lbl_placeholder.text())
        self.assertIn("Unsupported index", page.lbl_placeholder.text())
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: --")

        # Second scan: succeeds on same page instance
        page.combo_index.setCurrentText("All")
        page.combo_exchange.setCurrentText("BSE")
        page.run_scan()
        _wait_for_scan_cleanup(page)

        self.assertIsNone(page.scan_thread)
        self.assertIsNone(page.scan_worker)
        self.assertTrue(page.btn_scan.isEnabled())
        self.assertEqual(page.table.rowCount(), 1)
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: 1")
        self.assertEqual(page.lbl_stat_buy.text(), "BUY: 1")

    def test_f_g_h_rapid_second_click_while_running_does_not_spawn_duplicate_thread(self):
        page = IntradayScannerPage()
        started_evt = threading.Event()
        release_evt = threading.Event()
        call_count = {"n": 0}

        def _slow_exec(timeframe="5m", progress_callback=None, *, index="All", exchange="NSE"):
            call_count["n"] += 1
            started_evt.set()
            release_evt.wait(timeout=3.0)
            return IntradayScanResultList([], payload={"total_universe": 218, "total_scanned": 218})

        mock_service = MagicMock()
        mock_service.execute_intraday_scan.side_effect = _slow_exec
        page.service = mock_service

        page.run_scan()
        self.assertTrue(started_evt.wait(timeout=2.0))
        first_thread = page.scan_thread
        self.assertIsNotNone(first_thread)
        self.assertTrue(first_thread.isRunning())

        # Rapid second click while first scan is still running
        page.run_scan()
        self.assertIs(page.scan_thread, first_thread)

        release_evt.set()
        _wait_for_scan_cleanup(page)

        self.assertEqual(call_count["n"], 1)
        self.assertIsNone(page.scan_thread)
        self.assertIsNone(page.scan_worker)
        self.assertTrue(page.btn_scan.isEnabled())


if __name__ == "__main__":
    unittest.main()

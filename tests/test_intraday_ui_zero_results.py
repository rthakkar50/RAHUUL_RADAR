"""
Permanent regression tests for IntradayScannerPage UI statistics across all scan states:
  - Initial state before any scan
  - Running state
  - Completed scan with 218 scanned and 0 qualified results
  - Completed scan with normal qualified results
  - Actual scan failure
"""

import os
import sys
import unittest
import unittest.mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from PySide6.QtWidgets import QApplication
from application.intraday_scanner_service import IntradayScanResultList
from ui.pages.intraday_scanner_page import IntradayScannerPage


class TestIntradayUIZeroResults(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_01_initial_state_shows_placeholders(self):
        page = IntradayScannerPage()
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: --")
        self.assertEqual(page.lbl_stat_buy.text(), "BUY: --")
        self.assertEqual(page.lbl_stat_watch.text(), "WATCH: --")
        self.assertEqual(page.lbl_stat_sell.text(), "SELL: --")
        self.assertEqual(page.table.rowCount(), 0)

    def test_02_running_state_shows_scanning_and_clears_table(self):
        page = IntradayScannerPage()
        with unittest.mock.patch("ui.pages.intraday_scanner_page.QThread") as mock_qthread, \
             unittest.mock.patch("ui.pages.intraday_scanner_page.IntradayScanWorkerObject"):
            mock_qthread.return_value.isRunning.return_value = False
            page.run_scan()
        self.assertFalse(page.btn_scan.isEnabled())
        self.assertEqual(page.btn_scan.text(), "Scanning...")
        self.assertEqual(page.lbl_placeholder.text(), "Scanning Market Tickers...")
        self.assertEqual(page.table.rowCount(), 0)

    def test_03_completed_zero_qualified_displays_numeric_zero_stats(self):
        page = IntradayScannerPage()
        empty_res = IntradayScanResultList(
            [],
            payload={
                "total_universe": 218,
                "total_scanned": 218,
                "qualified_count": 0,
                "elite_buy_count": 0,
                "elite_watch_count": 0,
                "elite_sell_count": 0,
                "wait_count": 218,
                "exec_time": 12.34,
            },
        )
        page.on_scan_completed(empty_res, "")

        self.assertEqual(page.table.rowCount(), 0)
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: 218")
        self.assertEqual(page.lbl_stat_buy.text(), "BUY: 0")
        self.assertEqual(page.lbl_stat_watch.text(), "WATCH: 0")
        self.assertEqual(page.lbl_stat_sell.text(), "SELL: 0")
        self.assertEqual(page.lbl_stat_avg_score.text(), "Avg Score: 0.0")
        self.assertEqual(page.lbl_stat_exec_time.text(), "Exec Time: 12.34s")
        self.assertEqual(page.lbl_placeholder.text(), "Scan Completed — 0 Qualified Signals Found")
        self.assertFalse(page.btn_export_csv.isEnabled())

    def test_04_completed_with_qualified_results_populates_table_and_stats(self):
        page = IntradayScannerPage()
        picks = [
            {"Symbol": "RELIANCE.NS", "Signal": "ELITE BUY", "Score": 90, "Price": 2500.0, "Entry": 2500.0, "SL": 2480.0, "Target 1": 2540.0},
            {"Symbol": "TCS.NS", "Signal": "ELITE WATCH", "Score": 82, "Price": 3900.0, "Entry": 3900.0, "SL": 3870.0, "Target 1": 3960.0},
            {"Symbol": "INFY.NS", "Signal": "ELITE SELL", "Score": 85, "Price": 1500.0, "Entry": 1500.0, "SL": 1520.0, "Target 1": 1460.0},
        ]
        res = IntradayScanResultList(
            picks,
            payload={
                "total_universe": 218,
                "total_scanned": 218,
                "qualified_count": 3,
                "elite_buy_count": 1,
                "elite_watch_count": 1,
                "elite_sell_count": 1,
            },
        )
        page.on_scan_completed(res, "")

        self.assertEqual(page.table.rowCount(), 3)
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: 3")
        self.assertEqual(page.lbl_stat_buy.text(), "BUY: 1")
        self.assertEqual(page.lbl_stat_watch.text(), "WATCH: 1")
        self.assertEqual(page.lbl_stat_sell.text(), "SELL: 1")
        self.assertTrue(page.btn_export_csv.isEnabled())

    def test_05_scan_error_shows_error_and_resets_stats(self):
        page = IntradayScannerPage()
        page.on_scan_completed([], "Network timeout")

        self.assertEqual(page.table.rowCount(), 0)
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: --")
        self.assertEqual(page.lbl_stat_buy.text(), "BUY: --")
        self.assertEqual(page.lbl_stat_watch.text(), "WATCH: --")
        self.assertEqual(page.lbl_stat_sell.text(), "SELL: --")
        self.assertIn("Network timeout", page.lbl_placeholder.text())
        self.assertFalse(page.btn_export_csv.isEnabled())


if __name__ == "__main__":
    unittest.main()

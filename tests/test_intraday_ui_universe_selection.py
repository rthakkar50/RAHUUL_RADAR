"""
Permanent regression tests for IntradayScannerPage index & exchange UI control wiring.
"""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from PySide6.QtWidgets import QApplication
from application.intraday_scanner_service import IntradayScanResultList, IntradayScannerService
from ui.pages.intraday_scanner_page import IntradayScanWorkerObject, IntradayScannerPage


class TestIntradayUIUniverseSelection(unittest.TestCase):
    """Validates UI dropdown -> Worker -> IntradayScannerService wiring and error/result handling."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _run_page_selection(self, index_text: str, exchange_text: str):
        page = IntradayScannerPage()
        page.combo_index.setCurrentText(index_text)
        page.combo_exchange.setCurrentText(exchange_text)

        mock_service = MagicMock()
        mock_service.execute_intraday_scan.return_value = []
        page.service = mock_service

        captured_worker = {}

        def _fake_worker_factory(service, timeframe="5m", index="All", exchange="NSE"):
            w = IntradayScanWorkerObject(service, timeframe, index=index, exchange=exchange)
            captured_worker["worker"] = w
            return w

        with (
            patch("ui.pages.intraday_scanner_page.QThread.start"),
            patch.object(IntradayScanWorkerObject, "moveToThread"),
            patch("ui.pages.intraday_scanner_page.IntradayScanWorkerObject", side_effect=_fake_worker_factory),
        ):
            page.run_scan()

        worker = captured_worker["worker"]
        worker.run()
        return page, worker, mock_service

    def test_a_b_c_d_four_ui_selections_reach_service(self):
        cases = [
            ("All", "NSE"),
            ("Nifty 50", "NSE"),
            ("Nifty Bank", "NSE"),
            ("All", "BSE"),
        ]
        for idx, exch in cases:
            _, worker, mock_service = self._run_page_selection(idx, exch)
            self.assertEqual(worker.timeframe, "5m")
            self.assertEqual(worker.index, idx)
            self.assertEqual(worker.exchange, exch)
            mock_service.execute_intraday_scan.assert_called_once_with(
                "5m",
                worker.progress_updated.emit,
                index=idx,
                exchange=exch,
            )

    def test_e_f_worker_preserves_default_timeframe_and_positional_compat(self):
        mock_service = MagicMock()
        mock_service.execute_intraday_scan.return_value = []

        w_default = IntradayScanWorkerObject(mock_service)
        self.assertEqual(w_default.timeframe, "5m")
        self.assertEqual(w_default.index, "All")
        self.assertEqual(w_default.exchange, "NSE")
        w_default.run()
        mock_service.execute_intraday_scan.assert_called_with(
            "5m",
            w_default.progress_updated.emit,
            index="All",
            exchange="NSE",
        )

        mock_service.reset_mock()
        w_pos = IntradayScanWorkerObject(mock_service, "15m")
        self.assertEqual(w_pos.timeframe, "15m")
        w_pos.run()
        mock_service.execute_intraday_scan.assert_called_with(
            "15m",
            w_pos.progress_updated.emit,
            index="All",
            exchange="NSE",
        )

    def test_g_h_invalid_bse_index_displays_error_without_market_data_calls(self):
        for invalid_idx in ("Nifty 50", "Nifty Bank"):
            page = IntradayScannerPage()
            page.service = IntradayScannerService()
            page.combo_index.setCurrentText(invalid_idx)
            page.combo_exchange.setCurrentText("BSE")

            worker = IntradayScanWorkerObject(
                page.service,
                "5m",
                index=page.combo_index.currentText(),
                exchange=page.combo_exchange.currentText(),
            )
            errors = []
            completed = []
            worker.scan_error.connect(errors.append)
            worker.scan_error.connect(page._on_intraday_error)
            worker.scan_completed.connect(completed.append)

            with patch("market.market_data_manager.MarketDataManager") as mock_mgr:
                worker.run()
                mock_mgr.assert_not_called()

            self.assertEqual(len(errors), 1)
            self.assertEqual(completed, [])
            self.assertIn("BSE", errors[0])
            self.assertIn("No Scan Performed", page.lbl_placeholder.text())
            self.assertIn("Reason:", page.lbl_placeholder.text())
            self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: --")

    def test_i_j_k_table_population_zero_results_and_completion_preserved(self):
        page = IntradayScannerPage()

        # Zero results preserves numeric zero statistics
        empty_res = IntradayScanResultList(
            [],
            payload={
                "total_universe": 14,
                "total_scanned": 14,
                "qualified_count": 0,
                "elite_buy_count": 0,
                "elite_watch_count": 0,
                "elite_sell_count": 0,
                "exec_time": 1.23,
            },
        )
        page.on_scan_completed(empty_res, "")
        self.assertEqual(page.table.rowCount(), 0)
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: 14")
        self.assertEqual(page.lbl_stat_buy.text(), "BUY: 0")
        self.assertEqual(page.lbl_stat_watch.text(), "WATCH: 0")
        self.assertEqual(page.lbl_stat_sell.text(), "SELL: 0")

        # Qualified results still populate table
        picks = [
            {
                "Symbol": "RELIANCE.BO",
                "Signal": "ELITE BUY",
                "Score": 90,
                "Price": 2500.0,
                "Entry": 2500.0,
                "SL": 2480.0,
                "Target 1": 2540.0,
            }
        ]
        res = IntradayScanResultList(
            picks,
            payload={
                "total_universe": 30,
                "total_scanned": 30,
                "qualified_count": 1,
                "elite_buy_count": 1,
                "elite_watch_count": 0,
                "elite_sell_count": 0,
            },
        )
        page.on_scan_completed(res, "")
        self.assertEqual(page.table.rowCount(), 1)
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: 1")
        self.assertEqual(page.lbl_stat_buy.text(), "BUY: 1")


if __name__ == "__main__":
    unittest.main()

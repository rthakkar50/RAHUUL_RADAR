"""
Regression and Verification Test Suite for STEP 124:
Elimination of False Swing Fallback in Intraday Scanner.

Verifies:
1. When Intraday scan yields 0 qualified results while Swing scan has valid results,
   Intraday cache contains an empty list ([]) and does NOT inherit Swing results.
2. Intraday qualified_count, buy_count, sell_count, and watch_count are strictly 0
   when Intraday results are empty.
3. Intraday filter_rejected_count and rejected_count reconcile mathematically to the
   full scanned/universe counts when qualified_count is 0.
4. Normal Intraday scans with qualifying results retain their own independent results
   without cross-pollination from Swing.
5. Response normalization (_normalize_scanner_response) correctly formats an empty
   Intraday scan payload with zero counts and empty results list.
"""

import unittest
from unittest.mock import patch, MagicMock
import copy
import time

import api.main as api_module
from application.intraday_scanner_service import IntradayScanResultList


class TestStep124IntradayNoSwingFallback(unittest.TestCase):

    def setUp(self):
        # Snapshot global caches and flags to avoid mutating runtime state
        self.original_scanner_cache = copy.deepcopy(api_module._SCANNER_CACHE)
        self.original_intraday_cache = copy.deepcopy(api_module._INTRADAY_CACHE)
        self.original_running = api_module._ORCHESTRATION_IS_RUNNING

    def tearDown(self):
        with api_module._CACHE_LOCK:
            api_module._SCANNER_CACHE.clear()
            api_module._SCANNER_CACHE.update(self.original_scanner_cache)
        with api_module._INTRADAY_LOCK:
            api_module._INTRADAY_CACHE.clear()
            api_module._INTRADAY_CACHE.update(self.original_intraday_cache)
        api_module._ORCHESTRATION_IS_RUNNING = self.original_running

    def test_01_empty_intraday_does_not_fall_back_to_swing_signals(self):
        """
        Verify that when Intraday has 0 signals and Swing has 5 signals,
        Intraday cache receives exactly 0 signals and empty list, NOT Swing signals.
        """
        swing_items = [
            {"symbol": "SWING_BUY_1.NS", "signal": "BUY", "Signal": "BUY", "source_engine": "swing"},
            {"symbol": "SWING_BUY_2.NS", "signal": "STRONG_BUY", "Signal": "STRONG_BUY", "source_engine": "swing"},
            {"symbol": "SWING_SELL_1.NS", "signal": "SELL", "Signal": "SELL", "source_engine": "swing"},
            {"symbol": "SWING_SELL_2.NS", "signal": "STRONG_SELL", "Signal": "STRONG_SELL", "source_engine": "swing"},
            {"symbol": "SWING_WATCH_1.NS", "signal": "WATCH", "Signal": "WATCH", "source_engine": "swing"},
        ]

        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": len(swing_items),
            "buy_count": 2,
            "sell_count": 2,
            "watch_count": 1,
            "filter_rejected_count": 179,
            "no_data_count": 0,
            "rejected_count": 179,
            "qualified_results": swing_items,
            "scanner_health": {"latest_candle_timestamp": "2026-10-29T11:15:00+05:30"}
        }

        # Intraday returns 0 qualified results
        mock_intra_res = IntradayScanResultList([], payload={
            "latest_candle_timestamp": "2026-10-29T11:15:00+05:30",
            "candle_coverage_verified": True,
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 0,
            "qualified_results": [],
            "buy_count": 0,
            "sell_count": 0,
            "watch_count": 0,
            "filter_rejected_count": 184,
            "no_data_count": 0,
            "rejected_count": 184,
        })

        merged_signals = list(swing_items)  # Only swing signals present in orchestrator

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=merged_signals), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        # Verify Intraday Cache
        with api_module._CACHE_LOCK:
            intra_cached = api_module._INTRADAY_CACHE["data"]
            swing_cached = api_module._SCANNER_CACHE["data"]

        self.assertIsNotNone(intra_cached)
        self.assertEqual(intra_cached["qualified_count"], 0)
        self.assertEqual(len(intra_cached["qualified_results"]), 0)
        self.assertEqual(intra_cached["qualified_results"], [])
        self.assertEqual(intra_cached["buy_count"], 0)
        self.assertEqual(intra_cached["sell_count"], 0)
        self.assertEqual(intra_cached["watch_count"], 0)
        self.assertEqual(intra_cached["filter_rejected_count"], 184)
        self.assertEqual(intra_cached["rejected_count"], 184)

        # Verify Swing Cache is intact with all 5 signals
        self.assertIsNotNone(swing_cached)
        self.assertEqual(swing_cached["qualified_count"], 5)
        self.assertEqual(len(swing_cached["qualified_results"]), 5)
        self.assertEqual(swing_cached["buy_count"], 2)
        self.assertEqual(swing_cached["sell_count"], 2)
        self.assertEqual(swing_cached["watch_count"], 1)

    def test_02_valid_intraday_results_preserved_independently(self):
        """
        Verify that when Intraday has genuine signals, they are retained
        in Intraday cache without taking or mingling Swing signals.
        """
        swing_items = [
            {"symbol": "SWING_A.NS", "signal": "BUY", "Signal": "BUY", "source_engine": "swing"},
        ]
        intra_items = [
            {"symbol": "INTRA_B.NS", "signal": "SELL", "Signal": "SELL", "source_engine": "intraday"},
            {"symbol": "INTRA_C.NS", "signal": "READY", "Signal": "READY", "source_engine": "intraday"},
        ]

        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 1,
            "qualified_results": swing_items,
        }
        mock_intra_res = IntradayScanResultList(intra_items, payload={
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 2,
            "qualified_results": intra_items,
        })

        merged = swing_items + intra_items

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=merged), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            intra_cached = api_module._INTRADAY_CACHE["data"]
            swing_cached = api_module._SCANNER_CACHE["data"]

        self.assertEqual(intra_cached["qualified_count"], 2)
        intra_symbols = [r["symbol"] for r in intra_cached["qualified_results"]]
        self.assertEqual(intra_symbols, ["INTRA_B.NS", "INTRA_C.NS"])
        self.assertEqual(intra_cached["sell_count"], 1)
        self.assertEqual(intra_cached["watch_count"], 1)
        self.assertEqual(intra_cached["buy_count"], 0)

        self.assertEqual(swing_cached["qualified_count"], 1)
        self.assertEqual([r["symbol"] for r in swing_cached["qualified_results"]], ["SWING_A.NS"])

    def test_03_orchestrator_filtering_all_intraday_signals_leaves_empty_cache(self):
        """
        Verify that if raw intra_signals had items but merged_signals contains 0 intraday items,
        it cleanly defaults to intra_signals (if present) or empty list, NEVER swing signals.
        """
        raw_intra = []
        swing_items = [
            {"symbol": "SWING_ONLY.NS", "signal": "BUY", "Signal": "BUY", "source_engine": "swing"}
        ]

        mock_swing_res = {"qualified_results": swing_items}
        mock_intra_res = IntradayScanResultList([], payload={
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 0,
        })

        # Orchestrator returns only swing
        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=swing_items), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            intra_cached = api_module._INTRADAY_CACHE["data"]

        self.assertEqual(intra_cached["qualified_count"], 0)
        self.assertEqual(intra_cached["qualified_results"], [])
        self.assertNotIn("SWING_ONLY.NS", [r.get("symbol") for r in intra_cached["qualified_results"]])

    def test_04_normalize_scanner_response_with_empty_intraday_data(self):
        """
        Verify that _normalize_scanner_response produces a correct zeroed response
        when given an empty intraday cache payload.
        """
        raw_empty_payload = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 0,
            "qualified_results": [],
            "buy_count": 0,
            "sell_count": 0,
            "watch_count": 0,
            "filter_rejected_count": 184,
            "no_data_count": 0,
            "rejected_count": 184,
            "cache_timestamp": time.time(),
        }

        normalized = api_module._normalize_scanner_response(
            raw_empty_payload,
            total_universe=184,
        )

        self.assertEqual(normalized["status"], "COMPLETED")
        self.assertEqual(normalized["qualified_count"], 0)
        self.assertEqual(len(normalized["qualified_results"]), 0)
        self.assertEqual(normalized["qualified_results"], [])
        self.assertEqual(normalized["buy_count"], 0)
        self.assertEqual(normalized["sell_count"], 0)
        self.assertEqual(normalized["watch_count"], 0)
        self.assertEqual(normalized["filter_rejected_count"], 184)
        self.assertEqual(normalized["rejected_count"], 184)
        self.assertEqual(normalized["no_data_count"], 0)
        self.assertEqual(normalized["total_universe"], 184)

    def test_05_both_swing_and_intraday_empty(self):
        """
        Verify that when both scanners produce zero signals, orchestration completes
        safely with both caches zeroed and no cross-fallback errors.
        """
        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 0,
            "qualified_results": [],
        }
        mock_intra_res = IntradayScanResultList([], payload={
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 0,
            "qualified_results": [],
        })

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=[]), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            intra_cached = api_module._INTRADAY_CACHE["data"]
            swing_cached = api_module._SCANNER_CACHE["data"]

        self.assertEqual(intra_cached["qualified_count"], 0)
        self.assertEqual(intra_cached["qualified_results"], [])
        self.assertEqual(intra_cached["buy_count"], 0)
        self.assertEqual(intra_cached["sell_count"], 0)
        self.assertEqual(intra_cached["watch_count"], 0)

        self.assertEqual(swing_cached["qualified_count"], 0)
        self.assertEqual(swing_cached["qualified_results"], [])


if __name__ == "__main__":
    unittest.main()

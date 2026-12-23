"""
Regression and Verification Test Suite for STEP 127:
Prevention of Defeated Swing Signal Resurrection and Orchestration Symmetry.

Verifies:
1. When orchestration succeeds and all Swing candidates are reassigned/won by Intraday,
   the Swing result remains empty ([]) and does NOT resurrect defeated swing_signals.
2. Intraday retains the resolved candidates assigned to it.
3. When valid Swing winners exist, the Swing response retains them accurately.
4. STEP 124 behavior is strictly preserved: empty Intraday results never fall back to Swing.
5. Symmetrical failure handling: when the orchestrator is unavailable or throws an exception,
   safe raw engine outputs are preserved without cross-pollinating signals.
6. Reconciled counts (qualified_count, buy/sell/watch breakdown, filter_rejected_count)
   strictly match the displayed result arrays.
"""

import unittest
from unittest.mock import patch, MagicMock
import copy
import time

import api.main as api_module
from application.intraday_scanner_service import IntradayScanResultList


class TestStep127SwingFallbackSymmetry(unittest.TestCase):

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

    def test_01_all_swing_candidates_assigned_to_intraday_leaves_swing_empty(self):
        """
        Verify that when orchestration assigns all competing candidates to Intraday,
        the Swing result is strictly empty and defeated raw swing_signals are NOT resurrected.
        """
        swing_raw = [
            {"symbol": "TATA_SHARED.NS", "signal": "BUY", "Signal": "BUY", "score": 75.0, "Score": 75.0},
            {"symbol": "INFY_SHARED.NS", "signal": "SELL", "Signal": "SELL", "score": 70.0, "Score": 70.0},
        ]

        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": len(swing_raw),
            "buy_count": 1,
            "sell_count": 1,
            "watch_count": 0,
            "filter_rejected_count": 182,
            "no_data_count": 0,
            "rejected_count": 182,
            "qualified_results": swing_raw,
            "scanner_health": {"latest_candle_timestamp": "2026-10-29T11:15:00+05:30"}
        }

        # Intraday candidates for the same symbols that win conflict resolution
        intra_winners = [
            {"symbol": "TATA_SHARED.NS", "signal": "BUY", "Signal": "BUY", "source_engine": "intraday", "Score": 85.0},
            {"symbol": "INFY_SHARED.NS", "signal": "SELL", "Signal": "SELL", "source_engine": "intraday", "Score": 88.0},
        ]

        mock_intra_res = IntradayScanResultList(intra_winners, payload={
            "latest_candle_timestamp": "2026-10-29T11:15:00+05:30",
            "candle_coverage_verified": True,
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 2,
            "qualified_results": intra_winners,
        })

        # Orchestrator resolves both symbols to intraday (final_swing is empty)
        orchestrated_merged = list(intra_winners)

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=orchestrated_merged), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            swing_cached = api_module._SCANNER_CACHE["data"]
            intra_cached = api_module._INTRADAY_CACHE["data"]

        # 1. Swing must be cleanly empty (no resurrection of swing_raw)
        self.assertIsNotNone(swing_cached)
        self.assertEqual(swing_cached["qualified_count"], 0)
        self.assertEqual(len(swing_cached["qualified_results"]), 0)
        self.assertEqual(swing_cached["qualified_results"], [])
        self.assertEqual(swing_cached["buy_count"], 0)
        self.assertEqual(swing_cached["sell_count"], 0)
        self.assertEqual(swing_cached["watch_count"], 0)
        self.assertEqual(swing_cached["filter_rejected_count"], 184)
        self.assertEqual(swing_cached["rejected_count"], 184)

        # 2. Intraday retains both winners
        self.assertIsNotNone(intra_cached)
        self.assertEqual(intra_cached["qualified_count"], 2)
        intra_syms = [r["symbol"] for r in intra_cached["qualified_results"]]
        self.assertEqual(intra_syms, ["TATA_SHARED.NS", "INFY_SHARED.NS"])
        self.assertEqual(intra_cached["buy_count"], 1)
        self.assertEqual(intra_cached["sell_count"], 1)

    def test_02_valid_swing_winners_retained_in_swing_cache(self):
        """
        Verify that when Swing legitimately wins symbols, they are retained in Swing
        and do not leak into Intraday.
        """
        swing_winner = {"symbol": "SWING_WIN.NS", "signal": "BUY", "Signal": "BUY", "source_engine": "swing"}
        intra_winner = {"symbol": "INTRA_WIN.NS", "signal": "SELL", "Signal": "SELL", "source_engine": "intraday"}

        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 1,
            "qualified_results": [swing_winner],
        }
        mock_intra_res = IntradayScanResultList([intra_winner], payload={
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 1,
            "qualified_results": [intra_winner],
        })

        merged = [swing_winner, intra_winner]

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=merged), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            swing_cached = api_module._SCANNER_CACHE["data"]
            intra_cached = api_module._INTRADAY_CACHE["data"]

        self.assertEqual(swing_cached["qualified_count"], 1)
        self.assertEqual(swing_cached["qualified_results"][0]["symbol"], "SWING_WIN.NS")
        self.assertEqual(swing_cached["buy_count"], 1)
        self.assertEqual(swing_cached["sell_count"], 0)

        self.assertEqual(intra_cached["qualified_count"], 1)
        self.assertEqual(intra_cached["qualified_results"][0]["symbol"], "INTRA_WIN.NS")
        self.assertEqual(intra_cached["buy_count"], 0)
        self.assertEqual(intra_cached["sell_count"], 1)

    def test_03_step124_empty_intraday_preserved(self):
        """
        Verify that STEP 124 behavior remains fully intact:
        an empty Intraday result set NEVER falls back to Swing results.
        """
        swing_items = [
            {"symbol": "SWING_1.NS", "signal": "BUY", "Signal": "BUY", "source_engine": "swing"},
            {"symbol": "SWING_2.NS", "signal": "SELL", "Signal": "SELL", "source_engine": "swing"},
        ]

        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 2,
            "qualified_results": swing_items,
        }
        mock_intra_res = IntradayScanResultList([], payload={
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 0,
            "qualified_results": [],
        })

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=swing_items), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            swing_cached = api_module._SCANNER_CACHE["data"]
            intra_cached = api_module._INTRADAY_CACHE["data"]

        self.assertEqual(intra_cached["qualified_count"], 0)
        self.assertEqual(intra_cached["qualified_results"], [])
        self.assertEqual(intra_cached["buy_count"], 0)
        self.assertEqual(intra_cached["sell_count"], 0)
        self.assertEqual(intra_cached["watch_count"], 0)

        self.assertEqual(swing_cached["qualified_count"], 2)
        self.assertEqual(len(swing_cached["qualified_results"]), 2)

    def test_04_orchestrator_failure_preserves_isolated_raw_outputs(self):
        """
        Verify that if SignalOrchestrator raises an exception or fails,
        the system falls back to raw engine outputs without cross-contaminating Swing to Intraday.
        """
        swing_items = [
            {"symbol": "RAW_SWING.NS", "signal": "BUY", "Signal": "BUY"},
        ]
        intra_items = [
            {"symbol": "RAW_INTRA.NS", "signal": "SELL", "Signal": "SELL"},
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
            "qualified_count": 1,
            "qualified_results": intra_items,
        })

        # Simulate unexpected orchestrator crash
        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", side_effect=RuntimeError("Orchestrator engine timeout")), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            swing_cached = api_module._SCANNER_CACHE["data"]
            intra_cached = api_module._INTRADAY_CACHE["data"]

        # Swing retains its raw output
        self.assertEqual(swing_cached["qualified_count"], 1)
        self.assertEqual(swing_cached["qualified_results"][0]["symbol"], "RAW_SWING.NS")

        # Intraday retains its raw output (NOT swing)
        self.assertEqual(intra_cached["qualified_count"], 1)
        self.assertEqual(intra_cached["qualified_results"][0]["symbol"], "RAW_INTRA.NS")

    def test_05_both_engines_empty_produces_symmetric_zero_counts(self):
        """
        Verify that when both scanners produce 0 candidates, both caches cleanly record 0
        without errors, crashes, or mismatched breakdown counts.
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
            swing_cached = api_module._SCANNER_CACHE["data"]
            intra_cached = api_module._INTRADAY_CACHE["data"]

        self.assertEqual(swing_cached["qualified_count"], 0)
        self.assertEqual(swing_cached["qualified_results"], [])
        self.assertEqual(swing_cached["buy_count"], 0)
        self.assertEqual(swing_cached["sell_count"], 0)
        self.assertEqual(swing_cached["watch_count"], 0)
        self.assertEqual(swing_cached["filter_rejected_count"], 184)

        self.assertEqual(intra_cached["qualified_count"], 0)
        self.assertEqual(intra_cached["qualified_results"], [])
        self.assertEqual(intra_cached["buy_count"], 0)
        self.assertEqual(intra_cached["sell_count"], 0)
        self.assertEqual(intra_cached["watch_count"], 0)
        self.assertEqual(intra_cached["filter_rejected_count"], 184)


if __name__ == "__main__":
    unittest.main()

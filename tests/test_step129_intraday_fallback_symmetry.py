"""
Regression and Verification Test Suite for STEP 129:
Prevention of Defeated Intraday Signal Resurrection and Fallback Symmetry.

Verifies:
1. If all Intraday candidates lose conflict resolution to Swing, the resolved
   Intraday result remains strictly empty ([]) and does NOT resurrect raw intra_signals.
2. The resolved Swing winner remains available in the Swing response cache.
3. Valid Intraday winners remain available in the Intraday response cache.
4. Empty Intraday results never fall back to raw Intraday candidates after successful orchestration.
5. STEP 124's protection against Swing-to-Intraday fallback remains intact.
6. STEP 127's protection against Intraday-to-Swing fallback remains intact.
7. Reconciled counts (qualified_count, buy/sell/watch counts, filter_rejected_count)
   strictly match each final result list.
8. Exception handling preserves isolated raw scanner outputs when orchestrator fails.
"""

import unittest
from unittest.mock import patch
import copy

import api.main as api_module
from application.intraday_scanner_service import IntradayScanResultList


class TestStep129IntradayFallbackSymmetry(unittest.TestCase):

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

    def test_01_all_intraday_candidates_defeated_by_swing_leaves_intraday_empty(self):
        """
        1. If all Intraday candidates lose conflict resolution to Swing,
        the resolved Intraday result remains empty ([]), and defeated raw
        intra_signals are NOT resurrected.
        """
        raw_intra = [
            {"Symbol": "RELIANCE.NS", "Signal": "BUY", "Score": 70.0, "Confidence": 65.0},
            {"Symbol": "TCS.NS", "Signal": "SELL", "Score": 68.0, "Confidence": 60.0},
        ]
        raw_swing = [
            {"Symbol": "RELIANCE.NS", "Signal": "BUY", "Score": 90.0, "Confidence": 85.0},
            {"Symbol": "TCS.NS", "Signal": "SELL", "Score": 88.0, "Confidence": 82.0},
        ]

        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 2,
            "buy_count": 1,
            "sell_count": 1,
            "watch_count": 0,
            "filter_rejected_count": 182,
            "no_data_count": 0,
            "rejected_count": 182,
            "qualified_results": raw_swing,
            "scanner_health": {"latest_candle_timestamp": "2026-10-29T11:15:00+05:30"}
        }

        mock_intra_res = IntradayScanResultList(raw_intra, payload={
            "latest_candle_timestamp": "2026-10-29T11:15:00+05:30",
            "candle_coverage_verified": True,
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 2,
            "qualified_results": raw_intra,
        })

        # Orchestration resolved all competing symbols to Swing
        orchestrated_merged = [
            {"Symbol": "RELIANCE.NS", "Signal": "BUY", "source_engine": "swing", "Score": 90.0},
            {"Symbol": "TCS.NS", "Signal": "SELL", "source_engine": "swing", "Score": 88.0},
        ]

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=orchestrated_merged), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            swing_cached = api_module._SCANNER_CACHE["data"]
            intra_cached = api_module._INTRADAY_CACHE["data"]

        # Intraday MUST remain empty: raw_intra must NOT be resurrected via fallback
        self.assertIsNotNone(intra_cached)
        self.assertEqual(intra_cached["qualified_count"], 0)
        self.assertEqual(intra_cached["qualified_results"], [])
        self.assertEqual(intra_cached["buy_count"], 0)
        self.assertEqual(intra_cached["sell_count"], 0)
        self.assertEqual(intra_cached["watch_count"], 0)
        self.assertEqual(intra_cached["filter_rejected_count"], 184)
        self.assertEqual(intra_cached["rejected_count"], 184)

    def test_02_resolved_swing_winner_remains_available_in_swing(self):
        """
        2. The resolved Swing winner remains available in Swing when Intraday loses.
        """
        raw_swing = [{"Symbol": "INFY.NS", "Signal": "BUY", "Score": 85.0}]
        raw_intra = [{"Symbol": "INFY.NS", "Signal": "SELL", "Score": 70.0}]

        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 1,
            "qualified_results": raw_swing,
        }
        mock_intra_res = IntradayScanResultList(raw_intra, payload={
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 1,
            "qualified_results": raw_intra,
        })

        swing_winner = {"Symbol": "INFY.NS", "Signal": "BUY", "source_engine": "swing", "Score": 85.0}

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=[swing_winner]), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            swing_cached = api_module._SCANNER_CACHE["data"]
            intra_cached = api_module._INTRADAY_CACHE["data"]

        # Swing retains the winner
        self.assertEqual(swing_cached["qualified_count"], 1)
        self.assertEqual(swing_cached["qualified_results"][0]["Symbol"], "INFY.NS")
        self.assertEqual(swing_cached["buy_count"], 1)

        # Intraday has 0 winners
        self.assertEqual(intra_cached["qualified_count"], 0)
        self.assertEqual(intra_cached["qualified_results"], [])

    def test_03_valid_intraday_winners_remain_available_in_intraday(self):
        """
        3. Valid Intraday winners remain available in Intraday and Swing winners in Swing.
        """
        swing_winner = {"Symbol": "SWING_STOCK.NS", "Signal": "BUY", "source_engine": "swing", "Score": 88.0}
        intra_winner = {"Symbol": "INTRA_STOCK.NS", "Signal": "SELL", "source_engine": "intraday", "Score": 92.0}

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

        self.assertEqual(intra_cached["qualified_count"], 1)
        self.assertEqual(intra_cached["qualified_results"][0]["Symbol"], "INTRA_STOCK.NS")
        self.assertEqual(intra_cached["sell_count"], 1)
        self.assertEqual(intra_cached["buy_count"], 0)

        self.assertEqual(swing_cached["qualified_count"], 1)
        self.assertEqual(swing_cached["qualified_results"][0]["Symbol"], "SWING_STOCK.NS")
        self.assertEqual(swing_cached["buy_count"], 1)

    def test_04_empty_intraday_never_falls_back_to_raw_intraday_candidates(self):
        """
        4. Empty Intraday results never fall back to raw Intraday candidates
        after successful orchestration has run.
        """
        raw_intra = [
            {"Symbol": "DEFEATED_1.NS", "Signal": "BUY", "Score": 60.0},
            {"Symbol": "DEFEATED_2.NS", "Signal": "WATCH", "Score": 55.0},
            {"Symbol": "DEFEATED_3.NS", "Signal": "SELL", "Score": 58.0},
        ]
        raw_swing = [
            {"Symbol": "DEFEATED_1.NS", "Signal": "STRONG_BUY", "Score": 95.0},
            {"Symbol": "DEFEATED_2.NS", "Signal": "READY", "Score": 85.0},
            {"Symbol": "DEFEATED_3.NS", "Signal": "STRONG_SELL", "Score": 92.0},
        ]

        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 3,
            "qualified_results": raw_swing,
        }
        mock_intra_res = IntradayScanResultList(raw_intra, payload={
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 3,
            "qualified_results": raw_intra,
        })

        # All 3 were won by Swing
        all_swing_winners = [
            {"Symbol": "DEFEATED_1.NS", "Signal": "STRONG_BUY", "source_engine": "swing", "Score": 95.0},
            {"Symbol": "DEFEATED_2.NS", "Signal": "READY", "source_engine": "swing", "Score": 85.0},
            {"Symbol": "DEFEATED_3.NS", "Signal": "STRONG_SELL", "source_engine": "swing", "Score": 92.0},
        ]

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=all_swing_winners), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            intra_cached = api_module._INTRADAY_CACHE["data"]
            swing_cached = api_module._SCANNER_CACHE["data"]

        # Intraday must NOT fall back to raw_intra
        self.assertEqual(intra_cached["qualified_count"], 0)
        self.assertEqual(intra_cached["qualified_results"], [])
        self.assertEqual(intra_cached["buy_count"], 0)
        self.assertEqual(intra_cached["sell_count"], 0)
        self.assertEqual(intra_cached["watch_count"], 0)

        # Pre-orchestration count should accurately record how many were initially scanned
        self.assertEqual(intra_cached["pre_orchestration_qualified_count"], 3)

        # Swing has all 3
        self.assertEqual(swing_cached["qualified_count"], 3)

    def test_05_step124_swing_to_intraday_fallback_protection_intact(self):
        """
        5. STEP 124's protection against Swing-to-Intraday fallback remains intact:
        An empty Intraday scan NEVER falls back to Swing scan results.
        """
        swing_only = [
            {"Symbol": "SOLO_SWING.NS", "Signal": "BUY", "source_engine": "swing", "Score": 80.0}
        ]

        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 1,
            "qualified_results": swing_only,
        }
        # Intraday scanner returned 0 qualified results initially
        mock_intra_res = IntradayScanResultList([], payload={
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 0,
            "qualified_results": [],
        })

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=swing_only), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            intra_cached = api_module._INTRADAY_CACHE["data"]

        # Intraday must NOT contain SOLO_SWING.NS
        self.assertEqual(intra_cached["qualified_count"], 0)
        self.assertEqual(intra_cached["qualified_results"], [])

    def test_06_step127_intraday_to_swing_fallback_protection_intact(self):
        """
        6. STEP 127's protection against Intraday-to-Swing fallback remains intact:
        If all Swing candidates are defeated by Intraday, Swing never resurrects defeated swing signals.
        """
        swing_raw = [{"Symbol": "SHARED.NS", "Signal": "BUY", "Score": 60.0}]
        intra_winner = [{"Symbol": "SHARED.NS", "Signal": "BUY", "source_engine": "intraday", "Score": 90.0}]

        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 1,
            "qualified_results": swing_raw,
        }
        mock_intra_res = IntradayScanResultList(intra_winner, payload={
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 1,
            "qualified_results": intra_winner,
        })

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=intra_winner), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            swing_cached = api_module._SCANNER_CACHE["data"]
            intra_cached = api_module._INTRADAY_CACHE["data"]

        # Swing remains empty
        self.assertEqual(swing_cached["qualified_count"], 0)
        self.assertEqual(swing_cached["qualified_results"], [])

        # Intraday has the winner
        self.assertEqual(intra_cached["qualified_count"], 1)
        self.assertEqual(intra_cached["qualified_results"][0]["Symbol"], "SHARED.NS")

    def test_07_counts_and_qualified_results_match_final_result_lists(self):
        """
        7. Counts and qualified results strictly reconcile with each final result list,
        including buy_count, sell_count, watch_count, and filter_rejected_count.
        """
        final_intra_items = [
            {"Symbol": "INTRA_BUY1.NS", "Signal": "BUY", "source_engine": "intraday"},
            {"Symbol": "INTRA_BUY2.NS", "Signal": "STRONG_BUY", "source_engine": "intraday"},
            {"Symbol": "INTRA_SELL.NS", "Signal": "EARLY SELL", "source_engine": "intraday"},
            {"Symbol": "INTRA_WATCH.NS", "Signal": "READY", "source_engine": "intraday"},
        ]
        final_swing_items = [
            {"Symbol": "SWING_BUY.NS", "Signal": "BUY", "source_engine": "swing"},
            {"Symbol": "SWING_SELL.NS", "Signal": "SELL", "source_engine": "swing"},
        ]

        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 2,
            "qualified_results": final_swing_items,
        }
        mock_intra_res = IntradayScanResultList(final_intra_items, payload={
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 4,
            "qualified_results": final_intra_items,
        })

        merged = final_swing_items + final_intra_items

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=merged), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            swing_cached = api_module._SCANNER_CACHE["data"]
            intra_cached = api_module._INTRADAY_CACHE["data"]

        # Intraday reconciliations
        self.assertEqual(intra_cached["qualified_count"], 4)
        self.assertEqual(intra_cached["buy_count"], 2)   # BUY + STRONG_BUY
        self.assertEqual(intra_cached["sell_count"], 1)  # EARLY SELL
        self.assertEqual(intra_cached["watch_count"], 1) # READY
        self.assertEqual(
            intra_cached["buy_count"] + intra_cached["sell_count"] + intra_cached["watch_count"],
            intra_cached["qualified_count"]
        )
        self.assertEqual(intra_cached["filter_rejected_count"], 180)
        self.assertEqual(intra_cached["rejected_count"], 180)

        # Swing reconciliations
        self.assertEqual(swing_cached["qualified_count"], 2)
        self.assertEqual(swing_cached["buy_count"], 1)
        self.assertEqual(swing_cached["sell_count"], 1)
        self.assertEqual(swing_cached["watch_count"], 0)
        self.assertEqual(
            swing_cached["buy_count"] + swing_cached["sell_count"] + swing_cached["watch_count"],
            swing_cached["qualified_count"]
        )

    def test_08_exception_handling_preserves_isolated_raw_outputs(self):
        """
        8. Exception handling preserves the intended isolated failure behavior:
        when orchestration raises an exception, raw outputs are safely kept without crashing.
        """
        raw_swing = [{"Symbol": "ERR_SWING.NS", "Signal": "BUY"}]
        raw_intra = [{"Symbol": "ERR_INTRA.NS", "Signal": "SELL"}]

        mock_swing_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 1,
            "qualified_results": raw_swing,
        }
        mock_intra_res = IntradayScanResultList(raw_intra, payload={
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 1,
            "qualified_results": raw_intra,
        })

        # Orchestrator throws an exception
        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", side_effect=RuntimeError("Orchestrator crash")), \
             patch("api.main._save_cache_to_disk", return_value=None), \
             patch("api.main.get_fno_symbols", return_value=[f"SYM_{i}.NS" for i in range(184)]):

            api_module._run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            swing_cached = api_module._SCANNER_CACHE["data"]
            intra_cached = api_module._INTRADAY_CACHE["data"]

        # Swing gets raw_swing
        self.assertEqual(swing_cached["qualified_count"], 1)
        self.assertEqual(swing_cached["qualified_results"][0]["Symbol"], "ERR_SWING.NS")

        # Intraday gets raw_intra
        self.assertEqual(intra_cached["qualified_count"], 1)
        self.assertEqual(intra_cached["qualified_results"][0]["Symbol"], "ERR_INTRA.NS")


if __name__ == "__main__":
    unittest.main()

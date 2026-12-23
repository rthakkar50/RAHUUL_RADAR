"""
Regression Test Suite for STEP 121:
Fix Scanner Signal Breakdown Counts in api/main.py.

Verifies:
1. All 6 signal types (BUY, STRONG_BUY, SELL, EARLY SELL, WATCH, READY) are mapped
   into exactly 3 reconciled categories:
   - BUY: BUY, STRONG_BUY, INSTITUTIONAL_BUY
   - SELL: SELL, STRONG_SELL, INSTITUTIONAL_SELL, EARLY SELL
   - WATCH: WATCH, READY
2. Reconciles breakdown counts:
   buy_count + sell_count + watch_count == qualified_count when all items belong to these categories.
3. Both _normalize_scanner_response() (dict and list inputs) and _run_enterprise_orchestration()
   apply identical categorization rules.
4. Unmapped or unknown signals (e.g. NEUTRAL, HOLD) are not forced into any category and do not crash.
5. Signal evaluation is case-insensitive and trims extraneous whitespace safely.
"""

import unittest
from unittest.mock import patch, MagicMock
import copy
import time

import api.main as api_module
from api.main import (
    _normalize_scanner_response,
    _compute_scanner_breakdown_counts,
    _run_enterprise_orchestration,
    SCANNER_BUY_SIGNALS,
    SCANNER_SELL_SIGNALS,
    SCANNER_WATCH_SIGNALS,
)


class TestStep121SignalBreakdownCounts(unittest.TestCase):

    def setUp(self):
        # Save cache state to prevent test contamination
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

    def _create_six_signal_sample(self):
        """Returns 6 items, one for each supported signal variant."""
        return [
            {"Symbol": "T_BUY", "Signal": "BUY", "price": 100.0},
            {"Symbol": "T_SBUY", "Signal": "STRONG_BUY", "price": 105.0},
            {"Symbol": "T_SELL", "Signal": "SELL", "price": 95.0},
            {"Symbol": "T_ESELL", "Signal": "EARLY SELL", "price": 98.0},
            {"Symbol": "T_WATCH", "Signal": "WATCH", "price": 102.0},
            {"Symbol": "T_READY", "Signal": "READY", "price": 101.0},
        ]

    def _create_twelve_signal_sample(self):
        """Returns 12 items, two for each supported signal variant."""
        base = self._create_six_signal_sample()
        doubled = []
        for i, item in enumerate(base):
            doubled.append(dict(item, Symbol=f"{item['Symbol']}_1"))
            doubled.append(dict(item, Symbol=f"{item['Symbol']}_2"))
        return doubled

    def test_01_all_six_signal_types_dict_normalization(self):
        """1. Verify _normalize_scanner_response() with dict input containing all 6 signal types."""
        items = self._create_six_signal_sample()
        payload = {
            "total_universe": 200,
            "total_scanned": 200,
            "qualified_count": len(items),
            "qualified_results": items,
            "filter_rejected_count": 194,
            "no_data_count": 0,
        }

        result = _normalize_scanner_response(payload, total_universe=200)

        self.assertEqual(result["qualified_count"], 6)
        self.assertEqual(result["buy_count"], 2)       # BUY + STRONG_BUY
        self.assertEqual(result["sell_count"], 2)      # SELL + EARLY SELL
        self.assertEqual(result["watch_count"], 2)     # WATCH + READY
        self.assertEqual(
            result["buy_count"] + result["sell_count"] + result["watch_count"],
            result["qualified_count"]
        )

    def test_02_all_six_signal_types_list_normalization(self):
        """2. Verify _normalize_scanner_response() with list input containing all 6 signal types (2 of each)."""
        items = self._create_twelve_signal_sample()
        self.assertEqual(len(items), 12)

        result = _normalize_scanner_response(items, total_universe=200)

        self.assertEqual(result["qualified_count"], 12)
        self.assertEqual(result["buy_count"], 4)       # 2 BUY + 2 STRONG_BUY
        self.assertEqual(result["sell_count"], 4)      # 2 SELL + 2 EARLY SELL
        self.assertEqual(result["watch_count"], 4)     # 2 WATCH + 2 READY
        self.assertEqual(
            result["buy_count"] + result["sell_count"] + result["watch_count"],
            result["qualified_count"]
        )

    def test_03_enterprise_orchestration_reconciles_all_signals(self):
        """3. Verify _run_enterprise_orchestration() correctly counts EARLY SELL and READY."""
        swing_items = [
            dict(s, symbol=s["Symbol"], signal=s["Signal"], source_engine="swing", Score=80.0)
            for s in self._create_six_signal_sample()
        ]
        intra_items = [
            dict(s, Symbol=f"INTRA_{s['Symbol']}", symbol=f"INTRA_{s['Symbol']}", signal=s["Signal"], source_engine="intraday", Score=80.0)
            for s in self._create_six_signal_sample()
        ]

        mock_swing_res = {
            "total_universe": 200,
            "total_scanned": 200,
            "qualified_count": 6,
            "buy_count": 0,
            "sell_count": 0,
            "watch_count": 0,
            "filter_rejected_count": 194,
            "no_data_count": 0,
            "rejected_count": 194,
            "qualified_results": swing_items,
            "scanner_health": {"latest_candle_timestamp": "2026-10-28T15:30:00+05:30"}
        }

        mock_intra_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 6,
            "buy_count": 0,
            "sell_count": 0,
            "watch_count": 0,
            "filter_rejected_count": 178,
            "no_data_count": 0,
            "rejected_count": 178,
            "qualified_results": intra_items,
            "scanner_health": {"latest_candle_timestamp": "2026-10-28T15:30:00+05:30"}
        }

        merged_orchestrated = [dict(s) for s in swing_items] + [dict(s) for s in intra_items]

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("core.signal_orchestrator.SignalOrchestrator.merge_and_resolve", return_value=merged_orchestrated), \
             patch("api.main._save_cache_to_disk", return_value=None):

            _run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            swing_cached = api_module._SCANNER_CACHE["data"]

        with api_module._INTRADAY_LOCK:
            intra_cached = api_module._INTRADAY_CACHE["data"]

        # Swing cache check
        self.assertEqual(swing_cached["qualified_count"], 6)
        self.assertEqual(swing_cached["buy_count"], 2)
        self.assertEqual(swing_cached["sell_count"], 2)
        self.assertEqual(swing_cached["watch_count"], 2)
        self.assertEqual(
            swing_cached["buy_count"] + swing_cached["sell_count"] + swing_cached["watch_count"],
            swing_cached["qualified_count"]
        )

        # Intraday cache check
        self.assertEqual(intra_cached["qualified_count"], 6)
        self.assertEqual(intra_cached["buy_count"], 2)
        self.assertEqual(intra_cached["sell_count"], 2)
        self.assertEqual(intra_cached["watch_count"], 2)
        self.assertEqual(
            intra_cached["buy_count"] + intra_cached["sell_count"] + intra_cached["watch_count"],
            intra_cached["qualified_count"]
        )

    def test_04_unknown_unmapped_signals_safe_handling(self):
        """4. Verify unknown or unmapped signals are ignored safely without crashing or miscategorization."""
        unknown_items = [
            {"Symbol": "U1", "Signal": "NEUTRAL"},
            {"Symbol": "U2", "Signal": "HOLD"},
            {"Symbol": "U3", "Signal": "UNKNOWN"},
        ]
        payload = {
            "total_universe": 200,
            "total_scanned": 200,
            "qualified_count": 3,
            "qualified_results": unknown_items,
        }

        result = _normalize_scanner_response(payload, total_universe=200)

        self.assertEqual(result["qualified_count"], 3)
        self.assertEqual(result["buy_count"], 0)
        self.assertEqual(result["sell_count"], 0)
        self.assertEqual(result["watch_count"], 0)
        # Reconciles correctly: breakdown sum is 0, since no supported signal was present

    def test_05_institutional_and_case_insensitivity(self):
        """5. Verify institutional signal types, lowercase/whitespace handling, and signal key fallback."""
        items = [
            {"Symbol": "T1", "signal": " institutional_buy "},
            {"Symbol": "T2", "Signal": "institutional_sell"},
            {"Symbol": "T3", "signal": " ready "},
            {"Symbol": "T4", "Signal": "early sell"},
            {"Symbol": "T5", "signal": "strong_buy"},
            {"Symbol": "T6", "Signal": "strong_sell"},
        ]

        b, s, w = _compute_scanner_breakdown_counts(items)
        self.assertEqual(b, 2)  # INSTITUTIONAL_BUY, STRONG_BUY
        self.assertEqual(s, 3)  # INSTITUTIONAL_SELL, EARLY SELL, STRONG_SELL
        self.assertEqual(w, 1)  # READY
        self.assertEqual(b + s + w, 6)

    def test_06_direct_unit_test_compute_scanner_breakdown_counts(self):
        """6. Unit test for _compute_scanner_breakdown_counts with invalid, empty, or non-dict inputs."""
        self.assertEqual(_compute_scanner_breakdown_counts(None), (0, 0, 0))
        self.assertEqual(_compute_scanner_breakdown_counts([]), (0, 0, 0))
        self.assertEqual(_compute_scanner_breakdown_counts("not-a-list"), (0, 0, 0))
        self.assertEqual(_compute_scanner_breakdown_counts([None, "string", 123]), (0, 0, 0))


if __name__ == "__main__":
    unittest.main()

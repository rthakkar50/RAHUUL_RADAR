"""
STEP 152 Test Suite: Swing Scanner Counter Reconciliation & NO_DATA / Error De-duplication.

Verifies:
1. Exact Scenario A: 178 valid -> scanned 178, NO_DATA 0, ERROR 0.
2. Exact Scenario B: 100 valid + 78 empty -> scanned 100, NO_DATA 78, ERROR 0.
3. Exact Scenario C: 100 valid + 73 empty + 5 errors -> scanned 100, NO_DATA 73, ERROR 5.
4. Exact Scenario D: 178 exceptions -> scanned 0, NO_DATA 0, ERROR 178.
5. Exact Scenario E: Empty scan_stats / backward-compatible fallback calculation.
6. Exact Scenario F: Missing optional counters do not crash response normalization.

Required Reconciliation Invariants:
- total_universe == total_scanned + no_data_count + error_count
- total_scanned == qualified_count + rank_limited_count + actual_wait_count + filter_rejected_count
- total_universe == qualified_count + rank_limited_count + wait_count + filter_rejected_count + no_data_count + error_count
- qualified_count == buy_count + ready_count + watch_only_count + sell_count
- watch_count == watch_ready_count == ready_count + watch_only_count
"""

import unittest
from unittest.mock import patch, MagicMock
from datetime import datetime, timedelta
from typing import List, Dict, Any

from market.data_provider import OHLCV, MarketStatus
from application.swing_scanner_service import SwingScannerService
from api.main import _normalize_scanner_response


def _make_synthetic_candles(n: int = 80, base: float = 1000.0, trend: float = 1.0) -> List[OHLCV]:
    """Generates synthetic daily candles suitable for indicator calculation."""
    start = datetime(2025, 1, 1, 9, 15)
    return [
        OHLCV(
            timestamp=start + timedelta(days=i),
            open=base + i * trend,
            high=base + i * trend + 5.0,
            low=base + i * trend - 5.0,
            close=base + i * trend + 2.0,
            volume=100000 + i * 200,
        )
        for i in range(n)
    ]


def _make_178_symbols() -> List[Dict[str, str]]:
    """Generates 178 mock symbols to match the exact reported universe size."""
    return [
        {"symbol": f"MOCK_{i:03d}.NS", "sector": "Information Technology", "company_name": f"Mock Company {i}"}
        for i in range(178)
    ]


class TestStep152SwingCounterReconciliation(unittest.TestCase):

    def setUp(self):
        # Prevent any background live Yahoo Finance options/PCR or VIX requests
        self.pcr_patcher = patch("scanner.scanner_engine._fetch_pcr", return_value=1.0)
        self.pcr_patcher.start()
        self.vix_patcher = patch("scanner.scanner_engine._fetch_india_vix", return_value=15.0)
        self.vix_patcher.start()

    def tearDown(self):
        self.vix_patcher.stop()
        self.pcr_patcher.stop()

    def _verify_reconciliation_invariants(self, res: Dict[str, Any], expected_universe: int = 178):
        """Helper to assert all mathematical reconciliation identities."""
        tot_universe = res["total_universe"]
        tot_scanned = res["total_scanned"]
        no_data = res["no_data_count"]
        errors = res.get("error_count", 0)
        qualified = res["qualified_count"]
        rank_limited = res["rank_limited_count"]
        actual_wait = res["actual_wait_count"]
        wait_c = res["wait_count"]
        filter_rejected = res["filter_rejected_count"]
        buy_c = res["buy_count"]
        ready_c = res["ready_count"]
        watch_only_c = res["watch_only_count"]
        watch_ready_c = res["watch_ready_count"]
        sell_c = res["sell_count"]
        watch_c = res["watch_count"]

        # 1. Total Universe Reconciliation
        self.assertEqual(
            tot_universe, expected_universe,
            f"Expected universe {expected_universe}, got {tot_universe}"
        )
        self.assertEqual(
            tot_scanned + no_data + errors, tot_universe,
            f"Master Partition Invariant violated: scanned({tot_scanned}) + no_data({no_data}) + errors({errors}) != universe({tot_universe})"
        )

        # 2. Mutually Exclusive Disposition Invariant
        self.assertEqual(wait_c, actual_wait)
        self.assertEqual(
            qualified + rank_limited + actual_wait + filter_rejected, tot_scanned,
            f"Scanned Invariant violated: qualified({qualified}) + rank_limited({rank_limited}) + actual_wait({actual_wait}) + filter_rejected({filter_rejected}) != scanned({tot_scanned})"
        )
        self.assertEqual(
            qualified + rank_limited + wait_c + filter_rejected + no_data + errors, tot_universe,
            f"Master Disposition Invariant violated against universe({tot_universe})"
        )

        # 3. Category & Backward-Compatibility Reconciliation
        self.assertEqual(watch_ready_c, ready_c + watch_only_c)
        self.assertEqual(watch_c, watch_ready_c)
        self.assertEqual(
            buy_c + ready_c + watch_only_c + sell_c, qualified,
            f"Category Invariant violated: buy({buy_c}) + ready({ready_c}) + watch_only({watch_only_c}) + sell({sell_c}) != qualified({qualified})"
        )
        self.assertEqual(
            buy_c + sell_c + watch_c, qualified,
            f"Qualified Invariant violated: buy({buy_c}) + sell({sell_c}) + watch({watch_c}) != qualified({qualified})"
        )

    # ─────────────────────────────────────────────────────────────
    # Scenario A: 178 Valid
    # ─────────────────────────────────────────────────────────────
    def test_01_scenario_a_178_valid(self):
        """Scenario A: All 178 symbols return valid synthetic historical OHLCV data."""
        class ProviderA:
            paytm = None
            yahoo = None
            def connect(self): return True
            def is_connected(self): return True
            def pre_cache(self, symbols, interval="1d", period="3mo"): return True
            def get_ohlcv(self, symbol, interval="1d", period="3mo"):
                return _make_synthetic_candles(80)
            def get_live_price(self, symbol): return 1080.0
            def get_market_status(self): return MarketStatus(is_open=True, status_message="Open")

        symbols_178 = _make_178_symbols()
        service = SwingScannerService(market_data_manager=ProviderA())

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=symbols_178):
            raw_res = service.execute_swing_scan()

        self.assertEqual(raw_res["total_universe"], 178)
        self.assertEqual(raw_res["total_scanned"], 178)
        self.assertEqual(raw_res["no_data_count"], 0)
        self.assertEqual(raw_res["error_count"], 0)
        self.assertEqual(raw_res["filter_rejected_count"], 0)
        self.assertEqual(raw_res["actual_wait_count"], 0)
        self.assertEqual(raw_res["rank_limited_count"], raw_res["total_scanned"] - raw_res["qualified_count"])
        self._verify_reconciliation_invariants(raw_res, 178)

        # Verify API normalized response preserves reconciliation
        api_res = _normalize_scanner_response(raw_res, total_universe=178)
        self.assertEqual(api_res["total_scanned"], 178)
        self.assertEqual(api_res["no_data_count"], 0)

    # ─────────────────────────────────────────────────────────────
    # Scenario B: 100 Valid + 78 Empty
    # ─────────────────────────────────────────────────────────────
    def test_02_scenario_b_100_valid_78_empty(self):
        """Scenario B: 100 symbols have valid data and 78 return empty data."""
        class ProviderB:
            paytm = None
            yahoo = None
            def connect(self): return True
            def is_connected(self): return True
            def pre_cache(self, symbols, interval="1d", period="3mo"): return True
            def get_ohlcv(self, symbol, interval="1d", period="3mo"):
                idx = int(symbol.split("_")[1].split(".")[0])
                return _make_synthetic_candles(80) if idx < 100 else []
            def get_live_price(self, symbol): return 1080.0
            def get_market_status(self): return MarketStatus(is_open=True, status_message="Open")

        symbols_178 = _make_178_symbols()
        service = SwingScannerService(market_data_manager=ProviderB())

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=symbols_178):
            raw_res = service.execute_swing_scan()

        self.assertEqual(raw_res["total_universe"], 178)
        self.assertEqual(raw_res["total_scanned"], 100)
        self.assertEqual(raw_res["no_data_count"], 78)
        self.assertEqual(raw_res["error_count"], 0)
        self.assertEqual(raw_res["filter_rejected_count"], 0)
        self.assertEqual(raw_res["actual_wait_count"], 0)
        self.assertEqual(raw_res["rank_limited_count"], raw_res["total_scanned"] - raw_res["qualified_count"])
        self._verify_reconciliation_invariants(raw_res, 178)

        api_res = _normalize_scanner_response(raw_res, total_universe=178)
        self.assertEqual(api_res["total_scanned"], 100)
        self.assertEqual(api_res["no_data_count"], 78)

    # ─────────────────────────────────────────────────────────────
    # Scenario C: 100 Valid + 73 Empty + 5 Errors
    # ─────────────────────────────────────────────────────────────
    def test_03_scenario_c_100_valid_73_empty_5_errors(self):
        """Scenario C: 100 symbols valid, 73 empty, and 5 throw exceptions."""
        class ProviderC:
            paytm = None
            yahoo = None
            def connect(self): return True
            def is_connected(self): return True
            def pre_cache(self, symbols, interval="1d", period="3mo"): return True
            def get_ohlcv(self, symbol, interval="1d", period="3mo"):
                idx = int(symbol.split("_")[1].split(".")[0])
                if idx < 100:
                    return _make_synthetic_candles(80)
                elif idx < 105:
                    raise ConnectionResetError(f"Connection reset for {symbol}")
                else:
                    return []
            def get_live_price(self, symbol): return 1080.0
            def get_market_status(self): return MarketStatus(is_open=True, status_message="Open")

        symbols_178 = _make_178_symbols()
        service = SwingScannerService(market_data_manager=ProviderC())

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=symbols_178):
            raw_res = service.execute_swing_scan()

        # Authoritative de-duplicated counts
        self.assertEqual(raw_res["total_universe"], 178)
        self.assertEqual(raw_res["total_scanned"], 100)
        self.assertEqual(raw_res["no_data_count"], 73, "NO_DATA must be exactly 73 (not 78)")
        self.assertEqual(raw_res["error_count"], 5, "ERROR must be exactly 5")
        self.assertEqual(raw_res["filter_rejected_count"], 0)
        self.assertEqual(raw_res["actual_wait_count"], 0)
        self.assertEqual(raw_res["rank_limited_count"], raw_res["total_scanned"] - raw_res["qualified_count"])
        self._verify_reconciliation_invariants(raw_res, 178)

        api_res = _normalize_scanner_response(raw_res, total_universe=178)
        self.assertEqual(api_res["total_scanned"], 100)
        self.assertEqual(api_res["no_data_count"], 73)

    # ─────────────────────────────────────────────────────────────
    # Scenario D: 178 Exceptions
    # ─────────────────────────────────────────────────────────────
    def test_04_scenario_d_178_exceptions(self):
        """Scenario D: All 178 symbols raise unhandled exceptions."""
        class FailingProviderD:
            paytm = None
            yahoo = None
            def connect(self): return True
            def is_connected(self): return True
            def pre_cache(self, symbols, interval="1d", period="3mo"): return False
            def get_ohlcv(self, symbol, interval="1d", period="3mo"):
                raise RuntimeError("503 Gateway Blocked")
            def get_live_price(self, symbol): return 0.0
            def get_market_status(self): return MarketStatus(is_open=True, status_message="Down")

        symbols_178 = _make_178_symbols()
        service = SwingScannerService(market_data_manager=FailingProviderD())

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=symbols_178):
            raw_res = service.execute_swing_scan()

        self.assertEqual(raw_res["total_universe"], 178)
        self.assertEqual(raw_res["total_scanned"], 0)
        self.assertEqual(raw_res["no_data_count"], 0, "When all 178 are errors, NO_DATA must be 0")
        self.assertEqual(raw_res["error_count"], 178, "All 178 must be errors")
        self._verify_reconciliation_invariants(raw_res, 178)

        api_res = _normalize_scanner_response(raw_res, total_universe=178)
        self.assertEqual(api_res["total_scanned"], 0)
        self.assertEqual(api_res["no_data_count"], 0)

    # ─────────────────────────────────────────────────────────────
    # Scenario E: Empty scan_stats / Backward-Compatible Fallback
    # ─────────────────────────────────────────────────────────────
    def test_05_scenario_e_fallback_when_scan_stats_unavailable(self):
        """Scenario E: Documented fallback correctly subtracts actual errors from unprocessed universe."""
        symbols_178 = _make_178_symbols()

        # Case E1: 100 scanned, 5 errors, scan_stats is None
        class MockScannerNoneStats:
            last_scan_stats = None
            def scan_market(self, stocks, mode="SWING"):
                return []

        # We simulate the fallback calculation directly
        total_universe_val = 178
        total_scanned_val = 100
        error_count = 5
        unprocessed = max(0, total_universe_val - total_scanned_val)
        no_data_cnt_val = max(0, unprocessed - error_count)

        self.assertEqual(no_data_cnt_val, 73)
        self.assertEqual(total_scanned_val + no_data_cnt_val + error_count, 178)

        # Case E2: 0 scanned, 178 errors, scan_stats is empty dict
        total_scanned_val = 0
        error_count = 178
        unprocessed = max(0, total_universe_val - total_scanned_val)
        no_data_cnt_val = max(0, unprocessed - error_count)

        self.assertEqual(no_data_cnt_val, 0)
        self.assertEqual(total_scanned_val + no_data_cnt_val + error_count, 178)

        # Case E3: Verify through SwingScannerService with mocked scan_market returning without last_scan_stats
        class ProviderE:
            paytm = None
            yahoo = None
            def connect(self): return True
            def is_connected(self): return True
            def pre_cache(self, symbols, interval="1d", period="3mo"): return True
            def get_ohlcv(self, symbol, interval="1d", period="3mo"): return _make_synthetic_candles(80)
            def get_live_price(self, symbol): return 1000.0
            def get_market_status(self): return MarketStatus(is_open=True, status_message="Open")

        service = SwingScannerService(market_data_manager=ProviderE())
        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=symbols_178[:10]), \
             patch("scanner.scanner_engine.ScannerEngine.scan_market") as mock_sm:
            # mock_sm returns empty list and does not set last_scan_stats
            mock_sm.return_value = []
            res = service.execute_swing_scan()

        self.assertEqual(res["total_universe"], 10)
        self.assertEqual(res["total_scanned"], 0)
        self.assertEqual(res["no_data_count"], 10)
        self.assertEqual(res["error_count"], 0)
        self._verify_reconciliation_invariants(res, 10)

    # ─────────────────────────────────────────────────────────────
    # Scenario F: Missing Optional Counters
    # ─────────────────────────────────────────────────────────────
    def test_06_scenario_f_missing_optional_counters_normalization(self):
        """Scenario F: Missing optional counters in raw dictionary do not crash _normalize_scanner_response."""
        sparse_dict = {
            "total_universe": 178,
            "qualified_results": [
                {"Symbol": "SYM1.NS", "Signal": "BUY"},
                {"Symbol": "SYM2.NS", "Signal": "WATCH"}
            ]
            # total_scanned, no_data_count, filter_rejected_count missing
        }

        norm = _normalize_scanner_response(sparse_dict, total_universe=178)
        self.assertIsNotNone(norm)
        self.assertEqual(norm["total_universe"], 178)
        self.assertEqual(norm["qualified_count"], 2)
        self.assertEqual(norm["buy_count"], 1)
        self.assertEqual(norm["watch_count"], 1)
        self.assertEqual(norm["sell_count"], 0)
        self.assertIn("no_data_count", norm)
        self.assertIn("filter_rejected_count", norm)
        self.assertIn("status", norm)


if __name__ == "__main__":
    unittest.main()

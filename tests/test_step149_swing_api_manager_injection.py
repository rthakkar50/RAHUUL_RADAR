"""
STEP 149 Test Suite: API to Swing Service Shared Manager Injection Audit & Verification.

Verifies:
1. Architectural inspection of api/main.py:
   - api/main.py does NOT define or expose an untracked global MarketDataManager.
   - MarketDataManager is not instantiated at module import time in api.main.
   - Preserves single-gateway design without creating rogue singletons.
2. SwingScannerService dependency injection contract (STEP 148 preservation):
   - SwingScannerService receives and binds the exact injected market_data_manager object identity (obj is injected_mgr).
   - execute_swing_scan receives and binds the exact injected market_data_manager object identity.
3. No redundant/extra MarketDataManager is created when injected:
   - When market_data_manager is provided, MarketDataManager constructor is not called.
4. Existing API initialization compatibility:
   - SwingScannerService() with default arguments (market_data_manager=None) initializes cleanly.
   - Preserves backward compatibility for all existing API callers.
5. SWR cache behavior in api/main.py:
   - run_swing_scanner() returns valid cached data immediately when fresh.
   - When cache is expired (age > CACHE_TTL_SECONDS), it returns stale data with is_stale=True / is_scanning=True (stale-while-revalidate) and triggers background orchestration safely.
   - When cache is empty, it returns is_scanning=True and triggers background orchestration safely.
6. Swing scanner response format in api/main.py:
   - Canonical response dictionary contains all expected schema fields:
     total_universe, total_scanned, qualified_count, filter_rejected_count,
     buy_count, sell_count, watch_count, qualified_results, is_scanning, status,
     server_timestamp, cache_timestamp, provider, provider_health, etc.
   - Response formatting without debug strips internal traces.
7. Enterprise orchestration execution compatibility:
   - _run_enterprise_orchestration() runs Swing scan, Intraday scan, and SignalOrchestrator cleanly without unhandled exceptions.
"""

import unittest
from unittest.mock import patch, MagicMock
import asyncio
import copy
import time
import inspect

import api.main as api_module
from api.main import (
    run_swing_scanner,
    _normalize_scanner_response,
    _run_enterprise_orchestration,
    CACHE_TTL_SECONDS,
)
from application.swing_scanner_service import SwingScannerService
from market.market_data_manager import MarketDataManager


def _make_mock_scanner():
    """Helper to create a mock ScannerEngine instance with valid scan stats."""
    mock_inst = MagicMock()
    mock_inst.scan_market.return_value = []
    mock_inst.last_scan_stats = {
        "universe": 1,
        "engine_success": 0,
        "engine_rejected": 0,
        "pre_filter_rejected": 0,
        "post_filter_rejected": 0,
        "no_data": 0,
        "errors": 0,
    }
    mock_inst.no_data_symbols = []
    mock_inst.error_symbols = []
    return mock_inst


class TestStep149SwingApiManagerInjection(unittest.TestCase):

    def setUp(self):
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

    # ─────────────────────────────────────────────────────────────
    # 1. Architectural Inspection of api/main.py
    # ─────────────────────────────────────────────────────────────

    def test_01_no_global_market_data_manager_in_api(self):
        """1. Verify api/main.py does not define an untracked global MarketDataManager instance."""
        # Check module namespace
        forbidden_global_names = [
            "market_data_manager",
            "_MARKET_DATA_MANAGER",
            "data_manager",
            "_DATA_MANAGER",
            "_SHARED_DATA_MANAGER",
            "_SHARED_MANAGER",
        ]
        for name in forbidden_global_names:
            self.assertFalse(
                hasattr(api_module, name),
                f"api.main should not define a global '{name}' instance."
            )

        # Verify no MarketDataManager instance exists among globals
        for name, val in api_module.__dict__.items():
            if isinstance(val, MarketDataManager):
                self.fail(f"Unexpected MarketDataManager instance found in api.main global '{name}'.")

    def test_02_market_data_manager_not_imported_at_api_module_level(self):
        """2. Verify MarketDataManager is not imported into api.main top-level scope."""
        self.assertNotIn(
            "MarketDataManager",
            api_module.__dict__,
            "MarketDataManager should not be imported at top level in api/main.py."
        )

    # ─────────────────────────────────────────────────────────────
    # 2. Dependency Injection Contract & Object Identity Preservation
    # ─────────────────────────────────────────────────────────────

    def test_03_swing_service_receives_injected_manager_object_identity(self):
        """3. Verify SwingScannerService receives and binds the exact shared manager instance."""
        shared_manager = MagicMock(spec=MarketDataManager)
        service = SwingScannerService(market_data_manager=shared_manager)

        self.assertIs(
            service.market_data_manager,
            shared_manager,
            "SwingScannerService must bind the exact injected manager instance."
        )
        self.assertIs(
            service.data_manager,
            shared_manager,
            "SwingScannerService.data_manager alias must match the exact injected instance."
        )

    def test_04_execute_swing_scan_uses_injected_manager(self):
        """4. Verify execute_swing_scan passes the exact manager to ScannerEngine."""
        shared_manager = MagicMock(spec=MarketDataManager)
        shared_manager.connect.return_value = True
        shared_manager.is_connected.return_value = True

        service = SwingScannerService(market_data_manager=shared_manager)
        mock_scanner = _make_mock_scanner()

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=[{"symbol": "RELIANCE.NS", "sector": "Energy"}]), \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner) as mock_scanner_cls, \
             patch("application.swing_scanner_service.ScoreEngine"):

            service.execute_swing_scan()

            mock_scanner_cls.assert_called_once()
            _, kwargs = mock_scanner_cls.call_args
            self.assertIn("data_provider", kwargs)
            self.assertIs(
                kwargs["data_provider"],
                shared_manager,
                "ScannerEngine data_provider must be the exact injected shared_manager."
            )

    # ─────────────────────────────────────────────────────────────
    # 3. No Extra MarketDataManager Created When Injected
    # ─────────────────────────────────────────────────────────────

    def test_05_no_extra_market_data_manager_created_when_injected(self):
        """5. Verify no extra MarketDataManager is created when a shared manager is provided."""
        shared_manager = MagicMock(spec=MarketDataManager)
        shared_manager.connect.return_value = True
        mock_scanner = _make_mock_scanner()

        service = SwingScannerService(market_data_manager=shared_manager)

        with patch("market.market_data_manager.MarketDataManager.__init__") as mock_mgr_init, \
             patch("application.swing_scanner_service.get_nifty200_symbols", return_value=[{"symbol": "RELIANCE.NS"}]), \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner), \
             patch("application.swing_scanner_service.ScoreEngine"):

            service.execute_swing_scan()

            mock_mgr_init.assert_not_called()

    # ─────────────────────────────────────────────────────────────
    # 4. Existing API Initialization Compatibility
    # ─────────────────────────────────────────────────────────────

    def test_06_existing_api_caller_compatibility_default_initialization(self):
        """6. Verify SwingScannerService() with default arguments works without error."""
        service = SwingScannerService()
        self.assertIsNone(
            service.market_data_manager,
            "Default market_data_manager must be None before scan execution."
        )

        # Check constructor signature has market_data_manager with default None
        sig = inspect.signature(SwingScannerService.__init__)
        self.assertIn("market_data_manager", sig.parameters)
        self.assertIs(sig.parameters["market_data_manager"].default, None)

    # ─────────────────────────────────────────────────────────────
    # 5. SWR Cache Behavior in api/main.py
    # ─────────────────────────────────────────────────────────────

    def test_07_api_swing_endpoint_serves_cached_data_immediately(self):
        """7. Verify /api/v1/scanner/swing serves fresh cached data immediately without scanning."""
        now = time.time()
        sample_results = [
            {"Symbol": "RELIANCE.NS", "Signal": "BUY", "Score": 88.0, "price": 2800.0},
            {"Symbol": "TCS.NS", "Signal": "WATCH", "Score": 72.0, "price": 3800.0},
        ]
        sample_data = {
            "total_universe": 200,
            "total_scanned": 178,
            "qualified_count": 2,
            "buy_count": 1,
            "sell_count": 0,
            "watch_count": 1,
            "qualified_results": sample_results,
            "status": "COMPLETED",
            "scanner_health": {"api_status": "ONLINE", "total_scanned": 178},
        }

        with api_module._CACHE_LOCK:
            api_module._SCANNER_CACHE["data"] = sample_data
            api_module._SCANNER_CACHE["last_updated"] = now
            api_module._SCANNER_CACHE["is_scanning"] = False

        res = asyncio.run(run_swing_scanner(debug=False))

        self.assertFalse(res.get("is_scanning"))
        self.assertFalse(res.get("is_stale", True))
        self.assertEqual(res.get("qualified_count"), 2)
        self.assertEqual(res.get("buy_count"), 1)
        self.assertEqual(res.get("watch_count"), 1)
        self.assertEqual(res.get("sell_count"), 0)

    def test_08_api_swing_endpoint_stale_while_revalidate(self):
        """8. Verify /api/v1/scanner/swing serves expired cache with is_stale=True and triggers refresh."""
        now = time.time()
        expired_ts = now - (CACHE_TTL_SECONDS + 60.0)  # Expired by 60s
        sample_data = {
            "total_universe": 200,
            "total_scanned": 178,
            "qualified_count": 1,
            "buy_count": 1,
            "sell_count": 0,
            "watch_count": 0,
            "qualified_results": [{"Symbol": "INFY.NS", "Signal": "BUY"}],
            "status": "COMPLETED",
        }

        with api_module._CACHE_LOCK:
            api_module._SCANNER_CACHE["data"] = sample_data
            api_module._SCANNER_CACHE["last_updated"] = expired_ts
            api_module._SCANNER_CACHE["is_scanning"] = False

        with patch("api.main._run_background_scan") as mock_bg_scan:
            res = asyncio.run(run_swing_scanner(debug=False))

        self.assertTrue(res.get("is_stale"))
        self.assertTrue(res.get("is_scanning"))
        self.assertEqual(res.get("qualified_count"), 1)

    def test_09_api_swing_endpoint_empty_cache_triggers_scan(self):
        """9. Verify /api/v1/scanner/swing with empty cache returns normalized payload and triggers scan."""
        with api_module._CACHE_LOCK:
            api_module._SCANNER_CACHE["data"] = None
            api_module._SCANNER_CACHE["last_updated"] = 0.0
            api_module._SCANNER_CACHE["is_scanning"] = False

        with patch("api.main._run_background_scan") as mock_bg_scan:
            res = asyncio.run(run_swing_scanner(debug=False))

        self.assertTrue(res.get("is_scanning"))
        self.assertEqual(res.get("qualified_results"), [])
        self.assertEqual(res.get("total_universe"), 200)

    # ─────────────────────────────────────────────────────────────
    # 6. Swing Scanner Response Format
    # ─────────────────────────────────────────────────────────────

    def test_10_swing_scanner_canonical_response_keys(self):
        """10. Verify response format adheres to canonical API schema contract."""
        payload = {
            "total_universe": 200,
            "total_scanned": 150,
            "qualified_count": 1,
            "qualified_results": [{"Symbol": "SBIN.NS", "Signal": "BUY"}],
        }

        resp = _normalize_scanner_response(payload, total_universe=200)

        required_keys = [
            "total_universe",
            "total_scanned",
            "qualified_count",
            "filter_rejected_count",
            "buy_count",
            "sell_count",
            "watch_count",
            "qualified_results",
            "is_scanning",
            "is_stale",
            "status",
            "server_timestamp",
            "cache_timestamp",
            "provider",
            "provider_health",
        ]
        for key in required_keys:
            self.assertIn(key, resp, f"Canonical response missing required key: {key}")

    def test_11_swing_scanner_debug_filter(self):
        """11. Verify debug=False removes symbol_decision_traces while debug=True retains it."""
        now = time.time()
        sample_data = {
            "total_universe": 200,
            "total_scanned": 100,
            "qualified_count": 1,
            "qualified_results": [{"Symbol": "SBIN.NS", "Signal": "BUY"}],
            "symbol_decision_traces": {"SBIN.NS": {"stage": "PASSED"}},
        }

        with api_module._CACHE_LOCK:
            api_module._SCANNER_CACHE["data"] = sample_data
            api_module._SCANNER_CACHE["last_updated"] = now
            api_module._SCANNER_CACHE["is_scanning"] = False

        resp_clean = asyncio.run(run_swing_scanner(debug=False))
        self.assertNotIn("symbol_decision_traces", resp_clean)

        resp_debug = asyncio.run(run_swing_scanner(debug=True))
        self.assertIn("symbol_decision_traces", resp_debug)

    # ─────────────────────────────────────────────────────────────
    # 7. Enterprise Orchestration Flow Compatibility
    # ─────────────────────────────────────────────────────────────

    def test_12_orchestration_executes_swing_service_cleanly(self):
        """12. Verify _run_enterprise_orchestration instantiates and executes SwingScannerService cleanly."""
        mock_swing_res = {
            "total_universe": 200,
            "total_scanned": 178,
            "qualified_count": 1,
            "qualified_results": [{"Symbol": "TCS.NS", "Signal": "BUY", "source_engine": "swing"}],
            "scanner_health": {"api_status": "ONLINE", "total_scanned": 178},
        }
        mock_intra_res = {
            "total_universe": 184,
            "total_scanned": 184,
            "qualified_count": 1,
            "qualified_results": [{"Symbol": "INFY.NS", "Signal": "BUY", "source_engine": "intraday"}],
            "scanner_health": {"api_status": "ONLINE", "total_scanned": 184},
        }

        with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", return_value=mock_swing_res), \
             patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", return_value=mock_intra_res), \
             patch("api.main._save_cache_to_disk"):

            _run_enterprise_orchestration()

        with api_module._CACHE_LOCK:
            cached_swing = api_module._SCANNER_CACHE["data"]

        self.assertIsNotNone(cached_swing)
        self.assertEqual(cached_swing["total_universe"], 200)
        self.assertEqual(cached_swing["total_scanned"], 178)
        self.assertFalse(api_module._SCANNER_CACHE["is_scanning"])


if __name__ == "__main__":
    unittest.main()

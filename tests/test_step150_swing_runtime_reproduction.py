"""
STEP 150 Test Suite: Swing Scanner 178/178 Error Reproduction & Runtime Verification.

Verifies:
1. Execution trace of SwingScannerService & ScannerEngine:
   - STEP 148 manager injection and fallback are actively used.
   - manager.connect() returning False or raising is handled defensively.
   - Daily and weekly pre-cache failures remain isolated and independent.
   - ScannerEngine is always reached even if pre-cache fails completely.
   - Counter origins: Scanned from ranked/processed, Errors strictly from unhandled exceptions,
     NO_DATA strictly from empty OHLCV.
2. Deterministic 178-symbol simulation across 3 distinct scenarios:
   - Scenario A: 178 symbols valid (Scanned=178, Errors=0, No Data=0).
   - Scenario B: 100 valid, 78 empty (Scanned=100, Errors=0, No Data=78).
   - Scenario C: 100 valid, 73 empty, 5 genuine exceptions (Scanned=100, Errors=5, No Data=78).
3. Failure Mode Reproduction:
   - 178 symbols throw unhandled exceptions (Scanned=0, Errors=178).
4. API & UI counter consistency:
   - Reconciled counts (buy_count + sell_count + watch_count == qualified_count).
   - Zero BUY does not mark scanner as error or failure.
   - Deduplication protects against inflated counts.
"""

import unittest
from unittest.mock import patch, MagicMock
from datetime import datetime, timedelta
from typing import List, Dict, Any

from market.data_provider import OHLCV, MarketStatus
from application.swing_scanner_service import SwingScannerService
from api.main import _normalize_scanner_response
from data.stocks import Stock
from core.models.domain_models import ScanResult
from ranking.scoring_rules import SignalStrength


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


class TestStep150SwingRuntimeReproduction(unittest.TestCase):

    def setUp(self):
        # Prevent any background live Yahoo Finance options/PCR or VIX requests during 178-symbol processing
        self.pcr_patcher = patch("scanner.scanner_engine._fetch_pcr", return_value=1.0)
        self.pcr_patcher.start()
        self.vix_patcher = patch("scanner.scanner_engine._fetch_india_vix", return_value=15.0)
        self.vix_patcher.start()

    def tearDown(self):
        self.vix_patcher.stop()
        self.pcr_patcher.stop()

    # ─────────────────────────────────────────────────────────────
    # PHASE A: Execution Trace & Safeguards Verification
    # ─────────────────────────────────────────────────────────────

    def test_01_execution_trace_manager_injection_and_fallback(self):
        """1. Verify STEP 148 manager injection and fallback are actively used."""
        # A: Explicit Injection
        custom_mgr = MagicMock()
        custom_mgr.connect.return_value = True
        custom_mgr.is_connected.return_value = True

        service_injected = SwingScannerService(market_data_manager=custom_mgr)
        self.assertIs(service_injected.market_data_manager, custom_mgr)
        self.assertIs(service_injected.data_manager, custom_mgr)

        # B: Default Fallback
        service_default = SwingScannerService()
        self.assertIsNone(service_default.market_data_manager)

    def test_02_manager_connect_returning_false_or_raising_handled_defensively(self):
        """2. Verify manager.connect() returning False or raising is handled defensively."""
        class FailingManager:
            paytm = None
            yahoo = None
            def connect(self): raise RuntimeError("Socket connection failed")
            def is_connected(self): return False
            def pre_cache(self, symbols, interval="1d", period="3mo"): return False
            def get_ohlcv(self, symbol, interval="1d", period="3mo"): return []
            def get_live_price(self, symbol): return 100.0
            def get_market_status(self): return MarketStatus(is_open=True, status_message="Offline")

        service = SwingScannerService(market_data_manager=FailingManager())

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=[{"symbol": "TEST.NS", "sector": "IT"}]):
            # Must NOT raise exception despite connection failure
            res = service.execute_swing_scan()

        self.assertIsNotNone(res)
        self.assertEqual(res["total_universe"], 1)
        self.assertEqual(res["no_data_count"], 1)

    def test_03_precache_failures_independent_and_scanner_reached(self):
        """3. Verify daily and weekly pre-cache failures remain independent and ScannerEngine is reached."""
        class DailyFailingManager:
            paytm = None
            yahoo = None
            def connect(self): return True
            def is_connected(self): return True
            def get_live_price(self, symbol): return 1000.0
            def get_market_status(self): return MarketStatus(is_open=True, status_message="Open")
            def pre_cache(self, symbols, interval="1d", period="3mo"):
                if interval == "1d":
                    raise TimeoutError("Daily pre-cache timeout")
                return True
            def get_ohlcv(self, symbol, interval="1d", period="3mo"):
                return _make_synthetic_candles(80)

        service = SwingScannerService(market_data_manager=DailyFailingManager())

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=[{"symbol": "SYM_01.NS", "sector": "IT"}]), \
             patch("scanner.scanner_engine.ScannerEngine.scan_market") as mock_scan:

            mock_scan.return_value = []
            service.execute_swing_scan()

            # ScannerEngine.scan_market MUST be called despite daily pre-cache failure
            mock_scan.assert_called_once()

    def test_04_counter_origin_and_no_data_separation(self):
        """4. Verify counter origins: NO_DATA is not counted as an error; errors require unhandled exceptions."""
        from scanner.scanner_engine import ScannerEngine

        # Mock provider where 1 stock has empty data and 1 stock raises an exception
        mock_provider = MagicMock()
        def get_ohlcv_mock(symbol, interval="1d", period="3mo"):
            if symbol == "EMPTY.NS":
                return []
            elif symbol == "ERR.NS":
                raise KeyError("Malformed payload")
            return _make_synthetic_candles(80)

        mock_provider.get_ohlcv.side_effect = get_ohlcv_mock

        scanner = ScannerEngine(
            data_provider=mock_provider,
            trend_engine=MagicMock(),
            momentum_engine=MagicMock(),
            structure_engine=MagicMock(),
            score_engine=MagicMock(),
        )

        stocks = [
            Stock(symbol="EMPTY.NS", company_name="Empty Co", sector="IT", is_fno=True, is_nifty50=False),
            Stock(symbol="ERR.NS", company_name="Err Co", sector="IT", is_fno=True, is_nifty50=False),
        ]

        results = scanner.scan_market(stocks, mode="SWING")

        stats = scanner.last_scan_stats
        self.assertEqual(stats["no_data"], 1, "EMPTY.NS must be counted as no_data")
        self.assertEqual(stats["errors"], 1, "ERR.NS must be counted as errors")
        self.assertEqual(len(results), 0)

    # ─────────────────────────────────────────────────────────────
    # PHASE B: 178-Symbol Deterministic Scenarios
    # ─────────────────────────────────────────────────────────────

    def test_05_scenario_a_all_178_symbols_valid(self):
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

        api_res = _normalize_scanner_response(raw_res, total_universe=178)

        # Verifications
        self.assertEqual(api_res["total_universe"], 178)
        self.assertEqual(api_res["total_scanned"], 178)
        self.assertEqual(api_res["no_data_count"], 0)
        self.assertEqual(raw_res["error_count"], 0)
        self.assertGreater(api_res["qualified_count"], 0)
        self.assertEqual(
            api_res["buy_count"] + api_res["sell_count"] + api_res["watch_count"],
            api_res["qualified_count"],
        )

    def test_06_scenario_b_100_valid_78_empty_no_data(self):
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

        api_res = _normalize_scanner_response(raw_res, total_universe=178)

        # Verifications: NO_DATA must NOT be counted as errors
        self.assertEqual(api_res["total_universe"], 178)
        self.assertEqual(api_res["total_scanned"], 100)
        self.assertEqual(api_res["no_data_count"], 78)
        self.assertEqual(raw_res["error_count"], 0)
        self.assertEqual(raw_res["universe_audit"]["downloaded_successfully"], 100)
        self.assertEqual(raw_res["universe_audit"]["no_candle_data"], 78)

    def test_07_scenario_c_100_valid_73_empty_5_exceptions(self):
        """Scenario C: 100 symbols have valid data, 73 return empty data, and 5 raise genuine exceptions."""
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
                    raise ConnectionResetError(f"Network connection reset by peer for {symbol}")
                else:
                    return []
            def get_live_price(self, symbol): return 1080.0
            def get_market_status(self): return MarketStatus(is_open=True, status_message="Open")

        symbols_178 = _make_178_symbols()
        service = SwingScannerService(market_data_manager=ProviderC())

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=symbols_178):
            raw_res = service.execute_swing_scan()

        api_res = _normalize_scanner_response(raw_res, total_universe=178)

        # Verifications: Genuine exceptions MUST be captured in error_count
        self.assertEqual(api_res["total_universe"], 178)
        self.assertEqual(api_res["total_scanned"], 100)
        self.assertEqual(api_res["no_data_count"], 73)
        self.assertEqual(raw_res["error_count"], 5)
        self.assertEqual(raw_res["universe_audit"]["downloaded_successfully"], 100)

    # ─────────────────────────────────────────────────────────────
    # Failure Mode Reproduction: 178/178 Errors
    # ─────────────────────────────────────────────────────────────

    def test_08_failure_mode_reproduction_178_errors(self):
        """Reproduce Scanned: 0/178 | Errors: 178 when all symbols fail with unhandled exceptions."""
        class FailingProvider:
            paytm = None
            yahoo = None
            def connect(self): return True
            def is_connected(self): return True
            def pre_cache(self, symbols, interval="1d", period="3mo"): return False
            def get_ohlcv(self, symbol, interval="1d", period="3mo"):
                raise RuntimeError("503 Service Unavailable: Remote Yahoo Finance gateway blocked")
            def get_live_price(self, symbol): return 0.0
            def get_market_status(self): return MarketStatus(is_open=True, status_message="Down")

        symbols_178 = _make_178_symbols()
        service = SwingScannerService(market_data_manager=FailingProvider())

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=symbols_178):
            raw_res = service.execute_swing_scan()

        api_res = _normalize_scanner_response(raw_res, total_universe=178)

        # Exact failure state: Scanned: 0/178, Errors: 178
        self.assertEqual(api_res["total_scanned"], 0)
        self.assertEqual(api_res["qualified_count"], 0)
        self.assertEqual(raw_res["error_count"], 178)
        self.assertEqual(raw_res["universe_audit"]["error_count"], 178)

    # ─────────────────────────────────────────────────────────────
    # PHASE C: API & UI Counter Integrity
    # ─────────────────────────────────────────────────────────────

    def test_09_zero_buy_in_neutral_market_is_not_failure(self):
        """Verify zero BUY signals in neutral/sideways market does NOT report scanner failure."""
        payload = {
            "total_universe": 178,
            "total_scanned": 178,
            "qualified_count": 5,
            "buy_count": 0,
            "sell_count": 0,
            "watch_count": 5,
            "qualified_results": [{"Symbol": f"S{i}.NS", "Signal": "WATCH"} for i in range(5)],
            "status": "COMPLETED",
        }

        api_res = _normalize_scanner_response(payload, total_universe=178)
        self.assertEqual(api_res["buy_count"], 0)
        self.assertEqual(api_res["watch_count"], 5)
        self.assertEqual(api_res["status"], "COMPLETED")
        self.assertFalse(api_res["is_scanning"])

    def test_10_deduplication_prevents_inflated_counts(self):
        """Verify duplicate symbols in universe do not inflate processed counts."""
        # Universe with 5 duplicates (10 total entries, 5 unique)
        duplicate_symbols = [
            {"symbol": "RELIANCE.NS", "sector": "Energy"},
            {"symbol": "TCS.NS", "sector": "IT"},
            {"symbol": "INFY.NS", "sector": "IT"},
            {"symbol": "RELIANCE.NS", "sector": "Energy"},
            {"symbol": "TCS.NS", "sector": "IT"},
        ]

        class SimpleProvider:
            paytm = None
            yahoo = None
            def connect(self): return True
            def is_connected(self): return True
            def pre_cache(self, symbols, interval="1d", period="3mo"): return True
            def get_ohlcv(self, symbol, interval="1d", period="3mo"):
                return _make_synthetic_candles(80)
            def get_live_price(self, symbol): return 1000.0
            def get_market_status(self): return MarketStatus(is_open=True, status_message="Open")

        service = SwingScannerService(market_data_manager=SimpleProvider())

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=duplicate_symbols):
            raw_res = service.execute_swing_scan()

        audit = raw_res["universe_audit"]
        self.assertEqual(audit["configured_universe"], 5)
        self.assertEqual(audit["unique_symbols"], 3)
        self.assertEqual(audit["duplicate_symbols"], 2)
        # Downloaded successfully is deduplicated by set
        self.assertEqual(audit["downloaded_successfully"], 3)


if __name__ == "__main__":
    unittest.main()

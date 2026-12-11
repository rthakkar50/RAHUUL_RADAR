"""
tests/test_step148_swing_dependency_injection.py

STEP 148 test suite:
Verification of Swing Scanner optional dependency injection, safe independent pre-cache
fallback, stale-cache preservation, instance identity, and backward compatibility.

Tests:
1. Existing default construction still creates a manager when none is injected.
2. Injected MarketDataManager is reused without creating a new manager.
3. Exact same manager instance is passed through to the existing scanner data-provider wrapper.
4. Daily pre-cache uses the injected manager.
5. Weekly pre-cache uses the injected manager.
6. Daily pre-cache failure does not suppress an independent weekly pre-cache attempt.
7. Weekly pre-cache failure does not prevent scan continuation where safe.
8. Transient connection failure is handled according to the actual supported manager contract.
9. Valid cached historical data remains available after a refresh failure.
10. Original stale-cache timestamp is preserved.
11. No fabricated OHLCV data is created when cache and provider both have no usable data.
12. Genuine processing errors are not silently converted into NO_DATA.
13. Existing Swing signal outputs remain unchanged for equivalent inputs.
14. Existing external function/constructor calls continue working without injected arguments.
"""

import unittest
from unittest.mock import patch, MagicMock, call
import time
from datetime import datetime, timedelta
from typing import List, Dict, Any
import pandas as pd

from application.swing_scanner_service import SwingScannerService
from market.market_data_manager import MarketDataManager
from market.yahoo_provider import YahooFinanceProvider
from market.data_provider import OHLCV
from data.stocks import Stock
from scanner.scanner_engine import ScannerEngine
from core.models.domain_models import ScanResult
from ranking.scoring_rules import SignalStrength


def _create_synthetic_candles(count: int = 50, base_price: float = 100.0) -> List[OHLCV]:
    """Generates synthetic OHLCV candles."""
    candles = []
    base_time = datetime(2025, 1, 1, 9, 15)
    for i in range(count):
        ts = base_time + timedelta(days=i)
        p = base_price + i * 0.5
        candles.append(OHLCV(
            timestamp=ts,
            open=p,
            high=p + 2.0,
            low=p - 2.0,
            close=p + 1.0,
            volume=50000 + i * 100
        ))
    return candles


def _make_mock_scanner():
    """Helper to create a mock ScannerEngine instance with valid scan stats."""
    mock_inst = MagicMock()
    mock_inst.scan_market.return_value = []
    mock_inst.last_scan_stats = {
        "universe": 1,
        "engine_success": 0,
        "no_data": 0,
        "errors": 0,
        "excluded": 0
    }
    return mock_inst


class TestStep148SwingDependencyInjection(unittest.TestCase):
    """Test suite for STEP 148 Swing Scanner dependency injection and pre-cache fallback."""

    def test_01_default_construction_creates_manager_when_none_injected(self):
        """1. Existing default construction still creates a manager when none is injected."""
        service = SwingScannerService()
        self.assertIsNone(service.market_data_manager)

        mock_stocks = [{"symbol": "RELIANCE.NS", "sector": "Energy", "company_name": "Reliance"}]
        mock_scanner = _make_mock_scanner()

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=mock_stocks), \
             patch("application.swing_scanner_service.MarketDataManager") as mock_mgr_cls, \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner):
            
            mock_mgr_inst = MagicMock(spec=MarketDataManager)
            mock_mgr_cls.return_value = mock_mgr_inst

            service.execute_swing_scan()

            mock_mgr_cls.assert_called_once()
            self.assertIs(service.market_data_manager, mock_mgr_inst)

    def test_02_injected_manager_reused_without_creating_new(self):
        """2. Injected MarketDataManager is reused without creating a new manager."""
        injected_mgr = MagicMock(spec=MarketDataManager)
        service = SwingScannerService(market_data_manager=injected_mgr)
        self.assertIs(service.market_data_manager, injected_mgr)

        mock_stocks = [{"symbol": "TCS.NS", "sector": "IT", "company_name": "TCS"}]
        mock_scanner = _make_mock_scanner()

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=mock_stocks), \
             patch("application.swing_scanner_service.MarketDataManager") as mock_mgr_cls, \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner):

            service.execute_swing_scan()

            # MarketDataManager constructor must NOT be called when manager is injected
            mock_mgr_cls.assert_not_called()
            self.assertIs(service.market_data_manager, injected_mgr)

    def test_03_same_manager_instance_passed_to_scanner_data_provider(self):
        """3. Exact same manager instance is passed through to the existing scanner data-provider wrapper."""
        injected_mgr = MagicMock(spec=MarketDataManager)
        service = SwingScannerService(market_data_manager=injected_mgr)

        mock_stocks = [{"symbol": "INFY.NS", "sector": "IT", "company_name": "Infosys"}]
        mock_scanner = _make_mock_scanner()

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=mock_stocks), \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner) as mock_scanner_cls:

            service.execute_swing_scan()

            mock_scanner_cls.assert_called_once()
            _, kwargs = mock_scanner_cls.call_args
            self.assertIs(kwargs["data_provider"], injected_mgr)

    def test_04_daily_pre_cache_uses_injected_manager(self):
        """4. Daily pre-cache uses the injected manager."""
        injected_mgr = MagicMock(spec=MarketDataManager)
        service = SwingScannerService(market_data_manager=injected_mgr)

        mock_stocks = [{"symbol": "HDFCBANK.NS", "sector": "Banking", "company_name": "HDFC Bank"}]
        mock_scanner = _make_mock_scanner()

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=mock_stocks), \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner):

            service.execute_swing_scan()

            # Verify pre_cache was called on the injected manager for 1d/3mo
            injected_mgr.pre_cache.assert_any_call(["HDFCBANK.NS"], interval="1d", period="3mo")

    def test_05_weekly_pre_cache_uses_injected_manager(self):
        """5. Weekly pre-cache uses the injected manager."""
        injected_mgr = MagicMock(spec=MarketDataManager)
        service = SwingScannerService(market_data_manager=injected_mgr)

        mock_stocks = [{"symbol": "ICICIBANK.NS", "sector": "Banking", "company_name": "ICICI Bank"}]
        mock_scanner = _make_mock_scanner()

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=mock_stocks), \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner):

            service.execute_swing_scan()

            # Verify pre_cache was called on the injected manager for 1wk/1y
            injected_mgr.pre_cache.assert_any_call(["ICICIBANK.NS"], interval="1wk", period="1y")

    def test_06_daily_pre_cache_failure_does_not_suppress_weekly_pre_cache(self):
        """6. Daily pre-cache failure does not suppress an independent weekly pre-cache attempt."""
        injected_mgr = MagicMock(spec=MarketDataManager)
        
        # Daily fails, weekly succeeds
        def mock_pre_cache(symbols, interval="1d", period="3mo"):
            if interval == "1d":
                raise RuntimeError("Simulated daily pre-cache network failure")
            return True

        injected_mgr.pre_cache.side_effect = mock_pre_cache
        service = SwingScannerService(market_data_manager=injected_mgr)

        mock_stocks = [{"symbol": "SBIN.NS", "sector": "Banking", "company_name": "SBI"}]
        mock_scanner = _make_mock_scanner()

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=mock_stocks), \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner):

            # Scan should NOT crash despite daily pre-cache exception
            service.execute_swing_scan()

            # Weekly pre-cache MUST have been attempted despite daily failure
            injected_mgr.pre_cache.assert_any_call(["SBIN.NS"], interval="1wk", period="1y")

    def test_07_weekly_pre_cache_failure_does_not_prevent_scan_continuation(self):
        """7. Weekly pre-cache failure does not prevent scan continuation where safe."""
        injected_mgr = MagicMock(spec=MarketDataManager)
        
        # Daily succeeds, weekly fails
        def mock_pre_cache(symbols, interval="1d", period="3mo"):
            if interval == "1wk":
                raise RuntimeError("Simulated weekly pre-cache timeout")
            return True

        injected_mgr.pre_cache.side_effect = mock_pre_cache
        service = SwingScannerService(market_data_manager=injected_mgr)

        mock_stocks = [{"symbol": "WIPRO.NS", "sector": "IT", "company_name": "Wipro"}]
        mock_scanner = _make_mock_scanner()

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=mock_stocks), \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner):

            # Scan execution must proceed and call scan_market
            service.execute_swing_scan()

            mock_scanner.scan_market.assert_called_once()

    def test_08_transient_connection_failure_handled_safely(self):
        """8. Transient connection failure is handled according to the actual supported manager contract."""
        injected_mgr = MagicMock(spec=MarketDataManager)
        injected_mgr.connect.side_effect = ConnectionError("Transient network unreachable during connect()")

        service = SwingScannerService(market_data_manager=injected_mgr)

        mock_stocks = [{"symbol": "LT.NS", "sector": "Construction", "company_name": "L&T"}]
        mock_scanner = _make_mock_scanner()

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=mock_stocks), \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner):

            # Connection exception must be logged and handled gracefully, not crash the service
            service.execute_swing_scan()
            mock_scanner.scan_market.assert_called_once()

    def test_09_valid_cached_historical_data_remains_available_after_refresh_failure(self):
        """9. Valid cached historical data remains available after a refresh failure."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()
        provider._negative_cache.clear()

        # Seed cache with valid expired data
        test_key = "RELIANCE.NS_1d_3mo"
        original_ts = time.time() - 3600  # 1 hour old (expired with ttl=300)
        cached_candles = _create_synthetic_candles(count=60, base_price=2500.0)
        provider._cache[test_key] = {
            "timestamp": original_ts,
            "data": cached_candles
        }

        # Simulate network failure during refresh via yfinance.Ticker
        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = RuntimeError("Yahoo HTTP 500")
            mock_ticker.return_value = mock_inst

            result = provider.get_ohlcv("RELIANCE.NS", interval="1d", period="3mo")

            # Must return the retained valid cached data as fallback
            self.assertIsNotNone(result)
            self.assertEqual(len(result), 60)
            self.assertEqual(result[0].close, cached_candles[0].close)

    def test_10_original_stale_cache_timestamp_preserved(self):
        """10. Original stale-cache timestamp is preserved."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()

        test_key = "TCS.NS_1d_3mo"
        original_ts = 1700000000.0  # Fixed historical timestamp
        cached_candles = _create_synthetic_candles(count=40, base_price=3500.0)
        provider._cache[test_key] = {
            "timestamp": original_ts,
            "data": cached_candles
        }

        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = RuntimeError("Network Timeout")
            mock_ticker.return_value = mock_inst

            _ = provider.get_ohlcv("TCS.NS", interval="1d", period="3mo")

            # Timestamp must NOT be bumped to current time
            self.assertEqual(provider._cache[test_key]["timestamp"], original_ts)

    def test_11_no_fabricated_ohlcv_data_when_no_data(self):
        """11. No fabricated OHLCV data is created when cache and provider both have no usable data."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()
        provider._negative_cache.clear()

        # Both cache and network return empty DataFrame
        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.return_value = pd.DataFrame()
            mock_ticker.return_value = mock_inst

            result = provider.get_ohlcv("UNKNOWN.NS", interval="1d", period="3mo")
            self.assertEqual(result, [])

    def test_12_genuine_processing_errors_not_converted_to_no_data(self):
        """12. Genuine processing errors are not silently converted into NO_DATA."""
        mock_provider = MagicMock()
        mock_provider.get_ohlcv.side_effect = ZeroDivisionError("Math error in custom provider")

        scanner = ScannerEngine(
            data_provider=mock_provider,
            trend_engine=MagicMock(),
            momentum_engine=MagicMock(),
            structure_engine=MagicMock(),
            score_engine=MagicMock()
        )

        stock = Stock(symbol="ERROR_SYM.NS", company_name="Err Co", sector="IT", is_fno=True, is_nifty50=False)
        results = scanner.scan_market([stock], mode="SWING")

        # Must be captured as ERROR, not NO_DATA
        self.assertEqual(len(results), 0)  # Ranked pool is empty
        stats = scanner.last_scan_stats
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["no_data"], 0)

    def test_13_existing_swing_signal_outputs_unchanged(self):
        """13. Existing Swing signal outputs remain unchanged for equivalent inputs."""
        service = SwingScannerService()
        service.config.swing_signal_mode = "Balanced"

        mock_pipeline_res = {
            "recommended_entry": 500.0,
            "stop_loss": 480.0,
            "target_1": 540.0,
            "risk_reward": 2.0,
            "calibrated_confidence": 80.0,
            "status": "APPROVED",
            "score": 85.0
        }

        mock_stock_res = ScanResult(
            symbol="TEST_SYM.NS",
            company_name="Test Company",
            sector="Technology",
            trend_direction="BULLISH",
            trend_score=80.0,
            momentum_score=80.0,
            structure_score=80.0,
            volume_score=80.0,
            volatility_score=0.0,
            relative_strength_score=80.0,
            risk_score=20.0,
            mtf_score=10.0,
            total_score=85.0,
            price=500.0,
            volume=100000,
            signal=SignalStrength.BUY,
            timestamp=datetime.now(),
            breakdown_detail={"structure": {}, "atr": 5.0},
            status="RANKED"
        )

        mock_scanner = _make_mock_scanner()
        mock_scanner.scan_market.return_value = [mock_stock_res]

        with patch("application.swing_scanner_service.get_nifty200_symbols") as mock_syms, \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner), \
             patch("core.master_signal_pipeline.MasterSignalPipeline.run", return_value=mock_pipeline_res):
            
            mock_syms.return_value = [{"symbol": "TEST_SYM.NS", "sector": "Technology", "company_name": "Test Company"}]
            output = service.execute_swing_scan()

            self.assertEqual(output["total_universe"], 1)
            self.assertEqual(output["total_scanned"], 1)
            self.assertGreaterEqual(output["qualified_count"], 1)
            qualified = output["qualified_results"][0]
            self.assertEqual(qualified["Symbol"], "TEST_SYM.NS")
            self.assertEqual(qualified["Signal"], "BUY")

    def test_14_existing_external_calls_continue_working_without_args(self):
        """14. Existing external function/constructor calls continue working without injected arguments."""
        # Test 1: Service constructor without args
        service = SwingScannerService()
        self.assertIsNotNone(service)

        # Test 2: execute_swing_scan() without args
        mock_stocks = [{"symbol": "INFY.NS", "sector": "IT", "company_name": "Infosys"}]
        mock_scanner = _make_mock_scanner()

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=mock_stocks), \
             patch("application.swing_scanner_service.MarketDataManager") as mock_mgr_cls, \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner):
            
            mock_mgr_inst = MagicMock(spec=MarketDataManager)
            mock_mgr_cls.return_value = mock_mgr_inst

            output = service.execute_swing_scan()
            self.assertIn("total_universe", output)
            self.assertIn("total_scanned", output)
            self.assertIn("qualified_results", output)

    def test_15_forwards_exact_self_config_to_market_data_manager(self):
        """15. SwingScannerService forwards its exact self.config object into MarketDataManager."""
        service = SwingScannerService()
        mock_stocks = [{"symbol": "RELIANCE.NS", "sector": "Energy", "company_name": "Reliance"}]
        mock_scanner = _make_mock_scanner()

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=mock_stocks), \
             patch("application.swing_scanner_service.MarketDataManager") as mock_mgr_cls, \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner):
            mock_mgr_inst = MagicMock(spec=MarketDataManager)
            mock_mgr_inst.market_provider = "angel"
            mock_mgr_inst.paytm = None
            mock_mgr_inst.angel = MagicMock()
            mock_mgr_inst.angel.stats = {"total_requests": 0, "success": 0, "failure": 0, "rate_limit_hits": 0, "cache_hits": 0, "cache_misses": 0}
            mock_mgr_inst.ohlcv_provenance_by_key = {}
            mock_mgr_cls.return_value = mock_mgr_inst

            service.execute_swing_scan()
            mock_mgr_cls.assert_called_once_with(config=service.config)

    def test_16_angel_provider_statistics_and_daily_weekly_provenance(self):
        """16. Angel telemetry reports daily/weekly provenance, empty no-data, verified_open=False, and zero false fallback."""
        service = SwingScannerService()
        mock_stocks = [{"symbol": "RELIANCE.NS", "sector": "Energy", "company_name": "Reliance"}]
        mock_scanner = _make_mock_scanner()

        injected_mgr = MagicMock(spec=MarketDataManager)
        injected_mgr.market_provider = "angel"
        injected_mgr.yahoo = MagicMock()
        injected_mgr.yahoo.stats = {"total_requests": 0, "success": 0, "failure": 0, "timeout": 0, "cache_hits": 0, "cache_misses": 0, "total_latency_ms": 0.0, "average_latency_ms": 0.0}
        injected_mgr.paytm = None
        injected_mgr.angel = MagicMock()
        injected_mgr.angel.stats = {"total_requests": 2, "success": 1, "failure": 1, "rate_limit_hits": 0, "cache_hits": 0, "cache_misses": 0}
        injected_mgr.ohlcv_provenance_by_key = {
            ("RELIANCE.NS", "1d"): {
                "symbol": "RELIANCE.NS",
                "canonical_symbol": "RELIANCE.NS",
                "interval": "1d",
                "provider": "AngelOne",
                "fallback_used": False,
                "candle_count": 35,
                "newest_candle_timestamp": "2026-12-09T00:00:00",
                "candle_timestamp_type": None,
            },
            ("RELIANCE.NS", "1wk"): {
                "symbol": "RELIANCE.NS",
                "canonical_symbol": "RELIANCE.NS",
                "interval": "1wk",
                "provider": "AngelOne",
                "fallback_used": False,
                "candle_count": 0,
                "newest_candle_timestamp": None,
                "candle_timestamp_type": None,
            },
        }

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=mock_stocks), \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner):
            output = service.execute_swing_scan(market_data_manager=injected_mgr)

        stats = output["provider_statistics"]
        self.assertEqual(stats["active_provider"], "angel")
        self.assertEqual(stats["paytm"]["fallback_count"], 0)
        angel = stats["angel"]
        self.assertEqual(angel["fallback_count"], 0)
        self.assertEqual(angel["provenance_count"], 2)
        self.assertEqual(angel["daily_count"], 1)
        self.assertEqual(angel["weekly_count"], 1)
        self.assertEqual(angel["empty_count"], 1)
        self.assertFalse(angel["verified_open"])
        self.assertEqual(angel["provenance"]["RELIANCE.NS:1d"]["status"], "OK")
        self.assertFalse(angel["provenance"]["RELIANCE.NS:1d"]["verified_open"])
        self.assertEqual(angel["provenance"]["RELIANCE.NS:1wk"]["status"], "NO_DATA")

    def test_17_paytm_missing_fallback_count_preserved_for_non_angel_mode(self):
        """17. Existing Paytm/Yahoo fallback_count semantics remain unchanged when market_provider is not angel."""
        service = SwingScannerService()
        mock_stocks = [{"symbol": "TCS.NS", "sector": "IT", "company_name": "TCS"}]
        mock_scanner = _make_mock_scanner()

        injected_mgr = MagicMock(spec=MarketDataManager)
        injected_mgr.market_provider = "paytm"
        injected_mgr.yahoo = MagicMock()
        injected_mgr.yahoo.stats = {"total_requests": 1, "success": 1, "failure": 0, "timeout": 0, "cache_hits": 0, "cache_misses": 0, "total_latency_ms": 10.0, "average_latency_ms": 10.0}
        injected_mgr.paytm = None
        injected_mgr.angel = None
        injected_mgr.ohlcv_provenance_by_key = {}

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=mock_stocks), \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner):
            output = service.execute_swing_scan(market_data_manager=injected_mgr)

        stats = output["provider_statistics"]
        self.assertEqual(stats["active_provider"], "paytm")
        self.assertEqual(stats["paytm"]["fallback_count"], 1)


if __name__ == "__main__":
    unittest.main()

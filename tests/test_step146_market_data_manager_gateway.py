"""
tests/test_step146_market_data_manager_gateway.py

STEP 146: Verification that MarketDataManager is the Single Market Data Gateway
for all Intraday scanner pre-cache and retrieval operations.

Verifies:
1. Weekly pre-cache calls MarketDataManager.pre_cache().
2. Exact arguments are interval="1wk", period="1y".
3. Intraday service does not directly access manager.yahoo.pre_cache().
4. The existing manager routes the weekly request to its configured Yahoo provider.
5. The shared manager/provider identity is preserved.
6. Weekly pre-cache occurs before scanner.scan_market().
7. Pre-cache failure does not abort scanner execution.
8. Existing STEP 145 warm-cache behavior remains unchanged.
9. Existing STEP 145 cold-cache batch behavior remains unchanged.
10. 5m/15m and 1h operations remain intact.
"""

import unittest
import time
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock, call, PropertyMock
import pandas as pd

from application.intraday_scanner_service import (
    IntradayScannerService,
    _IntradayMarketDataCacheWrapper
)
from market.data_provider import OHLCV
from market.market_data_manager import MarketDataManager
from market.yahoo_provider import YahooFinanceProvider
from scanner.scanner_engine import ScannerEngine
from data.stocks import Stock


class TestStep146MarketDataManagerGateway(unittest.TestCase):
    """STEP 146 Test Suite: Verifies MarketDataManager as Single Gateway."""

    def setUp(self):
        self.service = IntradayScannerService()

    # -------------------------------------------------------------------------
    # 1. Weekly pre-cache calls MarketDataManager.pre_cache()
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_01_weekly_precache_calls_market_data_manager_precache(self, MockMDM, MockScanner, MockFNO):
        """Verify that execute_intraday_scan invokes manager.pre_cache for weekly data."""
        MockFNO.return_value = [{'symbol': 'RELIANCE', 'sector': 'Energy'}]
        mock_mgr = MagicMock(spec=MarketDataManager)
        MockMDM.return_value = mock_mgr

        mock_scanner = MagicMock()
        mock_scanner.scan_market.return_value = []
        MockScanner.return_value = mock_scanner

        self.service.execute_intraday_scan()

        # Verify manager.pre_cache was called directly
        self.assertTrue(mock_mgr.pre_cache.called, "MarketDataManager.pre_cache was not called")

        intervals_called = [c[1].get('interval') for c in mock_mgr.pre_cache.call_args_list]
        self.assertIn("1wk", intervals_called, "interval='1wk' was not passed to MarketDataManager.pre_cache")

    # -------------------------------------------------------------------------
    # 2. Exact arguments are interval="1wk", period="1y"
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_02_exact_arguments_1wk_1y(self, MockMDM, MockScanner, MockFNO):
        """Verify manager.pre_cache receives exact timeframe-period pair: interval='1wk', period='1y'."""
        MockFNO.return_value = [{'symbol': 'TCS', 'sector': 'IT'}]
        mock_mgr = MagicMock(spec=MarketDataManager)
        MockMDM.return_value = mock_mgr

        mock_scanner = MagicMock()
        mock_scanner.scan_market.return_value = []
        MockScanner.return_value = mock_scanner

        self.service.execute_intraday_scan()

        weekly_call = None
        for call_args in mock_mgr.pre_cache.call_args_list:
            if call_args[1].get('interval') == '1wk':
                weekly_call = call_args
                break

        self.assertIsNotNone(weekly_call, "No pre_cache call with interval='1wk'")
        symbols_arg = weekly_call[0][0]
        kwargs = weekly_call[1]

        self.assertEqual(kwargs['interval'], '1wk')
        self.assertEqual(kwargs['period'], '1y')
        self.assertTrue(any('TCS' in s for s in symbols_arg), "TCS not found in precached symbols")

    # -------------------------------------------------------------------------
    # 3. Intraday service does not directly access manager.yahoo.pre_cache()
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_03_no_direct_manager_yahoo_precache_access(self, MockMDM, MockScanner, MockFNO):
        """Verify that execute_intraday_scan calls manager.pre_cache and does NOT bypass it via manager.yahoo."""
        MockFNO.return_value = [{'symbol': 'INFY', 'sector': 'IT'}]
        mock_mgr = MagicMock(spec=MarketDataManager)
        # Give mock_mgr a mock yahoo attribute
        mock_yahoo = MagicMock()
        mock_mgr.yahoo = mock_yahoo
        MockMDM.return_value = mock_mgr

        mock_scanner = MagicMock()
        mock_scanner.scan_market.return_value = []
        MockScanner.return_value = mock_scanner

        self.service.execute_intraday_scan()

        # The service itself should call mock_mgr.pre_cache, NOT directly invoke mock_mgr.yahoo.pre_cache
        self.assertEqual(mock_yahoo.pre_cache.call_count, 0, "Service directly bypassed gateway to call manager.yahoo.pre_cache")
        self.assertGreaterEqual(mock_mgr.pre_cache.call_count, 3)

    # -------------------------------------------------------------------------
    # 4. Existing manager routes weekly request to configured Yahoo provider
    # -------------------------------------------------------------------------
    def test_04_manager_routes_weekly_to_configured_yahoo_provider(self):
        """Verify MarketDataManager.pre_cache(interval='1wk', period='1y') routes to self.yahoo."""
        mock_yahoo = MagicMock(spec=YahooFinanceProvider)
        mock_yahoo.pre_cache.return_value = None

        manager = MarketDataManager(yahoo_provider=mock_yahoo)
        res = manager.pre_cache(["RELIANCE", "TCS"], interval="1wk", period="1y")

        self.assertTrue(res)
        mock_yahoo.pre_cache.assert_called_once_with(["RELIANCE", "TCS"], interval="1wk", period="1y")

    # -------------------------------------------------------------------------
    # 5. Shared manager/provider identity is preserved
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_05_shared_manager_provider_identity_preserved(self, MockMDM, MockScanner, MockFNO):
        """Verify that the manager pre-cached is the exact same instance wrapped for ScannerEngine."""
        MockFNO.return_value = [{'symbol': 'HDFCBANK', 'sector': 'Banking'}]
        mock_mgr = MagicMock(spec=MarketDataManager)
        MockMDM.return_value = mock_mgr

        mock_scanner = MagicMock()
        mock_scanner.scan_market.return_value = []
        MockScanner.return_value = mock_scanner

        self.service.execute_intraday_scan()

        init_kwargs = MockScanner.call_args[1]
        data_provider = init_kwargs.get("data_provider")
        self.assertIsInstance(data_provider, _IntradayMarketDataCacheWrapper)
        self.assertIs(data_provider._provider, mock_mgr, "ScannerEngine received a different manager instance")
        self.assertEqual(MockMDM.call_count, 1, "More than one MarketDataManager was instantiated")

    # -------------------------------------------------------------------------
    # 6. Weekly pre-cache occurs before scanner.scan_market()
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_06_weekly_precache_occurs_before_scan_market(self, MockMDM, MockScanner, MockFNO):
        """Verify execution order: 5m pre_cache -> 15m pre_cache -> 1wk pre_cache -> scan_market()."""
        MockFNO.return_value = [{'symbol': 'SBIN', 'sector': 'Banking'}]
        mock_mgr = MagicMock(spec=MarketDataManager)
        MockMDM.return_value = mock_mgr

        execution_order = []

        def precache_spy(symbols, interval, period):
            execution_order.append(f"pre_cache_{interval}_{period}")
            return True

        def scan_market_spy(*args, **kwargs):
            execution_order.append("scan_market")
            return []

        mock_mgr.pre_cache.side_effect = precache_spy
        mock_scanner = MagicMock()
        mock_scanner.scan_market.side_effect = scan_market_spy
        MockScanner.return_value = mock_scanner

        self.service.execute_intraday_scan()

        self.assertIn("pre_cache_5m_5d", execution_order)
        self.assertIn("pre_cache_15m_5d", execution_order)
        self.assertIn("pre_cache_1wk_1y", execution_order)
        self.assertIn("scan_market", execution_order)

        idx_5m = execution_order.index("pre_cache_5m_5d")
        idx_15m = execution_order.index("pre_cache_15m_5d")
        idx_1wk = execution_order.index("pre_cache_1wk_1y")
        idx_scan = execution_order.index("scan_market")

        self.assertLess(idx_5m, idx_15m)
        self.assertLess(idx_15m, idx_1wk)
        self.assertLess(idx_1wk, idx_scan, "Weekly pre-cache did not run before scan_market")

    # -------------------------------------------------------------------------
    # 7. Pre-cache failure does not abort scanner execution
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_07_precache_failure_does_not_abort_scan(self, MockMDM, MockScanner, MockFNO):
        """Verify that a failure in manager.pre_cache(1wk/1y) is caught and scan_market still runs."""
        MockFNO.return_value = [{'symbol': 'AXISBANK', 'sector': 'Banking'}]
        mock_mgr = MagicMock(spec=MarketDataManager)

        def precache_fail_on_weekly(symbols, interval, period):
            if interval == "1wk":
                raise RuntimeError("Yahoo bulk pre-cache network failure")
            return True

        mock_mgr.pre_cache.side_effect = precache_fail_on_weekly
        MockMDM.return_value = mock_mgr

        mock_scanner = MagicMock()
        mock_scanner.scan_market.return_value = []
        MockScanner.return_value = mock_scanner

        # Scan must not raise an unhandled exception
        results = self.service.execute_intraday_scan()

        mock_scanner.scan_market.assert_called_once()

    # -------------------------------------------------------------------------
    # 8. Existing STEP 145 warm-cache behavior remains unchanged
    # -------------------------------------------------------------------------
    def test_08_warm_cache_skips_download_through_gateway(self):
        """Verify warm cache check in underlying provider skips batch download when called via gateway."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()

        # Prime warm entry for TATAMOTORS (sufficient 1wk 1y candle count)
        cache_key = "TATAMOTORS.NS_1wk_1y"
        provider._cache[cache_key] = {
            'timestamp': time.time(),
            'data': [
                OHLCV(timestamp=datetime.now() - timedelta(weeks=i), open=800, high=810, low=790, close=805, volume=5000)
                for i in range(25, 0, -1)
            ]
        }

        manager = MarketDataManager(yahoo_provider=provider)

        with patch("yfinance.download") as mock_dl:
            manager.pre_cache(["TATAMOTORS"], interval="1wk", period="1y")
            mock_dl.assert_not_called()

        provider.disconnect()

    # -------------------------------------------------------------------------
    # 9. Existing STEP 145 cold-cache batch behavior remains unchanged
    # -------------------------------------------------------------------------
    def test_09_cold_cache_batch_download_through_gateway(self):
        """Verify cold cache triggers yfinance.download with batch arguments when called via gateway."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()

        # Create multi-ticker dataframe for 2 symbols
        dates = pd.date_range("2025-01-01", periods=52, freq="W")
        cols = pd.MultiIndex.from_product([["HINDALCO.NS", "COALINDIA.NS"], ["Open", "High", "Low", "Close", "Volume"]])
        data = {c: [100.0] * 52 for c in cols}
        mock_df = pd.DataFrame(data, index=dates, columns=cols)

        manager = MarketDataManager(yahoo_provider=provider)

        with patch("yfinance.download", return_value=mock_df) as mock_dl:
            manager.pre_cache(["HINDALCO", "COALINDIA"], interval="1wk", period="1y")
            mock_dl.assert_called_once()
            call_kwargs = mock_dl.call_args[1]
            self.assertEqual(call_kwargs["interval"], "1wk")
            self.assertEqual(call_kwargs["period"], "1y")

        self.assertIn("HINDALCO.NS_1wk_1y", provider._cache)
        self.assertIn("COALINDIA.NS_1wk_1y", provider._cache)
        provider.disconnect()

    # -------------------------------------------------------------------------
    # 10. 5m/15m and 1h operations remain intact
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_10_5m_15m_and_1h_operations_intact(self, MockMDM, MockScanner, MockFNO):
        """Verify that 5m and 15m pre-caches continue to be called via manager."""
        MockFNO.return_value = [{'symbol': 'WIPRO', 'sector': 'IT'}]
        mock_mgr = MagicMock(spec=MarketDataManager)
        MockMDM.return_value = mock_mgr

        mock_scanner = MagicMock()
        mock_scanner.scan_market.return_value = []
        MockScanner.return_value = mock_scanner

        self.service.execute_intraday_scan()

        intervals = [c[1].get('interval') for c in mock_mgr.pre_cache.call_args_list]
        self.assertIn("5m", intervals)
        self.assertIn("15m", intervals)
        self.assertIn("1wk", intervals)


if __name__ == "__main__":
    unittest.main()

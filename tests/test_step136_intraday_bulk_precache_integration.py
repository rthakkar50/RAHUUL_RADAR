import unittest
import socket
import time
from unittest.mock import patch, MagicMock, call
import pandas as pd
from datetime import datetime, timedelta

from application.intraday_scanner_service import (
    IntradayScannerService,
    _IntradayMarketDataCacheWrapper,
    _resolve_reusable_timeframe,
    IntradayScanResultList
)
from market.data_provider import OHLCV
from market.market_data_manager import MarketDataManager
from data.stocks import Stock


class MockScanResult:
    """Mock ScanResult matching ScannerEngine candidate output."""
    def __init__(self, symbol="RELIANCE", score=78.5, signal="BUY", price=2500.0, volume=150000):
        self.symbol = symbol
        self.score = score
        self.signal = signal
        self.price = price
        self.volume = volume
        self.confidence = 85.0
        self.adx = 28.0
        self.adx_value = 28.0
        self.risk_reward = "1:2.0"
        self.risk_reward_ratio = 2.0
        self.regime = "TRENDING"
        self.stop_loss = 2470.0
        self.target = 2560.0
        self.ohlcv_5m = None
        self.ohlcv_15m = None
        self.ohlcv_1h = None
        self.ohlcv_intra = None
        self.ohlcv_1d = None
        self.df = None


class TestStep136IntradayBulkPrecacheIntegration(unittest.TestCase):

    def setUp(self):
        orig_connect = socket.socket.connect

        def _offline_connect(sock_self, address):
            host = address[0] if isinstance(address, tuple) else str(address)
            if host not in ("127.0.0.1", "localhost", "::1"):
                raise RuntimeError(f"External network call blocked in offline test: {host}")
            return orig_connect(sock_self, address)

        self._net_patchers = [
            patch.object(socket.socket, "connect", _offline_connect),
            patch("requests.get", side_effect=RuntimeError("External requests.get blocked in offline test")),
            patch("requests.Session.request", side_effect=RuntimeError("External requests.Session.request blocked in offline test")),
            patch("application.data_manager.DataManager.get_instance", return_value=MagicMock()),
            patch("core.relative_strength_engine.RelativeStrengthEngine._update_rs_cache", return_value=None),
        ]
        for p in self._net_patchers:
            p.start()
        self.service = IntradayScannerService()

    def tearDown(self):
        for p in reversed(self._net_patchers):
            p.stop()

    # -------------------------------------------------------------------------
    # 1. The same manager instance used by ScannerEngine receives both pre-cache calls
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_01_same_manager_instance_used_by_scanner_receives_precaches(self, MockMDM, MockScanner, MockFNO):
        """Verify ScannerEngine receives data_provider wrapping the exact manager instance pre-cached."""
        mock_mgr = MagicMock()
        MockMDM.return_value = mock_mgr
        MockFNO.return_value = [{'symbol': 'RELIANCE', 'sector': 'Energy'}]

        mock_scanner_inst = MagicMock()
        mock_scanner_inst.scan_market.return_value = []
        MockScanner.return_value = mock_scanner_inst

        self.service.execute_intraday_scan()

        # Verify ScannerEngine was initialized with data_provider wrapping mock_mgr
        init_kwargs = MockScanner.call_args[1]
        data_provider = init_kwargs.get("data_provider")
        self.assertIsInstance(data_provider, _IntradayMarketDataCacheWrapper)
        self.assertIs(data_provider._provider, mock_mgr)

        # Verify mock_mgr received at least two pre_cache calls (5m and 15m; plus weekly in STEP 145/146)
        self.assertGreaterEqual(mock_mgr.pre_cache.call_count, 2)

    # -------------------------------------------------------------------------
    # 2. 5m / 5d pre-cache is invoked before scan_market()
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_02_precache_5m_invoked_before_scan_market(self, MockMDM, MockScanner, MockFNO):
        """Verify that 5m/5d pre-cache is called before scan_market() begins."""
        mock_mgr = MagicMock()
        MockMDM.return_value = mock_mgr
        MockFNO.return_value = [{'symbol': 'TCS', 'sector': 'IT'}]

        order_log = []

        def pre_cache_spy(symbols, interval, period):
            order_log.append(f"pre_cache_{interval}_{period}")
            return True

        def scan_market_spy(*args, **kwargs):
            order_log.append("scan_market")
            return []

        mock_mgr.pre_cache.side_effect = pre_cache_spy
        mock_scanner_inst = MagicMock()
        mock_scanner_inst.scan_market.side_effect = scan_market_spy
        MockScanner.return_value = mock_scanner_inst

        self.service.execute_intraday_scan()

        self.assertIn("pre_cache_5m_5d", order_log)
        self.assertIn("scan_market", order_log)
        idx_5m = order_log.index("pre_cache_5m_5d")
        idx_scan = order_log.index("scan_market")
        self.assertLess(idx_5m, idx_scan)

    # -------------------------------------------------------------------------
    # 3. 15m / 5d pre-cache is invoked before scan_market()
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_03_precache_15m_invoked_before_scan_market(self, MockMDM, MockScanner, MockFNO):
        """Verify that 15m/5d pre-cache is called before scan_market() begins and after 5m."""
        mock_mgr = MagicMock()
        MockMDM.return_value = mock_mgr
        MockFNO.return_value = [{'symbol': 'INFY', 'sector': 'IT'}]

        order_log = []

        def pre_cache_spy(symbols, interval, period):
            order_log.append(f"pre_cache_{interval}_{period}")
            return True

        def scan_market_spy(*args, **kwargs):
            order_log.append("scan_market")
            return []

        mock_mgr.pre_cache.side_effect = pre_cache_spy
        mock_scanner_inst = MagicMock()
        mock_scanner_inst.scan_market.side_effect = scan_market_spy
        MockScanner.return_value = mock_scanner_inst

        self.service.execute_intraday_scan()

        self.assertIn("pre_cache_15m_5d", order_log)
        idx_5m = order_log.index("pre_cache_5m_5d")
        idx_15m = order_log.index("pre_cache_15m_5d")
        idx_scan = order_log.index("scan_market")
        self.assertLess(idx_5m, idx_15m)
        self.assertLess(idx_15m, idx_scan)

    # -------------------------------------------------------------------------
    # 4. A 184-symbol universe is passed once to each pre-cache operation
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_04_full_universe_passed_once_delegating_batching_to_provider(self, MockMDM, MockScanner, MockFNO):
        """Verify the full 184-symbol universe is passed as a whole list, delegating chunking to provider."""
        fno_184 = [{'symbol': f'STOCK_{i}', 'sector': 'Diversified'} for i in range(184)]
        MockFNO.return_value = fno_184

        mock_mgr = MagicMock()
        MockMDM.return_value = mock_mgr
        mock_scanner_inst = MagicMock()
        mock_scanner_inst.scan_market.return_value = []
        MockScanner.return_value = mock_scanner_inst

        self.service.execute_intraday_scan()

        self.assertGreaterEqual(mock_mgr.pre_cache.call_count, 2)
        call_5m = mock_mgr.pre_cache.call_args_list[0]
        call_15m = mock_mgr.pre_cache.call_args_list[1]

        # Check that all 218 symbols are in the symbols parameter
        symbols_5m = call_5m[0][0]
        symbols_15m = call_15m[0][0]
        self.assertEqual(len(symbols_5m), 218)
        self.assertEqual(len(symbols_15m), 218)
        self.assertEqual(call_5m[1], {'interval': '5m', 'period': '5d'})
        self.assertEqual(call_15m[1], {'interval': '15m', 'period': '5d'})

    # -------------------------------------------------------------------------
    # 5. No additional provider instance is constructed
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_05_no_additional_provider_constructed(self, MockMDM, MockScanner, MockFNO):
        """Verify that exactly one MarketDataManager instance is constructed."""
        MockFNO.return_value = [{'symbol': 'WIPRO', 'sector': 'IT'}]
        mock_mgr = MagicMock()
        MockMDM.return_value = mock_mgr
        mock_scanner_inst = MagicMock()
        mock_scanner_inst.scan_market.return_value = []
        MockScanner.return_value = mock_scanner_inst

        self.service.execute_intraday_scan()

        # MarketDataManager instantiated exactly once
        self.assertEqual(MockMDM.call_count, 1)

    # -------------------------------------------------------------------------
    # 6. A failed 5m pre-cache does not prevent 15m pre-cache or scanner execution
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_06_failed_5m_precache_does_not_halt_15m_or_scan(self, MockMDM, MockScanner, MockFNO):
        """Verify fail-safe behavior: an exception in 5m pre_cache still allows 15m and scan_market."""
        MockFNO.return_value = [{'symbol': 'SBIN', 'sector': 'Banking'}]
        mock_mgr = MagicMock()
        mock_mgr.pre_cache.side_effect = [RuntimeError("5m network error"), True, True]
        MockMDM.return_value = mock_mgr

        mock_scanner_inst = MagicMock()
        mock_scanner_inst.scan_market.return_value = []
        MockScanner.return_value = mock_scanner_inst

        # Must not raise unhandled exception
        results = self.service.execute_intraday_scan()

        # Verify second pre_cache call for 15m still occurred
        self.assertGreaterEqual(mock_mgr.pre_cache.call_count, 2)
        call_15m = mock_mgr.pre_cache.call_args_list[1]
        self.assertEqual(call_15m[1]['interval'], '15m')

        # Verify scan_market was invoked
        mock_scanner_inst.scan_market.assert_called_once()

    # -------------------------------------------------------------------------
    # 7. A failed 15m pre-cache does not prevent normal scanner execution
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_07_failed_15m_precache_does_not_halt_scan(self, MockMDM, MockScanner, MockFNO):
        """Verify fail-safe behavior: an exception in 15m pre_cache still allows scan_market."""
        MockFNO.return_value = [{'symbol': 'AXISBANK', 'sector': 'Banking'}]
        mock_mgr = MagicMock()
        mock_mgr.pre_cache.side_effect = [True, RuntimeError("15m timeout"), True]
        MockMDM.return_value = mock_mgr

        mock_scanner_inst = MagicMock()
        mock_scanner_inst.scan_market.return_value = []
        MockScanner.return_value = mock_scanner_inst

        results = self.service.execute_intraday_scan()

        # Verify scan_market was invoked
        mock_scanner_inst.scan_market.assert_called_once()

    # -------------------------------------------------------------------------
    # 8. Existing STEP 132 post-processing continues reusing ScanResult data
    # -------------------------------------------------------------------------
    def test_08_step132_scanresult_timeframe_reuse_intact(self):
        """Verify that STEP 132 in-memory candle reuse on ScanResult remains functional."""
        sample_candle = OHLCV(
            timestamp=datetime(2026, 10, 30, 9, 15),
            open=100.0, high=105.0, low=99.0, close=104.0, volume=5000
        )
        cand = MockScanResult(symbol="RELIANCE")
        cand.ohlcv_5m = [sample_candle]
        cand.ohlcv_15m = [sample_candle]

        fallback_called = []
        def dummy_fallback():
            fallback_called.append(True)
            return []

        # 5m resolve
        res_5m = _resolve_reusable_timeframe(cand, "5m", ("RELIANCE", "5m", "5d"), None, dummy_fallback)
        self.assertEqual(len(res_5m), 1)
        self.assertEqual(res_5m[0].close, 104.0)
        self.assertEqual(len(fallback_called), 0)

        # 15m resolve
        res_15m = _resolve_reusable_timeframe(cand, "15m", ("RELIANCE", "15m", "5d"), None, dummy_fallback)
        self.assertEqual(len(res_15m), 1)
        self.assertEqual(len(fallback_called), 0)

    # -------------------------------------------------------------------------
    # 9. No 1wk/daily timeframe substitution occurs
    # -------------------------------------------------------------------------
    def test_09_no_mismatched_timeframe_substitution(self):
        """Verify that improper timeframe candles (e.g. 1wk for 1d) are rejected."""
        class TaggedCandles(list):
            pass

        sample_candle = OHLCV(
            timestamp=datetime(2026, 10, 30, 9, 15),
            open=100.0, high=105.0, low=99.0, close=104.0, volume=5000
        )
        cand = MockScanResult(symbol="RELIANCE")
        weekly_candles = TaggedCandles([sample_candle])
        weekly_candles.timeframe = "1wk"
        cand.ohlcv_1d = weekly_candles

        fallback_called = []
        def legitimate_1d_fetch():
            fallback_called.append(True)
            return [sample_candle]

        res = _resolve_reusable_timeframe(cand, "1d", ("RELIANCE", "1d", "3mo"), None, legitimate_1d_fetch)
        # Should have rejected the 1wk substitution and called legitimate fallback
        self.assertEqual(len(fallback_called), 1)

    # -------------------------------------------------------------------------
    # 10. Existing result counts and response fields remain unchanged
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_10_result_counts_and_response_fields_preserved(self, MockMDM, MockScanner, MockFNO):
        """Verify result list format, payload properties, and response structure."""
        MockFNO.return_value = [{'symbol': 'RELIANCE', 'sector': 'Energy'}]
        mock_mgr = MagicMock()
        mock_mgr.get_live_price.return_value = 2500.0
        mock_mgr.get_live_quote.return_value = {'volume': 200000}
        start_ts = datetime(2026, 10, 30, 9, 15)
        mock_mgr.get_history.return_value = [
            OHLCV(
                timestamp=start_ts + timedelta(minutes=5 * i),
                open=2400.0 + i * 2.0,
                high=2400.0 + i * 2.0 + (30.0 if i == 34 else 2.0) + 1.0 + i * 0.5,
                low=2400.0 + i * 1.5 - 1.0,
                close=2400.0 + i * 2.0 + (30.0 if i == 34 else 2.0),
                volume=500000 if i == 34 else 100000,
            )
            for i in range(35)
        ]
        MockMDM.return_value = mock_mgr

        cand = MockScanResult(symbol="RELIANCE", score=85.0, signal="BUY", price=2500.0, volume=200000)
        cand.adx = 35.0
        cand.confidence = 88.0
        cand.risk_reward = "1:2.5"

        mock_scanner_inst = MagicMock()
        mock_scanner_inst.scan_market.return_value = [cand]
        MockScanner.return_value = mock_scanner_inst

        results = self.service.execute_intraday_scan()

        self.assertIsInstance(results, (list, IntradayScanResultList))
        self.assertEqual(len(results), 1)
        res = results[0]
        self.assertEqual(res["Symbol"], "RELIANCE")
        self.assertIn("Score", res)
        self.assertIn("Signal", res)
        self.assertIn("Risk Reward", res)
        self.assertIn("Confidence", res)

    # -------------------------------------------------------------------------
    # 11. Cache entries populated by pre-cache visible through ScannerEngine path
    # -------------------------------------------------------------------------
    def test_11_precache_populated_cache_visible_through_scanner_path(self):
        """Verify that pre-cached data on MarketDataManager is visible through _IntradayMarketDataCacheWrapper."""
        mock_mgr = MagicMock(spec=MarketDataManager)
        mock_candle = OHLCV(
            timestamp=datetime(2026, 10, 30, 9, 15),
            open=100.0, high=105.0, low=99.0, close=104.0, volume=5000
        )
        mock_mgr.get_intraday.return_value = [mock_candle]

        wrapper = _IntradayMarketDataCacheWrapper(mock_mgr)

        # Retrieve 5m intraday candle through wrapper
        candles_5m = wrapper.get_intraday("RELIANCE", interval="5m", period="5d")
        self.assertEqual(len(candles_5m), 1)
        self.assertEqual(candles_5m[0].close, 104.0)
        mock_mgr.get_intraday.assert_called_once_with("RELIANCE", interval="5m", period="5d")

        # Second call should hit the wrapper's in-memory cache directly without re-invoking mock_mgr
        candles_5m_again = wrapper.get_intraday("RELIANCE", interval="5m", period="5d")
        self.assertEqual(mock_mgr.get_intraday.call_count, 1)
        self.assertEqual(candles_5m_again[0].close, 104.0)


if __name__ == "__main__":
    unittest.main()

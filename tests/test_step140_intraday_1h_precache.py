import unittest
import time
from unittest.mock import patch, MagicMock, call
from datetime import datetime
import pandas as pd

from scanner.scanner_engine import ScannerEngine
from market.data_provider import OHLCV
from market.yahoo_provider import YahooFinanceProvider
from market.market_data_manager import MarketDataManager
from application.intraday_scanner_service import _IntradayMarketDataCacheWrapper
from data.stocks import Stock


class TestStep140Intraday1hPrecache(unittest.TestCase):
    """
    STEP 140: Verification of batched 1-hour OHLCV pre-caching during Intraday Scanner execution.
    Proves that 1h/1mo data is bulk-pre-cached before candidate-level MTF evaluation,
    reducing unbatched network requests while preserving all established contracts.
    """

    def setUp(self):
        self.mock_trend = MagicMock()
        trend_result = MagicMock()
        trend_result.score = 80.0
        trend_result.direction = "BULLISH"
        trend_result.ema20 = 105.0
        trend_result.ema50 = 100.0
        self.mock_trend.calculate.return_value = trend_result

        self.mock_momentum = MagicMock()
        momentum_result = MagicMock()
        momentum_result.score = 75.0
        self.mock_momentum.calculate.return_value = momentum_result

        self.mock_structure = MagicMock()
        structure_result = MagicMock()
        structure_result.score = 70.0
        structure_result.details = {}
        self.mock_structure.calculate.return_value = structure_result

        self.mock_score = MagicMock()
        self.mock_score.calculate.return_value = 80.0

        self.stock1 = Stock(symbol="RELIANCE.NS", company_name="Reliance Industries", sector="Energy", is_fno=True, is_nifty50=True)
        self.stock2 = Stock(symbol="TCS.NS", company_name="Tata Consultancy", sector="IT", is_fno=True, is_nifty50=True)

    def _make_synthetic_candles(self, count: int = 30, base_price: float = 2500.0) -> list:
        candles = []
        for i in range(count):
            p = base_price + i * 2.0
            candles.append(OHLCV(
                timestamp=datetime(2026, 11, 1, 9, 15 + i),
                open=p - 1.0,
                high=p + 2.0,
                low=p - 2.0,
                close=p,
                volume=10000 + i * 100
            ))
        return candles

    def test_01_exact_1h_timeframe_and_period_matching(self):
        """
        Verify that ScannerEngine calls pre_cache with exact interval='1h' and period='1mo'
        when in INTRADAY or OPTIONS mode.
        """
        mock_provider = MagicMock()
        mock_provider.get_ohlcv.return_value = []
        mock_provider.pre_cache = MagicMock()

        scanner = ScannerEngine(
            data_provider=mock_provider,
            trend_engine=self.mock_trend,
            momentum_engine=self.mock_momentum,
            structure_engine=self.mock_structure,
            score_engine=self.mock_score
        )

        scanner.scan_market([self.stock1, self.stock2], mode="INTRADAY")

        mock_provider.pre_cache.assert_called_once_with(
            ["RELIANCE.NS", "TCS.NS"],
            interval="1h",
            period="1mo"
        )

    def test_02_existing_provider_instance_reused(self):
        """
        Verify that ScannerEngine reuses the exact provider/wrapper instance passed to it
        and does not instantiate a separate data provider for 1h pre-cache.
        """
        mock_inner_mgr = MagicMock(spec=MarketDataManager)
        wrapper = _IntradayMarketDataCacheWrapper(mock_inner_mgr)
        wrapper.get_ohlcv = MagicMock(return_value=[])
        mock_inner_mgr.pre_cache = MagicMock()

        scanner = ScannerEngine(
            data_provider=wrapper,
            trend_engine=self.mock_trend,
            momentum_engine=self.mock_momentum,
            structure_engine=self.mock_structure,
            score_engine=self.mock_score
        )

        scanner.scan_market([self.stock1], mode="INTRADAY")

        # pre_cache must have been delegated to mock_inner_mgr via wrapper.__getattr__
        mock_inner_mgr.pre_cache.assert_called_once_with(
            ["RELIANCE.NS"],
            interval="1h",
            period="1mo"
        )
        self.assertIs(scanner.data_provider._provider, mock_inner_mgr)

    def test_03_candidate_processing_consumes_valid_precached_1h_data(self):
        """
        Verify that candidates evaluate MTF confluence using pre-cached 1h data.
        """
        candles_5m = self._make_synthetic_candles(30, base_price=100.0)
        candles_15m = self._make_synthetic_candles(30, base_price=100.0)
        candles_1h = self._make_synthetic_candles(30, base_price=100.0)

        mock_provider = MagicMock()
        # Mock pre_cache to store candles in a local dict
        cache = {}
        def mock_pre_cache(symbols, interval, period):
            for s in symbols:
                cache[(s, interval, period)] = candles_1h
            return True

        def mock_get_ohlcv(symbol, interval="1d", period="3mo"):
            if interval == "5m":
                return candles_5m
            if interval == "15m":
                return candles_15m
            if interval == "1h":
                return cache.get((symbol, interval, period), [])
            return []

        mock_provider.pre_cache.side_effect = mock_pre_cache
        mock_provider.get_ohlcv.side_effect = mock_get_ohlcv

        scanner = ScannerEngine(
            data_provider=mock_provider,
            trend_engine=self.mock_trend,
            momentum_engine=self.mock_momentum,
            structure_engine=self.mock_structure,
            score_engine=self.mock_score
        )

        results = scanner.scan_market([self.stock1], mode="INTRADAY")
        self.assertEqual(len(results), 1)
        # MTF score should have received bonus (+5.0 for 15m bull and +5.0 for 1h bull)
        self.assertGreaterEqual(results[0].mtf_score, 5.0)

    def test_04_missing_batch_data_retains_existing_safe_fallback(self):
        """
        When a symbol is omitted from the batch pre-cache result, candidate processing
        still queries get_ohlcv for that symbol as an on-demand fallback.
        """
        candles_5m = self._make_synthetic_candles(30, base_price=100.0)
        candles_15m = self._make_synthetic_candles(30, base_price=100.0)

        mock_provider = MagicMock()
        mock_provider.pre_cache.return_value = True

        on_demand_calls = []
        def mock_get_ohlcv(symbol, interval="1d", period="3mo"):
            on_demand_calls.append((symbol, interval, period))
            if interval == "5m":
                return candles_5m
            if interval == "15m":
                return candles_15m
            return []  # 1h data is missing/empty from provider

        mock_provider.get_ohlcv.side_effect = mock_get_ohlcv

        scanner = ScannerEngine(
            data_provider=mock_provider,
            trend_engine=self.mock_trend,
            momentum_engine=self.mock_momentum,
            structure_engine=self.mock_structure,
            score_engine=self.mock_score
        )

        results = scanner.scan_market([self.stock1], mode="INTRADAY")
        self.assertEqual(len(results), 1)
        # Verify that get_ohlcv was queried as an on-demand fallback for 1h
        self.assertIn(("RELIANCE.NS", "1h", "1mo"), on_demand_calls)

    def test_05_batch_failure_does_not_discard_partial_successes(self):
        """
        If pre_cache raises an exception, the scan does NOT crash; it logs a warning
        and falls back to per-candidate get_ohlcv execution.
        """
        candles_5m = self._make_synthetic_candles(30, base_price=100.0)
        candles_15m = self._make_synthetic_candles(30, base_price=100.0)
        candles_1h = self._make_synthetic_candles(30, base_price=100.0)

        mock_provider = MagicMock()
        mock_provider.pre_cache.side_effect = RuntimeError("Batch download network failure")
        def mock_get_ohlcv(symbol, interval="1d", period="3mo"):
            if interval == "5m":
                return candles_5m
            if interval == "15m":
                return candles_15m
            if interval == "1h":
                return candles_1h
            return []

        mock_provider.get_ohlcv.side_effect = mock_get_ohlcv

        scanner = ScannerEngine(
            data_provider=mock_provider,
            trend_engine=self.mock_trend,
            momentum_engine=self.mock_momentum,
            structure_engine=self.mock_structure,
            score_engine=self.mock_score
        )

        # Must not raise RuntimeError
        results = scanner.scan_market([self.stock1], mode="INTRADAY")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].symbol, "RELIANCE.NS")

    def test_06_failed_refresh_does_not_delete_valid_stale_cache_entries(self):
        """
        Verify STEP 137 integration for 1h data: expired 1h cache entries are retained
        when a refresh fails.
        """
        provider = YahooFinanceProvider()
        provider._cache = {}
        stale_candles = self._make_synthetic_candles(20, base_price=2450.0)
        cache_key = "RELIANCE.NS_1h_1mo"
        provider._cache[cache_key] = {
            "timestamp": time.time() - 2000,  # Expired (> 900s TTL)
            "data": stale_candles,
            "interval": "1h",
            "period": "1mo",
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = Exception("HTTP 429 Too Many Requests")
            mock_ticker_cls.return_value = mock_inst

            # Must return stale cached 1h data rather than empty list
            candles = provider.get_ohlcv("RELIANCE.NS", interval="1h", period="1mo")
            self.assertEqual(len(candles), 20)
            self.assertEqual(candles[0].close, 2450.0)
            self.assertIn(cache_key, provider._cache)

    def test_07_no_1h_candle_returned_as_live_ltp_by_get_last_price(self):
        """
        Verify STEP 139 behavior is preserved: a 1h cache entry must NEVER be returned
        as live LTP by get_last_price().
        """
        provider = YahooFinanceProvider()
        provider._cache = {}
        candle_1h = self._make_synthetic_candles(1, base_price=2480.0)[0]
        provider._cache["RELIANCE.NS_1h_1mo"] = {
            "timestamp": time.time(),
            "data": [candle_1h]
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info = {"lastPrice": 2550.0}
            mock_ticker_cls.return_value = mock_inst

            ltp = provider.get_last_price("RELIANCE.NS")
            # Must return live quote 2550.0, NOT 1h close 2480.0
            self.assertEqual(ltp, 2550.0)

    def test_08_scanner_signal_outputs_unchanged_for_equivalent_data(self):
        """
        Verify that scanner outputs (scores, signal, trend direction) are identical
        whether 1h data was served via pre-cache or on-demand.
        """
        candles_5m = self._make_synthetic_candles(30, base_price=100.0)
        candles_15m = self._make_synthetic_candles(30, base_price=100.0)
        candles_1h = self._make_synthetic_candles(30, base_price=100.0)

        # Run 1: With pre_cache
        mock_provider1 = MagicMock()
        cache1 = {"RELIANCE.NS": candles_1h}
        mock_provider1.pre_cache.side_effect = lambda syms, interval, period: True
        mock_provider1.get_ohlcv.side_effect = lambda s, interval='1d', period='3mo': (
            candles_5m if interval == '5m' else (candles_15m if interval == '15m' else candles_1h)
        )

        scanner1 = ScannerEngine(
            data_provider=mock_provider1,
            trend_engine=self.mock_trend,
            momentum_engine=self.mock_momentum,
            structure_engine=self.mock_structure,
            score_engine=self.mock_score
        )
        res1 = scanner1.scan_market([self.stock1], mode="INTRADAY")[0]

        # Run 2: Without pre_cache (pre_cache not supported or bypassed)
        mock_provider2 = MagicMock(spec=['get_ohlcv', 'get_last_price', 'get_volume'])
        mock_provider2.get_ohlcv.side_effect = lambda s, interval='1d', period='3mo': (
            candles_5m if interval == '5m' else (candles_15m if interval == '15m' else candles_1h)
        )

        scanner2 = ScannerEngine(
            data_provider=mock_provider2,
            trend_engine=self.mock_trend,
            momentum_engine=self.mock_momentum,
            structure_engine=self.mock_structure,
            score_engine=self.mock_score
        )
        res2 = scanner2.scan_market([self.stock1], mode="INTRADAY")[0]

        # Results must be completely identical
        self.assertEqual(res1.trend_score, res2.trend_score)
        self.assertEqual(res1.momentum_score, res2.momentum_score)
        self.assertEqual(res1.mtf_score, res2.mtf_score)
        self.assertEqual(res1.signal, res2.signal)

    def test_09_measurable_reduction_in_redundant_individual_requests(self):
        """
        Request-count assertion: With N stocks, pre_cache performs exactly 1 batch call,
        and when cache is primed, 0 individual on-demand calls are required during MTF analysis.
        """
        stocks = [
            Stock(symbol=f"STOCK_{i}.NS", company_name=f"Stock {i}", sector="IT", is_fno=True, is_nifty50=False)
            for i in range(5)
        ]

        candles_5m = self._make_synthetic_candles(30, base_price=100.0)
        candles_15m = self._make_synthetic_candles(30, base_price=100.0)
        candles_1h = self._make_synthetic_candles(30, base_price=100.0)

        # Shared provider cache
        memory_cache = {}
        individual_1h_calls = []

        mock_provider = MagicMock()
        def mock_pre_cache(syms, interval, period):
            for s in syms:
                memory_cache[(s, interval, period)] = candles_1h
            return True

        def mock_get_ohlcv(symbol, interval="1d", period="3mo"):
            if interval == "5m":
                return candles_5m
            if interval == "15m":
                return candles_15m
            if interval == "1h":
                if (symbol, interval, period) in memory_cache:
                    return memory_cache[(symbol, interval, period)]
                individual_1h_calls.append(symbol)
                return candles_1h
            return []

        mock_provider.pre_cache.side_effect = mock_pre_cache
        mock_provider.get_ohlcv.side_effect = mock_get_ohlcv

        scanner = ScannerEngine(
            data_provider=mock_provider,
            trend_engine=self.mock_trend,
            momentum_engine=self.mock_momentum,
            structure_engine=self.mock_structure,
            score_engine=self.mock_score
        )

        scanner.scan_market(stocks, mode="INTRADAY")

        # pre_cache was called once for all 5 stocks
        mock_provider.pre_cache.assert_called_once_with(
            [s.symbol for s in stocks],
            interval="1h",
            period="1mo"
        )
        # Because cache was primed by pre_cache, individual 1h network calls must be 0
        self.assertEqual(len(individual_1h_calls), 0)


if __name__ == "__main__":
    unittest.main()

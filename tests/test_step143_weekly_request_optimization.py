"""
tests/test_step143_weekly_request_optimization.py

STEP 143 test suite:
Audit and verification of weekly 1wk/1y OHLCV request behavior, cache reuse,
single-flight deduplication, and protection against unnecessary bulk pre-caching.

Tests:
1. Exact 1wk/1y key and cache reuse.
2. No duplicate concurrent requests for the same weekly key.
3. Stage 6 behavior remains unchanged.
4. Missing weekly data retains safe fallback.
5. Weekly candle is never used as live LTP.
6. Valid stale weekly cache remains protected.
7. Different symbols continue to execute independently.
8. Actual mocked request counts for the chosen approach (Approach D).
9. No unnecessary pre-cache for all 184 symbols when only a small candidate set needs weekly data.
"""

import unittest
from unittest.mock import patch, MagicMock
import pandas as pd
import threading
import time
from datetime import datetime, timedelta

from market.yahoo_provider import YahooFinanceProvider
from market.data_provider import OHLCV
from scanner.scanner_engine import ScannerEngine
from data.stocks import Stock


def _create_synthetic_candles_df(rows: int = 52, start_price: float = 100.0) -> pd.DataFrame:
    """Helper to create a realistic weekly OHLCV DataFrame (e.g. 1 year of 52 weekly candles)."""
    dates = pd.date_range("2025-01-01", periods=rows, freq="W")
    data = {
        "Open": [start_price + i * 0.5 for i in range(rows)],
        "High": [start_price + 5.0 + i * 0.5 for i in range(rows)],
        "Low": [start_price - 5.0 + i * 0.5 for i in range(rows)],
        "Close": [start_price + 2.0 + i * 0.5 for i in range(rows)],
        "Volume": [10000 + i * 100 for i in range(rows)]
    }
    return pd.DataFrame(data, index=dates)


class TestStep143WeeklyRequestOptimization(unittest.TestCase):
    """Test suite for STEP 143 weekly 1wk/1y request audit and optimization."""

    def setUp(self):
        self.provider = YahooFinanceProvider()
        self.provider.connect()
        self.provider._cache.clear()
        self.provider._negative_cache.clear()
        self.provider._batch_misses.clear()
        self.provider._in_flight.clear()

    def tearDown(self):
        self.provider.disconnect()

    def test_01_exact_weekly_key_and_cache_reuse(self):
        """1. Exact 1wk/1y cache key format and cache reuse across calls."""
        valid_df = _create_synthetic_candles_df(52, 500.0)
        mock_ticker = MagicMock()
        mock_ticker.history.return_value = valid_df

        with patch("yfinance.Ticker", return_value=mock_ticker) as mock_cls:
            # First fetch: Cache miss -> 1 network call
            candles_1 = self.provider.get_ohlcv("RELIANCE", interval="1wk", period="1y")
            self.assertEqual(len(candles_1), 52)
            self.assertEqual(mock_cls.call_count, 1)

            # Expected cache key format
            expected_key = "RELIANCE.NS_1wk_1y"
            self.assertIn(expected_key, self.provider._cache)
            self.assertEqual(len(self.provider._cache[expected_key]["data"]), 52)

            # Second fetch: Cache hit -> 0 network calls
            candles_2 = self.provider.get_ohlcv("RELIANCE", interval="1wk", period="1y")
            self.assertEqual(len(candles_2), 52)
            self.assertEqual(mock_cls.call_count, 1)  # No additional network call

        self.assertGreaterEqual(self.provider.stats["cache_hits"], 1)

    def test_02_no_duplicate_concurrent_requests_for_same_weekly_key(self):
        """2. Multiple concurrent threads requesting 1wk/1y for same key make exactly 1 network call."""
        entered_network = threading.Event()
        release_network = threading.Event()
        call_count = 0
        call_lock = threading.Lock()

        valid_df = _create_synthetic_candles_df(52, 300.0)

        def mock_history(period, interval):
            nonlocal call_count
            with call_lock:
                call_count += 1
            entered_network.set()
            release_network.wait(timeout=5.0)
            return valid_df

        mock_ticker = MagicMock()
        mock_ticker.history.side_effect = mock_history

        threads = []
        results = [None] * 4

        def worker(idx):
            results[idx] = self.provider.get_ohlcv("TCS", interval="1wk", period="1y")

        with patch("yfinance.Ticker", return_value=mock_ticker):
            # Launch owner
            t0 = threading.Thread(target=worker, args=(0,))
            t0.start()
            threads.append(t0)

            self.assertTrue(entered_network.wait(timeout=3.0))

            # Launch waiters
            for i in range(1, 4):
                t = threading.Thread(target=worker, args=(i,))
                t.start()
                threads.append(t)

            # Wait for waiters to queue
            start_w = time.time()
            while time.time() - start_w < 3.0:
                with self.provider._cache_lock:
                    if self.provider.stats["dedup_waits"] >= 3:
                        break
                time.sleep(0.01)

            release_network.set()

            for t in threads:
                t.join(timeout=3.0)

        self.assertEqual(call_count, 1)
        for res in results:
            self.assertIsNotNone(res)
            self.assertEqual(len(res), 52)
        self.assertEqual(len(self.provider._in_flight), 0)

    def test_03_stage6_behavior_remains_unchanged(self):
        """3. Stage 6 MTCE evaluation executes correctly and attaches mtf_data to ScanResult."""
        mock_provider = MagicMock()
        candles_5m = [OHLCV(datetime.now(), 100, 105, 95, 102, 1000) for _ in range(60)]
        candles_15m = [OHLCV(datetime.now(), 100, 105, 95, 102, 1000) for _ in range(30)]
        candles_1h = [OHLCV(datetime.now(), 100, 105, 95, 102, 1000) for _ in range(30)]
        candles_1wk = [OHLCV(datetime.now(), 100, 105, 95, 102, 1000) for _ in range(52)]

        def mock_get_ohlcv(symbol, interval="1d", period="3mo"):
            if interval == "5m": return candles_5m
            elif interval == "15m": return candles_15m
            elif interval == "1h": return candles_1h
            elif interval == "1wk": return candles_1wk
            return candles_5m

        mock_provider.get_ohlcv.side_effect = mock_get_ohlcv

        mock_trend = MagicMock()
        trend_result = MagicMock()
        trend_result.score = 80.0
        trend_result.direction = "BULLISH"
        trend_result.ema20 = 105.0
        trend_result.ema50 = 100.0
        mock_trend.calculate.return_value = trend_result

        mock_momentum = MagicMock()
        momentum_result = MagicMock()
        momentum_result.score = 75.0
        mock_momentum.calculate.return_value = momentum_result

        mock_structure = MagicMock()
        structure_result = MagicMock()
        structure_result.score = 70.0
        structure_result.details = {}
        mock_structure.calculate.return_value = structure_result

        mock_score = MagicMock()
        mock_score.calculate.return_value = 80.0

        engine = ScannerEngine(
            data_provider=mock_provider,
            trend_engine=mock_trend,
            momentum_engine=mock_momentum,
            structure_engine=mock_structure,
            score_engine=mock_score
        )
        stocks = [Stock("TEST_SYM", "Test Corp", "IT", True, is_nifty50=True)]

        with patch("scanner.scanner_engine._is_good_trading_time", return_value=True):
            results = engine.scan_market(stocks, mode="INTRADAY")

        self.assertEqual(len(results), 1)
        res = results[0]
        # Verify Stage 6 MTCE output is attached to result
        self.assertIsNotNone(getattr(res, "mtf_data", None))
        self.assertTrue(hasattr(res.mtf_data, "alignment_status"))

    def test_04_missing_weekly_data_retains_safe_fallback(self):
        """4. Missing or empty weekly data returns safe [] and graceful degradation in MTCE."""
        mock_ticker = MagicMock()
        mock_ticker.history.return_value = pd.DataFrame()  # Empty weekly

        with patch("yfinance.Ticker", return_value=mock_ticker):
            candles = self.provider.get_ohlcv("UNKNOWN_SYM", interval="1wk", period="1y")

        self.assertEqual(candles, [])
        cache_key = "UNKNOWN_SYM.NS_1wk_1y"
        self.assertIn(cache_key, self.provider._negative_cache)

        # Immediate repeat hits negative cache with 0 network calls
        with patch("yfinance.Ticker") as mock_cls:
            candles_2 = self.provider.get_ohlcv("UNKNOWN_SYM", interval="1wk", period="1y")
            self.assertEqual(candles_2, [])
            mock_cls.assert_not_called()

    def test_05_weekly_candle_never_used_as_live_ltp(self):
        """5. Weekly candle entries are strictly excluded from get_last_price() LTP fallback."""
        # Pre-populate 1wk cache with distinct price
        self.provider._cache["TEST.NS_1wk_1y"] = {
            "timestamp": time.time(),
            "data": [OHLCV(datetime.now(), 500, 510, 490, 888.0, 5000)]
        }

        # Fast info returns live price 150.0
        mock_ticker = MagicMock()
        mock_ticker.fast_info.__getitem__.return_value = 150.0

        with patch("yfinance.Ticker", return_value=mock_ticker):
            ltp = self.provider.get_last_price("TEST")
            # Must return 150.0 from fast_info, NEVER 888.0 from weekly cache
            self.assertEqual(ltp, 150.0)

    def test_06_valid_stale_weekly_cache_remains_protected(self):
        """6. Expired weekly cache entries are preserved and served on refresh failure."""
        cache_key = "TATAMOTORS.NS_1wk_1y"
        stale_candles = [
            OHLCV(datetime(2025, 6, 1) + timedelta(weeks=i), 700, 720, 690, 715.0, 50000)
            for i in range(20)
        ]
        self.provider._cache[cache_key] = {
            "timestamp": time.time() - 3000.0,  # Expired
            "data": stale_candles,
            "interval": "1wk",
            "period": "1y",
        }

        mock_ticker = MagicMock()
        mock_ticker.history.side_effect = Exception("HTTP 503 Backend Failure")

        with patch("yfinance.Ticker", return_value=mock_ticker):
            candles = self.provider.get_ohlcv("TATAMOTORS", interval="1wk", period="1y")

        self.assertEqual(len(candles), 20)
        self.assertEqual(candles[0].close, 715.0)
        self.assertIn(cache_key, self.provider._cache)

    def test_07_different_symbols_continue_to_execute_independently(self):
        """7. Different symbols requesting 1wk/1y execute concurrently without blocking."""
        entered_A = threading.Event()
        entered_B = threading.Event()
        release_all = threading.Event()

        df_A = _create_synthetic_candles_df(20, 100.0)
        df_B = _create_synthetic_candles_df(20, 200.0)

        def make_ticker(sym, session=None):
            inst = MagicMock()
            if "RELIANCE" in sym:
                def hist_A(period, interval):
                    entered_A.set()
                    release_all.wait(timeout=5.0)
                    return df_A
                inst.history.side_effect = hist_A
            else:
                def hist_B(period, interval):
                    entered_B.set()
                    release_all.wait(timeout=5.0)
                    return df_B
                inst.history.side_effect = hist_B
            return inst

        with patch("yfinance.Ticker", side_effect=make_ticker):
            t_A = threading.Thread(target=self.provider.get_ohlcv, args=("RELIANCE", "1wk", "1y"))
            t_B = threading.Thread(target=self.provider.get_ohlcv, args=("INFY", "1wk", "1y"))

            t_A.start()
            t_B.start()

            self.assertTrue(entered_A.wait(timeout=3.0))
            self.assertTrue(entered_B.wait(timeout=3.0))

            release_all.set()
            t_A.join(timeout=3.0)
            t_B.join(timeout=3.0)

        self.assertIn("RELIANCE.NS_1wk_1y", self.provider._cache)
        self.assertIn("INFY.NS_1wk_1y", self.provider._cache)
        self.assertEqual(len(self.provider._in_flight), 0)

    def test_08_actual_mocked_request_counts_for_chosen_approach(self):
        """8. Verification of actual request counts under Approach D."""
        # If pre-cached (as in Swing mode), request count is strictly 0
        self.provider._cache["SBIN.NS_1wk_1y"] = {
            "timestamp": time.time(),
            "data": [
                OHLCV(datetime.now() - timedelta(weeks=20 - i), 500, 510, 490, 505.0, 1000)
                for i in range(20)
            ],
            "interval": "1wk",
            "period": "1y",
        }

        with patch("yfinance.Ticker") as mock_cls:
            candles = self.provider.get_ohlcv("SBIN", interval="1wk", period="1y")
            self.assertEqual(len(candles), 20)
            mock_cls.assert_not_called()  # 0 network requests

        # When uncached, exactly 1 network request occurs and is then cached
        valid_df = _create_synthetic_candles_df(52, 600.0)
        mock_ticker = MagicMock()
        mock_ticker.history.return_value = valid_df

        with patch("yfinance.Ticker", return_value=mock_ticker) as mock_cls:
            self.provider.get_ohlcv("HDFCBANK", interval="1wk", period="1y")
            self.assertEqual(mock_cls.call_count, 1)

            # Subsequent call within same scan / lifecycle reuses cache
            self.provider.get_ohlcv("HDFCBANK", interval="1wk", period="1y")
            self.assertEqual(mock_cls.call_count, 1)

    def test_09_no_unnecessary_precache_for_all_184_symbols_when_small_subset_needs_it(self):
        """9. Small candidate subset (e.g. 5 stocks) queries only 5 keys, avoiding 184 bulk pre-cache."""
        # Verify that evaluating a subset of 5 candidates in Approach D makes at most 5 requests,
        # rather than initiating a 184-symbol bulk pre-cache (which would require 8 chunked batch requests).
        valid_df = _create_synthetic_candles_df(52, 100.0)
        mock_ticker = MagicMock()
        mock_ticker.history.return_value = valid_df

        candidates = ["STOCK_1", "STOCK_2", "STOCK_3", "STOCK_4", "STOCK_5"]

        with patch("yfinance.Ticker", return_value=mock_ticker) as mock_cls:
            for sym in candidates:
                self.provider.get_ohlcv(sym, interval="1wk", period="1y")

            self.assertEqual(mock_cls.call_count, 5)

        # Verify only the 5 candidate keys were cached, not all 184 symbols
        self.assertEqual(len(self.provider._cache), 5)


if __name__ == "__main__":
    unittest.main()

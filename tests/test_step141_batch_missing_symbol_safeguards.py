"""
tests/test_step141_batch_missing_symbol_safeguards.py

STEP 141 regression test suite:
Safeguards for missing symbols, omitted tickers, and all-NaN batch responses
in YahooFinanceProvider.

Tests:
1. Symbol present with valid data.
2. Symbol omitted from batch response allows individual fallback.
3. Symbol returned with all-NaN data allows individual fallback.
4. Partial batch success preserves valid symbols.
5. Missing symbol behavior does not create uncontrolled repeated requests.
6. Legitimate individual fallback remains safe.
7. Retry behavior is bounded and negative cache expires.
8. Stale cache is preserved on failed refresh with negative cache.
9. Cache entries remain isolated by symbol, timeframe and period.
10. Existing STEP 135–140 behaviors remain unchanged.
"""

import unittest
from unittest.mock import patch, MagicMock
import pandas as pd
import numpy as np
import time
from datetime import datetime, timedelta

from market.yahoo_provider import (
    YahooFinanceProvider,
    DEFAULT_PRECACHE_CHUNK_SIZE,
    DEFAULT_PRECACHE_CHUNK_DELAY,
    DEFAULT_PRECACHE_MAX_RETRIES,
    DEFAULT_PRECACHE_BACKOFF_DELAYS,
    DEFAULT_NEGATIVE_CACHE_TTL
)
from market.data_provider import OHLCV


def _create_synthetic_candles_df(rows: int = 5, nan_all: bool = False) -> pd.DataFrame:
    """Helper to create a realistic OHLCV DataFrame."""
    dates = pd.date_range("2026-01-01", periods=rows, freq="1D")
    if nan_all:
        data = {
            "Open": [np.nan] * rows,
            "High": [np.nan] * rows,
            "Low": [np.nan] * rows,
            "Close": [np.nan] * rows,
            "Volume": [np.nan] * rows
        }
    else:
        data = {
            "Open": [100.0 + i for i in range(rows)],
            "High": [105.0 + i for i in range(rows)],
            "Low": [95.0 + i for i in range(rows)],
            "Close": [102.0 + i for i in range(rows)],
            "Volume": [1000 + i * 10 for i in range(rows)]
        }
    return pd.DataFrame(data, index=dates)


class TestStep141BatchMissingSymbolSafeguards(unittest.TestCase):
    """Test suite for STEP 141 missing symbol and all-NaN batch safeguards."""

    def setUp(self):
        self.provider = YahooFinanceProvider()
        self.provider.connect()
        self.provider._cache.clear()
        self.provider._negative_cache.clear()
        self.provider._batch_misses.clear()

    def tearDown(self):
        self.provider.disconnect()

    def test_01_symbol_present_with_valid_data(self):
        """1. Symbol present with valid data in batch download is properly cached."""
        sym_df = _create_synthetic_candles_df(30)
        multi_df = pd.concat({"RELIANCE.NS": sym_df}, axis=1)

        with patch("yfinance.download", return_value=multi_df):
            self.provider.pre_cache(["RELIANCE"], interval="1d", period="3mo")

        cache_key = "RELIANCE.NS_1d_3mo"
        self.assertIn(cache_key, self.provider._cache)
        self.assertEqual(len(self.provider._cache[cache_key]["data"]), 30)
        self.assertNotIn(cache_key, self.provider._negative_cache)
        self.assertNotIn(cache_key, self.provider._batch_misses)

        # Retrieving OHLCV uses cache without invoking Ticker network call
        with patch("yfinance.Ticker") as mock_ticker:
            candles = self.provider.get_ohlcv("RELIANCE", interval="1d", period="3mo")
            mock_ticker.assert_not_called()
            self.assertEqual(len(candles), 30)
            self.assertEqual(candles[-1].close, 131.0)

    def test_02_symbol_omitted_from_batch_response_allows_individual_fallback(self):
        """2. Symbol omitted from batch response records a batch miss and allows individual fallback."""
        # Batch download returns empty dataframe or dataframe with other symbols, omitting TCS.NS
        empty_df = pd.DataFrame()

        with patch("yfinance.download", return_value=empty_df):
            self.provider.pre_cache(["TCS"], interval="1d", period="3mo")

        cache_key = "TCS.NS_1d_3mo"
        self.assertNotIn(cache_key, self.provider._cache)
        self.assertIn(cache_key, self.provider._batch_misses)
        self.assertNotIn(cache_key, self.provider._negative_cache)  # Not negative-cached yet
        self.assertEqual(self.provider.stats["batch_misses"], 1)

        # Individual fallback is permitted and succeeds
        fallback_df = _create_synthetic_candles_df(30)
        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.return_value = fallback_df

        with patch("yfinance.Ticker", return_value=mock_ticker_inst):
            candles = self.provider.get_ohlcv("TCS", interval="1d", period="3mo")
            mock_ticker_inst.history.assert_called_once()
            self.assertEqual(len(candles), 30)

        # Successfully fetched data is now cached and cleared from misses
        self.assertIn(cache_key, self.provider._cache)
        self.assertNotIn(cache_key, self.provider._batch_misses)
        self.assertNotIn(cache_key, self.provider._negative_cache)

    def test_03_symbol_returned_with_all_nan_data_allows_individual_fallback(self):
        """3. Symbol returned with all-NaN data in batch is treated as a miss, allowing fallback."""
        nan_df = _create_synthetic_candles_df(5, nan_all=True)
        multi_df = pd.concat({"INFY.NS": nan_df}, axis=1)

        with patch("yfinance.download", return_value=multi_df):
            self.provider.pre_cache(["INFY"], interval="1d", period="3mo")

        cache_key = "INFY.NS_1d_3mo"
        self.assertNotIn(cache_key, self.provider._cache)
        self.assertIn(cache_key, self.provider._batch_misses)
        self.assertNotIn(cache_key, self.provider._negative_cache)

        # Individual fallback works when Ticker returns real data
        valid_df = _create_synthetic_candles_df(30)
        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.return_value = valid_df

        with patch("yfinance.Ticker", return_value=mock_ticker_inst):
            candles = self.provider.get_ohlcv("INFY", interval="1d", period="3mo")
            self.assertEqual(len(candles), 30)

        self.assertIn(cache_key, self.provider._cache)
        self.assertNotIn(cache_key, self.provider._batch_misses)

    def test_04_partial_batch_success_preserves_valid_symbols(self):
        """4. Partial batch success preserves valid symbols while flagging missing ones."""
        valid_df = _create_synthetic_candles_df(30)
        # MultiIndex containing RELIANCE.NS, but omitting DELISTED.NS
        multi_df = pd.concat({"RELIANCE.NS": valid_df}, axis=1)

        with patch("yfinance.download", return_value=multi_df):
            self.provider.pre_cache(["RELIANCE", "DELISTED"], interval="1d", period="3mo")

        self.assertIn("RELIANCE.NS_1d_3mo", self.provider._cache)
        self.assertNotIn("DELISTED.NS_1d_3mo", self.provider._cache)
        self.assertIn("DELISTED.NS_1d_3mo", self.provider._batch_misses)
        self.assertEqual(self.provider.stats["successful_downloads"], 1)
        self.assertEqual(self.provider.stats["batch_misses"], 1)

    def test_05_missing_symbol_does_not_create_uncontrolled_repeated_requests(self):
        """5. Failed fallback enters bounded negative cache, preventing repeated requests."""
        # Symbol omitted from batch
        with patch("yfinance.download", return_value=pd.DataFrame()):
            self.provider.pre_cache(["DELISTED"], interval="1d", period="3mo")

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.return_value = pd.DataFrame()  # Empty response

        # Call 1: Individual fallback is attempted (1 network call made)
        with patch("yfinance.Ticker", return_value=mock_ticker_inst) as mock_ticker_cls:
            candles_1 = self.provider.get_ohlcv("DELISTED", interval="1d", period="3mo")
            self.assertEqual(candles_1, [])
            self.assertEqual(mock_ticker_cls.call_count, 1)

        cache_key = "DELISTED.NS_1d_3mo"
        self.assertIn(cache_key, self.provider._negative_cache)

        # Call 2: Negative cache HIT — ZERO network calls made
        with patch("yfinance.Ticker", return_value=mock_ticker_inst) as mock_ticker_cls:
            candles_2 = self.provider.get_ohlcv("DELISTED", interval="1d", period="3mo")
            self.assertEqual(candles_2, [])
            mock_ticker_cls.assert_not_called()

        # Call 3: Negative cache HIT — ZERO network calls made
        with patch("yfinance.Ticker", return_value=mock_ticker_inst) as mock_ticker_cls:
            candles_3 = self.provider.get_ohlcv("DELISTED", interval="1d", period="3mo")
            self.assertEqual(candles_3, [])
            mock_ticker_cls.assert_not_called()

        self.assertEqual(self.provider.stats["negative_cache_hits"], 2)

    def test_06_legitimate_individual_fallback_remains_safe(self):
        """6. Legitimate individual fallback without pre-caching remains functional and safe."""
        valid_df = _create_synthetic_candles_df(30)
        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.return_value = valid_df

        with patch("yfinance.Ticker", return_value=mock_ticker_inst):
            candles = self.provider.get_ohlcv("SBIN", interval="1d", period="3mo")
            self.assertEqual(len(candles), 30)

        cache_key = "SBIN.NS_1d_3mo"
        self.assertIn(cache_key, self.provider._cache)
        self.assertNotIn(cache_key, self.provider._negative_cache)
        self.assertEqual(self.provider.stats["successful_downloads"], 1)

    def test_07_retry_behavior_is_bounded_and_negative_cache_expires(self):
        """7. Negative cache TTL is strictly bounded; expired entries trigger retry."""
        self.provider._negative_cache_ttl = 0.05  # 50ms TTL for fast testing

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.return_value = pd.DataFrame()  # Empty

        with patch("yfinance.Ticker", return_value=mock_ticker_inst):
            # Attempt 1 -> enters negative cache
            self.provider.get_ohlcv("TEMP_FAIL", interval="1d", period="3mo")

        cache_key = "TEMP_FAIL.NS_1d_3mo"
        self.assertIn(cache_key, self.provider._negative_cache)

        # Immediate call hits negative cache
        with patch("yfinance.Ticker") as mock_ticker_cls:
            self.provider.get_ohlcv("TEMP_FAIL", interval="1d", period="3mo")
            mock_ticker_cls.assert_not_called()

        # Wait for TTL to expire
        time.sleep(0.06)

        # Call after expiration clears negative cache and attempts new network request
        valid_df = _create_synthetic_candles_df(30)
        mock_recovery_ticker = MagicMock()
        mock_recovery_ticker.history.return_value = valid_df

        with patch("yfinance.Ticker", return_value=mock_recovery_ticker):
            candles = self.provider.get_ohlcv("TEMP_FAIL", interval="1d", period="3mo")
            mock_recovery_ticker.history.assert_called_once()
            self.assertEqual(len(candles), 30)

        self.assertIn(cache_key, self.provider._cache)
        self.assertNotIn(cache_key, self.provider._negative_cache)

    def test_08_stale_cache_preserved_on_failed_refresh_with_negative_cache(self):
        """8. Stale cache is preserved on failed refresh and served on negative-cache hits."""
        cache_key = "TATAMOTORS.NS_1d_3mo"
        stale_candles = [
            OHLCV(datetime(2026, 1, 1) + timedelta(days=i), 500.0, 510.0, 495.0, 505.0, 10000)
            for i in range(30)
        ]
        # Populate expired entry
        self.provider._cache[cache_key] = {
            "timestamp": time.time() - 2000.0,  # Expired
            "data": stale_candles,
            "interval": "1d",
            "period": "3mo",
        }

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.side_effect = Exception("429 Too Many Requests")

        # 1st call: Refresh fails, but stale data is preserved and served (STEP 137)
        with patch("yfinance.Ticker", return_value=mock_ticker_inst):
            candles = self.provider.get_ohlcv("TATAMOTORS", interval="1d", period="3mo")
            self.assertEqual(len(candles), 30)
            self.assertEqual(candles[0].close, 505.0)

        # Negative cache is now active for this key
        self.assertIn(cache_key, self.provider._negative_cache)

        # 2nd call: Negative cache HIT -> serves stale cached data without network call
        with patch("yfinance.Ticker") as mock_ticker_cls:
            candles_2 = self.provider.get_ohlcv("TATAMOTORS", interval="1d", period="3mo")
            mock_ticker_cls.assert_not_called()
            self.assertEqual(len(candles_2), 30)
            self.assertEqual(candles_2[0].close, 505.0)

        self.assertEqual(self.provider.stats["negative_cache_hits"], 1)

    def test_09_cache_entries_remain_isolated_by_symbol_timeframe_and_period(self):
        """9. Negative cache entries are isolated by symbol, interval, and period."""
        # Deliberately fail 5m 1mo for RELIANCE
        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.return_value = pd.DataFrame()

        with patch("yfinance.Ticker", return_value=mock_ticker_inst):
            self.provider.get_ohlcv("RELIANCE", interval="5m", period="1mo")

        self.assertIn("RELIANCE.NS_5m_1mo", self.provider._negative_cache)
        self.assertNotIn("RELIANCE.NS_15m_1mo", self.provider._negative_cache)
        self.assertNotIn("RELIANCE.NS_1h_1mo", self.provider._negative_cache)
        self.assertNotIn("INFY.NS_5m_1mo", self.provider._negative_cache)

        # 15m fetch for RELIANCE is NOT blocked by 5m negative cache
        valid_15m = _create_synthetic_candles_df(4)
        mock_ticker_15m = MagicMock()
        mock_ticker_15m.history.return_value = valid_15m

        with patch("yfinance.Ticker", return_value=mock_ticker_15m):
            candles_15m = self.provider.get_ohlcv("RELIANCE", interval="15m", period="1mo")
            self.assertEqual(len(candles_15m), 4)

    def test_10_step135_step140_behaviors_preserved(self):
        """10. Existing STEP 135-140 behaviors remain strictly preserved."""
        # STEP 135: pre-cache chunking & backoff attributes
        self.assertEqual(self.provider.precache_chunk_size, DEFAULT_PRECACHE_CHUNK_SIZE)
        self.assertEqual(self.provider.precache_chunk_delay, DEFAULT_PRECACHE_CHUNK_DELAY)
        self.assertEqual(self.provider.precache_max_retries, DEFAULT_PRECACHE_MAX_RETRIES)
        self.assertEqual(self.provider.precache_backoff_delays, DEFAULT_PRECACHE_BACKOFF_DELAYS)

        # STEP 137: 429 tracking on single ticker
        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.side_effect = Exception("429 Too Many Requests")
        with patch("yfinance.Ticker", return_value=mock_ticker_inst):
            self.provider.get_ohlcv("RATELIMITED", interval="1d", period="3mo")
        self.assertEqual(self.provider.stats["http_429"], 1)

        # STEP 139: get_last_price strictly ignores 1h/1d cache and only uses 1m/5m/15m
        self.provider._cache["TEST.NS_1d_3mo"] = {
            "timestamp": time.time(),
            "data": [OHLCV(datetime.now(), 100, 100, 100, 999.0, 1000)]
        }
        mock_ticker_ltp = MagicMock()
        mock_ticker_ltp.fast_info.__getitem__.return_value = 555.0
        with patch("yfinance.Ticker", return_value=mock_ticker_ltp):
            ltp = self.provider.get_last_price("TEST")
            self.assertEqual(ltp, 555.0)  # 1d cache is ignored, fast_info is used


if __name__ == "__main__":
    unittest.main()

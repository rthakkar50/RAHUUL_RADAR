import unittest
import time
from unittest.mock import patch, MagicMock
import pandas as pd
from datetime import datetime, timedelta
import requests

from market.yahoo_provider import YahooFinanceProvider
from market.data_provider import OHLCV


def _make_candles(count: int, close_price: float, start_dt: datetime = datetime(2026, 10, 1, 9, 15)):
    return [
        OHLCV(
            timestamp=start_dt + timedelta(days=i),
            open=close_price - 5.0,
            high=close_price + 10.0,
            low=close_price - 15.0,
            close=close_price,
            volume=30000,
        )
        for i in range(count)
    ]


class TestStep137YahooStaleCacheFallback(unittest.TestCase):

    def setUp(self):
        self.provider = YahooFinanceProvider()
        self.provider._cache = {}
        # Avoid disk writes during tests
        self.provider._save_disk_cache = MagicMock()

    # -------------------------------------------------------------------------
    # 1. A fresh cache entry is returned without a network request
    # -------------------------------------------------------------------------
    def test_01_fresh_cache_entry_returned_without_network_request(self):
        """Verify that an unexpired cache entry is returned directly without querying yfinance."""
        cache_key = "RELIANCE.NS_1d_3mo"
        self.provider._cache[cache_key] = {
            'timestamp': time.time() - 100,  # 100s old < 900s TTL
            'data': _make_candles(30, 2510.0, datetime(2026, 10, 1, 9, 15)),
            'interval': '1d',
            'period': '3mo',
        }

        with patch("yfinance.Ticker") as mock_ticker:
            result = self.provider.get_ohlcv("RELIANCE", interval="1d", period="3mo")
            mock_ticker.assert_not_called()
            self.assertEqual(len(result), 30)
            self.assertEqual(result[0].close, 2510.0)
            self.assertEqual(self.provider.stats["cache_hits"], 1)

    # -------------------------------------------------------------------------
    # 2. An expired cache entry is retained while refresh is attempted
    # -------------------------------------------------------------------------
    def test_02_expired_cache_entry_retained_during_refresh_attempt(self):
        """Verify that an expired entry is NOT eagerly deleted before the network call."""
        cache_key = "TCS.NS_1d_3mo"
        self.provider._cache[cache_key] = {
            'timestamp': time.time() - 2500,  # Expired (> 900s)
            'data': _make_candles(30, 3810.0, datetime(2026, 9, 20, 9, 15)),
            'interval': '1d',
            'period': '3mo',
        }

        was_retained_during_network_call = [False]

        def spy_history(**kwargs):
            # Inspect provider cache while network request is executing
            if cache_key in self.provider._cache:
                was_retained_during_network_call[0] = True
            return pd.DataFrame()

        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = spy_history
            mock_ticker.return_value = mock_inst

            self.provider.get_ohlcv("TCS", interval="1d", period="3mo")
            self.assertTrue(was_retained_during_network_call[0])

    # -------------------------------------------------------------------------
    # 3. An expired entry plus successful refresh returns fresh data and updates timestamp
    # -------------------------------------------------------------------------
    def test_03_expired_entry_plus_successful_refresh_updates_cache(self):
        """Verify that when refresh succeeds, fresh data replaces stale data and updates timestamp."""
        cache_key = "INFY.NS_1d_3mo"
        stale_ts = time.time() - 3000
        self.provider._cache[cache_key] = {
            'timestamp': stale_ts,
            'data': _make_candles(30, 1405.0, datetime(2026, 9, 1, 9, 15)),
            'interval': '1d',
            'period': '3mo',
        }

        fresh_dates = pd.date_range('2026-10-01', periods=30, freq='1D')
        fresh_df = pd.DataFrame({
            'Open': [1500.0] * 30, 'High': [1520.0] * 30, 'Low': [1490.0] * 30,
            'Close': [1515.0] * 30, 'Volume': [80000] * 30
        }, index=fresh_dates)

        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.return_value = fresh_df
            mock_ticker.return_value = mock_inst

            result = self.provider.get_ohlcv("INFY", interval="1d", period="3mo")
            self.assertEqual(len(result), 30)
            self.assertEqual(result[0].close, 1515.0)

            # Timestamp must be updated to current time
            new_ts = self.provider._cache[cache_key]['timestamp']
            self.assertGreater(new_ts, stale_ts)
            self.assertEqual(self.provider._cache[cache_key]['data'][0].close, 1515.0)
            self.assertEqual(self.provider.stats["success"], 1)

    # -------------------------------------------------------------------------
    # 4. An expired entry plus HTTP 429 returns stale data and preserves the cache entry
    # -------------------------------------------------------------------------
    def test_04_expired_entry_plus_http_429_returns_stale_fallback(self):
        """Verify that HTTP 429 serves stale cached data and preserves the cache entry."""
        cache_key = "SBIN.NS_1d_3mo"
        stale_ts = time.time() - 4000
        self.provider._cache[cache_key] = {
            'timestamp': stale_ts,
            'data': _make_candles(30, 555.0, datetime(2026, 9, 15, 9, 15)),
            'interval': '1d',
            'period': '3mo',
        }

        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = Exception("429 Client Error: Too Many Requests")
            mock_ticker.return_value = mock_inst

            result = self.provider.get_ohlcv("SBIN", interval="1d", period="3mo")

            # Must return stale candles
            self.assertEqual(len(result), 30)
            self.assertEqual(result[0].close, 555.0)

            # Cache key must still exist
            self.assertIn(cache_key, self.provider._cache)
            # Failure counters must be updated
            self.assertEqual(self.provider.stats["http_429"], 1)
            self.assertEqual(self.provider.stats["failure"], 1)

    # -------------------------------------------------------------------------
    # 5. An expired entry plus timeout returns stale data and preserves the cache entry
    # -------------------------------------------------------------------------
    def test_05_expired_entry_plus_timeout_returns_stale_fallback(self):
        """Verify that connection timeout serves stale cached data and preserves entry."""
        cache_key = "HDFCBANK.NS_1d_3mo"
        self.provider._cache[cache_key] = {
            'timestamp': time.time() - 2000,
            'data': _make_candles(30, 1610.0, datetime(2026, 9, 15, 9, 15)),
            'interval': '1d',
            'period': '3mo',
        }

        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = requests.exceptions.Timeout("Read timed out")
            mock_ticker.return_value = mock_inst

            result = self.provider.get_ohlcv("HDFCBANK", interval="1d", period="3mo")

            self.assertEqual(len(result), 30)
            self.assertEqual(result[0].close, 1610.0)
            self.assertIn(cache_key, self.provider._cache)
            self.assertEqual(self.provider.stats["failure"], 1)

    # -------------------------------------------------------------------------
    # 6. An expired entry plus an empty DataFrame returns stale data
    # -------------------------------------------------------------------------
    def test_06_expired_entry_plus_empty_dataframe_returns_stale_fallback(self):
        """Verify that empty DataFrame returns stale cached data as fallback."""
        cache_key = "ICICIBANK.NS_1d_3mo"
        self.provider._cache[cache_key] = {
            'timestamp': time.time() - 2000,
            'data': _make_candles(30, 955.0, datetime(2026, 9, 15, 9, 15)),
            'interval': '1d',
            'period': '3mo',
        }

        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.return_value = pd.DataFrame()
            mock_ticker.return_value = mock_inst

            result = self.provider.get_ohlcv("ICICIBANK", interval="1d", period="3mo")

            self.assertEqual(len(result), 30)
            self.assertEqual(result[0].close, 955.0)
            self.assertIn(cache_key, self.provider._cache)
            self.assertEqual(self.provider.stats["failure"], 1)

    # -------------------------------------------------------------------------
    # 7. An expired entry plus another refresh exception preserves stale data
    # -------------------------------------------------------------------------
    def test_07_expired_entry_plus_other_exception_preserves_stale_data(self):
        """Verify that general network or runtime exception preserves stale data."""
        cache_key = "AXISBANK.NS_1d_3mo"
        self.provider._cache[cache_key] = {
            'timestamp': time.time() - 2000,
            'data': _make_candles(30, 1060.0, datetime(2026, 9, 15, 9, 15)),
            'interval': '1d',
            'period': '3mo',
        }

        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = RuntimeError("Internal API failure")
            mock_ticker.return_value = mock_inst

            result = self.provider.get_ohlcv("AXISBANK", interval="1d", period="3mo")

            self.assertEqual(len(result), 30)
            self.assertEqual(result[0].close, 1060.0)
            self.assertIn(cache_key, self.provider._cache)
            self.assertEqual(self.provider.stats["failure"], 1)

    # -------------------------------------------------------------------------
    # 8. Failure without any existing cache preserves the current behavior
    # -------------------------------------------------------------------------
    def test_08_failure_without_existing_cache_returns_empty_list(self):
        """Verify that when no cache exists and fetch fails, returns [] without crash."""
        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = Exception("HTTP 404 Not Found")
            mock_ticker.return_value = mock_inst

            result = self.provider.get_ohlcv("UNKNOWN_SYM", interval="1d", period="3mo")
            self.assertEqual(result, [])
            self.assertNotIn("UNKNOWN_SYM.NS_1d_3mo", self.provider._cache)
            self.assertEqual(self.provider.stats["failure"], 1)

    # -------------------------------------------------------------------------
    # 9. A failed refresh does not reset the original stale entry timestamp
    # -------------------------------------------------------------------------
    def test_09_failed_refresh_does_not_reset_stale_timestamp(self):
        """Verify that fallback to stale cache preserves the original timestamp unmodified."""
        cache_key = "KOTAKBANK.NS_1d_3mo"
        original_stale_ts = time.time() - 3600
        self.provider._cache[cache_key] = {
            'timestamp': original_stale_ts,
            'data': _make_candles(30, 1760.0, datetime(2026, 9, 15, 9, 15)),
            'interval': '1d',
            'period': '3mo',
        }

        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = Exception("Rate limit exceeded")
            mock_ticker.return_value = mock_inst

            self.provider.get_ohlcv("KOTAKBANK", interval="1d", period="3mo")

            # Timestamp must NOT have been updated to time.time()
            self.assertEqual(self.provider._cache[cache_key]['timestamp'], original_stale_ts)

    # -------------------------------------------------------------------------
    # 10. Cache entries for different symbols/timeframes are not mixed
    # -------------------------------------------------------------------------
    def test_10_cache_entries_for_different_symbols_and_timeframes_isolated(self):
        """Verify that stale fallback in one timeframe/symbol does not cross-pollute others."""
        self.provider._cache["RELIANCE.NS_1d_3mo"] = {
            'timestamp': time.time() - 2000,
            'data': _make_candles(30, 2505, datetime(2026, 9, 1)),
            'interval': '1d',
            'period': '3mo',
        }
        self.provider._cache["RELIANCE.NS_5m_5d"] = {
            'timestamp': time.time() - 100,
            'data': _make_candles(20, 2525, datetime(2026, 11, 1, 9, 15)),
            'interval': '5m',
            'period': '5d',
        }
        self.provider._cache["TCS.NS_1d_3mo"] = {
            'timestamp': time.time() - 100,
            'data': _make_candles(30, 3810, datetime(2026, 10, 1)),
            'interval': '1d',
            'period': '3mo',
        }

        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = Exception("Connection refused")
            mock_ticker.return_value = mock_inst

            res = self.provider.get_ohlcv("RELIANCE", interval="1d", period="3mo")
            self.assertEqual(res[0].close, 2505)

            # Other keys must remain completely unaffected
            self.assertEqual(self.provider._cache["RELIANCE.NS_5m_5d"]['data'][0].close, 2525)
            self.assertEqual(self.provider._cache["TCS.NS_1d_3mo"]['data'][0].close, 3810)

    # -------------------------------------------------------------------------
    # 11. Existing failure counters are updated exactly once
    # -------------------------------------------------------------------------
    def test_11_failure_counters_updated_exactly_once(self):
        """Verify that failure stats are incremented exactly once per failed call."""
        stale_candle = OHLCV(datetime(2026, 10, 1), 400, 405, 395, 402, 500)
        cache_key = "WIPRO.NS_1d_3mo"
        self.provider._cache[cache_key] = {
            'timestamp': time.time() - 2000,
            'data': [stale_candle]
        }

        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = Exception("429 Too Many Requests")
            mock_ticker.return_value = mock_inst

            self.provider.get_ohlcv("WIPRO", interval="1d", period="3mo")

            self.assertEqual(self.provider.stats["failure"], 1)
            self.assertEqual(self.provider.stats["failed_symbols"], 1)
            self.assertEqual(self.provider.stats["http_429"], 1)

    # -------------------------------------------------------------------------
    # 12. A newer cache entry written by another request is not deleted by failing request
    # -------------------------------------------------------------------------
    def test_12_newer_cache_entry_written_by_another_request_not_overwritten(self):
        """Verify thread-safety: a newer entry written concurrently is preserved on failure."""
        stale_candles = _make_candles(30, 102, datetime(2026, 9, 1))
        fresh_concurrent_candles = _make_candles(30, 114, datetime(2026, 10, 1))

        cache_key = "BAJFINANCE.NS_1d_3mo"
        stale_ts = time.time() - 2000
        self.provider._cache[cache_key] = {
            'timestamp': stale_ts,
            'data': stale_candles,
            'interval': '1d',
            'period': '3mo',
        }

        def concurrent_writer_side_effect(**kwargs):
            # Simulate another thread successfully updating the cache
            self.provider._cache[cache_key] = {
                'timestamp': time.time(),
                'data': fresh_concurrent_candles,
                'interval': '1d',
                'period': '3mo',
            }
            # This thread fails
            raise requests.exceptions.Timeout("Timeout")

        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = concurrent_writer_side_effect
            mock_ticker.return_value = mock_inst

            result = self.provider.get_ohlcv("BAJFINANCE", interval="1d", period="3mo")

            # Must return the newer concurrent entry, not the stale one
            self.assertEqual(len(result), 30)
            self.assertEqual(result[0].close, 114)
            self.assertEqual(self.provider._cache[cache_key]['data'][0].close, 114)


if __name__ == "__main__":
    unittest.main()

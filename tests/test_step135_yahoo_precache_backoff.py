import unittest
import time
from unittest.mock import patch, MagicMock, call
import pandas as pd
from datetime import datetime
import requests

from market.yahoo_provider import (
    YahooFinanceProvider,
    is_transient_error,
    DEFAULT_PRECACHE_CHUNK_SIZE,
    DEFAULT_PRECACHE_CHUNK_DELAY,
    DEFAULT_PRECACHE_MAX_RETRIES,
    DEFAULT_PRECACHE_BACKOFF_DELAYS,
)
from market.data_provider import OHLCV

try:
    from yfinance.exceptions import YFRateLimitError, YFInvalidPeriodError
except ImportError:
    YFRateLimitError = None
    YFInvalidPeriodError = None


def make_multi_mock_df(symbols, num_candles=5):
    """Generates a mock MultiIndex DataFrame matching yf.download(group_by='ticker')."""
    tuples = []
    for s in symbols:
        for f in ['Open', 'High', 'Low', 'Close', 'Volume']:
            tuples.append((s, f))
    cols = pd.MultiIndex.from_tuples(tuples)
    data = []
    base_time = pd.Timestamp("2026-10-30 09:15:00")
    times = [base_time + pd.Timedelta(minutes=5 * i) for i in range(num_candles)]
    for i in range(num_candles):
        row = []
        for s_idx, s in enumerate(symbols):
            base_p = 100.0 + s_idx * 50.0 + i
            row.extend([base_p, base_p + 5.0, base_p - 1.0, base_p + 4.0, 1000 + i * 10])
        data.append(row)
    return pd.DataFrame(data, index=times, columns=cols)


def make_single_mock_df(num_candles=5):
    """Generates a mock single-ticker DataFrame matching yf.download for 1 ticker."""
    base_time = pd.Timestamp("2026-10-30 09:15:00")
    times = [base_time + pd.Timedelta(minutes=5 * i) for i in range(num_candles)]
    data = {
        'Open': [100.0 + i for i in range(num_candles)],
        'High': [105.0 + i for i in range(num_candles)],
        'Low': [99.0 + i for i in range(num_candles)],
        'Close': [104.0 + i for i in range(num_candles)],
        'Volume': [1000 + i * 10 for i in range(num_candles)]
    }
    return pd.DataFrame(data, index=times)


class TestStep135YahooPrecacheBackoff(unittest.TestCase):

    def setUp(self):
        self.provider = YahooFinanceProvider()
        self.provider._cache = {}
        # Avoid disk writes during tests
        self.provider._save_disk_cache = MagicMock()

    # -------------------------------------------------------------------------
    # 1. Successful batch needs no retry
    # -------------------------------------------------------------------------
    @patch("time.sleep")
    @patch("yfinance.download")
    def test_01_successful_batch_needs_no_retry(self, mock_download, mock_sleep):
        """Verify that a successful batch requires no retry or backoff sleep."""
        symbols = ["RELIANCE", "TCS"]
        formatted = ["RELIANCE.NS", "TCS.NS"]
        mock_download.return_value = make_multi_mock_df(formatted, num_candles=30)

        self.provider.pre_cache(symbols, interval="1d", period="3mo")

        self.assertEqual(mock_download.call_count, 1)
        # Sleep should not be called for retry backoff
        for call_arg in mock_sleep.call_args_list:
            self.assertNotIn(call_arg[0][0], DEFAULT_PRECACHE_BACKOFF_DELAYS)

        self.assertIn("RELIANCE.NS_1d_3mo", self.provider._cache)
        self.assertIn("TCS.NS_1d_3mo", self.provider._cache)
        self.assertEqual(len(self.provider._cache["RELIANCE.NS_1d_3mo"]["data"]), 30)
        self.assertEqual(self.provider.stats["failure"], 0)

    # -------------------------------------------------------------------------
    # 2. HTTP 429 triggers the first retry
    # -------------------------------------------------------------------------
    @patch("time.sleep")
    @patch("yfinance.download")
    def test_02_http_429_triggers_first_retry(self, mock_download, mock_sleep):
        """Verify that HTTP 429 triggers the first retry after 2.0s delay."""
        resp_429 = requests.Response()
        resp_429.status_code = 429
        err_429 = requests.exceptions.HTTPError("429 Client Error: Too Many Requests", response=resp_429)

        mock_download.side_effect = [
            err_429,
            make_multi_mock_df(["INFY.NS"], num_candles=30)
        ]

        self.provider.pre_cache(["INFY"], interval="1d", period="3mo")

        self.assertEqual(mock_download.call_count, 2)
        mock_sleep.assert_any_call(2.0)
        self.assertGreaterEqual(self.provider.stats["http_429"], 1)
        self.assertIn("INFY.NS_1d_3mo", self.provider._cache)
        self.assertEqual(len(self.provider._cache["INFY.NS_1d_3mo"]["data"]), 30)

    # -------------------------------------------------------------------------
    # 3. First retry failure triggers the second retry with the correct delay
    # -------------------------------------------------------------------------
    @patch("time.sleep")
    @patch("yfinance.download")
    def test_03_first_retry_failure_triggers_second_retry_with_correct_delay(self, mock_download, mock_sleep):
        """Verify that failure on retry 1 triggers retry 2 with 4.0s backoff delay."""
        err1 = Exception("429 Too Many Requests")
        err2 = requests.exceptions.ConnectionError("Connection aborted by peer")
        success_df = make_multi_mock_df(["WIPRO.NS"], num_candles=30)

        mock_download.side_effect = [err1, err2, success_df]

        self.provider.pre_cache(["WIPRO"], interval="1d", period="3mo")

        self.assertEqual(mock_download.call_count, 3)
        # Check backoff delays: 2.0s then 4.0s
        mock_sleep.assert_has_calls([call(2.0), call(4.0)], any_order=False)
        self.assertIn("WIPRO.NS_1d_3mo", self.provider._cache)
        self.assertEqual(len(self.provider._cache["WIPRO.NS_1d_3mo"]["data"]), 30)

    # -------------------------------------------------------------------------
    # 4. All retries exhausted are logged safely
    # -------------------------------------------------------------------------
    @patch("time.sleep")
    @patch("yfinance.download")
    def test_04_all_retries_exhausted_logged_safely(self, mock_download, mock_sleep):
        """Verify that exhausting all 3 attempts logs safely without crashing and updates failure stats."""
        resp_429 = requests.Response()
        resp_429.status_code = 429
        err = requests.exceptions.HTTPError("429 Client Error", response=resp_429)

        mock_download.side_effect = [err, err, err]

        # Must not raise unhandled exception
        self.provider.pre_cache(["HDFCBANK"], interval="1d", period="3mo")

        self.assertEqual(mock_download.call_count, 3)
        self.assertGreaterEqual(self.provider.stats["failure"], 1)
        self.assertGreaterEqual(self.provider.stats["failed_symbols"], 1)
        self.assertNotIn("HDFCBANK.NS_1d_3mo", self.provider._cache)

    # -------------------------------------------------------------------------
    # 5. Non-transient exceptions are not retried
    # -------------------------------------------------------------------------
    @patch("time.sleep")
    @patch("yfinance.download")
    def test_05_non_transient_exceptions_not_retried(self, mock_download, mock_sleep):
        """Verify that permanent/non-transient errors (e.g. ValueError, 404) are not retried."""
        mock_download.side_effect = ValueError("Invalid interval: 2m is not supported")

        self.provider.pre_cache(["SBIN"], interval="invalid_int", period="3mo")

        # Must attempt exactly once, never retry
        self.assertEqual(mock_download.call_count, 1)
        for call_arg in mock_sleep.call_args_list:
            self.assertNotIn(call_arg[0][0], DEFAULT_PRECACHE_BACKOFF_DELAYS)

        self.assertGreaterEqual(self.provider.stats["failure"], 1)

    # -------------------------------------------------------------------------
    # 6. A transient timeout is retried within the configured limit
    # -------------------------------------------------------------------------
    @patch("time.sleep")
    @patch("yfinance.download")
    def test_06_transient_timeout_retried_within_limit(self, mock_download, mock_sleep):
        """Verify that requests.exceptions.Timeout triggers transient retry within limit."""
        mock_download.side_effect = [
            requests.exceptions.Timeout("Read timed out"),
            make_multi_mock_df(["ICICIBANK.NS"], num_candles=30)
        ]

        self.provider.pre_cache(["ICICIBANK"], interval="1d", period="3mo")

        self.assertEqual(mock_download.call_count, 2)
        mock_sleep.assert_any_call(2.0)
        self.assertIn("ICICIBANK.NS_1d_3mo", self.provider._cache)

    # -------------------------------------------------------------------------
    # 7. Delay occurs between batches, not after the final batch
    # -------------------------------------------------------------------------
    @patch("time.sleep")
    @patch("yfinance.download")
    def test_07_delay_occurs_between_batches_not_after_final_batch(self, mock_download, mock_sleep):
        """Verify that 350ms chunk delay occurs between batches, and NEVER after the final batch."""
        # 50 symbols = 2 batches of 25 (chunk_size=25)
        symbols = [f"SYM{i}" for i in range(50)]
        batch1 = [f"SYM{i}.NS" for i in range(25)]
        batch2 = [f"SYM{i}.NS" for i in range(25, 50)]

        mock_download.side_effect = [
            make_multi_mock_df(batch1, num_candles=1),
            make_multi_mock_df(batch2, num_candles=1)
        ]

        self.provider.pre_cache(symbols, interval="1d", period="3mo")

        self.assertEqual(mock_download.call_count, 2)
        # Check calls to sleep with chunk_delay (0.35)
        chunk_delay_calls = [c for c in mock_sleep.call_args_list if c == call(0.35)]
        # Exactly 1 delay between the 2 batches (NOT 2)
        self.assertEqual(len(chunk_delay_calls), 1)

    # -------------------------------------------------------------------------
    # 8. A successful partial batch preserves all valid symbols
    # -------------------------------------------------------------------------
    @patch("time.sleep")
    @patch("yfinance.download")
    def test_08_successful_partial_batch_preserves_valid_symbols(self, mock_download, mock_sleep):
        """Verify that a partial response caches valid symbols without discarding them or retrying."""
        symbols = ["TCS", "RELIANCE", "DELISTED_TICKER"]
        # Only TCS.NS and RELIANCE.NS are present in df
        df = make_multi_mock_df(["TCS.NS", "RELIANCE.NS"], num_candles=30)
        mock_download.return_value = df

        self.provider.pre_cache(symbols, interval="1d", period="3mo")

        # Should complete in 1 attempt (no retry needed for partial batch)
        self.assertEqual(mock_download.call_count, 1)
        self.assertIn("TCS.NS_1d_3mo", self.provider._cache)
        self.assertIn("RELIANCE.NS_1d_3mo", self.provider._cache)
        self.assertNotIn("DELISTED_TICKER.NS_1d_3mo", self.provider._cache)

    # -------------------------------------------------------------------------
    # 9. A failed refresh never deletes previously valid cached data
    # -------------------------------------------------------------------------
    @patch("time.sleep")
    @patch("yfinance.download")
    def test_09_failed_refresh_never_deletes_previously_valid_cache(self, mock_download, mock_sleep):
        """Verify that a failed refresh or empty response never deletes existing valid cache entries."""
        cache_key = "INFY.NS_1d_3mo"
        existing_candle = OHLCV(
            timestamp=datetime(2026, 10, 29, 15, 30),
            open=1500.0, high=1520.0, low=1495.0, close=1510.0, volume=50000
        )
        # Stale cache entry (> 900s) to force pre_cache to attempt a refresh
        self.provider._cache[cache_key] = {
            'timestamp': time.time() - 2000,
            'data': [existing_candle]
        }

        # Mock download fails completely
        mock_download.side_effect = requests.exceptions.Timeout("Server timed out")

        self.provider.pre_cache(["INFY"], interval="1d", period="3mo")

        # Crucial check: the cache entry must NOT have been deleted!
        self.assertIn(cache_key, self.provider._cache)
        self.assertEqual(self.provider._cache[cache_key]['data'][0].close, 1510.0)

    # -------------------------------------------------------------------------
    # 10. 5m and 15m timeframe cache entries remain isolated
    # -------------------------------------------------------------------------
    @patch("time.sleep")
    @patch("yfinance.download")
    def test_10_5m_and_15m_timeframe_cache_isolated(self, mock_download, mock_sleep):
        """Verify that 5m and 15m cache keys for the same symbol remain completely separate."""
        df_5m = make_multi_mock_df(["RELIANCE.NS"], num_candles=20)
        df_15m = make_multi_mock_df(["RELIANCE.NS"], num_candles=25)

        mock_download.side_effect = [df_5m, df_15m]

        self.provider.pre_cache(["RELIANCE"], interval="5m", period="5d")
        self.provider.pre_cache(["RELIANCE"], interval="15m", period="5d")

        self.assertIn("RELIANCE.NS_5m_5d", self.provider._cache)
        self.assertIn("RELIANCE.NS_15m_5d", self.provider._cache)
        self.assertEqual(len(self.provider._cache["RELIANCE.NS_5m_5d"]["data"]), 20)
        self.assertEqual(len(self.provider._cache["RELIANCE.NS_15m_5d"]["data"]), 25)

    # -------------------------------------------------------------------------
    # 11. No synthetic or incorrect-timeframe candles are created
    # -------------------------------------------------------------------------
    @patch("time.sleep")
    @patch("yfinance.download")
    def test_11_no_synthetic_or_incorrect_candles_created(self, mock_download, mock_sleep):
        """Verify that cached data strictly matches source DataFrame without synthetic insertion."""
        mock_df = make_multi_mock_df(["INFY.NS"], num_candles=20)
        mock_download.return_value = mock_df

        self.provider.pre_cache(["INFY"], interval="1h", period="1mo")

        cached_candles = self.provider._cache["INFY.NS_1h_1mo"]["data"]
        self.assertEqual(len(cached_candles), 20)

        for i, candle in enumerate(cached_candles):
            self.assertEqual(candle.open, float(mock_df[("INFY.NS", "Open")].iloc[i]))
            self.assertEqual(candle.high, float(mock_df[("INFY.NS", "High")].iloc[i]))
            self.assertEqual(candle.low, float(mock_df[("INFY.NS", "Low")].iloc[i]))
            self.assertEqual(candle.close, float(mock_df[("INFY.NS", "Close")].iloc[i]))
            self.assertEqual(candle.volume, int(mock_df[("INFY.NS", "Volume")].iloc[i]))

    # -------------------------------------------------------------------------
    # 12. All calls stay sequential at the batch level
    # -------------------------------------------------------------------------
    @patch("time.sleep")
    @patch("yfinance.download")
    def test_12_all_calls_stay_sequential_at_batch_level(self, mock_download, mock_sleep):
        """Verify that chunk batches execute sequentially with threads=True internal to yfinance."""
        symbols = [f"STOCK_{i}" for i in range(50)]
        batch1_formatted = [f"STOCK_{i}.NS" for i in range(25)]
        batch2_formatted = [f"STOCK_{i}.NS" for i in range(25, 50)]

        execution_log = []

        def side_effect_fn(sym_str, **kwargs):
            execution_log.append({
                "sym_str": sym_str,
                "threads": kwargs.get("threads"),
                "time": time.time()
            })
            if "STOCK_0.NS" in sym_str:
                return make_multi_mock_df(batch1_formatted, num_candles=1)
            else:
                return make_multi_mock_df(batch2_formatted, num_candles=1)

        mock_download.side_effect = side_effect_fn

        self.provider.pre_cache(symbols, interval="1d", period="3mo")

        self.assertEqual(len(execution_log), 2)
        # First batch contained STOCK_0.NS
        self.assertIn("STOCK_0.NS", execution_log[0]["sym_str"])
        self.assertEqual(execution_log[0]["threads"], True)
        # Second batch contained STOCK_25.NS
        self.assertIn("STOCK_25.NS", execution_log[1]["sym_str"])
        self.assertEqual(execution_log[1]["threads"], True)


if __name__ == "__main__":
    unittest.main()

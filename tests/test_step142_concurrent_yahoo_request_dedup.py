"""
tests/test_step142_concurrent_yahoo_request_dedup.py

STEP 142 regression test suite:
Per-cache-key single-flight request coordination to prevent concurrent
duplicate Yahoo Finance network requests.

Tests:
1. Multiple concurrent requests for the same missing key generate exactly one network request.
2. All waiting threads receive the same safe result.
3. Concurrent successful requests generate one network request and reuse positive cache.
4. Concurrent failed requests generate one network request and reuse negative-cache state.
5. Concurrent requests with an existing stale cache preserve stale data.
6. Different symbols can fetch concurrently.
7. Different timeframes for the same symbol remain independently fetchable.
8. Different periods remain independently fetchable.
9. An exception in the owner thread does not leave waiting threads blocked.
10. After the negative-cache TTL expires, one new request is permitted.
11. No deadlock occurs under repeated concurrent test runs.
12. In-flight tracking is cleaned after requests finish.
"""

import unittest
from unittest.mock import patch, MagicMock
import pandas as pd
import numpy as np
import threading
import time
from datetime import datetime, timedelta

from market.yahoo_provider import YahooFinanceProvider
from market.data_provider import OHLCV


def _create_synthetic_candles_df(rows: int = 5, start_price: float = 100.0) -> pd.DataFrame:
    """Helper to create a realistic OHLCV DataFrame."""
    dates = pd.date_range("2026-01-01", periods=rows, freq="1D")
    data = {
        "Open": [start_price + i for i in range(rows)],
        "High": [start_price + 5.0 + i for i in range(rows)],
        "Low": [start_price - 5.0 + i for i in range(rows)],
        "Close": [start_price + 2.0 + i for i in range(rows)],
        "Volume": [1000 + i * 10 for i in range(rows)]
    }
    return pd.DataFrame(data, index=dates)


class TestStep142ConcurrentYahooRequestDedup(unittest.TestCase):
    """Test suite for STEP 142 concurrent Yahoo request deduplication."""

    def setUp(self):
        self.provider = YahooFinanceProvider()
        self.provider.connect()
        self.provider._cache.clear()
        self.provider._negative_cache.clear()
        self.provider._batch_misses.clear()
        self.provider._in_flight.clear()

    def tearDown(self):
        self.provider.disconnect()

    def _patch_provider_ticker(self, *, return_value=None, side_effect=None):
        """Patch only this provider instance; isolate background DataManager sessions.

        The application starts a background DataManager which also calls the
        global yfinance.Ticker symbol. Return a harmless empty-history fixture
        for every other requests.Session so those calls cannot contaminate or
        block this test's per-provider concurrency assertions.
        """
        def isolated_ticker(symbol, *args, **kwargs):
            if kwargs.get("session") is not self.provider._session:
                background = MagicMock()
                background.history.return_value = pd.DataFrame()
                return background
            if side_effect is not None:
                return side_effect(symbol, *args, **kwargs)
            return return_value

        return patch("yfinance.Ticker", side_effect=isolated_ticker)

    def test_01_multiple_concurrent_missing_key_requests_single_network_call(self):
        """1. Multiple concurrent requests for the same missing key generate exactly one network request."""
        entered_network = threading.Event()
        release_network = threading.Event()
        call_count = 0
        call_lock = threading.Lock()

        def mock_history(period, interval):
            nonlocal call_count
            with call_lock:
                call_count += 1
            entered_network.set()
            release_network.wait(timeout=5.0)
            return pd.DataFrame()  # Empty response

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.side_effect = mock_history

        threads = []
        results = [None] * 5

        def worker(idx):
            results[idx] = self.provider.get_ohlcv("UNKNOWN_SYM", interval="1d", period="3mo")

        with self._patch_provider_ticker(return_value=mock_ticker_inst):
            # Launch thread 0 (owner)
            t0 = threading.Thread(target=worker, args=(0,))
            t0.start()
            threads.append(t0)

            # Wait deterministically until thread 0 is inside the network call
            self.assertTrue(entered_network.wait(timeout=3.0), "Owner thread failed to enter network call")

            # Launch waiting threads 1..4 while owner is in-flight
            for i in range(1, 5):
                t = threading.Thread(target=worker, args=(i,))
                t.start()
                threads.append(t)

            # Wait for all 4 waiters to register as dedup_waits
            start_w = time.time()
            while time.time() - start_w < 3.0:
                with self.provider._cache_lock:
                    if self.provider.stats["dedup_waits"] >= 4:
                        break
                time.sleep(0.01)

            # Release the owner thread from the network call
            release_network.set()

            for t in threads:
                t.join(timeout=3.0)
                self.assertFalse(t.is_alive(), "Worker thread hung")

        # Assert exactly ONE network call was executed
        self.assertEqual(call_count, 1)
        self.assertEqual(self.provider.stats["dedup_waits"], 4)
        for res in results:
            self.assertEqual(res, [])
        self.assertEqual(len(self.provider._in_flight), 0)

    def test_02_all_waiting_threads_receive_same_safe_result(self):
        """2. All waiting threads receive the identical result returned by the owner request."""
        entered_network = threading.Event()
        release_network = threading.Event()

        valid_df = _create_synthetic_candles_df(rows=30, start_price=200.0)

        def mock_history(period, interval):
            entered_network.set()
            release_network.wait(timeout=5.0)
            return valid_df

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.side_effect = mock_history

        threads = []
        results = [None] * 4

        def worker(idx):
            results[idx] = self.provider.get_ohlcv("TCS", interval="1d", period="3mo")

        with self._patch_provider_ticker(return_value=mock_ticker_inst):
            t0 = threading.Thread(target=worker, args=(0,))
            t0.start()
            threads.append(t0)

            self.assertTrue(entered_network.wait(timeout=3.0))

            for i in range(1, 4):
                t = threading.Thread(target=worker, args=(i,))
                t.start()
                threads.append(t)

            start_w = time.time()
            while time.time() - start_w < 3.0:
                with self.provider._cache_lock:
                    if self.provider.stats["dedup_waits"] >= 3:
                        break
                time.sleep(0.01)

            release_network.set()

            for t in threads:
                t.join(timeout=3.0)

            self.assertEqual(mock_ticker_inst.history.call_count, 1)

        # All 4 threads received identical candle lists
        for res in results:
            self.assertIsNotNone(res)
            self.assertEqual(len(res), 30)
            self.assertEqual(res[-1].close, 231.0)

    def test_03_concurrent_successful_requests_generate_one_network_request_and_reuse_cache(self):
        """3. Concurrent successful requests generate one network request and reuse positive cache."""
        entered_network = threading.Event()
        release_network = threading.Event()

        valid_df = _create_synthetic_candles_df(rows=30, start_price=500.0)

        def mock_history(period, interval):
            entered_network.set()
            release_network.wait(timeout=5.0)
            return valid_df

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.side_effect = mock_history

        threads = []
        results = [None] * 3

        def worker(idx):
            results[idx] = self.provider.get_ohlcv("INFY", interval="1d", period="3mo")

        with self._patch_provider_ticker(return_value=mock_ticker_inst):
            for i in range(3):
                t = threading.Thread(target=worker, args=(i,))
                threads.append(t)

            threads[0].start()
            self.assertTrue(entered_network.wait(timeout=3.0))

            threads[1].start()
            threads[2].start()

            start_w = time.time()
            while time.time() - start_w < 3.0:
                with self.provider._cache_lock:
                    if self.provider.stats["dedup_waits"] >= 2:
                        break
                time.sleep(0.01)

            release_network.set()

            for t in threads:
                t.join(timeout=3.0)

            self.assertEqual(mock_ticker_inst.history.call_count, 1)

        cache_key = "INFY.NS_1d_3mo"
        self.assertIn(cache_key, self.provider._cache)
        self.assertEqual(len(self.provider._cache[cache_key]["data"]), 30)

    def test_04_concurrent_failed_requests_generate_one_network_request_and_reuse_negative_cache(self):
        """4. Concurrent failed requests generate one network request and reuse negative-cache state."""
        entered_network = threading.Event()
        release_network = threading.Event()

        def mock_history(period, interval):
            entered_network.set()
            release_network.wait(timeout=5.0)
            raise Exception("429 Too Many Requests")

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.side_effect = mock_history

        threads = []
        results = [None] * 3

        def worker(idx):
            results[idx] = self.provider.get_ohlcv("RATELIMITED", interval="1d", period="3mo")

        with self._patch_provider_ticker(return_value=mock_ticker_inst):
            threads.append(threading.Thread(target=worker, args=(0,)))
            threads[0].start()
            self.assertTrue(entered_network.wait(timeout=3.0))

            for i in range(1, 3):
                t = threading.Thread(target=worker, args=(i,))
                threads.append(t)
                t.start()

            start_w = time.time()
            while time.time() - start_w < 3.0:
                with self.provider._cache_lock:
                    if self.provider.stats["dedup_waits"] >= 2:
                        break
                time.sleep(0.01)

            release_network.set()

            for t in threads:
                t.join(timeout=3.0)

            self.assertEqual(mock_ticker_inst.history.call_count, 1)

        cache_key = "RATELIMITED.NS_1d_3mo"
        self.assertIn(cache_key, self.provider._negative_cache)
        for res in results:
            self.assertEqual(res, [])

    def test_05_concurrent_requests_with_existing_stale_cache_preserve_stale_data(self):
        """5. Concurrent requests with an existing stale cache preserve and serve stale data."""
        cache_key = "TATAMOTORS.NS_1d_3mo"
        stale_candles = [
            OHLCV(datetime(2026, 1, 1) + timedelta(days=i), 700.0, 710.0, 690.0, 705.0, 50000)
            for i in range(30)
        ]
        self.provider._cache[cache_key] = {
            "timestamp": time.time() - 2500.0,  # Expired
            "data": stale_candles,
            "interval": "1d",
            "period": "3mo",
        }

        entered_network = threading.Event()
        release_network = threading.Event()

        def mock_history(period, interval):
            entered_network.set()
            release_network.wait(timeout=5.0)
            raise Exception("HTTP 503 Backend Failure")

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.side_effect = mock_history

        threads = []
        results = [None] * 4

        def worker(idx):
            results[idx] = self.provider.get_ohlcv("TATAMOTORS", interval="1d", period="3mo")

        with self._patch_provider_ticker(return_value=mock_ticker_inst):
            threads.append(threading.Thread(target=worker, args=(0,)))
            threads[0].start()
            self.assertTrue(entered_network.wait(timeout=3.0))

            for i in range(1, 4):
                t = threading.Thread(target=worker, args=(i,))
                threads.append(t)
                t.start()

            start_w = time.time()
            while time.time() - start_w < 3.0:
                with self.provider._cache_lock:
                    if self.provider.stats["dedup_waits"] >= 3:
                        break
                time.sleep(0.01)

            release_network.set()

            for t in threads:
                t.join(timeout=3.0)

            self.assertEqual(mock_ticker_inst.history.call_count, 1)

        # All 4 threads received the stale data
        for res in results:
            self.assertEqual(len(res), 30)
            self.assertEqual(res[0].close, 705.0)

        # Stale entry is preserved in cache
        self.assertIn(cache_key, self.provider._cache)
        self.assertEqual(self.provider._cache[cache_key]["data"][0].close, 705.0)

    def test_06_different_symbols_can_fetch_concurrently(self):
        """6. Different symbols can fetch concurrently without global blocking."""
        entered_A = threading.Event()
        entered_B = threading.Event()
        release_all = threading.Event()

        df_A = _create_synthetic_candles_df(30, 100.0)
        df_B = _create_synthetic_candles_df(30, 200.0)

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

        with self._patch_provider_ticker(side_effect=make_ticker):
            t_A = threading.Thread(target=self.provider.get_ohlcv, args=("RELIANCE", "1d", "3mo"))
            t_B = threading.Thread(target=self.provider.get_ohlcv, args=("HDFCBANK", "1d", "3mo"))

            t_A.start()
            t_B.start()

            # BOTH threads must be able to enter their respective network calls concurrently
            self.assertTrue(entered_A.wait(timeout=3.0), "Thread A failed to enter network call")
            self.assertTrue(entered_B.wait(timeout=3.0), "Thread B failed to enter network call concurrently")

            release_all.set()
            t_A.join(timeout=3.0)
            t_B.join(timeout=3.0)

        self.assertIn("RELIANCE.NS_1d_3mo", self.provider._cache)
        self.assertIn("HDFCBANK.NS_1d_3mo", self.provider._cache)
        self.assertEqual(len(self.provider._in_flight), 0)

    def test_07_different_timeframes_same_symbol_fetch_concurrently(self):
        """7. Different timeframes for the same symbol remain independently fetchable."""
        entered_5m = threading.Event()
        entered_15m = threading.Event()
        release_all = threading.Event()

        df_5m = _create_synthetic_candles_df(20, 100.0)
        df_15m = _create_synthetic_candles_df(20, 100.0)

        def mock_history(period, interval):
            if interval == "5m":
                entered_5m.set()
                release_all.wait(timeout=5.0)
                return df_5m
            elif interval == "15m":
                entered_15m.set()
                release_all.wait(timeout=5.0)
                return df_15m
            return pd.DataFrame()

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.side_effect = mock_history

        with self._patch_provider_ticker(return_value=mock_ticker_inst):
            t1 = threading.Thread(target=self.provider.get_ohlcv, args=("WIPRO", "5m", "1mo"))
            t2 = threading.Thread(target=self.provider.get_ohlcv, args=("WIPRO", "15m", "1mo"))

            t1.start()
            t2.start()

            self.assertTrue(entered_5m.wait(timeout=3.0))
            self.assertTrue(entered_15m.wait(timeout=3.0))

            release_all.set()
            t1.join(timeout=3.0)
            t2.join(timeout=3.0)

        self.assertIn("WIPRO.NS_5m_1mo", self.provider._cache)
        self.assertIn("WIPRO.NS_15m_1mo", self.provider._cache)
        self.assertEqual(len(self.provider._in_flight), 0)

    def test_08_different_periods_remain_independently_fetchable(self):
        """8. Different periods for the same symbol and timeframe remain independently fetchable."""
        entered_1mo = threading.Event()
        entered_3mo = threading.Event()
        release_all = threading.Event()

        df_1mo = _create_synthetic_candles_df(20, 50.0)
        df_3mo = _create_synthetic_candles_df(60, 50.0)

        def mock_history(period, interval):
            if period == "1mo":
                entered_1mo.set()
                release_all.wait(timeout=5.0)
                return df_1mo
            elif period == "3mo":
                entered_3mo.set()
                release_all.wait(timeout=5.0)
                return df_3mo
            return pd.DataFrame()

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.side_effect = mock_history

        with self._patch_provider_ticker(return_value=mock_ticker_inst):
            t1 = threading.Thread(target=self.provider.get_ohlcv, args=("SBIN", "1d", "1mo"))
            t2 = threading.Thread(target=self.provider.get_ohlcv, args=("SBIN", "1d", "3mo"))

            t1.start()
            t2.start()

            self.assertTrue(entered_1mo.wait(timeout=3.0))
            self.assertTrue(entered_3mo.wait(timeout=3.0))

            release_all.set()
            t1.join(timeout=3.0)
            t2.join(timeout=3.0)

        self.assertIn("SBIN.NS_1d_1mo", self.provider._cache)
        self.assertIn("SBIN.NS_1d_3mo", self.provider._cache)
        self.assertEqual(len(self.provider._in_flight), 0)

    def test_09_owner_exception_does_not_block_waiting_threads(self):
        """9. An exception in the owner thread does not leave waiting threads blocked."""
        entered_network = threading.Event()
        release_network = threading.Event()

        def mock_history(period, interval):
            entered_network.set()
            release_network.wait(timeout=5.0)
            raise RuntimeError("Fatal socket crash")

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.side_effect = mock_history

        threads = []
        results = [None] * 3

        def worker(idx):
            results[idx] = self.provider.get_ohlcv("CRASH_TEST", interval="1d", period="3mo")

        with self._patch_provider_ticker(return_value=mock_ticker_inst):
            threads.append(threading.Thread(target=worker, args=(0,)))
            threads[0].start()

            self.assertTrue(entered_network.wait(timeout=3.0))

            for i in range(1, 3):
                t = threading.Thread(target=worker, args=(i,))
                threads.append(t)
                t.start()

            start_w = time.time()
            while time.time() - start_w < 3.0:
                with self.provider._cache_lock:
                    if self.provider.stats["dedup_waits"] >= 2:
                        break
                time.sleep(0.01)

            release_network.set()

            for t in threads:
                t.join(timeout=3.0)
                self.assertFalse(t.is_alive(), "Waiting thread remained deadlocked after owner exception")

        for res in results:
            self.assertEqual(res, [])
        self.assertEqual(len(self.provider._in_flight), 0)

    def test_10_negative_cache_expiration_permits_one_new_request(self):
        """10. After the negative-cache TTL expires, exactly one new network request is permitted."""
        self.provider._negative_cache_ttl = 0.05  # 50ms TTL

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.return_value = pd.DataFrame()

        misses_before = self.provider.stats["cache_misses"]

        def ticker_for_expiry_test(symbol, *args, **kwargs):
            # Keep unrelated background provider activity away from this fixture.
            return mock_ticker_inst if symbol.startswith("EXPIRY_TEST") else MagicMock()

        with self._patch_provider_ticker(side_effect=ticker_for_expiry_test):
            # 1. First call fails -> negative cache populated
            self.provider.get_ohlcv("EXPIRY_TEST", interval="1d", period="3mo")
            self.assertEqual(self.provider.stats["cache_misses"], misses_before + 1)

            # Wait for negative cache TTL to expire
            time.sleep(0.06)

            # 2. Launch 3 concurrent requests after expiration
            entered_network = threading.Event()
            release_network = threading.Event()
            valid_df = _create_synthetic_candles_df(30, 300.0)

            def mock_recovery(period, interval):
                entered_network.set()
                release_network.wait(timeout=5.0)
                return valid_df

            mock_ticker_inst.history.side_effect = mock_recovery

            threads = []
            results = [None] * 3

            def worker(idx):
                results[idx] = self.provider.get_ohlcv("EXPIRY_TEST", interval="1d", period="3mo")

            threads.append(threading.Thread(target=worker, args=(0,)))
            threads[0].start()
            self.assertTrue(entered_network.wait(timeout=3.0))

            for i in range(1, 3):
                t = threading.Thread(target=worker, args=(i,))
                threads.append(t)
                t.start()

            start_w = time.time()
            while time.time() - start_w < 3.0:
                with self.provider._cache_lock:
                    if self.provider.stats["dedup_waits"] >= 2:
                        break
                time.sleep(0.01)

            release_network.set()

            for t in threads:
                t.join(timeout=3.0)

            # Provider-local owner requests are one initial failure plus one recovery.
            self.assertEqual(self.provider.stats["cache_misses"], misses_before + 2)
            self.assertGreaterEqual(self.provider.stats["dedup_waits"], 2)
            for res in results:
                self.assertEqual(len(res), 30)

    def test_11_no_deadlock_under_repeated_concurrent_runs(self):
        """11. No deadlocks or race conditions occur under rapid, repeated concurrent execution."""
        valid_df = _create_synthetic_candles_df(3, 100.0)

        def mock_history(period, interval):
            time.sleep(0.005)
            return valid_df

        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.side_effect = mock_history

        with self._patch_provider_ticker(return_value=mock_ticker_inst):
            for iteration in range(10):
                self.provider._cache.clear()
                self.provider._negative_cache.clear()
                self.provider._in_flight.clear()

                threads = []
                results = [None] * 5

                def worker(idx, sym):
                    results[idx] = self.provider.get_ohlcv(sym, interval="1d", period="3mo")

                for i in range(5):
                    sym = "SYM_A" if (i % 2 == 0) else "SYM_B"
                    t = threading.Thread(target=worker, args=(i, sym))
                    threads.append(t)
                    t.start()

                for t in threads:
                    t.join(timeout=2.0)
                    self.assertFalse(t.is_alive(), f"Deadlock detected on iteration {iteration}")

                self.assertEqual(len(self.provider._in_flight), 0)

    def test_12_in_flight_tracking_cleaned_after_requests_finish(self):
        """12. In-flight tracking dictionary is completely cleaned up after requests finish."""
        valid_df = _create_synthetic_candles_df(2, 50.0)
        mock_ticker_inst = MagicMock()
        mock_ticker_inst.history.return_value = valid_df

        with self._patch_provider_ticker(return_value=mock_ticker_inst):
            self.provider.get_ohlcv("CLEAN_TEST", interval="1d", period="3mo")

        self.assertEqual(len(self.provider._in_flight), 0)
        self.assertNotIn("CLEAN_TEST.NS_1d_3mo", self.provider._in_flight)


if __name__ == "__main__":
    unittest.main()

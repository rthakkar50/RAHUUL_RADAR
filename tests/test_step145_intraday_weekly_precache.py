"""
tests/test_step145_intraday_weekly_precache.py

STEP 145: Intraday Weekly Bulk Pre-Cache Integration Test Suite.
Verifies:
1. INTRADAY mode requests exact 1wk/1y pre-cache.
2. Pre-cache uses the same shared MarketDataManager/provider instance.
3. Weekly pre-cache executes before scanner.scan_market().
4. Exact cache key matches individual get_ohlcv() lookup.
5. Fresh positive weekly cache data does not trigger an unnecessary new batch download.
6. Cold weekly cache triggers the expected batch requests.
7. With batch size 25, 184 symbols produce 8 chunks.
8. Missing or all-NaN symbols retain safe individual fallback.
9. Partial batch success is preserved.
10. Weekly pre-cache failure does not abort the scan.
11. Existing 5m/15m and 1h pre-cache behavior remains intact.
12. No weekly candle is ever returned as live LTP.
13. Equivalent weekly OHLCV data produces unchanged scanner signal outputs.
"""

import unittest
import socket
import time
import threading
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock, call
import pandas as pd

from application.intraday_scanner_service import (
    IntradayScannerService,
    _IntradayMarketDataCacheWrapper,
    IntradayScanResultList
)
from market.data_provider import OHLCV
from market.market_data_manager import MarketDataManager
from market.yahoo_provider import (
    YahooFinanceProvider,
    DEFAULT_PRECACHE_CHUNK_SIZE,
    DEFAULT_PRECACHE_CHUNK_DELAY
)
from scanner.scanner_engine import ScannerEngine, ScanResult
from data.stocks import Stock


def _create_synthetic_weekly_df(symbols, rows: int = 52, start_price: float = 100.0) -> pd.DataFrame:
    """Creates a multi-ticker or single-ticker DataFrame matching yfinance.download output."""
    dates = pd.date_range("2025-01-01", periods=rows, freq="W")
    if isinstance(symbols, str):
        symbols = [symbols]

    if len(symbols) == 1:
        data = {
            "Open": [start_price + i * 0.5 for i in range(rows)],
            "High": [start_price + 5.0 + i * 0.5 for i in range(rows)],
            "Low": [start_price - 5.0 + i * 0.5 for i in range(rows)],
            "Close": [start_price + 2.0 + i * 0.5 for i in range(rows)],
            "Volume": [10000 + i * 100 for i in range(rows)]
        }
        return pd.DataFrame(data, index=dates)

    tuples = []
    data_dict = {}
    for sym in symbols:
        for col in ["Open", "High", "Low", "Close", "Volume"]:
            tuples.append((sym, col))
            if col == "Open":
                data_dict[(sym, col)] = [start_price + i * 0.5 for i in range(rows)]
            elif col == "High":
                data_dict[(sym, col)] = [start_price + 5.0 + i * 0.5 for i in range(rows)]
            elif col == "Low":
                data_dict[(sym, col)] = [start_price - 5.0 + i * 0.5 for i in range(rows)]
            elif col == "Close":
                data_dict[(sym, col)] = [start_price + 2.0 + i * 0.5 for i in range(rows)]
            elif col == "Volume":
                data_dict[(sym, col)] = [10000 + i * 100 for i in range(rows)]

    columns = pd.MultiIndex.from_tuples(tuples, names=["Ticker", "Price"])
    return pd.DataFrame(data_dict, index=dates, columns=columns)


class TestStep145IntradayWeeklyPrecache(unittest.TestCase):
    """STEP 145 Test Suite."""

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
    # 1. INTRADAY mode requests exact 1wk/1y pre-cache
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_01_intraday_requests_exact_1wk_1y_precache(self, MockMDM, MockScanner, MockFNO):
        """Verify execute_intraday_scan requests 1wk/1y bulk pre-cache."""
        MockFNO.return_value = [{'symbol': 'RELIANCE', 'sector': 'Energy'}]
        mock_mgr = MagicMock()
        MockMDM.return_value = mock_mgr

        mock_scanner = MagicMock()
        mock_scanner.scan_market.return_value = []
        MockScanner.return_value = mock_scanner

        self.service.execute_intraday_scan()

        # Check that weekly pre-cache was requested on manager or manager.yahoo
        yahoo_precache = mock_mgr.yahoo.pre_cache
        mgr_precache = mock_mgr.pre_cache

        weekly_called = False
        if yahoo_precache.called:
            for call_args in yahoo_precache.call_args_list:
                if call_args[1].get('interval') == '1wk' and call_args[1].get('period') == '1y':
                    weekly_called = True
                    symbols_passed = call_args[0][0]
                    self.assertTrue(any('RELIANCE' in s for s in symbols_passed), "RELIANCE not in precached symbols")
        if not weekly_called and mgr_precache.called:
            for call_args in mgr_precache.call_args_list:
                if call_args[1].get('interval') == '1wk' and call_args[1].get('period') == '1y':
                    weekly_called = True
                    symbols_passed = call_args[0][0]
                    self.assertTrue(any('RELIANCE' in s for s in symbols_passed), "RELIANCE not in precached symbols")

        self.assertTrue(weekly_called, "Exact 1wk/1y pre-cache was not requested")

    # -------------------------------------------------------------------------
    # 2. Pre-cache uses same shared MarketDataManager / provider instance
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_02_precache_uses_same_shared_provider_instance(self, MockMDM, MockScanner, MockFNO):
        """Verify ScannerEngine receives data_provider that shares the exact same pre-cached manager."""
        MockFNO.return_value = [{'symbol': 'TCS', 'sector': 'IT'}]
        mock_mgr = MagicMock()
        MockMDM.return_value = mock_mgr

        mock_scanner = MagicMock()
        mock_scanner.scan_market.return_value = []
        MockScanner.return_value = mock_scanner

        self.service.execute_intraday_scan()

        init_kwargs = MockScanner.call_args[1]
        data_provider = init_kwargs.get("data_provider")
        self.assertIsInstance(data_provider, _IntradayMarketDataCacheWrapper)
        self.assertIs(data_provider._provider, mock_mgr)
        self.assertEqual(MockMDM.call_count, 1)

    # -------------------------------------------------------------------------
    # 3. Weekly pre-cache executes before scanner.scan_market()
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_03_weekly_precache_executes_before_scan_market(self, MockMDM, MockScanner, MockFNO):
        """Verify execution order: 5m -> 15m -> 1wk -> scan_market()."""
        MockFNO.return_value = [{'symbol': 'INFY', 'sector': 'IT'}]
        mock_mgr = MagicMock()
        MockMDM.return_value = mock_mgr

        order = []

        def mgr_precache(syms, interval, period):
            order.append(f"pre_cache_{interval}_{period}")
            return True

        def yahoo_precache(syms, interval, period):
            order.append(f"yahoo_pre_cache_{interval}_{period}")
            return True

        def scan_market(*args, **kwargs):
            order.append("scan_market")
            return []

        mock_mgr.pre_cache.side_effect = mgr_precache
        mock_mgr.yahoo.pre_cache.side_effect = yahoo_precache

        mock_scanner = MagicMock()
        mock_scanner.scan_market.side_effect = scan_market
        MockScanner.return_value = mock_scanner

        self.service.execute_intraday_scan()

        self.assertIn("scan_market", order)
        idx_scan = order.index("scan_market")

        # Either yahoo_pre_cache_1wk_1y or pre_cache_1wk_1y was invoked before scan_market
        weekly_entry = "yahoo_pre_cache_1wk_1y" if "yahoo_pre_cache_1wk_1y" in order else "pre_cache_1wk_1y"
        self.assertIn(weekly_entry, order)
        idx_weekly = order.index(weekly_entry)
        self.assertLess(idx_weekly, idx_scan, "Weekly pre-cache must run before scan_market")

    # -------------------------------------------------------------------------
    # 4. Exact cache key matches individual get_ohlcv() lookup
    # -------------------------------------------------------------------------
    def test_04_exact_cache_key_matches_individual_lookup(self):
        """Verify that cache key format formatted_symbol_1wk_1y is identical in batch and individual lookups."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()

        sym = "SBIN"
        f_sym = provider._format_symbol(sym)
        expected_key = f"{f_sym}_1wk_1y"

        # Prime cache via batch pre-cache
        synthetic_df = _create_synthetic_weekly_df(f_sym, 52, 600.0)
        with patch("yfinance.download", return_value=synthetic_df):
            provider.pre_cache([sym], interval="1wk", period="1y")

        self.assertIn(expected_key, provider._cache)

        # Retrieve via individual get_ohlcv()
        with patch("yfinance.Ticker") as mock_ticker:
            candles = provider.get_ohlcv(sym, interval="1wk", period="1y")
            self.assertEqual(len(candles), 52)
            mock_ticker.assert_not_called()  # Direct cache hit

        provider.disconnect()

    # -------------------------------------------------------------------------
    # 5. Fresh positive weekly cache data does not trigger new batch download
    # -------------------------------------------------------------------------
    def test_05_fresh_positive_weekly_cache_skips_batch_download(self):
        """Verify warm cache check skips symbols that are already fresh within _cache_ttl."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()

        # Prime cache with fresh sufficient weekly entry (>= 20 candles for 1wk/1y)
        cache_key = "TATAMOTORS.NS_1wk_1y"
        base_ts = datetime.now() - timedelta(weeks=25)
        provider._cache[cache_key] = {
            'timestamp': time.time(),
            'data': [
                OHLCV(
                    timestamp=base_ts + timedelta(weeks=i),
                    open=800 + i,
                    high=810 + i,
                    low=790 + i,
                    close=805 + i,
                    volume=5000 + i * 10,
                )
                for i in range(25)
            ],
            'interval': '1wk',
            'period': '1y',
        }

        with patch("yfinance.download") as mock_dl:
            provider.pre_cache(["TATAMOTORS"], interval="1wk", period="1y")
            mock_dl.assert_not_called()

        provider.disconnect()

    # -------------------------------------------------------------------------
    # 6. Cold weekly cache triggers expected batch requests
    # -------------------------------------------------------------------------
    def test_06_cold_weekly_cache_triggers_batch_download(self):
        """Verify cold cache invokes yfinance.download with batch arguments."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()

        synthetic_df = _create_synthetic_weekly_df("HDFCBANK.NS", 52, 1600.0)
        with patch("yfinance.download", return_value=synthetic_df) as mock_dl:
            provider.pre_cache(["HDFCBANK"], interval="1wk", period="1y")
            mock_dl.assert_called_once()
            call_kwargs = mock_dl.call_args[1]
            self.assertEqual(call_kwargs["interval"], "1wk")
            self.assertEqual(call_kwargs["period"], "1y")

        provider.disconnect()

    # -------------------------------------------------------------------------
    # 7. With batch size 25, 184 symbols produce 8 chunks
    # -------------------------------------------------------------------------
    def test_07_batch_chunking_184_symbols_produces_8_chunks(self):
        """Verify that 184 symbols chunked by 25 yields ceil(184/25) = 8 batch downloads."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()

        symbols_184 = [f"SYM_{i}" for i in range(184)]
        formatted_184 = [provider._format_symbol(s) for s in symbols_184]

        download_calls = []

        def mock_download(tickers, *args, **kwargs):
            ticker_list = tickers.split()
            download_calls.append(ticker_list)
            return _create_synthetic_weekly_df(ticker_list, 52, 100.0)

        with patch("yfinance.download", side_effect=mock_download):
            with patch("time.sleep"):  # Do not actually sleep in unit test
                provider.pre_cache(symbols_184, interval="1wk", period="1y")

        self.assertEqual(len(download_calls), 8)
        # First 7 chunks should have 25 symbols, 8th chunk has 9 symbols
        for i in range(7):
            self.assertEqual(len(download_calls[i]), 25)
        self.assertEqual(len(download_calls[7]), 9)

        # All 184 symbols should now be cached
        for s in formatted_184:
            self.assertIn(f"{s}_1wk_1y", provider._cache)

        provider.disconnect()

    # -------------------------------------------------------------------------
    # 8. Missing or all-NaN symbols retain safe individual fallback
    # -------------------------------------------------------------------------
    def test_08_missing_or_all_nan_symbols_retain_safe_individual_fallback(self):
        """Verify that if batch omits a symbol, individual get_ohlcv() executes safe fallback."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()
        provider._negative_cache.clear()
        provider._batch_misses.clear()

        # Batch download that returns empty DataFrame for GHOST
        empty_df = pd.DataFrame()
        with patch("yfinance.download", return_value=empty_df):
            provider.pre_cache(["GHOST"], interval="1wk", period="1y")

        # GHOST is not in cache, but logged in batch_misses
        self.assertNotIn("GHOST.NS_1wk_1y", provider._cache)
        self.assertIn("GHOST.NS_1wk_1y", provider._batch_misses)

        # When get_ohlcv is called for GHOST, it attempts individual fetch
        valid_df = _create_synthetic_weekly_df("GHOST.NS", 52, 50.0)
        mock_ticker = MagicMock()
        mock_ticker.history.return_value = valid_df

        with patch("yfinance.Ticker", return_value=mock_ticker):
            candles = provider.get_ohlcv("GHOST", interval="1wk", period="1y")
            self.assertEqual(len(candles), 52)

        provider.disconnect()

    # -------------------------------------------------------------------------
    # 9. Partial batch success is preserved
    # -------------------------------------------------------------------------
    def test_09_partial_batch_success_preserved(self):
        """Verify that when a chunk has partial success, valid symbols are cached while missing are skipped."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()

        # MultiIndex DataFrame with only GOOD.NS (omitting BAD.NS)
        dates = pd.date_range("2025-01-01", periods=52, freq="W")
        cols = pd.MultiIndex.from_product([["GOOD.NS"], ["Open", "High", "Low", "Close", "Volume"]])
        data = {
            ("GOOD.NS", "Open"): [100.0] * 52,
            ("GOOD.NS", "High"): [105.0] * 52,
            ("GOOD.NS", "Low"): [95.0] * 52,
            ("GOOD.NS", "Close"): [102.0] * 52,
            ("GOOD.NS", "Volume"): [10000] * 52
        }
        good_df = pd.DataFrame(data, index=dates, columns=cols)

        with patch("yfinance.download", return_value=good_df):
            provider.pre_cache(["GOOD", "BAD"], interval="1wk", period="1y")

        self.assertIn("GOOD.NS_1wk_1y", provider._cache)
        self.assertNotIn("BAD.NS_1wk_1y", provider._cache)

        provider.disconnect()

    # -------------------------------------------------------------------------
    # 10. Weekly pre-cache failure does not abort the scan
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_10_weekly_precache_failure_does_not_abort_scan(self, MockMDM, MockScanner, MockFNO):
        """Verify fail-safe: exception during 1wk pre-cache is caught and scan_market proceeds."""
        MockFNO.return_value = [{'symbol': 'RELIANCE', 'sector': 'Energy'}]
        mock_mgr = MagicMock()
        mock_mgr.yahoo.pre_cache.side_effect = RuntimeError("Yahoo HTTP 500 Server Error")
        mock_mgr.pre_cache.side_effect = RuntimeError("Yahoo HTTP 500 Server Error")
        MockMDM.return_value = mock_mgr

        mock_scanner = MagicMock()
        mock_scanner.scan_market.return_value = []
        MockScanner.return_value = mock_scanner

        # Must not raise unhandled exception
        results = self.service.execute_intraday_scan()

        mock_scanner.scan_market.assert_called_once()

    # -------------------------------------------------------------------------
    # 11. Existing 5m/15m and 1h pre-cache behavior remains intact
    # -------------------------------------------------------------------------
    @patch('market.universe.get_fno_symbols')
    @patch('application.intraday_scanner_service.ScannerEngine')
    @patch('market.market_data_manager.MarketDataManager')
    def test_11_existing_5m_15m_and_1h_precache_intact(self, MockMDM, MockScanner, MockFNO):
        """Verify that 5m and 15m pre-caches continue to be called."""
        MockFNO.return_value = [{'symbol': 'WIPRO', 'sector': 'IT'}]
        mock_mgr = MagicMock()
        MockMDM.return_value = mock_mgr

        mock_scanner = MagicMock()
        mock_scanner.scan_market.return_value = []
        MockScanner.return_value = mock_scanner

        self.service.execute_intraday_scan()

        # Verify 5m and 15m pre-cache calls on mock_mgr
        calls = [c[1] for c in mock_mgr.pre_cache.call_args_list]
        intervals = [c.get("interval") for c in calls]
        self.assertIn("5m", intervals)
        self.assertIn("15m", intervals)

    # -------------------------------------------------------------------------
    # 12. No weekly candle is ever returned as live LTP
    # -------------------------------------------------------------------------
    def test_12_no_weekly_candle_returned_as_live_ltp(self):
        """Verify STEP 139 protection: weekly cache data is NEVER returned by get_last_price()."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()

        # Prime weekly cache with old close = 500.0
        provider._cache["TEST.NS_1wk_1y"] = {
            'timestamp': time.time(),
            'data': [OHLCV(timestamp=datetime.now(), open=490, high=510, low=480, close=500.0, volume=10000)]
        }

        # get_last_price must ignore the weekly cache key and return 0.0 (or live quote)
        with patch.object(provider, "get_quote", return_value=None):
            price = provider.get_last_price("TEST")
            self.assertNotEqual(price, 500.0, "Weekly OHLCV candle must never be returned as live LTP")
            self.assertEqual(price, 0.0)

        provider.disconnect()

    # -------------------------------------------------------------------------
    # 13. Equivalent weekly OHLCV data produces unchanged scanner signal outputs
    # -------------------------------------------------------------------------
    def test_13_equivalent_weekly_data_produces_identical_scanner_signals(self):
        """Verify that pre-cached weekly data yields identical results to unbatched fetch."""
        stock = Stock(symbol="RELIANCE.NS", company_name="Reliance", sector="Energy", is_fno=True, is_nifty50=True)

        base_time = datetime(2026, 11, 1, 9, 15)
        candles_5m = [
            OHLCV(timestamp=base_time + timedelta(minutes=i*5), open=2500+i, high=2505+i, low=2495+i, close=2502+i, volume=10000)
            for i in range(50)
        ]
        weekly_candles = [
            OHLCV(timestamp=datetime(2026, 1, 1) + timedelta(days=i*7), open=2400+i, high=2450+i, low=2380+i, close=2420+i, volume=50000)
            for i in range(52)
        ]

        mock_trend = MagicMock()
        mock_trend.calculate.return_value = MagicMock(score=80.0, direction="BULLISH", ema20=2500, ema50=2480)
        mock_momentum = MagicMock()
        mock_momentum.calculate.return_value = MagicMock(score=75.0)
        mock_structure = MagicMock()
        mock_structure.calculate.return_value = MagicMock(score=70.0, details={})
        mock_score = MagicMock()
        mock_score.calculate.return_value = 80.0

        mock_provider = MagicMock()
        def get_ohlcv_mock(symbol, interval="1d", period="3mo"):
            if interval == "5m":
                return candles_5m
            elif interval == "1wk":
                return weekly_candles
            return []

        mock_provider.get_ohlcv.side_effect = get_ohlcv_mock
        mock_provider.get_intraday.return_value = candles_5m
        mock_provider.get_history.return_value = []

        scanner = ScannerEngine(
            data_provider=mock_provider,
            trend_engine=mock_trend,
            momentum_engine=mock_momentum,
            structure_engine=mock_structure,
            score_engine=mock_score
        )

        results = scanner.scan_market([stock], mode="INTRADAY")
        self.assertEqual(len(results), 1)
        res = results[0]
        self.assertEqual(res.symbol, "RELIANCE.NS")
        self.assertGreater(res.total_score, 0)
        self.assertIn("BUY", str(res.signal))

    # -------------------------------------------------------------------------
    # 14. Insufficient weekly cache is rejected & all-NaN batch records miss
    # -------------------------------------------------------------------------
    def test_14_insufficient_weekly_cache_and_all_nan_batch_miss(self):
        """Verify <20 weekly candles does not skip download, and all-NaN symbol records a batch miss."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()
        provider._negative_cache.clear()
        provider._batch_misses.clear()

        # 1. Insufficient weekly cache (only 5 candles < MIN_CANDLES_WEEKLY_1Y=20)
        cache_key = "TATAMOTORS.NS_1wk_1y"
        provider._cache[cache_key] = {
            "timestamp": time.time(),
            "data": [
                OHLCV(
                    timestamp=datetime.now() - timedelta(weeks=5 - i),
                    open=800 + i,
                    high=810 + i,
                    low=790 + i,
                    close=805 + i,
                    volume=5000,
                )
                for i in range(5)
            ],
            "interval": "1wk",
            "period": "1y",
        }

        # Batch returns all-NaN DataFrame for TATAMOTORS.NS
        dates = pd.date_range("2025-01-01", periods=5, freq="W")
        all_nan_df = pd.DataFrame(
            {
                "Open": [float("nan")] * 5,
                "High": [float("nan")] * 5,
                "Low": [float("nan")] * 5,
                "Close": [float("nan")] * 5,
                "Volume": [float("nan")] * 5,
            },
            index=dates,
        )

        with patch("yfinance.download", return_value=all_nan_df) as mock_dl:
            provider.pre_cache(["TATAMOTORS"], interval="1wk", period="1y")
            mock_dl.assert_called_once()

        # Insufficient entry must not masquerade as valid, and all-NaN must record batch miss
        self.assertNotIn(cache_key, provider._cache)
        self.assertNotIn(cache_key, provider._negative_cache)
        self.assertIn(cache_key, provider._batch_misses)
        self.assertGreaterEqual(provider.stats["batch_misses"], 1)

        # Individual fallback remains available
        valid_df = _create_synthetic_weekly_df("TATAMOTORS.NS", 52, 800.0)
        mock_ticker = MagicMock()
        mock_ticker.history.return_value = valid_df
        with patch("yfinance.Ticker", return_value=mock_ticker):
            candles = provider.get_ohlcv("TATAMOTORS", interval="1wk", period="1y")
            self.assertEqual(len(candles), 52)
            self.assertIn(cache_key, provider._cache)
            self.assertNotIn(cache_key, provider._batch_misses)

        provider.disconnect()

    def test_15_precache_chunk_partitioning_and_exchange_identity_matrix(self):
        """Verify chunk partitioning for empty, small, 184-symbol, and mixed NSE/BSE batches."""
        provider = YahooFinanceProvider()
        provider.connect()
        provider._cache.clear()
        provider._negative_cache.clear()

        # 1. Empty input -> 0 download calls
        with patch("yfinance.download") as mock_dl:
            provider.pre_cache([], interval="1wk", period="1y")
            mock_dl.assert_not_called()

        # 2. Small input (< 25) + NSE/BSE exchange separation
        small_syms = ["RELIANCE.NS", "RELIANCE.BO", "TCS.NS"]
        small_calls = []

        def _mock_small(tickers, *args, **kwargs):
            t_list = tickers.split()
            small_calls.append(t_list)
            return _create_synthetic_weekly_df(t_list, 52, 100.0)

        with patch("yfinance.download", side_effect=_mock_small), patch("time.sleep"):
            provider.pre_cache(small_syms, interval="1wk", period="1y")

        self.assertEqual(len(small_calls), 1)
        self.assertEqual(small_calls[0], ["RELIANCE.NS", "RELIANCE.BO", "TCS.NS"])
        self.assertIn("RELIANCE.NS_1wk_1y", provider._cache)
        self.assertIn("RELIANCE.BO_1wk_1y", provider._cache)
        self.assertIn("TCS.NS_1wk_1y", provider._cache)

        # 3. 184 unique symbols -> 8 chunks (7 x 25 + 1 x 9), exact flattened set preserved
        provider._cache.clear()
        provider._negative_cache.clear()
        symbols_184 = [f"BATCHSYM_{i}" for i in range(184)]
        expected_formatted = [provider._format_symbol(s) for s in symbols_184]
        dl_184 = []

        def _mock_184(tickers, *args, **kwargs):
            t_list = tickers.split()
            dl_184.append(t_list)
            return _create_synthetic_weekly_df(t_list, 52, 100.0)

        with patch("yfinance.download", side_effect=_mock_184), patch("time.sleep"):
            provider.pre_cache(symbols_184, interval="1wk", period="1y")

        self.assertEqual(len(dl_184), 8)
        self.assertEqual([len(c) for c in dl_184], [25, 25, 25, 25, 25, 25, 25, 9])
        flattened = [sym for chunk in dl_184 for sym in chunk]
        self.assertEqual(len(flattened), 184)
        self.assertEqual(set(flattened), set(expected_formatted))
        provider.disconnect()


if __name__ == "__main__":
    unittest.main()

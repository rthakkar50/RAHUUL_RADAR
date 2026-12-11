import unittest
from unittest.mock import MagicMock, patch, call
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any

from market.market_data_manager import MarketDataManager
from market.yahoo_provider import YahooFinanceProvider
from market.paytm_provider import PaytmMoneyProvider
from market.data_provider import OHLCV


class TestStep134MarketDataPrecacheRouting(unittest.TestCase):
    """
    STEP 134 Regression Test Suite:
    Verifies default YahooFinanceProvider unification between MarketDataManager.yahoo
    and PaytmMoneyProvider.fallback, dependency injection preservation, accurate
    pre-cache routing for all timeframes, cache consumer visibility, and preservation
    of WebSocket subscription behavior for streaming intervals.
    """

    def setUp(self):
        self.ist_tz = timezone(timedelta(hours=5, minutes=30))
        self.now = datetime(2026, 10, 30, 11, 0, tzinfo=self.ist_tz)
        self._net_patchers = [
            patch("yfinance.download", side_effect=AssertionError("Unexpected external yfinance.download call")),
            patch("yfinance.Ticker", side_effect=AssertionError("Unexpected external yfinance.Ticker call")),
            patch("requests.get", side_effect=AssertionError("Unexpected external requests.get call")),
            patch("requests.Session.request", side_effect=AssertionError("Unexpected external requests.Session.request call")),
        ]
        for p in self._net_patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self._net_patchers):
            p.stop()

    def _create_mock_candle(self, symbol: str, close: float = 100.0) -> OHLCV:
        return OHLCV(
            timestamp=self.now,
            open=close - 2.0,
            high=close + 3.0,
            low=close - 3.0,
            close=close,
            volume=50000
        )

    def _create_mock_candles(self, symbol: str, close: float = 100.0, count: int = 35) -> List[OHLCV]:
        return [
            OHLCV(
                timestamp=self.now - timedelta(minutes=5 * (count - 1 - i)),
                open=close - 2.0,
                high=close + 3.0,
                low=close - 3.0,
                close=close,
                volume=50000,
            )
            for i in range(count)
        ]

    # ─────────────────────────────────────────────────────────────────────────
    # 1. Default MarketDataManager uses one Yahoo instance for Paytm fallback
    # ─────────────────────────────────────────────────────────────────────────
    def test_01_default_market_data_manager_unifies_yahoo_and_paytm_fallback(self):
        """
        Verify that default constructor creates exactly one YahooFinanceProvider instance
        and wires it as the PaytmMoneyProvider fallback.
        """
        mgr = MarketDataManager()

        self.assertIsInstance(mgr.yahoo, YahooFinanceProvider)
        self.assertIsInstance(mgr.paytm, PaytmMoneyProvider)

        # Exact object identity: Paytm fallback MUST BE the same instance as mgr.yahoo
        self.assertIs(mgr.paytm.fallback, mgr.yahoo)
        self.assertIs(mgr.paytm.fallback._cache, mgr.yahoo._cache)
        self.assertIs(mgr.paytm.fallback._cache_lock, mgr.yahoo._cache_lock)

    # ─────────────────────────────────────────────────────────────────────────
    # 2. An explicitly injected Yahoo provider is respected
    # ─────────────────────────────────────────────────────────────────────────
    def test_02_explicitly_injected_yahoo_provider_is_respected(self):
        """
        Verify that when a custom Yahoo provider is supplied, it is used for mgr.yahoo
        and also serves as the default Paytm fallback.
        """
        mock_yahoo = MagicMock(spec=YahooFinanceProvider)
        mock_yahoo._cache = {}

        mgr = MarketDataManager(yahoo_provider=mock_yahoo)

        self.assertIs(mgr.yahoo, mock_yahoo)
        self.assertIs(mgr.paytm.fallback, mock_yahoo)

    # ─────────────────────────────────────────────────────────────────────────
    # 3. Explicitly injected Paytm provider and its fallback are not replaced
    # ─────────────────────────────────────────────────────────────────────────
    def test_03_explicitly_injected_paytm_provider_and_fallback_not_replaced(self):
        """
        Verify that when a custom Paytm provider is injected, its configured fallback
        is never blindly overwritten, preserving caller's dependency injection contract.
        """
        custom_paytm = MagicMock(spec=PaytmMoneyProvider)
        custom_fallback = MagicMock(spec=YahooFinanceProvider)
        custom_paytm.fallback = custom_fallback

        mgr = MarketDataManager(paytm_provider=custom_paytm)

        self.assertIs(mgr.paytm, custom_paytm)
        self.assertIs(mgr.paytm.fallback, custom_fallback)
        self.assertIsNot(mgr.paytm.fallback, mgr.yahoo)

        # Both injected simultaneously
        custom_yahoo2 = MagicMock(spec=YahooFinanceProvider)
        mgr2 = MarketDataManager(yahoo_provider=custom_yahoo2, paytm_provider=custom_paytm)
        self.assertIs(mgr2.yahoo, custom_yahoo2)
        self.assertIs(mgr2.paytm, custom_paytm)
        self.assertIs(mgr2.paytm.fallback, custom_fallback)

    # ─────────────────────────────────────────────────────────────────────────
    # 4. 5m pre-cache routes to the exact provider used by 5m retrieval
    # ─────────────────────────────────────────────────────────────────────────
    def test_04_precache_5m_routes_to_exact_provider_used_by_5m_retrieval(self):
        """
        Verify that pre_cache(symbols, interval='5m', period='5d') populates the
        provider consumed by get_intraday() / get_ohlcv(5m).
        """
        mgr = MarketDataManager()
        mock_candles = self._create_mock_candles("RELIANCE.NS", 2500.0)

        # Simulate pre-cache write
        with patch.object(mgr.paytm, "pre_cache") as mock_paytm_precache:
            res = mgr.pre_cache(["RELIANCE.NS"], interval="5m", period="5d")
            self.assertTrue(res)
            mock_paytm_precache.assert_called_once_with(["RELIANCE.NS"], interval="5m", period="5d")

        # Directly populate the unified cache and verify 5m read hits it
        mgr.yahoo._cache["RELIANCE.NS_5m_5d"] = {
            "timestamp": 9999999999,
            "data": mock_candles
        }
        # In fallback mode (default when Paytm API key not set)
        mgr.paytm._use_fallback_only = True

        retrieved = mgr.get_ohlcv("RELIANCE.NS", interval="5m", period="5d")
        self.assertEqual(len(retrieved), len(mock_candles))
        self.assertEqual(retrieved[0].close, 2500.0)

    # ─────────────────────────────────────────────────────────────────────────
    # 5. 15m pre-cache routes to the exact provider used by 15m retrieval
    # ─────────────────────────────────────────────────────────────────────────
    def test_05_precache_15m_routes_to_exact_provider_used_by_15m_retrieval(self):
        """
        Verify that pre_cache(symbols, interval='15m', period='5d') populates the
        provider consumed by get_intraday() / get_ohlcv(15m).
        """
        mgr = MarketDataManager()
        mock_candles = self._create_mock_candles("TCS.NS", 3600.0)

        with patch.object(mgr.paytm, "pre_cache") as mock_paytm_precache:
            res = mgr.pre_cache(["TCS.NS"], interval="15m", period="5d")
            self.assertTrue(res)
            mock_paytm_precache.assert_called_once_with(["TCS.NS"], interval="15m", period="5d")

        mgr.yahoo._cache["TCS.NS_15m_5d"] = {
            "timestamp": 9999999999,
            "data": mock_candles
        }
        mgr.paytm._use_fallback_only = True

        retrieved = mgr.get_ohlcv("TCS.NS", interval="15m", period="5d")
        self.assertEqual(len(retrieved), len(mock_candles))
        self.assertEqual(retrieved[0].close, 3600.0)

    # ─────────────────────────────────────────────────────────────────────────
    # 6. 1h and 1wk pre-cache route to the actual historical-data provider
    # ─────────────────────────────────────────────────────────────────────────
    def test_06_precache_1h_and_1wk_route_to_historical_yahoo_provider(self):
        """
        Verify that pre_cache for 1h/1mo and 1wk/1y routes to mgr.yahoo (YahooFinanceProvider),
        which is consumed by get_historical().
        """
        mgr = MarketDataManager()

        with patch.object(mgr.yahoo, "pre_cache") as mock_yahoo_precache:
            res_1h = mgr.pre_cache(["INFY.NS"], interval="1h", period="1mo")
            self.assertTrue(res_1h)
            mock_yahoo_precache.assert_called_once_with(["INFY.NS"], interval="1h", period="1mo")

        with patch.object(mgr.yahoo, "pre_cache") as mock_yahoo_precache2:
            res_1wk = mgr.pre_cache(["INFY.NS"], interval="1wk", period="1y")
            self.assertTrue(res_1wk)
            mock_yahoo_precache2.assert_called_once_with(["INFY.NS"], interval="1wk", period="1y")

        # Verify cache retrieval from mgr.yahoo
        c_1h = self._create_mock_candles("INFY.NS", 1850.0)
        c_1wk = self._create_mock_candles("INFY.NS", 1900.0)
        mgr.yahoo._cache["INFY.NS_1h_1mo"] = {"timestamp": 9999999999, "data": c_1h}
        mgr.yahoo._cache["INFY.NS_1wk_1y"] = {"timestamp": 9999999999, "data": c_1wk}

        res_read_1h = mgr.get_ohlcv("INFY.NS", interval="1h", period="1mo")
        res_read_1wk = mgr.get_ohlcv("INFY.NS", interval="1wk", period="1y")
        self.assertEqual(res_read_1h[0].close, 1850.0)
        self.assertEqual(res_read_1wk[0].close, 1900.0)

    # ─────────────────────────────────────────────────────────────────────────
    # 7. 1d pre-cache follows the verified actual retrieval route
    # ─────────────────────────────────────────────────────────────────────────
    def test_07_precache_1d_follows_verified_retrieval_route(self):
        """
        Verify that 1d pre_cache reaches the exact provider consumed by get_historical('1d').
        """
        mgr = MarketDataManager()
        c_1d = self._create_mock_candles("HDFCBANK.NS", 1650.0)

        # Pre-cache 1d dispatches to paytm (populating fallback)
        with patch.object(mgr.paytm, "pre_cache") as mock_paytm_precache:
            res = mgr.pre_cache(["HDFCBANK.NS"], interval="1d", period="3mo")
            self.assertTrue(res)
            mock_paytm_precache.assert_called_once_with(["HDFCBANK.NS"], interval="1d", period="3mo")

        mgr.yahoo._cache["HDFCBANK.NS_1d_3mo"] = {"timestamp": 9999999999, "data": c_1d}
        mgr.paytm._use_fallback_only = True

        retrieved = mgr.get_historical("HDFCBANK.NS", interval="1d", period="3mo")
        self.assertEqual(len(retrieved), len(c_1d))
        self.assertEqual(retrieved[0].close, 1650.0)

    # ─────────────────────────────────────────────────────────────────────────
    # 8. Pre-cache write becomes visible to consumer cache lookup
    # ─────────────────────────────────────────────────────────────────────────
    def test_08_precache_write_becomes_visible_to_consumer_cache_lookup(self):
        """
        Verify that a pre-cached write into the unified provider is immediately visible
        as a cache hit (incrementing cache_hits without cache misses).
        """
        mgr = MarketDataManager()
        mock_candles = self._create_mock_candles("ICICIBANK.NS", 1250.0)

        # Write to cache under 5m key
        mgr.yahoo._cache["ICICIBANK.NS_5m_5d"] = {
            "timestamp": 9999999999,
            "data": mock_candles
        }
        mgr.paytm._use_fallback_only = True

        hits_before = mgr.yahoo.stats["cache_hits"]
        retrieved = mgr.get_ohlcv("ICICIBANK.NS", interval="5m", period="5d")
        hits_after = mgr.yahoo.stats["cache_hits"]

        self.assertEqual(hits_after, hits_before + 1)
        self.assertEqual(retrieved[0].close, 1250.0)

    # ─────────────────────────────────────────────────────────────────────────
    # 9. Distinct timeframe cache keys remain isolated
    # ─────────────────────────────────────────────────────────────────────────
    def test_09_distinct_timeframe_cache_keys_remain_isolated(self):
        """
        Verify that 5m, 15m, 1h, 1d, 1wk keys for the same symbol remain completely
        isolated with distinct datasets and no cross-contamination.
        """
        mgr = MarketDataManager()
        mgr.paytm._use_fallback_only = True

        c_5m = self._create_mock_candles("SBIN.NS", 505.0)
        c_15m = self._create_mock_candles("SBIN.NS", 515.0)
        c_1h = self._create_mock_candles("SBIN.NS", 560.0)
        c_1d = self._create_mock_candles("SBIN.NS", 500.0)
        c_1wk = self._create_mock_candles("SBIN.NS", 570.0)

        mgr.yahoo._cache["SBIN.NS_5m_5d"] = {"timestamp": 9999999999, "data": c_5m}
        mgr.yahoo._cache["SBIN.NS_15m_5d"] = {"timestamp": 9999999999, "data": c_15m}
        mgr.yahoo._cache["SBIN.NS_1h_1mo"] = {"timestamp": 9999999999, "data": c_1h}
        mgr.yahoo._cache["SBIN.NS_1d_3mo"] = {"timestamp": 9999999999, "data": c_1d}
        mgr.yahoo._cache["SBIN.NS_1wk_1y"] = {"timestamp": 9999999999, "data": c_1wk}

        self.assertEqual(mgr.get_ohlcv("SBIN.NS", interval="5m", period="5d")[0].close, 505.0)
        self.assertEqual(mgr.get_ohlcv("SBIN.NS", interval="15m", period="5d")[0].close, 515.0)
        self.assertEqual(mgr.get_ohlcv("SBIN.NS", interval="1h", period="1mo")[0].close, 560.0)
        self.assertEqual(mgr.get_historical("SBIN.NS", interval="1d", period="3mo")[0].close, 500.0)
        self.assertEqual(mgr.get_ohlcv("SBIN.NS", interval="1wk", period="1y")[0].close, 570.0)

    # ─────────────────────────────────────────────────────────────────────────
    # 10. Existing WebSocket subscription behavior remains unchanged
    # ─────────────────────────────────────────────────────────────────────────
    def test_10_unrelated_intervals_retain_websocket_subscription(self):
        """
        Verify that unrelated / streaming intervals (e.g. 'tick', 'live', 'stream')
        continue to invoke self.subscribe() as in existing implementation.
        """
        mgr = MarketDataManager()

        with patch.object(mgr, "subscribe", return_value=True) as mock_sub:
            res_tick = mgr.pre_cache(["RELIANCE.NS"], interval="tick")
            self.assertTrue(res_tick)
            mock_sub.assert_called_with(["RELIANCE.NS"])

        with patch.object(mgr, "subscribe", return_value=True) as mock_sub2:
            res_live = mgr.pre_cache(["TCS.NS"], interval="live")
            self.assertTrue(res_live)
            mock_sub2.assert_called_with(["TCS.NS"])


if __name__ == "__main__":
    unittest.main()

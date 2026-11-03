import unittest
import time
from unittest.mock import patch, MagicMock
from datetime import datetime
import pandas as pd

from market.yahoo_provider import YahooFinanceProvider
from market.data_provider import OHLCV


class TestStep139GetLastPriceTimeframe(unittest.TestCase):
    """
    STEP 139: Verification of timeframe-specific cache lookup in YahooFinanceProvider.get_last_price().
    Ensures that historical daily, weekly, monthly, and 1h intervals are never returned
    as live LTP through prefix matching, while eligible intraday intervals (1m, 5m, 15m)
    maintain deterministic precedence and fallbacks.
    """

    def setUp(self):
        self.provider = YahooFinanceProvider()
        self.provider.connect()
        self.provider._cache = {}

    def _make_candle(self, close_price: float) -> OHLCV:
        return OHLCV(
            timestamp=datetime(2026, 11, 1, 9, 30),
            open=close_price - 5.0,
            high=close_price + 5.0,
            low=close_price - 10.0,
            close=close_price,
            volume=1000
        )

    def test_01_daily_cache_entry_never_returned_as_live_ltp(self):
        """
        A daily cache entry (e.g. 1d_3mo) must NEVER be returned as live LTP
        solely because its key shares the symbol prefix.
        """
        self.provider._cache["RELIANCE.NS_1d_3mo"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(2400.0)]
        }

        # Mock yfinance to return a live price
        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info = {"lastPrice": 2550.0}
            mock_ticker_cls.return_value = mock_inst

            price = self.provider.get_last_price("RELIANCE.NS")
            # Must return the live quote, not the daily candle close
            self.assertEqual(price, 2550.0)
            mock_ticker_cls.assert_called_once()

        # If live quote fails and history fallback fails, must return safe failure 0.0, NOT 2400.0
        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info.__getitem__.side_effect = Exception("Quote unavailable")
            mock_inst.history.return_value = pd.DataFrame()
            mock_ticker_cls.return_value = mock_inst

            price = self.provider.get_last_price("RELIANCE.NS")
            self.assertEqual(price, 0.0)

    def test_02_weekly_cache_entry_never_returned_as_live_ltp(self):
        """
        A weekly cache entry (e.g. 1wk_1y) must NEVER be returned as live LTP.
        """
        self.provider._cache["TCS.NS_1wk_1y"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(3200.0)]
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info = {"lastPrice": 3450.0}
            mock_ticker_cls.return_value = mock_inst

            price = self.provider.get_last_price("TCS.NS")
            self.assertEqual(price, 3450.0)
            mock_ticker_cls.assert_called_once()

        # When quote fails, must return 0.0, NOT 3200.0
        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info.__getitem__.side_effect = Exception("Quote unavailable")
            mock_inst.history.return_value = pd.DataFrame()
            mock_ticker_cls.return_value = mock_inst

            price = self.provider.get_last_price("TCS.NS")
            self.assertEqual(price, 0.0)

    def test_03_monthly_cache_entry_never_returned_as_live_ltp(self):
        """
        A monthly cache entry (e.g. 1mo_5y) must NEVER be returned as live LTP.
        """
        self.provider._cache["INFY.NS_1mo_5y"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(1500.0)]
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info = {"lastPrice": 1850.0}
            mock_ticker_cls.return_value = mock_inst

            price = self.provider.get_last_price("INFY.NS")
            self.assertEqual(price, 1850.0)

    def test_04_1h_entry_handled_according_to_documented_contract(self):
        """
        Under the documented quote contract, 1h is an MTF/historical interval,
        not an intraday live LTP fallback. A 1h cache entry must not be returned as live LTP.
        """
        self.provider._cache["HDFCBANK.NS_1h_1mo"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(1600.0)]
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info = {"lastPrice": 1680.0}
            mock_ticker_cls.return_value = mock_inst

            price = self.provider.get_last_price("HDFCBANK.NS")
            # Must proceed to live quote, ignoring 1h historical cache
            self.assertEqual(price, 1680.0)
            mock_ticker_cls.assert_called_once()

        # Safe failure if live quote fails
        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info.__getitem__.side_effect = Exception("Quote unavailable")
            mock_inst.history.return_value = pd.DataFrame()
            mock_ticker_cls.return_value = mock_inst

            price = self.provider.get_last_price("HDFCBANK.NS")
            self.assertEqual(price, 0.0)

    def test_05_eligible_5m_cache_fallback_served_without_network_call(self):
        """
        Eligible 5m intraday cache entry within TTL must be returned without making network calls.
        """
        self.provider._cache["RELIANCE.NS_5m_5d"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(2580.0)]
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            price = self.provider.get_last_price("RELIANCE.NS")
            self.assertEqual(price, 2580.0)
            mock_ticker_cls.assert_not_called()

    def test_06_eligible_15m_cache_fallback_served_without_network_call(self):
        """
        Eligible 15m intraday cache entry within TTL must be returned without making network calls
        when 5m is not present.
        """
        self.provider._cache["RELIANCE.NS_15m_5d"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(2575.0)]
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            price = self.provider.get_last_price("RELIANCE.NS")
            self.assertEqual(price, 2575.0)
            mock_ticker_cls.assert_not_called()

    def test_07_eligible_1m_cache_fallback_served_without_network_call(self):
        """
        Eligible 1m intraday cache entry within TTL must be returned without making network calls.
        """
        self.provider._cache["RELIANCE.NS_1m_1d"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(2588.0)]
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            price = self.provider.get_last_price("RELIANCE.NS")
            self.assertEqual(price, 2588.0)
            mock_ticker_cls.assert_not_called()

    def test_08_deterministic_priority_between_multiple_eligible_intraday_timeframes(self):
        """
        When multiple eligible intraday timeframes are cached, the higher-resolution
        interval takes deterministic precedence: 1m > 5m > 15m.
        """
        # Both 15m and 5m cached: 5m must take precedence
        self.provider._cache["RELIANCE.NS_15m_5d"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(2570.0)]
        }
        self.provider._cache["RELIANCE.NS_5m_5d"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(2585.0)]
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            price = self.provider.get_last_price("RELIANCE.NS")
            self.assertEqual(price, 2585.0)
            mock_ticker_cls.assert_not_called()

        # When 1m is added: 1m must take precedence over both 5m and 15m
        self.provider._cache["RELIANCE.NS_1m_1d"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(2592.0)]
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            price = self.provider.get_last_price("RELIANCE.NS")
            self.assertEqual(price, 2592.0)
            mock_ticker_cls.assert_not_called()

    def test_09_valid_live_quote_retains_priority_when_cache_empty_or_expired(self):
        """
        When cache is empty or expired, the live quote (fast_info['lastPrice'])
        must be retrieved and returned.
        """
        # Case A: Cache is empty
        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info = {"lastPrice": 2610.0}
            mock_ticker_cls.return_value = mock_inst

            price = self.provider.get_last_price("RELIANCE.NS")
            self.assertEqual(price, 2610.0)

        # Case B: Cache entry exists but is expired (> 900s TTL)
        self.provider._cache["RELIANCE.NS_5m_5d"] = {
            "timestamp": time.time() - 1000,
            "data": [self._make_candle(2500.0)]
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info = {"lastPrice": 2615.0}
            mock_ticker_cls.return_value = mock_inst

            price = self.provider.get_last_price("RELIANCE.NS")
            # Must return live quote 2615.0, not expired 2500.0
            self.assertEqual(price, 2615.0)

    def test_10_live_quote_fallback_to_1d_history_close_when_fast_info_fails(self):
        """
        When cache has no eligible entries and fast_info raises an error,
        it falls back to ticker.history(period="1d", interval="1d") close.
        """
        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info.__getitem__.side_effect = KeyError("lastPrice")
            mock_inst.history.return_value = pd.DataFrame(
                {"Close": [2599.5]}, index=[pd.Timestamp("2026-11-01")]
            )
            mock_ticker_cls.return_value = mock_inst

            price = self.provider.get_last_price("RELIANCE.NS")
            self.assertEqual(price, 2599.5)

    def test_11_cache_entries_from_another_symbol_cannot_be_selected(self):
        """
        Cache entries for other symbols, including prefix-sharing symbols,
        must not be matched.
        """
        self.provider._cache["TCS.NS_5m_5d"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(3800.0)]
        }
        self.provider._cache["RELIANCESEC.NS_5m_5d"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(999.0)]
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info = {"lastPrice": 2600.0}
            mock_ticker_cls.return_value = mock_inst

            price = self.provider.get_last_price("RELIANCE.NS")
            self.assertEqual(price, 2600.0)

    def test_12_symbol_formatting_and_normalization_in_cache_lookup(self):
        """
        Symbol normalization (strip, uppercase, .NS suffix) must correctly match
        formatted cache keys.
        """
        self.provider._cache["RELIANCE.NS_5m_5d"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(2580.0)]
        }

        with patch("yfinance.Ticker") as mock_ticker_cls:
            # All these variations should hit the cache key RELIANCE.NS_5m_5d
            self.assertEqual(self.provider.get_last_price("reliance"), 2580.0)
            self.assertEqual(self.provider.get_last_price("RELIANCE"), 2580.0)
            self.assertEqual(self.provider.get_last_price(" reliance.ns "), 2580.0)
            mock_ticker_cls.assert_not_called()

    def test_13_missing_quote_and_cache_data_follows_safe_failure_behavior(self):
        """
        When no cache entry exists and all remote quote methods raise exceptions,
        the method returns 0.0 without unhandled errors.
        """
        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info.__getitem__.side_effect = RuntimeError("Fatal connection error")
            mock_inst.history.side_effect = RuntimeError("Fatal connection error")
            mock_ticker_cls.return_value = mock_inst

            price = self.provider.get_last_price("UNKNOWN.NS")
            self.assertEqual(price, 0.0)

    def test_14_public_return_type_and_format_preserved(self):
        """
        Ensures get_last_price() always returns a float in all codepaths.
        """
        # Cache hit
        self.provider._cache["RELIANCE.NS_5m_5d"] = {
            "timestamp": time.time(),
            "data": [self._make_candle(2580)]
        }
        res_cache = self.provider.get_last_price("RELIANCE.NS")
        self.assertIsInstance(res_cache, float)

        # Live quote hit
        self.provider._cache = {}
        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info = {"lastPrice": 2600}
            mock_ticker_cls.return_value = mock_inst
            res_live = self.provider.get_last_price("RELIANCE.NS")
            self.assertIsInstance(res_live, float)

        # History fallback hit
        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info.__getitem__.side_effect = KeyError("lastPrice")
            mock_inst.history.return_value = pd.DataFrame(
                {"Close": [2599]}, index=[pd.Timestamp("2026-11-01")]
            )
            mock_ticker_cls.return_value = mock_inst
            res_hist = self.provider.get_last_price("RELIANCE.NS")
            self.assertIsInstance(res_hist, float)

        # Failure
        with patch("yfinance.Ticker") as mock_ticker_cls:
            mock_inst = MagicMock()
            mock_inst.fast_info.__getitem__.side_effect = Exception("err")
            mock_inst.history.side_effect = Exception("err")
            mock_ticker_cls.return_value = mock_inst
            res_fail = self.provider.get_last_price("RELIANCE.NS")
            self.assertIsInstance(res_fail, float)
            self.assertEqual(res_fail, 0.0)


if __name__ == "__main__":
    unittest.main()

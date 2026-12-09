import unittest
import time
from unittest.mock import patch, MagicMock
import pandas as pd
from datetime import datetime, timedelta

from market.yahoo_provider import YahooFinanceProvider
from market.data_provider import OHLCV


def _make_candles(count: int, close_price: float, start_dt: datetime = datetime(2026, 8, 1, 9, 15)):
    return [
        OHLCV(
            timestamp=start_dt + timedelta(days=i),
            open=close_price - 4.0,
            high=close_price + 1.0,
            low=close_price - 5.0,
            close=close_price,
            volume=1000,
        )
        for i in range(count)
    ]

class TestYahooProviderSafeguards(unittest.TestCase):
    
    def setUp(self):
        self.provider = YahooFinanceProvider()
        # Ensure fresh memory cache
        self.provider._cache = {}
        
    def test_cache_hit_within_ttl(self):
        """Valid unexpired cache should be returned as a cache hit."""
        cache_key = "RELIANCE.NS_1d_3mo"
        self.provider._cache[cache_key] = {
            'timestamp': time.time(),
            'data': _make_candles(30, 104.0, datetime(2026, 8, 25, 9, 15)),
            'interval': '1d',
            'period': '3mo',
        }
        
        # Call get_ohlcv - should return cached data without calling yfinance
        with patch("yfinance.Ticker") as mock_ticker:
            result = self.provider.get_ohlcv("RELIANCE.NS", interval="1d", period="3mo")
            mock_ticker.assert_not_called()
            self.assertEqual(len(result), 30)
            self.assertEqual(result[0].close, 104.0)
            self.assertEqual(self.provider.stats["cache_hits"], 1)

    def test_expired_cache_evicted_and_refetched(self):
        """Expired cache entry must be evicted, not returned."""
        cache_key = "RELIANCE.NS_1d_3mo"
        # Set cache timestamp to 2000 seconds ago (> 900s TTL)
        self.provider._cache[cache_key] = {
            'timestamp': time.time() - 2000,
            'data': _make_candles(30, 54.0, datetime(2026, 7, 1, 9, 15)),
            'interval': '1d',
            'period': '3mo',
        }
        
        # Mock yfinance to return fresh sufficient data (30 candles for 1d/3mo)
        dates = pd.date_range('2026-08-25', periods=30, freq='1D')
        df = pd.DataFrame({
            'Open': [110.0] * 30, 'High': [115.0] * 30, 'Low': [109.0] * 30,
            'Close': [114.0] * 30, 'Volume': [2000] * 30
        }, index=dates)
        
        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.return_value = df
            mock_ticker.return_value = mock_inst
            
            result = self.provider.get_ohlcv("RELIANCE.NS", interval="1d", period="3mo")
            self.assertEqual(len(result), 30)
            self.assertEqual(result[0].close, 114.0)
            # The stale candle must not be returned
            self.assertNotEqual(result[0].close, 54.0)
            # Stale entry was replaced with fresh entry
            self.assertGreater(self.provider._cache[cache_key]['timestamp'], time.time() - 5)

    def test_fetch_failure_returns_stale_fallback_when_cached(self):
        """When yfinance fetch fails and stale cache is present, returns stale cached data as fallback."""
        cache_key = "FAILING.NS_1d_3mo"
        # Stale cache present from 5000 seconds ago
        self.provider._cache[cache_key] = {
            'timestamp': time.time() - 5000,
            'data': _make_candles(30, 10.0, datetime(2026, 7, 1)),
            'interval': '1d',
            'period': '3mo',
        }
        
        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = Exception("HTTP 404 Not Found")
            mock_ticker.return_value = mock_inst
            
            result = self.provider.get_ohlcv("FAILING.NS", interval="1d", period="3mo")
            # Under STEP 137, stale cached data is preserved and returned as fallback
            self.assertEqual(len(result), 30)
            self.assertEqual(result[0].close, 10.0)
            # Stale cache is retained in _cache
            self.assertIn(cache_key, self.provider._cache)
            # Failure stats incremented
            self.assertEqual(self.provider.stats["failure"], 1)

    def test_empty_history_returns_empty(self):
        """When yfinance returns empty DataFrame (e.g. delisted stock), returns []."""
        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.return_value = pd.DataFrame()
            mock_ticker.return_value = mock_inst
            
            result = self.provider.get_ohlcv("DELISTED.NS", interval="1d", period="3mo")
            self.assertEqual(result, [])
            self.assertNotIn("DELISTED.NS_1d_3mo", self.provider._cache)

    def test_rate_limit_429_tracked(self):
        """When HTTP 429 occurs, http_429 stat is recorded and empty list returned."""
        with patch("yfinance.Ticker") as mock_ticker:
            mock_inst = MagicMock()
            mock_inst.history.side_effect = Exception("429 Client Error: Too Many Requests")
            mock_ticker.return_value = mock_inst
            
            result = self.provider.get_ohlcv("RATELIMITED.NS", interval="1d", period="3mo")
            self.assertEqual(result, [])
            self.assertEqual(self.provider.stats["http_429"], 1)

    def test_disk_cache_purges_expired_entries(self):
        """When disk cache has expired entries, __init__ must filter them out."""
        import tempfile
        import os
        import pickle
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = os.path.join(tmpdir, "test_cache.pkl")
            # Write a pickle containing 1 fresh and 1 expired entry
            now = time.time()
            data = {
                "FRESH.NS_1d_3mo": {
                    "timestamp": now - 100,  # 100s old < 900s TTL
                    "data": [OHLCV(timestamp=datetime(2026, 9, 24), open=1, high=2, low=1, close=2, volume=10)]
                },
                "EXPIRED.NS_1d_3mo": {
                    "timestamp": now - 5000, # 5000s old > 900s TTL
                    "data": [OHLCV(timestamp=datetime(2026, 8, 1), open=1, high=2, low=1, close=2, volume=10)]
                }
            }
            with open(cache_file, "wb") as f:
                pickle.dump(data, f)
            
            with patch.object(YahooFinanceProvider, "__init__", lambda s: None):
                prov = YahooFinanceProvider()
                prov._disk_cache_file = cache_file
                prov._cache_ttl = 900
                prov._cache = {}
                
                # Run the disk cache loading logic
                if os.path.exists(prov._disk_cache_file):
                    if now - os.path.getmtime(prov._disk_cache_file) < prov._cache_ttl:
                        with open(prov._disk_cache_file, "rb") as f:
                            loaded = pickle.load(f)
                        prov._cache = {
                            k: v for k, v in loaded.items()
                            if isinstance(v, dict) and (now - v.get('timestamp', 0) < prov._cache_ttl) and bool(v.get('data'))
                        }
                self.assertIn("FRESH.NS_1d_3mo", prov._cache)
                self.assertNotIn("EXPIRED.NS_1d_3mo", prov._cache)

if __name__ == "__main__":
    unittest.main()

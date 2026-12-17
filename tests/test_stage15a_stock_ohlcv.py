import asyncio
import unittest
from datetime import datetime
from unittest.mock import patch

from fastapi import HTTPException

from api.main import get_stock_ohlcv
from market.data_provider import OHLCV


class TestStage15AStockOhlcv(unittest.TestCase):
    def test_valid_ohlcv_candles_and_timeframe_mapping(self):
        sample = [
            OHLCV(timestamp=datetime(2026, 12, 16, 9, 15), open=1840.0, high=1860.0, low=1830.0, close=1855.0, volume=120000),
            OHLCV(timestamp=datetime(2026, 12, 17, 9, 15), open=1855.0, high=1875.0, low=1850.0, close=1870.0, volume=150000),
        ]
        with patch("market.market_data_manager.MarketDataManager.get_historical", return_value=sample) as mock_hist:
            res = asyncio.run(get_stock_ohlcv("infy.ns", timeframe="15m"))
        mock_hist.assert_called_once_with("INFY.NS", interval="15m", period="5d")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["symbol"], "INFY.NS")
        self.assertEqual(res["interval"], "15m")
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["candles"][0]["open"], 1840.0)
        self.assertEqual(res["candles"][1]["close"], 1870.0)

    def test_empty_candles_returns_empty_list_without_fabrication(self):
        with patch("market.market_data_manager.MarketDataManager.get_historical", return_value=[]):
            res = asyncio.run(get_stock_ohlcv("TCS.NS", timeframe="Daily"))
        self.assertEqual(res["count"], 0)
        self.assertEqual(res["candles"], [])

    def test_unsupported_timeframe_returns_400(self):
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(get_stock_ohlcv("INFY.NS", timeframe="2s"))
        self.assertEqual(ctx.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()

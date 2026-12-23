import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from market.data_provider import OHLCV
from market.market_data_manager import MarketDataManager
from market.paytm_provider import ProvenanceOHLCVList
from strategy.uts.market_data_adapter import (
    UTSMarketDataAdapter,
    UTSMarketDataRequest,
)


NOW = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)


def make_ohlcv(start, count, interval_minutes=5):
    candles = []
    for index in range(count):
        timestamp = start + timedelta(minutes=interval_minutes * index)
        close = 100.0 + index
        candles.append(
            OHLCV(
                timestamp=timestamp,
                open=close - 0.2,
                high=close + 0.5,
                low=close - 0.5,
                close=close,
                volume=1000 + index,
            )
        )
    return candles


class FakePaytmProvider:
    def __init__(self, candles, *, provider="PaytmMoney", fallback_used=False, timestamp_type="close"):
        self.candles = candles
        self.provenance = {
            "provider": provider,
            "fallback_used": fallback_used,
            "candle_timestamp_type": timestamp_type,
        }
        self.calls = []

    def get_intraday(self, symbol, interval="15m", period="5d"):
        self.calls.append((symbol, interval, period))
        return ProvenanceOHLCVList(self.candles, self.provenance)


class FakeYahooProvider:
    def __init__(self, candles):
        self.candles = candles
        self.calls = []

    def get_ohlcv(self, symbol, interval="1d", period="3mo"):
        self.calls.append((symbol, interval, period))
        return list(self.candles)


class FakeAngelProvider:
    def __init__(self, candles):
        self.candles = candles
        self.calls = []

    def get_intraday(self, symbol, interval="15m", period="5d"):
        self.calls.append((symbol, interval, period))
        return list(self.candles)


class TestUTSMarketDataManagerIntegration(unittest.TestCase):
    def request(self, interval="5m", *, min_candles=2, timestamp_type=None):
        return UTSMarketDataRequest(
            interval=interval,
            period="5d",
            fetch_method="get_intraday",
            min_candles=min_candles,
            timestamp_type=timestamp_type,
        )

    def test_paytm_intraday_provenance_flows_through_real_manager_and_adapter(self):
        candles = make_ohlcv(NOW - timedelta(minutes=10), 2)
        paytm = FakePaytmProvider(candles)
        yahoo = FakeYahooProvider([])
        with patch.dict("os.environ", {"MARKET_PROVIDER": "paytm"}):
            manager = MarketDataManager(
                yahoo_provider=yahoo,
                paytm_provider=paytm,
                config=SimpleNamespace(market_provider="paytm"),
            )
            result = UTSMarketDataAdapter(manager).fetch(
                symbol="TEST",
                timeframe_requests={"5m": self.request()},
                required_timeframes=("5m",),
                now_dt=NOW,
            )

        self.assertEqual(result.status, "READY")
        self.assertEqual(result.symbol, "TEST")
        self.assertEqual(result.candle_counts["5m"], 2)
        self.assertEqual(result.provenance["5m"]["provider"], "PaytmMoney")
        self.assertFalse(result.provenance["5m"]["fallback_used"])
        self.assertEqual(result.provenance["5m"]["timestamp_type_used"], "close")
        self.assertEqual(paytm.calls, [("TEST", "5m", "5d")])
        self.assertEqual(yahoo.calls, [])

    def test_bse_intraday_routes_to_yahoo_and_adapter_filters_forming_candle(self):
        candles = make_ohlcv(NOW - timedelta(minutes=15), 4)
        yahoo = FakeYahooProvider(candles)
        paytm = FakePaytmProvider([])
        with patch.dict("os.environ", {"MARKET_PROVIDER": "paytm"}):
            manager = MarketDataManager(
                yahoo_provider=yahoo,
                paytm_provider=paytm,
                config=SimpleNamespace(market_provider="paytm"),
            )
            result = UTSMarketDataAdapter(manager).fetch(
                symbol="TEST.BO",
                timeframe_requests={"5m": self.request(min_candles=3)},
                required_timeframes=("5m",),
                now_dt=NOW,
            )

        self.assertEqual(result.status, "READY")
        self.assertEqual(result.candle_counts["5m"], 3)
        self.assertEqual(result.provenance["5m"]["provider"], "YahooFinance")
        self.assertEqual(result.provenance["5m"]["timestamp_type_used"], "open")
        self.assertEqual(yahoo.calls, [("TEST.BO", "5m", "5d")])
        self.assertEqual(paytm.calls, [])

    def test_angel_intraday_without_verified_timestamp_semantics_fails_closed(self):
        candles = make_ohlcv(NOW - timedelta(minutes=10), 3)
        angel = FakeAngelProvider(candles)
        yahoo = FakeYahooProvider([])
        with patch.dict("os.environ", {"MARKET_PROVIDER": "angel"}):
            manager = MarketDataManager(
                yahoo_provider=yahoo,
                angel_provider=angel,
                config=SimpleNamespace(market_provider="angel"),
            )
            result = UTSMarketDataAdapter(manager).fetch(
                symbol="TEST",
                timeframe_requests={"5m": self.request(min_candles=2)},
                required_timeframes=("5m",),
                now_dt=NOW,
            )

        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("timestamp semantics are unknown", result.reasons[0])
        self.assertEqual(angel.calls, [("TEST", "5m", "5d")])
        self.assertEqual(yahoo.calls, [])

    def test_paytm_fallback_provenance_is_preserved_without_silent_relabeling(self):
        candles = make_ohlcv(NOW - timedelta(minutes=10), 2)
        paytm = FakePaytmProvider(
            candles,
            provider="YahooFinance (Fallback)",
            fallback_used=True,
            timestamp_type="close",
        )
        with patch.dict("os.environ", {"MARKET_PROVIDER": "paytm"}):
            manager = MarketDataManager(
                yahoo_provider=FakeYahooProvider([]),
                paytm_provider=paytm,
                config=SimpleNamespace(market_provider="paytm"),
            )
            result = UTSMarketDataAdapter(manager).fetch(
                symbol="TEST",
                timeframe_requests={"5m": self.request()},
                required_timeframes=("5m",),
                now_dt=NOW,
            )

        self.assertEqual(result.status, "READY")
        self.assertTrue(result.provenance["5m"]["fallback_used"])
        self.assertEqual(result.provenance["5m"]["provider"], "YahooFinance (Fallback)")

    def test_manager_does_not_change_original_provider_candle_objects(self):
        candles = make_ohlcv(NOW - timedelta(minutes=10), 2)
        before = [(item.timestamp, item.open, item.high, item.low, item.close) for item in candles]
        paytm = FakePaytmProvider(candles)
        with patch.dict("os.environ", {"MARKET_PROVIDER": "paytm"}):
            manager = MarketDataManager(
                yahoo_provider=FakeYahooProvider([]),
                paytm_provider=paytm,
                config=SimpleNamespace(market_provider="paytm"),
            )
            result = UTSMarketDataAdapter(manager).fetch(
                symbol="TEST",
                timeframe_requests={"5m": self.request()},
                required_timeframes=("5m",),
                now_dt=NOW,
            )

        after = [(item.timestamp, item.open, item.high, item.low, item.close) for item in candles]
        self.assertEqual(result.status, "READY")
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()

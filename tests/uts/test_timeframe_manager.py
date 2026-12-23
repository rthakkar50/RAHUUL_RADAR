import unittest
from datetime import datetime, timedelta

from strategy.uts.timeframe_manager import TimeframeManager
from strategy.uts.trend_engine import TrendConfig


def make_candles(count=30, direction="up"):
    start = datetime(2026, 2, 18, 9, 15)
    price = 100.0 if direction != "down" else 300.0
    rows = []
    for index in range(count):
        if direction == "up":
            close = price + 0.8
        elif direction == "down":
            close = price - 0.5
        else:
            close = price
        rows.append({
            "timestamp": start + timedelta(minutes=5 * index),
            "open": price,
            "high": max(price, close) + 0.3,
            "low": min(price, close) - 0.3,
            "close": close,
            "volume": 1000 + index,
        })
        price = close
    return rows


class TestUTSTimeframeManager(unittest.TestCase):
    def setUp(self):
        self.manager = TimeframeManager(TrendConfig(
            ema_fast_period=3,
            ema_mid_period=5,
            ema_slow_period=10,
            atr_period=5,
            adx_period=5,
        ))

    def test_all_bullish_timeframes_align(self):
        data = {
            "1h": make_candles(direction="up"),
            "15m": make_candles(direction="up"),
            "5m": make_candles(direction="up"),
        }
        result = self.manager.evaluate(
            data,
            required_timeframes=("1h", "15m", "5m"),
            symbol="TEST",
        )
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.alignment, "BULLISH")
        self.assertEqual(result.direction, "BULLISH")
        self.assertEqual(len(result.evaluations), 3)

    def test_all_bearish_timeframes_align(self):
        data = {
            "1h": make_candles(direction="down"),
            "15m": make_candles(direction="down"),
        }
        result = self.manager.evaluate(data, required_timeframes=("1h", "15m"))
        self.assertEqual(result.alignment, "BEARISH")

    def test_all_neutral_timeframes_return_neutral(self):
        data = {
            "1h": make_candles(direction="flat"),
            "15m": make_candles(direction="flat"),
        }
        result = self.manager.evaluate(data, required_timeframes=("1h", "15m"))
        self.assertEqual(result.alignment, "NEUTRAL")

    def test_disagreeing_timeframes_return_mixed(self):
        data = {
            "1h": make_candles(direction="up"),
            "15m": make_candles(direction="down"),
        }
        result = self.manager.evaluate(data, required_timeframes=("1h", "15m"))
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.alignment, "MIXED")
        self.assertEqual(result.direction, "MIXED")

    def test_missing_required_timeframe_is_incomplete(self):
        result = self.manager.evaluate(
            {"1h": make_candles()},
            required_timeframes=("1h", "15m"),
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertEqual(result.alignment, "INCOMPLETE")
        self.assertEqual(result.missing_timeframes, ("15m",))

    def test_insufficient_candles_in_one_timeframe_is_incomplete(self):
        data = {
            "1h": make_candles(),
            "5m": make_candles(9),
        }
        result = self.manager.evaluate(data, required_timeframes=("1h", "5m"))
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertEqual(result.evaluations[1].trend.status, "INSUFFICIENT_DATA")

    def test_extra_timeframes_are_not_used(self):
        data = {
            "1h": make_candles(direction="up"),
            "15m": make_candles(direction="up"),
            "1m": make_candles(direction="down"),
        }
        result = self.manager.evaluate(data, required_timeframes=("1h", "15m"))
        self.assertEqual(result.alignment, "BULLISH")
        self.assertEqual(result.required_timeframes, ("1h", "15m"))

    def test_required_timeframes_must_be_non_empty_and_unique(self):
        with self.assertRaises(ValueError):
            self.manager.evaluate({}, required_timeframes=())
        with self.assertRaises(ValueError):
            self.manager.evaluate({}, required_timeframes=("1h", "1H"))

    def test_mapping_keys_must_not_duplicate_after_normalization(self):
        data = {
            "1h": make_candles(),
            "1H": make_candles(),
        }
        with self.assertRaises(ValueError):
            self.manager.evaluate(data, required_timeframes=("1h",))

    def test_invalid_mapping_type_is_rejected(self):
        with self.assertRaises(TypeError):
            self.manager.evaluate([], required_timeframes=("1h",))


if __name__ == "__main__":
    unittest.main()

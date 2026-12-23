import unittest
from datetime import datetime, timedelta

from strategy.uts.trend_engine import TrendConfig, TrendEngine


def make_candles(count, direction="up"):
    start = datetime(2026, 2, 2, 9, 15)
    rows = []
    price = 300.0 if direction == "down" else 100.0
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


class TestUTSTrendEngine(unittest.TestCase):
    def test_bullish_ema_structure(self):
        result = TrendEngine().evaluate(make_candles(240, "up"), symbol="TEST", timeframe="5m")
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.direction, "BULLISH")
        self.assertGreater(result.close, result.ema_fast)
        self.assertGreater(result.ema_fast, result.ema_mid)
        self.assertGreater(result.ema_mid, result.ema_slow)
        self.assertEqual(result.bars_used, 240)
        self.assertIn("TEST / 5m", result.reasons[0])

    def test_bearish_ema_structure(self):
        result = TrendEngine().evaluate(make_candles(240, "down"))
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.direction, "BEARISH")
        self.assertLess(result.close, result.ema_fast)
        self.assertLess(result.ema_fast, result.ema_mid)
        self.assertLess(result.ema_mid, result.ema_slow)

    def test_mixed_or_flat_ema_structure_is_neutral(self):
        result = TrendEngine().evaluate(make_candles(240, "flat"))
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.direction, "NEUTRAL")

    def test_insufficient_history_is_not_misreported_as_neutral(self):
        result = TrendEngine().evaluate(make_candles(199, "up"))
        self.assertEqual(result.status, "INSUFFICIENT_DATA")
        self.assertEqual(result.direction, "UNKNOWN")
        self.assertIsNone(result.ema_slow)
        self.assertEqual(result.bars_used, 199)

    def test_custom_ema_periods_are_supported(self):
        config = TrendConfig(
            ema_fast_period=5,
            ema_mid_period=10,
            ema_slow_period=20,
            atr_period=5,
            adx_period=5,
        )
        result = TrendEngine(config).evaluate(make_candles(30, "up"))
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.direction, "BULLISH")

    def test_invalid_ema_order_is_rejected(self):
        with self.assertRaises(ValueError):
            TrendConfig(ema_fast_period=20, ema_mid_period=10, ema_slow_period=50)

    def test_invalid_period_is_rejected(self):
        with self.assertRaises(ValueError):
            TrendConfig(ema_fast_period=0)

    def test_invalid_candle_data_is_rejected(self):
        rows = make_candles(210, "up")
        rows[-1]["low"] = rows[-1]["high"] + 1
        with self.assertRaises(ValueError):
            TrendEngine().evaluate(rows)


if __name__ == "__main__":
    unittest.main()

import unittest
from datetime import datetime, timedelta

from strategy.uts.liquidity_engine import LiquidityConfig, LiquidityEngine


def base_candles():
    start = datetime(2026, 2, 10, 9, 15)
    rows = []
    for index in range(3):
        rows.append({
            "timestamp": start + timedelta(minutes=5 * index),
            "open": 100.0,
            "high": 102.0,
            "low": 98.0,
            "close": 100.0,
            "volume": 1000,
        })
    return rows


def append_current(rows, *, high, low, close):
    rows.append({
        "timestamp": datetime(2026, 2, 10, 9, 30),
        "open": 100.0,
        "high": high,
        "low": low,
        "close": close,
        "volume": 1200,
    })
    return rows


class TestUTSLiquidityEngine(unittest.TestCase):
    def test_sell_side_sweep_produces_bullish_direction(self):
        rows = append_current(base_candles(), high=101.0, low=97.0, close=99.0)
        result = LiquidityEngine(LiquidityConfig(lookback=3)).evaluate(rows)
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.direction, "BULLISH")
        self.assertEqual(result.sweep_type, "SELL_SIDE")
        self.assertEqual(result.reference_level, 98.0)
        self.assertEqual(result.sweep_extreme, 97.0)
        self.assertEqual(result.penetration, 1.0)

    def test_buy_side_sweep_produces_bearish_direction(self):
        rows = append_current(base_candles(), high=103.0, low=99.0, close=101.0)
        result = LiquidityEngine(LiquidityConfig(lookback=3)).evaluate(rows)
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.direction, "BEARISH")
        self.assertEqual(result.sweep_type, "BUY_SIDE")
        self.assertEqual(result.reference_level, 102.0)
        self.assertEqual(result.sweep_extreme, 103.0)
        self.assertEqual(result.penetration, 1.0)

    def test_both_sides_swept_is_ambiguous(self):
        rows = append_current(base_candles(), high=103.0, low=97.0, close=100.0)
        result = LiquidityEngine(LiquidityConfig(lookback=3)).evaluate(rows)
        self.assertEqual(result.direction, "AMBIGUOUS")
        self.assertEqual(result.sweep_type, "BOTH")
        self.assertIsNone(result.reference_level)

    def test_no_sweep_returns_none(self):
        rows = append_current(base_candles(), high=101.0, low=99.0, close=100.0)
        result = LiquidityEngine(LiquidityConfig(lookback=3)).evaluate(rows)
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.direction, "NONE")
        self.assertEqual(result.sweep_type, "NONE")

    def test_equal_level_touch_is_not_a_sweep(self):
        rows = append_current(base_candles(), high=102.0, low=98.0, close=100.0)
        result = LiquidityEngine(LiquidityConfig(lookback=3)).evaluate(rows)
        self.assertEqual(result.direction, "NONE")

    def test_insufficient_history_is_explicit(self):
        result = LiquidityEngine(LiquidityConfig(lookback=3)).evaluate(base_candles())
        self.assertEqual(result.status, "INSUFFICIENT_DATA")
        self.assertEqual(result.direction, "UNKNOWN")
        self.assertEqual(result.bars_used, 3)

    def test_invalid_ohlc_is_rejected(self):
        rows = append_current(base_candles(), high=101.0, low=99.0, close=100.0)
        rows[1]["close"] = rows[1]["high"] + 1
        with self.assertRaises(ValueError):
            LiquidityEngine(LiquidityConfig(lookback=3)).evaluate(rows)

    def test_invalid_lookback_is_rejected(self):
        with self.assertRaises(ValueError):
            LiquidityConfig(lookback=1)


if __name__ == "__main__":
    unittest.main()

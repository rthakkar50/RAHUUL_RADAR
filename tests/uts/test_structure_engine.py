import unittest
from datetime import datetime, timedelta

from strategy.uts.structure_engine import StructureConfig, StructureEngine


def bullish_break_data():
    values = [
        (11, 8, 10),
        (12, 9, 11),
        (15, 10, 13),
        (12, 9, 11),
        (11, 8, 10),
        (16, 12, 15.5),
    ]
    return make_rows(values)


def bearish_break_data():
    values = [
        (112, 108, 110),
        (111, 107, 109),
        (110, 95, 100),
        (111, 106, 108),
        (112, 107, 109),
        (98, 93, 94),
    ]
    return make_rows(values)


def make_rows(values):
    start = datetime(2026, 2, 12, 9, 15)
    rows = []
    for index, (high, low, close) in enumerate(values):
        open_price = min(max(close, low), high)
        rows.append({
            "timestamp": start + timedelta(minutes=5 * index),
            "open": open_price,
            "high": float(high),
            "low": float(low),
            "close": float(close),
            "volume": 1000 + index,
        })
    return rows


class TestUTSStructureEngine(unittest.TestCase):
    def setUp(self):
        self.engine = StructureEngine(StructureConfig(left_bars=2, right_bars=2))

    def test_confirmed_swing_high_break_is_bos_up_with_bullish_bias(self):
        result = self.engine.evaluate(bullish_break_data(), market_bias="BULLISH")
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.direction, "UP")
        self.assertEqual(result.event, "BOS_UP")
        self.assertEqual(result.swing_high, 15.0)
        self.assertEqual(result.break_level, 15.0)

    def test_swing_high_break_is_choch_up_with_bearish_bias(self):
        result = self.engine.evaluate(bullish_break_data(), market_bias="BEARISH")
        self.assertEqual(result.event, "CHOCH_UP")

    def test_confirmed_swing_low_break_is_bos_down_with_bearish_bias(self):
        result = self.engine.evaluate(bearish_break_data(), market_bias="BEARISH")
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.direction, "DOWN")
        self.assertEqual(result.event, "BOS_DOWN")
        self.assertEqual(result.swing_low, 95.0)
        self.assertEqual(result.break_level, 95.0)

    def test_swing_low_break_is_choch_down_with_bullish_bias(self):
        result = self.engine.evaluate(bearish_break_data(), market_bias="BULLISH")
        self.assertEqual(result.event, "CHOCH_DOWN")

    def test_neutral_bias_returns_break_not_bos_or_choch(self):
        result = self.engine.evaluate(bullish_break_data())
        self.assertEqual(result.event, "BREAK_UP")

    def test_no_close_cross_returns_none(self):
        values = [
            (11, 8, 10),
            (12, 9, 11),
            (15, 10, 13),
            (12, 9, 11),
            (11, 8, 10),
            (14, 9, 14),
        ]
        result = self.engine.evaluate(make_rows(values), market_bias="BULLISH")
        self.assertEqual(result.direction, "NONE")
        self.assertEqual(result.event, "NONE")

    def test_latest_unconfirmed_high_is_not_used_as_swing(self):
        values = [
            (10, 8, 9),
            (11, 9, 10),
            (12, 10, 11),
            (13, 11, 12),
            (14, 12, 13),
            (16, 14, 15),
        ]
        result = self.engine.evaluate(make_rows(values))
        self.assertIsNone(result.swing_high)
        self.assertEqual(result.event, "NONE")

    def test_insufficient_history_is_explicit(self):
        result = self.engine.evaluate(make_rows([(11, 8, 10)] * 5))
        self.assertEqual(result.status, "INSUFFICIENT_DATA")
        self.assertEqual(result.direction, "UNKNOWN")

    def test_invalid_market_bias_is_rejected(self):
        with self.assertRaises(ValueError):
            self.engine.evaluate(bullish_break_data(), market_bias="SIDEWAYS")

    def test_invalid_ohlc_is_rejected(self):
        rows = bullish_break_data()
        rows[-1]["close"] = rows[-1]["high"] + 1
        with self.assertRaises(ValueError):
            self.engine.evaluate(rows)

    def test_invalid_config_is_rejected(self):
        with self.assertRaises(ValueError):
            StructureConfig(left_bars=0)


if __name__ == "__main__":
    unittest.main()

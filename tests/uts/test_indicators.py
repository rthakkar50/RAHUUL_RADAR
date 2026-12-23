import unittest
from datetime import datetime, timedelta

from strategy.uts.indicators import (
    adx, atr, calculate_indicator_snapshot, ema, rsi, session_vwap, volume_sma,
)


def candles(count=40):
    start = datetime(2026, 1, 5, 9, 15)
    rows = []
    price = 100.0
    for index in range(count):
        open_price = price
        close = price + (0.6 if index % 5 else 0.2)
        rows.append({
            "timestamp": start + timedelta(minutes=5 * index),
            "open": open_price,
            "high": max(open_price, close) + 0.4,
            "low": min(open_price, close) - 0.3,
            "close": close,
            "volume": 100 + index,
        })
        price = close
    return rows


class TestUTSIndicators(unittest.TestCase):
    def test_ema_warms_up_with_sma(self):
        result = ema([1, 2, 3, 4, 5], 3)
        self.assertEqual(result[:2], [None, None])
        self.assertAlmostEqual(result[2], 2.0)
        self.assertAlmostEqual(result[3], 3.0)

    def test_rsi_warmup_and_bullish_series(self):
        values = rsi([float(i) for i in range(20)], 5)
        self.assertTrue(all(value is None for value in values[:5]))
        self.assertEqual(values[5], 100.0)
        self.assertEqual(values[-1], 100.0)

    def test_atr_returns_none_until_warmup(self):
        result = atr(candles(10), 5)
        self.assertTrue(all(value is None for value in result[:4]))
        self.assertIsNotNone(result[4])
        self.assertGreater(result[-1], 0)

    def test_adx_warmup_and_bounded_values(self):
        result = adx(candles(40), 5)
        self.assertTrue(all(value is None for value in result[:9]))
        self.assertIsNotNone(result[9])
        self.assertTrue(all(0 <= value <= 100 for value in result if value is not None))

    def test_volume_sma_warmup_and_average(self):
        rows = candles(25)
        result = volume_sma(rows, 20)
        self.assertTrue(all(value is None for value in result[:19]))
        self.assertAlmostEqual(result[19], sum(row["volume"] for row in rows[:20]) / 20)

    def test_session_vwap_resets_on_new_date(self):
        rows = candles(2)
        rows[0]["timestamp"] = datetime(2026, 1, 5, 15, 25)
        rows[1]["timestamp"] = datetime(2026, 1, 6, 9, 15)
        result = session_vwap(rows)
        expected = (rows[1]["high"] + rows[1]["low"] + rows[1]["close"]) / 3
        self.assertAlmostEqual(result[1], expected)

    def test_snapshot_returns_latest_values(self):
        result = calculate_indicator_snapshot(candles(50))
        self.assertIsNotNone(result["close"])
        self.assertIsNotNone(result["ema_20"])
        self.assertIsNotNone(result["ema_50"])
        self.assertIsNotNone(result["atr"])
        self.assertIsNotNone(result["rsi"])
        self.assertIsNotNone(result["adx"])
        self.assertIsNotNone(result["vwap"])
        self.assertIsNotNone(result["volume_sma_20"])

    def test_insufficient_history_is_explicit(self):
        result = calculate_indicator_snapshot(candles(8))
        self.assertIsNone(result["ema_20"])
        self.assertIsNone(result["atr"])
        self.assertIsNone(result["rsi"])
        self.assertIsNone(result["adx"])

    def test_prefix_values_do_not_change_when_future_candles_are_added(self):
        rows = candles(50)
        short = ema([row["close"] for row in rows[:35]], 10)
        long = ema([row["close"] for row in rows], 10)
        self.assertEqual(short, long[:35])

    def test_invalid_ohlc_is_rejected(self):
        rows = candles(3)
        rows[1]["low"] = rows[1]["high"] + 1
        with self.assertRaises(ValueError):
            atr(rows, 2)

    def test_invalid_period_is_rejected(self):
        with self.assertRaises(ValueError):
            ema([1, 2, 3], 0)


if __name__ == "__main__":
    unittest.main()

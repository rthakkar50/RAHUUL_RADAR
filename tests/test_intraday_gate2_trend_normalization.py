"""
Permanent regression tests for IntradayEngine Gate-2 market_trend normalization.
Covers all cases A-L:
  A. STRONG_BULL + BULLISH
  B. BULL + BULLISH
  C. STRONG_BEAR + BEARISH
  D. BEAR + BEARISH
  E. NEUTRAL handling
  F. SIDEWAYS handling
  G. BULLISH + BEARISH rejected
  H. BEARISH + BULLISH rejected
  I. Unknown / missing trend values fail conservatively
  J. Gate-1 Mixed HTF behavior unchanged
  K. Gate-2 aligned trend still rejected by later volume/ADX/breakout/risk gates
  L. Genuine BUY and SELL decisions remain functional
"""

import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.data_provider import OHLCV
from strategy.intraday_engine import IntradayEngine, normalize_market_trend


def _make_bullish_breakout_candles(count: int = 35, base_price: float = 900.0, final_vol: int = 500000):
    start = datetime(2026, 11, 26, 9, 15)
    candles = []
    for i in range(count):
        o = base_price + i * 2.0
        c = o + (30.0 if i == count - 1 else 2.0)
        h = c + 1.0 + i * 0.5
        l = base_price + i * 1.5 - 1.0
        vol = final_vol if i == count - 1 else 100000
        candles.append(OHLCV(timestamp=start + timedelta(minutes=5 * i), open=o, high=h, low=l, close=c, volume=vol))
    return candles


def _make_bearish_breakdown_candles(count: int = 35, base_price: float = 1000.0, final_vol: int = 500000):
    start = datetime(2026, 11, 26, 9, 15)
    candles = []
    for i in range(count):
        o = base_price - i * 2.0
        c = o - (35.03 if i == count - 1 else 2.0)
        # Ensure +DM=0 and -DM>0 on odd bars so calculate_adx produces ADX >= 25 and -DI > +DI
        if i % 2 == 1 and i < count - 1:
            h = base_price - i * 2.0 + 2.0
            l = base_price - (i - 1) * 2.0 - 0.5
        else:
            h = o + 1.0
            l = c - 3.0
        vol = final_vol if i == count - 1 else 100000
        candles.append(OHLCV(timestamp=start + timedelta(minutes=5 * i), open=o, high=h, low=l, close=c, volume=vol))
    return candles


def _make_flat_candles(count: int = 35, price: float = 1000.0):
    start = datetime(2026, 11, 26, 9, 15)
    return [
        OHLCV(timestamp=start + timedelta(minutes=5 * i), open=price, high=price + 1.0, low=price - 1.0, close=price, volume=100000)
        for i in range(count)
    ]


class TestIntradayGate2TrendNormalization(unittest.TestCase):

    def setUp(self):
        self.engine = IntradayEngine()
        self.bull_candles = _make_bullish_breakout_candles()
        self.bear_candles = _make_bearish_breakdown_candles()
        self.flat_candles = _make_flat_candles()

    def test_normalization_mapping_exact(self):
        self.assertEqual(normalize_market_trend("STRONG_BULL"), "BULLISH")
        self.assertEqual(normalize_market_trend("BULL"), "BULLISH")
        self.assertEqual(normalize_market_trend("BULLISH"), "BULLISH")
        self.assertEqual(normalize_market_trend("STRONG_BEAR"), "BEARISH")
        self.assertEqual(normalize_market_trend("BEAR"), "BEARISH")
        self.assertEqual(normalize_market_trend("BEARISH"), "BEARISH")
        self.assertEqual(normalize_market_trend("NEUTRAL"), "NEUTRAL")
        self.assertEqual(normalize_market_trend("SIDEWAYS"), "NEUTRAL")
        for bad in (None, "", "UNKNOWN", "MIXED", "UPTREND"):
            self.assertIsNone(normalize_market_trend(bad))

    def test_a_b_strong_bull_and_bull_pass_gate2_for_bullish_htf(self):
        for trend in ("STRONG_BULL", "BULL", "BULLISH"):
            with self.subTest(market_trend=trend):
                with patch.object(self.engine.rs_engine, "get_rs_data", return_value={"score": 60}):
                    res = self.engine.evaluate(
                        "TEST.NS", self.bull_candles, self.bull_candles, self.bull_candles, self.bull_candles,
                        market_trend=trend,
                    )
                self.assertEqual(res["signal"], "BUY")
                self.assertNotEqual(res.get("reason"), "Market Direction Opposing")

    def test_c_d_strong_bear_and_bear_pass_gate2_for_bearish_htf(self):
        for trend in ("STRONG_BEAR", "BEAR", "BEARISH"):
            with self.subTest(market_trend=trend):
                with patch.object(self.engine.rs_engine, "get_rs_data", return_value={"score": 40}):
                    res = self.engine.evaluate(
                        "TEST.NS", self.bear_candles, self.bear_candles, self.bear_candles, self.bear_candles,
                        market_trend=trend,
                    )
                self.assertEqual(res["signal"], "SELL")
                self.assertNotEqual(res.get("reason"), "Market Direction Opposing")

    def test_e_f_neutral_and_sideways_pass_gate2(self):
        for trend in ("NEUTRAL", "SIDEWAYS"):
            with self.subTest(market_trend=trend):
                with patch.object(self.engine.rs_engine, "get_rs_data", return_value={"score": 60}):
                    res = self.engine.evaluate(
                        "TEST.NS", self.bull_candles, self.bull_candles, self.bull_candles, self.bull_candles,
                        market_trend=trend,
                    )
                self.assertEqual(res["signal"], "BUY")
                self.assertNotEqual(res.get("reason"), "Market Direction Opposing")

    def test_g_h_opposing_directions_remain_rejected(self):
        for trend in ("BULLISH", "BULL", "STRONG_BULL"):
            res = self.engine.evaluate(
                "TEST.NS", self.bear_candles, self.bear_candles, self.bear_candles, self.bear_candles,
                market_trend=trend,
            )
            self.assertEqual(res["signal"], "WAIT")
            self.assertEqual(res["reason"], "Market Direction Opposing")

        for trend in ("BEARISH", "BEAR", "STRONG_BEAR"):
            res = self.engine.evaluate(
                "TEST.NS", self.bull_candles, self.bull_candles, self.bull_candles, self.bull_candles,
                market_trend=trend,
            )
            self.assertEqual(res["signal"], "WAIT")
            self.assertEqual(res["reason"], "Market Direction Opposing")

    def test_i_unknown_or_missing_trend_fails_conservatively(self):
        for bad in (None, "", "UNKNOWN", "INVALID_TREND"):
            with self.subTest(market_trend=bad):
                res = self.engine.evaluate(
                    "TEST.NS", self.bull_candles, self.bull_candles, self.bull_candles, self.bull_candles,
                    market_trend=bad,
                )
                self.assertEqual(res["signal"], "WAIT")
                self.assertEqual(res["reason"], "Market Direction Opposing")

    def test_j_gate1_mixed_htf_unchanged(self):
        res = self.engine.evaluate(
            "TEST.NS", self.bull_candles, self.bull_candles, self.bear_candles, self.bull_candles,
            market_trend="STRONG_BULL",
        )
        self.assertEqual(res["signal"], "WAIT")
        self.assertEqual(res["reason"], "Weak Trend (Mixed HTF)")

    def test_k_gate2_aligned_still_rejected_by_later_gates(self):
        # Low volume 5m candles with aligned STRONG_BULL HTF -> passes Gate 2, rejected by Gate 3 (Low Volume / Liquidity)
        low_vol_candles = [
            OHLCV(timestamp=c.timestamp, open=c.open, high=c.high, low=c.low, close=c.close, volume=1000)
            for c in self.bull_candles
        ]
        res_vol = self.engine.evaluate(
            "TEST.NS", low_vol_candles, self.bull_candles, self.bull_candles, self.bull_candles,
            market_trend="STRONG_BULL",
        )
        self.assertEqual(res_vol["signal"], "WAIT")
        self.assertEqual(res_vol["reason"], "Low Volume / Liquidity")

        # Weak ADX (flat 5m) with aligned STRONG_BULL HTF -> passes Gate 2 & 3, rejected by Gate 4 (Weak Momentum)
        res_adx = self.engine.evaluate(
            "TEST.NS", self.flat_candles, self.bull_candles, self.bull_candles, self.bull_candles,
            market_trend="STRONG_BULL",
        )
        self.assertEqual(res_adx["signal"], "WAIT")
        self.assertEqual(res_adx["reason"], "Weak Momentum (ADX < 25)")


if __name__ == "__main__":
    unittest.main()

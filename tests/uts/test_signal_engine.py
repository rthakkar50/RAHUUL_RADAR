import unittest
from datetime import datetime

from strategy.uts.liquidity_engine import LiquiditySweepResult
from strategy.uts.signal_engine import SignalEngine, SignalEngineConfig
from strategy.uts.structure_engine import StructureResult
from strategy.uts.timeframe_manager import TimeframeAlignmentResult


STAMP = datetime(2026, 3, 2, 10, 15)


def alignment(direction="BULLISH", status="READY", required=("1h", "15m", "5m")):
    return TimeframeAlignmentResult(
        status=status,
        alignment=direction if status == "READY" else "INCOMPLETE",
        direction=direction if status == "READY" else "UNKNOWN",
        required_timeframes=required,
        evaluations=(),
        missing_timeframes=(),
        reasons=("fixture",),
    )


def liquidity(
    direction="BULLISH",
    sweep_type="SELL_SIDE",
    *,
    timestamp=STAMP,
    close=105.0,
):
    return LiquiditySweepResult(
        status="READY",
        direction=direction,
        sweep_type=sweep_type,
        reference_level=104.0,
        sweep_extreme=103.0,
        close=close,
        penetration=1.0,
        bars_used=25,
        last_bar_timestamp=timestamp,
        reasons=("fixture",),
    )


def structure(
    direction="UP",
    event="BOS_UP",
    bias="BULLISH",
    *,
    timestamp=STAMP,
    close=105.0,
):
    return StructureResult(
        status="READY",
        direction=direction,
        event=event,
        market_bias=bias,
        swing_high=104.0,
        swing_low=101.0,
        swing_high_index=20,
        swing_low_index=18,
        break_level=104.0,
        close=close,
        bars_used=25,
        last_bar_timestamp=timestamp,
        reasons=("fixture",),
    )


class TestUTSSignalEngine(unittest.TestCase):
    def setUp(self):
        self.engine = SignalEngine()

    def evaluate(self, **kwargs):
        values = {
            "symbol": "TEST",
            "entry_timeframe": "5m",
            "timeframe_alignment": alignment(),
            "liquidity": liquidity(),
            "structure": structure(),
        }
        values.update(kwargs)
        return self.engine.evaluate(**values)

    def test_aligned_bullish_confluence_returns_buy_candidate(self):
        result = self.evaluate()
        self.assertEqual(result.status, "CANDIDATE")
        self.assertEqual(result.decision, "BUY")
        self.assertEqual(result.direction, "BULLISH")
        self.assertEqual(result.entry_price, 105.0)
        self.assertTrue(result.signal_id.startswith("UTS-"))
        self.assertFalse(result.execution_eligible)
        self.assertFalse(result.risk_approved)

    def test_aligned_bearish_confluence_returns_sell_candidate(self):
        result = self.evaluate(
            timeframe_alignment=alignment("BEARISH"),
            liquidity=liquidity("BEARISH", "BUY_SIDE"),
            structure=structure("DOWN", "BOS_DOWN", "BEARISH"),
        )
        self.assertEqual(result.status, "CANDIDATE")
        self.assertEqual(result.decision, "SELL")
        self.assertEqual(result.direction, "BEARISH")
        self.assertFalse(result.execution_eligible)

    def test_neutral_or_mixed_alignment_returns_watch(self):
        for trend in ("NEUTRAL", "MIXED"):
            with self.subTest(trend=trend):
                result = self.evaluate(timeframe_alignment=alignment(trend))
                self.assertEqual(result.decision, "WATCH")
                self.assertEqual(result.status, "WATCH")

    def test_incomplete_timeframe_alignment_blocks_signal(self):
        result = self.evaluate(timeframe_alignment=alignment("UNKNOWN", "INCOMPLETE"))
        self.assertEqual(result.decision, "NO_TRADE")
        self.assertEqual(result.status, "INCOMPLETE")

    def test_opposite_liquidity_sweep_returns_watch(self):
        result = self.evaluate(liquidity=liquidity("BEARISH", "BUY_SIDE"))
        self.assertEqual(result.decision, "WATCH")
        self.assertIn("Liquidity sweep", " ".join(result.reasons))

    def test_missing_matching_bos_returns_watch(self):
        result = self.evaluate(structure=structure("NONE", "NONE"))
        self.assertEqual(result.decision, "WATCH")
        self.assertIn("BOS", " ".join(result.reasons))

    def test_ambiguous_structure_or_liquidity_blocks_trade(self):
        result = self.evaluate(liquidity=liquidity("AMBIGUOUS", "BOTH"))
        self.assertEqual(result.decision, "NO_TRADE")
        result = self.evaluate(structure=structure("AMBIGUOUS", "AMBIGUOUS_BREAK"))
        self.assertEqual(result.decision, "NO_TRADE")

    def test_timestamp_mismatch_blocks_signal(self):
        other_time = datetime(2026, 3, 2, 10, 20)
        result = self.evaluate(structure=structure(timestamp=other_time))
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertEqual(result.decision, "NO_TRADE")

    def test_missing_evidence_timestamp_blocks_signal(self):
        result = self.evaluate(liquidity=liquidity(timestamp=None))
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertEqual(result.decision, "NO_TRADE")

    def test_mismatched_close_prices_block_signal(self):
        result = self.evaluate(structure=structure(close=105.5))
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertEqual(result.decision, "NO_TRADE")

    def test_configured_price_tolerance_is_respected(self):
        engine = SignalEngine(SignalEngineConfig(price_tolerance=0.1))
        result = engine.evaluate(
            symbol="TEST",
            entry_timeframe="5m",
            timeframe_alignment=alignment(),
            liquidity=liquidity(close=105.0),
            structure=structure(close=105.05),
        )
        self.assertEqual(result.decision, "BUY")

    def test_entry_timeframe_must_be_in_required_set(self):
        result = self.evaluate(entry_timeframe="1m")
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertEqual(result.decision, "NO_TRADE")

    def test_structure_bias_must_match_timeframe_alignment(self):
        result = self.evaluate(structure=structure(bias="BEARISH"))
        self.assertEqual(result.status, "WATCH")
        self.assertEqual(result.decision, "WATCH")

    def test_signal_id_is_deterministic_and_symbol_specific(self):
        first = self.evaluate(symbol="TEST")
        second = self.evaluate(symbol="TEST")
        other = self.evaluate(symbol="OTHER")
        self.assertEqual(first.signal_id, second.signal_id)
        self.assertNotEqual(first.signal_id, other.signal_id)

    def test_signal_id_changes_for_new_candle(self):
        first = self.evaluate()
        later = datetime(2026, 3, 2, 10, 20)
        second = self.evaluate(
            liquidity=liquidity(timestamp=later),
            structure=structure(timestamp=later),
        )
        self.assertNotEqual(first.signal_id, second.signal_id)

    def test_entry_timeframe_and_symbol_are_required(self):
        with self.assertRaises(ValueError):
            self.evaluate(symbol="")
        with self.assertRaises(ValueError):
            self.evaluate(entry_timeframe="")

    def test_invalid_price_tolerance_is_rejected(self):
        for value in (-0.01, float("nan"), "0.1", True):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    SignalEngineConfig(price_tolerance=value)

    def test_non_positive_signal_close_is_rejected(self):
        result = self.evaluate(structure=structure(close=0.0))
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertEqual(result.decision, "NO_TRADE")


if __name__ == "__main__":
    unittest.main()

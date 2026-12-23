import unittest
from datetime import datetime
from types import SimpleNamespace

from strategy.uts.signal_engine import SignalResult
from strategy.uts.structure_engine import StructureResult
from strategy.uts.timeframe_manager import (
    TimeframeAlignmentResult,
    TimeframeEvaluation,
)
from strategy.uts.trade_plan_engine import TradePlanEngine
from strategy.uts.trend_engine import TrendResult


STAMP = datetime(2026, 3, 3, 10, 15)


def trend(atr_value=2.0, timestamp=STAMP, direction="BULLISH"):
    return TrendResult(
        status="READY",
        direction=direction,
        close=105.0,
        ema_fast=104.0,
        ema_mid=103.0,
        ema_slow=102.0,
        atr=atr_value,
        adx=25.0,
        bars_used=240,
        last_bar_timestamp=timestamp,
        reasons=("fixture",),
    )


def alignment(atr_value=2.0, timestamp=STAMP, direction="BULLISH"):
    evaluation = TimeframeEvaluation(timeframe="5m", trend=trend(atr_value, timestamp, direction))
    return TimeframeAlignmentResult(
        status="READY",
        alignment=direction,
        direction=direction,
        required_timeframes=("1h", "15m", "5m"),
        evaluations=(evaluation,),
        missing_timeframes=(),
        reasons=("fixture",),
    )


def signal(decision="BUY", status="CANDIDATE", timestamp=STAMP, entry=105.0):
    return SignalResult(
        status=status,
        decision=decision,
        direction="BULLISH" if decision == "BUY" else "BEARISH",
        symbol="TEST",
        entry_timeframe="5m",
        entry_price=entry,
        signal_timestamp=timestamp,
        signal_id="UTS-TEST-001" if status == "CANDIDATE" else None,
        execution_eligible=False,
        risk_approved=False,
        trend_alignment="BULLISH" if decision == "BUY" else "BEARISH",
        liquidity_sweep="SELL_SIDE" if decision == "BUY" else "BUY_SIDE",
        structure_event="BOS_UP" if decision == "BUY" else "BOS_DOWN",
        reasons=("fixture",),
    )


def structure(
    decision="BUY",
    *,
    timestamp=STAMP,
    swing_high=110.0,
    swing_low=100.0,
):
    return StructureResult(
        status="READY",
        direction="UP" if decision == "BUY" else "DOWN",
        event="BOS_UP" if decision == "BUY" else "BOS_DOWN",
        market_bias="BULLISH" if decision == "BUY" else "BEARISH",
        swing_high=swing_high,
        swing_low=swing_low,
        swing_high_index=20,
        swing_low_index=18,
        break_level=110.0 if decision == "BUY" else 100.0,
        close=105.0,
        bars_used=240,
        last_bar_timestamp=timestamp,
        reasons=("fixture",),
    )


class RejectingRiskReward:
    def generate_trade_plan(self, **kwargs):
        return SimpleNamespace(
            recommendation="REJECT",
            entry=kwargs["entry_price"],
            stop_loss=kwargs["entry_price"] - 1,
            target_1=kwargs["entry_price"] + 1,
            target_2=kwargs["entry_price"] + 2,
            risk=1.0,
            reward=1.0,
            rr_ratio=1.0,
            risk_score=0,
            reasons=["R/R rejected"],
        )


class TestUTSTradePlanEngine(unittest.TestCase):
    def setUp(self):
        self.engine = TradePlanEngine()

    def test_valid_buy_trade_plan(self):
        result = self.engine.evaluate(
            signal=signal(),
            timeframe_alignment=alignment(),
            structure=structure(),
        )
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.decision, "BUY")
        self.assertEqual(result.entry, 105.0)
        self.assertEqual(result.stop_loss, 100.0)
        self.assertEqual(result.target_1, 115.0)
        self.assertEqual(result.target_2, 120.0)
        self.assertEqual(result.rr_ratio, 2.0)
        self.assertTrue(0 <= result.risk_score <= 100)
        self.assertFalse(result.execution_eligible)
        self.assertFalse(result.risk_approved)

    def test_valid_sell_trade_plan(self):
        result = self.engine.evaluate(
            signal=signal("SELL"),
            timeframe_alignment=alignment(direction="BEARISH"),
            structure=structure("SELL"),
        )
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.decision, "SELL")
        self.assertEqual(result.entry, 105.0)
        self.assertEqual(result.stop_loss, 110.0)
        self.assertEqual(result.target_1, 95.0)
        self.assertEqual(result.target_2, 90.0)
        self.assertEqual(result.rr_ratio, 2.0)

    def test_non_candidate_signal_cannot_get_trade_plan(self):
        result = self.engine.evaluate(
            signal=signal(status="WATCH"),
            timeframe_alignment=alignment(),
            structure=structure(),
        )
        self.assertEqual(result.status, "NO_TRADE")
        self.assertEqual(result.decision, "NO_TRADE")
        self.assertIsNone(result.stop_loss)

    def test_timeframe_direction_mismatch_blocks_plan(self):
        result = self.engine.evaluate(
            signal=signal("SELL"),
            timeframe_alignment=alignment(direction="BULLISH"),
            structure=structure("SELL"),
        )
        self.assertEqual(result.status, "NO_TRADE")
        self.assertEqual(result.decision, "NO_TRADE")

    def test_entry_trend_direction_mismatch_blocks_plan(self):
        wrong_trend = TimeframeEvaluation(
            timeframe="5m",
            trend=trend(direction="BEARISH"),
        )
        wrong_alignment = TimeframeAlignmentResult(
            status="READY",
            alignment="BULLISH",
            direction="BULLISH",
            required_timeframes=("1h", "15m", "5m"),
            evaluations=(wrong_trend,),
            missing_timeframes=(),
            reasons=("fixture",),
        )
        result = self.engine.evaluate(
            signal=signal("BUY"),
            timeframe_alignment=wrong_alignment,
            structure=structure(),
        )
        self.assertEqual(result.status, "INCOMPLETE")

    def test_incomplete_timeframe_data_blocks_plan(self):
        incomplete = SimpleNamespace(status="INCOMPLETE", evaluations=())
        result = self.engine.evaluate(
            signal=signal(),
            timeframe_alignment=incomplete,
            structure=structure(),
        )
        self.assertEqual(result.status, "INCOMPLETE")

    def test_missing_entry_timeframe_atr_blocks_plan(self):
        result = self.engine.evaluate(
            signal=signal(),
            timeframe_alignment=SimpleNamespace(
                status="READY",
                alignment="BULLISH",
                required_timeframes=("1h", "15m", "5m"),
                evaluations=(),
            ),
            structure=structure(),
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("ATR", result.reasons[0])

    def test_non_positive_atr_blocks_plan(self):
        result = self.engine.evaluate(
            signal=signal(),
            timeframe_alignment=alignment(atr_value=0.0),
            structure=structure(),
        )
        self.assertEqual(result.status, "INCOMPLETE")

    def test_wrong_atr_candle_timestamp_blocks_plan(self):
        later = datetime(2026, 3, 3, 10, 20)
        result = self.engine.evaluate(
            signal=signal(),
            timeframe_alignment=alignment(timestamp=later),
            structure=structure(),
        )
        self.assertEqual(result.status, "INCOMPLETE")

    def test_wrong_structure_timestamp_blocks_plan(self):
        later = datetime(2026, 3, 3, 10, 20)
        result = self.engine.evaluate(
            signal=signal(),
            timeframe_alignment=alignment(),
            structure=structure(timestamp=later),
        )
        self.assertEqual(result.status, "INCOMPLETE")

    def test_buy_requires_swing_low_below_entry(self):
        result = self.engine.evaluate(
            signal=signal(),
            timeframe_alignment=alignment(),
            structure=structure(swing_low=106.0),
        )
        self.assertEqual(result.status, "INCOMPLETE")

    def test_sell_requires_swing_high_above_entry(self):
        result = self.engine.evaluate(
            signal=signal("SELL"),
            timeframe_alignment=alignment(direction="BEARISH"),
            structure=structure("SELL", swing_high=104.0),
        )
        self.assertEqual(result.status, "INCOMPLETE")

    def test_existing_risk_reward_rejection_is_respected(self):
        engine = TradePlanEngine(risk_reward_engine=RejectingRiskReward())
        result = engine.evaluate(
            signal=signal(),
            timeframe_alignment=alignment(),
            structure=structure(),
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertEqual(result.decision, "NO_TRADE")
        self.assertIn("R/R rejected", result.reasons)

    def test_malformed_upstream_approval_flags_fail_closed(self):
        approved = SignalResult(
            status="CANDIDATE",
            decision="BUY",
            direction="BULLISH",
            symbol="TEST",
            entry_timeframe="5m",
            entry_price=105.0,
            signal_timestamp=STAMP,
            signal_id="UTS-APPROVED",
            execution_eligible=True,
            risk_approved=True,
            trend_alignment="BULLISH",
            liquidity_sweep="SELL_SIDE",
            structure_event="BOS_UP",
            reasons=(),
        )
        result = self.engine.evaluate(
            signal=approved,
            timeframe_alignment=alignment(),
            structure=structure(),
        )
        self.assertEqual(result.status, "NO_TRADE")
        self.assertFalse(result.execution_eligible)
        self.assertFalse(result.risk_approved)


if __name__ == "__main__":
    unittest.main()

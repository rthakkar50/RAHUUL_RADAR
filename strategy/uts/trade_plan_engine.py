"""
UTS Trade Plan Engine — ATR/structure SL and R-multiple targets.

This wraps the existing RiskRewardEngine without changing it. It consumes a
BUY/SELL research candidate plus the entry-timeframe ATR and confirmed swing
levels. It does not size positions, approve account risk, or execute orders.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any, Optional

from core.risk_reward_engine import RiskRewardEngine
from strategy.uts.signal_engine import SignalResult
from strategy.uts.structure_engine import StructureResult
from strategy.uts.timeframe_manager import TimeframeAlignmentResult


@dataclass(frozen=True)
class TradePlanResult:
    status: str
    decision: str
    symbol: str
    entry_timeframe: str
    signal_id: Optional[str]
    entry: Optional[float]
    stop_loss: Optional[float]
    target_1: Optional[float]
    target_2: Optional[float]
    risk_per_unit: Optional[float]
    reward_per_unit: Optional[float]
    rr_ratio: Optional[float]
    risk_score: Optional[int]
    execution_eligible: bool
    risk_approved: bool
    reasons: tuple[str, ...]


class TradePlanEngine:
    """Produce a risk/reward-validated plan for a UTS research candidate."""

    def __init__(self, risk_reward_engine: Optional[Any] = None) -> None:
        self.risk_reward_engine = risk_reward_engine or RiskRewardEngine()

    @staticmethod
    def _blocked(
        signal: SignalResult,
        status: str,
        reason: str,
    ) -> TradePlanResult:
        return TradePlanResult(
            status=status,
            decision="NO_TRADE",
            symbol=signal.symbol,
            entry_timeframe=signal.entry_timeframe,
            signal_id=signal.signal_id,
            entry=None,
            stop_loss=None,
            target_1=None,
            target_2=None,
            risk_per_unit=None,
            reward_per_unit=None,
            rr_ratio=None,
            risk_score=None,
            execution_eligible=False,
            risk_approved=False,
            reasons=(reason,),
        )

    def evaluate(
        self,
        *,
        signal: SignalResult,
        timeframe_alignment: TimeframeAlignmentResult,
        structure: StructureResult,
    ) -> TradePlanResult:
        if signal.status != "CANDIDATE" or signal.decision not in {"BUY", "SELL"}:
            return self._blocked(
                signal, "NO_TRADE",
                "Trade plan requires a validated BUY or SELL research candidate.",
            )
        if signal.execution_eligible or signal.risk_approved:
            # UTS must not elevate an upstream candidate into live execution.
            return self._blocked(
                signal, "NO_TRADE",
                "Unexpected execution/risk approval flags on research candidate; fail-closed.",
            )
        expected_direction = "BULLISH" if signal.decision == "BUY" else "BEARISH"
        expected_structure_direction = "UP" if signal.decision == "BUY" else "DOWN"
        expected_structure_event = "BOS_UP" if signal.decision == "BUY" else "BOS_DOWN"
        if signal.direction != expected_direction:
            return self._blocked(
                signal, "NO_TRADE",
                "Signal decision and direction are inconsistent.",
            )
        if timeframe_alignment.status != "READY":
            return self._blocked(
                signal, "INCOMPLETE",
                "Multi-timeframe evidence is incomplete.",
            )
        if timeframe_alignment.alignment != expected_direction:
            return self._blocked(
                signal, "NO_TRADE",
                "Multi-timeframe alignment does not match the candidate direction.",
            )
        if structure.status != "READY":
            return self._blocked(
                signal, "INCOMPLETE",
                "Structure evidence is incomplete.",
            )
        if (
            structure.market_bias != expected_direction
            or structure.direction != expected_structure_direction
            or structure.event != expected_structure_event
        ):
            return self._blocked(
                signal, "NO_TRADE",
                "Structure bias, direction, and BOS event do not match the candidate.",
            )
        if structure.last_bar_timestamp is None or signal.signal_timestamp is None:
            return self._blocked(
                signal, "INCOMPLETE",
                "Signal or structure timestamp is missing.",
            )
        if structure.last_bar_timestamp != signal.signal_timestamp:
            return self._blocked(
                signal, "INCOMPLETE",
                "Structure evidence does not belong to the signal candle.",
            )

        entry_timeframe = signal.entry_timeframe.strip().lower()
        evaluations = [
            item for item in timeframe_alignment.evaluations
            if str(item.timeframe).strip().lower() == entry_timeframe
        ]
        if entry_timeframe not in tuple(str(value).strip().lower() for value in timeframe_alignment.required_timeframes):
            return self._blocked(
                signal, "INCOMPLETE",
                "Entry timeframe is not part of the required multi-timeframe validation.",
            )
        if len(evaluations) != 1:
            return self._blocked(
                signal, "INCOMPLETE",
                "Exactly one entry-timeframe trend evaluation is required for ATR sourcing.",
            )

        trend = evaluations[0].trend
        if (
            trend.status != "READY"
            or trend.direction != expected_direction
            or trend.last_bar_timestamp != signal.signal_timestamp
        ):
            return self._blocked(
                signal, "INCOMPLETE",
                "Entry-timeframe ATR evidence is not ready for the signal candle.",
            )

        atr_value = trend.atr
        entry = signal.entry_price
        if (
            atr_value is None
            or not isfinite(float(atr_value))
            or float(atr_value) <= 0
        ):
            return self._blocked(
                signal, "INCOMPLETE",
                "A finite positive entry-timeframe ATR is required.",
            )
        if entry is None or not isfinite(float(entry)) or float(entry) <= 0:
            return self._blocked(
                signal, "INCOMPLETE",
                "A finite positive signal entry price is required.",
            )

        swing_high = structure.swing_high
        swing_low = structure.swing_low
        if signal.decision == "BUY":
            if swing_low is None or not isfinite(float(swing_low)) or not 0 < float(swing_low) < float(entry):
                return self._blocked(
                    signal, "INCOMPLETE",
                    "BUY plan requires a confirmed positive swing low below entry.",
                )
        else:
            if swing_high is None or not isfinite(float(swing_high)) or not float(swing_high) > float(entry):
                return self._blocked(
                    signal, "INCOMPLETE",
                    "SELL plan requires a confirmed swing high above entry.",
                )

        structure_details = {
            "swing_high": float(swing_high) if swing_high is not None else 0.0,
            "swing_low": float(swing_low) if swing_low is not None else 0.0,
        }
        try:
            rr_result = self.risk_reward_engine.generate_trade_plan(
                entry_price=float(entry),
                direction=signal.decision,
                atr=float(atr_value),
                structure_details=structure_details,
            )
        except Exception as exc:
            return self._blocked(
                signal, "REJECTED",
                f"RiskRewardEngine could not produce a valid plan: {type(exc).__name__}.",
            )

        if getattr(rr_result, "recommendation", "REJECT") != "ACCEPT":
            reasons = tuple(getattr(rr_result, "reasons", ()) or ())
            return TradePlanResult(
                status="REJECTED",
                decision="NO_TRADE",
                symbol=signal.symbol,
                entry_timeframe=signal.entry_timeframe,
                signal_id=signal.signal_id,
                entry=float(entry),
                stop_loss=getattr(rr_result, "stop_loss", None) or None,
                target_1=getattr(rr_result, "target_1", None) or None,
                target_2=getattr(rr_result, "target_2", None) or None,
                risk_per_unit=getattr(rr_result, "risk", None) or None,
                reward_per_unit=getattr(rr_result, "reward", None) or None,
                rr_ratio=getattr(rr_result, "rr_ratio", None) or None,
                risk_score=getattr(rr_result, "risk_score", None),
                execution_eligible=False,
                risk_approved=False,
                reasons=reasons or ("RiskRewardEngine rejected the trade plan.",),
            )

        values = (
            rr_result.entry,
            rr_result.stop_loss,
            rr_result.target_1,
            rr_result.target_2,
            rr_result.risk,
            rr_result.reward,
            rr_result.rr_ratio,
        )
        try:
            numeric = tuple(float(value) for value in values)
            risk_score = int(rr_result.risk_score)
        except (TypeError, ValueError, OverflowError):
            return self._blocked(
                signal, "REJECTED",
                "RiskRewardEngine returned incomplete or non-numeric plan values.",
            )
        if any(not isfinite(value) for value in numeric):
            return self._blocked(
                signal, "REJECTED",
                "RiskRewardEngine returned non-finite plan values.",
            )

        plan_entry, stop_loss, target_1, target_2, risk, reward, rr_ratio = numeric
        if signal.decision == "BUY":
            geometry_valid = stop_loss < plan_entry < target_1 <= target_2
        else:
            geometry_valid = target_2 <= target_1 < plan_entry < stop_loss
        if (
            not geometry_valid
            or plan_entry <= 0
            or risk <= 0
            or reward <= 0
            or rr_ratio < 1.5
            or not 0 <= risk_score <= 100
        ):
            return self._blocked(
                signal, "REJECTED",
                "RiskRewardEngine returned invalid price geometry or risk/reward metrics.",
            )

        if abs(plan_entry - float(entry)) > 1e-8:
            return self._blocked(
                signal, "REJECTED",
                "RiskRewardEngine entry differs from the source signal entry.",
            )

        reasons = tuple(getattr(rr_result, "reasons", ()) or ())
        return TradePlanResult(
            status="READY",
            decision=signal.decision,
            symbol=signal.symbol,
            entry_timeframe=signal.entry_timeframe,
            signal_id=signal.signal_id,
            entry=plan_entry,
            stop_loss=stop_loss,
            target_1=target_1,
            target_2=target_2,
            risk_per_unit=risk,
            reward_per_unit=reward,
            rr_ratio=rr_ratio,
            risk_score=risk_score,
            execution_eligible=False,
            risk_approved=False,
            reasons=reasons + (
                "Trade plan only; position sizing, account risk approval, and execution are not enabled.",
            ),
        )

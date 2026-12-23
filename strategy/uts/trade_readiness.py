"""
UTS Trade Readiness — compose strategy, position sizing, and final risk approval.

This is the last non-executing readiness layer. It never dispatches or reserves
orders. A successful result means the existing LiveRiskEngine approved a
quantity; a separate, explicit execution workflow is still required.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Tuple

from core.live_risk_engine import VerifiedEquitySnapshot
from strategy.uts.position_sizing_engine import PositionSizingResult
from strategy.uts.risk_gate import UTSRiskGateResult
from strategy.uts.strategy_controller import StrategyEvaluationResult
from strategy.uts.trade_plan_engine import TradePlanResult


@dataclass(frozen=True)
class TradeReadinessResult:
    status: str
    decision: str
    symbol: str
    entry_timeframe: str
    signal_id: Optional[str]
    strategy_result: Optional[StrategyEvaluationResult]
    trade_plan: Optional[TradePlanResult]
    position_sizing: Optional[PositionSizingResult]
    risk_gate: Optional[UTSRiskGateResult]
    risk_approved: bool
    execution_eligible: bool
    reasons: Tuple[str, ...]


class TradeReadinessEngine:
    """Run the complete UTS readiness sequence without executing a trade."""

    def __init__(
        self,
        *,
        strategy_controller: Any,
        position_sizing_engine: Any,
        risk_gate: Any,
    ) -> None:
        if strategy_controller is None or not callable(getattr(strategy_controller, "evaluate", None)):
            raise ValueError("A StrategyController-compatible evaluator is required.")
        if position_sizing_engine is None or not callable(getattr(position_sizing_engine, "calculate", None)):
            raise ValueError("A PositionSizingEngine-compatible calculator is required.")
        if risk_gate is None or not callable(getattr(risk_gate, "evaluate", None)):
            raise ValueError("A UTSRiskGate-compatible validator is required.")
        self.strategy_controller = strategy_controller
        self.position_sizing_engine = position_sizing_engine
        self.risk_gate = risk_gate

    @staticmethod
    def _blocked(
        *,
        status: str,
        symbol: str,
        entry_timeframe: str,
        reason: str,
        strategy_result: Optional[Any] = None,
        trade_plan: Optional[Any] = None,
        position_sizing: Optional[Any] = None,
        risk_gate: Optional[Any] = None,
    ) -> TradeReadinessResult:
        signal = getattr(strategy_result, "signal", None)
        return TradeReadinessResult(
            status=status,
            decision="NO_TRADE",
            symbol=symbol,
            entry_timeframe=entry_timeframe,
            signal_id=getattr(signal, "signal_id", None),
            strategy_result=strategy_result,
            trade_plan=trade_plan,
            position_sizing=position_sizing,
            risk_gate=risk_gate,
            risk_approved=False,
            execution_eligible=False,
            reasons=(reason,),
        )

    def evaluate(
        self,
        *,
        symbol: str,
        timeframe_candles: Any,
        required_timeframes: Any,
        entry_timeframe: str,
        equity_snapshot: VerifiedEquitySnapshot,
        expected_account_id: str,
        point_value_per_quantity_unit: float,
        quantity_step: int,
        product: str,
        sector: str = "GENERAL",
        order_type: str = "MARKET",
        max_quantity: Optional[int] = None,
    ) -> TradeReadinessResult:
        normalized_symbol = str(symbol or "").strip().upper()
        normalized_entry_timeframe = str(entry_timeframe or "").strip().lower()
        if not normalized_symbol:
            raise ValueError("symbol must be a non-empty string.")
        if not normalized_entry_timeframe:
            raise ValueError("entry_timeframe must be a non-empty string.")
        if not expected_account_id or not str(expected_account_id).strip():
            return self._blocked(
                status="REJECTED",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason="Canonical account identity is required before UTS readiness evaluation.",
            )

        try:
            strategy_result = self.strategy_controller.evaluate(
                symbol=normalized_symbol,
                timeframe_candles=timeframe_candles,
                required_timeframes=required_timeframes,
                entry_timeframe=normalized_entry_timeframe,
            )
        except Exception as exc:
            return self._blocked(
                status="REJECTED",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason=f"Strategy evaluation failed closed: {type(exc).__name__}.",
            )

        trade_plan = getattr(strategy_result, "trade_plan", None)
        strategy_decision = str(getattr(strategy_result, "decision", "NO_TRADE")).upper()
        if (
            getattr(strategy_result, "status", None) != "READY"
            or strategy_decision not in {"BUY", "SELL"}
            or getattr(trade_plan, "status", None) != "READY"
            or getattr(trade_plan, "decision", None) != strategy_decision
        ):
            current_status = str(getattr(strategy_result, "status", "INCOMPLETE")).upper()
            result_status = current_status if current_status in {"INCOMPLETE", "REJECTED"} else "NO_TRADE"
            return self._blocked(
                status=result_status,
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason="Strategy did not produce a READY directional trade plan; sizing and final risk validation were skipped.",
                strategy_result=strategy_result,
                trade_plan=trade_plan,
            )

        try:
            sizing = self.position_sizing_engine.calculate(
                plan=trade_plan,
                equity_snapshot=equity_snapshot,
                expected_account_id=expected_account_id,
                point_value_per_quantity_unit=point_value_per_quantity_unit,
                quantity_step=quantity_step,
                max_quantity=max_quantity,
            )
        except Exception as exc:
            return self._blocked(
                status="REJECTED",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason=f"Position sizing failed closed: {type(exc).__name__}.",
                strategy_result=strategy_result,
                trade_plan=trade_plan,
            )

        if getattr(sizing, "status", None) != "READY" or getattr(sizing, "decision", None) != strategy_decision:
            sizing_status = str(getattr(sizing, "status", "REJECTED")).upper()
            result_status = sizing_status if sizing_status in {"INCOMPLETE", "REJECTED"} else "NO_TRADE"
            return self._blocked(
                status=result_status,
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason="UTS position sizing did not return READY; final risk validation was skipped.",
                strategy_result=strategy_result,
                trade_plan=trade_plan,
                position_sizing=sizing,
            )

        try:
            gate = self.risk_gate.evaluate(
                plan=trade_plan,
                sizing=sizing,
                expected_account_id=expected_account_id,
                product=product,
                sector=sector,
                order_type=order_type,
            )
        except Exception as exc:
            return self._blocked(
                status="REJECTED",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason=f"Final LiveRiskEngine gate failed closed: {type(exc).__name__}.",
                strategy_result=strategy_result,
                trade_plan=trade_plan,
                position_sizing=sizing,
            )

        if (
            getattr(gate, "status", None) != "APPROVED"
            or getattr(gate, "decision", None) != strategy_decision
            or not bool(getattr(gate, "risk_approved", False))
            or bool(getattr(gate, "execution_eligible", False))
        ):
            return self._blocked(
                status="REJECTED",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason="Existing LiveRiskEngine did not return a valid non-executing approval.",
                strategy_result=strategy_result,
                trade_plan=trade_plan,
                position_sizing=sizing,
                risk_gate=gate,
            )

        signal = getattr(strategy_result, "signal", None)
        reasons = (
            tuple(getattr(strategy_result, "reasons", ()) or ())
            + tuple(getattr(sizing, "reasons", ()) or ())
            + tuple(getattr(gate, "reasons", ()) or ())
        )
        return TradeReadinessResult(
            status="APPROVED",
            decision=strategy_decision,
            symbol=normalized_symbol,
            entry_timeframe=normalized_entry_timeframe,
            signal_id=getattr(signal, "signal_id", None) or getattr(trade_plan, "signal_id", None),
            strategy_result=strategy_result,
            trade_plan=trade_plan,
            position_sizing=sizing,
            risk_gate=gate,
            risk_approved=True,
            execution_eligible=False,
            reasons=reasons + (
                "UTS readiness and existing LiveRiskEngine approval completed; no order was dispatched or reserved.",
            ),
        )

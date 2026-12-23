"""
UTS Risk Gate — delegate final pre-trade checks to the existing LiveRiskEngine.

Only fixed UTS-sized quantities are submitted to validate_order(). This adapter
does not reserve orders, dispatch orders, or bypass account, margin, exposure,
drawdown, or kill-switch controls. Any quantity reduction must retain the
instrument step and remain within the original UTS 0.50% risk budget.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any, Optional, Tuple

from core.live_risk_engine import OrderRiskRequest, SizingMethod
from strategy.uts.position_sizing_engine import PositionSizingResult
from strategy.uts.trade_plan_engine import TradePlanResult


@dataclass(frozen=True)
class UTSRiskGateResult:
    status: str
    decision: str
    symbol: str
    account_id: Optional[str]
    product: str
    requested_quantity: int
    approved_quantity: int
    quantity_step: int
    estimated_risk: Optional[float]
    risk_budget: Optional[float]
    risk_approved: bool
    execution_eligible: bool
    risk_check_decision: Optional[str]
    reasons: Tuple[str, ...]
    warnings: Tuple[str, ...]


class UTSRiskGate:
    """Require existing LiveRiskEngine approval without enabling order execution."""

    def __init__(self, live_risk_engine: Any) -> None:
        if live_risk_engine is None or not callable(getattr(live_risk_engine, "validate_order", None)):
            raise ValueError("An initialized LiveRiskEngine-compatible validator is required.")
        self.live_risk_engine = live_risk_engine

    @staticmethod
    def _blocked(
        plan: TradePlanResult,
        sizing: PositionSizingResult,
        status: str,
        reason: str,
        *,
        product: str = "",
        risk_check_decision: Optional[str] = None,
        warnings: Tuple[str, ...] = (),
    ) -> UTSRiskGateResult:
        return UTSRiskGateResult(
            status=status,
            decision="NO_TRADE",
            symbol=plan.symbol,
            account_id=sizing.account_id,
            product=product,
            requested_quantity=sizing.quantity,
            approved_quantity=0,
            quantity_step=sizing.quantity_step,
            estimated_risk=None,
            risk_budget=sizing.risk_budget,
            risk_approved=False,
            execution_eligible=False,
            risk_check_decision=risk_check_decision,
            reasons=(reason,),
            warnings=warnings,
        )

    def evaluate(
        self,
        *,
        plan: TradePlanResult,
        sizing: PositionSizingResult,
        expected_account_id: str,
        product: str,
        sector: str = "GENERAL",
        order_type: str = "MARKET",
    ) -> UTSRiskGateResult:
        normalized_product = str(product or "").strip().upper()
        normalized_sector = str(sector or "").strip().upper()
        normalized_order_type = str(order_type or "").strip().upper()

        if plan.status != "READY" or plan.decision not in {"BUY", "SELL"}:
            return self._blocked(
                plan, sizing, "NO_TRADE",
                "Final risk gate requires a READY BUY or SELL trade plan.",
                product=normalized_product,
            )
        if sizing.status != "READY" or sizing.decision != plan.decision:
            return self._blocked(
                plan, sizing, "NO_TRADE",
                "Position sizing is not READY or its direction differs from the trade plan.",
                product=normalized_product,
            )
        if plan.execution_eligible or plan.risk_approved or sizing.execution_eligible or sizing.risk_approved:
            return self._blocked(
                plan, sizing, "REJECTED",
                "Unexpected upstream approval/execution flags; fail-closed.",
                product=normalized_product,
            )
        if plan.symbol != sizing.symbol or plan.signal_id != sizing.signal_id:
            return self._blocked(
                plan, sizing, "REJECTED",
                "Trade plan and position size identity do not match.",
                product=normalized_product,
            )
        if not expected_account_id or sizing.account_id != expected_account_id:
            return self._blocked(
                plan, sizing, "REJECTED",
                "Position sizing account identity does not match the expected canonical account.",
                product=normalized_product,
            )
        if normalized_product not in {"I", "C"}:
            return self._blocked(
                plan, sizing, "REJECTED",
                "Existing LiveRiskEngine product mapping supports only I (intraday) or C (delivery) in this UTS gate.",
                product=normalized_product,
            )
        if not normalized_sector or not normalized_order_type:
            return self._blocked(
                plan, sizing, "REJECTED",
                "sector and order_type must be explicitly supplied.",
                product=normalized_product,
            )
        if (
            isinstance(sizing.quantity, bool)
            or not isinstance(sizing.quantity, int)
            or sizing.quantity <= 0
            or isinstance(sizing.quantity_step, bool)
            or not isinstance(sizing.quantity_step, int)
            or sizing.quantity_step <= 0
            or sizing.quantity % sizing.quantity_step != 0
        ):
            return self._blocked(
                plan, sizing, "REJECTED",
                "UTS quantity must be a positive integer aligned to its instrument quantity step.",
                product=normalized_product,
            )

        try:
            entry = float(plan.entry)
            stop_loss = float(plan.stop_loss)
            risk_per_unit = float(sizing.risk_per_quantity_unit)
            risk_budget = float(sizing.risk_budget)
        except (TypeError, ValueError, OverflowError):
            return self._blocked(
                plan, sizing, "REJECTED",
                "Trade plan or UTS sizing contains invalid numeric values.",
                product=normalized_product,
            )
        try:
            sizing_entry = float(sizing.entry)
            sizing_stop_loss = float(sizing.stop_loss)
            equity_value = float(sizing.equity_value)
            risk_pct = float(sizing.risk_pct)
            sizing_estimated_risk = float(sizing.estimated_risk)
        except (TypeError, ValueError, OverflowError):
            return self._blocked(
                plan, sizing, "REJECTED",
                "Position sizing metadata contains invalid numeric values.",
                product=normalized_product,
            )

        if (
            not all(isfinite(value) for value in (
                entry, stop_loss, risk_per_unit, risk_budget,
                sizing_entry, sizing_stop_loss, equity_value, risk_pct,
                sizing_estimated_risk,
            ))
            or entry <= 0
            or stop_loss <= 0
            or risk_per_unit <= 0
            or risk_budget <= 0
            or equity_value <= 0
            or risk_pct <= 0
            or risk_pct > 0.50
            or sizing_entry <= 0
            or sizing_stop_loss <= 0
            or sizing_estimated_risk <= 0
        ):
            return self._blocked(
                plan, sizing, "REJECTED",
                "Entry, stop, risk per unit, and risk budget must be finite positive values.",
                product=normalized_product,
            )

        if abs(sizing_entry - entry) > 1e-8 or abs(sizing_stop_loss - stop_loss) > 1e-8:
            return self._blocked(
                plan, sizing, "REJECTED",
                "Position sizing Entry/Stop Loss do not match the approved trade plan.",
                product=normalized_product,
            )
        if plan.decision == "BUY" and stop_loss >= entry:
            return self._blocked(
                plan, sizing, "REJECTED",
                "BUY risk gate requires Stop Loss below Entry.",
                product=normalized_product,
            )
        if plan.decision == "SELL" and stop_loss <= entry:
            return self._blocked(
                plan, sizing, "REJECTED",
                "SELL risk gate requires Stop Loss above Entry.",
                product=normalized_product,
            )

        expected_risk_budget = equity_value * risk_pct / 100.0
        if abs(expected_risk_budget - risk_budget) > max(0.01, expected_risk_budget * 1e-8):
            return self._blocked(
                plan, sizing, "REJECTED",
                "Position sizing risk budget does not match verified equity and risk percentage.",
                product=normalized_product,
            )

        requested_risk = risk_per_unit * sizing.quantity
        if abs(requested_risk - sizing_estimated_risk) > max(0.01, requested_risk * 1e-8):
            return self._blocked(
                plan, sizing, "REJECTED",
                "Position sizing estimated risk does not match risk per unit and quantity.",
                product=normalized_product,
            )
        if requested_risk > risk_budget + 1e-8:
            return self._blocked(
                plan, sizing, "REJECTED",
                "Requested UTS quantity already exceeds the 0.50% risk budget.",
                product=normalized_product,
            )

        try:
            request = OrderRiskRequest(
                symbol=plan.symbol,
                action=plan.decision,
                quantity=sizing.quantity,
                price=entry,
                stop_loss=stop_loss,
                atr=0.0,
                sector=normalized_sector,
                product=normalized_product,
                order_type=normalized_order_type,
                sizing_method=SizingMethod.FIXED_QUANTITY,
                account_id=sizing.account_id,
            )
            risk_result = self.live_risk_engine.validate_order(request)
        except Exception as exc:
            return self._blocked(
                plan, sizing, "REJECTED",
                f"LiveRiskEngine validation failed closed: {type(exc).__name__}.",
                product=normalized_product,
            )

        raw_decision = getattr(risk_result, "decision", "UNKNOWN")
        risk_check_decision = str(getattr(raw_decision, "value", raw_decision))
        reasons = tuple(getattr(risk_result, "reasons", ()) or ())
        warnings = tuple(getattr(risk_result, "warnings", ()) or ())
        if not bool(getattr(risk_result, "is_approved", False)):
            return self._blocked(
                plan, sizing, "REJECTED",
                "Existing LiveRiskEngine did not approve the UTS quantity.",
                product=normalized_product,
                risk_check_decision=risk_check_decision,
                warnings=warnings,
            )

        approved_quantity = getattr(risk_result, "approved_quantity", 0)
        if (
            isinstance(approved_quantity, bool)
            or not isinstance(approved_quantity, int)
            or approved_quantity <= 0
            or approved_quantity > sizing.quantity
        ):
            return self._blocked(
                plan, sizing, "REJECTED",
                "LiveRiskEngine returned an invalid approved quantity.",
                product=normalized_product,
                risk_check_decision=risk_check_decision,
                warnings=warnings,
            )
        if approved_quantity % sizing.quantity_step != 0:
            return self._blocked(
                plan, sizing, "REJECTED",
                "LiveRiskEngine quantity reduction is not aligned to the instrument quantity step.",
                product=normalized_product,
                risk_check_decision=risk_check_decision,
                warnings=warnings,
            )

        final_estimated_risk = risk_per_unit * approved_quantity
        if final_estimated_risk > risk_budget + 1e-8:
            return self._blocked(
                plan, sizing, "REJECTED",
                "LiveRiskEngine-approved quantity exceeds the original UTS risk budget.",
                product=normalized_product,
                risk_check_decision=risk_check_decision,
                warnings=warnings,
            )

        return UTSRiskGateResult(
            status="APPROVED",
            decision=plan.decision,
            symbol=plan.symbol,
            account_id=sizing.account_id,
            product=normalized_product,
            requested_quantity=sizing.quantity,
            approved_quantity=approved_quantity,
            quantity_step=sizing.quantity_step,
            estimated_risk=final_estimated_risk,
            risk_budget=risk_budget,
            risk_approved=True,
            execution_eligible=False,
            risk_check_decision=risk_check_decision,
            reasons=reasons + (
                "LiveRiskEngine approved the quantity; this is not an order dispatch authorization.",
            ),
            warnings=warnings,
        )

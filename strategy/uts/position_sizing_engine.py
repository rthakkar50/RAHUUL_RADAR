"""
UTS Position Sizing Engine — verified-equity, 0.50% per-trade risk ceiling.

Quantity units are supplied by the caller through point_value_per_quantity_unit
and quantity_step. The engine never guesses stock lots, futures multipliers,
option lot sizes, forex conversions, or metal contract specifications.

This is a sizing calculation only. It does not approve account risk, check
broker margin, place orders, or override LiveRiskEngine.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from math import isfinite
from typing import Optional

from core.live_risk_engine import (
    VerifiedEquitySnapshot,
    validate_verified_equity_snapshot,
)
from strategy.uts.trade_plan_engine import TradePlanResult


MAX_UTS_RISK_PCT = Decimal("0.50")


@dataclass(frozen=True)
class PositionSizingConfig:
    risk_pct: Decimal = MAX_UTS_RISK_PCT

    def __post_init__(self) -> None:
        try:
            value = Decimal(str(self.risk_pct))
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError("risk_pct must be a finite positive decimal.") from None
        if not value.is_finite() or value <= 0 or value > MAX_UTS_RISK_PCT:
            raise ValueError("UTS risk_pct must be greater than 0 and no more than 0.50%.")
        object.__setattr__(self, "risk_pct", value)


@dataclass(frozen=True)
class PositionSizingResult:
    status: str
    decision: str
    symbol: str
    entry_timeframe: str
    signal_id: Optional[str]
    account_id: Optional[str]
    quantity: int
    quantity_step: int
    equity_value: Optional[float]
    risk_pct: float
    risk_budget: Optional[float]
    risk_per_quantity_unit: Optional[float]
    estimated_risk: Optional[float]
    unused_risk_budget: Optional[float]
    entry: Optional[float]
    stop_loss: Optional[float]
    execution_eligible: bool
    risk_approved: bool
    reasons: tuple[str, ...]


class PositionSizingEngine:
    """Calculate an integer quantity while keeping estimated loss under 0.50%."""

    def __init__(self, config: Optional[PositionSizingConfig] = None) -> None:
        self.config = config or PositionSizingConfig()

    def _blocked(
        self,
        plan: TradePlanResult,
        status: str,
        reason: str,
        *,
        account_id: Optional[str] = None,
        equity_value: Optional[float] = None,
    ) -> PositionSizingResult:
        return PositionSizingResult(
            status=status,
            decision="NO_TRADE",
            symbol=plan.symbol,
            entry_timeframe=plan.entry_timeframe,
            signal_id=plan.signal_id,
            account_id=account_id,
            quantity=0,
            quantity_step=0,
            equity_value=equity_value,
            risk_pct=float(self.config.risk_pct),
            risk_budget=None,
            risk_per_quantity_unit=None,
            estimated_risk=None,
            unused_risk_budget=None,
            entry=plan.entry,
            stop_loss=plan.stop_loss,
            execution_eligible=False,
            risk_approved=False,
            reasons=(reason,),
        )

    @staticmethod
    def _decimal(value: object, label: str) -> Decimal:
        if isinstance(value, bool):
            raise ValueError(f"{label} must be a finite positive number.")
        try:
            parsed = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError(f"{label} must be a finite positive number.") from None
        if not parsed.is_finite() or parsed <= 0:
            raise ValueError(f"{label} must be a finite positive number.")
        return parsed

    def calculate(
        self,
        *,
        plan: TradePlanResult,
        equity_snapshot: VerifiedEquitySnapshot,
        expected_account_id: str,
        point_value_per_quantity_unit: float,
        quantity_step: int = 1,
        max_quantity: Optional[int] = None,
        now_dt: Optional[datetime] = None,
    ) -> PositionSizingResult:
        if plan.status != "READY" or plan.decision not in {"BUY", "SELL"}:
            return self._blocked(
                plan, "NO_TRADE",
                "Position sizing requires a READY BUY or SELL trade plan.",
            )
        if plan.execution_eligible or plan.risk_approved:
            return self._blocked(
                plan, "NO_TRADE",
                "Unexpected execution/risk approval flags on the trade plan; fail-closed.",
            )

        if equity_snapshot is None:
            return self._blocked(
                plan, "INCOMPLETE",
                "A verified broker equity snapshot is required for position sizing.",
            )
        if not isinstance(equity_snapshot, VerifiedEquitySnapshot):
            return self._blocked(
                plan, "REJECTED",
                "Equity snapshot must be a VerifiedEquitySnapshot instance.",
            )
        if equity_snapshot.source != "CERTIFIED_BROKER_EQUITY":
            return self._blocked(
                plan, "REJECTED",
                "UTS sizing requires CERTIFIED_BROKER_EQUITY; synthetic or other sources are not accepted.",
            )
        if not equity_snapshot.broker_timestamp:
            return self._blocked(
                plan, "REJECTED",
                "Certified broker equity snapshot is missing its broker timestamp.",
            )

        valid_snapshot, snapshot_reason = validate_verified_equity_snapshot(
            equity_snapshot,
            expected_account_id,
            now_dt=now_dt,
        )
        if not valid_snapshot:
            return self._blocked(
                plan, "REJECTED",
                f"Verified equity validation failed: {snapshot_reason}",
                account_id=equity_snapshot.account_id,
                equity_value=(
                    float(equity_snapshot.equity_value)
                    if isinstance(equity_snapshot.equity_value, (int, float))
                    and not isinstance(equity_snapshot.equity_value, bool)
                    and isfinite(float(equity_snapshot.equity_value))
                    else None
                ),
            )

        try:
            equity = self._decimal(equity_snapshot.equity_value, "equity_value")
            entry = self._decimal(plan.entry, "entry")
            stop_loss = self._decimal(plan.stop_loss, "stop_loss")
            point_value = self._decimal(
                point_value_per_quantity_unit,
                "point_value_per_quantity_unit",
            )
        except ValueError as exc:
            return self._blocked(
                plan, "REJECTED", str(exc),
                account_id=equity_snapshot.account_id,
                equity_value=float(equity_snapshot.equity_value),
            )

        if plan.decision == "BUY" and not stop_loss < entry:
            return self._blocked(
                plan, "REJECTED",
                "BUY position sizing requires stop_loss below entry.",
                account_id=equity_snapshot.account_id,
                equity_value=float(equity),
            )
        if plan.decision == "SELL" and not stop_loss > entry:
            return self._blocked(
                plan, "REJECTED",
                "SELL position sizing requires stop_loss above entry.",
                account_id=equity_snapshot.account_id,
                equity_value=float(equity),
            )

        if isinstance(quantity_step, bool) or not isinstance(quantity_step, int) or quantity_step <= 0:
            return self._blocked(
                plan, "REJECTED",
                "quantity_step must be a positive integer; instrument lot sizes are never guessed.",
                account_id=equity_snapshot.account_id,
                equity_value=float(equity),
            )
        if max_quantity is not None and (
            isinstance(max_quantity, bool)
            or not isinstance(max_quantity, int)
            or max_quantity <= 0
        ):
            return self._blocked(
                plan, "REJECTED",
                "max_quantity must be a positive integer when supplied.",
                account_id=equity_snapshot.account_id,
                equity_value=float(equity),
            )

        risk_distance = abs(entry - stop_loss)
        risk_per_quantity_unit = risk_distance * point_value
        if risk_distance <= 0 or risk_per_quantity_unit <= 0:
            return self._blocked(
                plan, "REJECTED",
                "Risk distance and risk per quantity unit must be greater than zero.",
                account_id=equity_snapshot.account_id,
                equity_value=float(equity),
            )

        risk_budget = equity * self.config.risk_pct / Decimal("100")
        raw_quantity = (risk_budget / risk_per_quantity_unit).to_integral_value(rounding=ROUND_FLOOR)
        step = Decimal(quantity_step)
        quantity = int((raw_quantity / step).to_integral_value(rounding=ROUND_FLOOR) * step)

        if max_quantity is not None:
            max_step_quantity = (max_quantity // quantity_step) * quantity_step
            quantity = min(quantity, max_step_quantity)

        if quantity < quantity_step:
            return self._blocked(
                plan, "REJECTED",
                "0.50% UTS risk budget is insufficient for the minimum tradable quantity.",
                account_id=equity_snapshot.account_id,
                equity_value=float(equity),
            )

        estimated_risk = risk_per_quantity_unit * Decimal(quantity)
        if estimated_risk > risk_budget:
            return self._blocked(
                plan, "REJECTED",
                "Calculated quantity exceeds the UTS risk budget; fail-closed.",
                account_id=equity_snapshot.account_id,
                equity_value=float(equity),
            )

        unused_budget = risk_budget - estimated_risk
        return PositionSizingResult(
            status="READY",
            decision=plan.decision,
            symbol=plan.symbol,
            entry_timeframe=plan.entry_timeframe,
            signal_id=plan.signal_id,
            account_id=equity_snapshot.account_id,
            quantity=quantity,
            quantity_step=quantity_step,
            equity_value=float(equity),
            risk_pct=float(self.config.risk_pct),
            risk_budget=float(risk_budget),
            risk_per_quantity_unit=float(risk_per_quantity_unit),
            estimated_risk=float(estimated_risk),
            unused_risk_budget=float(unused_budget),
            entry=float(entry),
            stop_loss=float(stop_loss),
            execution_eligible=False,
            risk_approved=False,
            reasons=(
                f"Quantity {quantity} respects the {self.config.risk_pct}% UTS per-trade risk ceiling.",
                "Sizing calculation only; LiveRiskEngine approval and broker margin validation remain mandatory.",
            ),
        )

"""
UTS Market Workflow — bridge validated MarketDataManager candles to readiness.

This is a non-executing workflow façade. It fetches closed candles through
UTSMarketDataAdapter, then passes the validated timeframe map through the
existing StrategyController, TradePlanEngine, verified-equity PositionSizing,
and LiveRiskEngine gate via TradeReadinessEngine.

Even APPROVED means risk readiness only. This module never submits, reserves,
modifies, or cancels broker orders.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Optional, Sequence, Tuple

from strategy.uts.market_data_adapter import (
    UTSMarketDataAdapter,
    UTSMarketDataResult,
)
from strategy.uts.trade_readiness import TradeReadinessEngine, TradeReadinessResult


@dataclass(frozen=True)
class UTSMarketWorkflowResult:
    status: str
    decision: str
    symbol: str
    entry_timeframe: str
    market_data: Optional[UTSMarketDataResult]
    readiness: Optional[TradeReadinessResult]
    risk_approved: bool
    execution_eligible: bool
    reasons: Tuple[str, ...]


class UTSMarketWorkflow:
    """Run market-data validation and the existing non-executing UTS readiness flow."""

    def __init__(
        self,
        *,
        market_data_adapter: UTSMarketDataAdapter,
        trade_readiness_engine: TradeReadinessEngine,
    ) -> None:
        if market_data_adapter is None or not callable(getattr(market_data_adapter, "fetch", None)):
            raise ValueError("A UTSMarketDataAdapter-compatible fetcher is required.")
        if trade_readiness_engine is None or not callable(getattr(trade_readiness_engine, "evaluate", None)):
            raise ValueError("A TradeReadinessEngine-compatible evaluator is required.")
        self.market_data_adapter = market_data_adapter
        self.trade_readiness_engine = trade_readiness_engine

    @staticmethod
    def _blocked(
        *,
        status: str,
        symbol: str,
        entry_timeframe: str,
        reason: str,
        market_data: Optional[UTSMarketDataResult] = None,
        readiness: Optional[TradeReadinessResult] = None,
        reasons: Tuple[str, ...] = (),
    ) -> UTSMarketWorkflowResult:
        return UTSMarketWorkflowResult(
            status=status,
            decision="NO_TRADE",
            symbol=symbol,
            entry_timeframe=entry_timeframe,
            market_data=market_data,
            readiness=readiness,
            risk_approved=False,
            execution_eligible=False,
            reasons=(reason,) + reasons,
        )

    @staticmethod
    def _validate_market_data(
        result: UTSMarketDataResult,
        symbol: str,
        required_timeframes: Tuple[str, ...],
    ) -> Optional[str]:
        if not isinstance(result, UTSMarketDataResult):
            return "Market data adapter returned an unexpected result type."
        if result.status != "READY":
            return "Market data is not READY; strategy and risk evaluation were skipped."
        if result.symbol != symbol:
            return "Market data symbol does not match the requested symbol."
        if tuple(result.required_timeframes) != required_timeframes:
            return "Market data timeframe set/order does not match the requested timeframe set."
        if result.missing_timeframes:
            return "Market data reports missing required timeframes despite READY status."
        if not isinstance(result.timeframe_candles, dict):
            return "Market data timeframe candles are malformed."
        if not isinstance(result.candle_counts, dict) or not isinstance(result.provenance, dict):
            return "Market data counts or provenance metadata are malformed."

        for timeframe in required_timeframes:
            candles = result.timeframe_candles.get(timeframe)
            if not isinstance(candles, (list, tuple)) or not candles:
                return f"{timeframe}: READY market data contains no candles."
            count = result.candle_counts.get(timeframe)
            if isinstance(count, bool) or not isinstance(count, int) or count != len(candles):
                return f"{timeframe}: candle count does not match the validated candle list."
            metadata = result.provenance.get(timeframe)
            if not isinstance(metadata, dict):
                return f"{timeframe}: provider provenance is missing."
            if metadata.get("timestamp_type_used") not in {"open", "close"}:
                return f"{timeframe}: validated timestamp semantics are missing from provenance."
        return None

    @staticmethod
    def _validate_readiness(
        result: TradeReadinessResult,
        *,
        symbol: str,
        entry_timeframe: str,
    ) -> Optional[str]:
        if not isinstance(result, TradeReadinessResult):
            return "Trade readiness engine returned an unexpected result type."
        if result.symbol != symbol or result.entry_timeframe != entry_timeframe:
            return "Trade readiness symbol or entry timeframe does not match the request."
        if result.execution_eligible is not False:
            return "Trade readiness unexpectedly marked the workflow execution-eligible."
        if result.status != "APPROVED":
            return None
        if result.decision not in {"BUY", "SELL"} or result.risk_approved is not True:
            return "APPROVED readiness must contain a BUY/SELL decision and explicit risk approval."

        plan = result.trade_plan
        sizing = result.position_sizing
        gate = result.risk_gate
        if plan is None or getattr(plan, "status", None) != "READY" or getattr(plan, "decision", None) != result.decision:
            return "APPROVED readiness is missing a matching READY trade plan."
        if sizing is None or getattr(sizing, "status", None) != "READY" or getattr(sizing, "decision", None) != result.decision:
            return "APPROVED readiness is missing matching READY position sizing."
        quantity = getattr(sizing, "quantity", None)
        approved_quantity = getattr(gate, "approved_quantity", None) if gate is not None else None
        if (
            isinstance(quantity, bool)
            or not isinstance(quantity, int)
            or quantity <= 0
            or isinstance(approved_quantity, bool)
            or not isinstance(approved_quantity, int)
            or approved_quantity <= 0
            or approved_quantity > quantity
        ):
            return "APPROVED readiness contains an invalid requested or approved quantity."
        if (
            gate is None
            or getattr(gate, "status", None) != "APPROVED"
            or getattr(gate, "risk_approved", False) is not True
            or getattr(gate, "execution_eligible", True) is not False
            or getattr(gate, "decision", None) != result.decision
        ):
            return "APPROVED readiness is missing a valid non-executing LiveRiskEngine approval."
        return None

    def evaluate(
        self,
        *,
        symbol: str,
        timeframe_requests: Mapping[str, Any],
        required_timeframes: Sequence[str],
        entry_timeframe: str,
        equity_snapshot: Any,
        expected_account_id: str,
        point_value_per_quantity_unit: float,
        quantity_step: int,
        product: str,
        sector: str = "GENERAL",
        order_type: str = "MARKET",
        max_quantity: Optional[int] = None,
        now_dt: Optional[datetime] = None,
    ) -> UTSMarketWorkflowResult:
        normalized_symbol = str(symbol or "").strip().upper()
        normalized_entry = str(entry_timeframe or "").strip().lower()
        if not normalized_symbol:
            raise ValueError("symbol must be a non-empty string.")
        if not normalized_entry:
            raise ValueError("entry_timeframe must be a non-empty string.")
        if not isinstance(timeframe_requests, Mapping):
            raise TypeError("timeframe_requests must map timeframe names to UTSMarketDataRequest.")
        if isinstance(required_timeframes, (str, bytes)):
            raise TypeError("required_timeframes must be a sequence of timeframe names.")

        required = tuple(str(value or "").strip().lower() for value in required_timeframes)
        if not required or any(not value for value in required):
            raise ValueError("At least one non-empty required timeframe is required.")
        if len(set(required)) != len(required):
            raise ValueError("Required timeframe names must be unique.")
        if normalized_entry not in required:
            raise ValueError("entry_timeframe must be included in required_timeframes.")
        if not expected_account_id or not str(expected_account_id).strip():
            return self._blocked(
                status="REJECTED",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry,
                reason="Canonical account identity is required before UTS workflow evaluation.",
            )

        try:
            market_data = self.market_data_adapter.fetch(
                symbol=normalized_symbol,
                timeframe_requests=timeframe_requests,
                required_timeframes=required,
                now_dt=now_dt,
            )
        except Exception as exc:
            return self._blocked(
                status="REJECTED",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry,
                reason=f"UTS market-data fetch failed closed: {type(exc).__name__}.",
            )

        data_error = self._validate_market_data(market_data, normalized_symbol, required)
        if data_error:
            data_status = str(getattr(market_data, "status", "INCOMPLETE")).upper()
            status = "INCOMPLETE" if data_status == "INCOMPLETE" else "REJECTED"
            return self._blocked(
                status=status,
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry,
                reason=data_error,
                market_data=market_data if isinstance(market_data, UTSMarketDataResult) else None,
                reasons=tuple(getattr(market_data, "reasons", ()) or ()),
            )

        try:
            readiness = self.trade_readiness_engine.evaluate(
                symbol=normalized_symbol,
                timeframe_candles=market_data.timeframe_candles,
                required_timeframes=required,
                entry_timeframe=normalized_entry,
                equity_snapshot=equity_snapshot,
                expected_account_id=expected_account_id,
                point_value_per_quantity_unit=point_value_per_quantity_unit,
                quantity_step=quantity_step,
                product=product,
                sector=sector,
                order_type=order_type,
                max_quantity=max_quantity,
            )
        except Exception as exc:
            return self._blocked(
                status="REJECTED",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry,
                reason=f"UTS trade-readiness evaluation failed closed: {type(exc).__name__}.",
                market_data=market_data,
            )

        readiness_error = self._validate_readiness(
            readiness,
            symbol=normalized_symbol,
            entry_timeframe=normalized_entry,
        )
        if readiness_error:
            return self._blocked(
                status="REJECTED",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry,
                reason=readiness_error,
                market_data=market_data,
                readiness=readiness,
                reasons=tuple(getattr(readiness, "reasons", ()) or ()),
            )

        if readiness.status != "APPROVED":
            readiness_status = str(readiness.status).upper()
            status = readiness_status if readiness_status in {"INCOMPLETE", "REJECTED"} else "NO_TRADE"
            return self._blocked(
                status=status,
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry,
                reason="Market data was validated, but the UTS readiness pipeline did not approve a directional trade.",
                market_data=market_data,
                readiness=readiness,
                reasons=tuple(getattr(readiness, "reasons", ()) or ()),
            )

        return UTSMarketWorkflowResult(
            status="APPROVED",
            decision=readiness.decision,
            symbol=normalized_symbol,
            entry_timeframe=normalized_entry,
            market_data=market_data,
            readiness=readiness,
            risk_approved=True,
            execution_eligible=False,
            reasons=(
                tuple(market_data.reasons)
                + tuple(readiness.reasons)
                + ("End-to-end UTS readiness completed; no order was dispatched, reserved, modified, or cancelled.",)
            ),
        )

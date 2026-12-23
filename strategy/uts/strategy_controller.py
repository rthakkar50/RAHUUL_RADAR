"""
UTS Strategy Controller — orchestrate the isolated research engines.

The controller accepts caller-supplied CLOSED OHLCV candles. It does not fetch
market data, resample timeframes, write to brokers, or execute orders.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Iterable, Optional, Tuple

from strategy.uts.liquidity_engine import LiquidityConfig, LiquidityEngine, LiquiditySweepResult
from strategy.uts.signal_engine import SignalEngine, SignalEngineConfig, SignalResult
from strategy.uts.structure_engine import StructureConfig, StructureEngine, StructureResult
from strategy.uts.timeframe_manager import TimeframeAlignmentResult, TimeframeManager
from strategy.uts.trade_plan_engine import TradePlanEngine, TradePlanResult
from strategy.uts.trend_engine import TrendConfig


@dataclass(frozen=True)
class StrategyEvaluationResult:
    status: str
    decision: str
    symbol: str
    entry_timeframe: str
    timeframe_alignment: TimeframeAlignmentResult
    liquidity: LiquiditySweepResult
    structure: StructureResult
    signal: SignalResult
    trade_plan: TradePlanResult
    execution_eligible: bool
    risk_approved: bool
    reasons: Tuple[str, ...]


class StrategyController:
    """Single entry point for UTS signal research and trade-plan evaluation."""

    def __init__(
        self,
        *,
        trend_config: Optional[TrendConfig] = None,
        liquidity_config: Optional[LiquidityConfig] = None,
        structure_config: Optional[StructureConfig] = None,
        signal_config: Optional[SignalEngineConfig] = None,
        timeframe_manager: Optional[Any] = None,
        liquidity_engine: Optional[Any] = None,
        structure_engine: Optional[Any] = None,
        signal_engine: Optional[Any] = None,
        trade_plan_engine: Optional[Any] = None,
    ) -> None:
        self.timeframe_manager = timeframe_manager or TimeframeManager(trend_config)
        self.liquidity_engine = liquidity_engine or LiquidityEngine(liquidity_config)
        self.structure_engine = structure_engine or StructureEngine(structure_config)
        self.signal_engine = signal_engine or SignalEngine(signal_config)
        self.trade_plan_engine = trade_plan_engine or TradePlanEngine()

    @staticmethod
    def _normalize_name(value: Any, label: str) -> str:
        normalized = str(value or "").strip().lower()
        if not normalized:
            raise ValueError(f"{label} must be a non-empty string.")
        return normalized

    def evaluate(
        self,
        *,
        symbol: str,
        timeframe_candles: Mapping[str, Iterable[Any]],
        required_timeframes: Sequence[str],
        entry_timeframe: str,
    ) -> StrategyEvaluationResult:
        normalized_symbol = str(symbol or "").strip().upper()
        if not normalized_symbol:
            raise ValueError("symbol must be a non-empty string.")
        if not isinstance(timeframe_candles, Mapping):
            raise TypeError("timeframe_candles must map timeframe names to candle iterables.")

        required = tuple(
            self._normalize_name(value, "required timeframe")
            for value in required_timeframes
        )
        if not required:
            raise ValueError("At least one required timeframe must be supplied.")
        if len(set(required)) != len(required):
            raise ValueError("Required timeframe names must be unique.")
        normalized_entry_timeframe = self._normalize_name(entry_timeframe, "entry_timeframe")
        if normalized_entry_timeframe not in required:
            raise ValueError("entry_timeframe must be included in required_timeframes.")

        normalized_data = {}
        for name, candles in timeframe_candles.items():
            timeframe = self._normalize_name(name, "timeframe key")
            if timeframe in normalized_data:
                raise ValueError(f"Duplicate timeframe data after normalization: {timeframe}.")
            normalized_data[timeframe] = None if candles is None else list(candles)

        timeframe_alignment = self.timeframe_manager.evaluate(
            normalized_data,
            required_timeframes=required,
            symbol=normalized_symbol,
        )

        entry_candles = normalized_data.get(normalized_entry_timeframe)
        entry_candles = entry_candles if entry_candles is not None else []
        if (
            timeframe_alignment.status == "READY"
            and timeframe_alignment.alignment in {"BULLISH", "BEARISH"}
        ):
            market_bias = timeframe_alignment.alignment
        else:
            market_bias = "NEUTRAL"

        liquidity = self.liquidity_engine.evaluate(entry_candles)
        structure = self.structure_engine.evaluate(
            entry_candles,
            market_bias=market_bias,
        )
        signal = self.signal_engine.evaluate(
            symbol=normalized_symbol,
            entry_timeframe=normalized_entry_timeframe,
            timeframe_alignment=timeframe_alignment,
            liquidity=liquidity,
            structure=structure,
        )
        trade_plan = self.trade_plan_engine.evaluate(
            signal=signal,
            timeframe_alignment=timeframe_alignment,
            structure=structure,
        )

        evidence_ready = (
            timeframe_alignment.status == "READY"
            and liquidity.status == "READY"
            and structure.status == "READY"
        )
        if not evidence_ready:
            status = "INCOMPLETE"
            decision = "NO_TRADE"
        elif signal.status == "CANDIDATE":
            if trade_plan.status == "READY":
                status = "READY"
                decision = trade_plan.decision
            elif trade_plan.status == "REJECTED":
                status = "REJECTED"
                decision = "NO_TRADE"
            else:
                status = "INCOMPLETE"
                decision = "NO_TRADE"
        else:
            status = "READY"
            decision = signal.decision

        reasons = (
            tuple(timeframe_alignment.reasons)
            + tuple(liquidity.reasons)
            + tuple(structure.reasons)
            + tuple(signal.reasons)
            + tuple(trade_plan.reasons)
        )
        return StrategyEvaluationResult(
            status=status,
            decision=decision,
            symbol=normalized_symbol,
            entry_timeframe=normalized_entry_timeframe,
            timeframe_alignment=timeframe_alignment,
            liquidity=liquidity,
            structure=structure,
            signal=signal,
            trade_plan=trade_plan,
            execution_eligible=False,
            risk_approved=False,
            reasons=reasons,
        )

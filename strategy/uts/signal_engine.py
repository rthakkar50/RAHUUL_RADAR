"""
UTS Signal Engine — confluence gate for non-executable BUY/SELL candidates.

A candidate is produced only when:
1. Every requested timeframe has READY, fully aligned EMA trend.
2. Liquidity sweep direction agrees with the aligned trend.
3. The entry timeframe has a matching close-confirmed BOS.
4. Liquidity and structure evidence refer to the same closed candle and price.

This module does not calculate order quantity, stop loss, targets, risk approval,
or place orders. A returned BUY/SELL is a research signal candidate only.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from typing import Optional

from strategy.uts.liquidity_engine import LiquiditySweepResult
from strategy.uts.structure_engine import StructureResult
from strategy.uts.timeframe_manager import TimeframeAlignmentResult


@dataclass(frozen=True)
class SignalEngineConfig:
    price_tolerance: float = 0.0

    def __post_init__(self) -> None:
        if (
            isinstance(self.price_tolerance, bool)
            or not isinstance(self.price_tolerance, (int, float))
            or not isfinite(float(self.price_tolerance))
            or self.price_tolerance < 0
        ):
            raise ValueError("price_tolerance must be a finite non-negative number.")


@dataclass(frozen=True)
class SignalResult:
    status: str
    decision: str
    direction: str
    symbol: str
    entry_timeframe: str
    entry_price: Optional[float]
    signal_timestamp: object
    signal_id: Optional[str]
    execution_eligible: bool
    risk_approved: bool
    trend_alignment: str
    liquidity_sweep: str
    structure_event: str
    reasons: tuple[str, ...]


class SignalEngine:
    """Combine UTS trend, liquidity, and structure results conservatively."""

    def __init__(self, config: Optional[SignalEngineConfig] = None) -> None:
        self.config = config or SignalEngineConfig()

    @staticmethod
    def _incomplete_result(
        symbol: str,
        timeframe: str,
        trend_alignment: str,
        liquidity_sweep: str,
        structure_event: str,
        reason: str,
    ) -> SignalResult:
        return SignalResult(
            status="INCOMPLETE",
            decision="NO_TRADE",
            direction="UNKNOWN",
            symbol=symbol,
            entry_timeframe=timeframe,
            entry_price=None,
            signal_timestamp=None,
            signal_id=None,
            execution_eligible=False,
            risk_approved=False,
            trend_alignment=trend_alignment,
            liquidity_sweep=liquidity_sweep,
            structure_event=structure_event,
            reasons=(reason,),
        )

    def evaluate(
        self,
        *,
        symbol: str,
        entry_timeframe: str,
        timeframe_alignment: TimeframeAlignmentResult,
        liquidity: LiquiditySweepResult,
        structure: StructureResult,
    ) -> SignalResult:
        normalized_symbol = str(symbol or "").strip().upper()
        normalized_timeframe = str(entry_timeframe or "").strip().lower()
        if not normalized_symbol:
            raise ValueError("symbol must be a non-empty string.")
        if not normalized_timeframe:
            raise ValueError("entry_timeframe must be a non-empty string.")

        trend_alignment = str(getattr(timeframe_alignment, "alignment", "UNKNOWN")).upper()
        liquidity_sweep = str(getattr(liquidity, "sweep_type", "UNKNOWN")).upper()
        structure_event = str(getattr(structure, "event", "UNKNOWN")).upper()

        if timeframe_alignment.status != "READY":
            return self._incomplete_result(
                normalized_symbol, normalized_timeframe, trend_alignment,
                liquidity_sweep, structure_event,
                "Multi-timeframe trend data is incomplete; no signal can be formed.",
            )
        if liquidity.status != "READY":
            return self._incomplete_result(
                normalized_symbol, normalized_timeframe, trend_alignment,
                liquidity_sweep, structure_event,
                "Liquidity data is incomplete; no signal can be formed.",
            )
        if structure.status != "READY":
            return self._incomplete_result(
                normalized_symbol, normalized_timeframe, trend_alignment,
                liquidity_sweep, structure_event,
                "Market-structure data is incomplete; no signal can be formed.",
            )

        required = tuple(str(value).strip().lower() for value in timeframe_alignment.required_timeframes)
        if normalized_timeframe not in required:
            return self._incomplete_result(
                normalized_symbol, normalized_timeframe, trend_alignment,
                liquidity_sweep, structure_event,
                "Entry timeframe is not included in the required multi-timeframe validation.",
            )

        if trend_alignment not in {"BULLISH", "BEARISH"}:
            return SignalResult(
                status="WATCH",
                decision="WATCH",
                direction="NONE",
                symbol=normalized_symbol,
                entry_timeframe=normalized_timeframe,
                entry_price=None,
                signal_timestamp=None,
                signal_id=None,
                execution_eligible=False,
                risk_approved=False,
                trend_alignment=trend_alignment,
                liquidity_sweep=liquidity_sweep,
                structure_event=structure_event,
                reasons=("Multi-timeframe trend is not unanimously directional.",),
            )

        if structure.market_bias != trend_alignment:
            return SignalResult(
                status="WATCH",
                decision="WATCH",
                direction="NONE",
                symbol=normalized_symbol,
                entry_timeframe=normalized_timeframe,
                entry_price=None,
                signal_timestamp=None,
                signal_id=None,
                execution_eligible=False,
                risk_approved=False,
                trend_alignment=trend_alignment,
                liquidity_sweep=liquidity_sweep,
                structure_event=structure_event,
                reasons=("Structure was evaluated with a different market bias than the multi-timeframe result.",),
            )

        expected = {
            "BULLISH": {
                "liquidity_direction": "BULLISH",
                "sweep_type": "SELL_SIDE",
                "structure_direction": "UP",
                "structure_event": "BOS_UP",
                "decision": "BUY",
            },
            "BEARISH": {
                "liquidity_direction": "BEARISH",
                "sweep_type": "BUY_SIDE",
                "structure_direction": "DOWN",
                "structure_event": "BOS_DOWN",
                "decision": "SELL",
            },
        }[trend_alignment]

        liquidity_matches = (
            liquidity.direction == expected["liquidity_direction"]
            and liquidity.sweep_type == expected["sweep_type"]
        )
        structure_matches = (
            structure.direction == expected["structure_direction"]
            and structure.event == expected["structure_event"]
        )

        if liquidity.direction == "AMBIGUOUS" or structure.direction == "AMBIGUOUS":
            return SignalResult(
                status="NO_TRADE",
                decision="NO_TRADE",
                direction="UNKNOWN",
                symbol=normalized_symbol,
                entry_timeframe=normalized_timeframe,
                entry_price=None,
                signal_timestamp=None,
                signal_id=None,
                execution_eligible=False,
                risk_approved=False,
                trend_alignment=trend_alignment,
                liquidity_sweep=liquidity_sweep,
                structure_event=structure_event,
                reasons=("Ambiguous liquidity or structure evidence; trade candidate blocked.",),
            )

        if not liquidity_matches or not structure_matches:
            reasons = []
            if not liquidity_matches:
                reasons.append("Liquidity sweep does not confirm the aligned trend direction.")
            if not structure_matches:
                reasons.append("No matching close-confirmed BOS on the entry timeframe.")
            return SignalResult(
                status="WATCH",
                decision="WATCH",
                direction="NONE",
                symbol=normalized_symbol,
                entry_timeframe=normalized_timeframe,
                entry_price=None,
                signal_timestamp=None,
                signal_id=None,
                execution_eligible=False,
                risk_approved=False,
                trend_alignment=trend_alignment,
                liquidity_sweep=liquidity_sweep,
                structure_event=structure_event,
                reasons=tuple(reasons),
            )

        if liquidity.last_bar_timestamp is None or structure.last_bar_timestamp is None:
            return self._incomplete_result(
                normalized_symbol, normalized_timeframe, trend_alignment,
                liquidity_sweep, structure_event,
                "Signal candle timestamp is missing; stale or mismatched evidence cannot be ruled out.",
            )
        if liquidity.last_bar_timestamp != structure.last_bar_timestamp:
            return self._incomplete_result(
                normalized_symbol, normalized_timeframe, trend_alignment,
                liquidity_sweep, structure_event,
                "Liquidity and structure evidence come from different candle timestamps.",
            )

        if liquidity.close is None or structure.close is None:
            return self._incomplete_result(
                normalized_symbol, normalized_timeframe, trend_alignment,
                liquidity_sweep, structure_event,
                "Signal candle close is missing.",
            )
        liquidity_close = float(liquidity.close)
        structure_close = float(structure.close)
        if (
            not isfinite(liquidity_close)
            or not isfinite(structure_close)
            or liquidity_close <= 0
            or structure_close <= 0
        ):
            return self._incomplete_result(
                normalized_symbol, normalized_timeframe, trend_alignment,
                liquidity_sweep, structure_event,
                "Signal candle close must be a finite positive price.",
            )
        price_difference = abs(liquidity_close - structure_close)
        if price_difference > self.config.price_tolerance:
            return self._incomplete_result(
                normalized_symbol, normalized_timeframe, trend_alignment,
                liquidity_sweep, structure_event,
                "Liquidity and structure close prices do not match within configured tolerance.",
            )

        entry_price = structure_close
        timestamp_key = (
            structure.last_bar_timestamp.isoformat()
            if hasattr(structure.last_bar_timestamp, "isoformat")
            else str(structure.last_bar_timestamp)
        )
        key = "|".join((
            normalized_symbol,
            normalized_timeframe,
            expected["decision"],
            timestamp_key,
            f"{entry_price:.12g}",
        ))
        signal_id = "UTS-" + sha256(key.encode("utf-8")).hexdigest()[:20].upper()

        return SignalResult(
            status="CANDIDATE",
            decision=expected["decision"],
            direction=trend_alignment,
            symbol=normalized_symbol,
            entry_timeframe=normalized_timeframe,
            entry_price=entry_price,
            signal_timestamp=structure.last_bar_timestamp,
            signal_id=signal_id,
            execution_eligible=False,
            risk_approved=False,
            trend_alignment=trend_alignment,
            liquidity_sweep=liquidity_sweep,
            structure_event=structure_event,
            reasons=(
                "Trend, liquidity sweep, and entry-timeframe BOS are aligned.",
                "Research signal candidate only; risk approval and execution are not enabled.",
            ),
        )

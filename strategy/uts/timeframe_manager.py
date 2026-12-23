"""
UTS Timeframe Manager — evaluate caller-supplied OHLCV series independently.

This module does not resample candles or fetch market data. The caller must
provide closed candles for every required timeframe, ordered oldest-to-newest.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional, Sequence, Tuple

from strategy.uts.trend_engine import TrendConfig, TrendEngine, TrendResult


@dataclass(frozen=True)
class TimeframeEvaluation:
    timeframe: str
    trend: TrendResult


@dataclass(frozen=True)
class TimeframeAlignmentResult:
    status: str
    alignment: str
    direction: str
    required_timeframes: Tuple[str, ...]
    evaluations: Tuple[TimeframeEvaluation, ...]
    missing_timeframes: Tuple[str, ...]
    reasons: Tuple[str, ...]


class TimeframeManager:
    """Run a common trend definition across an explicit timeframe set."""

    def __init__(self, trend_config: Optional[TrendConfig] = None) -> None:
        self.trend_engine = TrendEngine(trend_config)

    @staticmethod
    def _normalize_timeframe(value: Any) -> str:
        normalized = str(value or "").strip().lower()
        if not normalized:
            raise ValueError("Timeframe names must be non-empty strings.")
        return normalized

    def evaluate(
        self,
        timeframe_candles: Mapping[str, Iterable[Any]],
        *,
        required_timeframes: Sequence[str],
        symbol: Optional[str] = None,
    ) -> TimeframeAlignmentResult:
        if not isinstance(timeframe_candles, Mapping):
            raise TypeError("timeframe_candles must be a mapping of timeframe to candle iterable.")

        required = tuple(self._normalize_timeframe(value) for value in required_timeframes)
        if not required:
            raise ValueError("At least one required timeframe must be supplied.")
        if len(set(required)) != len(required):
            raise ValueError("Required timeframe names must be unique after normalization.")

        normalized_data = {}
        for key, candles in timeframe_candles.items():
            timeframe = self._normalize_timeframe(key)
            if timeframe in normalized_data:
                raise ValueError(f"Duplicate timeframe data after normalization: {timeframe}.")
            normalized_data[timeframe] = candles

        evaluations = []
        missing = []
        for timeframe in required:
            candles = normalized_data.get(timeframe)
            if candles is None:
                missing.append(timeframe)
                continue
            trend = self.trend_engine.evaluate(
                candles,
                symbol=symbol,
                timeframe=timeframe,
            )
            evaluations.append(TimeframeEvaluation(timeframe=timeframe, trend=trend))

        incomplete = bool(missing) or any(
            item.trend.status != "READY" for item in evaluations
        )
        if incomplete:
            reasons = []
            if missing:
                reasons.append("Missing required timeframes: " + ", ".join(missing) + ".")
            for item in evaluations:
                if item.trend.status != "READY":
                    reasons.extend(
                        f"{item.timeframe}: {reason}"
                        for reason in item.trend.reasons
                    )
            return TimeframeAlignmentResult(
                status="INCOMPLETE",
                alignment="INCOMPLETE",
                direction="UNKNOWN",
                required_timeframes=required,
                evaluations=tuple(evaluations),
                missing_timeframes=tuple(missing),
                reasons=tuple(reasons),
            )

        directions = {item.trend.direction for item in evaluations}
        if directions == {"BULLISH"}:
            alignment = direction = "BULLISH"
            reason = "All required timeframes have bullish EMA structure."
        elif directions == {"BEARISH"}:
            alignment = direction = "BEARISH"
            reason = "All required timeframes have bearish EMA structure."
        elif directions == {"NEUTRAL"}:
            alignment = direction = "NEUTRAL"
            reason = "All required timeframes have neutral EMA structure."
        else:
            alignment = direction = "MIXED"
            reason = "Required timeframes do not share one directional EMA structure."

        return TimeframeAlignmentResult(
            status="READY",
            alignment=alignment,
            direction=direction,
            required_timeframes=required,
            evaluations=tuple(evaluations),
            missing_timeframes=(),
            reasons=(reason,),
        )

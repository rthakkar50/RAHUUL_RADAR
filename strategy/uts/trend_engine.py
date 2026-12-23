"""
UTS Trend Engine — deterministic multi-timeframe-ready trend classification.

This module classifies a single timeframe. It does not create trade entries,
send orders, or infer missing candles. The caller must supply CLOSED candles
ordered oldest-to-newest.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Any, Iterable, Optional, Tuple

from strategy.uts.indicators import calculate_indicator_snapshot


@dataclass(frozen=True)
class TrendConfig:
    ema_fast_period: int = 20
    ema_mid_period: int = 50
    ema_slow_period: int = 200
    atr_period: int = 14
    adx_period: int = 14

    def __post_init__(self) -> None:
        periods = (
            self.ema_fast_period,
            self.ema_mid_period,
            self.ema_slow_period,
            self.atr_period,
            self.adx_period,
        )
        if any(isinstance(value, bool) or not isinstance(value, int) or value < 1 for value in periods):
            raise ValueError("All indicator periods must be positive integers.")
        if not self.ema_fast_period < self.ema_mid_period < self.ema_slow_period:
            raise ValueError("EMA periods must satisfy fast < mid < slow.")


@dataclass(frozen=True)
class TrendResult:
    status: str
    direction: str
    close: Optional[float]
    ema_fast: Optional[float]
    ema_mid: Optional[float]
    ema_slow: Optional[float]
    atr: Optional[float]
    adx: Optional[float]
    bars_used: int
    last_bar_timestamp: Any
    reasons: Tuple[str, ...]


class TrendEngine:
    """Classify bullish, bearish, or neutral EMA structure for one timeframe."""

    def __init__(self, config: Optional[TrendConfig] = None) -> None:
        self.config = config or TrendConfig()

    def evaluate(
        self,
        candles: Iterable[Any],
        *,
        symbol: Optional[str] = None,
        timeframe: Optional[str] = None,
    ) -> TrendResult:
        source = list(candles)
        prefix = []
        if symbol:
            prefix.append(str(symbol).strip().upper())
        if timeframe:
            prefix.append(str(timeframe).strip().lower())
        context = " / ".join(prefix)

        last_timestamp = None
        if source:
            last = source[-1]
            last_timestamp = (
                last.get("timestamp")
                if isinstance(last, dict)
                else getattr(last, "timestamp", None)
            )

        required_bars = self.config.ema_slow_period
        if len(source) < required_bars:
            message = (
                f"Need at least {required_bars} candles for EMA structure; "
                f"received {len(source)}."
            )
            if context:
                message = f"{context}: {message}"
            return TrendResult(
                status="INSUFFICIENT_DATA",
                direction="UNKNOWN",
                close=None,
                ema_fast=None,
                ema_mid=None,
                ema_slow=None,
                atr=None,
                adx=None,
                bars_used=len(source),
                last_bar_timestamp=last_timestamp,
                reasons=(message,),
            )

        snapshot = calculate_indicator_snapshot(
            source,
            ema_periods=(
                self.config.ema_fast_period,
                self.config.ema_mid_period,
                self.config.ema_slow_period,
            ),
            atr_period=self.config.atr_period,
            adx_period=self.config.adx_period,
        )

        close = snapshot["close"]
        fast = snapshot[f"ema_{self.config.ema_fast_period}"]
        mid = snapshot[f"ema_{self.config.ema_mid_period}"]
        slow = snapshot[f"ema_{self.config.ema_slow_period}"]
        atr_value = snapshot["atr"]
        adx_value = snapshot["adx"]

        required_values = (close, fast, mid, slow)
        if any(value is None or not isfinite(float(value)) for value in required_values):
            return TrendResult(
                status="INSUFFICIENT_DATA",
                direction="UNKNOWN",
                close=close,
                ema_fast=fast,
                ema_mid=mid,
                ema_slow=slow,
                atr=atr_value,
                adx=adx_value,
                bars_used=len(source),
                last_bar_timestamp=last_timestamp,
                reasons=("EMA values are unavailable or invalid.",),
            )

        if close > fast > mid > slow:
            direction = "BULLISH"
            reason = "Close > EMA fast > EMA mid > EMA slow."
        elif close < fast < mid < slow:
            direction = "BEARISH"
            reason = "Close < EMA fast < EMA mid < EMA slow."
        else:
            direction = "NEUTRAL"
            reason = "EMA structure is mixed; no aligned directional trend."

        if context:
            reason = f"{context}: {reason}"

        return TrendResult(
            status="READY",
            direction=direction,
            close=float(close),
            ema_fast=float(fast),
            ema_mid=float(mid),
            ema_slow=float(slow),
            atr=float(atr_value) if atr_value is not None else None,
            adx=float(adx_value) if adx_value is not None else None,
            bars_used=len(source),
            last_bar_timestamp=last_timestamp,
            reasons=(reason,),
        )

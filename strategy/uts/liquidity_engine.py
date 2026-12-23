"""
UTS Liquidity Engine — closed-candle range sweep detection.

A sweep is evaluated only on the latest supplied candle. The reference range
uses the preceding lookback candles and excludes the current candle.
Callers must provide CLOSED candles ordered oldest-to-newest.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any, Iterable, Optional


@dataclass(frozen=True)
class LiquidityConfig:
    lookback: int = 20

    def __post_init__(self) -> None:
        if isinstance(self.lookback, bool) or not isinstance(self.lookback, int) or self.lookback < 2:
            raise ValueError("lookback must be an integer of at least 2.")


@dataclass(frozen=True)
class LiquiditySweepResult:
    status: str
    direction: str
    sweep_type: str
    reference_level: Optional[float]
    sweep_extreme: Optional[float]
    close: Optional[float]
    penetration: Optional[float]
    bars_used: int
    last_bar_timestamp: Any
    reasons: tuple[str, ...]


def _get(candle: Any, key: str) -> float:
    raw = candle.get(key) if isinstance(candle, dict) else getattr(candle, key)
    value = float(raw)
    if not isfinite(value):
        raise ValueError(f"Candle {key} must be finite.")
    return value


def _get_timestamp(candle: Any) -> Any:
    return candle.get("timestamp") if isinstance(candle, dict) else getattr(candle, "timestamp", None)


def _validate_candle(candle: Any) -> tuple[float, float, float]:
    high = _get(candle, "high")
    low = _get(candle, "low")
    close = _get(candle, "close")
    if low > high or close < low or close > high:
        raise ValueError("Invalid OHLC candle: expected low <= close <= high.")
    if isinstance(candle, dict) and "open" in candle:
        open_price = _get(candle, "open")
        if not low <= open_price <= high:
            raise ValueError("Invalid OHLC candle: expected low <= open <= high.")
    elif hasattr(candle, "open"):
        open_price = _get(candle, "open")
        if not low <= open_price <= high:
            raise ValueError("Invalid OHLC candle: expected low <= open <= high.")
    return high, low, close


class LiquidityEngine:
    """Detect buy-side/sell-side liquidity sweeps without future-bar access."""

    def __init__(self, config: Optional[LiquidityConfig] = None) -> None:
        self.config = config or LiquidityConfig()

    def evaluate(self, candles: Iterable[Any]) -> LiquiditySweepResult:
        source = list(candles)
        timestamp = _get_timestamp(source[-1]) if source else None
        required = self.config.lookback + 1
        if len(source) < required:
            return LiquiditySweepResult(
                status="INSUFFICIENT_DATA",
                direction="UNKNOWN",
                sweep_type="UNKNOWN",
                reference_level=None,
                sweep_extreme=None,
                close=None,
                penetration=None,
                bars_used=len(source),
                last_bar_timestamp=timestamp,
                reasons=(
                    f"Need {required} candles (lookback {self.config.lookback} plus current); "
                    f"received {len(source)}.",
                ),
            )

        validated = [_validate_candle(candle) for candle in source]
        reference = validated[-required:-1]
        current_high, current_low, current_close = validated[-1]
        reference_high = max(row[0] for row in reference)
        reference_low = min(row[1] for row in reference)

        swept_buy_side = current_high > reference_high and current_close < reference_high
        swept_sell_side = current_low < reference_low and current_close > reference_low

        if swept_buy_side and swept_sell_side:
            return LiquiditySweepResult(
                status="READY",
                direction="AMBIGUOUS",
                sweep_type="BOTH",
                reference_level=None,
                sweep_extreme=None,
                close=current_close,
                penetration=None,
                bars_used=len(source),
                last_bar_timestamp=timestamp,
                reasons=("Current candle swept both sides of the prior range; directional interpretation is ambiguous.",),
            )

        if swept_sell_side:
            return LiquiditySweepResult(
                status="READY",
                direction="BULLISH",
                sweep_type="SELL_SIDE",
                reference_level=reference_low,
                sweep_extreme=current_low,
                close=current_close,
                penetration=reference_low - current_low,
                bars_used=len(source),
                last_bar_timestamp=timestamp,
                reasons=("Sell-side liquidity swept below the prior range low and price closed back above that level.",),
            )

        if swept_buy_side:
            return LiquiditySweepResult(
                status="READY",
                direction="BEARISH",
                sweep_type="BUY_SIDE",
                reference_level=reference_high,
                sweep_extreme=current_high,
                close=current_close,
                penetration=current_high - reference_high,
                bars_used=len(source),
                last_bar_timestamp=timestamp,
                reasons=("Buy-side liquidity swept above the prior range high and price closed back below that level.",),
            )

        return LiquiditySweepResult(
            status="READY",
            direction="NONE",
            sweep_type="NONE",
            reference_level=None,
            sweep_extreme=None,
            close=current_close,
            penetration=0.0,
            bars_used=len(source),
            last_bar_timestamp=timestamp,
            reasons=("No confirmed liquidity sweep on the latest candle.",),
        )

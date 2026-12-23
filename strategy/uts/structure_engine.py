"""
UTS Structure Engine — confirmed swing pivots and close-confirmed BOS/CHoCH.

Only pivots with all configured right-side CLOSED candles are considered.
Breaks are confirmed by the latest candle close crossing the latest confirmed
swing level. Caller must pass closed candles ordered oldest-to-newest.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any, Iterable, Optional


@dataclass(frozen=True)
class StructureConfig:
    left_bars: int = 2
    right_bars: int = 2
    max_scan_bars: int = 500

    def __post_init__(self) -> None:
        values = (self.left_bars, self.right_bars, self.max_scan_bars)
        if any(isinstance(value, bool) or not isinstance(value, int) or value < 1 for value in values):
            raise ValueError("Structure periods must be positive integers.")
        if self.max_scan_bars < self.left_bars + self.right_bars + 2:
            raise ValueError("max_scan_bars is too small for the configured pivot window.")


@dataclass(frozen=True)
class StructureResult:
    status: str
    direction: str
    event: str
    market_bias: str
    swing_high: Optional[float]
    swing_low: Optional[float]
    swing_high_index: Optional[int]
    swing_low_index: Optional[int]
    break_level: Optional[float]
    close: Optional[float]
    bars_used: int
    last_bar_timestamp: Any
    reasons: tuple[str, ...]


def _get(candle: Any, key: str) -> float:
    raw = candle.get(key) if isinstance(candle, dict) else getattr(candle, key)
    value = float(raw)
    if not isfinite(value):
        raise ValueError(f"Candle {key} must be finite.")
    return value


def _timestamp(candle: Any) -> Any:
    return candle.get("timestamp") if isinstance(candle, dict) else getattr(candle, "timestamp", None)


def _validate(candle: Any) -> tuple[float, float, float]:
    high = _get(candle, "high")
    low = _get(candle, "low")
    close = _get(candle, "close")
    if low > high or not low <= close <= high:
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


def _normalize_bias(market_bias: str) -> str:
    normalized = str(market_bias or "NEUTRAL").strip().upper()
    aliases = {
        "BULL": "BULLISH",
        "UP": "BULLISH",
        "UPTREND": "BULLISH",
        "BEAR": "BEARISH",
        "DOWN": "BEARISH",
        "DOWNTREND": "BEARISH",
    }
    normalized = aliases.get(normalized, normalized)
    if normalized not in {"BULLISH", "BEARISH", "NEUTRAL"}:
        raise ValueError("market_bias must be BULLISH, BEARISH, or NEUTRAL.")
    return normalized


class StructureEngine:
    """Identify confirmed fractal swings and close-confirmed structure breaks."""

    def __init__(self, config: Optional[StructureConfig] = None) -> None:
        self.config = config or StructureConfig()

    def evaluate(
        self,
        candles: Iterable[Any],
        *,
        market_bias: str = "NEUTRAL",
    ) -> StructureResult:
        source = list(candles)
        bias = _normalize_bias(market_bias)
        timestamp = _timestamp(source[-1]) if source else None
        minimum = self.config.left_bars + self.config.right_bars + 2
        if len(source) < minimum:
            return StructureResult(
                status="INSUFFICIENT_DATA",
                direction="UNKNOWN",
                event="UNKNOWN",
                market_bias=bias,
                swing_high=None,
                swing_low=None,
                swing_high_index=None,
                swing_low_index=None,
                break_level=None,
                close=None,
                bars_used=len(source),
                last_bar_timestamp=timestamp,
                reasons=(f"Need at least {minimum} candles for confirmed pivots and a close-cross check; received {len(source)}.",),
            )

        rows = [_validate(candle) for candle in source]
        start = max(0, len(rows) - self.config.max_scan_bars)
        left = self.config.left_bars
        right = self.config.right_bars
        latest_high = None
        latest_low = None

        first_pivot = max(start + left, left)
        last_pivot_exclusive = len(rows) - right
        for pivot_index in range(first_pivot, last_pivot_exclusive):
            candidate_high, candidate_low, _ = rows[pivot_index]
            left_rows = rows[pivot_index - left:pivot_index]
            right_rows = rows[pivot_index + 1:pivot_index + right + 1]
            neighbors = left_rows + right_rows
            if all(candidate_high > neighbor[0] for neighbor in neighbors):
                latest_high = (pivot_index, candidate_high)
            if all(candidate_low < neighbor[1] for neighbor in neighbors):
                latest_low = (pivot_index, candidate_low)

        previous_close = rows[-2][2]
        current_close = rows[-1][2]
        direction = "NONE"
        event = "NONE"
        break_level = None
        reasons = []

        broke_up = (
            latest_high is not None
            and previous_close <= latest_high[1]
            and current_close > latest_high[1]
        )
        broke_down = (
            latest_low is not None
            and previous_close >= latest_low[1]
            and current_close < latest_low[1]
        )

        if broke_up and broke_down:
            direction = "AMBIGUOUS"
            event = "AMBIGUOUS_BREAK"
            reasons.append("Both structure boundaries appear crossed; directional classification is withheld.")
        elif broke_up:
            direction = "UP"
            break_level = latest_high[1]
            event = "BOS_UP" if bias == "BULLISH" else "CHOCH_UP" if bias == "BEARISH" else "BREAK_UP"
            reasons.append(f"Latest close crossed above confirmed swing high {break_level:.6g}.")
        elif broke_down:
            direction = "DOWN"
            break_level = latest_low[1]
            event = "BOS_DOWN" if bias == "BEARISH" else "CHOCH_DOWN" if bias == "BULLISH" else "BREAK_DOWN"
            reasons.append(f"Latest close crossed below confirmed swing low {break_level:.6g}.")
        else:
            reasons.append("No close-confirmed break of the latest confirmed swing levels.")

        if latest_high is None:
            reasons.append("No confirmed swing high found in the scan window.")
        if latest_low is None:
            reasons.append("No confirmed swing low found in the scan window.")

        return StructureResult(
            status="READY",
            direction=direction,
            event=event,
            market_bias=bias,
            swing_high=latest_high[1] if latest_high else None,
            swing_low=latest_low[1] if latest_low else None,
            swing_high_index=latest_high[0] if latest_high else None,
            swing_low_index=latest_low[0] if latest_low else None,
            break_level=break_level,
            close=current_close,
            bars_used=len(source),
            last_bar_timestamp=timestamp,
            reasons=tuple(reasons),
        )

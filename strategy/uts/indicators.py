"""
UTS Core V1.0 — deterministic technical indicators.

This module is intentionally independent from broker, UI, and execution code.
Input candles must be ordered oldest-to-newest and must contain CLOSED candles
only. The caller is responsible for excluding the currently forming candle.
"""
from __future__ import annotations

from datetime import date, datetime
from math import isfinite
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


def _value(candle: Any, key: str) -> float:
    raw = candle.get(key) if isinstance(candle, dict) else getattr(candle, key)
    value = float(raw)
    if not isfinite(value):
        raise ValueError(f"Candle {key} must be finite.")
    return value


def _ohlcv(candles: Iterable[Any]) -> List[Tuple[float, float, float, float, float, Any]]:
    rows = []
    for candle in candles:
        high = _value(candle, "high")
        low = _value(candle, "low")
        close = _value(candle, "close")
        open_price = _value(candle, "open")
        volume = _value(candle, "volume")
        if low > high or not low <= close <= high or not low <= open_price <= high:
            raise ValueError("Invalid OHLC candle: prices must satisfy low <= open/close <= high.")
        if volume < 0:
            raise ValueError("Candle volume cannot be negative.")
        timestamp = candle.get("timestamp") if isinstance(candle, dict) else getattr(candle, "timestamp", None)
        rows.append((open_price, high, low, close, volume, timestamp))
    return rows


def _period(period: int) -> int:
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise ValueError("period must be a positive integer.")
    return period


def ema(values: Sequence[float], period: int) -> List[Optional[float]]:
    """EMA seeded with the first period's SMA; earlier values are None."""
    period = _period(period)
    data = [float(value) for value in values]
    if any(not isfinite(value) for value in data):
        raise ValueError("EMA input values must be finite.")
    result: List[Optional[float]] = [None] * len(data)
    if len(data) < period:
        return result
    current = sum(data[:period]) / period
    result[period - 1] = current
    alpha = 2.0 / (period + 1.0)
    for index in range(period, len(data)):
        current = alpha * data[index] + (1.0 - alpha) * current
        result[index] = current
    return result


def atr(candles: Iterable[Any], period: int = 14) -> List[Optional[float]]:
    """Wilder ATR. The first true range is high-low."""
    period = _period(period)
    rows = _ohlcv(candles)
    tr: List[float] = []
    previous_close: Optional[float] = None
    for _, high, low, close, _, _ in rows:
        tr.append(high - low if previous_close is None else max(
            high - low, abs(high - previous_close), abs(low - previous_close)
        ))
        previous_close = close
    result: List[Optional[float]] = [None] * len(rows)
    if len(tr) < period:
        return result
    current = sum(tr[:period]) / period
    result[period - 1] = current
    for index in range(period, len(tr)):
        current = ((period - 1) * current + tr[index]) / period
        result[index] = current
    return result


def rsi(values: Sequence[float], period: int = 14) -> List[Optional[float]]:
    """Wilder RSI, with the first value available after period price changes."""
    period = _period(period)
    data = [float(value) for value in values]
    if any(not isfinite(value) for value in data):
        raise ValueError("RSI input values must be finite.")
    result: List[Optional[float]] = [None] * len(data)
    if len(data) <= period:
        return result
    gains, losses = [], []
    for index in range(1, len(data)):
        change = data[index] - data[index - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    def value(gain: float, loss: float) -> float:
        if loss == 0:
            return 100.0 if gain > 0 else 50.0
        if gain == 0:
            return 0.0
        rs = gain / loss
        return 100.0 - (100.0 / (1.0 + rs))

    result[period] = value(avg_gain, avg_loss)
    for index in range(period + 1, len(data)):
        change_index = index - 1
        avg_gain = ((period - 1) * avg_gain + gains[change_index]) / period
        avg_loss = ((period - 1) * avg_loss + losses[change_index]) / period
        result[index] = value(avg_gain, avg_loss)
    return result


def adx(candles: Iterable[Any], period: int = 14) -> List[Optional[float]]:
    """Wilder ADX using smoothed directional movement and true range."""
    period = _period(period)
    rows = _ohlcv(candles)
    count = len(rows)
    result: List[Optional[float]] = [None] * count
    if count < (2 * period):
        return result

    true_ranges: List[float] = []
    plus_dm: List[float] = []
    minus_dm: List[float] = []
    for index, (_, high, low, close, _, _) in enumerate(rows):
        if index == 0:
            true_ranges.append(high - low)
            plus_dm.append(0.0)
            minus_dm.append(0.0)
            continue
        prev_close = rows[index - 1][3]
        prev_high = rows[index - 1][1]
        prev_low = rows[index - 1][2]
        up_move = high - prev_high
        down_move = prev_low - low
        plus_dm.append(up_move if up_move > down_move and up_move > 0 else 0.0)
        minus_dm.append(down_move if down_move > up_move and down_move > 0 else 0.0)
        true_ranges.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))

    tr_s = sum(true_ranges[1:period + 1])
    plus_s = sum(plus_dm[1:period + 1])
    minus_s = sum(minus_dm[1:period + 1])
    dx_values: List[Tuple[int, float]] = []

    for index in range(period, count):
        if index > period:
            tr_s = tr_s - (tr_s / period) + true_ranges[index]
            plus_s = plus_s - (plus_s / period) + plus_dm[index]
            minus_s = minus_s - (minus_s / period) + minus_dm[index]
        if tr_s <= 0:
            dx = 0.0
        else:
            plus_di = 100.0 * plus_s / tr_s
            minus_di = 100.0 * minus_s / tr_s
            denominator = plus_di + minus_di
            dx = 0.0 if denominator <= 0 else 100.0 * abs(plus_di - minus_di) / denominator
        dx_values.append((index, dx))

    if len(dx_values) < period:
        return result
    current = sum(value for _, value in dx_values[:period]) / period
    result[dx_values[period - 1][0]] = current
    for offset in range(period, len(dx_values)):
        current = ((period - 1) * current + dx_values[offset][1]) / period
        result[dx_values[offset][0]] = current
    return result


def session_vwap(candles: Iterable[Any]) -> List[Optional[float]]:
    """Session VWAP from HLC3, resetting when the candle's date changes."""
    rows = _ohlcv(candles)
    result: List[Optional[float]] = []
    active_session = None
    cumulative_pv = 0.0
    cumulative_volume = 0.0
    for _, high, low, close, volume, timestamp in rows:
        session = timestamp.date() if isinstance(timestamp, datetime) else timestamp
        if isinstance(session, datetime):
            session = session.date()
        if isinstance(session, date):
            pass
        elif session is None:
            # No timestamp: keep one continuous session; do not guess a reset.
            session = active_session if active_session is not None else "UNSPECIFIED"
        if active_session is None or session != active_session:
            active_session = session
            cumulative_pv = 0.0
            cumulative_volume = 0.0
        typical_price = (high + low + close) / 3.0
        cumulative_pv += typical_price * volume
        cumulative_volume += volume
        result.append(cumulative_pv / cumulative_volume if cumulative_volume > 0 else None)
    return result


def calculate_indicator_snapshot(
    candles: Iterable[Any],
    ema_periods: Tuple[int, ...] = (20, 50, 200),
    atr_period: int = 14,
    rsi_period: int = 14,
    adx_period: int = 14,
) -> Dict[str, Optional[float]]:
    """Return latest values; insufficient history is represented by None."""
    source = list(candles)
    rows = _ohlcv(source)
    closes = [row[3] for row in rows]
    output: Dict[str, Optional[float]] = {
        "close": closes[-1] if closes else None,
        "atr": atr(source, atr_period)[-1] if rows else None,
        "rsi": rsi(closes, rsi_period)[-1] if rows else None,
        "adx": adx(source, adx_period)[-1] if rows else None,
        "vwap": session_vwap(source)[-1] if rows else None,\n        "volume_sma_20": volume_sma(source, 20)[-1] if rows else None,
    }
    for period in ema_periods:
        output[f"ema_{period}"] = ema(closes, period)[-1] if rows else None
    return output



def volume_sma(candles: Iterable[Any], period: int = 20) -> List[Optional[float]]:
    """Simple moving average of candle volume, aligned to the input candles."""
    period = _period(period)
    rows = _ohlcv(candles)
    volumes = [row[4] for row in rows]
    result: List[Optional[float]] = [None] * len(volumes)
    running = 0.0
    for index, volume in enumerate(volumes):
        running += volume
        if index >= period:
            running -= volumes[index - period]
        if index >= period - 1:
            result[index] = running / period
    return result

"""
UTS Market Data Adapter — read-only bridge to the existing MarketDataManager.

The adapter never changes provider routing. Each timeframe must declare its
fetch method, interval, lookback period, and minimum closed-candle count.
Only timestamped, validated, chronologically ordered CLOSED candles are passed
to UTS engines. Unknown timestamp semantics fail closed.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class UTSMarketDataRequest:
    interval: str
    period: str
    fetch_method: str = "get_ohlcv"
    min_candles: int = 200
    timestamp_type: Optional[str] = None
    timezone_name: Optional[str] = None

    def __post_init__(self) -> None:
        interval = str(self.interval or "").strip().lower()
        period = str(self.period or "").strip().lower()
        method = str(self.fetch_method or "").strip()
        stamp_type = str(self.timestamp_type or "").strip().lower() or None
        timezone_name = str(self.timezone_name or "").strip() or None
        if not interval or not period:
            raise ValueError("interval and period must be explicitly supplied.")
        if method not in {"get_ohlcv", "get_historical", "get_intraday"}:
            raise ValueError("fetch_method must be get_ohlcv, get_historical, or get_intraday.")
        if isinstance(self.min_candles, bool) or not isinstance(self.min_candles, int) or self.min_candles < 1:
            raise ValueError("min_candles must be a positive integer.")
        if stamp_type not in {None, "open", "close"}:
            raise ValueError("timestamp_type must be open, close, or None.")
        if timezone_name:
            try:
                ZoneInfo(timezone_name)
            except ZoneInfoNotFoundError:
                raise ValueError(f"Unknown timezone_name: {timezone_name}") from None
        object.__setattr__(self, "interval", interval)
        object.__setattr__(self, "period", period)
        object.__setattr__(self, "fetch_method", method)
        object.__setattr__(self, "timestamp_type", stamp_type)
        object.__setattr__(self, "timezone_name", timezone_name)


@dataclass(frozen=True)
class UTSMarketDataResult:
    status: str
    symbol: str
    required_timeframes: Tuple[str, ...]
    timeframe_candles: Dict[str, list]
    provenance: Dict[str, Dict[str, Any]]
    missing_timeframes: Tuple[str, ...]
    candle_counts: Dict[str, int]
    reasons: Tuple[str, ...]


class UTSMarketDataAdapter:
    """Fetch and validate caller-configured candles from a MarketDataManager."""

    _INTRADAY_MINUTES = {
        "1m": 1, "2m": 2, "3m": 3, "5m": 5, "10m": 10,
        "15m": 15, "30m": 30, "45m": 45,
        "1h": 60, "2h": 120, "3h": 180, "4h": 240,
    }

    def __init__(self, market_data_manager: Any) -> None:
        if market_data_manager is None:
            raise ValueError("An initialized MarketDataManager-compatible provider is required.")
        self.market_data_manager = market_data_manager

    @staticmethod
    def _raw_value(candle: Any, key: str) -> Any:
        return candle.get(key) if isinstance(candle, Mapping) else getattr(candle, key, None)

    @staticmethod
    def _provider_timezone(provider: str, request: UTSMarketDataRequest) -> Optional[str]:
        if request.timezone_name:
            return request.timezone_name
        normalized = str(provider or "").strip().lower()
        if "paytm" in normalized or "angelone" in normalized or "angel one" in normalized:
            # Existing Paytm and Angel providers normalize candle timestamps to naive IST.
            return "Asia/Kolkata"
        return None

    @classmethod
    def _parse_timestamp(
        cls,
        raw_timestamp: Any,
        *,
        provider: str,
        request: UTSMarketDataRequest,
    ) -> datetime:
        if isinstance(raw_timestamp, datetime):
            parsed = raw_timestamp
        elif isinstance(raw_timestamp, str):
            text = raw_timestamp.strip()
            if not text:
                raise ValueError("Candle timestamp is empty.")
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                raise ValueError("Candle timestamp string is not ISO-8601.") from None
        elif isinstance(raw_timestamp, (int, float)) and not isinstance(raw_timestamp, bool):
            if not isfinite(float(raw_timestamp)):
                raise ValueError("Candle timestamp must be finite.")
            parsed = datetime.fromtimestamp(float(raw_timestamp), tz=timezone.utc)
        else:
            raise ValueError("Candle timestamp is missing or has an unsupported type.")

        if parsed.tzinfo is None:
            tz_name = cls._provider_timezone(provider, request)
            if not tz_name:
                raise ValueError(
                    "Naive candle timestamp has no declared timezone; configure timezone_name explicitly."
                )
            parsed = parsed.replace(tzinfo=ZoneInfo(tz_name))
        return parsed.astimezone(timezone.utc)

    @staticmethod
    def _interval_duration(interval: str) -> timedelta:
        minutes = UTSMarketDataAdapter._INTRADAY_MINUTES.get(interval)
        if minutes is None:
            raise ValueError(
                f"Cannot verify a forming candle for interval {interval!r} from an open-time timestamp; "
                "use close timestamps or a supported intraday interval."
            )
        return timedelta(minutes=minutes)

    @classmethod
    def _normalize_candle(
        cls,
        candle: Any,
        *,
        provider: str,
        request: UTSMarketDataRequest,
    ) -> Dict[str, Any]:
        timestamp = cls._parse_timestamp(
            cls._raw_value(candle, "timestamp"),
            provider=provider,
            request=request,
        )
        values = {}
        for key in ("open", "high", "low", "close", "volume"):
            raw = cls._raw_value(candle, key)
            if isinstance(raw, bool):
                raise ValueError(f"Candle {key} must be numeric.")
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError):
                raise ValueError(f"Candle {key} is missing or non-numeric.") from None
            if not isfinite(value):
                raise ValueError(f"Candle {key} must be finite.")
            values[key] = value

        if min(values["open"], values["high"], values["low"], values["close"]) <= 0:
            raise ValueError("OHLC prices must be greater than zero.")
        if values["volume"] < 0:
            raise ValueError("Candle volume cannot be negative.")
        if (
            values["high"] < max(values["open"], values["close"], values["low"])
            or values["low"] > min(values["open"], values["close"], values["high"])
        ):
            raise ValueError("Invalid OHLC bounds.")

        return {"timestamp": timestamp, **values}

    @staticmethod
    def _extract_provenance(raw: Any) -> Dict[str, Any]:
        provenance = getattr(raw, "provenance", None)
        if isinstance(provenance, dict):
            return dict(provenance)
        if isinstance(raw, dict) and isinstance(raw.get("provenance"), dict):
            return dict(raw["provenance"])
        return {}

    @staticmethod
    def _extract_candles(raw: Any) -> list:
        if isinstance(raw, (list, tuple)):
            return list(raw)
        if isinstance(raw, dict) and isinstance(raw.get("candles"), (list, tuple)):
            return list(raw["candles"])
        return []

    def _fetch_one(
        self,
        symbol: str,
        timeframe: str,
        request: UTSMarketDataRequest,
        now_utc: datetime,
    ) -> tuple[list, Dict[str, Any], Optional[str]]:
        method = getattr(self.market_data_manager, request.fetch_method, None)
        if not callable(method):
            return [], {}, f"{timeframe}: MarketDataManager does not implement {request.fetch_method}."

        try:
            raw = method(symbol, interval=request.interval, period=request.period)
        except Exception as exc:
            return [], {}, f"{timeframe}: candle fetch failed ({type(exc).__name__})."

        provenance = self._extract_provenance(raw)
        provider = str(provenance.get("provider", "UNKNOWN"))
        declared_type = str(provenance.get("candle_timestamp_type") or "").strip().lower() or None
        timestamp_type = request.timestamp_type or declared_type
        if request.timestamp_type and declared_type and request.timestamp_type != declared_type:
            return [], provenance, (
                f"{timeframe}: configured timestamp_type conflicts with provider provenance."
            )
        if timestamp_type not in {"open", "close"}:
            return [], provenance, (
                f"{timeframe}: candle timestamp semantics are unknown; open or close must be explicitly verified."
            )

        raw_candles = self._extract_candles(raw)
        if not raw_candles:
            return [], provenance, f"{timeframe}: provider returned no OHLCV candles."

        normalized = []
        previous_timestamp = None
        try:
            for raw_candle in raw_candles:
                candle = self._normalize_candle(
                    raw_candle,
                    provider=provider,
                    request=request,
                )
                timestamp = candle["timestamp"]
                if previous_timestamp is not None and timestamp <= previous_timestamp:
                    raise ValueError("Candles are not strictly chronological or contain duplicate timestamps.")
                previous_timestamp = timestamp

                if timestamp_type == "open":
                    close_time = timestamp + self._interval_duration(request.interval)
                    if close_time > now_utc:
                        continue
                elif timestamp > now_utc:
                    continue
                normalized.append(candle)
        except (ValueError, OverflowError) as exc:
            return [], provenance, f"{timeframe}: candle validation failed ({exc})."

        if len(normalized) < request.min_candles:
            return normalized, provenance, (
                f"{timeframe}: only {len(normalized)} closed, valid candles available; "
                f"{request.min_candles} required."
            )
        provenance["provider"] = provider
        provenance["timestamp_type_used"] = timestamp_type
        provenance["raw_candle_count"] = len(raw_candles)
        provenance["closed_candle_count"] = len(normalized)
        return normalized, provenance, None

    def fetch(
        self,
        *,
        symbol: str,
        timeframe_requests: Mapping[str, UTSMarketDataRequest],
        required_timeframes: Sequence[str],
        now_dt: Optional[datetime] = None,
    ) -> UTSMarketDataResult:
        normalized_symbol = str(symbol or "").strip().upper()
        if not normalized_symbol:
            raise ValueError("symbol must be a non-empty string.")
        if not isinstance(timeframe_requests, Mapping):
            raise TypeError("timeframe_requests must map timeframe names to UTSMarketDataRequest.")
        required = tuple(str(value or "").strip().lower() for value in required_timeframes)
        if not required or any(not value for value in required):
            raise ValueError("At least one non-empty required timeframe is required.")
        if len(set(required)) != len(required):
            raise ValueError("Required timeframe names must be unique.")

        normalized_requests = {}
        for key, request in timeframe_requests.items():
            timeframe = str(key or "").strip().lower()
            if not timeframe:
                raise ValueError("Timeframe request keys must be non-empty.")
            if timeframe in normalized_requests:
                raise ValueError(f"Duplicate timeframe request after normalization: {timeframe}.")
            if not isinstance(request, UTSMarketDataRequest):
                raise TypeError(f"Request for {timeframe} must be UTSMarketDataRequest.")
            normalized_requests[timeframe] = request

        current = now_dt or datetime.now(timezone.utc)
        if current.tzinfo is None:
            raise ValueError("now_dt must be timezone-aware.")
        now_utc = current.astimezone(timezone.utc)

        candles_by_timeframe: Dict[str, list] = {}
        provenance_by_timeframe: Dict[str, Dict[str, Any]] = {}
        counts: Dict[str, int] = {}
        missing = []
        reasons = []

        for timeframe in required:
            request = normalized_requests.get(timeframe)
            if request is None:
                missing.append(timeframe)
                reasons.append(f"{timeframe}: no data request configuration was supplied.")
                continue
            candles, provenance, error = self._fetch_one(
                normalized_symbol,
                timeframe,
                request,
                now_utc,
            )
            candles_by_timeframe[timeframe] = candles
            provenance_by_timeframe[timeframe] = provenance
            counts[timeframe] = len(candles)
            if error:
                missing.append(timeframe)
                reasons.append(error)

        status = "READY" if not missing else "INCOMPLETE"
        return UTSMarketDataResult(
            status=status,
            symbol=normalized_symbol,
            required_timeframes=required,
            timeframe_candles=candles_by_timeframe,
            provenance=provenance_by_timeframe,
            missing_timeframes=tuple(missing),
            candle_counts=counts,
            reasons=tuple(reasons) if reasons else ("All required timeframes have validated closed candles.",),
        )

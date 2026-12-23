"""
UTS Market Readiness — bind closed-candle MarketDataManager data to final readiness.

The service composes the read-only UTSMarketDataAdapter with the existing
TradeReadinessEngine. It validates per-timeframe provider provenance and blocks
unexpected provider fallback by default. It never dispatches or reserves orders.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional, Tuple

from strategy.uts.market_data_adapter import (
    UTSMarketDataAdapter,
    UTSMarketDataRequest,
    UTSMarketDataResult,
)
from strategy.uts.trade_readiness import TradeReadinessResult


@dataclass(frozen=True)
class UTSMarketReadinessResult:
    status: str
    decision: str
    symbol: str
    entry_timeframe: str
    signal_id: Optional[str]
    market_data: Optional[UTSMarketDataResult]
    trade_readiness: Optional[TradeReadinessResult]
    provider_by_timeframe: Mapping[str, str]
    risk_approved: bool
    execution_eligible: bool
    reasons: Tuple[str, ...]


class UTSMarketReadinessEngine:
    """Run data validation, provenance policy, strategy, sizing, and risk gate."""

    def __init__(
        self,
        *,
        market_data_adapter: Any,
        trade_readiness_engine: Any,
    ) -> None:
        if market_data_adapter is None or not callable(getattr(market_data_adapter, "fetch", None)):
            raise ValueError("A UTSMarketDataAdapter-compatible fetcher is required.")
        if trade_readiness_engine is None or not callable(getattr(trade_readiness_engine, "evaluate", None)):
            raise ValueError("A TradeReadinessEngine-compatible evaluator is required.")
        self.market_data_adapter = market_data_adapter
        self.trade_readiness_engine = trade_readiness_engine

    @staticmethod
    def _normalize_timeframe(value: Any) -> str:
        normalized = str(value or "").strip().lower()
        if not normalized:
            raise ValueError("Timeframe names must be non-empty.")
        return normalized

    @classmethod
    def _normalize_provider_allowlist(
        cls,
        allowlist: Optional[Mapping[str, Sequence[str]]],
        required_timeframes: Tuple[str, ...],
    ) -> Optional[dict]:
        if allowlist is None:
            return None
        if not isinstance(allowlist, Mapping):
            raise TypeError("allowed_providers_by_timeframe must be a mapping.")
        normalized = {}
        for raw_key, raw_values in allowlist.items():
            timeframe = cls._normalize_timeframe(raw_key)
            if timeframe in normalized:
                raise ValueError(f"Duplicate provider allow-list timeframe: {timeframe}.")
            if isinstance(raw_values, str):
                values = (raw_values,)
            else:
                values = tuple(raw_values or ())
            providers = {
                str(value or "").strip().casefold()
                for value in values
                if str(value or "").strip()
            }
            if not providers:
                raise ValueError(f"Provider allow-list for {timeframe} must not be empty.")
            normalized[timeframe] = providers
        missing = tuple(value for value in required_timeframes if value not in normalized)
        if missing:
            raise ValueError(
                "Provider allow-list is missing required timeframe(s): " + ", ".join(missing) + "."
            )
        return normalized

    @staticmethod
    def _blocked(
        *,
        status: str,
        symbol: str,
        entry_timeframe: str,
        reason: str,
        market_data: Optional[UTSMarketDataResult] = None,
        providers: Optional[Mapping[str, str]] = None,
        trade_readiness: Optional[TradeReadinessResult] = None,
    ) -> UTSMarketReadinessResult:
        return UTSMarketReadinessResult(
            status=status,
            decision="NO_TRADE",
            symbol=symbol,
            entry_timeframe=entry_timeframe,
            signal_id=getattr(trade_readiness, "signal_id", None),
            market_data=market_data,
            trade_readiness=trade_readiness,
            provider_by_timeframe=dict(providers or {}),
            risk_approved=False,
            execution_eligible=False,
            reasons=(reason,),
        )

    @staticmethod
    def _validate_provenance(
        market_data: UTSMarketDataResult,
        required_timeframes: Tuple[str, ...],
        *,
        allow_fallback: bool,
        require_single_provider: bool,
        allowed_providers: Optional[Mapping[str, set]],
    ) -> tuple[dict, Optional[str]]:
        provenance_map = market_data.provenance
        providers = {}
        for timeframe in required_timeframes:
            metadata = provenance_map.get(timeframe) if isinstance(provenance_map, Mapping) else None
            if not isinstance(metadata, Mapping):
                return providers, f"{timeframe}: provider provenance is missing."
            provider = str(metadata.get("provider") or "").strip()
            if not provider or provider.casefold() == "unknown":
                return providers, f"{timeframe}: provider identity is missing or unknown."
            fallback_used = metadata.get("fallback_used")
            if not isinstance(fallback_used, bool):
                return providers, f"{timeframe}: fallback provenance flag is missing or invalid."
            if fallback_used and not allow_fallback:
                return providers, f"{timeframe}: provider fallback is disabled by UTS policy."
            timestamp_type = str(metadata.get("timestamp_type_used") or "").strip().lower()
            if timestamp_type not in {"open", "close"}:
                return providers, f"{timeframe}: verified candle timestamp semantics are missing."
            try:
                reported_count = int(metadata.get("closed_candle_count"))
                actual_count = int(market_data.candle_counts.get(timeframe, -1))
            except (TypeError, ValueError, AttributeError):
                return providers, f"{timeframe}: closed-candle provenance count is invalid."
            if reported_count <= 0 or reported_count != actual_count:
                return providers, f"{timeframe}: closed-candle provenance count does not match the validated data."
            normalized_provider = provider.casefold()
            if allowed_providers is not None and normalized_provider not in allowed_providers[timeframe]:
                return providers, f"{timeframe}: provider {provider!r} is not in the configured allow-list."
            providers[timeframe] = provider

        if require_single_provider and len({value.casefold() for value in providers.values()}) > 1:
            return providers, "Required timeframes came from different providers; mixed-source data is blocked."
        return providers, None

    def evaluate(
        self,
        *,
        symbol: str,
        timeframe_requests: Mapping[str, UTSMarketDataRequest],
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
        allowed_providers_by_timeframe: Optional[Mapping[str, Sequence[str]]] = None,
        allow_fallback: bool = False,
        require_single_provider: bool = True,
    ) -> UTSMarketReadinessResult:
        normalized_symbol = str(symbol or "").strip().upper()
        if not normalized_symbol:
            raise ValueError("symbol must be a non-empty string.")
        normalized_entry_timeframe = self._normalize_timeframe(entry_timeframe)
        required = tuple(self._normalize_timeframe(value) for value in required_timeframes)
        if not required or len(set(required)) != len(required):
            raise ValueError("required_timeframes must contain unique, non-empty values.")
        if normalized_entry_timeframe not in required:
            raise ValueError("entry_timeframe must be included in required_timeframes.")
        if not isinstance(allow_fallback, bool) or not isinstance(require_single_provider, bool):
            raise TypeError("allow_fallback and require_single_provider must be booleans.")

        normalized_allowlist = self._normalize_provider_allowlist(
            allowed_providers_by_timeframe,
            required,
        )

        market_data = self.market_data_adapter.fetch(
            symbol=normalized_symbol,
            timeframe_requests=timeframe_requests,
            required_timeframes=required,
            now_dt=now_dt,
        )
        if getattr(market_data, "status", None) != "READY":
            return self._blocked(
                status="INCOMPLETE",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason="Market data is incomplete; strategy, sizing, and risk validation were skipped. "
                + " ".join(getattr(market_data, "reasons", ()) or ()),
                market_data=market_data,
            )

        providers, provenance_error = self._validate_provenance(
            market_data,
            required,
            allow_fallback=allow_fallback,
            require_single_provider=require_single_provider,
            allowed_providers=normalized_allowlist,
        )
        if provenance_error:
            return self._blocked(
                status="REJECTED",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason=provenance_error,
                market_data=market_data,
                providers=providers,
            )

        try:
            readiness = self.trade_readiness_engine.evaluate(
                symbol=normalized_symbol,
                timeframe_candles=market_data.timeframe_candles,
                required_timeframes=required,
                entry_timeframe=normalized_entry_timeframe,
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
                entry_timeframe=normalized_entry_timeframe,
                reason=f"Trade readiness failed closed: {type(exc).__name__}.",
                market_data=market_data,
                providers=providers,
            )

        status = str(getattr(readiness, "status", "REJECTED")).upper()
        decision = str(getattr(readiness, "decision", "NO_TRADE")).upper()
        risk_approved = bool(getattr(readiness, "risk_approved", False))
        execution_eligible = bool(getattr(readiness, "execution_eligible", False))
        if (
            status != "APPROVED"
            or decision not in {"BUY", "SELL"}
            or not risk_approved
            or execution_eligible
        ):
            return self._blocked(
                status="REJECTED" if execution_eligible else (status if status in {"INCOMPLETE", "REJECTED"} else "NO_TRADE"),
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason="TradeReadinessEngine did not return a valid non-executing risk approval.",
                market_data=market_data,
                providers=providers,
                trade_readiness=readiness,
            )

        return UTSMarketReadinessResult(
            status="APPROVED",
            decision=decision,
            symbol=normalized_symbol,
            entry_timeframe=normalized_entry_timeframe,
            signal_id=getattr(readiness, "signal_id", None),
            market_data=market_data,
            trade_readiness=readiness,
            provider_by_timeframe=dict(providers),
            risk_approved=True,
            execution_eligible=False,
            reasons=tuple(getattr(market_data, "reasons", ()) or ())
            + tuple(getattr(readiness, "reasons", ()) or ())
            + ("UTS market-data and trade-readiness checks passed; no order was dispatched or reserved.",),
        )

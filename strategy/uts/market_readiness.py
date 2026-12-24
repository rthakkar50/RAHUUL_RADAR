"""
UTS Market Readiness — validated MarketDataManager data to risk readiness.

The service composes the read-only UTSMarketDataAdapter with the existing
TradeReadinessEngine. Provider provenance, closed-candle counts, verified
timestamp semantics, trade-plan geometry, sizing, and LiveRiskEngine approval
are checked before reporting APPROVED.

This is a non-executing readiness gate. It never submits, reserves, modifies,
or cancels broker orders.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional, Tuple

from strategy.uts.market_data_adapter import (
    UTSMarketDataAdapter,
    UTSMarketDataResult,
)
from strategy.uts.position_sizing_engine import PositionSizingResult
from strategy.uts.risk_gate import UTSRiskGateResult
from strategy.uts.trade_plan_engine import TradePlanResult
from strategy.uts.trade_readiness import TradeReadinessEngine, TradeReadinessResult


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
    """Run closed-candle validation, strategy, 0.50% sizing, and risk approval."""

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
                try:
                    values = tuple(raw_values or ())
                except TypeError:
                    raise ValueError(f"Provider allow-list for {timeframe} must be a sequence.") from None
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
        extra_reasons: Sequence[str] = (),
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
            reasons=(reason,) + tuple(str(item) for item in extra_reasons),
        )

    @staticmethod
    def _validate_market_data(
        result: Any,
        *,
        symbol: str,
        required_timeframes: Tuple[str, ...],
        allow_fallback: bool,
        allowed_providers: Optional[Mapping[str, set]],
        require_single_provider: bool,
    ) -> tuple[dict, Optional[str]]:
        if not isinstance(result, UTSMarketDataResult):
            return {}, "Market data adapter returned an unexpected result type."
        if result.status != "READY":
            return {}, "Market data is not READY; strategy, sizing, and risk validation were skipped."
        if result.symbol != symbol:
            return {}, "Market data symbol does not match the requested symbol."
        if tuple(result.required_timeframes) != required_timeframes:
            return {}, "Market data timeframe set/order does not match the requested timeframe set."
        if result.missing_timeframes:
            return {}, "Market data reports missing required timeframes despite READY status."
        if not isinstance(result.timeframe_candles, dict):
            return {}, "Market data timeframe candles are malformed."
        if not isinstance(result.candle_counts, dict) or not isinstance(result.provenance, dict):
            return {}, "Market data counts or provenance metadata are malformed."

        providers = {}
        for timeframe in required_timeframes:
            candles = result.timeframe_candles.get(timeframe)
            if not isinstance(candles, (list, tuple)) or not candles:
                return providers, f"{timeframe}: READY market data contains no validated candles."
            count = result.candle_counts.get(timeframe)
            if isinstance(count, bool) or not isinstance(count, int) or count != len(candles):
                return providers, f"{timeframe}: candle count does not match the validated candle list."

            metadata = result.provenance.get(timeframe)
            if not isinstance(metadata, dict):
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
            closed_count = metadata.get("closed_candle_count")
            if isinstance(closed_count, bool) or not isinstance(closed_count, int) or closed_count != count:
                return providers, f"{timeframe}: closed-candle provenance count does not match validated data."
            raw_count = metadata.get("raw_candle_count")
            if isinstance(raw_count, bool) or not isinstance(raw_count, int) or raw_count < closed_count:
                return providers, f"{timeframe}: raw-candle provenance count is invalid."

            normalized_provider = provider.casefold()
            if allowed_providers is not None and normalized_provider not in allowed_providers[timeframe]:
                return providers, f"{timeframe}: provider {provider!r} is not in the configured allow-list."
            providers[timeframe] = provider

        if require_single_provider and len({value.casefold() for value in providers.values()}) > 1:
            return providers, "Required timeframes came from different providers; mixed-source data is blocked."
        return providers, None

    @staticmethod
    def _validate_readiness(
        result: Any,
        *,
        symbol: str,
        entry_timeframe: str,
        expected_account_id: str,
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
        if (
            not isinstance(plan, TradePlanResult)
            or plan.status != "READY"
            or plan.decision != result.decision
            or plan.symbol != symbol
            or plan.entry_timeframe != entry_timeframe
            or plan.execution_eligible is not False
            or plan.risk_approved is not False
        ):
            return "APPROVED readiness is missing a matching non-executing READY trade plan."
        if (
            not isinstance(sizing, PositionSizingResult)
            or sizing.status != "READY"
            or sizing.decision != result.decision
            or sizing.symbol != symbol
            or sizing.entry_timeframe != entry_timeframe
            or sizing.execution_eligible is not False
            or sizing.risk_approved is not False
        ):
            return "APPROVED readiness is missing matching non-executing position sizing."

        if sizing.account_id != expected_account_id:
            return "Position sizing account identity does not match the requested account."
        if (
            isinstance(sizing.quantity, bool)
            or not isinstance(sizing.quantity, int)
            or sizing.quantity <= 0
            or isinstance(sizing.quantity_step, bool)
            or not isinstance(sizing.quantity_step, int)
            or sizing.quantity_step <= 0
            or sizing.quantity % sizing.quantity_step != 0
        ):
            return "Position sizing quantity is invalid or not aligned to the instrument quantity step."

        if not isinstance(gate, UTSRiskGateResult):
            return "APPROVED readiness is missing a typed LiveRiskEngine gate result."
        approved_quantity = gate.approved_quantity
        if (
            gate.status != "APPROVED"
            or gate.decision != result.decision
            or gate.symbol != symbol
            or gate.account_id != expected_account_id
            or gate.risk_approved is not True
            or gate.execution_eligible is not False
            or gate.requested_quantity != sizing.quantity
            or gate.quantity_step != sizing.quantity_step
            or isinstance(approved_quantity, bool)
            or not isinstance(approved_quantity, int)
            or approved_quantity <= 0
            or approved_quantity > sizing.quantity
            or approved_quantity % sizing.quantity_step != 0
        ):
            return "APPROVED readiness is missing a valid non-executing LiveRiskEngine quantity approval."
        return None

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
        require_single_provider: bool = False,
    ) -> UTSMarketReadinessResult:
        normalized_symbol = str(symbol or "").strip().upper()
        if not normalized_symbol:
            raise ValueError("symbol must be non-empty.")
        normalized_entry_timeframe = self._normalize_timeframe(entry_timeframe)
        if isinstance(required_timeframes, (str, bytes)):
            raise TypeError("required_timeframes must be a sequence of timeframe names.")
        required = tuple(self._normalize_timeframe(value) for value in required_timeframes)
        if not required or len(set(required)) != len(required):
            raise ValueError("required_timeframes must contain unique, non-empty values.")
        if normalized_entry_timeframe not in required:
            raise ValueError("entry_timeframe must be included in required_timeframes.")
        if not isinstance(allow_fallback, bool) or not isinstance(require_single_provider, bool):
            raise TypeError("allow_fallback and require_single_provider must be booleans.")
        if not expected_account_id or not str(expected_account_id).strip():
            return self._blocked(
                status="REJECTED",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason="Canonical account identity is required before UTS readiness evaluation.",
            )

        normalized_allowlist = self._normalize_provider_allowlist(
            allowed_providers_by_timeframe,
            required,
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
                entry_timeframe=normalized_entry_timeframe,
                reason=f"Market data fetch failed closed: {type(exc).__name__}.",
            )

        providers, data_error = self._validate_market_data(
            market_data,
            symbol=normalized_symbol,
            required_timeframes=required,
            allow_fallback=allow_fallback,
            allowed_providers=normalized_allowlist,
            require_single_provider=require_single_provider,
        )
        if data_error:
            data_status = str(getattr(market_data, "status", "INCOMPLETE")).upper()
            status = "INCOMPLETE" if data_status == "INCOMPLETE" else "REJECTED"
            return self._blocked(
                status=status,
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason=data_error,
                market_data=market_data if isinstance(market_data, UTSMarketDataResult) else None,
                providers=providers,
                extra_reasons=tuple(getattr(market_data, "reasons", ()) or ()),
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

        readiness_error = self._validate_readiness(
            readiness,
            symbol=normalized_symbol,
            entry_timeframe=normalized_entry_timeframe,
            expected_account_id=str(expected_account_id).strip(),
        )
        if readiness_error:
            return self._blocked(
                status="REJECTED",
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason=readiness_error,
                market_data=market_data,
                providers=providers,
                trade_readiness=readiness if isinstance(readiness, TradeReadinessResult) else None,
                extra_reasons=tuple(getattr(readiness, "reasons", ()) or ()),
            )

        if readiness.status != "APPROVED":
            readiness_status = str(readiness.status).upper()
            status = readiness_status if readiness_status in {"INCOMPLETE", "REJECTED"} else "NO_TRADE"
            return self._blocked(
                status=status,
                symbol=normalized_symbol,
                entry_timeframe=normalized_entry_timeframe,
                reason="Market data was validated, but the UTS readiness pipeline did not approve a directional trade.",
                market_data=market_data,
                providers=providers,
                trade_readiness=readiness,
                extra_reasons=tuple(readiness.reasons),
            )

        return UTSMarketReadinessResult(
            status="APPROVED",
            decision=readiness.decision,
            symbol=normalized_symbol,
            entry_timeframe=normalized_entry_timeframe,
            signal_id=readiness.signal_id,
            market_data=market_data,
            trade_readiness=readiness,
            provider_by_timeframe=dict(providers),
            risk_approved=True,
            execution_eligible=False,
            reasons=tuple(market_data.reasons)
            + tuple(readiness.reasons)
            + ("UTS market-data and trade-readiness checks passed; no order was dispatched or reserved.",),
        )


class UTSProfiledMarketReadinessEngine(UTSMarketReadinessEngine):
    """Fail-closed profile-aware entry point; no broker dispatch is enabled."""

    def evaluate(self, **kwargs: Any) -> UTSMarketReadinessResult:
        """Block inherited raw evaluation on the profile-aware public entry point."""
        symbol = str(kwargs.get("symbol") or "").strip().upper()
        entry = str(kwargs.get("entry_timeframe") or "unknown").strip().lower()
        return self._blocked(
            status="REJECTED", symbol=symbol, entry_timeframe=entry,
            reason="Raw readiness evaluation is disabled on the profiled engine; use evaluate_profiled.",
        )

    def evaluate_profiled(
        self, *, market_id: str, trading_style: str, provider: str,
        contract: Any = None, timestamp_contract_overrides: Optional[Mapping[str, str]] = None,
        **readiness_args: Any,
    ) -> UTSMarketReadinessResult:
        from strategy.uts.market_profiles import InstrumentContractSpec, UTSMarketProfileRegistry

        symbol = str(readiness_args.get("symbol") or "").strip().upper()
        if not symbol:
            raise ValueError("symbol must be non-empty.")
        now_dt = readiness_args.get("now_dt")
        if now_dt is not None and (not isinstance(now_dt, datetime) or now_dt.tzinfo is None or now_dt.utcoffset() is None):
            raise ValueError("now_dt must be a timezone-aware datetime.")
        try:
            style = UTSMarketProfileRegistry.get_timeframe_profile(trading_style)
            market = UTSMarketProfileRegistry.get_market_profile(market_id)
        except (KeyError, ValueError):
            return self._blocked(status="REJECTED", symbol=symbol, entry_timeframe="unknown",
                                 reason="Unsupported or invalid UTS market profile or trading style.")
        entry = style.entry_timeframe
        if contract is not None:
            fields = ("symbol", "market_id", "exchange_segment", "instrument_type", "instrument_token", "product", "source")
            if not isinstance(contract, InstrumentContractSpec) or any(not isinstance(getattr(contract, k), str) for k in fields):
                return self._blocked(status="REJECTED", symbol=symbol, entry_timeframe=entry,
                                     reason="A well-formed typed authoritative instrument contract is required.")
            if contract.expiry is not None and not isinstance(contract.expiry, str):
                return self._blocked(status="REJECTED", symbol=symbol, entry_timeframe=entry, reason="Malformed contract expiry.")
            if contract.symbol.strip().upper() != symbol:
                return self._blocked(status="REJECTED", symbol=symbol, entry_timeframe=entry, reason="Contract symbol mismatch.")
        compatibility = UTSMarketProfileRegistry.assess_compatibility(
            market_id=market.market_id, trading_style=style.style, provider=provider,
            contract=contract, now_dt=now_dt,
        )
        if compatibility.status != "RISK_GATE_ELIGIBLE":
            return self._blocked(status="INCOMPLETE" if compatibility.status == "INCOMPLETE" else "REJECTED",
                symbol=symbol, entry_timeframe=entry, reason="Market profile blocked trade readiness.",
                extra_reasons=compatibility.reasons)
        assert isinstance(contract, InstrumentContractSpec)
        for key, expected in (("point_value_per_quantity_unit", contract.point_value_per_quantity_unit),
                              ("quantity_step", contract.quantity_step), ("product", contract.product.strip().upper())):
            supplied = readiness_args.get(key, expected)
            if key == "product":
                valid = isinstance(supplied, str) and supplied.strip().upper() == expected
            elif key == "quantity_step":
                valid = type(supplied) is int and supplied == expected
            else:
                valid = not isinstance(supplied, bool) and isinstance(supplied, (int, float)) and supplied == expected
            if not valid:
                return self._blocked(status="REJECTED", symbol=symbol, entry_timeframe=entry,
                                     reason=f"{key} does not match the verified instrument contract.")
            readiness_args[key] = expected
        try:
            requests = UTSMarketProfileRegistry.build_timeframe_requests(
                market_id=market.market_id, trading_style=style.style, provider=provider,
                timestamp_contract_overrides=timestamp_contract_overrides)
        except (KeyError, TypeError, ValueError) as exc:
            return self._blocked(status="REJECTED", symbol=symbol, entry_timeframe=entry,
                                 reason=f"Invalid timeframe configuration: {exc}")
        protected = {"timeframe_requests", "required_timeframes", "entry_timeframe",
                     "allowed_providers_by_timeframe", "allow_fallback", "require_single_provider"}
        if protected.intersection(readiness_args):
            return self._blocked(status="REJECTED", symbol=symbol, entry_timeframe=entry,
                                 reason="Caller cannot override protected market-profile policy.")
        return super().evaluate(
            timeframe_requests=requests, required_timeframes=style.required_timeframes,
            entry_timeframe=entry,
            allowed_providers_by_timeframe={tf: (compatibility.provider,) for tf in style.required_timeframes},
            allow_fallback=False, require_single_provider=True, **readiness_args)

"""
UTS Market Profiles — explicit market, provider, timeframe, and contract policy.

Profiles describe existing repository capabilities. They do not enable order
dispatch. Derivative, commodity, currency, and spot-FX contract metadata must
come from a current authoritative broker/exchange instrument master; UTS never
guesses lot size, point value, tick size, token, expiry, or timestamp semantics.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any, Mapping, Optional, Tuple

from strategy.uts.market_data_adapter import UTSMarketDataRequest


@dataclass(frozen=True)
class UTSMarketProfile:
    market_id: str
    label: str
    asset_class: str
    exchange_segments: Tuple[str, ...]
    instrument_types: Tuple[str, ...]
    data_providers: Tuple[str, ...]
    signal_analysis_supported: bool
    risk_gate_supported: bool
    broker_order_route_supported: bool
    allowed_products: Tuple[str, ...]
    requires_expiry: bool
    notes: Tuple[str, ...]


@dataclass(frozen=True)
class UTSTimeframeProfile:
    style: str
    required_timeframes: Tuple[str, ...]
    entry_timeframe: str
    min_candles: int
    periods_by_provider: Mapping[str, Mapping[str, str]]
    verified_timestamp_types: Mapping[str, Mapping[str, str]]
    notes: Tuple[str, ...] = ()


@dataclass(frozen=True)
class InstrumentContractSpec:
    """Instrument metadata copied from a current broker/exchange master record."""

    symbol: str
    market_id: str
    exchange_segment: str
    instrument_type: str
    instrument_token: str
    lot_size: int
    quantity_step: int
    point_value_per_quantity_unit: float
    tick_size: float
    product: str
    source: str
    retrieved_at: datetime
    expiry: Optional[str] = None


@dataclass(frozen=True)
class UTSMarketCompatibilityResult:
    status: str
    market_id: str
    trading_style: str
    provider: Optional[str]
    signal_analysis_supported: bool
    risk_gate_supported: bool
    broker_order_route_supported: bool
    timeframe_profile: Optional[UTSTimeframeProfile]
    contract_spec_valid: bool
    reasons: Tuple[str, ...]


class UTSMarketProfileRegistry:
    """Resolve explicit market IDs and build validated provider/timeframe requests."""

    MINIMUM_TREND_CANDLES = 200
    CONTRACT_METADATA_MAX_AGE = timedelta(hours=24)
    CONTRACT_METADATA_SOURCES = frozenset({
        "BROKER_INSTRUMENT_MASTER",
        "EXCHANGE_CONTRACT_MASTER",
    })

    _PROFILES: Mapping[str, UTSMarketProfile] = {
        "NSE_CASH": UTSMarketProfile(
            market_id="NSE_CASH",
            label="NSE Cash Equity",
            asset_class="EQUITY",
            exchange_segments=("NSE",),
            instrument_types=("EQUITY",),
            data_providers=("PaytmMoney", "AngelOne"),
            signal_analysis_supported=True,
            risk_gate_supported=True,
            broker_order_route_supported=True,
            allowed_products=("I", "C"),
            requires_expiry=False,
            notes=(
                "Paytm Money and Angel One market-data routes exist in MarketDataManager.",
                "Paytm order adapter currently accepts NSE/BSE only and products I/C.",
                "An instrument-master contract record is mandatory before risk sizing.",
            ),
        ),
        "BSE_CASH": UTSMarketProfile(
            market_id="BSE_CASH",
            label="BSE Cash Equity",
            asset_class="EQUITY",
            exchange_segments=("BSE",),
            instrument_types=("EQUITY",),
            data_providers=("YahooFinance",),
            signal_analysis_supported=True,
            risk_gate_supported=True,
            broker_order_route_supported=True,
            allowed_products=("I", "C"),
            requires_expiry=False,
            notes=(
                "MarketDataManager routes .BO intraday candles directly to Yahoo Finance.",
                "Yahoo timestamp semantics are marked open only for 5m/15m in the current manager wrapper.",
                "Paytm order adapter accepts BSE; actual broker instrument resolution remains mandatory.",
            ),
        ),
        "NSE_INDEX": UTSMarketProfile(
            market_id="NSE_INDEX",
            label="NSE Index Reference",
            asset_class="INDEX",
            exchange_segments=("NSE",),
            instrument_types=("INDEX",),
            data_providers=("PaytmMoney", "AngelOne"),
            signal_analysis_supported=True,
            risk_gate_supported=False,
            broker_order_route_supported=False,
            allowed_products=(),
            requires_expiry=False,
            notes=(
                "NIFTY/BANKNIFTY index data can be used for market-bias analysis.",
                "An index itself is not treated as a directly orderable instrument.",
                "Trade an explicitly resolved futures/options contract through its own market profile.",
            ),
        ),
        "NSE_FNO": UTSMarketProfile(
            market_id="NSE_FNO",
            label="NSE Futures & Options",
            asset_class="DERIVATIVE",
            exchange_segments=("NFO",),
            instrument_types=("FUTURE", "OPTION"),
            data_providers=("AngelOne",),
            signal_analysis_supported=True,
            risk_gate_supported=False,
            broker_order_route_supported=False,
            allowed_products=(),
            requires_expiry=True,
            notes=(
                "Angel One instrument master and SmartAPI data paths recognize NFO.",
                "Paytm order adapter currently rejects exchange segments other than NSE/BSE.",
                "Live F&O readiness remains blocked until a compatible derivative broker route and margin mapping exist.",
            ),
        ),
        "MCX_COMMODITY": UTSMarketProfile(
            market_id="MCX_COMMODITY",
            label="MCX Commodity (including Gold/Silver contracts)",
            asset_class="COMMODITY_DERIVATIVE",
            exchange_segments=("MCX",),
            instrument_types=("FUTURE", "OPTION"),
            data_providers=("AngelOne",),
            signal_analysis_supported=True,
            risk_gate_supported=False,
            broker_order_route_supported=False,
            allowed_products=(),
            requires_expiry=True,
            notes=(
                "Angel One instrument master parser recognizes MCX contracts.",
                "Gold/Silver contract variants, expiry, lot size, point value, and tick size must be read from the current contract master.",
                "Paytm order adapter does not accept MCX exchange orders.",
            ),
        ),
        "NSE_CURRENCY_DERIVATIVES": UTSMarketProfile(
            market_id="NSE_CURRENCY_DERIVATIVES",
            label="NSE Currency Derivatives (CDS)",
            asset_class="CURRENCY_DERIVATIVE",
            exchange_segments=("CDS",),
            instrument_types=("FUTURE", "OPTION"),
            data_providers=("AngelOne",),
            signal_analysis_supported=True,
            risk_gate_supported=False,
            broker_order_route_supported=False,
            allowed_products=(),
            requires_expiry=True,
            notes=(
                "Angel One instrument master parser recognizes CDS contracts.",
                "This profile is for exchange-traded currency derivatives, not OTC spot Forex or CFDs.",
                "Paytm order adapter does not accept CDS exchange orders.",
            ),
        ),
        "FOREX_SPOT_CFD": UTSMarketProfile(
            market_id="FOREX_SPOT_CFD",
            label="OTC Forex / Spot FX / CFD",
            asset_class="OTC_FOREX",
            exchange_segments=(),
            instrument_types=("SPOT", "CFD"),
            data_providers=(),
            signal_analysis_supported=False,
            risk_gate_supported=False,
            broker_order_route_supported=False,
            allowed_products=(),
            requires_expiry=False,
            notes=(
                "No verified spot-FX/CFD market-data and broker-order adapter is currently wired into this repository.",
                "Do not substitute NSE currency derivatives for OTC Forex.",
            ),
        ),
    }

    _TIMEFRAME_PROFILES: Mapping[str, UTSTimeframeProfile] = {
        "SCALPING": UTSTimeframeProfile(
            style="SCALPING",
            required_timeframes=("15m", "5m", "1m"),
            entry_timeframe="1m",
            min_candles=MINIMUM_TREND_CANDLES,
            periods_by_provider={
                "PaytmMoney": {"15m": "5d", "5m": "5d", "1m": "5d"},
                "AngelOne": {"15m": "200d", "5m": "100d", "1m": "30d"},
                "YahooFinance": {"15m": "5d", "5m": "5d", "1m": "5d"},
            },
            verified_timestamp_types={
                "PaytmMoney": {"15m": "open", "5m": "open"},
                "YahooFinance": {"15m": "open", "5m": "open"},
            },
            notes=(
                "Default TrendEngine uses EMA 200 on every required timeframe.",
                "1m timestamp semantics are not assumed; provider metadata or an explicit verified contract is required.",
            ),
        ),
        "INTRADAY": UTSTimeframeProfile(
            style="INTRADAY",
            required_timeframes=("1h", "15m", "5m"),
            entry_timeframe="5m",
            min_candles=MINIMUM_TREND_CANDLES,
            periods_by_provider={
                "PaytmMoney": {"1h": "5d", "15m": "5d", "5m": "5d"},
                "AngelOne": {"1h": "200d", "15m": "200d", "5m": "100d"},
                "YahooFinance": {"1h": "5d", "15m": "5d", "5m": "5d"},
            },
            verified_timestamp_types={
                "PaytmMoney": {"15m": "open", "5m": "open"},
                "YahooFinance": {"15m": "open", "5m": "open"},
            },
            notes=(
                "Paytm historical intraday requests are capped to five calendar days by the current provider.",
                "The five-day window may not contain 200 closed 1h/15m candles; the adapter must return INCOMPLETE rather than lower the EMA requirement.",
                "AngelOne request windows are longer, but its current MarketDataManager wrapper does not publish timestamp semantics; configure an explicit verified timestamp contract before use.",
            ),
        ),
    }

    @classmethod
    def supported_market_ids(cls) -> Tuple[str, ...]:
        return tuple(cls._PROFILES.keys())

    @classmethod
    def supported_trading_styles(cls) -> Tuple[str, ...]:
        return tuple(cls._TIMEFRAME_PROFILES.keys())

    @staticmethod
    def _normalize(value: Any, label: str) -> str:
        normalized = str(value or "").strip().upper()
        if not normalized:
            raise ValueError(f"{label} must be a non-empty string.")
        return normalized

    @classmethod
    def get_market_profile(cls, market_id: str) -> UTSMarketProfile:
        key = cls._normalize(market_id, "market_id")
        profile = cls._PROFILES.get(key)
        if profile is None:
            raise KeyError(f"Unsupported UTS market profile: {key}")
        return profile

    @classmethod
    def get_timeframe_profile(cls, trading_style: str) -> UTSTimeframeProfile:
        key = cls._normalize(trading_style, "trading_style")
        profile = cls._TIMEFRAME_PROFILES.get(key)
        if profile is None:
            raise KeyError(f"Unsupported UTS trading style: {key}")
        return profile

    @classmethod
    def allowed_providers_by_timeframe(
        cls,
        *,
        market_id: str,
        trading_style: str,
    ) -> Mapping[str, Tuple[str, ...]]:
        """Return the exact provider allow-list shape accepted by market readiness."""
        market = cls.get_market_profile(market_id)
        timeframe = cls.get_timeframe_profile(trading_style)
        if not market.signal_analysis_supported or not market.data_providers:
            raise ValueError(f"Market {market.market_id} has no supported signal-data provider.")
        return {
            interval: tuple(market.data_providers)
            for interval in timeframe.required_timeframes
        }

    @classmethod
    def build_timeframe_requests(
        cls,
        *,
        market_id: str,
        trading_style: str,
        provider: str,
        timestamp_contract_overrides: Optional[Mapping[str, str]] = None,
    ) -> Mapping[str, UTSMarketDataRequest]:
        market = cls.get_market_profile(market_id)
        timeframe = cls.get_timeframe_profile(trading_style)
        provider_name = next(
            (item for item in market.data_providers if item.casefold() == str(provider or "").strip().casefold()),
            None,
        )
        if provider_name is None:
            raise ValueError(
                f"Provider {provider!r} is not supported for market {market.market_id}."
            )

        normalized_overrides = {}
        if timestamp_contract_overrides is not None:
            if not isinstance(timestamp_contract_overrides, Mapping):
                raise TypeError("timestamp_contract_overrides must be a timeframe-to-contract mapping.")
            for raw_key, raw_value in timestamp_contract_overrides.items():
                key = str(raw_key or "").strip().lower()
                value = str(raw_value or "").strip().lower()
                if not key or value not in {"open", "close"}:
                    raise ValueError("Timestamp overrides must map non-empty timeframes to open or close.")
                if key in normalized_overrides:
                    raise ValueError(f"Duplicate timestamp override for timeframe {key}.")
                if key not in timeframe.required_timeframes:
                    raise ValueError(f"Timestamp override supplied for non-required timeframe {key}.")
                normalized_overrides[key] = value

        periods = timeframe.periods_by_provider.get(provider_name)
        if periods is None:
            raise ValueError(f"No {provider_name} request window is configured for {timeframe.style}.")

        verified_types = timeframe.verified_timestamp_types.get(provider_name, {})
        requests = {}
        for interval in timeframe.required_timeframes:
            period = periods.get(interval)
            if not period:
                raise ValueError(f"No request period configured for {provider_name}/{interval}.")
            timestamp_type = verified_types.get(interval)
            override = normalized_overrides.get(interval)
            if timestamp_type and override and override != timestamp_type:
                raise ValueError(
                    f"Timestamp override {override!r} conflicts with verified {provider_name}/{interval} contract {timestamp_type!r}."
                )
            if override:
                timestamp_type = override
            requests[interval] = UTSMarketDataRequest(
                interval=interval,
                period=period,
                fetch_method="get_intraday",
                min_candles=timeframe.min_candles,
                timestamp_type=timestamp_type,
            )
        return requests

    @classmethod
    def validate_contract_spec(
        cls,
        *,
        market_id: str,
        contract: InstrumentContractSpec,
        now_dt: Optional[datetime] = None,
    ) -> Tuple[bool, Tuple[str, ...]]:
        market = cls.get_market_profile(market_id)
        if not isinstance(contract, InstrumentContractSpec):
            return False, ("A typed InstrumentContractSpec from an authoritative master is required.",)

        if now_dt is not None and (
            not isinstance(now_dt, datetime)
            or now_dt.tzinfo is None
            or now_dt.utcoffset() is None
        ):
            return False, ("now_dt must be a timezone-aware datetime.",)
        current = now_dt or datetime.now(timezone.utc)

        reasons = []
        string_fields = (
            "symbol", "market_id", "exchange_segment", "instrument_type",
            "instrument_token", "product", "source",
        )
        invalid_string_fields = {
            name for name in string_fields
            if not isinstance(getattr(contract, name), str)
        }
        for name in sorted(invalid_string_fields):
            reasons.append(f"Contract {name} must be a string.")
        if contract.expiry is not None and not isinstance(contract.expiry, str):
            reasons.append("Contract expiry must be a string when supplied.")

        def normalized(field: str) -> Optional[str]:
            value = getattr(contract, field)
            return value.strip().upper() if isinstance(value, str) else None

        if "market_id" not in invalid_string_fields and normalized("market_id") != market.market_id:
            reasons.append("Contract market_id does not match the selected UTS market profile.")
        if "exchange_segment" not in invalid_string_fields and normalized("exchange_segment") not in market.exchange_segments:
            reasons.append("Contract exchange segment does not match the selected UTS market profile.")
        if "instrument_type" not in invalid_string_fields and normalized("instrument_type") not in market.instrument_types:
            reasons.append("Contract instrument type does not match the selected UTS market profile.")
        if "symbol" not in invalid_string_fields and "instrument_token" not in invalid_string_fields:
            if not normalized("symbol") or not normalized("instrument_token"):
                reasons.append("Contract symbol and instrument token are mandatory.")
        if "source" not in invalid_string_fields and normalized("source") not in cls.CONTRACT_METADATA_SOURCES:
            reasons.append("Contract metadata source is not an accepted broker/exchange instrument master.")

        integer_values = (contract.lot_size, contract.quantity_step)
        if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in integer_values):
            reasons.append("lot_size and quantity_step must be positive integers.")
        elif contract.quantity_step != contract.lot_size:
            reasons.append("quantity_step must match the authoritative instrument lot_size.")

        for name, value in (
            ("point_value_per_quantity_unit", contract.point_value_per_quantity_unit),
            ("tick_size", contract.tick_size),
        ):
            try:
                numeric_value = float(value) if not isinstance(value, bool) and isinstance(value, (int, float)) else None
            except (OverflowError, TypeError, ValueError):
                numeric_value = None
            if numeric_value is None or not isfinite(numeric_value) or numeric_value <= 0:
                reasons.append(f"{name} must be a finite positive value from the contract master.")

        if market.requires_expiry:
            if not isinstance(contract.expiry, str) or not contract.expiry.strip():
                reasons.append("Derivative contract expiry is mandatory.")
            else:
                try:
                    expiry_date = datetime.fromisoformat(contract.expiry).date()
                except (TypeError, ValueError):
                    reasons.append("Derivative contract expiry must be an ISO date or datetime.")
                else:
                    if expiry_date < current.astimezone(timezone.utc).date():
                        reasons.append("Derivative contract is expired.")

        if not isinstance(contract.retrieved_at, datetime) or contract.retrieved_at.tzinfo is None or contract.retrieved_at.utcoffset() is None:
            reasons.append("Contract retrieved_at must be a timezone-aware datetime.")
        else:
            age = current.astimezone(timezone.utc) - contract.retrieved_at.astimezone(timezone.utc)
            if age < timedelta(seconds=0):
                reasons.append("Contract metadata timestamp is in the future.")
            elif age > cls.CONTRACT_METADATA_MAX_AGE:
                reasons.append("Contract metadata is older than the 24-hour freshness limit.")

        if market.risk_gate_supported:
            product = normalized("product") if "product" not in invalid_string_fields else None
            if product not in market.allowed_products:
                reasons.append("Contract product is not supported by the current LiveRiskEngine/Paytm route (I/C).")
        return not reasons, tuple(reasons)

    @classmethod
    def assess_compatibility(
        cls,
        *,
        market_id: str,
        trading_style: str,
        provider: str,
        contract: Optional[InstrumentContractSpec] = None,
        now_dt: Optional[datetime] = None,
    ) -> UTSMarketCompatibilityResult:
        market_key = cls._normalize(market_id, "market_id")
        style_key = cls._normalize(trading_style, "trading_style")
        provider_name = str(provider or "").strip()
        if market_key not in cls._PROFILES:
            return UTSMarketCompatibilityResult(
                status="NOT_SUPPORTED",
                market_id=market_key,
                trading_style=style_key,
                provider=provider_name or None,
                signal_analysis_supported=False,
                risk_gate_supported=False,
                broker_order_route_supported=False,
                timeframe_profile=None,
                contract_spec_valid=False,
                reasons=(f"No UTS market profile is registered for {market_key}.",),
            )
        market = cls._PROFILES[market_key]
        timeframe = cls._TIMEFRAME_PROFILES.get(style_key)
        if timeframe is None:
            return UTSMarketCompatibilityResult(
                status="NOT_SUPPORTED",
                market_id=market_key,
                trading_style=style_key,
                provider=provider_name or None,
                signal_analysis_supported=market.signal_analysis_supported,
                risk_gate_supported=False,
                broker_order_route_supported=False,
                timeframe_profile=None,
                contract_spec_valid=False,
                reasons=(f"Trading style {style_key} is not registered.",),
            )

        canonical_provider = next(
            (item for item in market.data_providers if item.casefold() == provider_name.casefold()),
            None,
        )
        if not market.signal_analysis_supported or canonical_provider is None:
            return UTSMarketCompatibilityResult(
                status="NOT_SUPPORTED",
                market_id=market.market_id,
                trading_style=style_key,
                provider=provider_name or None,
                signal_analysis_supported=market.signal_analysis_supported,
                risk_gate_supported=False,
                broker_order_route_supported=False,
                timeframe_profile=timeframe,
                contract_spec_valid=False,
                reasons=market.notes + (
                    f"Provider {provider_name or '<missing>'} is not configured for {market.market_id}.",
                ),
            )

        if not market.risk_gate_supported or not market.broker_order_route_supported:
            return UTSMarketCompatibilityResult(
                status="ANALYSIS_ONLY",
                market_id=market.market_id,
                trading_style=style_key,
                provider=canonical_provider,
                signal_analysis_supported=True,
                risk_gate_supported=False,
                broker_order_route_supported=False,
                timeframe_profile=timeframe,
                contract_spec_valid=False,
                reasons=market.notes + (
                    "Signal analysis may run; final broker risk approval/order routing is not enabled for this market.",
                ),
            )

        if contract is None:
            return UTSMarketCompatibilityResult(
                status="INCOMPLETE",
                market_id=market.market_id,
                trading_style=style_key,
                provider=canonical_provider,
                signal_analysis_supported=True,
                risk_gate_supported=True,
                broker_order_route_supported=True,
                timeframe_profile=timeframe,
                contract_spec_valid=False,
                reasons=market.notes + (
                    "Current authoritative instrument contract metadata is required before position sizing or risk approval.",
                ),
            )

        valid, reasons = cls.validate_contract_spec(
            market_id=market.market_id,
            contract=contract,
            now_dt=now_dt,
        )
        return UTSMarketCompatibilityResult(
            status="RISK_GATE_ELIGIBLE" if valid else "REJECTED",
            market_id=market.market_id,
            trading_style=style_key,
            provider=canonical_provider,
            signal_analysis_supported=True,
            risk_gate_supported=valid,
            broker_order_route_supported=valid,
            timeframe_profile=timeframe,
            contract_spec_valid=valid,
            reasons=market.notes + reasons + (
                ("Contract metadata valid for the existing risk gate; UTS order dispatch remains disabled.",)
                if valid else ()
            ),
        )

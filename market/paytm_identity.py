"""Typed Paytm identity and WebSocket preference values.

This module is intentionally transport-only:
- it has no network, broker, cache, provider or order dependencies;
- it does not infer WebSocket scrip types from Security Master instrument types;
- callers must supply the verified exchange/scrip type explicitly.

It is a dormant building block until the Paytm Security Master contract is
independently confirmed and a separate provider migration is approved.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Tuple


IdentityKey = Tuple[str, str, str, str]
PreferenceKey = Tuple[str, str, str, str, str, str]

SUPPORTED_EXCHANGE_TYPES: Final[frozenset[str]] = frozenset({"NSE", "BSE"})
# Observed in the captured candidate master; not a vendor-approved schema contract.
SUPPORTED_SEGMENTS: Final[frozenset[str]] = frozenset({"D", "E"})
SUPPORTED_INSTRUMENT_TYPES: Final[frozenset[str]] = frozenset(
    {"ES", "ETF", "FUTIDX", "FUTSTK", "I", "OPTIDX", "OPTSTK"}
)
SUPPORTED_SCRIP_TYPES: Final[frozenset[str]] = frozenset(
    {"EQUITY", "INDEX", "ETF", "FUTURE", "OPTION"}
)
SUPPORTED_MODE_TYPES: Final[frozenset[str]] = frozenset({"LTP", "QUOTE", "FULL"})
SUPPORTED_ACTION_TYPES: Final[frozenset[str]] = frozenset({"ADD", "REMOVE"})


def _required_text(value: object, field_name: str) -> str:
    """Validate text without coercing numeric IDs or silently trimming data."""
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string")
    if not value or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    if value != value.strip():
        raise ValueError(f"{field_name} must not contain surrounding whitespace")
    return value


@dataclass(frozen=True, slots=True)
class PaytmSecurityIdentity:
    """Exact local identity tuple from one Security Master row.

    ``instrument_type == \"I\"`` marks an index-reference row. It remains a
    market-data identity only; this value never grants order eligibility.
    All source values are retained as strings, including leading zeros.
    """

    exchange: str
    segment: str
    instrument_type: str
    security_id: str

    def __post_init__(self) -> None:
        exchange = _required_text(self.exchange, "exchange").upper()
        if exchange not in SUPPORTED_EXCHANGE_TYPES:
            raise ValueError(f"Unsupported Paytm exchange: {self.exchange}")
        instrument_type = _required_text(self.instrument_type, "instrument_type").upper()
        if instrument_type not in SUPPORTED_INSTRUMENT_TYPES:
            raise ValueError(f"Unsupported Paytm instrument_type: {self.instrument_type}")
        _required_text(self.security_id, "security_id")
        if not isinstance(self.segment, str):
            raise TypeError("segment must be a string")
        if self.segment != self.segment.strip():
            raise ValueError("segment must not contain surrounding whitespace")
        segment = self.segment.upper()
        if instrument_type == "I":
            if segment:
                raise ValueError("index-reference instrument_type I must have a blank segment")
        elif not segment:
            raise ValueError("segment must be non-empty for non-index records")
        elif segment not in SUPPORTED_SEGMENTS:
            raise ValueError(f"Unsupported Paytm segment: {self.segment}")

    @property
    def identity_key(self) -> IdentityKey:
        """Composite provider key; never collapse this to security_id alone."""
        return (
            self.exchange.upper(),
            self.segment.upper(),
            self.instrument_type.upper(),
            self.security_id,
        )

    @property
    def is_index_reference(self) -> bool:
        """Whether the source row is an index reference, not an orderable ID."""
        return self.instrument_type.upper() == "I"


@dataclass(frozen=True, slots=True)
class PaytmWebSocketPreference:
    """Explicit local identity plus an SDK-format WebSocket preference.

    The caller must provide ``exchange_type`` and ``scrip_type`` after a
    reviewed provider mapping. This class intentionally has no
    ``instrument_type -> scrip_type`` inference.
    """

    identity: PaytmSecurityIdentity
    exchange_type: str
    scrip_type: str
    mode_type: str = "LTP"

    def __post_init__(self) -> None:
        if not isinstance(self.identity, PaytmSecurityIdentity):
            raise TypeError("identity must be a PaytmSecurityIdentity")

        exchange_type = _required_text(self.exchange_type, "exchange_type").upper()
        scrip_type = _required_text(self.scrip_type, "scrip_type").upper()
        mode_type = _required_text(self.mode_type, "mode_type").upper()

        if exchange_type not in SUPPORTED_EXCHANGE_TYPES:
            raise ValueError(f"Unsupported Paytm exchange_type: {self.exchange_type}")
        if exchange_type != self.identity.exchange.upper():
            raise ValueError("exchange_type must match the Security Master identity")
        if scrip_type not in SUPPORTED_SCRIP_TYPES:
            raise ValueError(f"Unsupported Paytm scrip_type: {self.scrip_type}")
        if mode_type not in SUPPORTED_MODE_TYPES:
            raise ValueError(f"Unsupported Paytm mode_type: {self.mode_type}")

        # Store canonical enum spelling while preserving the source identity.
        object.__setattr__(self, "exchange_type", exchange_type)
        object.__setattr__(self, "scrip_type", scrip_type)
        object.__setattr__(self, "mode_type", mode_type)

    @property
    def preference_key(self) -> PreferenceKey:
        """Local subscription/cache identity, including the source tuple."""
        exchange, segment, instrument_type, security_id = self.identity.identity_key
        return (
            exchange,
            segment,
            instrument_type,
            security_id,
            self.scrip_type,
            self.mode_type,
        )

    def to_payload(self, action_type: str = "ADD") -> dict[str, str]:
        """Serialize only the official SDK preference fields.

        Segment and raw instrument type deliberately remain local-only fields.
        """
        action = _required_text(action_type, "action_type").upper()
        if action not in SUPPORTED_ACTION_TYPES:
            raise ValueError(f"Unsupported Paytm action_type: {action_type}")

        return {
            "actionType": action,
            "modeType": self.mode_type,
            "scripType": self.scrip_type,
            "exchangeType": self.exchange_type,
            "scripId": self.identity.security_id,
        }


__all__ = [
    "IdentityKey",
    "PaytmSecurityIdentity",
    "PaytmWebSocketPreference",
    "PreferenceKey",
    "SUPPORTED_ACTION_TYPES",
    "SUPPORTED_EXCHANGE_TYPES",
    "SUPPORTED_INSTRUMENT_TYPES",
    "SUPPORTED_MODE_TYPES",
    "SUPPORTED_SEGMENTS",
    "SUPPORTED_SCRIP_TYPES",
]

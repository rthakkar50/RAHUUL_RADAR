"""Strict, offline-first parser for the observed Paytm Security Master CSV.

This parser is intentionally separate from PaytmMoneyProvider. It preserves
vendor identifiers as strings and represents ambiguous symbol matches as
multiple candidates. It does not infer trading eligibility or change routing.
"""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
from types import MappingProxyType
from typing import Mapping, Optional

from strategy.uts.paytm_security_master_capture import (
    PaytmSecurityMasterCapture,
    PaytmSecurityMasterReceipt,
    inspect_paytm_csv,
    verify_paytm_security_master_capture,
)


PAYTM_SECURITY_MASTER_FIELDS = (
    "security_id",
    "symbol",
    "name",
    "series",
    "tick_size",
    "lot_size",
    "instrument_type",
    "segment",
    "exchange",
    "upper_limit",
    "lower_limit",
    "expiry_date",
    "strike_price",
    "freeze_quantity",
)

# Observed in the user's 26-Dec-2026 capture profile. New values fail closed
# until their meaning and handling are reviewed.
PAYTM_OBSERVED_EXCHANGES = frozenset({"NSE", "BSE"})
PAYTM_OBSERVED_SEGMENTS = frozenset({"D", "E"})
PAYTM_OBSERVED_INSTRUMENT_TYPES = frozenset(
    {"ES", "ETF", "FUTIDX", "FUTSTK", "I", "OPTIDX", "OPTSTK"}
)
PAYTM_INDEX_INSTRUMENT_TYPE = "I"
PAYTM_DERIVATIVE_INSTRUMENT_TYPES = frozenset(
    {"FUTIDX", "FUTSTK", "OPTIDX", "OPTSTK"}
)
PAYTM_OPTION_INSTRUMENT_TYPES = frozenset({"OPTIDX", "OPTSTK"})
PAYTM_SOURCE_APPROVAL_PENDING = "PENDING_INDEPENDENT_REVIEW"
PAYTM_SOURCE_AUTH_UNVERIFIED = "SOURCE_NOT_AUTHENTICATED"
PAYTM_SOURCE_AUTH_RECEIPT_VERIFIED = (
    "RECEIPT_INTEGRITY_VERIFIED_NOT_SOURCE_AUTHENTICATED"
)


class PaytmSecurityMasterParseError(ValueError):
    """The captured Paytm Security Master does not match the reviewed schema."""


class PaytmSecurityMasterResolutionError(LookupError):
    """A Paytm instrument symbol is missing or resolves to multiple candidates."""


def _norm(value: Optional[str]) -> str:
    return str(value or "").strip().upper()


@dataclass(frozen=True, slots=True)
class PaytmSecurityMasterRecord:
    """One normalized row; all vendor fields remain strings."""

    security_id: str
    symbol: str
    name: str
    series: str
    tick_size: str
    lot_size: str
    instrument_type: str
    segment: str
    exchange: str
    upper_limit: str
    lower_limit: str
    expiry_date: str
    strike_price: str
    freeze_quantity: str

    @property
    def identity_key(self) -> tuple[str, str, str, str]:
        """Exact provider identity: exchange + segment + type + security ID."""
        return (
            _norm(self.exchange),
            _norm(self.segment),
            _norm(self.instrument_type),
            self.security_id,
        )

    @property
    def record_kind(self) -> str:
        # "CONTRACT_CANDIDATE" deliberately does not mean execution-approved.
        return (
            "INDEX_REFERENCE"
            if _norm(self.instrument_type) == PAYTM_INDEX_INSTRUMENT_TYPE
            else "CONTRACT_CANDIDATE"
        )

    @property
    def symbol_key(self) -> Optional[tuple[str, str, str]]:
        if not self.symbol or not self.exchange or not self.segment:
            return None
        return (_norm(self.exchange), _norm(self.segment), _norm(self.symbol))

    def as_dict(self) -> dict[str, str]:
        return {field_name: getattr(self, field_name) for field_name in PAYTM_SECURITY_MASTER_FIELDS}


@dataclass(frozen=True)
class PaytmSecurityMasterCatalogue:
    """Immutable snapshot catalogue with ambiguity-preserving lookup helpers."""

    records: tuple[PaytmSecurityMasterRecord, ...]
    source_sha256: str
    source_file_name: Optional[str]
    approval_status: str
    source_authentication: str
    _by_identity: Mapping[tuple[str, str, str, str], PaytmSecurityMasterRecord] = field(
        repr=False, compare=False
    )
    _by_symbol: Mapping[tuple[str, str, str], tuple[PaytmSecurityMasterRecord, ...]] = field(
        repr=False, compare=False
    )
    _by_index_name: Mapping[str, tuple[PaytmSecurityMasterRecord, ...]] = field(
        repr=False, compare=False
    )

    def find_by_identity(
        self,
        *,
        exchange: str,
        segment: str,
        instrument_type: str,
        security_id: str,
    ) -> Optional[PaytmSecurityMasterRecord]:
        """Find by exact exchange/segment/type/security ID, never by ID alone."""
        return self._by_identity.get(
            (
                _norm(exchange),
                _norm(segment),
                _norm(instrument_type),
                str(security_id).strip(),
            )
        )

    def find_by_symbol(
        self,
        symbol: str,
        *,
        exchange: str,
        segment: str,
        instrument_type: Optional[str] = None,
        expiry_date: Optional[str] = None,
        strike_price: Optional[str] = None,
        series: Optional[str] = None,
    ) -> tuple[PaytmSecurityMasterRecord, ...]:
        """Return every match; caller must not silently choose an ambiguous row."""
        key = (_norm(exchange), _norm(segment), _norm(symbol))
        matches = self._by_symbol.get(key, ())
        if instrument_type is not None:
            matches = tuple(
                row for row in matches
                if _norm(row.instrument_type) == _norm(instrument_type)
            )
        if expiry_date is not None:
            matches = tuple(row for row in matches if row.expiry_date == str(expiry_date).strip())
        if strike_price is not None:
            matches = tuple(row for row in matches if row.strike_price == str(strike_price).strip())
        if series is not None:
            matches = tuple(row for row in matches if _norm(row.series) == _norm(series))
        return tuple(matches)

    def find_index_by_name(
        self, name: str, *, exchange: Optional[str] = None
    ) -> tuple[PaytmSecurityMasterRecord, ...]:
        """Find observed index-reference rows by exact case-insensitive Paytm name."""
        matches = self._by_index_name.get(_norm(name), ())
        if exchange is not None:
            matches = tuple(
                row for row in matches if _norm(row.exchange) == _norm(exchange)
            )
        return tuple(matches)

    def resolve_unique_by_symbol(
        self,
        symbol: str,
        *,
        exchange: str,
        segment: str,
        instrument_type: str,
        expiry_date: Optional[str] = None,
        strike_price: Optional[str] = None,
        series: Optional[str] = None,
    ) -> PaytmSecurityMasterRecord:
        """Resolve only a fully scoped candidate; never pick first/nearest expiry."""
        resolved_type = _norm(instrument_type)
        if not resolved_type:
            raise PaytmSecurityMasterResolutionError(
                "Paytm instrument_type is required for unique symbol resolution"
            )
        if resolved_type == PAYTM_INDEX_INSTRUMENT_TYPE:
            raise PaytmSecurityMasterResolutionError(
                "Paytm index-reference rows are not contract symbol resolutions"
            )
        if resolved_type in PAYTM_DERIVATIVE_INSTRUMENT_TYPES:
            if not expiry_date or not str(expiry_date).strip():
                raise PaytmSecurityMasterResolutionError(
                    f"Paytm {resolved_type} resolution requires an exact expiry_date"
                )
            if (
                resolved_type in PAYTM_OPTION_INSTRUMENT_TYPES
                and (strike_price is None or not str(strike_price).strip())
            ):
                raise PaytmSecurityMasterResolutionError(
                    f"Paytm {resolved_type} resolution requires an exact strike_price"
                )

        matches = self.find_by_symbol(
            symbol,
            exchange=exchange,
            segment=segment,
            instrument_type=resolved_type,
            expiry_date=expiry_date,
            strike_price=strike_price,
            series=series,
        )
        if not matches:
            raise PaytmSecurityMasterResolutionError(
                "Paytm instrument symbol did not resolve in the requested scope"
            )
        if len(matches) != 1:
            raise PaytmSecurityMasterResolutionError(
                f"Paytm instrument symbol is ambiguous ({len(matches)} candidates)"
            )
        return matches[0]


def parse_paytm_security_master_csv(
    payload: bytes,
    *,
    receipt: Optional[PaytmSecurityMasterReceipt] = None,
) -> PaytmSecurityMasterCatalogue:
    """Parse an exact-header Paytm CSV while preserving identifiers as strings.

    Supplying the capture receipt binds parsing to the exact verified bytes.
    Without a receipt, this remains an offline parser for synthetic fixtures or
    a separately verified payload; it does not assert source authenticity.
    """
    try:
        headers, row_count = inspect_paytm_csv(payload)
    except (TypeError, ValueError) as exc:
        raise PaytmSecurityMasterParseError(str(exc)) from exc

    if len(headers) != len(PAYTM_SECURITY_MASTER_FIELDS) or set(headers) != set(
        PAYTM_SECURITY_MASTER_FIELDS
    ):
        raise PaytmSecurityMasterParseError(
            "Paytm Security Master header set differs from the reviewed 14-column schema"
        )

    source_file_name = None
    if receipt is not None:
        try:
            verify_paytm_security_master_capture(payload, receipt)
        except (TypeError, ValueError) as exc:
            raise PaytmSecurityMasterParseError(
                "Paytm capture receipt does not verify against the parser input"
            ) from exc
        source_file_name = receipt.file_name

    try:
        reader = csv.DictReader(
            io.StringIO(payload.decode("utf-8-sig"), newline=""),
            restkey="__extra_columns__",
            restval=None,
            strict=True,
        )
        records = []
        identity_index: dict[tuple[str, str, str, str], PaytmSecurityMasterRecord] = {}
        segment_security_index: dict[
            tuple[str, str, str], PaytmSecurityMasterRecord
        ] = {}
        symbol_groups: dict[
            tuple[str, str, str], list[PaytmSecurityMasterRecord]
        ] = defaultdict(list)
        index_name_groups: dict[str, list[PaytmSecurityMasterRecord]] = defaultdict(list)

        for line_number, row in enumerate(reader, start=2):
            if row is None:
                continue
            if row.get("__extra_columns__") is not None:
                raise PaytmSecurityMasterParseError(
                    f"CSV row {line_number} contains unexpected extra columns"
                )
            values = {
                field_name: (row.get(field_name) or "").strip()
                for field_name in PAYTM_SECURITY_MASTER_FIELDS
            }
            if not any(values.values()):
                continue

            missing_identity = [
                name for name in ("security_id", "exchange", "instrument_type")
                if not values[name]
            ]
            if missing_identity:
                raise PaytmSecurityMasterParseError(
                    f"CSV row {line_number} is missing identity fields: "
                    + ", ".join(missing_identity)
                )

            exchange = _norm(values["exchange"])
            if exchange not in PAYTM_OBSERVED_EXCHANGES:
                raise PaytmSecurityMasterParseError(
                    f"CSV row {line_number} has unreviewed exchange {values['exchange']!r}"
                )

            instrument_type = _norm(values["instrument_type"])
            if instrument_type not in PAYTM_OBSERVED_INSTRUMENT_TYPES:
                raise PaytmSecurityMasterParseError(
                    f"CSV row {line_number} has unreviewed instrument_type "
                    f"{values['instrument_type']!r}"
                )

            segment = _norm(values["segment"])
            if instrument_type == PAYTM_INDEX_INSTRUMENT_TYPE:
                if segment:
                    raise PaytmSecurityMasterParseError(
                        f"CSV row {line_number} has an unreviewed segment "
                        f"for index-reference type I: {values['segment']!r}"
                    )
            elif segment not in PAYTM_OBSERVED_SEGMENTS:
                raise PaytmSecurityMasterParseError(
                    f"CSV row {line_number} has unreviewed segment {values['segment']!r}"
                )

            # The captured profile showed all 73 I/index rows without these
            # contract fields. Other observed record types had them populated.
            if instrument_type != PAYTM_INDEX_INSTRUMENT_TYPE:
                required_contract_fields = ("symbol", "segment", "tick_size", "lot_size")
                missing_contract = [
                    name for name in required_contract_fields if not values[name]
                ]
                if missing_contract:
                    raise PaytmSecurityMasterParseError(
                        f"CSV row {line_number} is missing contract fields: "
                        + ", ".join(missing_contract)
                    )

            record = PaytmSecurityMasterRecord(**values)
            identity = record.identity_key
            if identity in identity_index:
                raise PaytmSecurityMasterParseError(
                    f"Duplicate Paytm identity at CSV row {line_number}: {identity!r}"
                )

            # Paytm quote/order routing includes exchange + segment + security_id.
            # Enforce that routing-token uniqueness for segment-bound rows while
            # keeping blank-segment index reference rows in their own namespace.
            if record.segment:
                segment_token = (
                    _norm(record.exchange), _norm(record.segment), record.security_id
                )
                if segment_token in segment_security_index:
                    raise PaytmSecurityMasterParseError(
                        "Duplicate Paytm exchange/segment/security_id at "
                        f"CSV row {line_number}: {segment_token!r}"
                    )
                segment_security_index[segment_token] = record

            identity_index[identity] = record
            records.append(record)

            symbol_key = record.symbol_key
            if symbol_key is not None:
                symbol_groups[symbol_key].append(record)
            if record.record_kind == "INDEX_REFERENCE" and record.name:
                index_name_groups[_norm(record.name)].append(record)

    except csv.Error as exc:
        raise PaytmSecurityMasterParseError("Malformed Paytm Security Master CSV") from exc

    if len(records) != row_count:
        raise PaytmSecurityMasterParseError(
            "Parsed row count differs from the validated CSV row count"
        )

    immutable_symbol_index = {
        key: tuple(group) for key, group in symbol_groups.items()
    }
    immutable_index_name_index = {
        key: tuple(group) for key, group in index_name_groups.items()
    }
    return PaytmSecurityMasterCatalogue(
        records=tuple(records),
        source_sha256=sha256(payload).hexdigest(),
        source_file_name=source_file_name,
        approval_status=PAYTM_SOURCE_APPROVAL_PENDING,
        source_authentication=(
            PAYTM_SOURCE_AUTH_RECEIPT_VERIFIED
            if receipt is not None else PAYTM_SOURCE_AUTH_UNVERIFIED
        ),
        _by_identity=MappingProxyType(identity_index),
        _by_symbol=MappingProxyType(immutable_symbol_index),
        _by_index_name=MappingProxyType(immutable_index_name_index),
    )


def parse_paytm_security_master_capture(
    capture: PaytmSecurityMasterCapture,
) -> PaytmSecurityMasterCatalogue:
    """Verify raw capture/receipt integrity, then parse the reviewed CSV schema."""
    if not isinstance(capture, PaytmSecurityMasterCapture):
        raise TypeError("PaytmSecurityMasterCapture is required")
    return parse_paytm_security_master_csv(capture.payload, receipt=capture.receipt)

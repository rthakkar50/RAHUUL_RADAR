"""Offline exchange reconciliation. Reference approval must be independent."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from strategy.uts.angel_master_receipt import verify_angel_master_receipt
from strategy.uts.angel_instrument_master_parser import parse_angel_cash_master
from strategy.uts.market_profiles import InstrumentContractSpec, UTSMarketProfileRegistry


@dataclass(frozen=True)
class ExchangeCashReference:
    symbol: str
    lot_size: int
    tick_size: Decimal


@dataclass(frozen=True)
class ExchangeReferenceBatch:
    source_id: str
    retrieved_at: datetime
    raw_payload: bytes
    records: tuple


def _utc(dt):
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Aware timestamp required")
    return dt.astimezone(timezone.utc)


def reconcile_angel_cash(records, reference, *, now_dt, approve_reference):
    """Require full broker-record coverage and exact lot/tick agreement."""
    now = _utc(now_dt)
    if not isinstance(reference, ExchangeReferenceBatch) or not isinstance(records, tuple) or not records:
        raise ValueError("Non-empty immutable broker records and exchange batch required")
    if not isinstance(reference.source_id, str) or not reference.source_id.strip():
        raise ValueError("Exchange source identity required")
    if not isinstance(reference.raw_payload, bytes) or not reference.raw_payload:
        raise ValueError("Original exchange bytes required")
    age = now - _utc(reference.retrieved_at)
    if not timedelta(0) <= age <= UTSMarketProfileRegistry.CONTRACT_METADATA_MAX_AGE:
        raise ValueError("Exchange reference outside freshness policy")
    if not isinstance(reference.records, tuple) or not reference.records:
        raise ValueError("Immutable exchange reference records required")
    digest = sha256(reference.raw_payload).hexdigest()
    if not callable(approve_reference) or approve_reference(reference, digest) is not True:
        raise ValueError("Independent exchange reference approval required")
    by_symbol = {}
    for ref in reference.records:
        if (not isinstance(ref, ExchangeCashReference) or not isinstance(ref.symbol, str)
                or not ref.symbol or ref.symbol != ref.symbol.strip()
                or type(ref.lot_size) is not int or ref.lot_size <= 0
                or not isinstance(ref.tick_size, Decimal) or not ref.tick_size.is_finite()
                or ref.tick_size <= 0 or ref.symbol in by_symbol):
            raise ValueError("Invalid or duplicate exchange reference")
        by_symbol[ref.symbol] = ref
    seen = set()
    for item in records:
        if not isinstance(item, tuple) or len(item) != 2:
            raise ValueError("Malformed broker record")
        token, contract = item
        if (not isinstance(contract, InstrumentContractSpec) or token != contract.instrument_token
                or contract.symbol in seen):
            raise ValueError("Invalid or duplicate broker identity")
        ref = by_symbol.get(contract.symbol)
        if (ref is None or contract.lot_size != ref.lot_size
                or Decimal(str(contract.tick_size)) != ref.tick_size):
            raise ValueError("Exchange coverage or contract metadata mismatch")
        seen.add(contract.symbol)
    return digest


def acquire_angel_cash_offline(payload, receipt, *, approve_receipt, decode_tick):
    """Validate a controlled receipt before parsing exact original bytes."""
    digest = verify_angel_master_receipt(payload, receipt, approve=approve_receipt)
    records = parse_angel_cash_master(payload, retrieved_at=receipt.retrieved_at,
                                      decode_tick=decode_tick)
    return digest, records

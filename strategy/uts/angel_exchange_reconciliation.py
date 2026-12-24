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
    source_receipt: object = None


@dataclass(frozen=True)
class AngelCashMasterBatch:
    """Angel raw cash records bound to their exact payload and receipt."""

    raw_payload: bytes
    receipt: object
    records: tuple
    payload_sha256: str


@dataclass(frozen=True)
class RawInstrumentReconciliationResult:
    """Diagnostic raw-source match; never a canonical production catalog."""

    angel_payload_sha256: str
    nse_payload_sha256: str
    matched_symbols: int
    tick_unit_mapping_crosschecked: bool = False
    production_catalog_approved: bool = False


def _utc(dt):
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Aware timestamp required")
    return dt.astimezone(timezone.utc)


def reconcile_angel_cash(records, reference, *, now_dt, approve_reference):
    """Require full broker-record coverage and exact metadata agreement.

    The NSE MII raw-source path re-verifies its attached source receipt and
    reparses the same raw bytes before accepting the supplied reference rows.
    Raw tick comparison is numeric-only; it does not convert units to rupees.
    """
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

    if reference.source_id == "NSE_CM_MII_NSE_LISTED_RAW":
        from strategy.uts.cash_tick_decoder import decode_nse_mii_bid_interval_paise
        from strategy.uts.nse_cm_mii_master_parser import parse_nse_cm_mii_master
        from strategy.uts.nse_cm_source_receipt import verify_nse_cm_source_receipt

        if reference.source_receipt is None:
            raise ValueError("NSE CM MII source receipt required")
        if _utc(reference.source_receipt.retrieved_at) != _utc(reference.retrieved_at):
            raise ValueError("NSE batch timestamp does not match its source receipt")
        verify_nse_cm_source_receipt(
            reference.raw_payload,
            reference.source_receipt,
            approve=lambda receipt, receipt_digest: (
                receipt_digest == digest
                and callable(approve_reference)
                and approve_reference(reference, receipt_digest) is True
            ),
        )
        reparsed = parse_nse_cm_mii_master(
            reference.raw_payload,
            retrieved_at=reference.retrieved_at,
            decode_tick=decode_nse_mii_bid_interval_paise,
        )
        if reparsed != reference.records:
            raise ValueError("NSE MII reference records are not bound to the raw payload")
    else:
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



def acquire_angel_cash_batch_offline(payload, receipt, *, approve_receipt):
    """Create a receipt-bound raw Angel batch without canonical tick semantics."""
    digest = verify_angel_master_receipt(payload, receipt, approve=approve_receipt)
    from strategy.uts.angel_instrument_master_parser import parse_angel_cash_master_raw

    records = parse_angel_cash_master_raw(payload)
    return AngelCashMasterBatch(
        raw_payload=payload,
        receipt=receipt,
        records=records,
        payload_sha256=digest,
    )


def reconcile_angel_nse_cash_batches(
    angel_batch, exchange_batch, *, now_dt,
    approve_angel_receipt, approve_nse_reference,
):
    """Reverify both sources and compare raw identity/lot/tick fields only.

    This function deliberately returns a diagnostic match result, not
    InstrumentContractSpec objects or an approved trading catalogue.
    """
    from strategy.uts.cash_tick_decoder import (
        decode_angel_nse_cash_tick_paise,
        decode_nse_mii_bid_interval_paise,
        parse_raw_tick_decimal,
    )
    from strategy.uts.angel_instrument_master_parser import (
        AngelCashRawRecord, parse_angel_cash_master_raw,
    )
    from strategy.uts.nse_cm_mii_master_parser import parse_nse_cm_mii_master
    from strategy.uts.nse_cm_source_receipt import verify_nse_cm_source_receipt

    if not isinstance(angel_batch, AngelCashMasterBatch):
        raise ValueError("Receipt-bound Angel raw cash batch required")
    if not isinstance(exchange_batch, ExchangeReferenceBatch):
        raise ValueError("Receipt-bound NSE CM MII batch required")
    now = _utc(now_dt)

    angel_retrieved_at = _utc(angel_batch.receipt.retrieved_at)
    angel_age = now - angel_retrieved_at
    if not timedelta(0) <= angel_age <= UTSMarketProfileRegistry.CONTRACT_METADATA_MAX_AGE:
        raise ValueError("Angel instrument master receipt outside freshness policy")
    angel_digest = verify_angel_master_receipt(
        angel_batch.raw_payload,
        angel_batch.receipt,
        approve=approve_angel_receipt,
    )
    if angel_digest != angel_batch.payload_sha256:
        raise ValueError("Angel batch digest mismatch")
    reparsed_angel = parse_angel_cash_master_raw(angel_batch.raw_payload)
    if reparsed_angel != angel_batch.records:
        raise ValueError("Angel raw rows are not bound to the original JSON payload")

    if exchange_batch.source_id != "NSE_CM_MII_NSE_LISTED_RAW":
        raise ValueError("NSE Listed securities MII reference required")
    if not isinstance(exchange_batch.raw_payload, bytes) or not exchange_batch.raw_payload:
        raise ValueError("Original NSE MII bytes required")
    nse_retrieved_at = _utc(exchange_batch.retrieved_at)
    nse_age = now - nse_retrieved_at
    if not timedelta(0) <= nse_age <= UTSMarketProfileRegistry.CONTRACT_METADATA_MAX_AGE:
        raise ValueError("NSE MII reference outside freshness policy")
    if not isinstance(exchange_batch.records, tuple) or not exchange_batch.records:
        raise ValueError("Parsed NSE MII rows required")
    nse_digest = sha256(exchange_batch.raw_payload).hexdigest()
    if exchange_batch.source_receipt is None:
        raise ValueError("NSE MII source receipt required")
    if _utc(exchange_batch.source_receipt.retrieved_at) != nse_retrieved_at:
        raise ValueError("NSE batch timestamp does not match its source receipt")
    verify_nse_cm_source_receipt(
        exchange_batch.raw_payload,
        exchange_batch.source_receipt,
        approve=lambda receipt, receipt_digest: (
            receipt_digest == nse_digest
            and callable(approve_nse_reference)
            and approve_nse_reference(exchange_batch, receipt_digest) is True
        ),
    )
    reparsed_nse = parse_nse_cm_mii_master(
        exchange_batch.raw_payload,
        retrieved_at=exchange_batch.retrieved_at,
        decode_tick=decode_nse_mii_bid_interval_paise,
    )
    if reparsed_nse != exchange_batch.records:
        raise ValueError("NSE MII rows are not bound to the original CSV payload")

    exchange_by_symbol = {}
    for item in exchange_batch.records:
        if (not isinstance(item, ExchangeCashReference)
                or not isinstance(getattr(item, "token", None), str)
                or not item.symbol or item.symbol in exchange_by_symbol):
            raise ValueError("Invalid or duplicate NSE MII raw identity")
        exchange_by_symbol[item.symbol] = item

    if not isinstance(angel_batch.records, tuple) or not angel_batch.records:
        raise ValueError("Immutable non-empty Angel raw rows required")
    seen_symbols, seen_tokens = set(), set()
    for item in angel_batch.records:
        if not isinstance(item, AngelCashRawRecord):
            raise ValueError("Malformed Angel raw record")
        if (not isinstance(item.token, str) or not item.token
                or not isinstance(item.symbol, str) or not item.symbol
                or type(item.lot_size) is not int or item.lot_size <= 0
                or not isinstance(item.raw_tick_size, Decimal)
                or not item.raw_tick_size.is_finite() or item.raw_tick_size <= 0
                or item.symbol in seen_symbols or item.token in seen_tokens):
            raise ValueError("Invalid or duplicate Angel raw identity")
        seen_symbols.add(item.symbol)
        seen_tokens.add(item.token)
        ref = exchange_by_symbol.get(item.symbol)
        if ref is None:
            raise ValueError("NSE MII reference does not cover an Angel instrument")
        raw_nse_tick = parse_raw_tick_decimal(ref.raw_bid_interval)
        angel_tick_inr = decode_angel_nse_cash_tick_paise(str(item.raw_tick_size))
        nse_tick_inr = decode_nse_mii_bid_interval_paise(ref.raw_bid_interval)
        if (item.token != ref.token or item.lot_size != ref.lot_size
                or item.raw_tick_size != raw_nse_tick
                or ref.tick_size != nse_tick_inr
                or angel_tick_inr != nse_tick_inr):
            raise ValueError("Raw token, lot size or tick field mismatch")

    return RawInstrumentReconciliationResult(
        angel_payload_sha256=angel_digest,
        nse_payload_sha256=nse_digest,
        matched_symbols=len(angel_batch.records),
        tick_unit_mapping_crosschecked=True,
    )

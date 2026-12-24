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
    """Angel cash records bound to their exact raw payload and receipt."""

    raw_payload: bytes
    receipt: object
    records: tuple
    payload_sha256: str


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
        from strategy.uts.cash_tick_decoder import parse_raw_tick_decimal
        from strategy.uts.nse_cm_mii_master_parser import parse_nse_cm_mii_master
        from strategy.uts.nse_cm_source_receipt import verify_nse_cm_source_receipt

        if reference.source_receipt is None:
            raise ValueError("NSE CM MII source receipt required")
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
            decode_tick=parse_raw_tick_decimal,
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



def acquire_angel_cash_batch_offline(payload, receipt, *, approve_receipt, decode_tick):
    """Create a receipt-bound Angel batch from exact original response bytes."""
    digest, records = acquire_angel_cash_offline(
        payload, receipt, approve_receipt=approve_receipt, decode_tick=decode_tick
    )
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
    """Reverify both source receipts and bind both parsed row sets to raw bytes.

    Tick values are compared as source raw numeric values only. No rupee-unit
    conversion or trading eligibility inference is performed.
    """
    from strategy.uts.cash_tick_decoder import parse_raw_tick_decimal

    if not isinstance(angel_batch, AngelCashMasterBatch):
        raise ValueError("Receipt-bound Angel cash batch required")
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
    reparsed_angel = parse_angel_cash_master(
        angel_batch.raw_payload,
        retrieved_at=angel_batch.receipt.retrieved_at,
        decode_tick=parse_raw_tick_decimal,
    )
    if reparsed_angel != angel_batch.records:
        raise ValueError("Angel records are not bound to the original JSON payload")

    return reconcile_angel_cash(
        angel_batch.records,
        exchange_batch,
        now_dt=now_dt,
        approve_reference=approve_nse_reference,
    )

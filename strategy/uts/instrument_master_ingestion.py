"""Offline ingestion boundary for independently authenticated instrument records.

No network access, signing key, broker login or order dispatch belongs here.
Provider-specific adapters must authenticate the upstream source before calling
this boundary. Only NSE cash equities are enabled pending verified unit maps.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Callable, Tuple

from strategy.uts.instrument_contract_resolver import ContractIdentity, _canonical
from strategy.uts.market_profiles import InstrumentContractSpec, UTSMarketProfileRegistry


@dataclass(frozen=True)
class IngestionBatch:
    source_id: str
    source_version: str
    retrieved_at: datetime
    raw_payload: bytes
    records: Tuple[Tuple[str, InstrumentContractSpec], ...]


class UTSInstrumentMasterIngestion:
    """Validate an authenticated batch before it becomes eligible for signing.

    authenticate is a deployment-controlled verifier of the original payload and
    its source receipt. authorize_record binds each normalized record to that
    payload and the approved source-specific field/unit mapping. Both must
    return exactly True; caller-supplied labels are not authentication.
    """

    def __init__(self, *, authenticate: Callable, authorize_record: Callable):
        if not callable(authenticate) or not callable(authorize_record):
            raise ValueError("Source authentication and record authorization required")
        self._authenticate = authenticate
        self._authorize_record = authorize_record

    def validate(self, batch: IngestionBatch, *, now_dt: datetime):
        if not isinstance(batch, IngestionBatch):
            raise ValueError("Invalid ingestion batch")
        if not isinstance(batch.raw_payload, bytes) or not batch.raw_payload:
            raise ValueError("Missing original payload")
        if not all(isinstance(v, str) and v and v == v.strip()
                   for v in (batch.source_id, batch.source_version)):
            raise ValueError("Invalid source identity or version")
        for dt in (batch.retrieved_at, now_dt):
            if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
                raise ValueError("Timezone-aware timestamps required")
        retrieved = batch.retrieved_at.astimezone(timezone.utc)
        now = now_dt.astimezone(timezone.utc)
        if not timedelta(0) <= now - retrieved <= UTSMarketProfileRegistry.CONTRACT_METADATA_MAX_AGE:
            raise ValueError("Source retrieval time outside freshness policy")
        if not isinstance(batch.records, tuple) or not batch.records:
            raise ValueError("Non-empty immutable record batch required")
        if self._authenticate(batch) is not True:
            raise ValueError("Upstream authentication failed")
        ids, identities, tokens = set(), set(), set()
        normalized = []
        for item in batch.records:
            if not isinstance(item, tuple) or len(item) != 2:
                raise ValueError("Malformed record")
            record_id, contract = item
            if not isinstance(record_id, str) or not record_id or record_id != record_id.strip():
                raise ValueError("Invalid record ID")
            if not isinstance(contract, InstrumentContractSpec):
                raise ValueError("Invalid contract type")
            identity = ContractIdentity(contract.market_id, contract.exchange_segment,
                                        contract.instrument_type, contract.instrument_token,
                                        contract.symbol, contract.product, contract.expiry)
            if not _canonical(identity):
                raise ValueError("Invalid canonical identity")
            # Derivative unit conversion and expiry conventions are not yet
            # verified against a controlled broker-master sample.
            if (contract.market_id, contract.exchange_segment, contract.instrument_type) != (
                    "NSE_CASH", "NSE", "EQUITY") or contract.expiry is not None:
                raise ValueError("Unsupported source field/unit mapping")
            if contract.source != "BROKER_INSTRUMENT_MASTER":
                raise ValueError("Unexpected contract source")
            if contract.retrieved_at != batch.retrieved_at:
                raise ValueError("Contract/source retrieval timestamp mismatch")
            valid, _ = UTSMarketProfileRegistry.validate_contract_spec(
                market_id=contract.market_id, contract=contract, now_dt=now)
            if not valid:
                raise ValueError("Invalid contract metadata")
            token_key = (contract.exchange_segment, contract.instrument_token)
            if record_id in ids or identity in identities or token_key in tokens:
                raise ValueError("Duplicate record, identity or exchange token")
            if self._authorize_record(batch, record_id, contract) is not True:
                raise ValueError("Record not bound to authenticated source payload")
            ids.add(record_id)
            identities.add(identity)
            tokens.add(token_key)
            normalized.append((record_id, contract))
        return sha256(batch.raw_payload).hexdigest(), tuple(normalized)


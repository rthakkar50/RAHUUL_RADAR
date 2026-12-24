"""Authenticated internal instrument-master snapshots; no network or order access."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
import json
from typing import Callable, Mapping, Optional

from strategy.uts.instrument_contract_resolver import (
    CatalogEvidence, ContractIdentity, TrustedInstrumentCatalog,
)
from strategy.uts.market_profiles import InstrumentContractSpec


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _time(value):
    if not isinstance(value, str):
        raise ValueError("Timestamp must be an ISO string")
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware")
    return dt.astimezone(timezone.utc)


def _identity(contract):
    return ContractIdentity(contract.market_id, contract.exchange_segment,
                            contract.instrument_type, contract.instrument_token,
                            contract.symbol, contract.product, contract.expiry)


class AuthenticatedSnapshotCatalog(TrustedInstrumentCatalog):
    """Verify exact snapshot bytes with an internal HMAC key.

    A governed ingestion service must authenticate the upstream master before
    signing. HMAC proves internal snapshot integrity, not broker provenance.
    Key custody and the online revocation registry are deployment boundaries.
    """

    MAX_AGE = timedelta(hours=24)

    def __init__(self, payload: bytes, signature: str, *,
                 keys: Mapping[str, bytes],
                 is_active: Callable[[str, str, str, str], bool],
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        if not isinstance(payload, bytes) or not callable(is_active) or not callable(clock):
            raise ValueError("Snapshot bytes, revocation registry and clock required")
        if not isinstance(signature, str) or len(signature) != 64:
            raise ValueError("Invalid snapshot signature")
        self._payload = payload
        self._signature = signature
        self._keys = dict(keys)
        self._is_active = is_active
        self._clock = clock

    def lookup(self, identity: ContractIdentity) -> Optional[CatalogEvidence]:
        try:
            return self._lookup(identity)
        except (ValueError, TypeError, KeyError, OverflowError):
            return None

    def _lookup(self, identity):
        snapshot = json.loads(self._payload, object_pairs_hook=_unique_object)
        if set(snapshot) != {"key_id", "snapshot_id", "version", "issued_at", "records"}:
            return None
        key_id = snapshot["key_id"]
        if not isinstance(key_id, str) or not key_id:
            return None
        key = self._keys.get(key_id)
        if not isinstance(key, bytes) or len(key) < 32:
            return None
        expected = hmac.new(key, self._payload, sha256).hexdigest()
        if not hmac.compare_digest(expected, self._signature):
            return None
        snapshot_id, version = snapshot["snapshot_id"], snapshot["version"]
        if not all(isinstance(v, str) and v and v == v.strip()
                   for v in (snapshot_id, version)):
            return None
        now = self._clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            return None
        issued_at = _time(snapshot["issued_at"])
        age = now.astimezone(timezone.utc) - issued_at
        if not timedelta(0) <= age <= self.MAX_AGE:
            return None
        records = snapshot["records"]
        if not isinstance(records, list):
            return None
        seen_ids, seen_identities = set(), set()
        match = None
        for record in records:
            if not isinstance(record, dict) or set(record) != {"record_id", "contract"}:
                return None
            record_id = record["record_id"]
            if not isinstance(record_id, str) or not record_id or record_id != record_id.strip():
                return None
            if not isinstance(record["contract"], dict):
                return None
            fields = dict(record["contract"])
            fields["retrieved_at"] = _time(fields["retrieved_at"])
            if fields["retrieved_at"] > issued_at:
                return None
            contract = InstrumentContractSpec(**fields)
            record_identity = _identity(contract)
            if record_id in seen_ids or record_identity in seen_identities:
                return None
            seen_ids.add(record_id)
            seen_identities.add(record_identity)
            if record_identity == identity:
                match = (record_id, contract)
        if match is None:
            return None
        record_id, contract = match
        if self._is_active(key_id, snapshot_id, version, record_id) is not True:
            return None
        return CatalogEvidence(contract, record_id, version,
                               sha256(self._payload).hexdigest(), True, True)

import hashlib
import hmac
import json
import unittest
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone

from strategy.uts.authenticated_snapshot_catalog import AuthenticatedSnapshotCatalog
from strategy.uts.instrument_contract_resolver import UTSInstrumentContractResolver
from strategy.uts.instrument_contract_resolver import ContractIdentity, RouteBinding
from strategy.uts.market_profiles import InstrumentContractSpec

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)
CONTRACT = InstrumentContractSpec(
    symbol="RELIANCE", market_id="NSE_CASH", exchange_segment="NSE",
    instrument_type="EQUITY", instrument_token="2885", lot_size=1,
    quantity_step=1, point_value_per_quantity_unit=1.0, tick_size=0.05,
    product="I", source="BROKER_INSTRUMENT_MASTER", retrieved_at=NOW)
IDENTITY = ContractIdentity("NSE_CASH", "NSE", "EQUITY", "2885", "RELIANCE", "I")
ROUTE = RouteBinding("PAYTM_PRIMARY", "NSE", "I")

KEY = b"k" * 32


def record(contract=CONTRACT):
    fields = asdict(contract)
    fields["retrieved_at"] = contract.retrieved_at.isoformat()
    return {"record_id": "record-2885", "contract": fields}


def snapshot(records=None, **changes):
    data = {"key_id": "test-key", "snapshot_id": "snap-1", "version": "v1",
            "issued_at": NOW.isoformat(),
            "records": [record()] if records is None else records}
    data.update(changes)
    return json.dumps(data, sort_keys=True).encode()


def signature(payload):
    return hmac.new(KEY, payload, hashlib.sha256).hexdigest()


class SnapshotCatalogTests(unittest.TestCase):
    def catalog(self, payload=None, *, sig=None, active=None, keys=None):
        payload = snapshot() if payload is None else payload
        return AuthenticatedSnapshotCatalog(
            payload, signature(payload) if sig is None else sig,
            keys={"test-key": KEY} if keys is None else keys,
            is_active=(lambda *args: True) if active is None else active,
            clock=lambda: NOW)

    def resolve(self, catalog):
        return UTSInstrumentContractResolver(catalog).resolve(
            identity=IDENTITY, route=ROUTE, now_dt=NOW)

    def test_valid_signed_snapshot_resolves(self):
        result = self.resolve(self.catalog())
        self.assertEqual(result.status, "RESOLVED")
        self.assertEqual(result.contract, CONTRACT)
        self.assertEqual(result.digest, hashlib.sha256(snapshot()).hexdigest())

    def test_tampering_unknown_key_and_invalid_signature_fail(self):
        for catalog in (
            self.catalog(snapshot(version="v2"), sig=signature(snapshot())),
            self.catalog(sig="0" * 64),
            self.catalog(keys={"other": KEY}),
            self.catalog(keys={"test-key": b"short"}),
            self.catalog(snapshot(key_id="unknown")),
        ):
            self.assertEqual(self.resolve(catalog).status, "REJECTED")

    def test_stale_future_and_naive_snapshot_fail(self):
        for issued_at in ((NOW-timedelta(days=2)).isoformat(),
                          (NOW+timedelta(seconds=1)).isoformat(),
                          NOW.replace(tzinfo=None).isoformat()):
            self.assertEqual(self.resolve(self.catalog(
                snapshot(issued_at=issued_at))).status, "REJECTED")

    def test_missing_duplicate_and_mismatched_records_fail(self):
        duplicate = record()
        duplicate["record_id"] = "another-id"
        for records in ([], [record(), record()], [record(), duplicate],
                        [record(replace(CONTRACT, instrument_token="999"))],
                        [record(replace(CONTRACT, symbol="OTHER"))],
                        [record(replace(CONTRACT, product="C"))]):
            self.assertEqual(self.resolve(self.catalog(
                snapshot(records=records))).status, "REJECTED")

    def test_duplicate_json_keys_rejected_even_when_signed(self):
        payload = snapshot().replace(b'"version": "v1"',
                                     b'"version": "v1", "version": "v2"')
        self.assertEqual(self.resolve(self.catalog(payload)).status, "REJECTED")

    def test_revocation_rechecked_and_registry_failure_closed(self):
        state = {"active": True, "calls": []}
        def active(*args):
            state["calls"].append(args)
            return state["active"]
        catalog = self.catalog(active=active)
        self.assertEqual(self.resolve(catalog).status, "RESOLVED")
        self.assertEqual(state["calls"], [("test-key", "snap-1", "v1", "record-2885")])
        state["active"] = False
        self.assertEqual(self.resolve(catalog).status, "REJECTED")
        self.assertEqual(len(state["calls"]), 2)
        def unavailable(*args):
            raise RuntimeError("registry unavailable")
        self.assertEqual(self.resolve(self.catalog(active=unavailable)).status,
                         "REJECTED")

    def test_contract_timestamp_cannot_postdate_snapshot(self):
        future = replace(CONTRACT, retrieved_at=NOW+timedelta(seconds=1))
        self.assertEqual(self.resolve(self.catalog(
            snapshot(records=[record(future)]))).status, "REJECTED")

    def test_signed_but_stale_or_invalid_contract_rejected(self):
        for contract in (replace(CONTRACT, retrieved_at=NOW-timedelta(days=2)),
                         replace(CONTRACT, quantity_step=0),
                         replace(CONTRACT, source="FAKE")):
            self.assertEqual(self.resolve(self.catalog(
                snapshot(records=[record(contract)]))).status, "REJECTED")


if __name__ == "__main__":
    unittest.main()

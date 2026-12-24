import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from strategy.uts.instrument_master_ingestion import IngestionBatch, UTSInstrumentMasterIngestion
from strategy.uts.market_profiles import InstrumentContractSpec

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)
CONTRACT = InstrumentContractSpec(
    symbol="RELIANCE", market_id="NSE_CASH", exchange_segment="NSE",
    instrument_type="EQUITY", instrument_token="2885", lot_size=1,
    quantity_step=1, point_value_per_quantity_unit=1.0, tick_size=0.05,
    product="I", source="BROKER_INSTRUMENT_MASTER", retrieved_at=NOW)
BATCH = IngestionBatch("TEST_SOURCE", "v1", NOW, b"fixture",
                       (("record-2885", CONTRACT),))


class IngestionTests(unittest.TestCase):
    def validate(self, batch=BATCH, auth=lambda b: True, record=lambda b, i, c: True):
        return UTSInstrumentMasterIngestion(authenticate=auth, authorize_record=record).validate(
            batch, now_dt=NOW)

    def test_valid_fixture_returns_digest_and_immutable_records(self):
        digest, records = self.validate()
        self.assertEqual(digest, sha256(b"fixture").hexdigest())
        self.assertEqual(records, BATCH.records)

    def test_source_authentication_and_record_binding_fail_closed(self):
        for result in (False, None, 1):
            with self.subTest(result=result):
                with self.assertRaises(ValueError):
                    self.validate(auth=lambda b: result)
                with self.assertRaises(ValueError):
                    self.validate(record=lambda b, i, c: result)
        def unavailable(*args):
            raise RuntimeError("source verifier unavailable")
        with self.assertRaises(RuntimeError):
            self.validate(auth=unavailable)

    def test_stale_future_naive_and_mismatched_timestamps_rejected(self):
        for dt in (NOW-timedelta(days=2), NOW+timedelta(seconds=1),
                   NOW.replace(tzinfo=None)):
            with self.subTest(dt=dt), self.assertRaises(ValueError):
                self.validate(replace(BATCH, retrieved_at=dt))
        with self.assertRaises(ValueError):
            self.validate(replace(BATCH, records=(("id", replace(
                CONTRACT, retrieved_at=NOW-timedelta(seconds=1))),)))

    def test_duplicate_identity_id_and_token_rejected(self):
        other = replace(CONTRACT, symbol="OTHER")
        for records in ((("id", CONTRACT), ("id", other)),
                        (("id", CONTRACT), ("other-id", CONTRACT)),
                        (("id", CONTRACT), ("other-id", other))):
            with self.subTest(records=records), self.assertRaises(ValueError):
                self.validate(replace(BATCH, records=records))

    def test_unverified_derivatives_and_bad_metadata_rejected(self):
        for contract in (replace(CONTRACT, market_id="NSE_FNO", exchange_segment="NFO",
                                 instrument_type="FUTURE", expiry="2027-01-01"),
                         replace(CONTRACT, source="FAKE"),
                         replace(CONTRACT, quantity_step=0),
                         replace(CONTRACT, symbol="reliance")):
            with self.subTest(contract=contract), self.assertRaises(ValueError):
                self.validate(replace(BATCH, records=(("id", contract),)))

    def test_empty_mutable_and_missing_payload_rejected(self):
        for batch in (replace(BATCH, raw_payload=b""), replace(BATCH, records=()),
                      replace(BATCH, records=list(BATCH.records))):
            with self.subTest(batch=batch), self.assertRaises(ValueError):
                self.validate(batch)


    def test_ingestion_to_signed_catalog_resolution_and_revocation(self):
        import hmac
        import json
        from dataclasses import asdict
        from strategy.uts.authenticated_snapshot_catalog import AuthenticatedSnapshotCatalog
        from strategy.uts.instrument_contract_resolver import (
            ContractIdentity, RouteBinding, UTSInstrumentContractResolver)

        digest, records = self.validate()
        self.assertEqual(digest, sha256(BATCH.raw_payload).hexdigest())
        fields = asdict(records[0][1])
        fields["retrieved_at"] = fields["retrieved_at"].isoformat()
        payload = json.dumps({
            "key_id": "test-key", "snapshot_id": "fixture-snapshot",
            "version": BATCH.source_version, "issued_at": NOW.isoformat(),
            "records": [{"record_id": records[0][0], "contract": fields}],
        }, sort_keys=True).encode()
        key = b"k" * 32
        signature = hmac.new(key, payload, sha256).hexdigest()
        active = [True]
        catalog = AuthenticatedSnapshotCatalog(
            payload, signature, keys={"test-key": key},
            is_active=lambda *args: active[0], clock=lambda: NOW)
        resolver = UTSInstrumentContractResolver(catalog)
        identity = ContractIdentity("NSE_CASH", "NSE", "EQUITY", "2885", "RELIANCE", "I")
        route = RouteBinding("FIXTURE_ROUTE", "NSE", "I")
        def resolve():
            return resolver.resolve(identity=identity, route=route, now_dt=NOW)
        self.assertEqual(resolve().status, "RESOLVED")
        active[0] = False
        self.assertEqual(resolve().status, "REJECTED")


if __name__ == "__main__":
    unittest.main()

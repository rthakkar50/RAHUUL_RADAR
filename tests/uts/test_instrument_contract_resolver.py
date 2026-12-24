import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from strategy.uts.instrument_contract_resolver import (
    CatalogEvidence, ContractIdentity, RouteBinding, UTSInstrumentContractResolver,
)
from strategy.uts.market_profiles import InstrumentContractSpec

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)
CONTRACT = InstrumentContractSpec(
    symbol="RELIANCE", market_id="NSE_CASH", exchange_segment="NSE",
    instrument_type="EQUITY", instrument_token="2885", lot_size=1,
    quantity_step=1, point_value_per_quantity_unit=1.0, tick_size=0.05,
    product="I", source="BROKER_INSTRUMENT_MASTER", retrieved_at=NOW)
IDENTITY = ContractIdentity("NSE_CASH", "NSE", "EQUITY", "2885", "RELIANCE", "I")
ROUTE = RouteBinding("PAYTM_PRIMARY", "NSE", "I")
EVIDENCE = CatalogEvidence(CONTRACT, "record-2885", "v1", "a"*64, True, True)


class Catalog:
    def __init__(self, evidence=EVIDENCE):
        self.evidence = evidence
        self.calls = 0
    def lookup(self, identity):
        self.calls += 1
        if isinstance(self.evidence, Exception):
            raise self.evidence
        return self.evidence


class ResolverTests(unittest.TestCase):
    def test_exact_record_resolves(self):
        result = UTSInstrumentContractResolver(Catalog()).resolve(
            identity=IDENTITY, route=ROUTE, now_dt=NOW)
        self.assertEqual(result.status, "RESOLVED")
        self.assertEqual(result.contract, CONTRACT)

    def test_missing_forged_revoked_and_failed_catalog(self):
        for item in (None, RuntimeError(), replace(EVIDENCE, verified=False),
                     replace(EVIDENCE, active=False), replace(EVIDENCE, digest="fake"),
                     replace(EVIDENCE, verified=1)):
            with self.subTest(item=item):
                result = UTSInstrumentContractResolver(Catalog(item)).resolve(
                    identity=IDENTITY, route=ROUTE, now_dt=NOW)
                self.assertEqual(result.status, "REJECTED")
                self.assertIsNone(result.contract)

    def test_wrong_token_symbol_product_and_route(self):
        for contract in (replace(CONTRACT, instrument_token="999"),
                         replace(CONTRACT, symbol="OTHER"),
                         replace(CONTRACT, product="C")):
            result = UTSInstrumentContractResolver(Catalog(
                replace(EVIDENCE, contract=contract))).resolve(
                    identity=IDENTITY, route=ROUTE, now_dt=NOW)
            self.assertEqual(result.status, "REJECTED")
        catalog = Catalog()
        result = UTSInstrumentContractResolver(catalog).resolve(
            identity=IDENTITY, route=replace(ROUTE, product="C"), now_dt=NOW)
        self.assertEqual(result.status, "REJECTED")
        self.assertEqual(catalog.calls, 0)

    def test_stale_future_and_invalid_metadata(self):
        for contract in (replace(CONTRACT, retrieved_at=NOW-timedelta(days=2)),
                         replace(CONTRACT, retrieved_at=NOW+timedelta(days=2)),
                         replace(CONTRACT, quantity_step=0),
                         replace(CONTRACT, source="FAKE")):
            result = UTSInstrumentContractResolver(Catalog(
                replace(EVIDENCE, contract=contract))).resolve(
                    identity=IDENTITY, route=ROUTE, now_dt=NOW)
            self.assertEqual(result.status, "REJECTED")

    def test_revocation_is_rechecked(self):
        catalog = Catalog()
        resolver = UTSInstrumentContractResolver(catalog)
        self.assertEqual(resolver.resolve(identity=IDENTITY, route=ROUTE, now_dt=NOW).status,
                         "RESOLVED")
        catalog.evidence = replace(EVIDENCE, active=False)
        self.assertEqual(resolver.resolve(identity=IDENTITY, route=ROUTE, now_dt=NOW).status,
                         "REJECTED")
        self.assertEqual(catalog.calls, 2)


if __name__ == "__main__":
    unittest.main()

import json
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from strategy.uts.angel_master_receipt import ANGEL_MASTER_URL, AngelMasterReceipt
from strategy.uts.angel_exchange_reconciliation import (
    ExchangeCashReference, ExchangeReferenceBatch, acquire_angel_cash_offline,
    reconcile_angel_cash,
)

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)
PAYLOAD = json.dumps([{"token": "2885", "symbol": "RELIANCE-EQ", "exch_seg": "NSE",
    "instrumenttype": "", "expiry": "", "lotsize": "1", "tick_size": "0.05"}]).encode()
RECEIPT = AngelMasterReceipt(ANGEL_MASTER_URL, NOW, 200, "application/json",
                            len(PAYLOAD), sha256(PAYLOAD).hexdigest())
REFERENCE = ExchangeReferenceBatch("synthetic-exchange", NOW, b"synthetic exchange bytes",
    (ExchangeCashReference("RELIANCE", 1, Decimal("0.05")),))


def acquire():
    return acquire_angel_cash_offline(PAYLOAD, RECEIPT, approve_receipt=lambda *a: True,
                                      decode_tick=Decimal)[1]


def reconcile(records, reference=REFERENCE, approve=lambda *a: True, now=NOW):
    return reconcile_angel_cash(records, reference, now_dt=now, approve_reference=approve)


class ReconciliationTests(unittest.TestCase):
    def test_synthetic_exact_match(self):
        digest, records = acquire_angel_cash_offline(PAYLOAD, RECEIPT,
            approve_receipt=lambda *a: True, decode_tick=Decimal)
        self.assertEqual(digest, sha256(PAYLOAD).hexdigest())
        self.assertEqual(reconcile(records), sha256(REFERENCE.raw_payload).hexdigest())

    def test_tampered_payload_rejected_before_parser(self):
        with self.assertRaises(ValueError):
            acquire_angel_cash_offline(PAYLOAD+b" ", RECEIPT,
                approve_receipt=lambda *a: self.fail(), decode_tick=Decimal)

    def test_lot_tick_coverage_and_duplicate_reference_fail(self):
        for ref in (ExchangeCashReference("RELIANCE", 2, Decimal("0.05")),
                    ExchangeCashReference("RELIANCE", 1, Decimal("0.01")),
                    ExchangeCashReference("OTHER", 1, Decimal("0.05"))):
            with self.assertRaises(ValueError):
                reconcile(acquire(), replace(REFERENCE, records=(ref,)))
        with self.assertRaises(ValueError):
            reconcile(acquire(), replace(REFERENCE, records=REFERENCE.records*2))

    def test_approval_freshness_and_duplicate_broker_fail(self):
        with self.assertRaises(ValueError):
            reconcile(acquire(), approve=lambda *a: 1)
        with self.assertRaises(ValueError):
            reconcile(acquire(), now=datetime(2026, 12, 26, tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            reconcile(acquire()*2)


if __name__ == "__main__":
    unittest.main()

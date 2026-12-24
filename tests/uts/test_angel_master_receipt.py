import unittest
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from strategy.uts.angel_master_receipt import (
    ANGEL_MASTER_URL, AngelMasterReceipt, verify_angel_master_receipt,
)

PAYLOAD = b'[{"synthetic":true}]'
RECEIPT = AngelMasterReceipt(
    ANGEL_MASTER_URL, datetime(2026, 12, 24, tzinfo=timezone.utc),
    200, "application/json", len(PAYLOAD), sha256(PAYLOAD).hexdigest(),
)


class ReceiptTests(unittest.TestCase):
    def test_exact_bytes_and_independent_approval(self):
        calls = []
        def approve(receipt, digest):
            calls.append((receipt, digest))
            return True
        self.assertEqual(verify_angel_master_receipt(PAYLOAD, RECEIPT, approve=approve),
                         RECEIPT.payload_sha256)
        self.assertEqual(calls, [(RECEIPT, RECEIPT.payload_sha256)])

    def test_tampering_and_invalid_metadata_fail_before_approval(self):
        bad = [replace(RECEIPT, source_url=ANGEL_MASTER_URL + "?x"),
               replace(RECEIPT, retrieved_at=RECEIPT.retrieved_at.replace(tzinfo=None)),
               replace(RECEIPT, http_status=302), replace(RECEIPT, byte_length=1),
               replace(RECEIPT, content_type=""), replace(RECEIPT, payload_sha256="0" * 64)]
        for receipt in bad:
            with self.subTest(receipt=receipt), self.assertRaises(ValueError):
                verify_angel_master_receipt(PAYLOAD, receipt, approve=lambda *args: self.fail())
        with self.assertRaises(ValueError):
            verify_angel_master_receipt(PAYLOAD + b" ", RECEIPT, approve=lambda *args: self.fail())

    def test_truthy_or_missing_approval_fails(self):
        for approve in (None, lambda *args: 1, lambda *args: False):
            with self.assertRaises(ValueError):
                verify_angel_master_receipt(PAYLOAD, RECEIPT, approve=approve)


if __name__ == "__main__":
    unittest.main()

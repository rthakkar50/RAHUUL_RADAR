import json
import unittest
from datetime import datetime, timezone
from hashlib import sha256
from strategy.uts.angel_master_receipt import ANGEL_MASTER_URL, AngelMasterReceipt
from strategy.uts.angel_tick_profile import profile_angel_cash_ticks


def fixture(ticks):
    payload = json.dumps([{"exch_seg": "NSE", "symbol": f"TEST{i}-EQ",
        "instrumenttype": "", "expiry": "", "tick_size": tick} for i, tick in enumerate(ticks)]).encode()
    receipt = AngelMasterReceipt(ANGEL_MASTER_URL, datetime(2026, 12, 24, tzinfo=timezone.utc),
        200, "application/json", len(payload), sha256(payload).hexdigest())
    return payload, receipt


class TickProfileTests(unittest.TestCase):
    def test_preserves_raw_values_without_unit_conversion(self):
        payload, receipt = fixture(["5.000000", "1.000000", "5.000000"])
        self.assertEqual(profile_angel_cash_ticks(payload, receipt, approve_receipt=lambda *a: True),
                         (("1.000000", 1), ("5.000000", 2)))

    def test_invalid_values_and_tampering_rejected(self):
        for raw in ("NaN", "-1", "", "invalid"):
            payload, receipt = fixture([raw])
            with self.assertRaises(ValueError):
                profile_angel_cash_ticks(payload, receipt, approve_receipt=lambda *a: True)
        payload, receipt = fixture(["5.000000"])
        with self.assertRaises(ValueError):
            profile_angel_cash_ticks(payload+b" ", receipt, approve_receipt=lambda *a: self.fail())
        with self.assertRaises(ValueError):
            profile_angel_cash_ticks(payload, receipt, approve_receipt=lambda *a: 1)


if __name__ == "__main__":
    unittest.main()

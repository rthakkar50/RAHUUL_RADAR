import unittest

from strategy.uts.nse_cm_market_state import classify_nse_cm_market_state


class NSECMMarketStateTests(unittest.TestCase):
    def classify(self, permitted="1", status="2", eligible="1"):
        return classify_nse_cm_market_state(
            permitted_to_trade_raw=permitted,
            normal_market_status_raw=status,
            normal_market_eligibility_raw=eligible,
        )

    def test_interprets_documented_normal_market_states(self):
        expected = {
            "1": "PREOPEN_ONLY",
            "2": "OPEN",
            "3": "SUSPENDED",
            "4": "PREOPEN_EXTENDED",
            "5": "STOCK_OPEN_WITH_MARKET",
            "6": "PRICE_DISCOVERY_PREOPEN_ELIGIBLE",
        }
        for raw, state in expected.items():
            with self.subTest(raw=raw):
                result = self.classify(status=raw)
                self.assertEqual(result.normal_market_status, state)
                self.assertFalse(result.live_order_authorized)

    def test_normal_market_eligibility_is_distinct_from_status(self):
        eligible = self.classify(status="6", eligible="1")
        self.assertEqual(eligible.normal_market_eligibility, "ELIGIBLE")
        self.assertFalse(eligible.snapshot_open_state)
        self.assertFalse(eligible.live_order_authorized)

        not_eligible = self.classify(status="2", eligible="0")
        self.assertEqual(not_eligible.normal_market_eligibility, "NOT_ELIGIBLE")
        self.assertTrue(not_eligible.snapshot_open_state)
        self.assertFalse(not_eligible.live_order_authorized)

    def test_bse_exclusive_value_two_requires_alternate_venue_invocation(self):
        result = self.classify(permitted="2", status="2", eligible="1")
        self.assertEqual(
            result.venue_restriction,
            "BSE_EXCLUSIVE_REQUIRES_ALTERNATE_VENUE_INVOCATION",
        )
        self.assertFalse(result.live_order_authorized)

    def test_permitted_to_trade_values_are_explicit_but_not_live_authorization(self):
        expected = {
            "0": "LISTED_NOT_PERMITTED_TO_TRADE",
            "1": "PERMITTED_TO_TRADE",
            "2": "BSE_EXCLUSIVE_REQUIRES_ALTERNATE_VENUE_INVOCATION",
        }
        for raw, state in expected.items():
            with self.subTest(raw=raw):
                result = self.classify(permitted=raw)
                self.assertEqual(result.venue_restriction, state)
                self.assertFalse(result.live_order_authorized)

    def test_unknown_or_missing_values_fail_closed(self):
        cases = [
            {"permitted": "3"},
            {"permitted": ""},
            {"status": "7"},
            {"status": ""},
            {"eligible": "2"},
            {"eligible": ""},
        ]
        for case in cases:
            args = {"permitted": "1", "status": "2", "eligible": "1"}
            args.update(case)
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.classify(**args)


if __name__ == "__main__":
    unittest.main()

"""Tests for the dormant typed Paytm identity resolver in MarketDataManager."""

import csv
import io
import unittest

from market.market_data_manager import MarketDataManager
from market.paytm_identity import PaytmSecurityIdentity
from strategy.uts.paytm_security_master import (
    PAYTM_SECURITY_MASTER_FIELDS,
    PaytmSecurityMasterResolutionError,
    parse_paytm_security_master_csv,
)


def _make_csv(rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output, fieldnames=PAYTM_SECURITY_MASTER_FIELDS, lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(
        {name: row.get(name, "") for name in PAYTM_SECURITY_MASTER_FIELDS}
        for row in rows
    )
    return output.getvalue().encode("utf-8")


def _equity(security_id, symbol, name):
    return {
        "security_id": security_id,
        "symbol": symbol,
        "name": name,
        "series": "EQ",
        "tick_size": "5.0000",
        "lot_size": "1",
        "instrument_type": "ES",
        "segment": "E",
        "exchange": "NSE",
    }


def _index(security_id, name):
    return {
        "security_id": security_id,
        "symbol": "",
        "name": name,
        "series": "",
        "tick_size": "",
        "lot_size": "",
        "instrument_type": "I",
        "segment": "",
        "exchange": "NSE",
    }


class MarketDataManagerTypedPaytmIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows = [
            _equity("13", "ABB", "ABB India"),
            _index("13", "NIFTY"),
            _equity("25", "ADANIENT", "Adani Enterprises"),
            _index("25", "BANKNIFTY"),
        ]
        cls.catalogue = parse_paytm_security_master_csv(_make_csv(rows))

    def resolve(self, **kwargs):
        return MarketDataManager._resolve_paytm_candidate_identity(
            self.catalogue, **kwargs
        )

    def test_same_id_equity_and_index_resolve_to_distinct_typed_identities(self):
        abb = self.resolve(
            exchange="NSE", segment="E", instrument_type="ES", symbol="ABB"
        )
        nifty = self.resolve(
            exchange="NSE", segment="", instrument_type="I", index_name="NIFTY"
        )

        self.assertEqual(abb.identity_key, ("NSE", "E", "ES", "13"))
        self.assertEqual(nifty.identity_key, ("NSE", "", "I", "13"))
        self.assertNotEqual(abb.identity_key, nifty.identity_key)
        self.assertIsInstance(abb, PaytmSecurityIdentity)
        self.assertIsInstance(nifty, PaytmSecurityIdentity)

    def test_second_same_id_pair_remains_distinct(self):
        adanient = self.resolve(
            exchange="NSE", segment="E", instrument_type="ES", symbol="ADANIENT"
        )
        banknifty = self.resolve(
            exchange="NSE", segment="", instrument_type="I", index_name="BANKNIFTY"
        )

        self.assertEqual(adanient.security_id, banknifty.security_id)
        self.assertNotEqual(adanient.identity_key, banknifty.identity_key)

    def test_unresolved_and_ambiguous_results_fail_closed(self):
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            self.resolve(
                exchange="NSE", segment="E", instrument_type="ES", symbol="MISSING"
            )

        duplicate_catalogue = parse_paytm_security_master_csv(
            _make_csv(
                [
                    _equity("100", "DUPLICATE", "Duplicate one"),
                    {
                        **_equity("101", "DUPLICATE", "Duplicate two"),
                        "series": "BE",
                    },
                ]
            )
        )
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            MarketDataManager._resolve_paytm_candidate_identity(
                duplicate_catalogue,
                exchange="NSE",
                segment="E",
                instrument_type="ES",
                symbol="DUPLICATE",
            )

    def test_index_resolution_requires_blank_segment_and_exact_index_name(self):
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            self.resolve(
                exchange="NSE", segment="E", instrument_type="I", index_name="NIFTY"
            )
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            self.resolve(exchange="NSE", segment="", instrument_type="I")

    def test_contract_resolution_requires_symbol_and_segment(self):
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            self.resolve(exchange="NSE", segment="E", instrument_type="ES")
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            self.resolve(exchange="NSE", segment="", instrument_type="ES", symbol="ABB")

    def test_wrong_catalogue_type_is_rejected(self):
        with self.assertRaises(TypeError):
            MarketDataManager._resolve_paytm_candidate_identity(
                [], exchange="NSE", segment="E", instrument_type="ES", symbol="ABB"
            )

    def test_candidate_resolution_does_not_claim_source_approval(self):
        identity = self.resolve(
            exchange="NSE", segment="E", instrument_type="ES", symbol="ABB"
        )
        self.assertEqual(
            self.catalogue.approval_status, "PENDING_INDEPENDENT_REVIEW"
        )
        self.assertEqual(self.catalogue.source_authentication, "SOURCE_NOT_AUTHENTICATED")
        self.assertEqual(identity.security_id, "13")


if __name__ == "__main__":
    unittest.main()

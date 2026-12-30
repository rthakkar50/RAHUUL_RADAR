import csv
import io
import unittest
from datetime import datetime, timezone
from hashlib import sha256

from strategy.uts.paytm_security_master_capture import (
    PaytmSecurityMasterCapture,
    PaytmSecurityMasterReceipt,
)
from strategy.uts.paytm_security_master import (
    PAYTM_SECURITY_MASTER_FIELDS,
    PaytmSecurityMasterParseError,
    PaytmSecurityMasterRecord,
    PaytmSecurityMasterResolutionError,
    parse_paytm_security_master_capture,
    parse_paytm_security_master_csv,
)


def make_csv(rows, *, fields=PAYTM_SECURITY_MASTER_FIELDS):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(
        {name: row.get(name, "") for name in fields}
        for row in rows
    )
    return output.getvalue().encode("utf-8")


def base_row(**updates):
    row = {name: "" for name in PAYTM_SECURITY_MASTER_FIELDS}
    row.update(
        {
            "security_id": "12345",
            "symbol": "RELIANCE",
            "name": "Reliance Industries",
            "series": "EQ",
            "tick_size": "5.0000",
            "lot_size": "1",
            "instrument_type": "ES",
            "segment": "E",
            "exchange": "NSE",
            "upper_limit": "",
            "lower_limit": "",
            "expiry_date": "",
            "strike_price": "",
            "freeze_quantity": "",
        }
    )
    row.update(updates)
    return row


class PaytmSecurityMasterParserTests(unittest.TestCase):
    def test_parses_observed_schema_and_preserves_values_as_strings(self):
        payload = make_csv([base_row(security_id="00123")])
        catalogue = parse_paytm_security_master_csv(payload)

        self.assertEqual(len(catalogue.records), 1)
        record = catalogue.records[0]
        self.assertEqual(record.security_id, "00123")
        self.assertIsInstance(record.security_id, str)
        self.assertEqual(record.tick_size, "5.0000")
        self.assertEqual(record.lot_size, "1")
        self.assertEqual(record.record_kind, "CONTRACT_CANDIDATE")
        self.assertEqual(catalogue.source_sha256, sha256(payload).hexdigest())
        self.assertIsNone(catalogue.source_file_name)
        self.assertEqual(catalogue.approval_status, "PENDING_INDEPENDENT_REVIEW")
        self.assertEqual(catalogue.source_authentication, "SOURCE_NOT_AUTHENTICATED")

    def test_allows_observed_index_reference_rows_with_blank_contract_fields(self):
        index_row = base_row(
            security_id="13",
            symbol="",
            name="NIFTY",
            series="",
            tick_size="",
            lot_size="",
            instrument_type="I",
            segment="",
        )
        catalogue = parse_paytm_security_master_csv(make_csv([index_row]))

        self.assertEqual(catalogue.records[0].record_kind, "INDEX_REFERENCE")
        self.assertEqual(catalogue.records[0].segment, "")
        self.assertEqual(catalogue.records[0].symbol, "")

    def test_security_id_is_not_a_global_identity_without_exchange_and_type(self):
        equity = base_row(security_id="13", symbol="ABB")
        index_row = base_row(
            security_id="13",
            symbol="",
            name="NIFTY",
            series="",
            tick_size="",
            lot_size="",
            instrument_type="I",
            segment="",
        )
        catalogue = parse_paytm_security_master_csv(make_csv([equity, index_row]))

        self.assertEqual(len(catalogue.records), 2)
        self.assertEqual(
            catalogue.find_by_identity(
                exchange="NSE", segment="E", instrument_type="ES", security_id="13"
            ).symbol,
            "ABB",
        )
        self.assertEqual(
            catalogue.find_by_identity(
                exchange="NSE", segment="", instrument_type="I", security_id="13"
            ).name,
            "NIFTY",
        )

    def test_duplicate_index_ids_do_not_misclassify_equity_symbol_resolution(self):
        abb = base_row(security_id="13", symbol="ABB", name="ABB India")
        adanient = base_row(
            security_id="25", symbol="ADANIENT", name="Adani Enterprises"
        )
        nifty = base_row(
            security_id="13",
            symbol="",
            name="NIFTY",
            series="",
            tick_size="",
            lot_size="",
            instrument_type="I",
            segment="",
        )
        banknifty = base_row(
            security_id="25",
            symbol="",
            name="BANKNIFTY",
            series="",
            tick_size="",
            lot_size="",
            instrument_type="I",
            segment="",
        )
        catalogue = parse_paytm_security_master_csv(
            make_csv([abb, adanient, nifty, banknifty])
        )

        resolved_abb = catalogue.resolve_unique_by_symbol(
            "ABB",
            exchange="NSE",
            segment="E",
            instrument_type="ES",
        )
        resolved_adani = catalogue.resolve_unique_by_symbol(
            "ADANIENT",
            exchange="NSE",
            segment="E",
            instrument_type="ES",
        )
        self.assertEqual((resolved_abb.security_id, resolved_abb.instrument_type), ("13", "ES"))
        self.assertEqual((resolved_adani.security_id, resolved_adani.instrument_type), ("25", "ES"))
        self.assertEqual(
            catalogue.find_index_by_name("NIFTY")[0].security_id, "13"
        )
        self.assertEqual(
            catalogue.find_index_by_name("BANKNIFTY")[0].security_id, "25"
        )
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            catalogue.resolve_unique_by_symbol(
                "NIFTY",
                exchange="NSE",
                segment="",
                instrument_type="I",
            )

    def test_repeated_derivative_symbol_is_preserved_as_ambiguous_candidates(self):
        symbol = "NIFTY-Jan2027-24400-CE"
        first = base_row(
            security_id="59869",
            symbol=symbol,
            name="NIFTY 25 JAN 24400 CALL",
            instrument_type="OPTIDX",
            segment="D",
            expiry_date="2027-01-25 14:00:00",
            strike_price="24400.0",
            lot_size="65",
        )
        second = base_row(
            security_id="43957",
            symbol=symbol,
            name="NIFTY 05 JAN 24400 CALL",
            instrument_type="OPTIDX",
            segment="D",
            expiry_date="2027-01-05 14:00:00",
            strike_price="24400.0",
            lot_size="65",
        )
        catalogue = parse_paytm_security_master_csv(make_csv([first, second]))

        matches = catalogue.find_by_symbol(
            symbol, exchange="NSE", segment="D", instrument_type="OPTIDX"
        )
        self.assertEqual(len(matches), 2)
        self.assertEqual(
            len(
                catalogue.find_by_symbol(
                    symbol,
                    exchange="NSE",
                    segment="D",
                    instrument_type="OPTIDX",
                    expiry_date="2027-01-05 14:00:00",
                )
            ),
            1,
        )

    def test_rejects_duplicate_composite_identity(self):
        first = base_row(security_id="100")
        second = base_row(security_id="100", symbol="TCS", name="TCS")
        with self.assertRaisesRegex(PaytmSecurityMasterParseError, "Duplicate Paytm identity"):
            parse_paytm_security_master_csv(make_csv([first, second]))

    def test_rejects_missing_identity_fields(self):
        with self.assertRaisesRegex(PaytmSecurityMasterParseError, "identity fields"):
            parse_paytm_security_master_csv(
                make_csv([base_row(security_id="", symbol="RELIANCE")])
            )

    def test_rejects_missing_contract_fields_but_not_index_reference_blanks(self):
        with self.assertRaisesRegex(PaytmSecurityMasterParseError, "contract fields"):
            parse_paytm_security_master_csv(
                make_csv([base_row(tick_size="", lot_size="")])
            )

    def test_rejects_unreviewed_instrument_type(self):
        with self.assertRaisesRegex(PaytmSecurityMasterParseError, "unreviewed instrument_type"):
            parse_paytm_security_master_csv(
                make_csv([base_row(instrument_type="NEWTYPE")])
            )

    def test_rejects_header_set_drift(self):
        fields = tuple(name for name in PAYTM_SECURITY_MASTER_FIELDS if name != "freeze_quantity")
        with self.assertRaisesRegex(PaytmSecurityMasterParseError, "header set"):
            parse_paytm_security_master_csv(make_csv([base_row()], fields=fields))

    def test_binds_parsing_to_exact_capture_receipt_when_supplied(self):
        payload = make_csv([base_row()])
        receipt = PaytmSecurityMasterReceipt(
            file_name="security_master.csv",
            source_url="https://developer.paytmmoney.com/data/v1/scrips/security_master.csv",
            retrieved_at=datetime(2026, 12, 26, tzinfo=timezone.utc),
            http_status=200,
            content_type="text/csv",
            byte_length=len(payload),
            payload_sha256=sha256(payload).hexdigest(),
            final_url="https://developer.paytmmoney.com/data/v1/scrips/security_master.csv",
            redirect_chain=(),
            content_length_header=len(payload),
            csv_headers=PAYTM_SECURITY_MASTER_FIELDS,
            csv_row_count=1,
        )
        catalogue = parse_paytm_security_master_capture(
            PaytmSecurityMasterCapture(payload=payload, receipt=receipt)
        )
        self.assertEqual(catalogue.source_file_name, "security_master.csv")
        self.assertEqual(catalogue.source_sha256, receipt.payload_sha256)
        self.assertEqual(catalogue.approval_status, "PENDING_INDEPENDENT_REVIEW")
        self.assertEqual(
            catalogue.source_authentication,
            "RECEIPT_INTEGRITY_VERIFIED_NOT_SOURCE_AUTHENTICATED",
        )

    def test_rejects_receipt_that_does_not_match_exact_payload(self):
        payload = make_csv([base_row()])
        receipt = PaytmSecurityMasterReceipt(
            file_name="security_master.csv",
            source_url="https://developer.paytmmoney.com/data/v1/scrips/security_master.csv",
            retrieved_at=datetime(2026, 12, 26, tzinfo=timezone.utc),
            http_status=200,
            content_type="text/csv",
            byte_length=len(payload),
            payload_sha256="0" * 64,
            final_url="https://developer.paytmmoney.com/data/v1/scrips/security_master.csv",
            redirect_chain=(),
            content_length_header=len(payload),
            csv_headers=PAYTM_SECURITY_MASTER_FIELDS,
            csv_row_count=1,
        )
        with self.assertRaisesRegex(PaytmSecurityMasterParseError, "receipt does not verify"):
            parse_paytm_security_master_capture(
                PaytmSecurityMasterCapture(payload=payload, receipt=receipt)
            )


    def test_accepts_all_instrument_types_observed_in_the_capture_profile(self):
        rows = [
            base_row(security_id="1", symbol="CASH", instrument_type="ES", segment="E"),
            base_row(security_id="2", symbol="FUND", instrument_type="ETF", segment="E"),
            base_row(security_id="3", symbol="BANK-FUT", instrument_type="FUTIDX", segment="D"),
            base_row(security_id="4", symbol="STOCK-FUT", instrument_type="FUTSTK", segment="D"),
            base_row(
                security_id="5", symbol="", name="NIFTY", series="",
                tick_size="", lot_size="", instrument_type="I", segment="",
            ),
            base_row(
                security_id="6", symbol="BANK-OPT", instrument_type="OPTIDX",
                segment="D", expiry_date="2027-01-05 14:00:00",
                strike_price="50000.0", lot_size="15",
            ),
            base_row(
                security_id="7", symbol="STOCK-OPT", instrument_type="OPTSTK",
                segment="D", expiry_date="2027-01-05 14:00:00",
                strike_price="1000.0", lot_size="100",
            ),
        ]
        catalogue = parse_paytm_security_master_csv(make_csv(rows))

        self.assertEqual(len(catalogue.records), 7)
        self.assertEqual(
            {record.instrument_type for record in catalogue.records},
            {"ES", "ETF", "FUTIDX", "FUTSTK", "I", "OPTIDX", "OPTSTK"},
        )

    def test_same_security_id_in_different_exchanges_has_distinct_identity(self):
        nse = base_row(security_id="79", symbol="ALEMBICLTD", exchange="NSE")
        bse = base_row(security_id="79", symbol="ALEMBIC", exchange="BSE")
        catalogue = parse_paytm_security_master_csv(make_csv([nse, bse]))

        self.assertEqual(len(catalogue.records), 2)
        self.assertEqual(
            catalogue.find_by_identity(
                exchange="NSE", segment="E", instrument_type="ES", security_id="79"
            ).symbol,
            "ALEMBICLTD",
        )
        self.assertEqual(
            catalogue.find_by_identity(
                exchange="BSE", segment="E", instrument_type="ES", security_id="79"
            ).symbol,
            "ALEMBIC",
        )

    def test_symbol_lookup_is_scoped_to_exchange_and_segment(self):
        nse_equity = base_row(
            security_id="100", symbol="SAME", exchange="NSE",
            segment="E", instrument_type="ES",
        )
        bse_equity = base_row(
            security_id="101", symbol="SAME", exchange="BSE",
            segment="E", instrument_type="ES",
        )
        nse_derivative = base_row(
            security_id="102", symbol="SAME", exchange="NSE",
            segment="D", instrument_type="OPTIDX",
            expiry_date="2027-01-05 14:00:00", strike_price="100.0",
            lot_size="25",
        )
        catalogue = parse_paytm_security_master_csv(
            make_csv([nse_equity, bse_equity, nse_derivative])
        )

        self.assertEqual(
            len(catalogue.find_by_symbol("SAME", exchange="NSE", segment="E")), 1
        )
        self.assertEqual(
            catalogue.find_by_symbol("SAME", exchange="BSE", segment="E")[0].security_id,
            "101",
        )
        self.assertEqual(
            catalogue.find_by_symbol("SAME", exchange="NSE", segment="D")[0].security_id,
            "102",
        )


    def test_index_reference_lookup_uses_exact_name_without_inventing_symbol(self):
        nifty = base_row(
            security_id="13",
            symbol="",
            name="NIFTY",
            series="",
            tick_size="",
            lot_size="",
            instrument_type="I",
            segment="",
        )
        catalogue = parse_paytm_security_master_csv(make_csv([nifty]))

        matches = catalogue.find_index_by_name(" nifty ")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].security_id, "13")
        self.assertEqual(matches[0].symbol, "")
        self.assertEqual(matches[0].record_kind, "INDEX_REFERENCE")


    def test_rejects_duplicate_exchange_segment_security_id_across_types(self):
        equity = base_row(
            security_id="700", symbol="CASH-ONE",
            instrument_type="ES", segment="E",
        )
        etf = base_row(
            security_id="700", symbol="ETF-ONE",
            instrument_type="ETF", segment="E",
        )
        with self.assertRaisesRegex(
            PaytmSecurityMasterParseError,
            "Duplicate Paytm exchange/segment/security_id",
        ):
            parse_paytm_security_master_csv(make_csv([equity, etf]))


    def test_rejects_unreviewed_exchange(self):
        with self.assertRaisesRegex(PaytmSecurityMasterParseError, "unreviewed exchange"):
            parse_paytm_security_master_csv(
                make_csv([base_row(exchange="MCX")])
            )

    def test_rejects_unreviewed_segments_and_segmented_index_rows(self):
        with self.assertRaisesRegex(PaytmSecurityMasterParseError, "unreviewed segment"):
            parse_paytm_security_master_csv(
                make_csv([base_row(segment="X")])
            )

        index_row = base_row(
            security_id="13",
            symbol="",
            name="NIFTY",
            series="",
            tick_size="",
            lot_size="",
            instrument_type="I",
            segment="E",
        )
        with self.assertRaisesRegex(PaytmSecurityMasterParseError, "unreviewed segment"):
            parse_paytm_security_master_csv(make_csv([index_row]))


    def test_unique_symbol_resolver_rejects_missing_contract_scope(self):
        first = base_row(
            security_id="59869",
            symbol="NIFTY-Jan2027-24400-CE",
            name="NIFTY 25 JAN 24400 CALL",
            instrument_type="OPTIDX",
            segment="D",
            expiry_date="2027-01-25 14:00:00",
            strike_price="24400.0",
            lot_size="65",
        )
        second = base_row(
            security_id="43957",
            symbol="NIFTY-Jan2027-24400-CE",
            name="NIFTY 05 JAN 24400 CALL",
            instrument_type="OPTIDX",
            segment="D",
            expiry_date="2027-01-05 14:00:00",
            strike_price="24400.0",
            lot_size="65",
        )
        catalogue = parse_paytm_security_master_csv(make_csv([first, second]))

        with self.assertRaisesRegex(PaytmSecurityMasterResolutionError, "instrument_type is required"):
            catalogue.resolve_unique_by_symbol(
                "NIFTY-Jan2027-24400-CE",
                exchange="NSE",
                segment="D",
                instrument_type="",
            )
        with self.assertRaisesRegex(PaytmSecurityMasterResolutionError, "requires an exact expiry_date"):
            catalogue.resolve_unique_by_symbol(
                "NIFTY-Jan2027-24400-CE",
                exchange="NSE",
                segment="D",
                instrument_type="OPTIDX",
            )
        with self.assertRaisesRegex(PaytmSecurityMasterResolutionError, "requires an exact strike_price"):
            catalogue.resolve_unique_by_symbol(
                "NIFTY-Jan2027-24400-CE",
                exchange="NSE",
                segment="D",
                instrument_type="OPTIDX",
                expiry_date="2027-01-05 14:00:00",
            )
        with self.assertRaisesRegex(PaytmSecurityMasterResolutionError, "did not resolve"):
            catalogue.resolve_unique_by_symbol(
                "UNKNOWN",
                exchange="NSE",
                segment="D",
                instrument_type="OPTIDX",
                expiry_date="2027-01-05 14:00:00",
                strike_price="24400.0",
            )

    def test_unique_symbol_resolver_keeps_same_expiry_strike_candidates_ambiguous(self):
        first = base_row(
            security_id="59869",
            symbol="NIFTY-CONTRACT",
            name="NIFTY CALL CANDIDATE",
            instrument_type="OPTIDX",
            segment="D",
            expiry_date="2027-01-25 14:00:00",
            strike_price="24400.0",
            lot_size="65",
        )
        second = base_row(
            security_id="43957",
            symbol="NIFTY-CONTRACT",
            name="NIFTY PUT CANDIDATE",
            instrument_type="OPTIDX",
            segment="D",
            expiry_date="2027-01-25 14:00:00",
            strike_price="24400.0",
            lot_size="65",
        )
        catalogue = parse_paytm_security_master_csv(make_csv([first, second]))

        with self.assertRaisesRegex(PaytmSecurityMasterResolutionError, "ambiguous"):
            catalogue.resolve_unique_by_symbol(
                "NIFTY-CONTRACT",
                exchange="NSE",
                segment="D",
                instrument_type="OPTIDX",
                expiry_date="2027-01-25 14:00:00",
                strike_price="24400.0",
            )

    def test_unique_symbol_resolver_requires_expiry_for_futures(self):
        future = base_row(
            security_id="50001",
            symbol="NIFTY-FUT",
            name="NIFTY FUTURE",
            instrument_type="FUTIDX",
            segment="D",
            expiry_date="2027-01-28 14:00:00",
            strike_price="",
            lot_size="65",
        )
        catalogue = parse_paytm_security_master_csv(make_csv([future]))

        with self.assertRaisesRegex(PaytmSecurityMasterResolutionError, "requires an exact expiry_date"):
            catalogue.resolve_unique_by_symbol(
                "NIFTY-FUT",
                exchange="NSE",
                segment="D",
                instrument_type="FUTIDX",
            )

    def test_index_reference_cannot_be_resolved_as_an_executable_contract(self):
        index_row = base_row(
            security_id="13",
            symbol="",
            name="NIFTY",
            series="",
            tick_size="",
            lot_size="",
            instrument_type="I",
            segment="",
        )
        catalogue = parse_paytm_security_master_csv(make_csv([index_row]))

        with self.assertRaisesRegex(PaytmSecurityMasterResolutionError, "index-reference rows are not contract"):
            catalogue.resolve_unique_by_symbol(
                "NIFTY",
                exchange="NSE",
                segment="",
                instrument_type="I",
            )

    def test_equity_resolution_remains_available_with_explicit_type(self):
        equity = base_row(
            security_id="00123",
            symbol="RELIANCE",
            instrument_type="ES",
            segment="E",
            exchange="NSE",
        )
        catalogue = parse_paytm_security_master_csv(make_csv([equity]))

        resolved = catalogue.resolve_unique_by_symbol(
            "RELIANCE",
            exchange="NSE",
            segment="E",
            instrument_type="ES",
        )
        self.assertEqual(resolved.security_id, "00123")


    def test_unique_symbol_resolver_returns_only_exactly_filtered_contract(self):
        first = base_row(
            security_id="59869",
            symbol="NIFTY-Jan2027-24400-CE",
            name="NIFTY 25 JAN 24400 CALL",
            instrument_type="OPTIDX",
            segment="D",
            expiry_date="2027-01-25 14:00:00",
            strike_price="24400.0",
            lot_size="65",
        )
        second = base_row(
            security_id="43957",
            symbol="NIFTY-Jan2027-24400-CE",
            name="NIFTY 05 JAN 24400 CALL",
            instrument_type="OPTIDX",
            segment="D",
            expiry_date="2027-01-05 14:00:00",
            strike_price="24400.0",
            lot_size="65",
        )
        catalogue = parse_paytm_security_master_csv(make_csv([first, second]))

        resolved = catalogue.resolve_unique_by_symbol(
            "NIFTY-Jan2027-24400-CE",
            exchange="NSE",
            segment="D",
            instrument_type="OPTIDX",
            expiry_date="2027-01-05 14:00:00",
            strike_price="24400.0",
        )
        self.assertEqual(resolved.security_id, "43957")


    def test_identity_key_includes_segment(self):
        cash = base_row(
            security_id="900",
            symbol="ALPHA-CASH",
            name="Alpha Cash",
            instrument_type="ES",
            segment="E",
        )
        derivative = base_row(
            security_id="900",
            symbol="ALPHA-FUT",
            name="Alpha Future",
            instrument_type="FUTSTK",
            segment="D",
            expiry_date="2027-01-28 14:00:00",
            lot_size="1",
        )
        catalogue = parse_paytm_security_master_csv(make_csv([cash, derivative]))

        self.assertEqual(
            catalogue.find_by_identity(
                exchange="NSE",
                segment="E",
                instrument_type="ES",
                security_id="900",
            ).symbol,
            "ALPHA-CASH",
        )
        self.assertEqual(
            catalogue.find_by_identity(
                exchange="NSE",
                segment="D",
                instrument_type="FUTSTK",
                security_id="900",
            ).symbol,
            "ALPHA-FUT",
        )


    def test_identity_tuple_changes_when_only_segment_changes(self):
        equity_fields = base_row(
            security_id="990",
            symbol="SEGMENT-TEST",
            instrument_type="ES",
            segment="E",
        )
        derivative_fields = dict(equity_fields)
        derivative_fields["segment"] = "D"

        equity_record = PaytmSecurityMasterRecord(**equity_fields)
        derivative_record = PaytmSecurityMasterRecord(**derivative_fields)

        self.assertEqual(equity_record.exchange, derivative_record.exchange)
        self.assertEqual(equity_record.instrument_type, derivative_record.instrument_type)
        self.assertEqual(equity_record.security_id, derivative_record.security_id)
        self.assertNotEqual(equity_record.identity_key, derivative_record.identity_key)


if __name__ == "__main__":
    unittest.main()

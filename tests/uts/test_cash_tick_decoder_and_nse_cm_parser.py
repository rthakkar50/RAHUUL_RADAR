import csv
import gzip
import io
import unittest
from datetime import datetime, timezone
from decimal import Decimal

from strategy.uts.cash_tick_decoder import (
    decode_angel_nse_cash_tick_paise,
    decode_nse_mii_bid_interval_paise,
    parse_raw_tick_decimal,
)
from strategy.uts.nse_cm_mii_master_parser import parse_nse_cm_mii_master


FIELDS = [
    "FinInstrmId", "TckrSymb", "SctySrs", "ISIN",
    "NewBrdLotQty", "BidIntrvl", "TickSz", "UpdDt", "DelFlg",
    "PrtdToTrad", "SctyStsNrmlMkt", "ElgbltyNrmlMkt",
]
RETRIEVED_AT = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
NSE_UPDATE = "1482517061"  # 2026-12-23 18:17:41 UTC from the 1980 epoch.


def make_payload(records, fields=FIELDS):
    text = io.StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=fields)
    writer.writeheader()
    for record in records:
        writer.writerow(record)
    return gzip.compress(text.getvalue().encode("utf-8"))


def row(token, symbol, *, series="EQ", isin="INE000A01000",
        lot="1", tick="5", updated=NSE_UPDATE, deleted="N",
        permitted="1", status="2", eligible="1"):
    return {
        "FinInstrmId": token, "TckrSymb": symbol, "SctySrs": series,
        "ISIN": isin, "NewBrdLotQty": lot, "BidIntrvl": tick, "TickSz": "",
        "UpdDt": updated, "DelFlg": deleted, "PrtdToTrad": permitted,
        "SctyStsNrmlMkt": status, "ElgbltyNrmlMkt": eligible,
    }


class RawTickValidationTests(unittest.TestCase):
    def test_official_cm_paise_mapping_to_inr(self):
        expected = {
            "1": Decimal("0.01"),
            "5": Decimal("0.05"),
            "10": Decimal("0.10"),
            "50": Decimal("0.50"),
            "100": Decimal("1.00"),
            "500": Decimal("5.00"),
        }
        for raw, rupees in expected.items():
            with self.subTest(raw=raw):
                self.assertEqual(decode_nse_mii_bid_interval_paise(raw), rupees)
                self.assertEqual(decode_angel_nse_cash_tick_paise(raw), rupees)

    def test_source_specific_decoders_reject_invalid_tick_values(self):
        for raw in ("", "NaN", "Infinity", "0", "-1", "invalid"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    decode_nse_mii_bid_interval_paise(raw)
                with self.assertRaises(ValueError):
                    decode_angel_nse_cash_tick_paise(raw)

    def test_preserves_source_value_without_assigning_units(self):
        self.assertEqual(parse_raw_tick_decimal("5.000000"), Decimal("5"))
        self.assertEqual(parse_raw_tick_decimal("0.05"), Decimal("0.05"))

    def test_rejects_invalid_or_nonpositive_ticks(self):
        for raw in ("", " ", "NaN", "Infinity", "0", "-1", "bad"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_raw_tick_decimal(raw)
        with self.assertRaises(ValueError):
            parse_raw_tick_decimal(5)


class NSECashMasterParserTests(unittest.TestCase):
    def test_parses_active_eq_and_preserves_raw_tick_and_nse_epoch(self):
        payload = make_payload([
            row("13", "ABB", tick="50"),
            row("2885", "RELIANCE", tick="10", permitted="0", status="6"),
            row("999", "DELISTED", deleted="Y"),
            row("5000", "SAMPLE-BE", series="BE"),
        ])
        records = parse_nse_cm_mii_master(
            payload, retrieved_at=RETRIEVED_AT, decode_tick=parse_raw_tick_decimal
        )
        self.assertEqual([r.symbol for r in records], ["ABB", "RELIANCE"])
        self.assertEqual(records[0].token, "13")
        self.assertEqual(records[0].isin, "INE000A01000")
        self.assertEqual(records[0].lot_size, 1)
        self.assertEqual(records[0].tick_size, Decimal("50"))
        self.assertEqual(records[0].raw_bid_interval, "50")
        self.assertEqual(records[0].raw_tick_sz, "")
        self.assertEqual(records[1].permitted_to_trade_raw, "0")
        self.assertEqual(records[1].normal_market_status_raw, "6")
        self.assertEqual(records[1].normal_market_eligible_raw, "1")
        self.assertEqual(records[0].record_updated_at,
                         datetime(2026, 12, 23, 18, 17, 41, tzinfo=timezone.utc))

    def test_skips_non_eq_and_deleted_rows(self):
        payload = make_payload([
            row("13", "ABB"),
            row("20", "ABB-BE", series="BE"),
            row("21", "REMOVED", deleted="Y"),
        ])
        self.assertEqual(
            [r.symbol for r in parse_nse_cm_mii_master(
                payload, retrieved_at=RETRIEVED_AT, decode_tick=parse_raw_tick_decimal
            )],
            ["ABB"],
        )

    def test_requires_explicit_decoder(self):
        payload = make_payload([row("13", "ABB")])
        with self.assertRaises(TypeError):
            parse_nse_cm_mii_master(payload, retrieved_at=RETRIEVED_AT)

    def test_rejects_invalid_source_container_and_timestamp(self):
        with self.assertRaises(ValueError):
            parse_nse_cm_mii_master(b"not gzip", retrieved_at=RETRIEVED_AT,
                                    decode_tick=parse_raw_tick_decimal)
        with self.assertRaises(ValueError):
            parse_nse_cm_mii_master(gzip.compress(b"bad,csv\n"),
                                    retrieved_at=RETRIEVED_AT, decode_tick=parse_raw_tick_decimal)
        with self.assertRaises(ValueError):
            parse_nse_cm_mii_master(make_payload([row("13", "ABB")]),
                                    retrieved_at=datetime(2026, 12, 24),
                                    decode_tick=parse_raw_tick_decimal)
        with self.assertRaises(ValueError):
            parse_nse_cm_mii_master(gzip.compress(b"\xff"),
                                    retrieved_at=RETRIEVED_AT, decode_tick=parse_raw_tick_decimal)

    def test_rejects_duplicate_active_token_or_symbol(self):
        for records in (
            [row("13", "ABB"), row("13", "RELIANCE")],
            [row("13", "ABB"), row("14", "ABB")],
        ):
            with self.subTest(records=records), self.assertRaises(ValueError):
                parse_nse_cm_mii_master(make_payload(records), retrieved_at=RETRIEVED_AT,
                                        decode_tick=parse_raw_tick_decimal)

    def test_rejects_invalid_active_contract_fields(self):
        cases = [
            row("0", "ABB"),
            row("13", "bad symbol"),
            row("13", "ABB", lot="0"),
            row("13", "ABB", tick="0"),
            row("13", "ABB", updated="0"),
            row("13", "ABB", deleted="?"),
            row("13", "ABB", isin=""),
            row("13", "ABB", permitted=""),
            row("13", "ABB", status=""),
            row("13", "ABB", eligible=""),
        ]
        for record in cases:
            with self.subTest(record=record), self.assertRaises(ValueError):
                parse_nse_cm_mii_master(make_payload([record]), retrieved_at=RETRIEVED_AT,
                                        decode_tick=parse_raw_tick_decimal)

    def test_rejects_duplicate_or_incomplete_header(self):
        duplicate_fields = FIELDS + ["TckrSymb"]
        with self.assertRaises(ValueError):
            parse_nse_cm_mii_master(make_payload([], fields=duplicate_fields),
                                    retrieved_at=RETRIEVED_AT, decode_tick=parse_raw_tick_decimal)
        with self.assertRaises(ValueError):
            parse_nse_cm_mii_master(make_payload([row("13", "ABB")], fields=FIELDS[:-1]),
                                    retrieved_at=RETRIEVED_AT, decode_tick=parse_raw_tick_decimal)

    def test_returns_only_immutable_reference_rows(self):
        records = parse_nse_cm_mii_master(
            make_payload([row("13", "ABB")]), retrieved_at=RETRIEVED_AT,
            decode_tick=parse_raw_tick_decimal
        )
        with self.assertRaises((AttributeError, TypeError)):
            records[0].symbol = "MUTATED"


if __name__ == "__main__":
    unittest.main()

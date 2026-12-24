import json
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from strategy.uts.angel_instrument_master_parser import parse_angel_cash_master

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)
ROW = {"token": "2885", "symbol": "RELIANCE-EQ", "exch_seg": "NSE",
       "instrumenttype": "EQ", "expiry": "", "lotsize": "1", "tick_size": "0.05"}

def parse(rows, decoder=Decimal, timestamp=NOW):
    return parse_angel_cash_master(json.dumps(rows).encode(), retrieved_at=timestamp,
                                   decode_tick=decoder)

class AngelParserTests(unittest.TestCase):
    def test_valid_synthetic_cash_record(self):
        records = parse([ROW])
        self.assertIsInstance(records, tuple)
        token, contract = records[0]
        self.assertEqual(token, "2885")
        self.assertEqual(contract.symbol, "RELIANCE")
        self.assertEqual(contract.tick_size, 0.05)
        self.assertEqual(contract.quantity_step, 1)
        self.assertEqual(contract.retrieved_at, NOW)

    def test_official_sample_shape_accepts_blank_instrument_type(self):
        row = dict(ROW, instrumenttype="", tick_size="5.000000")
        records = parse([row], decoder=lambda value: Decimal(value) / Decimal(100))
        self.assertEqual(records[0][1].tick_size, 0.05)

    def test_missing_or_invalid_metadata(self):
        for field, value in (("token", "0"), ("lotsize", "0"), ("tick_size", ""),
                             ("tick_size", "NaN"), ("tick_size", "-1"),
                             ("tick_size", "1e9999"), ("expiry", None),
                             ("instrumenttype", None), ("symbol", "reliance-EQ")):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                parse([dict(ROW, **{field: value})])

    def test_duplicate_tokens_and_symbols_reject_whole_batch(self):
        for other in (dict(ROW), dict(ROW, symbol="OTHER-EQ"),
                      dict(ROW, token="999")):
            with self.assertRaises(ValueError):
                parse([ROW, other])

    def test_non_cash_records_are_not_published(self):
        other = dict(ROW, exch_seg="NFO", instrumenttype="FUTIDX")
        self.assertEqual(len(parse([other, ROW])), 1)
        with self.assertRaises(ValueError):
            parse([other])

    def test_duplicate_json_keys_and_invalid_timestamp(self):
        payload = json.dumps([ROW]).replace('"token": "2885"',
                                             '"token": "2885", "token": "999"').encode()
        with self.assertRaises(ValueError):
            parse_angel_cash_master(payload, retrieved_at=NOW, decode_tick=Decimal)
        with self.assertRaises(ValueError):
            parse([ROW], timestamp=NOW.replace(tzinfo=None))

    def test_decoder_must_be_explicit_and_return_decimal(self):
        with self.assertRaises(ValueError):
            parse([ROW], decoder=lambda value: 0.05)
        with self.assertRaises(ValueError):
            parse_angel_cash_master(json.dumps([ROW]).encode(), retrieved_at=NOW,
                                    decode_tick=None)

if __name__ == "__main__":
    unittest.main()

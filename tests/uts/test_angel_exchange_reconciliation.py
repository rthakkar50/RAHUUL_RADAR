import csv
import gzip
import json
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from strategy.uts.angel_master_receipt import ANGEL_MASTER_URL, AngelMasterReceipt
from strategy.uts.cash_tick_decoder import decode_angel_nse_cash_tick_paise
from strategy.uts.angel_exchange_reconciliation import (
    AngelCashMasterBatch, ExchangeCashReference, ExchangeReferenceBatch,
    RawInstrumentReconciliationResult, acquire_angel_cash_batch_offline,
    acquire_angel_cash_offline, reconcile_angel_cash,
    reconcile_angel_nse_cash_batches,
)
from strategy.uts.nse_cm_source_receipt import (
    NSECMSourceReceipt, acquire_nse_cm_mii_offline, NSE_REPORTS_PAGE,
)
from strategy.uts.angel_instrument_master_parser import (
    AngelCashRawRecord, parse_angel_cash_master_raw,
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


    def test_nse_mii_reference_requires_receipt_and_is_bound_to_raw_bytes(self):
        csv_text = (
            "FinInstrmId,TckrSymb,SctySrs,ISIN,NewBrdLotQty,BidIntrvl,TickSz,UpdDt,DelFlg,"
            "PrtdToTrad,SctyStsNrmlMkt,ElgbltyNrmlMkt\n"
            "2885,RELIANCE,EQ,INE002A01018,1,10,,1482517061,N,0,6,1\n"
        )
        nse_payload = gzip.compress(csv_text.encode())
        nse_name = "NSE_CM_security_23122026.csv.gz"
        nse_receipt = NSECMSourceReceipt(
            source_url=f"https://nsearchives.nseindia.com/content/cm/{nse_name}",
            report_page_url=NSE_REPORTS_PAGE,
            report_edition="NSE Listed securities",
            file_name=nse_name,
            retrieved_at=NOW,
            http_status=200,
            content_type="application/gzip",
            byte_length=len(nse_payload),
            payload_sha256=sha256(nse_payload).hexdigest(),
        )
        _, nse_batch = acquire_nse_cm_mii_offline(
            nse_payload, nse_receipt, approve_receipt=lambda *a: True
        )
        angel_payload = json.dumps([{
            "token": "2885", "symbol": "RELIANCE-EQ", "exch_seg": "NSE",
            "instrumenttype": "", "expiry": "", "lotsize": "1", "tick_size": "10",
        }]).encode()
        angel_receipt = AngelMasterReceipt(
            ANGEL_MASTER_URL, NOW, 200, "application/json", len(angel_payload),
            sha256(angel_payload).hexdigest(),
        )
        _, angel_records = acquire_angel_cash_offline(
            angel_payload, angel_receipt, approve_receipt=lambda *a: True,
            decode_tick=decode_angel_nse_cash_tick_paise,
        )
        self.assertEqual(
            reconcile_angel_cash(angel_records, nse_batch, now_dt=NOW,
                                 approve_reference=lambda *a: True),
            sha256(nse_payload).hexdigest(),
        )

        with self.assertRaises(ValueError):
            reconcile_angel_cash(angel_records, replace(nse_batch, source_receipt=None),
                                 now_dt=NOW, approve_reference=lambda *a: True)
        altered_row = replace(nse_batch.records[0], token="999999")
        with self.assertRaises(ValueError):
            reconcile_angel_cash(angel_records, replace(nse_batch, records=(altered_row,)),
                                 now_dt=NOW, approve_reference=lambda *a: True)


    def test_dual_source_reconciliation_reverifies_both_receipts_and_raw_payloads(self):
        csv_text = (
            "FinInstrmId,TckrSymb,SctySrs,ISIN,NewBrdLotQty,BidIntrvl,TickSz,UpdDt,DelFlg,"
            "PrtdToTrad,SctyStsNrmlMkt,ElgbltyNrmlMkt\n"
            "2885,RELIANCE,EQ,INE002A01018,1,10,,1482517061,N,0,6,1\n"
        )
        nse_payload = gzip.compress(csv_text.encode())
        nse_name = "NSE_CM_security_23122026.csv.gz"
        nse_receipt = NSECMSourceReceipt(
            source_url=f"https://nsearchives.nseindia.com/content/cm/{nse_name}",
            report_page_url=NSE_REPORTS_PAGE,
            report_edition="NSE Listed securities",
            file_name=nse_name,
            retrieved_at=NOW,
            http_status=200,
            content_type="application/gzip",
            byte_length=len(nse_payload),
            payload_sha256=sha256(nse_payload).hexdigest(),
        )
        _, nse_batch = acquire_nse_cm_mii_offline(
            nse_payload, nse_receipt, approve_receipt=lambda *a: True
        )
        angel_payload = json.dumps([{
            "token": "2885", "symbol": "RELIANCE-EQ", "exch_seg": "NSE",
            "instrumenttype": "", "expiry": "", "lotsize": "1", "tick_size": "10",
        }]).encode()
        angel_receipt = AngelMasterReceipt(
            ANGEL_MASTER_URL, NOW, 200, "application/json", len(angel_payload),
            sha256(angel_payload).hexdigest(),
        )
        angel_batch = acquire_angel_cash_batch_offline(
            angel_payload, angel_receipt, approve_receipt=lambda *a: True,
        )
        self.assertIsInstance(angel_batch, AngelCashMasterBatch)
        result = reconcile_angel_nse_cash_batches(
            angel_batch, nse_batch, now_dt=NOW,
            approve_angel_receipt=lambda *a: True,
            approve_nse_reference=lambda *a: True,
        )
        self.assertIsInstance(result, RawInstrumentReconciliationResult)
        self.assertEqual(result.angel_payload_sha256, sha256(angel_payload).hexdigest())
        self.assertEqual(result.nse_payload_sha256, sha256(nse_payload).hexdigest())
        self.assertEqual(result.matched_symbols, 1)
        self.assertTrue(result.tick_unit_mapping_crosschecked)
        self.assertFalse(result.production_catalog_approved)

        mismatched_tick_payload = json.dumps([{
            "token": "2885", "symbol": "RELIANCE-EQ", "exch_seg": "NSE",
            "instrumenttype": "", "expiry": "", "lotsize": "1", "tick_size": "5",
        }]).encode()
        mismatched_receipt = AngelMasterReceipt(
            ANGEL_MASTER_URL, NOW, 200, "application/json",
            len(mismatched_tick_payload), sha256(mismatched_tick_payload).hexdigest(),
        )
        mismatched_batch = acquire_angel_cash_batch_offline(
            mismatched_tick_payload, mismatched_receipt, approve_receipt=lambda *a: True,
        )
        with self.assertRaises(ValueError):
            reconcile_angel_nse_cash_batches(
                mismatched_batch, nse_batch, now_dt=NOW,
                approve_angel_receipt=lambda *a: True,
                approve_nse_reference=lambda *a: True,
            )

        with self.assertRaises(ValueError):
            reconcile_angel_nse_cash_batches(
                replace(angel_batch, raw_payload=angel_payload + b" "),
                nse_batch, now_dt=NOW, approve_angel_receipt=lambda *a: True,
                approve_nse_reference=lambda *a: True,
            )
        with self.assertRaises(ValueError):
            reconcile_angel_nse_cash_batches(
                replace(angel_batch, records=()), nse_batch, now_dt=NOW,
                approve_angel_receipt=lambda *a: True,
                approve_nse_reference=lambda *a: True,
            )
        with self.assertRaises(ValueError):
            reconcile_angel_nse_cash_batches(
                angel_batch,
                replace(
                    nse_batch,
                    retrieved_at=datetime(2026, 12, 23, tzinfo=timezone.utc),
                ),
                now_dt=NOW,
                approve_angel_receipt=lambda *a: True,
                approve_nse_reference=lambda *a: True,
            )
        with self.assertRaises(ValueError):
            reconcile_angel_nse_cash_batches(
                angel_batch, nse_batch, now_dt=NOW,
                approve_angel_receipt=lambda *a: 1,
                approve_nse_reference=lambda *a: True,
            )
        stale_receipt = replace(
            angel_batch.receipt, retrieved_at=datetime(2026, 12, 22, tzinfo=timezone.utc)
        )
        with self.assertRaises(ValueError):
            reconcile_angel_nse_cash_batches(
                replace(angel_batch, receipt=stale_receipt), nse_batch, now_dt=NOW,
                approve_angel_receipt=lambda *a: True,
                approve_nse_reference=lambda *a: True,
            )
        future_receipt = replace(
            angel_batch.receipt, retrieved_at=datetime(2026, 12, 25, tzinfo=timezone.utc)
        )
        with self.assertRaises(ValueError):
            reconcile_angel_nse_cash_batches(
                replace(angel_batch, receipt=future_receipt), nse_batch, now_dt=NOW,
                approve_angel_receipt=lambda *a: True,
                approve_nse_reference=lambda *a: True,
            )
        with self.assertRaises(ValueError):
            reconcile_angel_nse_cash_batches(
                angel_batch, nse_batch, now_dt=NOW,
                approve_angel_receipt=lambda *a: True,
                approve_nse_reference=lambda *a: False,
            )


    def test_angel_raw_parser_keeps_tick_as_decimal_without_contract_spec(self):
        payload = json.dumps([
            {"token": "2885", "symbol": "RELIANCE-EQ", "exch_seg": "NSE",
             "instrumenttype": "", "expiry": "", "lotsize": "1", "tick_size": "10.000000"},
            {"token": "99926000", "symbol": "NIFTY", "exch_seg": "NSE",
             "instrumenttype": "AMXIDX", "expiry": "", "lotsize": "1", "tick_size": "0"},
            {"token": "123", "symbol": "OTHER-EQ", "exch_seg": "BSE",
             "instrumenttype": "", "expiry": "", "lotsize": "1", "tick_size": "5"},
        ]).encode()
        rows = parse_angel_cash_master_raw(payload)
        self.assertEqual(len(rows), 1)
        self.assertIsInstance(rows[0], AngelCashRawRecord)
        self.assertEqual(rows[0].symbol, "RELIANCE")
        self.assertEqual(rows[0].raw_tick_size, Decimal("10.000000"))
        self.assertFalse(hasattr(rows[0], "market_id"))
        self.assertFalse(hasattr(rows[0], "point_value_per_quantity_unit"))

    def test_angel_raw_parser_rejects_duplicate_and_invalid_nse_cash_rows(self):
        duplicate_payload = json.dumps([
            {"token": "1", "symbol": "ABC-EQ", "exch_seg": "NSE",
             "instrumenttype": "", "expiry": "", "lotsize": "1", "tick_size": "5"},
            {"token": "2", "symbol": "ABC-EQ", "exch_seg": "NSE",
             "instrumenttype": "", "expiry": "", "lotsize": "1", "tick_size": "5"},
        ]).encode()
        with self.assertRaises(ValueError):
            parse_angel_cash_master_raw(duplicate_payload)

        invalid_payload = json.dumps([{
            "token": "1", "symbol": "ABC-EQ", "exch_seg": "NSE",
            "instrumenttype": "", "expiry": "", "lotsize": "1", "tick_size": "NaN",
        }]).encode()
        with self.assertRaises(ValueError):
            parse_angel_cash_master_raw(invalid_payload)



if __name__ == "__main__":
    unittest.main()

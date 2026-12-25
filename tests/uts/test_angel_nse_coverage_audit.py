import csv
import gzip
import io
import json
import tempfile
import unittest
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from scripts.uts_audit_angel_nse_coverage import (
    audit_coverage_gaps, write_missing_csv,
)
from strategy.uts.angel_master_receipt import ANGEL_MASTER_URL, AngelMasterReceipt
from strategy.uts.nse_cm_source_receipt import NSE_REPORTS_PAGE, NSECMSourceReceipt

NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
FIELDS = [
    "FinInstrmId", "TckrSymb", "SctySrs", "ISIN", "NewBrdLotQty",
    "BidIntrvl", "TickSz", "UpdDt", "DelFlg", "PrtdToTrad",
    "SctyStsNrmlMkt", "ElgbltyNrmlMkt",
]


def make_nse_row(token, symbol, *, permitted="1", status="1", eligible="0"):
    return {
        "FinInstrmId": token, "TckrSymb": symbol, "SctySrs": "EQ",
        "ISIN": "INE000A01000", "NewBrdLotQty": "1", "BidIntrvl": "5",
        "TickSz": "", "UpdDt": "1482606403", "DelFlg": "N",
        "PrtdToTrad": permitted, "SctyStsNrmlMkt": status,
        "ElgbltyNrmlMkt": eligible,
    }


def make_capture_pair(root):
    angel_rows = [
        {"token": "11", "symbol": "AAA-EQ", "exch_seg": "NSE",
         "instrumenttype": "EQ", "expiry": "", "lotsize": "1", "tick_size": "5"},
        {"token": "12", "symbol": "BBB", "exch_seg": "BSE",
         "instrumenttype": "", "expiry": "", "lotsize": "1", "tick_size": "5"},
    ]
    nse_rows = [
        make_nse_row("11", "AAA", permitted="1", status="6", eligible="1"),
        make_nse_row("12", "BBB", permitted="1", status="1", eligible="0"),
        make_nse_row("13", "CCC", permitted="0", status="3", eligible="0"),
    ]
    angel_payload = json.dumps(angel_rows).encode()
    csv_buffer = io.StringIO(newline="")
    writer = csv.DictWriter(csv_buffer, fieldnames=FIELDS)
    writer.writeheader()
    writer.writerows(nse_rows)
    nse_payload = gzip.compress(csv_buffer.getvalue().encode())
    angel_receipt = AngelMasterReceipt(
        ANGEL_MASTER_URL, NOW, 200, "application/json", len(angel_payload),
        sha256(angel_payload).hexdigest(), final_url=ANGEL_MASTER_URL,
        content_length_header=len(angel_payload),
    )
    filename = "NSE_CM_security_25122026.csv.gz"
    nse_url = "https://nsearchives.nseindia.com/content/cm/" + filename
    nse_receipt = NSECMSourceReceipt(
        nse_url, NSE_REPORTS_PAGE, "NSE Listed securities", filename, NOW,
        200, "application/x-gzip", len(nse_payload), sha256(nse_payload).hexdigest(),
        final_url=nse_url, content_length_header=len(nse_payload),
    )

    paths = {
        "angel_file": root / "OpenAPIScripMaster.json",
        "angel_receipt": root / "OpenAPIScripMaster.json.receipt.json",
        "nse_file": root / filename,
        "nse_receipt": root / (filename + ".receipt.json"),
    }
    paths["angel_file"].write_bytes(angel_payload)
    paths["nse_file"].write_bytes(nse_payload)
    for key, kind, receipt in (
        ("angel_receipt", "ANGEL_ONE_DAILY_INSTRUMENT_MASTER", angel_receipt),
        ("nse_receipt", "NSE_CM_MII_NSE_LISTED_SECURITIES", nse_receipt),
    ):
        fields = asdict(receipt)
        fields["retrieved_at"] = receipt.retrieved_at.isoformat()
        paths[key].write_text(json.dumps({
            "schema": "RAHUUL_RADAR_UTS_HTTP_CAPTURE_V1",
            "source_kind": kind,
            "approval_status": "PENDING_INDEPENDENT_REVIEW",
            "receipt": fields,
        }), encoding="utf-8")
    return paths


class CoverageGapAuditTests(unittest.TestCase):
    def test_separates_normal_market_coverage_from_not_eligible_gap(self):
        with tempfile.TemporaryDirectory() as directory:
            pair = make_capture_pair(Path(directory))
            result = audit_coverage_gaps(**pair, now_dt=NOW)
            self.assertEqual(result["angel_nse_cash_eq_records"], 1)
            self.assertEqual(result["nse_active_eq_records"], 3)
            self.assertEqual(result["nse_active_eq_missing_from_angel"], 2)
            self.assertEqual(result["normal_market_eligible_nse_eq_records"], 1)
            self.assertEqual(result["normal_market_eligible_covered_by_angel"], 1)
            self.assertEqual(result["normal_market_eligible_missing_from_angel"], 0)
            self.assertEqual(result["normal_market_eligible_reference_coverage_pct"], 100.0)
            self.assertEqual(result["nse_active_eq_missing_by_normal_market_eligibility"], {"0": 2})
            self.assertEqual(result["nse_active_eq_missing_by_normal_market_status"], {"1": 1, "3": 1})
            self.assertEqual(result["nse_active_eq_missing_by_permitted_to_trade"], {"0": 1, "1": 1})
            self.assertEqual(result["angel_bse_exact_symbol_candidates_among_missing"], 1)
            self.assertEqual(result["missing_symbols_without_exact_symbol_in_angel_master_any_segment"], 1)
            self.assertEqual(result["missing_symbols_without_exact_symbol_in_angel_bse_segment"], 1)
            self.assertEqual(result["angel_bse_candidates_both_lot_and_raw_tick_match"], 1)
            self.assertFalse(result["bse_candidates_identity_verified"])
            self.assertTrue(result["raw_reconciliation_pass"])
            self.assertFalse(result["source_approval"]["nse_independently_approved"])
            self.assertFalse(result["catalogue_approval"]["production_catalog_approved"])
            self.assertFalse(result["catalogue_approval"]["live_order_authorized"])

    def test_exports_all_missing_symbols_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pair = make_capture_pair(root)
            result = audit_coverage_gaps(**pair, now_dt=NOW)
            csv_path = root / "missing.csv"
            write_missing_csv(csv_path, result["_missing_csv_rows"])
            with csv_path.open(encoding="utf-8", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["bse_same_symbol_identity_verified"], "False")
            self.assertIn("angel_exact_symbol_any_segment", rows[0])
            with self.assertRaises(FileExistsError):
                write_missing_csv(csv_path, result["_missing_csv_rows"])

    def test_rejects_unknown_nse_permission_code_after_receipt_rebinding(self):
        with tempfile.TemporaryDirectory() as directory:
            pair = make_capture_pair(Path(directory))
            payload = gzip.decompress(pair["nse_file"].read_bytes()).decode()
            payload = payload.replace(",N,1,6,1", ",N,9,6,1", 1)
            altered = gzip.compress(payload.encode())
            pair["nse_file"].write_bytes(altered)
            receipt = json.loads(pair["nse_receipt"].read_text(encoding="utf-8"))
            digest = sha256(altered).hexdigest()
            receipt["receipt"]["byte_length"] = len(altered)
            receipt["receipt"]["content_length_header"] = len(altered)
            receipt["receipt"]["payload_sha256"] = digest
            pair["nse_receipt"].write_text(json.dumps(receipt), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Unknown NSE permitted-to-trade code"):
                audit_coverage_gaps(**pair, now_dt=NOW)


if __name__ == "__main__":
    unittest.main()

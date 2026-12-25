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

from scripts.uts_audit_catalogue_readiness import audit_catalogue_readiness
from strategy.uts.angel_master_receipt import ANGEL_MASTER_URL, AngelMasterReceipt
from strategy.uts.nse_cm_source_receipt import NSE_REPORTS_PAGE, NSECMSourceReceipt

NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
FIELDS = [
    "FinInstrmId", "TckrSymb", "SctySrs", "ISIN", "NewBrdLotQty",
    "BidIntrvl", "TickSz", "UpdDt", "DelFlg", "PrtdToTrad",
    "SctyStsNrmlMkt", "ElgbltyNrmlMkt",
]


def nse_row(token, symbol, *, permitted="1", status="2", eligible="1"):
    return {
        "FinInstrmId": token, "TckrSymb": symbol, "SctySrs": "EQ",
        "ISIN": "INE000A01000", "NewBrdLotQty": "1", "BidIntrvl": "5",
        "TickSz": "", "UpdDt": "1482606403", "DelFlg": "N",
        "PrtdToTrad": permitted, "SctyStsNrmlMkt": status,
        "ElgbltyNrmlMkt": eligible,
    }


def make_pair(root, *, nse_rows=None, angel_rows=None, filename="NSE_CM_security_25122026.csv.gz"):
    angel_rows = angel_rows or [
        {"token": "11", "symbol": "AAA-EQ", "exch_seg": "NSE",
         "instrumenttype": "EQ", "expiry": "", "lotsize": "1", "tick_size": "5"},
        {"token": "12", "symbol": "BBB-EQ", "exch_seg": "nse_cm",
         "instrumenttype": "", "expiry": "", "lotsize": "1", "tick_size": "5"},
    ]
    nse_rows = nse_rows or [nse_row("11", "AAA"), nse_row("12", "BBB"), nse_row("13", "CCC")]
    angel_payload = json.dumps(angel_rows).encode()
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=FIELDS)
    writer.writeheader()
    writer.writerows(nse_rows)
    nse_payload = gzip.compress(stream.getvalue().encode())

    angel_receipt = AngelMasterReceipt(
        ANGEL_MASTER_URL, NOW, 200, "application/json", len(angel_payload),
        sha256(angel_payload).hexdigest(), final_url=ANGEL_MASTER_URL,
        content_length_header=len(angel_payload),
    )
    nse_url = "https://nsearchives.nseindia.com/content/cm/" + filename
    nse_receipt = NSECMSourceReceipt(
        nse_url, NSE_REPORTS_PAGE, "NSE Listed securities", filename, NOW, 200,
        "application/x-gzip", len(nse_payload), sha256(nse_payload).hexdigest(),
        final_url=nse_url, content_length_header=len(nse_payload),
    )

    angel_path = root / "OpenAPIScripMaster.json"
    angel_receipt_path = root / "OpenAPIScripMaster.json.receipt.json"
    nse_path = root / filename
    nse_receipt_path = root / (filename + ".receipt.json")
    angel_path.write_bytes(angel_payload)
    nse_path.write_bytes(nse_payload)
    for path, kind, receipt in (
        (angel_receipt_path, "ANGEL_ONE_DAILY_INSTRUMENT_MASTER", angel_receipt),
        (nse_receipt_path, "NSE_CM_MII_NSE_LISTED_SECURITIES", nse_receipt),
    ):
        fields = asdict(receipt)
        fields["retrieved_at"] = receipt.retrieved_at.isoformat()
        path.write_text(json.dumps({
            "schema": "RAHUUL_RADAR_UTS_HTTP_CAPTURE_V1",
            "source_kind": kind,
            "approval_status": "PENDING_INDEPENDENT_REVIEW",
            "receipt": fields,
        }), encoding="utf-8")
    return {
        "angel_file": angel_path, "angel_receipt": angel_receipt_path,
        "nse_file": nse_path, "nse_receipt": nse_receipt_path,
    }


class CatalogueReadinessAuditTests(unittest.TestCase):
    def test_reports_raw_match_but_never_approves_catalogue(self):
        with tempfile.TemporaryDirectory() as directory:
            pair = make_pair(Path(directory))
            result = audit_catalogue_readiness(**pair, now_dt=NOW)
            self.assertTrue(result["raw_reconciliation_pass"])
            self.assertEqual(result["common_symbols"], 2)
            self.assertEqual(result["nse_active_eq_symbols_missing_from_angel"], 1)
            self.assertAlmostEqual(result["full_nse_universe_coverage_pct"], 66.6667)
            self.assertTrue(result["nse_edition_markers"]["content_consistent_with_nse_only_edition"])
            self.assertFalse(result["nse_edition_markers"]["row_to_download_request_binding_verified"])
            self.assertFalse(result["source_approval"]["angel_independently_approved"])
            self.assertFalse(result["source_approval"]["nse_independently_approved"])
            self.assertFalse(result["catalogue_approval"]["production_catalog_approved"])
            self.assertFalse(result["catalogue_approval"]["live_order_authorized"])
            self.assertEqual(result["catalogue_decision"],
                             "BLOCKED_PENDING_INDEPENDENT_SOURCE_AND_ROW_SELECTION_APPROVAL")

    def test_mismatched_contract_metadata_blocks_raw_reconciliation(self):
        with tempfile.TemporaryDirectory() as directory:
            pair = make_pair(
                Path(directory),
                nse_rows=[nse_row("999", "AAA"), nse_row("12", "BBB")],
            )
            result = audit_catalogue_readiness(**pair, now_dt=NOW)
            self.assertFalse(result["raw_reconciliation_pass"])
            self.assertEqual(result["token_mismatches"], 1)
            self.assertEqual(result["catalogue_decision"], "BLOCKED_RAW_RECONCILIATION_FAILURE")
            self.assertFalse(result["catalogue_approval"]["production_catalog_approved"])

    def test_bse_exclusive_markers_block_nse_only_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            pair = make_pair(
                Path(directory),
                nse_rows=[nse_row("11", "AAA"), nse_row("12", "BSEONLY$",
                                                       permitted="2")],
            )
            result = audit_catalogue_readiness(**pair, now_dt=NOW)
            self.assertFalse(result["raw_reconciliation_pass"])
            self.assertEqual(result["catalogue_decision"],
                             "BLOCKED_BSE_EXCLUSIVE_MARKERS_PRESENT")
            self.assertEqual(
                result["nse_edition_markers"]["bse_exclusive_symbol_suffix_dollar"], 1
            )
            self.assertEqual(result["nse_edition_markers"]["prtd_to_trade_value_2"], 1)
            self.assertFalse(result["catalogue_approval"]["live_order_authorized"])


if __name__ == "__main__":
    unittest.main()

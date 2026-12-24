import gzip
import json
import tempfile
import unittest
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from scripts.uts_inspect_source_receipts import inspect_capture_pair
from strategy.uts.angel_master_receipt import ANGEL_MASTER_URL, AngelMasterReceipt
from strategy.uts.nse_cm_source_receipt import NSE_REPORTS_PAGE, NSECMSourceReceipt
from strategy.uts.source_acquisition import SourceAcquisitionError

NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)


def write_capture(root, name, payload, kind, receipt):
    payload_path = root / name
    sidecar_path = root / (name + ".receipt.json")
    payload_path.write_bytes(payload)
    fields = asdict(receipt)
    fields["retrieved_at"] = receipt.retrieved_at.isoformat()
    sidecar_path.write_text(json.dumps({
        "schema": "RAHUUL_RADAR_UTS_HTTP_CAPTURE_V1",
        "source_kind": kind,
        "approval_status": "PENDING_INDEPENDENT_REVIEW",
        "receipt": fields,
    }), encoding="utf-8")
    return payload_path, sidecar_path


class ReceiptInspectionTests(unittest.TestCase):
    def make_pair(self, root, timestamp=NOW):
        angel_payload = b'[{"token":"1"}]'
        nse_payload = gzip.compress(b"not parsed by structural inspection")
        filename = "NSE_CM_security_24122026.csv.gz"
        url = "https://nsearchives.nseindia.com/content/cm/" + filename
        angel = AngelMasterReceipt(
            ANGEL_MASTER_URL, timestamp, 200, "application/json",
            len(angel_payload), sha256(angel_payload).hexdigest(),
            final_url=ANGEL_MASTER_URL,
        )
        nse = NSECMSourceReceipt(
            url, NSE_REPORTS_PAGE, "NSE Listed securities", filename,
            timestamp, 200, "application/gzip", len(nse_payload),
            sha256(nse_payload).hexdigest(), final_url=url,
        )
        a, ar = write_capture(root, "OpenAPIScripMaster.json", angel_payload,
                              "ANGEL_ONE_DAILY_INSTRUMENT_MASTER", angel)
        n, nr = write_capture(root, filename, nse_payload,
                              "NSE_CM_MII_NSE_LISTED_SECURITIES", nse)
        return dict(angel_file=a, angel_receipt=ar, nse_file=n, nse_receipt=nr)

    def test_structural_pass_never_grants_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            pair = self.make_pair(Path(directory))
            result = inspect_capture_pair(**pair, now_dt=NOW)
            self.assertEqual(result["inspection"], "STRUCTURAL_AND_FRESHNESS_CHECK_PASSED")
            self.assertFalse(result["independent_source_approval"])
            self.assertFalse(result["nse_edition_independently_verified"])
            self.assertFalse(result["production_catalog_approved"])
            self.assertFalse(result["live_order_authorized"])
            self.assertEqual(len(result["captures"]), 2)

    def test_future_and_stale_receipts_fail_closed(self):
        for timestamp in (NOW + timedelta(seconds=1), NOW - timedelta(days=8)):
            with self.subTest(timestamp=timestamp), tempfile.TemporaryDirectory() as directory:
                pair = self.make_pair(Path(directory), timestamp)
                with self.assertRaisesRegex(ValueError, "outside freshness policy"):
                    inspect_capture_pair(**pair, now_dt=NOW)

    def test_tampered_payload_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            pair = self.make_pair(Path(directory))
            pair["angel_file"].write_bytes(b"tampered")
            with self.assertRaisesRegex(SourceAcquisitionError, "Receipt sidecar does not match exact payload bytes"):
                inspect_capture_pair(**pair, now_dt=NOW)

    def test_combined_edition_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            pair = self.make_pair(Path(directory))
            sidecar = pair["nse_receipt"]
            document = json.loads(sidecar.read_text(encoding="utf-8"))
            document["receipt"]["report_edition"] = "NSE Listed and BSE Exclusive securities"
            sidecar.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaises(ValueError):
                inspect_capture_pair(**pair, now_dt=NOW)


if __name__ == "__main__":
    unittest.main()

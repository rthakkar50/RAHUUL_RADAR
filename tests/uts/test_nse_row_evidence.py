import base64
import json
import tempfile
import unittest
from dataclasses import asdict
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from pathlib import Path
from datetime import datetime as dt
import gzip
import csv
import io

from scripts.uts_build_nse_row_evidence import (
    EXPECTED_ROW_LABEL, build_nse_row_evidence,
)
from strategy.uts.nse_cm_source_receipt import NSE_REPORTS_PAGE, NSECMSourceReceipt

NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
FILENAME = "NSE_CM_security_24122026.csv.gz"
URL = "https://nsearchives.nseindia.com/content/cm/" + FILENAME


def _make_capture(root):
    rows = [{
        "FinInstrmId": "123", "TckrSymb": "AAA", "SctySrs": "EQ",
        "ISIN": "INE000A01000", "NewBrdLotQty": "1", "BidIntrvl": "5",
        "TickSz": "", "UpdDt": "1482606403", "DelFlg": "N",
        "PrtdToTrad": "1", "SctyStsNrmlMkt": "6", "ElgbltyNrmlMkt": "1",
    }]
    csvio = io.StringIO(newline="")
    writer = csv.DictWriter(csvio, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    payload = gzip.compress(csvio.getvalue().encode())
    receipt = NSECMSourceReceipt(
        source_url=URL, report_page_url=NSE_REPORTS_PAGE,
        report_edition="NSE Listed securities", file_name=FILENAME,
        retrieved_at=NOW, http_status=200, content_type="application/x-gzip",
        byte_length=len(payload), payload_sha256=sha256(payload).hexdigest(),
        final_url=URL, content_length_header=len(payload),
    )
    nse_file = root / FILENAME
    receipt_file = root / (FILENAME + ".receipt.json")
    nse_file.write_bytes(payload)
    fields = asdict(receipt)
    fields["retrieved_at"] = receipt.retrieved_at.isoformat()
    receipt_file.write_text(json.dumps({
        "schema": "RAHUUL_RADAR_UTS_HTTP_CAPTURE_V1",
        "source_kind": "NSE_CM_MII_NSE_LISTED_SECURITIES",
        "approval_status": "PENDING_INDEPENDENT_REVIEW",
        "receipt": fields,
    }), encoding="utf-8")
    return payload, nse_file, receipt_file


def _write_har(root, payload, *, url=URL, referer=NSE_REPORTS_PAGE, started=None):
    started = started or (NOW + timedelta(seconds=1))
    har = {
        "log": {
            "version": "1.2",
            "creator": {"name": "Chrome", "version": "test"},
            "entries": [{
                "startedDateTime": started.isoformat(),
                "request": {
                    "method": "GET", "url": url,
                    "headers": [{"name": "Referer", "value": referer}],
                },
                "response": {
                    "status": 200,
                    "headers": [
                        {"name": "Content-Type", "value": "application/x-gzip"},
                        {"name": "Content-Length", "value": str(len(payload))},
                    ],
                    "content": {
                        "size": len(payload),
                        "mimeType": "application/x-gzip",
                        "encoding": "base64",
                        "text": base64.b64encode(payload).decode("ascii"),
                    },
                },
            }],
        },
    }
    path = root / "capture.har"
    path.write_text(json.dumps(har), encoding="utf-8")
    return path


class NseRowEvidenceTests(unittest.TestCase):
    def _case(self, root, *, url=URL, referer=NSE_REPORTS_PAGE, label=EXPECTED_ROW_LABEL):
        payload, nse_file, receipt_file = _make_capture(root)
        har = _write_har(root, payload, url=url, referer=referer)
        row_html = root / "row.html"
        row_html.write_text(
            f'<tr><td>{label}</td><td>{FILENAME}</td>'
            f'<td><a href="{URL}">Download</a></td></tr>',
            encoding="utf-8",
        )
        screenshot = root / "row.png"
        screenshot.write_bytes(b"synthetic screenshot fixture")
        return {
            "nse_file": nse_file, "nse_receipt": receipt_file,
            "har_file": har, "row_html_file": row_html,
            "screenshot_file": screenshot, "now_dt": NOW + timedelta(seconds=2),
        }

    def test_binds_selected_row_har_response_and_exact_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            result = build_nse_row_evidence(**self._case(Path(directory)))
            self.assertEqual(result["evidence_status"], "ROW_LINK_HAR_RESPONSE_AND_CAPTURE_BYTES_BOUND")
            self.assertEqual(result["matched_har_request"]["response_sha256"], result["nse_capture_sha256"])
            self.assertFalse(result["independent_source_approval"])
            self.assertFalse(result["nse_edition_independently_approved"])
            self.assertFalse(result["production_catalog_approved"])
            self.assertFalse(result["live_order_authorized"])

    def test_rejects_wrong_row_label(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "exact NSE Listed securities"):
                build_nse_row_evidence(**self._case(Path(directory), label="NSE Listed and BSE Exclusive securities"))

    def test_rejects_wrong_anchor_href(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            case = self._case(root)
            row = case["row_html_file"]
            row.write_text(row.read_text().replace(URL, URL + "?wrong=1"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "anchor href"):
                build_nse_row_evidence(**case)

    def test_rejects_wrong_referer(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "exactly one HAR request"):
                build_nse_row_evidence(**self._case(Path(directory), referer="https://example.com/"))

    def test_rejects_har_response_body_not_matching_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            case = self._case(root)
            har = json.loads(case["har_file"].read_text())
            har["log"]["entries"][0]["response"]["content"]["text"] = base64.b64encode(b"wrong bytes").decode()
            case["har_file"].write_text(json.dumps(har))
            with self.assertRaisesRegex(ValueError, "exact captured bytes"):
                build_nse_row_evidence(**case)

    def test_rejects_stale_har_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            case = self._case(root)
            old_har = _write_har(root, case["nse_file"].read_bytes(), started=NOW - timedelta(hours=2))
            case["har_file"] = old_har
            with self.assertRaisesRegex(ValueError, "exactly one HAR request"):
                build_nse_row_evidence(**case)


if __name__ == "__main__":
    unittest.main()

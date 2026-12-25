import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from scripts.uts_build_nse_manual_row_evidence import (
    EXPECTED_ROW_LABEL,
    build_manual_nse_row_evidence,
)
from tests.uts.test_nse_row_evidence import _make_capture, NOW, FILENAME, URL


PNG = b"\x89PNG\r\n\x1a\n" + b"manual-test-image-bytes"


class ManualNseRowEvidenceTests(unittest.TestCase):
    def _case(self, root):
        payload, nse_file, receipt_file = _make_capture(root)
        row_html = root / "nse-row.html"
        row_html.write_text(
            f'<tr><td>{EXPECTED_ROW_LABEL}</td><td>{FILENAME}</td>'
            f'<td><a href="{URL}">Download</a></td></tr>',
            encoding="utf-8",
        )
        screenshot = root / "nse-row.png"
        screenshot.write_bytes(PNG)
        return {
            "nse_file": nse_file,
            "nse_receipt": receipt_file,
            "row_html_file": row_html,
            "screenshot_file": screenshot,
            "now_dt": NOW + timedelta(seconds=2),
        }

    def test_builds_manual_candidate_without_claiming_har_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self._case(Path(directory))
            result = build_manual_nse_row_evidence(**case)
            expected_capture_sha256 = sha256(case["nse_file"].read_bytes()).hexdigest()
            expected_receipt_sha256 = sha256(case["nse_receipt"].read_bytes()).hexdigest()
        self.assertEqual(result["nse_capture_sha256"], expected_capture_sha256)
        self.assertEqual(result["nse_receipt_sha256"], expected_receipt_sha256)
        self.assertEqual(result["evidence_mode"], "MANUAL_ROW_SNAPSHOT_NO_HAR")
        self.assertEqual(result["evidence_status"], "MANUAL_ROW_CAPTURE_CORROBORATION_READY_FOR_REVIEW")
        self.assertFalse(result["har_available"])
        self.assertIsNone(result["har_sha256"])
        self.assertFalse(result["row_to_request_binding_verified"])
        self.assertFalse(result["request_to_response_binding_verified"])
        self.assertTrue(result["manual_visual_review_required"])
        self.assertFalse(result["manual_visual_review_confirmed"])
        self.assertFalse(result["independent_source_approval"])
        self.assertFalse(result["production_catalog_approved"])
        self.assertFalse(result["live_order_authorized"])

    def test_rejects_wrong_report_row_label(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self._case(Path(directory))
            case["row_html_file"].write_text(
                case["row_html_file"].read_text().replace(
                    "NSE Listed securities", "NSE Listed and BSE Exclusive securities"
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "exact NSE Listed securities"):
                build_manual_nse_row_evidence(**case)

    def test_rejects_row_link_not_matching_capture_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self._case(Path(directory))
            case["row_html_file"].write_text(
                case["row_html_file"].read_text().replace(URL, URL + "?other=1"),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "anchor href"):
                build_manual_nse_row_evidence(**case)

    def test_rejects_label_and_download_link_split_across_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self._case(Path(directory))
            case["row_html_file"].write_text(
                f'<tr><td>{EXPECTED_ROW_LABEL}</td><td>{FILENAME}</td></tr>'
                f'<tr><td><a href="{URL}">Download</a></td></tr>',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "exactly one complete table row"):
                build_manual_nse_row_evidence(**case)


    def test_accepts_exact_nse_report_card(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self._case(Path(directory))
            case["row_html_file"].write_text(
                f'<div class="col reportsDownload" data-link="{URL}">'
                f'<div class="card"><label>{EXPECTED_ROW_LABEL}'
                f'<input type="checkbox"><span>1.24 MB</span></label>'
                f'<span>{FILENAME}</span><a aria-label="Download File"></a>'
                f'</div></div>', encoding="utf-8",
            )
            result = build_manual_nse_row_evidence(**case)
            self.assertEqual(result["archive_url"], URL)
            self.assertFalse(result["independent_source_approval"])

    def test_rejects_card_link_mismatch_and_extra_card(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self._case(Path(directory))
            card = (f'<div class="reportsDownload" data-link="{URL}">'
                    f'{EXPECTED_ROW_LABEL}<span>{FILENAME}</span></div>')
            case["row_html_file"].write_text(card.replace(URL, URL + "?x=1"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "data-link"):
                build_manual_nse_row_evidence(**case)
            case["row_html_file"].write_text(card + card, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "exactly one complete report card"):
                build_manual_nse_row_evidence(**case)

    def test_rejects_observed_dot_in_card_url_against_dot_com_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self._case(Path(directory))
            observed_url = URL.replace("nseindia.com", "nseindia.in")
            case["row_html_file"].write_text(
                f'<div class="reportsDownload" data-link="{observed_url}">'
                f'{EXPECTED_ROW_LABEL}<span>{FILENAME}</span></div>',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "data-link"):
                build_manual_nse_row_evidence(**case)

    def test_rejects_unallowlisted_dot_in_capture_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self._case(Path(directory))
            receipt_path = case["nse_receipt"]
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            observed_url = URL.replace("nseindia.com", "nseindia.in")
            receipt["receipt"]["source_url"] = observed_url
            receipt["receipt"]["final_url"] = observed_url
            receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
            case["row_html_file"].write_text(
                f'<div class="reportsDownload" data-link="{observed_url}">'
                f'{EXPECTED_ROW_LABEL}<span>{FILENAME}</span></div>',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ValueError, "^NSE receipt URL is outside the approved archive host$"
            ):
                build_manual_nse_row_evidence(**case)

    def test_rejects_non_image_screenshot(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self._case(Path(directory))
            case["screenshot_file"].write_bytes(b"not an image")
            with self.assertRaisesRegex(ValueError, "PNG, JPEG, or WebP"):
                build_manual_nse_row_evidence(**case)

    def test_rejects_stale_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self._case(Path(directory))
            with self.assertRaisesRegex(ValueError, "older than"):
                build_manual_nse_row_evidence(
                    **{**case, "now_dt": NOW + timedelta(days=2)},
                )

    def test_rejects_future_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self._case(Path(directory))
            with self.assertRaisesRegex(ValueError, "in the future"):
                build_manual_nse_row_evidence(
                    **{**case, "now_dt": NOW - timedelta(seconds=2)},
                )


if __name__ == "__main__":
    unittest.main()

import json
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import asdict
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from scripts.uts_build_nse_manual_row_evidence import build_manual_nse_row_evidence
from scripts.uts_verify_manual_row_source_approval import (
    APPROVAL_SCOPE,
    MANUAL_APPROVAL_SCHEMA,
    MANUAL_DECISION,
    verify_manual_row_source_approval,
)
from strategy.uts.angel_master_receipt import ANGEL_MASTER_URL, AngelMasterReceipt
from scripts.uts_verify_independent_source_approval import TRUST_SCHEMA
from tests.uts.test_nse_row_evidence import NseRowEvidenceTests, NOW


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL required for RSA signature test")
class ManualRowSourceApprovalTests(unittest.TestCase):
    def _write_angel_capture(self, root):
        payload = json.dumps([{
            "token": "11", "symbol": "AAA-EQ", "name": "AAA", "expiry": "",
            "strike": "-1.000000", "lotsize": "1", "instrumenttype": "",
            "exch_seg": "nse_cm", "tick_size": "5.000000",
        }]).encode()
        angel_file = root / "OpenAPIScripMaster.json"
        receipt_file = root / "OpenAPIScripMaster.json.receipt.json"
        angel_file.write_bytes(payload)
        receipt = AngelMasterReceipt(
            ANGEL_MASTER_URL, NOW, 200, "application/json", len(payload),
            sha256(payload).hexdigest(), final_url=ANGEL_MASTER_URL,
            content_length_header=len(payload),
        )
        fields = asdict(receipt)
        fields["retrieved_at"] = receipt.retrieved_at.isoformat()
        receipt_file.write_text(json.dumps({
            "schema": "RAHUUL_RADAR_UTS_HTTP_CAPTURE_V1",
            "source_kind": "ANGEL_ONE_DAILY_INSTRUMENT_MASTER",
            "approval_status": "PENDING_INDEPENDENT_REVIEW",
            "receipt": fields,
        }), encoding="utf-8")
        return angel_file, receipt_file, sha256(payload).hexdigest()

    def test_trusted_manual_review_passes_but_keeps_har_and_trading_false(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            helper = NseRowEvidenceTests()
            case = helper._case(root)
            # Replace the placeholder fixture screenshot with a recognized image payload.
            screenshot = case["screenshot_file"]
            screenshot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"manual-review-image")
            manual = build_manual_nse_row_evidence(
                nse_file=case["nse_file"],
                nse_receipt=case["nse_receipt"],
                row_html_file=case["row_html_file"],
                screenshot_file=screenshot,
                now_dt=NOW + timedelta(seconds=2),
            )
            evidence_file = root / "nse-manual-row-evidence.json"
            evidence_file.write_text(json.dumps(manual, sort_keys=True), encoding="utf-8")

            angel_file, angel_receipt, angel_sha = self._write_angel_capture(root)
            nse_sha = manual["nse_capture_sha256"]

            private_key = root / "reviewer-private.pem"
            public_key = root / "reviewer-public.pem"
            subprocess.run([
                "openssl", "genpkey", "-algorithm", "RSA",
                "-pkeyopt", "rsa_keygen_bits:3072", "-out", str(private_key)
            ], check=True, capture_output=True)
            subprocess.run([
                "openssl", "pkey", "-in", str(private_key), "-pubout",
                "-out", str(public_key)
            ], check=True, capture_output=True)

            approval = {
                "schema": MANUAL_APPROVAL_SCHEMA,
                "reviewer_id": "manual-reviewer-01",
                "reviewed_at": (NOW + timedelta(seconds=5)).isoformat(),
                "decision": MANUAL_DECISION,
                "scope": APPROVAL_SCOPE,
                "limitations_acknowledged": True,
                "manual_visual_review_confirmed": True,
                "har_unavailable_acknowledged": True,
                "row_to_request_binding_claimed": False,
                "angel_sha256": angel_sha,
                "nse_sha256": nse_sha,
                "angel_receipt_sha256": sha256(angel_receipt.read_bytes()).hexdigest(),
                "nse_receipt_sha256": sha256(case["nse_receipt"].read_bytes()).hexdigest(),
                "angel_receipt_sha256": sha256(angel_receipt.read_bytes()).hexdigest(),
                "nse_receipt_sha256": sha256(case["nse_receipt"].read_bytes()).hexdigest(),
                "nse_row_evidence_sha256": sha256(evidence_file.read_bytes()).hexdigest(),
                "dom_row_html_sha256": manual["dom_row_html_sha256"],
                "screenshot_sha256": manual["screenshot_sha256"],
                "nse_report_date": manual["report_date"],
                "nse_report_edition": manual["selected_report_edition"],
                "evidence_mode": manual["evidence_mode"],
            }
            approval_file = root / "manual-approval.json"
            approval_file.write_text(json.dumps(approval, sort_keys=True), encoding="utf-8")
            signature_file = root / "manual-approval.sig"
            subprocess.run([
                "openssl", "dgst", "-sha256", "-sign", str(private_key),
                "-out", str(signature_file), str(approval_file)
            ], check=True, capture_output=True)

            public_key_sha = sha256(public_key.read_bytes()).hexdigest()
            trusted_file = root / "trusted-reviewers.json"
            trusted_file.write_text(json.dumps({
                "schema": TRUST_SCHEMA,
                "reviewers": [{
                    "reviewer_id": "manual-reviewer-01",
                    "role": "INDEPENDENT_SOURCE_REVIEWER",
                    "status": "ACTIVE",
                    "public_key_sha256": public_key_sha,
                }],
            }), encoding="utf-8")

            result = verify_manual_row_source_approval(
                angel_file=angel_file,
                angel_receipt=angel_receipt,
                nse_file=case["nse_file"],
                nse_receipt=case["nse_receipt"],
                row_html_file=case["row_html_file"],
                screenshot_file=screenshot,
                row_evidence_file=evidence_file,
                approval_file=approval_file,
                signature_file=signature_file,
                reviewer_public_key=public_key,
                trusted_reviewers_file=trusted_file,
                now_dt=NOW + timedelta(seconds=10),
            )
            self.assertTrue(result["manual_independent_review_approved"])
            self.assertTrue(result["nse_edition_manual_review_approved"])
            self.assertFalse(result["har_row_to_request_binding_verified"])
            self.assertFalse(result["request_to_response_binding_verified"])
            self.assertFalse(result["production_catalog_approved"])
            self.assertFalse(result["live_order_authorized"])

            # The approved evidence is tied to exact bytes: later screenshot edits block verification.
            screenshot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"tampered-image")
            with self.assertRaisesRegex(ValueError, "screenshot_sha256"):
                verify_manual_row_source_approval(
                    angel_file=angel_file,
                    angel_receipt=angel_receipt,
                    nse_file=case["nse_file"],
                    nse_receipt=case["nse_receipt"],
                    row_html_file=case["row_html_file"],
                    screenshot_file=screenshot,
                    row_evidence_file=evidence_file,
                    approval_file=approval_file,
                    signature_file=signature_file,
                    reviewer_public_key=public_key,
                    trusted_reviewers_file=trusted_file,
                    now_dt=NOW + timedelta(seconds=10),
                )


if __name__ == "__main__":
    unittest.main()

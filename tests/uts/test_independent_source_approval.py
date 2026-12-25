import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from scripts.uts_build_nse_row_evidence import build_nse_row_evidence
from scripts.uts_verify_independent_source_approval import (
    APPROVAL_SCHEMA, TRUST_SCHEMA, EXPECTED_DECISION, EXPECTED_SCOPE,
    _find_active_reviewer, verify_independent_source_approval,
)
from strategy.uts.angel_master_receipt import ANGEL_MASTER_URL, AngelMasterReceipt
from tests.uts.test_nse_row_evidence import NseRowEvidenceTests, NOW


class IndependentSourceApprovalTests(unittest.TestCase):
    def test_empty_trust_registry_fails_closed(self):
        registry = {"schema": TRUST_SCHEMA, "reviewers": []}
        with self.assertRaisesRegex(ValueError, "not uniquely present"):
            _find_active_reviewer(registry, "reviewer-not-trusted")

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL required for RSA signature test")
    def test_full_trusted_rsa_approval_rechecks_all_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            helper = NseRowEvidenceTests()
            case = helper._case(root)
            nse_file, nse_receipt = case["nse_file"], case["nse_receipt"]
            nse_payload = nse_file.read_bytes()
            row_evidence = build_nse_row_evidence(
                nse_file=nse_file, nse_receipt=nse_receipt,
                har_file=case["har_file"], row_html_file=case["row_html_file"],
                screenshot_file=case["screenshot_file"], now_dt=NOW + timedelta(seconds=2),
            )
            row_evidence_file = root / "nse-row-evidence.json"
            row_evidence_file.write_text(json.dumps(row_evidence, sort_keys=True), encoding="utf-8")

            angel_payload = json.dumps([{
                "token": "11", "symbol": "AAA-EQ", "name": "AAA", "expiry": "",
                "strike": "-1.000000", "lotsize": "1", "instrumenttype": "",
                "exch_seg": "nse_cm", "tick_size": "5.000000",
            }]).encode()
            angel_file = root / "OpenAPIScripMaster.json"
            angel_receipt_file = root / "OpenAPIScripMaster.json.receipt.json"
            angel_file.write_bytes(angel_payload)
            angel_receipt_obj = AngelMasterReceipt(
                ANGEL_MASTER_URL, NOW, 200, "application/json", len(angel_payload),
                sha256(angel_payload).hexdigest(), final_url=ANGEL_MASTER_URL,
                content_length_header=len(angel_payload),
            )
            from dataclasses import asdict
            fields = asdict(angel_receipt_obj)
            fields["retrieved_at"] = NOW.isoformat()
            angel_receipt_file.write_text(json.dumps({
                "schema": "RAHUUL_RADAR_UTS_HTTP_CAPTURE_V1",
                "source_kind": "ANGEL_ONE_DAILY_INSTRUMENT_MASTER",
                "approval_status": "PENDING_INDEPENDENT_REVIEW",
                "receipt": fields,
            }), encoding="utf-8")

            private_key, public_key = root / "private.pem", root / "public.pem"
            subprocess.run(["openssl", "genpkey", "-algorithm", "RSA",
                            "-pkeyopt", "rsa_keygen_bits:3072", "-out", str(private_key)],
                           check=True, capture_output=True)
            subprocess.run(["openssl", "pkey", "-in", str(private_key), "-pubout",
                            "-out", str(public_key)], check=True, capture_output=True)
            approval = {
                "schema": APPROVAL_SCHEMA, "reviewer_id": "reviewer-01",
                "reviewed_at": (NOW + timedelta(seconds=5)).isoformat(),
                "decision": EXPECTED_DECISION, "scope": EXPECTED_SCOPE,
                "limitations_acknowledged": True,
                "angel_sha256": sha256(angel_payload).hexdigest(),
                "nse_sha256": sha256(nse_payload).hexdigest(),
                "nse_row_evidence_sha256": sha256(row_evidence_file.read_bytes()).hexdigest(),
                "har_sha256": row_evidence["har_sha256"],
                "dom_row_html_sha256": row_evidence["dom_row_html_sha256"],
                "screenshot_sha256": row_evidence["screenshot_sha256"],
                "nse_report_date": row_evidence["report_date"],
                "nse_report_edition": row_evidence["selected_report_edition"],
            }
            approval_file, signature_file = root / "approval.json", root / "approval.sig"
            approval_file.write_text(json.dumps(approval, sort_keys=True), encoding="utf-8")
            subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(private_key),
                            "-out", str(signature_file), str(approval_file)],
                           check=True, capture_output=True)
            trusted_file = root / "trusted.json"
            trusted_file.write_text(json.dumps({
                "schema": TRUST_SCHEMA, "reviewers": [{
                    "reviewer_id": "reviewer-01", "role": "INDEPENDENT_SOURCE_REVIEWER",
                    "status": "ACTIVE", "public_key_sha256": sha256(public_key.read_bytes()).hexdigest(),
                }],
            }), encoding="utf-8")

            result = verify_independent_source_approval(
                angel_file=angel_file, angel_receipt=angel_receipt_file,
                nse_file=nse_file, nse_receipt=nse_receipt,
                har_file=case["har_file"], row_html_file=case["row_html_file"],
                screenshot_file=case["screenshot_file"], row_evidence_file=row_evidence_file,
                approval_file=approval_file, signature_file=signature_file,
                reviewer_public_key=public_key, trusted_reviewers_file=trusted_file,
                now_dt=NOW + timedelta(seconds=10),
            )
            self.assertTrue(result["independent_source_approval"])
            self.assertTrue(result["nse_edition_independently_approved"])
            self.assertFalse(result["production_catalog_approved"])
            self.assertFalse(result["live_order_authorized"])

            trusted = json.loads(trusted_file.read_text())
            trusted["reviewers"][0]["public_key_sha256"] = "0" * 64
            trusted_file.write_text(json.dumps(trusted), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "fingerprint"):
                verify_independent_source_approval(
                    angel_file=angel_file, angel_receipt=angel_receipt_file,
                    nse_file=nse_file, nse_receipt=nse_receipt,
                    har_file=case["har_file"], row_html_file=case["row_html_file"],
                    screenshot_file=case["screenshot_file"], row_evidence_file=row_evidence_file,
                    approval_file=approval_file, signature_file=signature_file,
                    reviewer_public_key=public_key, trusted_reviewers_file=trusted_file,
                    now_dt=NOW + timedelta(seconds=10),
                )


if __name__ == "__main__":
    unittest.main()

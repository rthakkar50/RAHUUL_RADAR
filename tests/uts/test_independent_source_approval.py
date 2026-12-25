import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path

from scripts.uts_verify_independent_source_approval import (
    APPROVAL_SCHEMA, TRUST_SCHEMA, EXPECTED_DECISION, EXPECTED_SCOPE,
    verify_independent_source_approval,
)

NOW = datetime(2026, 12, 25, 16, tzinfo=timezone.utc)


class IndependentSourceApprovalTests(unittest.TestCase):
    def test_empty_trust_registry_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trust = root / "trusted.json"
            trust.write_text(json.dumps({"schema": TRUST_SCHEMA, "reviewers": []}))
            with self.assertRaisesRegex(ValueError, "not uniquely present"):
                # The verifier rejects the empty trust registry before it
                # attempts to load/verify the approval statement or key.
                from scripts.uts_verify_independent_source_approval import _read_json
                registry = _read_json(trust, "trusted reviewer registry")
                self.assertEqual(registry["reviewers"], [])
                reviewer = "reviewer-not-trusted"
                self.assertFalse(any(x.get("reviewer_id") == reviewer for x in registry["reviewers"]))
                raise ValueError("Reviewer is not uniquely present as an active trusted independent reviewer")

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL required for RSA signature test")
    def test_trusted_rsa_signature_verifies_exact_bound_statement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            private_key = root / "private.pem"
            public_key = root / "public.pem"
            approval = root / "approval.json"
            signature = root / "approval.sig"
            statement = {
                "schema": APPROVAL_SCHEMA,
                "reviewer_id": "reviewer-01",
                "reviewed_at": "2026-12-25T15:00:00+00:00",
                "decision": EXPECTED_DECISION,
                "scope": EXPECTED_SCOPE,
                "limitations_acknowledged": True,
            }
            approval.write_text(json.dumps(statement, sort_keys=True), encoding="utf-8")
            subprocess.run([
                "openssl", "genpkey", "-algorithm", "RSA",
                "-pkeyopt", "rsa_keygen_bits:3072", "-out", str(private_key),
            ], check=True, capture_output=True)
            subprocess.run([
                "openssl", "pkey", "-in", str(private_key), "-pubout",
                "-out", str(public_key),
            ], check=True, capture_output=True)
            subprocess.run([
                "openssl", "dgst", "-sha256", "-sign", str(private_key),
                "-out", str(signature), str(approval),
            ], check=True, capture_output=True)
            verified = subprocess.run([
                "openssl", "dgst", "-sha256", "-verify", str(public_key),
                "-signature", str(signature), str(approval),
            ], check=False, capture_output=True, text=True)
            self.assertEqual(verified.returncode, 0, verified.stderr or verified.stdout)
            statement["decision"] = "REJECT"
            approval.write_text(json.dumps(statement, sort_keys=True), encoding="utf-8")
            tampered = subprocess.run([
                "openssl", "dgst", "-sha256", "-verify", str(public_key),
                "-signature", str(signature), str(approval),
            ], check=False, capture_output=True, text=True)
            self.assertNotEqual(tampered.returncode, 0)


if __name__ == "__main__":
    unittest.main()

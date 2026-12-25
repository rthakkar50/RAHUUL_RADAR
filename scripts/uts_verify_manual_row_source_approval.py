#!/usr/bin/env python3
"""Verify a trusted reviewer signature over manual NSE row evidence.

This is a separate, weaker evidence route for cases where Chrome HAR with the
response body is unavailable. It attests manual reviewer inspection of the
DOM/screenshot and the exact capture digests; it never claims row-to-request
or request-to-response binding.
"""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from scripts.uts_build_nse_manual_row_evidence import build_manual_nse_row_evidence
from scripts.uts_inspect_source_receipts import inspect_capture_pair
from scripts.uts_verify_independent_source_approval import (
    TRUST_SCHEMA,
    _find_active_reviewer,
    _openssl,
    _read_json,
)
from strategy.uts.source_acquisition import load_angel_capture, load_nse_cm_capture

MANUAL_APPROVAL_SCHEMA = "RAHUUL_RADAR_UTS_MANUAL_ROW_SOURCE_APPROVAL_V1"
MANUAL_DECISION = "APPROVE_MANUAL_NSE_ROW_AND_CAPTURE_CORROBORATION"
APPROVAL_SCOPE = "MANUAL_SOURCE_REVIEW_ONLY_NOT_TRADING_AUTHORIZATION"


def verify_manual_row_source_approval(
    *, angel_file, angel_receipt, nse_file, nse_receipt,
    row_html_file, screenshot_file, row_evidence_file,
    approval_file, signature_file, reviewer_public_key,
    trusted_reviewers_file, now_dt,
):
    if not isinstance(now_dt, datetime) or now_dt.tzinfo is None or now_dt.utcoffset() is None:
        raise ValueError("Aware verification timestamp required")

    receipt_result = inspect_capture_pair(
        angel_file=angel_file,
        angel_receipt=angel_receipt,
        nse_file=nse_file,
        nse_receipt=nse_receipt,
        now_dt=now_dt,
    )
    angel_capture = load_angel_capture(angel_file, angel_receipt)
    nse_capture = load_nse_cm_capture(nse_file, nse_receipt)
    if not angel_capture.payload or not nse_capture.payload:
        raise ValueError("Both original source payloads are required")

    evidence = _read_json(row_evidence_file, "manual NSE row evidence")
    if evidence.get("schema") != "RAHUUL_RADAR_UTS_NSE_MANUAL_ROW_EVIDENCE_V1":
        raise ValueError("Unexpected manual NSE row evidence schema")
    if evidence.get("evidence_mode") != "MANUAL_ROW_SNAPSHOT_NO_HAR":
        raise ValueError("Evidence must use the manual no-HAR mode")
    if evidence.get("evidence_status") != "MANUAL_ROW_CAPTURE_CORROBORATION_READY_FOR_REVIEW":
        raise ValueError("Manual NSE row evidence is not a review candidate")
    if evidence.get("row_to_request_binding_verified") is not False:
        raise ValueError("Manual evidence must not claim row-to-request binding")
    if evidence.get("request_to_response_binding_verified") is not False:
        raise ValueError("Manual evidence must not claim request-to-response binding")
    if evidence.get("har_available") is not False or evidence.get("har_sha256") is not None:
        raise ValueError("Manual evidence cannot claim a HAR artifact")

    rebuilt = build_manual_nse_row_evidence(
        nse_file=nse_file,
        nse_receipt=nse_receipt,
        row_html_file=row_html_file,
        screenshot_file=screenshot_file,
        now_dt=now_dt,
    )
    fields = (
        "evidence_mode", "evidence_status", "nse_report_page_url",
        "selected_report_label", "selected_report_edition", "report_date",
        "archive_url", "nse_capture_file_name", "nse_capture_retrieved_at",
        "nse_capture_http_status", "nse_capture_sha256", "nse_receipt_sha256", "nse_capture_byte_length",
        "dom_row_html_sha256", "screenshot_sha256", "screenshot_mime_type",
        "har_available", "har_sha256", "row_to_request_binding_verified",
        "request_to_response_binding_verified", "manual_visual_review_required",
        "manual_visual_review_confirmed", "independent_source_approval",
        "nse_edition_independently_approved", "production_catalog_approved",
        "live_order_authorized",
    )
    for field in fields:
        if evidence.get(field) != rebuilt.get(field):
            raise ValueError(f"Manual NSE row evidence changed or no longer verifies: {field}")

    approval = _read_json(approval_file, "manual source approval")
    if approval.get("schema") != MANUAL_APPROVAL_SCHEMA:
        raise ValueError("Unexpected manual source approval schema")
    if approval.get("decision") != MANUAL_DECISION:
        raise ValueError("Reviewer decision must explicitly approve manual NSE row corroboration")
    if approval.get("scope") != APPROVAL_SCOPE:
        raise ValueError("Manual reviewer scope must exclude catalogue and trading authorization")
    if approval.get("limitations_acknowledged") is not True:
        raise ValueError("Reviewer must acknowledge the manual evidence limitations")
    if approval.get("manual_visual_review_confirmed") is not True:
        raise ValueError("Reviewer must explicitly confirm visual inspection of the screenshot")
    if approval.get("har_unavailable_acknowledged") is not True:
        raise ValueError("Reviewer must acknowledge that HAR evidence is unavailable")
    if approval.get("row_to_request_binding_claimed") is not False:
        raise ValueError("Reviewer must not claim row-to-request binding")

    reviewer_id = approval.get("reviewer_id")
    if not isinstance(reviewer_id, str) or not reviewer_id.strip():
        raise ValueError("Reviewer ID required")
    reviewed_at = approval.get("reviewed_at")
    try:
        reviewed_dt = datetime.fromisoformat(str(reviewed_at).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Invalid reviewer timestamp") from exc
    if reviewed_dt.tzinfo is None or reviewed_dt.utcoffset() is None:
        raise ValueError("Reviewer timestamp must include timezone")
    if reviewed_dt.astimezone(timezone.utc) > now_dt.astimezone(timezone.utc):
        raise ValueError("Reviewer timestamp cannot be in the future")

    expected = {
        "angel_sha256": receipt_result["captures"][0]["sha256"],
        "nse_sha256": receipt_result["captures"][1]["sha256"],
        "angel_receipt_sha256": sha256(Path(angel_receipt).read_bytes()).hexdigest(),
        "nse_receipt_sha256": sha256(Path(nse_receipt).read_bytes()).hexdigest(),
        "nse_row_evidence_sha256": sha256(Path(row_evidence_file).read_bytes()).hexdigest(),
        "dom_row_html_sha256": rebuilt["dom_row_html_sha256"],
        "screenshot_sha256": rebuilt["screenshot_sha256"],
        "nse_report_date": rebuilt["report_date"],
        "nse_report_edition": rebuilt["selected_report_edition"],
        "evidence_mode": rebuilt["evidence_mode"],
    }
    for key, value in expected.items():
        if approval.get(key) != value:
            raise ValueError(f"Manual reviewer approval does not bind current evidence: {key}")

    trusted = _read_json(trusted_reviewers_file, "trusted reviewer registry")
    if trusted.get("schema") != TRUST_SCHEMA:
        raise ValueError("Unexpected trusted-reviewer registry schema")
    active = _find_active_reviewer(trusted, reviewer_id)
    public_key_bytes = Path(reviewer_public_key).read_bytes()
    public_key_sha = sha256(public_key_bytes).hexdigest()
    if active.get("public_key_sha256") != public_key_sha:
        raise ValueError("Reviewer public-key fingerprint does not match protected trust registry")

    openssl = shutil.which("openssl")
    if not openssl:
        raise ValueError("OpenSSL executable is required for detached signature verification")
    key_description = _openssl(
        openssl, "pkey", "-pubin", "-in", reviewer_public_key, "-text", "-noout"
    )
    key_size_match = re.search(r"Public-Key:\s*\((\d+)\s*bit\)", key_description)
    if not key_size_match or int(key_size_match.group(1)) < 3072:
        raise ValueError("Trusted reviewer key must be RSA with at least 3072 bits")
    _openssl(
        openssl, "dgst", "-sha256", "-verify", reviewer_public_key,
        "-signature", signature_file, approval_file,
    )

    return {
        "schema": "RAHUUL_RADAR_UTS_MANUAL_SOURCE_APPROVAL_VERIFICATION_V1",
        "verification": "TRUSTED_MANUAL_REVIEWER_SIGNATURE_AND_EVIDENCE_BINDING_PASSED",
        "reviewer_id": reviewer_id,
        "reviewed_at": reviewed_dt.astimezone(timezone.utc).isoformat(),
        "reviewer_public_key_sha256": public_key_sha,
        "angel_sha256": expected["angel_sha256"],
        "nse_sha256": expected["nse_sha256"],
        "angel_receipt_sha256": expected["angel_receipt_sha256"],
        "nse_receipt_sha256": expected["nse_receipt_sha256"],
        "nse_row_evidence_sha256": expected["nse_row_evidence_sha256"],
        "manual_independent_review_approved": True,
        "nse_edition_manual_review_approved": True,
        "har_row_to_request_binding_verified": False,
        "request_to_response_binding_verified": False,
        "production_catalog_approved": False,
        "live_order_authorized": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for option in (
        "angel-file", "angel-receipt", "nse-file", "nse-receipt",
        "row-html", "screenshot", "row-evidence", "approval", "signature",
        "reviewer-public-key", "trusted-reviewers",
    ):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = verify_manual_row_source_approval(
            angel_file=args.angel_file,
            angel_receipt=args.angel_receipt,
            nse_file=args.nse_file,
            nse_receipt=args.nse_receipt,
            row_html_file=args.row_html,
            screenshot_file=args.screenshot,
            row_evidence_file=args.row_evidence,
            approval_file=args.approval,
            signature_file=args.signature,
            reviewer_public_key=args.reviewer_public_key,
            trusted_reviewers_file=args.trusted_reviewers,
            now_dt=datetime.now(timezone.utc),
        )
    except (OSError, TypeError, ValueError, RuntimeError, KeyError) as exc:
        print(f"MANUAL_NSE_SOURCE_APPROVAL_BLOCKED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

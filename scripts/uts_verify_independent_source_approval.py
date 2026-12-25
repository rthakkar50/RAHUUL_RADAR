#!/usr/bin/env python3
"""Verify an independent, trusted reviewer's signed UTS source-approval statement.

This gate is limited to exact source provenance and NSE edition evidence. It
can never approve a production catalogue or authorize live orders.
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

from scripts.uts_build_nse_row_evidence import build_nse_row_evidence
from scripts.uts_inspect_source_receipts import inspect_capture_pair
from strategy.uts.source_acquisition import load_angel_capture, load_nse_cm_capture

APPROVAL_SCHEMA = "RAHUUL_RADAR_UTS_SOURCE_APPROVAL_V1"
TRUST_SCHEMA = "RAHUUL_RADAR_UTS_TRUSTED_REVIEWERS_V1"
EXPECTED_DECISION = "APPROVE_SOURCE_PROVENANCE_AND_NSE_EDITION"
EXPECTED_SCOPE = "SOURCE_PROVENANCE_ONLY_NOT_TRADING_AUTHORIZATION"


def _read_json(path, label):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read {label} JSON") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} JSON must be an object")
    return value


def _sha256_file(path):
    digest = sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _openssl(openssl, *args):
    result = subprocess.run(
        [openssl, *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "OpenSSL command failed").strip()
        raise ValueError(detail)
    return result.stdout


def _find_active_reviewer(trusted_registry, reviewer_id):
    if trusted_registry.get("schema") != TRUST_SCHEMA:
        raise ValueError("Unexpected trusted-reviewer registry schema")
    reviewers = trusted_registry.get("reviewers")
    if not isinstance(reviewers, list):
        raise ValueError("Trusted reviewer list required")
    active = [
        item for item in reviewers
        if isinstance(item, dict)
        and item.get("reviewer_id") == reviewer_id
        and item.get("role") == "INDEPENDENT_SOURCE_REVIEWER"
        and item.get("status") == "ACTIVE"
    ]
    if len(active) != 1:
        raise ValueError("Reviewer is not uniquely present as an active trusted independent reviewer")
    return active[0]


def verify_independent_source_approval(
    *, angel_file, angel_receipt, nse_file, nse_receipt,
    har_file, row_html_file, screenshot_file, row_evidence_file,
    approval_file, signature_file, reviewer_public_key, trusted_reviewers_file,
    now_dt,
):
    if not isinstance(now_dt, datetime) or now_dt.tzinfo is None or now_dt.utcoffset() is None:
        raise ValueError("Aware verification timestamp required")

    # Re-open and re-check exact source receipt payloads and freshness.
    receipt_result = inspect_capture_pair(
        angel_file=angel_file,
        angel_receipt=angel_receipt,
        nse_file=nse_file,
        nse_receipt=nse_receipt,
        now_dt=now_dt,
    )
    angel_capture = load_angel_capture(angel_file, angel_receipt)
    nse_capture = load_nse_cm_capture(nse_file, nse_receipt)

    # Re-perform the row/HAR/body/DOM check; a stale or edited evidence JSON
    # cannot be accepted merely because a reviewer signed its filename.
    row_evidence = _read_json(row_evidence_file, "NSE row evidence")
    created_at = row_evidence.get("created_at")
    try:
        evidence_time = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("NSE row evidence has invalid creation timestamp") from exc
    if evidence_time.tzinfo is None or evidence_time.utcoffset() is None:
        raise ValueError("NSE row evidence timestamp must include timezone")

    rebuilt = build_nse_row_evidence(
        nse_file=nse_file,
        nse_receipt=nse_receipt,
        har_file=har_file,
        row_html_file=row_html_file,
        screenshot_file=screenshot_file,
        now_dt=evidence_time,
    )
    if row_evidence.get("schema") != rebuilt["schema"]:
        raise ValueError("Unexpected NSE row evidence schema")
    if row_evidence.get("evidence_status") != rebuilt["evidence_status"]:
        raise ValueError("NSE row evidence status is not a valid bound-evidence state")
    evidence_fields = (
        "nse_report_page_url", "selected_report_label", "selected_report_edition",
        "report_date", "archive_url", "nse_capture_sha256", "nse_capture_byte_length",
        "dom_row_html_sha256", "screenshot_sha256", "har_sha256", "matched_har_request",
    )
    for field in evidence_fields:
        if row_evidence.get(field) != rebuilt.get(field):
            raise ValueError(f"NSE row evidence field changed or no longer verifies: {field}")

    approval = _read_json(approval_file, "independent source approval")
    if approval.get("schema") != APPROVAL_SCHEMA:
        raise ValueError("Unexpected independent approval schema")
    if approval.get("decision") != EXPECTED_DECISION:
        raise ValueError("Reviewer decision must explicitly approve source provenance and NSE edition")
    if approval.get("scope") != EXPECTED_SCOPE:
        raise ValueError("Reviewer approval scope must exclude trading authorization")
    if approval.get("limitations_acknowledged") is not True:
        raise ValueError("Reviewer must acknowledge the approval limitations")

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
        "nse_row_evidence_sha256": sha256(Path(row_evidence_file).read_bytes()).hexdigest(),
        "har_sha256": rebuilt["har_sha256"],
        "dom_row_html_sha256": rebuilt["dom_row_html_sha256"],
        "screenshot_sha256": rebuilt["screenshot_sha256"],
        "nse_report_date": rebuilt["report_date"],
        "nse_report_edition": rebuilt["selected_report_edition"],
    }
    for key, value in expected.items():
        if approval.get(key) != value:
            raise ValueError(f"Reviewer approval does not bind current evidence: {key}")

    trusted = _read_json(trusted_reviewers_file, "trusted reviewer registry")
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

    # Source approval is limited to exact hashes and the corroborated NSE row.
    # Production catalogue and live trading always remain separate gates.
    return {
        "schema": "RAHUUL_RADAR_UTS_SOURCE_APPROVAL_VERIFICATION_V1",
        "verification": "TRUSTED_REVIEWER_SIGNATURE_AND_EVIDENCE_BINDING_PASSED",
        "reviewer_id": reviewer_id,
        "reviewed_at": reviewed_dt.astimezone(timezone.utc).isoformat(),
        "reviewer_public_key_sha256": public_key_sha,
        "angel_sha256": expected["angel_sha256"],
        "nse_sha256": expected["nse_sha256"],
        "nse_row_evidence_sha256": expected["nse_row_evidence_sha256"],
        "independent_source_approval": True,
        "angel_independently_approved": True,
        "nse_independently_approved": True,
        "nse_edition_independently_approved": True,
        "production_catalog_approved": False,
        "live_order_authorized": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for option in (
        "angel-file", "angel-receipt", "nse-file", "nse-receipt", "har",
        "row-html", "screenshot", "row-evidence", "approval", "signature",
        "reviewer-public-key", "trusted-reviewers",
    ):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = verify_independent_source_approval(
            angel_file=args.angel_file,
            angel_receipt=args.angel_receipt,
            nse_file=args.nse_file,
            nse_receipt=args.nse_receipt,
            har_file=args.har,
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
        print(f"INDEPENDENT_SOURCE_APPROVAL_BLOCKED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

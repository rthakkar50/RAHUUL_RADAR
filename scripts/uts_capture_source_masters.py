#!/usr/bin/env python3
"""Capture Angel and NSE CM MII source masters with exact HTTP receipts.

Run from the repository root. Copy the direct file URL only after selecting
'NSE Listed securities' on the official NSE All Reports page.
"""
import argparse
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
import sys

from strategy.uts.source_acquisition import (
    NSE_LISTED_EDITION,
    download_angel_master,
    download_nse_cm_mii_master,
)


def _json_value(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Unsupported receipt value: {type(value).__name__}")


def _save_capture(output_dir, file_name, source_kind, capture):
    payload_path = output_dir / file_name
    receipt_path = output_dir / (file_name + ".receipt.json")
    if payload_path.exists() or receipt_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing capture: {file_name}")

    receipt_document = {
        "schema": "RAHUUL_RADAR_UTS_HTTP_CAPTURE_V1",
        "source_kind": source_kind,
        "approval_status": "PENDING_INDEPENDENT_REVIEW",
        "receipt": asdict(capture.receipt),
    }
    payload_tmp = payload_path.with_name(payload_path.name + ".part")
    receipt_tmp = receipt_path.with_name(receipt_path.name + ".part")
    try:
        with payload_tmp.open("xb") as stream:
            stream.write(capture.payload)
            stream.flush()
        with receipt_tmp.open("x", encoding="utf-8") as stream:
            json.dump(
                receipt_document,
                stream,
                indent=2,
                sort_keys=True,
                default=_json_value,
            )
            stream.write("\n")
            stream.flush()
        payload_tmp.replace(payload_path)
        receipt_tmp.replace(receipt_path)
    except Exception:
        payload_tmp.unlink(missing_ok=True)
        receipt_tmp.unlink(missing_ok=True)
        payload_path.unlink(missing_ok=True)
        receipt_path.unlink(missing_ok=True)
        raise

    return payload_path, receipt_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--nse-url",
        required=True,
        help=("Exact URL copied from the NSE Listed securities row download action; "
              "preserve the full URL and query string. Filename alone cannot select an edition."),
    )
    parser.add_argument(
        "--nse-edition",
        required=True,
        choices=[NSE_LISTED_EDITION],
        help="Must be exactly the NSE-listed-only edition; combined edition is rejected",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="New or empty destination directory for payloads and receipt sidecars",
    )
    parser.add_argument("--timeout", type=int, default=90)
    args = parser.parse_args(argv)

    if args.timeout < 5 or args.timeout > 300:
        parser.error("--timeout must be between 5 and 300 seconds")

    output_dir = args.out_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if any(output_dir.iterdir()):
        parser.error("--out-dir must be empty; captures are never overwritten")

    try:
        angel = download_angel_master(timeout=args.timeout)
        nse = download_nse_cm_mii_master(
            args.nse_url,
            report_edition=args.nse_edition,
            timeout=args.timeout,
        )
        angel_name = "OpenAPIScripMaster.json"
        nse_name = nse.receipt.file_name
        angel_paths = _save_capture(
            output_dir, angel_name, "ANGEL_ONE_DAILY_INSTRUMENT_MASTER", angel
        )
        nse_paths = _save_capture(
            output_dir, nse_name, "NSE_CM_MII_NSE_LISTED_SECURITIES", nse
        )
    except Exception as exc:
        print(f"SOURCE_CAPTURE_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    for label, paths, capture in (
        ("ANGEL", angel_paths, angel),
        ("NSE", nse_paths, nse),
    ):
        receipt = capture.receipt
        print(f"{label}_FILE={paths[0]}")
        print(f"{label}_RECEIPT={paths[1]}")
        print(f"{label}_HTTP_STATUS={receipt.http_status}")
        print(f"{label}_BYTES={receipt.byte_length}")
        print(f"{label}_SHA256={receipt.payload_sha256}")
        print(f"{label}_FINAL_URL={receipt.final_url}")
        print(f"{label}_RETRIEVED_AT={receipt.retrieved_at.isoformat()}")
        print(f"{label}_APPROVAL=PENDING_INDEPENDENT_REVIEW")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

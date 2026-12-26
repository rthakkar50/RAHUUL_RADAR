#!/usr/bin/env python3
"""Capture one documented Paytm-native Security Master CSV.

Obtain --file-name from the Paytm developer portal/API documentation for your
own app. The script deliberately has no guessed default filename. It performs
a read-only HTTPS GET, saves raw CSV bytes plus a receipt, and never calls an
order endpoint or uses broker credentials.
"""
import argparse
import sys
from pathlib import Path

from strategy.uts.paytm_security_master_capture import (
    capture_paytm_security_master,
    preview_paytm_csv,
    save_paytm_security_master_capture,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--file-name",
        required=True,
        help="Exact supported file_name copied from the Paytm developer documentation",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="Empty output directory for the CSV and receipt sidecar",
    )
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument(
        "--preview-rows",
        type=int,
        default=5,
        help="Print at most this many raw CSV rows (0-20); no column meanings are inferred",
    )
    args = parser.parse_args(argv)

    output_dir = args.out_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if any(output_dir.iterdir()):
        parser.error("--out-dir must be empty; existing captures are never overwritten")

    try:
        if not 0 <= args.preview_rows <= 20:
            parser.error("--preview-rows must be between 0 and 20")
        capture = capture_paytm_security_master(args.file_name, timeout=args.timeout)
        payload_path, receipt_path = save_paytm_security_master_capture(output_dir, capture)
        preview = preview_paytm_csv(capture.payload, limit=args.preview_rows)
    except Exception as exc:
        print(f"PAYTM_SECURITY_MASTER_CAPTURE_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    receipt = capture.receipt
    print(f"PAYTM_FILE={payload_path}")
    print(f"PAYTM_RECEIPT={receipt_path}")
    print(f"PAYTM_HTTP_STATUS={receipt.http_status}")
    print(f"PAYTM_BYTES={receipt.byte_length}")
    print(f"PAYTM_SHA256={receipt.payload_sha256}")
    print(f"PAYTM_FINAL_URL={receipt.final_url}")
    print(f"PAYTM_RETRIEVED_AT={receipt.retrieved_at.isoformat()}")
    print(f"PAYTM_CSV_COLUMNS={len(receipt.csv_headers)}")
    print(f"PAYTM_CSV_ROWS={receipt.csv_row_count}")
    print(f"PAYTM_CSV_HEADERS={','.join(receipt.csv_headers)}")
    print("PAYTM_SAMPLE_ROWS_JSON=" + __import__("json").dumps(preview, ensure_ascii=False))
    print("PAYTM_SOURCE_APPROVAL=PENDING_INDEPENDENT_REVIEW")
    print("PRODUCTION_CATALOG_APPROVED=false")
    print("LIVE_ORDER_AUTHORIZED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

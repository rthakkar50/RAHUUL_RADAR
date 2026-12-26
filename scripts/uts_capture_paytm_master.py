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
    args = parser.parse_args(argv)

    output_dir = args.out_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if any(output_dir.iterdir()):
        parser.error("--out-dir must be empty; existing captures are never overwritten")

    try:
        capture = capture_paytm_security_master(args.file_name, timeout=args.timeout)
        payload_path, receipt_path = save_paytm_security_master_capture(output_dir, capture)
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
    print("PAYTM_SOURCE_APPROVAL=PENDING_INDEPENDENT_REVIEW")
    print("PRODUCTION_CATALOG_APPROVED=false")
    print("LIVE_ORDER_AUTHORIZED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

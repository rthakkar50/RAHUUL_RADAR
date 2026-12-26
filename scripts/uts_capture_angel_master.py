#!/usr/bin/env python3
"""Capture only Angel One's daily instrument master with an exact HTTP receipt.

This command intentionally does not contact NSE or any other exchange website.
It stores the original Angel payload and a receipt marked pending review; it
does not approve source provenance, decode tick units, publish a catalogue, or
authorize an order.
"""
import argparse
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
import sys

from strategy.uts.source_acquisition import (
    download_angel_master,
    load_angel_capture,
)
from strategy.uts.angel_instrument_master_parser import parse_angel_cash_master_raw


def _json_value(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Unsupported receipt value: {type(value).__name__}")


def _save_capture(output_dir, capture):
    payload_path = output_dir / "OpenAPIScripMaster.json"
    receipt_path = output_dir / "OpenAPIScripMaster.json.receipt.json"
    if payload_path.exists() or receipt_path.exists():
        raise FileExistsError("Refusing to overwrite an existing Angel capture")

    receipt_document = {
        "schema": "RAHUUL_RADAR_UTS_HTTP_CAPTURE_V1",
        "source_kind": "ANGEL_ONE_DAILY_INSTRUMENT_MASTER",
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
        "--out-dir",
        type=Path,
        required=True,
        help="Empty destination directory for the Angel payload and receipt sidecar",
    )
    parser.add_argument("--timeout", type=int, default=90)
    args = parser.parse_args(argv)

    if not 5 <= args.timeout <= 300:
        parser.error("--timeout must be between 5 and 300 seconds")

    output_dir = args.out_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if any(output_dir.iterdir()):
        parser.error("--out-dir must be empty; existing files are never overwritten")

    try:
        capture = download_angel_master(timeout=args.timeout)
        paths = _save_capture(output_dir, capture)

        # Re-load exact bytes and typed receipt from disk before reporting success.
        loaded = load_angel_capture(paths[0], paths[1])
        raw_records = parse_angel_cash_master_raw(loaded.payload)
    except Exception as exc:
        print(
            f"ANGEL_MASTER_CAPTURE_FAILED: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 2

    receipt = loaded.receipt
    print(f"ANGEL_FILE={paths[0]}")
    print(f"ANGEL_RECEIPT={paths[1]}")
    print(f"ANGEL_HTTP_STATUS={receipt.http_status}")
    print(f"ANGEL_BYTES={receipt.byte_length}")
    print(f"ANGEL_SHA256={receipt.payload_sha256}")
    print(f"ANGEL_FINAL_URL={receipt.final_url or receipt.source_url}")
    print(f"ANGEL_RETRIEVED_AT={receipt.retrieved_at.isoformat()}")
    print(f"ANGEL_NSE_CASH_EQ_RECORDS={len(raw_records)}")
    print("ANGEL_APPROVAL=PENDING_INDEPENDENT_REVIEW")
    print("NSE_REQUESTS=0")
    print("PRODUCTION_CATALOG_APPROVED=false")
    print("LIVE_ORDER_AUTHORIZED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

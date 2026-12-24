#!/usr/bin/env python3
"""Inspect UTS capture sidecars offline; never grant independent source approval."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

from strategy.uts.angel_master_receipt import verify_angel_master_receipt
from strategy.uts.market_profiles import UTSMarketProfileRegistry
from strategy.uts.nse_cm_source_receipt import verify_nse_cm_source_receipt
from strategy.uts.source_acquisition import load_angel_capture, load_nse_cm_capture


def inspect_capture_pair(*, angel_file, angel_receipt, nse_file, nse_receipt, now_dt):
    """Check structural integrity and freshness only; no approval is conferred."""
    if not isinstance(now_dt, datetime) or now_dt.tzinfo is None or now_dt.utcoffset() is None:
        raise ValueError("Aware inspection timestamp required")
    now = now_dt.astimezone(timezone.utc)
    angel = load_angel_capture(angel_file, angel_receipt)
    nse = load_nse_cm_capture(nse_file, nse_receipt)

    # These callbacks permit structural validation only. They do not establish
    # source provenance, edition selection, or independent approval.
    structural_only = lambda receipt, digest: True
    angel_hash = verify_angel_master_receipt(angel.payload, angel.receipt, approve=structural_only)
    nse_hash = verify_nse_cm_source_receipt(nse.payload, nse.receipt, approve=structural_only)
    max_age = UTSMarketProfileRegistry.CONTRACT_METADATA_MAX_AGE
    rows = []
    for name, capture, digest in (("ANGEL", angel, angel_hash), ("NSE", nse, nse_hash)):
        retrieved = capture.receipt.retrieved_at.astimezone(timezone.utc)
        age = now - retrieved
        if not timedelta(0) <= age <= max_age:
            raise ValueError(f"{name} capture outside freshness policy")
        rows.append({
            "source": name,
            "sha256": digest,
            "byte_length": len(capture.payload),
            "retrieved_at": retrieved.isoformat(),
            "http_status": capture.receipt.http_status,
            "age_seconds": int(age.total_seconds()),
        })
    return {
        "inspection": "STRUCTURAL_AND_FRESHNESS_CHECK_PASSED",
        "independent_source_approval": False,
        "nse_edition_independently_verified": False,
        "production_catalog_approved": False,
        "live_order_authorized": False,
        "captures": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("angel-file", "angel-receipt", "nse-file", "nse-receipt"):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = inspect_capture_pair(
            angel_file=args.angel_file, angel_receipt=args.angel_receipt,
            nse_file=args.nse_file, nse_receipt=args.nse_receipt,
            now_dt=datetime.now(timezone.utc),
        )
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        print(f"RECEIPT_INSPECTION_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

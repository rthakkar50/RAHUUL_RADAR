#!/usr/bin/env python3
"""Audit UTS source-capture integrity and catalogue readiness without approvals.

This command is diagnostic only. It never grants source approval, creates a
trusted catalogue, or authorizes live orders.
"""
import argparse
import csv
from collections import Counter
from datetime import datetime, timezone
import gzip
import io
import json
from pathlib import Path
import sys

from scripts.uts_inspect_source_receipts import inspect_capture_pair
from strategy.uts.cash_tick_decoder import parse_raw_tick_decimal
from strategy.uts.angel_instrument_master_parser import parse_angel_cash_master_raw
from strategy.uts.nse_cm_mii_master_parser import parse_nse_cm_mii_master
from strategy.uts.source_acquisition import load_angel_capture, load_nse_cm_capture

MAX_NSE_UNCOMPRESSED_BYTES = 64 * 1024 * 1024


def _read_nse_rows(payload):
    """Read bounded raw NSE CSV rows for edition-marker diagnostics."""
    with gzip.GzipFile(fileobj=io.BytesIO(payload), mode="rb") as stream:
        raw = stream.read(MAX_NSE_UNCOMPRESSED_BYTES + 1)
    if len(raw) > MAX_NSE_UNCOMPRESSED_BYTES:
        raise ValueError("NSE master exceeds uncompressed size limit")
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)):
        raise ValueError("Missing or duplicate NSE CSV headers")
    return reader.fieldnames, list(reader)


def audit_catalogue_readiness(
    *, angel_file, angel_receipt, nse_file, nse_receipt, now_dt
):
    """Return structural/raw diagnostics; every approval field remains false."""
    receipt_audit = inspect_capture_pair(
        angel_file=angel_file,
        angel_receipt=angel_receipt,
        nse_file=nse_file,
        nse_receipt=nse_receipt,
        now_dt=now_dt,
    )
    angel_capture = load_angel_capture(angel_file, angel_receipt)
    nse_capture = load_nse_cm_capture(nse_file, nse_receipt)

    angel_total = json.loads(angel_capture.payload)
    angel_rows = parse_angel_cash_master_raw(angel_capture.payload)
    nse_headers, nse_source_rows = _read_nse_rows(nse_capture.payload)

    active_eq_source_rows = [
        row for row in nse_source_rows
        if row.get("SctySrs") == "EQ" and row.get("DelFlg") == "N"
    ]
    bse_symbol_suffix_count = sum(
        1 for row in active_eq_source_rows
        if (row.get("TckrSymb") or "").endswith("$")
    )
    bse_prtd2_count = sum(
        1 for row in active_eq_source_rows if row.get("PrtdToTrad") == "2"
    )

    base = {
        "schema": "RAHUUL_RADAR_UTS_CATALOGUE_READINESS_AUDIT_V1",
        "stage": "UTS-04K",
        "audit_type": "STRUCTURAL_FRESHNESS_AND_RAW_CATALOGUE_DIAGNOSTIC",
        "receipt_inspection": receipt_audit["inspection"],
        "angel_source": {
            "http_status": angel_capture.receipt.http_status,
            "content_type": angel_capture.receipt.content_type,
            "retrieved_at": angel_capture.receipt.retrieved_at.isoformat(),
            "byte_length": len(angel_capture.payload),
            "sha256": receipt_audit["captures"][0]["sha256"],
            "source_url": angel_capture.receipt.source_url,
        },
        "nse_source": {
            "http_status": nse_capture.receipt.http_status,
            "content_type": nse_capture.receipt.content_type,
            "retrieved_at": nse_capture.receipt.retrieved_at.isoformat(),
            "byte_length": len(nse_capture.payload),
            "sha256": receipt_audit["captures"][1]["sha256"],
            "source_url": nse_capture.receipt.source_url,
            "report_page_url": nse_capture.receipt.report_page_url,
            "report_edition_claim": nse_capture.receipt.report_edition,
        },
        "angel_master_total_records": len(angel_total),
        "angel_nse_cash_eq_records": len(angel_rows),
        "nse_csv_total_records": len(nse_source_rows),
        "nse_csv_header_count": len(nse_headers),
        "nse_active_eq_source_rows": len(active_eq_source_rows),
        "nse_edition_markers": {
            "bse_exclusive_symbol_suffix_dollar": bse_symbol_suffix_count,
            "prtd_to_trade_value_2": bse_prtd2_count,
            "content_consistent_with_nse_only_edition": (
                bse_symbol_suffix_count == 0 and bse_prtd2_count == 0
            ),
            "row_to_download_request_binding_verified": False,
        },
        "source_approval": {
            "angel_independently_approved": False,
            "nse_independently_approved": False,
            "nse_edition_independently_verified": False,
        },
        "catalogue_approval": {
            "angel_supported_subset_approved": False,
            "full_nse_cash_universe_approved": False,
            "production_catalog_approved": False,
            "live_order_authorized": False,
        },
    }

    # BSE-exclusive markers are forbidden in this NSE-only UTS parser. Stop
    # before attempting to normalize their symbols into ordinary NSE EQ.
    if bse_symbol_suffix_count or bse_prtd2_count:
        base.update({
            "raw_reconciliation_pass": False,
            "catalogue_decision": "BLOCKED_BSE_EXCLUSIVE_MARKERS_PRESENT",
            "blockers": [
                "NSE payload contains BSE-exclusive markers; NSE-listed-only scope is not established.",
                "Independent source approval remains pending.",
            ],
        })
        return base

    nse_rows = parse_nse_cm_mii_master(
        nse_capture.payload,
        retrieved_at=nse_capture.receipt.retrieved_at,
        decode_tick=parse_raw_tick_decimal,
    )
    angel_by_symbol = {row.symbol: row for row in angel_rows}
    nse_by_symbol = {row.symbol: row for row in nse_rows}
    common = sorted(set(angel_by_symbol) & set(nse_by_symbol))
    angel_missing_from_nse = sorted(set(angel_by_symbol) - set(nse_by_symbol))
    nse_missing_from_angel = sorted(set(nse_by_symbol) - set(angel_by_symbol))

    token_mismatches = []
    lot_mismatches = []
    raw_tick_mismatches = []
    for symbol in common:
        angel_row = angel_by_symbol[symbol]
        nse_row = nse_by_symbol[symbol]
        if angel_row.token != nse_row.token:
            token_mismatches.append(symbol)
        if angel_row.lot_size != nse_row.lot_size:
            lot_mismatches.append(symbol)
        if angel_row.raw_tick_size != parse_raw_tick_decimal(nse_row.raw_bid_interval):
            raw_tick_mismatches.append(symbol)

    all_status = Counter(row.normal_market_status_raw for row in nse_rows)
    all_permitted = Counter(row.permitted_to_trade_raw for row in nse_rows)
    all_eligible = Counter(row.normal_market_eligible_raw for row in nse_rows)
    matched_nse_rows = [nse_by_symbol[symbol] for symbol in common]
    matched_status = Counter(row.normal_market_status_raw for row in matched_nse_rows)
    matched_permitted = Counter(row.permitted_to_trade_raw for row in matched_nse_rows)
    matched_eligible = Counter(row.normal_market_eligible_raw for row in matched_nse_rows)
    matched_permitted_and_eligible = sum(
        row.permitted_to_trade_raw == "1"
        and row.normal_market_eligible_raw == "1"
        for row in matched_nse_rows
    )
    matched_status_2_or_5 = sum(
        row.normal_market_status_raw in {"2", "5"}
        for row in matched_nse_rows
    )

    raw_pass = (
        len(common) == len(angel_rows)
        and not angel_missing_from_nse
        and not token_mismatches
        and not lot_mismatches
        and not raw_tick_mismatches
    )
    coverage = (len(common) / len(nse_rows)) if nse_rows else 0.0
    blockers = [
        "Angel and NSE receipts are structurally bound to bytes, but neither has independent source approval.",
        "The NSE receipt stores a caller-supplied edition label; it does not bind the selected report row to the archive request.",
        "NSE-only content markers corroborate the claimed edition but are not independent row-selection proof.",
        "Live order eligibility requires a separate current broker/exchange permission and live market-state check.",
    ]
    if nse_missing_from_angel:
        blockers.append(
            "Angel master does not cover the full NSE active-EQ universe; missing symbols remain unresolved."
        )
    if not raw_pass:
        blockers.append("Angel/NSE raw identity, lot, or tick reconciliation contains discrepancies.")

    base.update({
        "nse_active_eq_records_parsed": len(nse_rows),
        "angel_nse_eq_symbols_missing_from_nse": len(angel_missing_from_nse),
        "nse_active_eq_symbols_missing_from_angel": len(nse_missing_from_angel),
        "common_symbols": len(common),
        "full_nse_universe_coverage_pct": round(coverage * 100, 4),
        "token_mismatches": len(token_mismatches),
        "lot_size_mismatches": len(lot_mismatches),
        "raw_tick_mismatches": len(raw_tick_mismatches),
        "nse_market_status_distribution": dict(sorted(all_status.items())),
        "nse_permitted_to_trade_distribution": dict(sorted(all_permitted.items())),
        "nse_eligibility_distribution": dict(sorted(all_eligible.items())),
        "matched_market_status_distribution": dict(sorted(matched_status.items())),
        "matched_permitted_to_trade_distribution": dict(sorted(matched_permitted.items())),
        "matched_eligibility_distribution": dict(sorted(matched_eligible.items())),
        "matched_permitted_and_eligible_count": matched_permitted_and_eligible,
        "matched_status_2_or_5_count": matched_status_2_or_5,
        "raw_reconciliation_pass": raw_pass,
        "catalogue_scope_candidate": "ANGEL_SUPPORTED_NSE_CASH_EQ_SUBSET_ONLY",
        "full_nse_universe_coverage_complete": not nse_missing_from_angel,
        "catalogue_decision": (
            "BLOCKED_PENDING_INDEPENDENT_SOURCE_AND_ROW_SELECTION_APPROVAL"
            if raw_pass else "BLOCKED_RAW_RECONCILIATION_FAILURE"
        ),
        "blockers": blockers,
    })
    return base


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("angel-file", "angel-receipt", "nse-file", "nse-receipt"):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = audit_catalogue_readiness(
            angel_file=args.angel_file,
            angel_receipt=args.angel_receipt,
            nse_file=args.nse_file,
            nse_receipt=args.nse_receipt,
            now_dt=datetime.now(timezone.utc),
        )
    except (OSError, TypeError, ValueError, RuntimeError, KeyError) as exc:
        print(
            f"CATALOGUE_READINESS_AUDIT_FAILED: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Explain Angel/NSE cash-EQ coverage gaps using NSE static master flags.

Diagnostic only: does not infer live eligibility, approve sources, publish a
catalogue, or authorize orders.
"""
import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sys

from scripts.uts_inspect_source_receipts import inspect_capture_pair
from strategy.uts.angel_instrument_master_parser import parse_angel_cash_master_raw
from strategy.uts.cash_tick_decoder import parse_raw_tick_decimal
from strategy.uts.nse_cm_mii_master_parser import parse_nse_cm_mii_master
from strategy.uts.source_acquisition import load_angel_capture, load_nse_cm_capture

MAX_NSE_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
STATUS_LABELS = {
    "1": "PREOPEN_ONLY_FOR_NORMAL_MARKET",
    "2": "OPEN",
    "3": "SUSPENDED",
    "4": "PREOPEN_EXTENDED",
    "5": "STOCK_OPEN_WITH_MARKET",
    "6": "PRICE_DISCOVERY_FOR_PREOPEN_ELIGIBLE_SECURITIES",
}
ELIGIBILITY_LABELS = {
    "0": "NOT_ELIGIBLE_IN_NORMAL_MARKET",
    "1": "ELIGIBLE_IN_NORMAL_MARKET",
}
PERMITTED_LABELS = {
    "0": "LISTED_NOT_PERMITTED_TO_TRADE",
    "1": "PERMITTED_TO_TRADE",
    "2": "BSE_LISTED_ALTERNATE_VENUE_CONDITION",
}
MISSING_CSV_FIELDS = [
    "symbol", "nse_token", "isin", "series", "lot_size", "raw_bid_interval",
    "permitted_to_trade_raw", "permitted_to_trade_label",
    "normal_market_status_raw", "normal_market_status_label",
    "normal_market_eligible_raw", "normal_market_eligible_label",
    "angel_exact_symbol_any_segment", "angel_exact_symbol_segments",
    "angel_exact_symbol_in_bse", "angel_bse_token",
    "angel_bse_lot_size", "angel_bse_raw_tick",
    "bse_lot_size_numeric_match", "bse_raw_tick_numeric_match",
    "bse_same_symbol_identity_verified",
]


def _read_angel_json(payload):
    rows = json.loads(payload)
    if not isinstance(rows, list) or not rows:
        raise ValueError("Angel payload must be a non-empty JSON array")
    return rows


def _read_angel_symbol_indexes(angel_rows):
    """Index exact all-segment and BSE symbols as leads, not ISIN identity."""
    all_symbols = defaultdict(list)
    bse_symbols = defaultdict(list)
    for row in angel_rows:
        if not isinstance(row, dict):
            raise ValueError("Malformed Angel instrument record")
        segment = str(row.get("exch_seg") or "").strip().lower()
        symbol = row.get("symbol")
        if isinstance(symbol, str) and symbol.strip():
            all_symbols[symbol.strip()].append(row)
            if segment in {"bse", "bse_cm"}:
                bse_symbols[symbol.strip()].append(row)
    return all_symbols, bse_symbols


def _decimal_equal(left, right):
    try:
        a, b = Decimal(str(left)), Decimal(str(right))
    except (InvalidOperation, TypeError, ValueError):
        return False
    return a.is_finite() and b.is_finite() and a == b


def _load_nse_rows(capture):
    records = parse_nse_cm_mii_master(
        capture.payload,
        retrieved_at=capture.receipt.retrieved_at,
        decode_tick=parse_raw_tick_decimal,
    )
    by_symbol = {}
    for record in records:
        if record.symbol in by_symbol:
            raise ValueError("Duplicate active NSE EQ symbol")
        if record.normal_market_status_raw not in STATUS_LABELS:
            raise ValueError("Unknown NSE normal-market status code")
        if record.normal_market_eligible_raw not in ELIGIBILITY_LABELS:
            raise ValueError("Unknown NSE normal-market eligibility code")
        if record.permitted_to_trade_raw not in PERMITTED_LABELS:
            raise ValueError("Unknown NSE permitted-to-trade code")
        by_symbol[record.symbol] = record
    return records, by_symbol


def audit_coverage_gaps(
    *, angel_file, angel_receipt, nse_file, nse_receipt, now_dt
):
    if not isinstance(now_dt, datetime) or now_dt.tzinfo is None or now_dt.utcoffset() is None:
        raise ValueError("Aware audit timestamp required")

    receipt_audit = inspect_capture_pair(
        angel_file=angel_file,
        angel_receipt=angel_receipt,
        nse_file=nse_file,
        nse_receipt=nse_receipt,
        now_dt=now_dt,
    )
    angel_capture = load_angel_capture(angel_file, angel_receipt)
    nse_capture = load_nse_cm_capture(nse_file, nse_receipt)

    angel_rows = _read_angel_json(angel_capture.payload)
    angel_eq = parse_angel_cash_master_raw(angel_capture.payload)
    angel_by_symbol = {record.symbol: record for record in angel_eq}
    all_angel_by_symbol, bse_by_symbol = _read_angel_symbol_indexes(angel_rows)

    nse_records, nse_by_symbol = _load_nse_rows(nse_capture)
    angel_symbols = set(angel_by_symbol)
    nse_symbols = set(nse_by_symbol)
    common = sorted(angel_symbols & nse_symbols)
    angel_missing_from_nse = sorted(angel_symbols - nse_symbols)
    nse_missing_from_angel = sorted(nse_symbols - angel_symbols)

    token_mismatches, lot_mismatches, tick_mismatches = [], [], []
    for symbol in common:
        a, n = angel_by_symbol[symbol], nse_by_symbol[symbol]
        if a.token != n.token:
            token_mismatches.append(symbol)
        if a.lot_size != n.lot_size:
            lot_mismatches.append(symbol)
        if a.raw_tick_size != parse_raw_tick_decimal(n.raw_bid_interval):
            tick_mismatches.append(symbol)

    normal_eligible = [
        record for record in nse_records
        if record.normal_market_eligible_raw == "1"
    ]
    normal_eligible_symbols = {record.symbol for record in normal_eligible}
    normal_eligible_missing = sorted(normal_eligible_symbols - angel_symbols)
    normal_eligible_covered = len(normal_eligible_symbols) - len(normal_eligible_missing)

    missing_records = [nse_by_symbol[symbol] for symbol in nse_missing_from_angel]
    missing_status = Counter(x.normal_market_status_raw for x in missing_records)
    missing_eligibility = Counter(x.normal_market_eligible_raw for x in missing_records)
    missing_permitted = Counter(x.permitted_to_trade_raw for x in missing_records)
    missing_permission_matrix = Counter(
        (x.normal_market_eligible_raw, x.permitted_to_trade_raw)
        for x in missing_records
    )
    full_permission_matrix = Counter(
        (x.normal_market_eligible_raw, x.permitted_to_trade_raw)
        for x in nse_records
    )
    matched_permission_matrix = Counter(
        (nse_by_symbol[s].normal_market_eligible_raw,
         nse_by_symbol[s].permitted_to_trade_raw)
        for s in common
    )

    missing_csv_rows = []
    bse_candidate_count = 0
    bse_lot_match_count = 0
    bse_tick_match_count = 0
    bse_both_match_count = 0
    bse_not_found_count = 0
    any_segment_not_found_count = 0

    for record in missing_records:
        all_candidates = all_angel_by_symbol.get(record.symbol, [])
        candidates = bse_by_symbol.get(record.symbol, [])
        bse_candidate = candidates[0] if candidates else None
        if not all_candidates:
            any_segment_not_found_count += 1
        if bse_candidate:
            bse_candidate_count += 1
            lot_match = str(bse_candidate.get("lotsize", "")) == str(record.lot_size)
            tick_match = _decimal_equal(
                bse_candidate.get("tick_size"), record.raw_bid_interval
            )
            bse_lot_match_count += int(lot_match)
            bse_tick_match_count += int(tick_match)
            bse_both_match_count += int(lot_match and tick_match)
            bse_token = str(bse_candidate.get("token") or "")
            bse_lot = str(bse_candidate.get("lotsize") or "")
            bse_tick = str(bse_candidate.get("tick_size") or "")
        else:
            bse_not_found_count += 1
            lot_match = tick_match = False
            bse_token = bse_lot = bse_tick = ""

        missing_csv_rows.append({
            "symbol": record.symbol,
            "nse_token": record.token,
            "isin": record.isin,
            "series": "EQ",
            "lot_size": record.lot_size,
            "raw_bid_interval": record.raw_bid_interval,
            "permitted_to_trade_raw": record.permitted_to_trade_raw,
            "permitted_to_trade_label": PERMITTED_LABELS[record.permitted_to_trade_raw],
            "normal_market_status_raw": record.normal_market_status_raw,
            "normal_market_status_label": STATUS_LABELS[record.normal_market_status_raw],
            "normal_market_eligible_raw": record.normal_market_eligible_raw,
            "normal_market_eligible_label": ELIGIBILITY_LABELS[record.normal_market_eligible_raw],
            "angel_exact_symbol_any_segment": bool(all_candidates),
            "angel_exact_symbol_segments": ";".join(sorted({str(x.get("exch_seg") or "") for x in all_candidates})),
            "angel_exact_symbol_in_bse": bool(bse_candidate),
            "angel_bse_token": bse_token,
            "angel_bse_lot_size": bse_lot,
            "angel_bse_raw_tick": bse_tick,
            "bse_lot_size_numeric_match": lot_match,
            "bse_raw_tick_numeric_match": tick_match,
            # Angel's daily master does not expose ISIN, so exact identity is
            # unverified even when the symbol/lot/tick values happen to match.
            "bse_same_symbol_identity_verified": False,
        })

    raw_reconciliation_pass = (
        len(common) == len(angel_eq)
        and not angel_missing_from_nse
        and not token_mismatches
        and not lot_mismatches
        and not tick_mismatches
    )
    eligible_coverage_pct = (
        100.0 * normal_eligible_covered / len(normal_eligible)
        if normal_eligible else 0.0
    )

    return {
        "schema": "RAHUUL_RADAR_UTS_COVERAGE_GAP_AUDIT_V1",
        "stage": "UTS-04L",
        "audit_type": "STATIC_MASTER_COVERAGE_AND_PERMISSION_FIELD_DIAGNOSTIC",
        "receipt_inspection": receipt_audit["inspection"],
        "angel_source_sha256": receipt_audit["captures"][0]["sha256"],
        "nse_source_sha256": receipt_audit["captures"][1]["sha256"],
        "angel_total_master_records": len(angel_rows),
        "angel_nse_cash_eq_records": len(angel_eq),
        "nse_active_eq_records": len(nse_records),
        "common_symbols": len(common),
        "angel_symbols_missing_from_nse": len(angel_missing_from_nse),
        "nse_active_eq_missing_from_angel": len(nse_missing_from_angel),
        "normal_market_eligible_nse_eq_records": len(normal_eligible),
        "normal_market_eligible_covered_by_angel": normal_eligible_covered,
        "normal_market_eligible_missing_from_angel": len(normal_eligible_missing),
        "normal_market_eligible_reference_coverage_pct": round(eligible_coverage_pct, 4),
        "normal_market_eligible_reference_coverage_complete": (
            len(normal_eligible_missing) == 0 and bool(normal_eligible)
        ),
        "nse_active_eq_missing_by_normal_market_status": dict(sorted(missing_status.items())),
        "nse_active_eq_missing_by_normal_market_eligibility": dict(sorted(missing_eligibility.items())),
        "nse_active_eq_missing_by_permitted_to_trade": dict(sorted(missing_permitted.items())),
        "missing_permission_matrix_eligibility_x_permitted": {
            f"eligibility_{eligibility}__permitted_{permitted}": count
            for (eligibility, permitted), count in sorted(missing_permission_matrix.items())
        },
        "full_nse_permission_matrix_eligibility_x_permitted": {
            f"eligibility_{eligibility}__permitted_{permitted}": count
            for (eligibility, permitted), count in sorted(full_permission_matrix.items())
        },
        "angel_matched_permission_matrix_eligibility_x_permitted": {
            f"eligibility_{eligibility}__permitted_{permitted}": count
            for (eligibility, permitted), count in sorted(matched_permission_matrix.items())
        },
        "angel_bse_exact_symbol_candidates_among_missing": bse_candidate_count,
        "angel_bse_candidates_lot_size_numeric_match": bse_lot_match_count,
        "angel_bse_candidates_raw_tick_numeric_match": bse_tick_match_count,
        "angel_bse_candidates_both_lot_and_raw_tick_match": bse_both_match_count,
        "missing_symbols_without_exact_symbol_in_angel_master_any_segment": any_segment_not_found_count,
        "missing_symbols_without_exact_symbol_in_angel_bse_segment": bse_not_found_count,
        "bse_candidates_identity_verified": False,
        "token_mismatches": len(token_mismatches),
        "lot_size_mismatches": len(lot_mismatches),
        "raw_tick_mismatches": len(tick_mismatches),
        "raw_reconciliation_pass": raw_reconciliation_pass,
        "coverage_decision": (
            "NORMAL_MARKET_ELIGIBLE_REFERENCE_COVERAGE_COMPLETE"
            if len(normal_eligible_missing) == 0 and bool(normal_eligible)
            else "NORMAL_MARKET_ELIGIBLE_REFERENCE_COVERAGE_INCOMPLETE"
        ),
        "interpretation_limits": [
            "ElgbltyNrmlMkt is a static Normal Market eligibility field, not a live market-state or broker-account permission check.",
            "PrtdToTrad is reported separately and is not overridden by normal-market eligibility.",
            "A same-name BSE record is only a cross-exchange candidate; Angel's captured master has no ISIN field to prove identity.",
            "This audit does not create a production catalogue or authorize orders.",
        ],
        "source_approval": {
            "angel_independently_approved": False,
            "nse_independently_approved": False,
            "nse_edition_independently_verified": False,
        },
        "catalogue_approval": {
            "normal_market_eligible_subset_approved": False,
            "production_catalog_approved": False,
            "live_order_authorized": False,
        },
        "_missing_csv_rows": missing_csv_rows,
    }


def write_missing_csv(path, rows):
    target = Path(path)
    if target.exists():
        raise FileExistsError(f"Refusing to overwrite existing file: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=MISSING_CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("angel-file", "angel-receipt", "nse-file", "nse-receipt"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument(
        "--missing-csv",
        type=Path,
        help="Optional new CSV path for each NSE active EQ symbol absent from the Angel NSE-EQ subset.",
    )
    args = parser.parse_args(argv)
    try:
        result = audit_coverage_gaps(
            angel_file=args.angel_file,
            angel_receipt=args.angel_receipt,
            nse_file=args.nse_file,
            nse_receipt=args.nse_receipt,
            now_dt=datetime.now(timezone.utc),
        )
        missing_rows = result.pop("_missing_csv_rows")
        if args.missing_csv:
            write_missing_csv(args.missing_csv, missing_rows)
            result["missing_symbols_csv"] = str(args.missing_csv)
            result["missing_symbols_csv_rows"] = len(missing_rows)
    except (OSError, TypeError, ValueError, RuntimeError, KeyError) as exc:
        print(f"COVERAGE_GAP_AUDIT_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

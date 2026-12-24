"""Diagnostic raw tick profiling; never authorizes a tick decoder."""
import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from strategy.uts.angel_master_receipt import verify_angel_master_receipt
from strategy.uts.angel_instrument_master_parser import _object

_CASH = re.compile(r"[A-Z0-9][A-Z0-9&-]*-EQ")


def profile_angel_cash_ticks(payload, receipt, *, approve_receipt):
    """Return exact raw-value counts after receipt verification, not rupee values."""
    verify_angel_master_receipt(payload, receipt, approve=approve_receipt)
    rows = json.loads(payload, object_pairs_hook=_object)
    if not isinstance(rows, list) or not rows:
        raise ValueError("Non-empty master list required")
    counts = Counter()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Malformed master record")
        symbol = row.get("symbol")
        if row.get("exch_seg") != "NSE" or not isinstance(symbol, str) or not _CASH.fullmatch(symbol):
            continue
        if row.get("instrumenttype") not in ("", "EQ") or row.get("expiry") != "":
            raise ValueError("Ambiguous cash classification")
        raw = row.get("tick_size")
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("Missing raw tick")
        try:
            value = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError("Invalid raw tick") from exc
        if not value.is_finite() or value <= 0:
            raise ValueError("Invalid raw tick")
        counts[raw] += 1
    if not counts:
        raise ValueError("No eligible cash records")
    return tuple(sorted(counts.items()))

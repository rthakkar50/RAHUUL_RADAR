"""Approved unit decoders for NSE cash-equity tick fields.

NSE's Master Data Specification states that CM price fields are denominated
in paise and must be divided by 100 to express rupees. These decoders are
intentionally limited to NSE cash equities; do not reuse for F&O/CD/COM.
Specification: https://nsearchives.nseindia.com/web/sites/default/files/inline-files/NSE_MasterData_Technical_Specifications.pdf
"""
from decimal import Decimal, InvalidOperation


def _decode_cash_tick_paise(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Raw paise tick value required")
    try:
        paise = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("Invalid raw paise tick value") from exc
    if not paise.is_finite() or paise <= 0:
        raise ValueError("Raw paise tick must be finite and positive")
    rupees = paise / Decimal("100")
    if not rupees.is_finite() or rupees <= 0:
        raise ValueError("Decoded rupee tick must be finite and positive")
    return rupees


def decode_angel_cash_tick_paise(raw):
    """Decode Angel NSE-cash tick_size, cross-checked to NSE's raw paise tick."""
    return _decode_cash_tick_paise(raw)


def decode_nse_cash_tick_paise(raw):
    """Decode NSE CM BidIntrvl/tick-size tag from paise to rupees."""
    return _decode_cash_tick_paise(raw)

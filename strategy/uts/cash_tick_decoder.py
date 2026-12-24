"""Raw numeric validation for instrument-master tick fields.

This module deliberately does NOT convert source tick fields to rupees.
The MII CSV's BidIntrvl and Angel's tick_size match numerically in the
uploaded samples, but the exact unit mapping for these particular feeds is
not sufficiently specified by the generic NSE security.txt specification.
Production conversion requires a separately approved, source-specific decoder.
"""
from decimal import Decimal, InvalidOperation


def parse_raw_tick_decimal(raw):
    """Parse a positive finite source tick number without assigning a unit."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Raw tick string required")
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("Invalid raw tick value") from exc
    if not value.is_finite() or value <= 0:
        raise ValueError("Raw tick must be finite and positive")
    return value

"""Source-specific NSE cash tick parsing and unit conversion.

NSE Master Data Specification v1.5 (01-Jul-2024) defines CM price fields
in paise and says to divide by 100 for INR. Its Capital Market security.txt
master includes the Tick Size field. NSE's MII standardisation moved the
instrument master into CSV with ISO headers; the security-master value
semantics are retained. For the MII ISO field BidIntrvl (tick size), this
decoder therefore converts paise to rupees.

Angel's NSE cash tick_size is cross-checked against the same NSE MII raw
BidIntrvl values in the uploaded source snapshots. This Angel conversion is
limited to NSE cash EQ rows; it must not be used for NFO/CDS/MCX.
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


def decode_nse_mii_bid_interval_paise(raw):
    """Convert NSE CM MII BidIntrvl (paise) to rupees as an exact Decimal."""
    paise = parse_raw_tick_decimal(raw)
    rupees = paise / Decimal("100")
    if not rupees.is_finite() or rupees <= 0:
        raise ValueError("Decoded NSE MII rupee tick must be finite and positive")
    return rupees


def decode_angel_nse_cash_tick_paise(raw):
    """Convert Angel NSE cash tick_size (cross-checked paise encoding) to INR."""
    paise = parse_raw_tick_decimal(raw)
    rupees = paise / Decimal("100")
    if not rupees.is_finite() or rupees <= 0:
        raise ValueError("Decoded Angel NSE cash rupee tick must be finite and positive")
    return rupees

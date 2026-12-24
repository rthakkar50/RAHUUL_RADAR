"""Source-specific NSE cash tick parsing and unit conversion.

NSE's CM full security-master specification (v1.5, 01-Jul-2024) says CM
price fields are denominated in paise and must be divided by 100 for INR;
the same master defines Tick Size / minimum spread as a security field.
NSE separately publishes the daily MII CM Security File as a standardized
ISO-tag CSV. In that file this parser treats BidIntrvl as the cash tick field.
The user's uploaded 2,851 overlapping Angel/NSE EQ rows have exact numeric
BidIntrvl == Angel tick_size values; those values /100 align with NSE's
current price-linked CM tick schedule.

Scope is strictly NSE cash EQ only. Do not reuse for F&O/CDS/MCX, BSE,
NSE real-time BOD market-feed packets, or EOD incremental feed packets.
NSE's CM market-feed specification explicitly states BOD CT tick size is
in paise while EOD master addition/modification/deletion tick size is INR.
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
    """Convert NSE CM daily MII Security File BidIntrvl from paise to INR."""
    paise = parse_raw_tick_decimal(raw)
    rupees = paise / Decimal("100")
    if not rupees.is_finite() or rupees <= 0:
        raise ValueError("Decoded NSE MII rupee tick must be finite and positive")
    return rupees


def decode_angel_nse_cash_tick_paise(raw):
    """Convert Angel NSE cash EQ tick_size (MII-cross-checked paise) to INR."""
    paise = parse_raw_tick_decimal(raw)
    rupees = paise / Decimal("100")
    if not rupees.is_finite() or rupees <= 0:
        raise ValueError("Decoded Angel NSE cash rupee tick must be finite and positive")
    return rupees

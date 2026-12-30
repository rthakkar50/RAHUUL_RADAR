"""Dormant Paytm Equity Quote/Full common-field decoder.

Offsets follow the pinned pyPMClient WebSocketClient implementation. Full
packets prepend 100 bytes of depth; this decoder intentionally omits depth.
It performs no cache writes, routing, or network operations.
"""
import math
import struct

EQUITY_PACKET_LAYOUTS = {62: (67, 1), 63: (175, 101)}


def decode_equity_quote_packet(packet):
    """Decode one complete Equity Quote/Full packet, or raise ValueError."""
    if not isinstance(packet, (bytes, bytearray, memoryview)) or not packet:
        raise ValueError("expected non-empty binary packet")
    mode = packet[0]
    if mode not in EQUITY_PACKET_LAYOUTS:
        raise ValueError("unsupported equity packet mode")
    size, start = EQUITY_PACKET_LAYOUTS[mode]
    if len(packet) != size:
        raise ValueError("incorrect packet length")
    price, timestamp, security_id, tradable, market_mode = struct.unpack_from(
        "<fIIBB", packet, start
    )
    if not math.isfinite(price) or price <= 0 or not security_id or tradable not in (0, 1):
        raise ValueError("invalid quote identity or price")
    last_quantity, average, volume, buy, sell = struct.unpack_from(
        "<IfIII", packet, start + 14
    )
    prices = struct.unpack_from("<8f", packet, start + 34)
    if not math.isfinite(average) or not all(math.isfinite(x) for x in prices):
        raise ValueError("non-finite quote field")
    names = ("open", "close", "high", "low", "change_percent", "change_absolute",
             "fifty_two_week_high", "fifty_two_week_low")
    return {
        "security_id": str(security_id), "last_price": round(price, 2),
        "raw_trade_time": timestamp, "tradable": tradable, "mode": market_mode,
        "last_traded_quantity": last_quantity, "average_traded_price": round(average, 2),
        "volume": volume, "total_buy_quantity": buy, "total_sell_quantity": sell,
        "packet_class": "QUOTE" if mode == 62 else "FULL",
        **{name: round(value, 2) for name, value in zip(names, prices)},
    }

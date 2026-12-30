"""Pure Paytm binary packet decoders for Equity and Index Quote/Full frames.

Offsets follow the pinned pyPMClient WebSocketClient implementation. Equity
Full packets prepend 100 bytes of depth; this helper intentionally decodes
the common quote fields only. It performs no cache writes, routing, or network
operations.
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

INDEX_PACKET_LAYOUTS = {65: (43, "QUOTE"), 66: (39, "FULL")}


def decode_index_quote_full_packet(packet):
    """Decode one complete Index Quote/Full frame, or raise ValueError."""
    if not isinstance(packet, (bytes, bytearray, memoryview)) or not packet:
        raise ValueError("expected non-empty binary packet")
    mode = packet[0]
    if mode not in INDEX_PACKET_LAYOUTS:
        raise ValueError("unsupported index packet mode")
    expected_size, packet_class = INDEX_PACKET_LAYOUTS[mode]
    if len(packet) != expected_size:
        raise ValueError("incorrect packet length")

    price, security_id = struct.unpack_from("<fI", packet, 1)
    tradable, market_mode = packet[9], packet[10]
    if not math.isfinite(price) or price <= 0 or not security_id or tradable not in (0, 1):
        raise ValueError("invalid index identity or price")

    if mode == 65:
        values = struct.unpack_from("<8f", packet, 11)
        names = (
            "open", "close", "high", "low", "change_percent", "change_absolute",
            "fifty_two_week_high", "fifty_two_week_low",
        )
    else:
        values = struct.unpack_from("<6f", packet, 11)
        names = ("open", "close", "high", "low", "change_percent", "change_absolute")

    if not all(math.isfinite(value) for value in values):
        raise ValueError("non-finite index quote field")

    result = {
        "security_id": str(security_id),
        "last_price": round(price, 2),
        "tradable": tradable,
        "mode": market_mode,
        "packet_class": packet_class,
        **{name: round(value, 2) for name, value in zip(names, values)},
    }
    if mode == 66:
        result["raw_update_time"] = struct.unpack_from("<I", packet, 35)[0]
    return result

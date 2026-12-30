import struct

import pytest

from market.paytm_quote_packets import EQUITY_PACKET_LAYOUTS, decode_equity_quote_packet


def packet(mode):
    size, start = EQUITY_PACKET_LAYOUTS[mode]
    data = bytearray(size)
    data[0] = mode
    struct.pack_into("<fIIBB", data, start, 123.5, 99, 13, 1, 2)
    struct.pack_into("<IfIII", data, start + 14, 7, 120., 4000000000, 8, 9)
    struct.pack_into("<8f", data, start + 34, *range(8))
    return data


@pytest.mark.parametrize("mode", [62, 63])
def test_quote_full_common_fields(mode):
    data = packet(mode)
    tick = decode_equity_quote_packet(data)
    assert (tick["volume"], tick["security_id"], tick["last_price"]) == (4000000000, "13", 123.5)
    assert tick["packet_class"] == ("QUOTE" if mode == 62 else "FULL")
    for bad in (data[:-1], data + b"\\0"):
        with pytest.raises(ValueError):
            decode_equity_quote_packet(bad)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 0.0])
def test_invalid_price(value):
    data = packet(62)
    struct.pack_into("<f", data, 1, value)
    with pytest.raises(ValueError):
        decode_equity_quote_packet(data)


def test_unsupported_packet():
    with pytest.raises(ValueError):
        decode_equity_quote_packet(bytes([61]) + bytes(66))

import struct

import pytest

from market.paytm_quote_packets import (
    EQUITY_PACKET_LAYOUTS,
    INDEX_PACKET_LAYOUTS,
    decode_equity_quote_packet,
    decode_index_quote_full_packet,
)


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


def index_packet(mode):
    size = INDEX_PACKET_LAYOUTS[mode][0]
    data = bytearray(size)
    data[0] = mode
    struct.pack_into("<fI", data, 1, 22500.5, 13)
    data[9] = 1
    data[10] = 2
    count = 8 if mode == 65 else 6
    struct.pack_into("<" + "f" * count, data, 11, *[float(i + 1) for i in range(count)])
    if mode == 66:
        struct.pack_into("<I", data, 35, 123456)
    return data


@pytest.mark.parametrize("mode", [65, 66])
def test_index_quote_full_common_fields(mode):
    packet_bytes = index_packet(mode)
    tick = decode_index_quote_full_packet(packet_bytes)
    assert tick["security_id"] == "13"
    assert tick["last_price"] == 22500.5
    assert tick["packet_class"] == ("QUOTE" if mode == 65 else "FULL")
    assert "volume" not in tick
    if mode == 65:
        assert tick["fifty_two_week_high"] == 7.0
        assert tick["fifty_two_week_low"] == 8.0
        assert "raw_update_time" not in tick
    else:
        assert tick["raw_update_time"] == 123456
    for malformed in (packet_bytes[:-1], packet_bytes + b"\\0"):
        with pytest.raises(ValueError):
            decode_index_quote_full_packet(malformed)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 0.0])
def test_invalid_index_price(value):
    packet_bytes = index_packet(65)
    struct.pack_into("<f", packet_bytes, 1, value)
    with pytest.raises(ValueError):
        decode_index_quote_full_packet(packet_bytes)


def test_index_decoder_rejects_equity_packet_modes():
    with pytest.raises(ValueError):
        decode_index_quote_full_packet(bytes([62]) + bytes(66))

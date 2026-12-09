"""
RAHUUL_RADAR — STEP 236-D: Automated Regression Coverage for Paytm Binary LTP Decoder & Official JSON Array Protocol
====================================================================================================================
Comprehensive regression test suite covering:
- Section A: Official outbound JSON-array protocol (ADD/REMOVE, LTP, INDEX/EQUITY, NSE, bare IDs, BSE gating).
- Section B: Binary Mode 61 Equity LTP decoding (fields, endianness, 1980 epoch, embedded mode, tradable int).
- Section C: Binary Mode 64 Index LTP decoding (index fields, last_update_time, 1980 epoch, embedded mode).
- Section D: Embedded mode and tradable validation (embedded mode selection, tradable 0/1, rejection of 2/255).
- Section E: Packet alignment & concatenated frames (multi-LTP streams, skipping Modes 62, 63, 65, 66).
- Section F: Malformed & invalid packet safety (empty, truncated, unknown modes, non-finite floats, zero/neg price).
- Section G: Unified message processing (tick cache hydration, non-fabrication of volume, callback dispatch & isolation).

Strictly mocked and isolated in-process. Zero external network calls. Zero real broker connections.
"""

import os
import sys
import math
import json
import struct
import unittest
from typing import List, Dict, Any, Optional
from unittest.mock import MagicMock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.paytm_websocket import PaytmLiveBroadcast


class BaseBinaryProtocolTestCase(unittest.TestCase):
    """Hermetic test fixture isolating PaytmLiveBroadcast without real network or broker sockets."""

    def setUp(self):
        self._orig_instance = getattr(PaytmLiveBroadcast, "_instance", None)
        PaytmLiveBroadcast._instance = None
        self.pb = PaytmLiveBroadcast(stale_timeout=5.0)

        self.sent_payloads: List[Any] = []
        self.fake_ws = MagicMock()
        self.fake_ws.send = lambda text: self.sent_payloads.append(json.loads(text))

        self.pb.ws = self.fake_ws
        self.pb._connected = True

    def tearDown(self):
        self.pb.disconnect()
        PaytmLiveBroadcast._instance = self._orig_instance


# ═════════════════════════════════════════════════════════════════════════════
# Section A: Official Outbound JSON-Array Protocol
# ═════════════════════════════════════════════════════════════════════════════

class TestOutboundJsonArrayProtocol(BaseBinaryProtocolTestCase):
    """Verifies that outgoing WebSocket subscription frames match the official pyPMClient schema."""

    def test_01_subscribe_produces_top_level_json_array(self):
        """A.1 subscribe() sends a top-level JSON array, not a dictionary."""
        self.pb.subscribe(["13", "2885"])
        self.assertEqual(len(self.sent_payloads), 1)
        payload = self.sent_payloads[0]
        self.assertIsInstance(payload, list, "Outbound payload must be a top-level JSON array")
        self.assertEqual(len(payload), 2)

    def test_02_subscribe_uses_action_type_add(self):
        """A.2 subscribe() produces preference objects with actionType: ADD."""
        self.pb.subscribe(["2885"])
        payload = self.sent_payloads[0]
        self.assertEqual(payload[0]["actionType"], "ADD")

    def test_03_unsubscribe_uses_action_type_remove(self):
        """A.3 unsubscribe() produces preference objects with actionType: REMOVE."""
        self.pb.subscribed_instruments.add("2885")
        self.pb.unsubscribe(["2885"])
        self.assertEqual(len(self.sent_payloads), 1)
        payload = self.sent_payloads[0]
        self.assertIsInstance(payload, list)
        self.assertEqual(payload[0]["actionType"], "REMOVE")

    def test_04_mode_type_is_ltp(self):
        """A.4 Outbound preference objects specify modeType: LTP."""
        self.pb.subscribe(["13", "2885"])
        for pref in self.sent_payloads[0]:
            self.assertEqual(pref["modeType"], "LTP")

    def test_05_scrip_type_index_for_known_indices(self):
        """A.5 Verified NSE Index IDs (13, 25, 27, 442) format with scripType: INDEX."""
        self.pb.subscribe(["13", "25", "27", "442"])
        payload = self.sent_payloads[0]
        for pref in payload:
            self.assertEqual(pref["scripType"], "INDEX")

    def test_06_scrip_type_equity_for_cash_equity(self):
        """A.6 Cash equity IDs and unmapped symbol fallbacks format with scripType: EQUITY."""
        self.pb.subscribe(["2885", "11536", "1333", "RELIANCE"])
        payload = self.sent_payloads[0]
        for pref in payload:
            self.assertEqual(pref["scripType"], "EQUITY")

    def test_07_exchange_type_is_nse(self):
        """A.7 Outbound preference objects specify exchangeType: NSE."""
        self.pb.subscribe(["13", "2885"])
        for pref in self.sent_payloads[0]:
            self.assertEqual(pref["exchangeType"], "NSE")

    def test_08_scrip_id_is_bare_security_id(self):
        """A.8 scripId contains the bare clean security ID string."""
        self.pb.subscribe(["  13  ", "2885"])
        payload = self.sent_payloads[0]
        self.assertEqual(payload[0]["scripId"], "13")
        self.assertEqual(payload[1]["scripId"], "2885")

    def test_09_no_obsolete_dictionary_envelope(self):
        """A.9 The payload does not contain the obsolete 'action' or 'preferences' dictionary keys."""
        self.pb.subscribe(["13"])
        payload = self.sent_payloads[0]
        self.assertNotIsInstance(payload, dict)
        self.assertIsInstance(payload, list)

    def test_10_subscribed_instruments_stores_bare_ids(self):
        """A.10 self.subscribed_instruments stores strictly bare security IDs."""
        self.pb.subscribe(["13", "2885"])
        self.assertIn("13", self.pb.subscribed_instruments)
        self.assertIn("2885", self.pb.subscribed_instruments)
        for sid in self.pb.subscribed_instruments:
            self.assertFalse(":" in sid, "subscribed_instruments must not contain formatted preference strings")

    def test_11_bse_prefixed_instruments_blocked(self):
        """A.11 BSE-prefixed identifiers remain safely blocked from Paytm NSE upstream."""
        self.pb.subscribe(["BSE:500325", "bse:532540"])
        self.assertEqual(len(self.sent_payloads), 0, "BSE identifiers must not generate outbound frames")
        self.assertNotIn("BSE:500325", self.pb.subscribed_instruments)
        self.assertIsNone(self.pb._format_preference("BSE:500325"))

    def test_12_reconnect_replay_uses_official_array(self):
        """A.12 Reconnect/on-open replays subscriptions using the official JSON array format."""
        self.pb.subscribed_instruments.update(["13", "2885"])
        self.pb._on_open(self.fake_ws)
        self.assertEqual(len(self.sent_payloads), 1)
        payload = self.sent_payloads[0]
        self.assertIsInstance(payload, list)
        self.assertEqual(len(payload), 2)
        self.assertTrue(all(p["actionType"] == "ADD" for p in payload))


# ═════════════════════════════════════════════════════════════════════════════
# Section B: Binary Mode 61 — Equity LTP
# ═════════════════════════════════════════════════════════════════════════════

class TestBinaryMode61EquityLTP(BaseBinaryProtocolTestCase):
    """Verifies decoding of official Paytm Money Mode 61 Equity LTP binary packets."""

    def test_13_mode_61_packet_classification_and_fields(self):
        """B.1 Mode 61 packet decodes all required fields in normalized contract."""
        raw = struct.pack("<BfIIBBff", 61, 2885.50, 1000, 2885, 1, 61, 15.25, 0.53)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertEqual(len(ticks), 1)
        t = ticks[0]
        self.assertEqual(t["security_id"], "2885")
        self.assertEqual(t["last_price"], 2885.50)
        self.assertEqual(t["last_trade_time"], 1000 + 315532800)
        self.assertEqual(t["tradable"], 1)
        self.assertEqual(t["mode"], 61)
        self.assertEqual(t["change_absolute"], 15.25)
        self.assertEqual(t["change_percent"], 0.53)

    def test_14_mode_61_security_id_string_format(self):
        """B.2 security_id is formatted as a string for cache and routing compatibility."""
        raw = struct.pack("<BfIIBBff", 61, 11536.0, 500, 11536, 1, 61, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertIsInstance(ticks[0]["security_id"], str)
        self.assertEqual(ticks[0]["security_id"], "11536")

    def test_15_mode_61_last_price_float(self):
        """B.3 last_price is rounded to 2 decimal places float."""
        raw = struct.pack("<BfIIBBff", 61, 1333.333, 100, 1333, 1, 61, 1.234, 0.567)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertIsInstance(ticks[0]["last_price"], float)
        self.assertEqual(ticks[0]["last_price"], 1333.33)

    def test_16_mode_61_timestamp_last_trade_time(self):
        """B.4 Mode 61 sets 'last_trade_time' and omits 'last_update_time'."""
        raw = struct.pack("<BfIIBBff", 61, 2885.0, 100, 2885, 1, 61, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertIn("last_trade_time", ticks[0])
        self.assertNotIn("last_update_time", ticks[0])

    def test_17_mode_61_paytm_epoch_conversion(self):
        """B.5 Paytm 1980 UTC offset (315532800s) is correctly applied."""
        raw_ts = 500000
        raw = struct.pack("<BfIIBBff", 61, 2885.0, raw_ts, 2885, 1, 61, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(raw)
        expected_epoch = raw_ts + 315532800
        self.assertEqual(ticks[0]["last_trade_time"], expected_epoch)

    def test_18_mode_61_embedded_mode_and_tradable_int(self):
        """B.6 mode and tradable are preserved as integers matching SDK parser."""
        raw = struct.pack("<BfIIBBff", 61, 2885.0, 100, 2885, 1, 61, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertIs(type(ticks[0]["tradable"]), int)
        self.assertEqual(ticks[0]["tradable"], 1)
        self.assertIs(type(ticks[0]["mode"]), int)
        self.assertEqual(ticks[0]["mode"], 61)

    def test_19_mode_61_change_fields(self):
        """B.7 Negative price changes are preserved accurately."""
        raw = struct.pack("<BfIIBBff", 61, 2800.0, 100, 2885, 1, 61, -85.50, -2.96)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertEqual(ticks[0]["change_absolute"], -85.50)
        self.assertEqual(ticks[0]["change_percent"], -2.96)


# ═════════════════════════════════════════════════════════════════════════════
# Section C: Binary Mode 64 — Index LTP
# ═════════════════════════════════════════════════════════════════════════════

class TestBinaryMode64IndexLTP(BaseBinaryProtocolTestCase):
    """Verifies decoding of official Paytm Money Mode 64 Index LTP binary packets."""

    def test_20_mode_64_index_packet_classification(self):
        """C.1 Mode 64 packet decodes all index fields correctly."""
        raw = struct.pack("<BfIIBBff", 64, 24150.25, 2000, 13, 0, 64, 150.75, 0.63)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertEqual(len(ticks), 1)
        t = ticks[0]
        self.assertEqual(t["security_id"], "13")
        self.assertEqual(t["last_price"], 24150.25)
        self.assertEqual(t["mode"], 64)
        self.assertEqual(t["tradable"], 0)

    def test_21_mode_64_security_id_and_price(self):
        """C.2 BankNifty ID 25 index values decoded accurately."""
        raw = struct.pack("<BfIIBBff", 64, 51200.50, 3000, 25, 0, 64, -210.0, -0.41)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertEqual(ticks[0]["security_id"], "25")
        self.assertEqual(ticks[0]["last_price"], 51200.50)

    def test_22_mode_64_timestamp_last_update_time(self):
        """C.3 Mode 64 sets 'last_update_time' and omits 'last_trade_time'."""
        raw = struct.pack("<BfIIBBff", 64, 24150.0, 100, 13, 0, 64, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertIn("last_update_time", ticks[0])
        self.assertNotIn("last_trade_time", ticks[0])

    def test_23_mode_64_paytm_epoch_conversion(self):
        """C.4 Index timestamps apply the 1980 UTC epoch conversion (+315532800s)."""
        raw_ts = 123456
        raw = struct.pack("<BfIIBBff", 64, 24150.0, raw_ts, 13, 0, 64, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertEqual(ticks[0]["last_update_time"], raw_ts + 315532800)

    def test_24_mode_64_embedded_mode_and_tradable_int(self):
        """C.5 Index tradable=0 is preserved as integer 0."""
        raw = struct.pack("<BfIIBBff", 64, 24150.0, 100, 13, 0, 64, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertIs(type(ticks[0]["tradable"]), int)
        self.assertEqual(ticks[0]["tradable"], 0)
        self.assertIs(type(ticks[0]["mode"]), int)
        self.assertEqual(ticks[0]["mode"], 64)

    def test_25_mode_64_negative_change_fields(self):
        """C.6 Index negative change percentage and absolute values are decoded correctly."""
        raw = struct.pack("<BfIIBBff", 64, 24000.0, 100, 13, 0, 64, -350.25, -1.44)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertEqual(ticks[0]["change_absolute"], -350.25)
        self.assertEqual(ticks[0]["change_percent"], -1.44)


# ═════════════════════════════════════════════════════════════════════════════
# Section D: Embedded Mode and Tradable Validation
# ═════════════════════════════════════════════════════════════════════════════

class TestEmbeddedModeAndTradableValidation(BaseBinaryProtocolTestCase):
    """Verifies field-selection logic: embedded mode byte selection and tradable integer range."""

    def test_26_outer_61_embedded_99_mode_reflects_embedded(self):
        """D.1 Deliberate fixture: outer packet type is 61 but embedded mode is 99 -> mode is 99."""
        raw = struct.pack("<BfIIBBff", 61, 2885.0, 100, 2885, 1, 99, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertEqual(len(ticks), 1)
        self.assertEqual(ticks[0]["mode"], 99, "Normalized mode must come from payload byte, not outer mode")
        self.assertIn("last_trade_time", ticks[0], "Outer mode 61 determines timestamp field name")

    def test_27_outer_64_embedded_77_mode_reflects_embedded(self):
        """D.2 Deliberate fixture: outer packet type is 64 but embedded mode is 77 -> mode is 77."""
        raw = struct.pack("<BfIIBBff", 64, 24150.0, 100, 13, 0, 77, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(raw)
        self.assertEqual(len(ticks), 1)
        self.assertEqual(ticks[0]["mode"], 77, "Normalized mode must come from payload byte, not outer mode")
        self.assertIn("last_update_time", ticks[0], "Outer mode 64 determines timestamp field name")

    def test_28_tradable_zero_and_one_accepted_as_integers(self):
        """D.3 tradable bytes 0 and 1 are valid integers."""
        raw_0 = struct.pack("<BfIIBBff", 61, 2885.0, 100, 2885, 0, 61, 0.0, 0.0)
        raw_1 = struct.pack("<BfIIBBff", 61, 2885.0, 100, 2885, 1, 61, 0.0, 0.0)
        t0 = self.pb.parse_binary_packets(raw_0)
        t1 = self.pb.parse_binary_packets(raw_1)
        self.assertEqual(t0[0]["tradable"], 0)
        self.assertIs(type(t0[0]["tradable"]), int)
        self.assertEqual(t1[0]["tradable"], 1)
        self.assertIs(type(t1[0]["tradable"]), int)

    def test_29_tradable_two_rejected(self):
        """D.4 Corrupt tradable byte value 2 is rejected."""
        raw_2 = struct.pack("<BfIIBBff", 61, 2885.0, 100, 2885, 2, 61, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(raw_2)
        self.assertEqual(ticks, [], "Packets with invalid tradable=2 must be rejected")

    def test_30_tradable_255_rejected(self):
        """D.5 Corrupt tradable byte value 255 is rejected."""
        raw_255 = struct.pack("<BfIIBBff", 61, 2885.0, 100, 2885, 255, 61, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(raw_255)
        self.assertEqual(ticks, [], "Packets with invalid tradable=255 must be rejected")


# ═════════════════════════════════════════════════════════════════════════════
# Section E: Packet Alignment and Concatenated Frames
# ═════════════════════════════════════════════════════════════════════════════

class TestPacketAlignmentAndConcatenation(BaseBinaryProtocolTestCase):
    """Verifies stream parsing when multiple packets are bundled into a single frame."""

    def test_31_multiple_ltp_frames_decoded_in_order(self):
        """E.1 Concatenated Mode 61 and Mode 64 frames are decoded sequentially."""
        p1 = struct.pack("<BfIIBBff", 61, 2885.50, 100, 2885, 1, 61, 10.0, 0.35)
        p2 = struct.pack("<BfIIBBff", 64, 24150.0, 200, 13, 0, 64, 150.0, 0.62)
        ticks = self.pb.parse_binary_packets(p1 + p2)
        self.assertEqual(len(ticks), 2)
        self.assertEqual(ticks[0]["security_id"], "2885")
        self.assertEqual(ticks[1]["security_id"], "13")

    def test_32_skip_mode_62_equity_quote_67_bytes(self):
        """E.2 Mode 62 Equity QUOTE (67 bytes) is skipped without corrupting subsequent packets."""
        p1 = struct.pack("<BfIIBBff", 61, 2885.0, 100, 2885, 1, 61, 0.0, 0.0)
        quote_62 = struct.pack("<B", 62) + (b"\x00" * 66)
        p2 = struct.pack("<BfIIBBff", 61, 11536.0, 200, 11536, 1, 61, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(p1 + quote_62 + p2)
        self.assertEqual(len(ticks), 2)
        self.assertEqual(ticks[0]["security_id"], "2885")
        self.assertEqual(ticks[1]["security_id"], "11536")

    def test_33_skip_mode_63_equity_full_175_bytes(self):
        """E.3 Mode 63 Equity FULL (175 bytes) is skipped safely."""
        p1 = struct.pack("<BfIIBBff", 64, 24150.0, 100, 13, 0, 64, 0.0, 0.0)
        full_63 = struct.pack("<B", 63) + (b"\x00" * 174)
        p2 = struct.pack("<BfIIBBff", 64, 51200.0, 200, 25, 0, 64, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(p1 + full_63 + p2)
        self.assertEqual(len(ticks), 2)
        self.assertEqual(ticks[0]["security_id"], "13")
        self.assertEqual(ticks[1]["security_id"], "25")

    def test_34_skip_mode_65_index_quote_43_bytes(self):
        """E.4 Mode 65 Index QUOTE (43 bytes) is skipped safely."""
        p1 = struct.pack("<BfIIBBff", 61, 2885.0, 100, 2885, 1, 61, 0.0, 0.0)
        idx_quote_65 = struct.pack("<B", 65) + (b"\x00" * 42)
        p2 = struct.pack("<BfIIBBff", 64, 24150.0, 200, 13, 0, 64, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(p1 + idx_quote_65 + p2)
        self.assertEqual(len(ticks), 2)
        self.assertEqual(ticks[0]["security_id"], "2885")
        self.assertEqual(ticks[1]["security_id"], "13")

    def test_35_skip_mode_66_index_full_39_bytes(self):
        """E.5 Mode 66 Index FULL (39 bytes) is skipped safely."""
        p1 = struct.pack("<BfIIBBff", 64, 24150.0, 100, 13, 0, 64, 0.0, 0.0)
        idx_full_66 = struct.pack("<B", 66) + (b"\x00" * 38)
        p2 = struct.pack("<BfIIBBff", 61, 2885.0, 200, 2885, 1, 61, 0.0, 0.0)
        ticks = self.pb.parse_binary_packets(p1 + idx_full_66 + p2)
        self.assertEqual(len(ticks), 2)
        self.assertEqual(ticks[0]["security_id"], "13")
        self.assertEqual(ticks[1]["security_id"], "2885")

    def test_36_mixed_concatenation_all_modes(self):
        """E.6 A buffer containing 61, 62, 64, 63, 65, 66, and 61 decodes all 3 LTP frames in order."""
        p61_a = struct.pack("<BfIIBBff", 61, 2885.0, 100, 2885, 1, 61, 0.0, 0.0)
        q62 = struct.pack("<B", 62) + (b"\x00" * 66)
        p64 = struct.pack("<BfIIBBff", 64, 24150.0, 200, 13, 0, 64, 0.0, 0.0)
        f63 = struct.pack("<B", 63) + (b"\x00" * 174)
        q65 = struct.pack("<B", 65) + (b"\x00" * 42)
        f66 = struct.pack("<B", 66) + (b"\x00" * 38)
        p61_b = struct.pack("<BfIIBBff", 61, 11536.0, 300, 11536, 1, 61, 0.0, 0.0)

        stream = p61_a + q62 + p64 + f63 + q65 + f66 + p61_b
        ticks = self.pb.parse_binary_packets(stream)
        self.assertEqual(len(ticks), 3)
        self.assertEqual([t["security_id"] for t in ticks], ["2885", "13", "11536"])


# ═════════════════════════════════════════════════════════════════════════════
# Section F: Malformed and Invalid Packet Safety
# ═════════════════════════════════════════════════════════════════════════════

class TestMalformedAndInvalidPacketSafety(BaseBinaryProtocolTestCase):
    """Verifies that corrupt or truncated input never crashes the decoder or enters infinite loops."""

    def test_37_empty_and_none_input(self):
        """F.1 None, empty bytes, and empty bytearray return empty list safely."""
        self.assertEqual(self.pb.parse_binary_packets(None), [])
        self.assertEqual(self.pb.parse_binary_packets(b""), [])
        self.assertEqual(self.pb.parse_binary_packets(bytearray()), [])

    def test_38_truncated_mode_61_frame(self):
        """F.2 Truncated Mode 61 packets (< 23 bytes) return empty list."""
        self.assertEqual(self.pb.parse_binary_packets(b"\x3d\x00\x00"), [])
        self.assertEqual(self.pb.parse_binary_packets(b"\x3d" * 22), [])

    def test_39_truncated_mode_64_frame(self):
        """F.3 Truncated Mode 64 packets (< 23 bytes) return empty list."""
        self.assertEqual(self.pb.parse_binary_packets(b"\x40\x00\x00"), [])
        self.assertEqual(self.pb.parse_binary_packets(b"\x40" * 22), [])

    def test_40_truncated_quote_frame(self):
        """F.4 Truncated Quote frame stops gracefully without error."""
        truncated_62 = struct.pack("<B", 62) + (b"\x00" * 20)  # needs 67
        self.assertEqual(self.pb.parse_binary_packets(truncated_62), [])

    def test_41_unknown_packet_mode(self):
        """F.5 Unknown mode bytes stop parsing safely without looping."""
        unknown = b"\xff\xaa\xbb\xcc" * 10
        self.assertEqual(self.pb.parse_binary_packets(unknown), [])

    def test_42_invalid_zero_security_id(self):
        """F.6 Packets with security_id == 0 are omitted."""
        raw = struct.pack("<BfIIBBff", 61, 2885.0, 100, 0, 1, 61, 0.0, 0.0)
        self.assertEqual(self.pb.parse_binary_packets(raw), [])

    def test_43_zero_or_negative_ltp(self):
        """F.7 Zero or negative LTP prices are omitted."""
        zero_ltp = struct.pack("<BfIIBBff", 61, 0.0, 100, 2885, 1, 61, 0.0, 0.0)
        neg_ltp = struct.pack("<BfIIBBff", 61, -50.0, 100, 2885, 1, 61, 0.0, 0.0)
        self.assertEqual(self.pb.parse_binary_packets(zero_ltp), [])
        self.assertEqual(self.pb.parse_binary_packets(neg_ltp), [])

    def test_44_nan_and_infinite_ltp(self):
        """F.8 NaN, +inf, and -inf prices are omitted safely."""
        nan_ltp = struct.pack("<BfIIBBff", 61, float("nan"), 100, 2885, 1, 61, 0.0, 0.0)
        inf_ltp = struct.pack("<BfIIBBff", 61, float("inf"), 100, 2885, 1, 61, 0.0, 0.0)
        ninf_ltp = struct.pack("<BfIIBBff", 61, float("-inf"), 100, 2885, 1, 61, 0.0, 0.0)
        self.assertEqual(self.pb.parse_binary_packets(nan_ltp), [])
        self.assertEqual(self.pb.parse_binary_packets(inf_ltp), [])
        self.assertEqual(self.pb.parse_binary_packets(ninf_ltp), [])

    def test_45_non_finite_change_values(self):
        """F.9 Non-finite change fields fall back to 0.0 instead of corrupting output."""
        nan_chg = struct.pack("<BfIIBBff", 61, 2885.0, 100, 2885, 1, 61, float("nan"), float("inf"))
        ticks = self.pb.parse_binary_packets(nan_chg)
        self.assertEqual(len(ticks), 1)
        self.assertEqual(ticks[0]["change_absolute"], 0.0)
        self.assertEqual(ticks[0]["change_percent"], 0.0)

    def test_46_truncated_later_packet_in_stream(self):
        """F.10 When a later packet in a multi-packet stream is truncated, prior valid packets are preserved."""
        p_valid = struct.pack("<BfIIBBff", 61, 2885.0, 100, 2885, 1, 61, 0.0, 0.0)
        p_trunc = struct.pack("<B", 64) + b"\x00" * 5
        ticks = self.pb.parse_binary_packets(p_valid + p_trunc)
        self.assertEqual(len(ticks), 1)
        self.assertEqual(ticks[0]["security_id"], "2885")


# ═════════════════════════════════════════════════════════════════════════════
# Section G: Unified Message Processing
# ═════════════════════════════════════════════════════════════════════════════

class TestUnifiedMessageProcessing(BaseBinaryProtocolTestCase):
    """Verifies end-to-end integration through _on_message into tick caches and registered callbacks."""

    def test_47_binary_ltp_updates_tick_cache(self):
        """G.1 Binary LTP message updates tick_cache accurately."""
        raw = struct.pack("<BfIIBBff", 61, 2885.50, 1000, 2885, 1, 61, 10.0, 0.5)
        self.pb._on_message(None, raw)
        self.assertEqual(self.pb.get_cached_ltp("2885"), 2885.50)

    def test_48_binary_ltp_dispatches_to_callbacks(self):
        """G.2 Binary LTP message wraps into {'data': [...]} and invokes registered callbacks."""
        received = []
        self.pb.add_callback(lambda d: received.append(d))

        raw = struct.pack("<BfIIBBff", 61, 2885.50, 1000, 2885, 1, 61, 10.0, 0.5)
        self.pb._on_message(None, raw)

        self.assertEqual(len(received), 1)
        data = received[0]
        self.assertIn("data", data)
        self.assertEqual(len(data["data"]), 1)
        item = data["data"][0]
        self.assertEqual(item["security_id"], "2885")
        self.assertEqual(item["last_price"], 2885.50)
        self.assertEqual(item["tradable"], 1)

    def test_49_multiple_callbacks_receive_binary_tick(self):
        """G.3 Multiple registered callbacks all receive the decoded binary tick event."""
        c1_calls = []
        c2_calls = []
        self.pb.add_callback(lambda d: c1_calls.append(d))
        self.pb.add_callback(lambda d: c2_calls.append(d))

        raw = struct.pack("<BfIIBBff", 64, 24150.0, 2000, 13, 0, 64, 100.0, 0.4)
        self.pb._on_message(None, raw)

        self.assertEqual(len(c1_calls), 1)
        self.assertEqual(len(c2_calls), 1)
        self.assertEqual(c1_calls[0]["data"][0]["security_id"], "13")
        self.assertEqual(c2_calls[0]["data"][0]["security_id"], "13")

    def test_50_text_json_compatibility_preserved(self):
        """G.4 Existing text JSON messages continue to update cache and dispatch callbacks."""
        received = []
        self.pb.add_callback(lambda d: received.append(d))

        json_msg = json.dumps({"data": [{"security_id": "1333", "last_price": 2450.50, "volume": 1200}]})
        self.pb._on_message(None, json_msg)

        self.assertEqual(self.pb.get_cached_ltp("1333"), 2450.50)
        self.assertEqual(self.pb.get_cached_vol("1333"), 1200)
        self.assertEqual(len(received), 1)

    def test_51_utf8_json_bytes_compatibility_preserved(self):
        """G.5 UTF-8 encoded JSON bytes continue through the JSON decoding path."""
        received = []
        self.pb.add_callback(lambda d: received.append(d))

        byte_msg = json.dumps({"data": [{"security_id": "1594", "last_price": 1600.0, "volume": 800}]}).encode("utf-8")
        self.pb._on_message(None, byte_msg)

        self.assertEqual(self.pb.get_cached_ltp("1594"), 1600.0)
        self.assertEqual(self.pb.get_cached_vol("1594"), 800)
        self.assertEqual(len(received), 1)

    def test_52_ltp_does_not_fabricate_or_overwrite_volume(self):
        """G.6 Incoming binary LTP packets without volume do not overwrite or fabricate zero volume."""
        # Pre-seed volume cache from a prior QUOTE or REST call
        self.pb.vol_cache["2885"] = 950000

        # Receive binary LTP (which carries no volume)
        raw = struct.pack("<BfIIBBff", 61, 2885.50, 1000, 2885, 1, 61, 10.0, 0.5)
        self.pb._on_message(None, raw)

        # Volume cache must remain completely untouched
        self.assertEqual(self.pb.get_cached_vol("2885"), 950000)

    def test_53_callback_exception_isolation(self):
        """G.7 An unhandled exception in one callback does not block subsequent callbacks."""
        received = []

        def failing_cb(d):
            raise RuntimeError("Consumer crash simulation")

        def healthy_cb(d):
            received.append(d)

        self.pb.add_callback(failing_cb)
        self.pb.add_callback(healthy_cb)

        raw = struct.pack("<BfIIBBff", 61, 2885.0, 1000, 2885, 1, 61, 0.0, 0.0)
        self.pb._on_message(None, raw)

        self.assertEqual(len(received), 1, "Healthy callback must be invoked despite sibling failure")

    def test_54_malformed_binary_does_not_crash_on_message(self):
        """G.8 Corrupt bytes passed to _on_message do not crash the handler or dispatch callbacks."""
        received = []
        self.pb.add_callback(lambda d: received.append(d))

        # Undecodable bytes
        self.pb._on_message(None, b"\xff\xfe\xfd\x00\x01\x02")
        self.assertEqual(len(received), 0)


if __name__ == "__main__":
    unittest.main()

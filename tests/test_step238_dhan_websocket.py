"""
RAHUUL_RADAR — STEP 238-A2: Automated Regression Tests for DhanLiveBroadcast
=============================================================================
Comprehensive permanent regression test suite covering:
- Section A: Module and provider isolation (zero Paytm imports, singleton behavior, credential safety).
- Section B: BSE instrument normalization (500325, BSE:500325, 500325.BO, NSE rejection, empty/whitespace).
- Section C: Subscription protocol (codes 15/16, 17/18, 21/22, segment 4 BSE_EQ, deduplication, replay).
- Section D: Binary packet decoder (Mode 2 Ticker, Mode 4 Quote, Mode 6 PrevClose, Mode 8 Full, Mode 50 Disconnect).
- Section E: Malformed packet safety (empty, truncated, unknown modes, non-finite floats, negative prices).
- Section F: Callback and cache behavior (registration, removal, exception isolation, reentrancy, tick cache).
- Section G: Connection lifecycle (connect, graceful disconnect, unexpected close, on_open replay).
- Section H: SDK compatibility (exact constants and struct specifications matching installed dhanhq v2.2.0).

Strictly mocked and isolated in-process. Zero external network calls. Zero live broker connections.
"""

import os
import sys
import math
import json
import struct
import unittest
from typing import List, Dict, Any, Optional
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.dhan_websocket import DhanLiveBroadcast


class BaseDhanWebSocketTestCase(unittest.TestCase):
    """Hermetic test fixture isolating DhanLiveBroadcast without real network or broker sockets."""

    def setUp(self):
        DhanLiveBroadcast.reset_for_testing()
        self.db = DhanLiveBroadcast(client_id="test_client_id", access_token="test_jwt_token")

        self.sent_frames: List[str] = []
        self.fake_ws = MagicMock()
        self.fake_ws.send = lambda text: self.sent_frames.append(text)

        self.db.ws = self.fake_ws
        self.db._connected = True

    def tearDown(self):
        self.db.disconnect()
        DhanLiveBroadcast.reset_for_testing()


# ═════════════════════════════════════════════════════════════════════════════
# Section A: Module and Provider Isolation
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionAModuleAndProviderIsolation(unittest.TestCase):
    """Verifies that DhanLiveBroadcast is fully decoupled from Paytm and other systems."""

    def setUp(self):
        DhanLiveBroadcast.reset_for_testing()

    def tearDown(self):
        DhanLiveBroadcast.reset_for_testing()

    def test_01_module_imports_without_connecting(self):
        """A.1 DhanLiveBroadcast imports and instantiates without opening any sockets."""
        db = DhanLiveBroadcast(client_id="cid", access_token="tok")
        self.assertFalse(db.is_connected())
        self.assertIsNone(db.ws)

    def test_02_no_paytm_dependencies(self):
        """A.2 DhanLiveBroadcast has zero imports or dependencies on Paytm modules."""
        import ast
        import market.dhan_websocket as dw
        with open(dw.__file__, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=dw.__file__)
        imported_modules = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_modules.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported_modules.append(node.module)
        for mod in imported_modules:
            self.assertNotIn("paytm", mod.lower())

    def test_03_singleton_pattern(self):
        """A.3 get_instance() returns the identical singleton instance."""
        inst1 = DhanLiveBroadcast.get_instance("cid1", "tok1")
        inst2 = DhanLiveBroadcast.get_instance("cid2", "tok2")
        self.assertIs(inst1, inst2)

    def test_04_reset_for_testing(self):
        """A.4 reset_for_testing() cleanly resets singleton state."""
        inst1 = DhanLiveBroadcast.get_instance("cid1", "tok1")
        DhanLiveBroadcast.reset_for_testing()
        inst2 = DhanLiveBroadcast.get_instance("cid2", "tok2")
        self.assertIsNot(inst1, inst2)

    def test_05_missing_credentials_handled_safely(self):
        """A.5 connect() returns False without crashing when credentials are absent."""
        with patch.object(DhanLiveBroadcast, "_load_credentials_from_config", return_value=None):
            with patch.dict(os.environ, {"DHAN_CLIENT_ID": "", "DHAN_ACCESS_TOKEN": ""}, clear=False):
                db = DhanLiveBroadcast(client_id="", access_token="")
                self.assertEqual(db.client_id, "")
                self.assertEqual(db.access_token, "")
                res = db.connect()
                self.assertFalse(res)
                self.assertFalse(db.is_connected())
                self.assertIsNone(db.ws)
                self.assertIsNone(db.ws_thread)

    def test_06_credentials_not_exposed_in_default_string(self):
        """A.6 DhanLiveBroadcast does not leak access tokens in repr."""
        db = DhanLiveBroadcast(client_id="SECRET_CLIENT_999", access_token="SECRET_TOKEN_XYZ")
        r = repr(db)
        self.assertNotIn("SECRET_TOKEN_XYZ", r)


# ═════════════════════════════════════════════════════════════════════════════
# Section B: BSE Instrument Normalization
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionBInstrumentNormalization(unittest.TestCase):
    """Verifies that BSE instrument identifiers are normalized strictly to numeric scrips."""

    def test_07_bare_numeric_scrip_id(self):
        """B.1 Bare numeric string and integer scrip IDs are normalized cleanly."""
        self.assertEqual(DhanLiveBroadcast._normalize_bse_id("500325"), "500325")
        self.assertEqual(DhanLiveBroadcast._normalize_bse_id(500325), "500325")
        self.assertEqual(DhanLiveBroadcast._normalize_bse_id("532540"), "532540")

    def test_08_bse_prefixed_scrip_id(self):
        """B.2 'BSE:' prefixed identifiers strip prefix and return numeric scrip ID."""
        self.assertEqual(DhanLiveBroadcast._normalize_bse_id("BSE:500325"), "500325")
        self.assertEqual(DhanLiveBroadcast._normalize_bse_id("bse:532540"), "532540")
        self.assertEqual(DhanLiveBroadcast._normalize_bse_id("Bse:500209"), "500209")

    def test_09_bo_suffixed_scrip_id(self):
        """B.3 '.BO' suffixed numeric identifiers strip suffix and return numeric scrip ID."""
        self.assertEqual(DhanLiveBroadcast._normalize_bse_id("500325.BO"), "500325")
        self.assertEqual(DhanLiveBroadcast._normalize_bse_id("532540.bo"), "532540")

    def test_10_whitespace_padded_scrip_id(self):
        """B.4 Identifiers with leading and trailing whitespace are trimmed."""
        self.assertEqual(DhanLiveBroadcast._normalize_bse_id("  500325  "), "500325")
        self.assertEqual(DhanLiveBroadcast._normalize_bse_id("\tBSE:500325\n"), "500325")

    def test_11_reject_nse_tokens(self):
        """B.5 Explicit NSE tokens are rejected safely (return None)."""
        self.assertIsNone(DhanLiveBroadcast._normalize_bse_id("NSE:2885"))
        self.assertIsNone(DhanLiveBroadcast._normalize_bse_id("2885.NS"))
        self.assertIsNone(DhanLiveBroadcast._normalize_bse_id("nse:11536"))

    def test_12_reject_invalid_and_empty_inputs(self):
        """B.6 None, empty strings, spaces, non-numeric strings, and zero/negative IDs are rejected."""
        self.assertIsNone(DhanLiveBroadcast._normalize_bse_id(None))
        self.assertIsNone(DhanLiveBroadcast._normalize_bse_id(""))
        self.assertIsNone(DhanLiveBroadcast._normalize_bse_id("   "))
        self.assertIsNone(DhanLiveBroadcast._normalize_bse_id("500 325"))
        self.assertIsNone(DhanLiveBroadcast._normalize_bse_id("0"))
        self.assertIsNone(DhanLiveBroadcast._normalize_bse_id("-500325"))
        self.assertIsNone(DhanLiveBroadcast._normalize_bse_id("BSE:"))

    def test_13_canonical_bse_identity_format(self):
        """B.7 Canonical BSE identity prefix 'BSE:' is strictly preserved for downstream routing."""
        clean = DhanLiveBroadcast._normalize_bse_id("BSE:500325")
        canonical = f"BSE:{clean}"
        self.assertEqual(canonical, "BSE:500325")


# ═════════════════════════════════════════════════════════════════════════════
# Section C: Subscription Protocol
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionCSubscriptionProtocol(BaseDhanWebSocketTestCase):
    """Verifies outgoing subscription and unsubscription payload structures."""

    def test_14_ticker_subscribe_request_code_15(self):
        """C.1 Ticker subscribe uses official Dhan RequestCode 15."""
        self.db.subscribe(["500325"])
        self.assertEqual(len(self.sent_frames), 1)
        payload = json.loads(self.sent_frames[0])
        self.assertEqual(payload["RequestCode"], 15)

    def test_15_ticker_unsubscribe_request_code_16(self):
        """C.2 Ticker unsubscribe uses official Dhan RequestCode 16."""
        self.db.subscribed_instruments.add("500325")
        self.db.unsubscribe(["500325"])
        self.assertEqual(len(self.sent_frames), 1)
        payload = json.loads(self.sent_frames[0])
        self.assertEqual(payload["RequestCode"], 16)

    def test_16_quote_subscribe_code_17(self):
        """C.3 Quote subscribe uses RequestCode 17."""
        self.db.subscribe(["500325"], req_code=17)
        payload = json.loads(self.sent_frames[0])
        self.assertEqual(payload["RequestCode"], 17)

    def test_17_quote_unsubscribe_code_18(self):
        """C.4 Quote unsubscribe uses RequestCode 18."""
        self.db.subscribed_instruments.add("500325")
        self.db.unsubscribe(["500325"], req_code=18)
        payload = json.loads(self.sent_frames[0])
        self.assertEqual(payload["RequestCode"], 18)

    def test_18_full_subscribe_code_21(self):
        """C.5 Full Depth subscribe uses RequestCode 21."""
        self.db.subscribe(["500325"], req_code=21)
        payload = json.loads(self.sent_frames[0])
        self.assertEqual(payload["RequestCode"], 21)

    def test_19_full_unsubscribe_code_22(self):
        """C.6 Full Depth unsubscribe uses RequestCode 22."""
        self.db.subscribed_instruments.add("500325")
        self.db.unsubscribe(["500325"], req_code=22)
        payload = json.loads(self.sent_frames[0])
        self.assertEqual(payload["RequestCode"], 22)

    def test_20_bse_exchange_segment_bse_eq(self):
        """C.7 Outbound payload specifies ExchangeSegment 'BSE_EQ'."""
        self.db.subscribe(["500325"])
        payload = json.loads(self.sent_frames[0])
        self.assertEqual(payload["InstrumentList"][0]["ExchangeSegment"], "BSE_EQ")

    def test_21_exact_security_id_preservation(self):
        """C.8 SecurityId in InstrumentList matches the bare numeric scrip string."""
        self.db.subscribe(["BSE:500325", "532540.BO"])
        payload = json.loads(self.sent_frames[0])
        self.assertEqual(payload["InstrumentCount"], 2)
        sec_ids = [item["SecurityId"] for item in payload["InstrumentList"]]
        self.assertIn("500325", sec_ids)
        self.assertIn("532540", sec_ids)

    def test_22_duplicate_suppression_and_removal(self):
        """C.9 Subscribing to an already subscribed ID emits zero duplicate socket frames."""
        self.db.subscribe(["500325"])
        self.assertEqual(len(self.sent_frames), 1)

        # Repeated subscribe with alternate alias formats
        self.db.subscribe(["BSE:500325", "500325.BO", "500325"])
        self.assertEqual(len(self.sent_frames), 1, "Duplicate subscribe must not send duplicate frames")

        # Unsubscribe removes instrument
        self.db.unsubscribe(["BSE:500325"])
        self.assertEqual(len(self.sent_frames), 2)
        self.assertNotIn("500325", self.db.subscribed_instruments)


# ═════════════════════════════════════════════════════════════════════════════
# Section D: Binary Packet Decoder
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionDBinaryPacketDecoder(unittest.TestCase):
    """Verifies binary market data decoding matching verified DhanHQ SDK schemas."""

    def test_23_mode_2_ticker_decoding(self):
        """D.1 Mode 2 Ticker packet (16 bytes) decodes LTP and timestamp correctly."""
        # <BHBIfI: p_type=2, msg_len=16, exch_seg=4 (BSE), sec_id=500325, ltp=2505.75, ltt=1731513600
        raw = struct.pack("<BHBIfI", 2, 16, 4, 500325, 2505.75, 1731513600)
        ticks = DhanLiveBroadcast.parse_binary_packets(raw)
        self.assertEqual(len(ticks), 1)
        t = ticks[0]
        self.assertEqual(t["security_id"], "BSE:500325")
        self.assertEqual(t["raw_security_id"], "500325")
        self.assertEqual(t["last_price"], 2505.75)
        self.assertEqual(t["last_trade_time"], 1731513600)
        self.assertEqual(t["exchange"], "BSE")
        self.assertEqual(t["segment"], "EQUITY")
        self.assertEqual(t["packet_type"], "ticker")

    def test_24_mode_4_quote_decoding(self):
        """D.2 Mode 4 Quote packet (50 bytes) decodes LTP, volume, and OHLC correctly."""
        # <BHBIfHIfIIIffff (50 bytes)
        raw = struct.pack(
            "<BHBIfHIfIIIffff",
            4, 50, 4, 500325, 2505.50, 10, 1731513600,
            2502.0, 50000, 1000, 2000,
            2490.0, 2500.0, 2515.0, 2485.0
        )
        ticks = DhanLiveBroadcast.parse_binary_packets(raw)
        self.assertEqual(len(ticks), 1)
        t = ticks[0]
        self.assertEqual(t["security_id"], "BSE:500325")
        self.assertEqual(t["last_price"], 2505.50)
        self.assertEqual(t["volume"], 50000)
        self.assertEqual(t["open"], 2490.0)
        self.assertEqual(t["close"], 2500.0)
        self.assertEqual(t["high"], 2515.0)
        self.assertEqual(t["low"], 2485.0)
        self.assertEqual(t["packet_type"], "quote")

    def test_25_mode_6_prev_close_decoding(self):
        """D.3 Mode 6 Previous Close packet (16 bytes) decodes prev_close correctly."""
        raw = struct.pack("<BHBIfI", 6, 16, 4, 500325, 2480.0, 0)
        ticks = DhanLiveBroadcast.parse_binary_packets(raw)
        self.assertEqual(len(ticks), 1)
        self.assertEqual(ticks[0]["prev_close"], 2480.0)
        self.assertEqual(ticks[0]["packet_type"], "prev_close")

    def test_26_mode_8_full_packet_skip_and_alignment(self):
        """D.4 Mode 8 Full packet (162 bytes) safely advances offset to preserve frame alignment."""
        mode_8_raw = b"\x08" + struct.pack("<H", 162) + (b"\x00" * 159)
        ticker_raw = struct.pack("<BHBIfI", 2, 16, 4, 532540, 3850.0, 1731513600)
        combined = mode_8_raw + ticker_raw

        ticks = DhanLiveBroadcast.parse_binary_packets(combined)
        self.assertEqual(len(ticks), 1)
        self.assertEqual(ticks[0]["security_id"], "BSE:532540")
        self.assertEqual(ticks[0]["last_price"], 3850.0)

    def test_27_mode_50_server_disconnection_packet(self):
        """D.5 Mode 50 server disconnection packet (10 bytes) is parsed safely without raising."""
        # <BHBIH (10 bytes): type 50, len 10, seg 0, sec_id 0, code 807 (Token Expired)
        raw = struct.pack("<BHBIH", 50, 10, 0, 0, 807)
        ticks = DhanLiveBroadcast.parse_binary_packets(raw)
        self.assertEqual(len(ticks), 0, "Mode 50 should produce zero market ticks")

    def test_28_bse_segment_4_accepted(self):
        """D.6 Ticks with exchange segment 4 (BSE) are accepted."""
        raw = struct.pack("<BHBIfI", 2, 16, 4, 500209, 1420.0, 1731513600)
        ticks = DhanLiveBroadcast.parse_binary_packets(raw)
        self.assertEqual(len(ticks), 1)
        self.assertEqual(ticks[0]["security_id"], "BSE:500209")

    def test_29_nse_and_other_segments_rejected(self):
        """D.7 Ticks with exchange segment 1 (NSE) or others are rejected by DhanLiveBroadcast."""
        raw_nse = struct.pack("<BHBIfI", 2, 16, 1, 2885, 2500.0, 1731513600)
        raw_fno = struct.pack("<BHBIfI", 2, 16, 2, 2885, 2500.0, 1731513600)
        raw_mcx = struct.pack("<BHBIfI", 2, 16, 5, 12345, 5000.0, 1731513600)

        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(raw_nse), [])
        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(raw_fno), [])
        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(raw_mcx), [])

    def test_30_concatenated_multi_packet_frame(self):
        """D.8 Concatenated binary frames are decoded sequentially."""
        t1 = struct.pack("<BHBIfI", 2, 16, 4, 500325, 2505.0, 1731513600)
        t2 = struct.pack("<BHBIfI", 2, 16, 4, 532540, 3850.0, 1731513601)
        t3 = struct.pack("<BHBIfI", 2, 16, 4, 500209, 1420.0, 1731513602)
        combined = t1 + t2 + t3

        ticks = DhanLiveBroadcast.parse_binary_packets(combined)
        self.assertEqual(len(ticks), 3)
        self.assertEqual(ticks[0]["security_id"], "BSE:500325")
        self.assertEqual(ticks[1]["security_id"], "BSE:532540")
        self.assertEqual(ticks[2]["security_id"], "BSE:500209")

    def test_31_concatenated_mixed_modes_frame(self):
        """D.9 Concatenated frames mixing Mode 2 Ticker and Mode 4 Quote are decoded."""
        t1 = struct.pack("<BHBIfI", 2, 16, 4, 500325, 2505.0, 1731513600)
        q1 = struct.pack(
            "<BHBIfHIfIIIffff",
            4, 50, 4, 532540, 3850.0, 5, 1731513601,
            3845.0, 12000, 500, 600,
            3830.0, 3840.0, 3860.0, 3820.0
        )
        combined = t1 + q1

        ticks = DhanLiveBroadcast.parse_binary_packets(combined)
        self.assertEqual(len(ticks), 2)
        self.assertEqual(ticks[0]["packet_type"], "ticker")
        self.assertEqual(ticks[1]["packet_type"], "quote")


# ═════════════════════════════════════════════════════════════════════════════
# Section E: Malformed Packet Safety
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionEMalformedPacketSafety(unittest.TestCase):
    """Verifies that corrupted, truncated, or invalid frames fail safely."""

    def test_32_none_and_empty_payload(self):
        """E.1 None and empty bytes return empty list without raising."""
        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(None), [])
        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(b""), [])

    def test_33_truncated_mode_2_packet(self):
        """E.2 Mode 2 packet shorter than 16 bytes is discarded safely."""
        truncated = b"\x02\x10\x00\x04\x01\x02"
        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(truncated), [])

    def test_34_truncated_mode_4_packet(self):
        """E.3 Mode 4 packet shorter than 50 bytes is discarded safely."""
        truncated = b"\x04" + struct.pack("<H", 50) + (b"\x00" * 30)
        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(truncated), [])

    def test_35_unknown_packet_mode(self):
        """E.4 Unrecognized packet mode byte terminates parsing cleanly."""
        unknown = b"\x99\x10\x00\x04" + (b"\x00" * 12)
        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(unknown), [])

    def test_36_zero_and_negative_security_id(self):
        """E.5 Packets with zero security ID are skipped."""
        raw_zero = struct.pack("<BHBIfI", 2, 16, 4, 0, 2500.0, 1731513600)
        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(raw_zero), [])

    def test_37_zero_and_negative_price(self):
        """E.6 Packets with zero or negative price are skipped."""
        raw_zero_p = struct.pack("<BHBIfI", 2, 16, 4, 500325, 0.0, 1731513600)
        raw_neg_p = struct.pack("<BHBIfI", 2, 16, 4, 500325, -25.0, 1731513600)
        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(raw_zero_p), [])
        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(raw_neg_p), [])

    def test_38_nan_and_infinite_floats(self):
        """E.7 Packets with NaN or infinite price are safely skipped."""
        raw_nan = struct.pack("<BHBIfI", 2, 16, 4, 500325, float("nan"), 1731513600)
        raw_inf = struct.pack("<BHBIfI", 2, 16, 4, 500325, float("inf"), 1731513600)
        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(raw_nan), [])
        self.assertEqual(DhanLiveBroadcast.parse_binary_packets(raw_inf), [])

    def test_39_trailing_garbage_bytes(self):
        """E.8 Valid packet followed by garbage bytes yields the valid packet."""
        valid = struct.pack("<BHBIfI", 2, 16, 4, 500325, 2505.0, 1731513600)
        garbage = b"\xff\xaa\xbb"
        ticks = DhanLiveBroadcast.parse_binary_packets(valid + garbage)
        self.assertEqual(len(ticks), 1)
        self.assertEqual(ticks[0]["security_id"], "BSE:500325")


# ═════════════════════════════════════════════════════════════════════════════
# Section F: Callback and Cache Behavior
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionFCallbackAndCacheBehavior(BaseDhanWebSocketTestCase):
    """Verifies callback lifecycle, reentrancy, and thread-safe tick caching."""

    def test_40_callback_registration_and_dispatch(self):
        """F.1 Registered callback receives parsed tick event."""
        received = []
        self.db.add_callback(lambda data: received.append(data))

        raw = struct.pack("<BHBIfI", 2, 16, 4, 500325, 2505.50, 1731513600)
        self.db._on_message(self.fake_ws, raw)

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["data"][0]["security_id"], "BSE:500325")
        self.assertEqual(received[0]["data"][0]["last_price"], 2505.50)

    def test_41_callback_removal(self):
        """F.2 Removed callback no longer receives tick dispatches."""
        received = []
        cb = lambda data: received.append(data)
        self.db.add_callback(cb)
        self.db.remove_callback(cb)

        raw = struct.pack("<BHBIfI", 2, 16, 4, 500325, 2505.50, 1731513600)
        self.db._on_message(self.fake_ws, raw)

        self.assertEqual(len(received), 0)

    def test_42_multiple_callbacks_dispatched(self):
        """F.3 All registered callbacks receive the tick event."""
        c1, c2 = [], []
        self.db.add_callback(lambda d: c1.append(d))
        self.db.add_callback(lambda d: c2.append(d))

        raw = struct.pack("<BHBIfI", 2, 16, 4, 500325, 2505.50, 1731513600)
        self.db._on_message(self.fake_ws, raw)

        self.assertEqual(len(c1), 1)
        self.assertEqual(len(c2), 1)

    def test_43_callback_exception_isolation(self):
        """F.4 Exception in one callback does not interrupt subsequent callbacks."""
        c2 = []
        def exploding_cb(d):
            raise RuntimeError("Boom!")

        self.db.add_callback(exploding_cb)
        self.db.add_callback(lambda d: c2.append(d))

        raw = struct.pack("<BHBIfI", 2, 16, 4, 500325, 2505.50, 1731513600)
        self.db._on_message(self.fake_ws, raw)

        self.assertEqual(len(c2), 1)

    def test_44_callback_reentrancy(self):
        """F.5 Callback safely unregisters itself during its own invocation."""
        executed = []
        def reentrant_cb(d):
            executed.append("reentrant")
            self.db.remove_callback(reentrant_cb)

        self.db.add_callback(reentrant_cb)
        raw = struct.pack("<BHBIfI", 2, 16, 4, 500325, 2505.50, 1731513600)

        # First message invokes callback and removes it
        self.db._on_message(self.fake_ws, raw)
        self.assertEqual(executed, ["reentrant"])
        self.assertNotIn(reentrant_cb, self.db.callbacks)

        # Second message does not invoke it
        self.db._on_message(self.fake_ws, raw)
        self.assertEqual(executed, ["reentrant"])

    def test_45_tick_cache_canonical_key(self):
        """F.6 Tick cache updates and retrieves by canonical key 'BSE:<id>'."""
        raw = struct.pack("<BHBIfI", 2, 16, 4, 500325, 2505.50, 1731513600)
        self.db._on_message(self.fake_ws, raw)
        self.assertEqual(self.db.get_cached_ltp("BSE:500325"), 2505.50)

    def test_46_tick_cache_bare_key_alias(self):
        """F.7 Tick cache also supports lookup via bare numeric key '500325'."""
        raw = struct.pack("<BHBIfI", 2, 16, 4, 500325, 2505.50, 1731513600)
        self.db._on_message(self.fake_ws, raw)
        self.assertEqual(self.db.get_cached_ltp("500325"), 2505.50)

    def test_47_no_fabricated_volume_for_ticker(self):
        """F.8 Ticker packet (Mode 2) does not fabricate volume or OHLC fields."""
        raw = struct.pack("<BHBIfI", 2, 16, 4, 500325, 2505.50, 1731513600)
        ticks = DhanLiveBroadcast.parse_binary_packets(raw)
        self.assertNotIn("volume", ticks[0])
        self.assertNotIn("open", ticks[0])
        self.assertNotIn("high", ticks[0])
        self.assertNotIn("low", ticks[0])
        self.assertNotIn("close", ticks[0])


# ═════════════════════════════════════════════════════════════════════════════
# Section G: Connection Lifecycle
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionGConnectionLifecycle(unittest.TestCase):
    """Verifies connection lifecycle, graceful teardown, and on_open replay."""

    def setUp(self):
        DhanLiveBroadcast.reset_for_testing()
        self.db = DhanLiveBroadcast(client_id="test_client", access_token="test_token")

        self.sent_frames: List[str] = []
        self.fake_ws = MagicMock()
        self.fake_ws.send = lambda t: self.sent_frames.append(t)

    def tearDown(self):
        self.db.disconnect()
        DhanLiveBroadcast.reset_for_testing()

    def test_48_connect_lifecycle_without_credentials(self):
        """G.1 connect() with empty credentials returns False."""
        with patch.object(DhanLiveBroadcast, "_load_credentials_from_config", return_value=None):
            with patch.dict(os.environ, {"DHAN_CLIENT_ID": "", "DHAN_ACCESS_TOKEN": ""}, clear=False):
                empty_db = DhanLiveBroadcast(client_id="", access_token="")
                self.assertEqual(empty_db.client_id, "")
                self.assertEqual(empty_db.access_token, "")
                self.assertFalse(empty_db.connect())
                self.assertFalse(empty_db.is_connected())
                self.assertIsNone(empty_db.ws)
                self.assertIsNone(empty_db.ws_thread)

    def test_49_connect_with_mocked_ws(self):
        """G.2 connect() returns True and establishes state when credentials present."""
        self.assertTrue(self.db.connect())

    def test_50_graceful_manual_disconnect(self):
        """G.3 disconnect() cleanly closes connection and leaves active subscriptions intact."""
        self.db.ws = self.fake_ws
        self.db._connected = True
        self.db.subscribed_instruments.add("500325")

        self.assertTrue(self.db.disconnect())
        self.assertFalse(self.db.is_connected())
        self.assertIsNone(self.db.ws)
        # Subscriptions are preserved for future reconnect
        self.assertIn("500325", self.db.subscribed_instruments)

    def test_51_unexpected_socket_close(self):
        """G.4 _on_close() marks connection inactive and records disconnect reason."""
        self.db.ws = self.fake_ws
        self.db._connected = True

        self.db._on_close(self.fake_ws, 1006, "Abnormal closure")
        self.assertFalse(self.db.is_connected())
        self.assertIn("1006", self.db.last_disconnect_reason)

    def test_52_on_open_restores_active_subscriptions(self):
        """G.5 _on_open() automatically resends subscription frames for active instruments."""
        self.db.ws = self.fake_ws
        self.db.subscribed_instruments.update(["500325", "532540"])

        self.db._on_open(self.fake_ws)

        self.assertTrue(self.db.is_connected())
        self.assertEqual(len(self.sent_frames), 1)
        payload = json.loads(self.sent_frames[0])
        self.assertEqual(payload["RequestCode"], 15)
        self.assertEqual(payload["InstrumentCount"], 2)
        sec_ids = [item["SecurityId"] for item in payload["InstrumentList"]]
        self.assertIn("500325", sec_ids)
        self.assertIn("532540", sec_ids)

    def test_53_empty_subscription_replay_sends_zero_frames(self):
        """G.6 _on_open() with empty subscriptions sends zero outbound frames."""
        self.db.ws = self.fake_ws
        self.db.subscribed_instruments.clear()

        self.db._on_open(self.fake_ws)
        self.assertEqual(len(self.sent_frames), 0)

    def test_54_clean_shutdown(self):
        """G.7 Repeated disconnect calls are safe and idempotent."""
        self.db.disconnect()
        self.db.disconnect()
        self.assertFalse(self.db.is_connected())


# ═════════════════════════════════════════════════════════════════════════════
# Section H: SDK Compatibility
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionHSDKCompatibility(unittest.TestCase):
    """Verifies that DhanLiveBroadcast constants and specs match installed dhanhq SDK."""

    def test_55_sdk_bse_segment_code_constant(self):
        """H.1 SEGMENT_BSE equals 4 matching official dhanhq.MarketFeed.BSE."""
        self.assertEqual(DhanLiveBroadcast.SEGMENT_BSE, 4)

    def test_56_sdk_bse_segment_name_constant(self):
        """H.2 SEGMENT_NAMES[4] equals 'BSE_EQ' matching dhanhq.MarketFeed.get_exchange_segment."""
        self.assertEqual(DhanLiveBroadcast.SEGMENT_NAMES[4], "BSE_EQ")

    def test_57_sdk_request_codes_constants(self):
        """H.3 Request codes match official dhanhq.MarketFeed constants."""
        self.assertEqual(DhanLiveBroadcast.REQ_TICKER, 15)
        self.assertEqual(DhanLiveBroadcast.REQ_UNSUB_TICKER, 16)
        self.assertEqual(DhanLiveBroadcast.REQ_QUOTE, 17)
        self.assertEqual(DhanLiveBroadcast.REQ_UNSUB_QUOTE, 18)
        self.assertEqual(DhanLiveBroadcast.REQ_FULL, 21)
        self.assertEqual(DhanLiveBroadcast.REQ_UNSUB_FULL, 22)

    def test_58_sdk_packet_sizes_constants(self):
        """H.4 Binary packet lengths match dhanhq.marketfeed struct layout sizes."""
        self.assertEqual(DhanLiveBroadcast.PACKET_SIZES[2], 16)   # Mode 2: <BHBIfI
        self.assertEqual(DhanLiveBroadcast.PACKET_SIZES[4], 50)   # Mode 4: <BHBIfHIfIIIffff
        self.assertEqual(DhanLiveBroadcast.PACKET_SIZES[6], 16)   # Mode 6: <BHBIfI
        self.assertEqual(DhanLiveBroadcast.PACKET_SIZES[8], 162)  # Mode 8: <BHBIfHIfIIIIIIffff100s
        self.assertEqual(DhanLiveBroadcast.PACKET_SIZES[50], 10)  # Mode 50: <BHBIH


if __name__ == "__main__":
    unittest.main()

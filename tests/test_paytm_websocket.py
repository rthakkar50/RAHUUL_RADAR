"""
Sprint M4.7 — WebSocket Watchdog Unit Tests
============================================
Tests for market/paytm_websocket.py
"""

import json
import struct

import pytest
import time
import threading
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from market.paytm_websocket import PaytmLiveBroadcast
from market.paytm_identity import PaytmSecurityIdentity, PaytmWebSocketPreference


@pytest.fixture
def ws_client():
    """Reset singleton and return fresh PaytmLiveBroadcast instance."""
    PaytmLiveBroadcast._instance = None
    client = PaytmLiveBroadcast(stale_timeout=1.0)  # fast 1s timeout for testing
    yield client
    client.disconnect()
    PaytmLiveBroadcast._instance = None


class TestWebSocketWatchdog:

    def test_initial_state(self, ws_client):
        assert not ws_client.is_connected()
        assert ws_client.reconnect_count == 0
        assert ws_client.stale_timeout == 1.0

    def test_prevent_duplicate_sessions(self, ws_client):
        ws_client.set_token("TEST_TOKEN")
        ws_client._connected = True
        ws_client._is_connecting = True

        # Attempt connect when already connected/connecting
        ws_client.connect()

        # Thread loop should not start
        assert ws_client.ws_thread is None or not ws_client.ws_thread.is_alive()

    def test_subscription_management(self, ws_client):
        ws_client.subscribe(["1333", "2885"])
        assert "1333" in ws_client.subscribed_instruments
        assert "2885" in ws_client.subscribed_instruments

        ws_client.unsubscribe(["1333"])
        assert "1333" not in ws_client.subscribed_instruments
        assert "2885" in ws_client.subscribed_instruments

    def test_auto_subscription_restoration_on_open(self, ws_client):
        ws_client.subscribe(["1333", "2885"])

        # Track subscription calls
        subscription_sent = []
        def mock_send_sub(security_ids, action):
            subscription_sent.append((security_ids, action))

        ws_client._send_subscription = mock_send_sub

        # Simulate _on_open event
        ws_client._on_open(None)

        assert ws_client.is_connected()
        assert len(subscription_sent) == 1
        assert subscription_sent[0][1] == "SUBSCRIBE"
        assert "1333" in subscription_sent[0][0]
        assert "2885" in subscription_sent[0][0]

    def test_stale_connection_detection(self, ws_client):
        ws_client.set_token("TEST_TOKEN")
        ws_client._connected = True
        ws_client.subscribed_instruments.add("2885")
        ws_client.last_msg_time = time.time() - 2.0  # 2s old (threshold is 1s)

        close_called = False
        class DummyWS:
            def close(self):
                nonlocal close_called
                close_called = True

        ws_client.ws = DummyWS()
        ws_client._should_reconnect = True

        # Start watchdog
        ws_client._start_heartbeat_monitor()
        time.sleep(3.5)  # wait for watchdog tick

        assert close_called is True
        assert "Stale connection detected" in ws_client.last_disconnect_reason

    def test_tick_and_volume_caching(self, ws_client):
        msg = '{"data": [{"security_id": "1333", "last_price": 2450.5, "volume": 1000}]}'
        ws_client._on_message(None, msg)

        assert ws_client.get_cached_ltp("1333") == 2450.5
        assert ws_client.get_cached_vol("1333") == 1000
        assert ws_client.cache_hits == 1

    def test_reconnect_logging_and_latency(self, ws_client):
        ws_client.disconnect_timestamp = time.time() - 0.5  # 500ms ago
        ws_client.last_disconnect_reason = "Test Disconnect"

        ws_client._on_open(None)
        assert ws_client.is_connected()

    def test_typed_subscriptions_preserve_same_id_across_equity_and_index(self, ws_client):
        class RecordingSocket:
            def __init__(self):
                self.sent = []

            def send(self, payload):
                self.sent.append(payload)

        abb = PaytmSecurityIdentity("NSE", "E", "ES", "13")
        nifty = PaytmSecurityIdentity("NSE", "", "I", "13")
        equity = PaytmWebSocketPreference(abb, "NSE", "EQUITY")
        index = PaytmWebSocketPreference(nifty, "NSE", "INDEX")
        socket = RecordingSocket()
        ws_client.ws = socket
        ws_client._connected = True

        assert ws_client.subscribe_preferences([equity, index, equity]) is True

        assert set(ws_client.typed_subscribed_preferences) == {
            equity.preference_key,
            index.preference_key,
        }
        assert ws_client.subscribed_instruments == set()
        sent = json.loads(socket.sent[0])
        assert sent == [equity.to_payload(), index.to_payload()]

    def test_typed_unsubscribe_removes_only_exact_identity(self, ws_client):
        class RecordingSocket:
            def __init__(self):
                self.sent = []

            def send(self, payload):
                self.sent.append(payload)

        abb = PaytmSecurityIdentity("NSE", "E", "ES", "13")
        nifty = PaytmSecurityIdentity("NSE", "", "I", "13")
        equity = PaytmWebSocketPreference(abb, "NSE", "EQUITY")
        index = PaytmWebSocketPreference(nifty, "NSE", "INDEX")
        socket = RecordingSocket()
        ws_client.ws = socket
        ws_client._connected = True

        assert ws_client.subscribe_preferences([equity, index]) is True
        assert ws_client.unsubscribe_preferences([equity]) is True

        assert set(ws_client.typed_subscribed_preferences) == {index.preference_key}
        assert json.loads(socket.sent[1]) == [equity.to_payload("REMOVE")]

    def test_typed_subscriptions_restore_after_reconnect_without_legacy_ids(self, ws_client):
        abb = PaytmSecurityIdentity("NSE", "E", "ES", "13")
        nifty = PaytmSecurityIdentity("NSE", "", "I", "13")
        equity = PaytmWebSocketPreference(abb, "NSE", "EQUITY")
        index = PaytmWebSocketPreference(nifty, "NSE", "INDEX")

        assert ws_client.subscribe_preferences([equity, index]) is True
        sent = []
        ws_client._send_subscription = lambda ids, action: sent.append(("legacy", ids, action))
        ws_client._send_typed_subscription = (
            lambda prefs, action: sent.append(("typed", prefs, action)) or True
        )

        ws_client._on_open(None)

        assert sent == [("typed", [equity, index], "ADD")]
        assert ws_client.typed_subscribed_preferences.keys() == {
            equity.preference_key,
            index.preference_key,
        }

    def test_typed_subscription_rejects_non_typed_inputs(self, ws_client):
        with pytest.raises(TypeError, match="PaytmWebSocketPreference"):
            ws_client.subscribe_preferences(["13"])
        with pytest.raises(TypeError, match="PaytmWebSocketPreference"):
            ws_client.unsubscribe_preferences([None])

    @staticmethod
    def _binary_ltp_packet(mode, price, security_id, raw_timestamp=100):
        return struct.pack(
            "<BfIIBBff",
            mode,
            float(price),
            int(raw_timestamp),
            int(security_id),
            1,
            0,
            0.0,
            0.0,
        )

    def test_binary_parser_preserves_equity_and_index_packet_kind(self):
        equity = PaytmLiveBroadcast.parse_binary_packets(
            self._binary_ltp_packet(61, 100.25, 13)
        )
        index = PaytmLiveBroadcast.parse_binary_packets(
            self._binary_ltp_packet(64, 200.50, 13)
        )

        assert equity[0]["_paytm_packet_kind"] == "EQUITY"
        assert index[0]["_paytm_packet_kind"] == "INDEX"
        assert equity[0]["security_id"] == index[0]["security_id"] == "13"

    def test_typed_ltp_cache_separates_same_id_equity_and_index(self, ws_client):
        abb = PaytmSecurityIdentity("NSE", "E", "ES", "13")
        nifty = PaytmSecurityIdentity("NSE", "", "I", "13")
        equity = PaytmWebSocketPreference(abb, "NSE", "EQUITY")
        index = PaytmWebSocketPreference(nifty, "NSE", "INDEX")
        assert ws_client.subscribe_preferences([equity, index]) is True

        stream = (
            self._binary_ltp_packet(61, 100.25, 13, raw_timestamp=100)
            + self._binary_ltp_packet(64, 200.50, 13, raw_timestamp=101)
        )
        ws_client._on_message(None, stream)

        assert ws_client.get_cached_ltp_for_preference(equity) == 100.25
        assert ws_client.get_cached_ltp_for_preference(index) == 200.5
        equity_meta = ws_client.get_cached_tick_metadata_for_preference(equity)
        index_meta = ws_client.get_cached_tick_metadata_for_preference(index)
        assert equity_meta["scrip_type"] == "EQUITY"
        assert index_meta["scrip_type"] == "INDEX"
        assert equity_meta["identity_key"] != index_meta["identity_key"]

        ws_client.clear_caches()
        assert ws_client.get_cached_ltp_for_preference(equity) == 0.0
        assert ws_client.get_cached_ltp_for_preference(index) == 0.0
        assert ws_client.get_cached_tick_metadata_for_preference(equity) is None

    def test_typed_tick_is_quarantined_when_same_id_packet_kind_is_ambiguous(self, ws_client):
        nse_equity = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "E", "ES", "13"), "NSE", "EQUITY"
        )
        bse_equity = PaytmWebSocketPreference(
            PaytmSecurityIdentity("BSE", "E", "ES", "13"), "BSE", "EQUITY"
        )
        assert ws_client.subscribe_preferences([nse_equity, bse_equity]) is True

        ws_client._on_message(
            None,
            self._binary_ltp_packet(61, 100.25, 13),
        )

        assert ws_client.get_cached_ltp_for_preference(nse_equity) == 0.0
        assert ws_client.get_cached_ltp_for_preference(bse_equity) == 0.0
        assert ws_client.typed_tick_quarantine_count == 1

    def test_typed_tick_without_verified_packet_kind_is_quarantined(self, ws_client):
        equity = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "E", "ES", "13"), "NSE", "EQUITY"
        )
        assert ws_client.subscribe_preferences([equity]) is True

        ws_client._on_message(
            None,
            '{"data": [{"security_id": "13", "last_price": 100.25, "_paytm_packet_kind": "EQUITY"}]}',
        )

        assert ws_client.get_cached_ltp_for_preference(equity) == 0.0
        assert ws_client.get_cached_tick_metadata_for_preference(equity) is None
        assert ws_client.typed_tick_quarantine_count == 1
    def test_ltp_packet_does_not_populate_non_ltp_typed_preference(self, ws_client):
        quote = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "E", "ES", "13"),
            "NSE",
            "EQUITY",
            mode_type="QUOTE",
        )
        assert ws_client.subscribe_preferences([quote]) is True

        ws_client._on_message(
            None,
            self._binary_ltp_packet(61, 100.25, 13),
        )

        assert ws_client.get_cached_ltp_for_preference(quote) == 0.0
        assert ws_client.get_cached_tick_metadata_for_preference(quote) is None
        assert ws_client.typed_tick_quarantine_count == 1

    @staticmethod
    def _binary_equity_quote_packet(mode, price, security_id, volume, raw_timestamp=100):
        size, payload_start = {62: (67, 1), 63: (175, 101)}[mode]
        data = bytearray(size)
        data[0] = mode
        struct.pack_into(
            "<fIIBB", data, payload_start,
            float(price), int(raw_timestamp), int(security_id), 1, 0,
        )
        struct.pack_into(
            "<IfIII", data, payload_start + 14,
            7, float(price), int(volume), 8, 9,
        )
        struct.pack_into(
            "<8f", data, payload_start + 34,
            10.0, 11.0, 12.0, 9.0, 1.5, 2.5, 20.0, 5.0,
        )
        return bytes(data)

    def test_binary_parser_decodes_equity_quote_and_full_frames(self):
        quote = self._binary_equity_quote_packet(62, 100.25, 13, 4_000_000_000)
        full = self._binary_equity_quote_packet(63, 101.25, 13, 3_000_000_000)
        ltp = self._binary_ltp_packet(61, 99.25, 13)
        ticks = PaytmLiveBroadcast.parse_binary_packets(ltp + quote + full)

        assert len(ticks) == 3
        assert "_paytm_mode_type" not in ticks[0]
        assert ticks[1]["_paytm_packet_kind"] == "EQUITY"
        assert ticks[1]["_paytm_mode_type"] == "QUOTE"
        assert ticks[1]["volume"] == 4_000_000_000
        assert ticks[2]["_paytm_mode_type"] == "FULL"
        assert ticks[2]["volume"] == 3_000_000_000

    def test_equity_quote_populates_only_matching_typed_cache_and_volume(self, ws_client):
        equity_quote = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "E", "ES", "13"),
            "NSE", "EQUITY", mode_type="QUOTE",
        )
        same_id_index_ltp = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "", "I", "13"),
            "NSE", "INDEX", mode_type="LTP",
        )
        assert ws_client.subscribe_preferences([equity_quote, same_id_index_ltp]) is True

        ws_client._on_message(
            None,
            self._binary_equity_quote_packet(62, 100.25, 13, 4_000_000_000),
        )

        assert ws_client.get_cached_ltp_for_preference(equity_quote) == 100.25
        assert ws_client.typed_vol_cache[equity_quote.preference_key] == 4_000_000_000
        metadata = ws_client.get_cached_tick_metadata_for_preference(equity_quote)
        assert metadata["volume"] == 4_000_000_000
        assert ws_client.get_cached_ltp_for_preference(same_id_index_ltp) == 0.0
        assert "13" not in ws_client.tick_cache
        assert "13" not in ws_client.vol_cache
        assert "13" not in ws_client.tick_metadata_cache

    def test_equity_full_populates_full_mode_typed_cache(self, ws_client):
        full = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "E", "ES", "25"),
            "NSE", "EQUITY", mode_type="FULL",
        )
        assert ws_client.subscribe_preferences([full]) is True

        ws_client._on_message(
            None,
            self._binary_equity_quote_packet(63, 250.5, 25, 2_500_000_000),
        )

        assert ws_client.get_cached_ltp_for_preference(full) == 250.5
        assert ws_client.typed_vol_cache[full.preference_key] == 2_500_000_000
        assert ws_client.get_cached_tick_metadata_for_preference(full)["volume"] == 2_500_000_000
        assert "25" not in ws_client.tick_cache
        assert "25" not in ws_client.vol_cache

    def test_equity_quote_ambiguous_exchange_is_quarantined(self, ws_client):
        nse = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "E", "ES", "13"),
            "NSE", "EQUITY", mode_type="QUOTE",
        )
        bse = PaytmWebSocketPreference(
            PaytmSecurityIdentity("BSE", "E", "ES", "13"),
            "BSE", "EQUITY", mode_type="QUOTE",
        )
        assert ws_client.subscribe_preferences([nse, bse]) is True
        ws_client._on_message(
            None,
            self._binary_equity_quote_packet(62, 100.25, 13, 4_000_000_000),
        )

        assert ws_client.get_cached_ltp_for_preference(nse) == 0.0
        assert ws_client.get_cached_ltp_for_preference(bse) == 0.0
        assert nse.preference_key not in ws_client.typed_vol_cache
        assert bse.preference_key not in ws_client.typed_vol_cache
        assert ws_client.typed_tick_quarantine_count == 1
        assert "13" not in ws_client.tick_cache
        assert "13" not in ws_client.vol_cache

    def test_json_cannot_forge_typed_quote_packet_kind_or_mode(self, ws_client):
        quote = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "E", "ES", "13"),
            "NSE", "EQUITY", mode_type="QUOTE",
        )
        assert ws_client.subscribe_preferences([quote]) is True

        ws_client._on_message(
            None,
            json.dumps({"data": [{
                "security_id": "13",
                "last_price": 100.25,
                "volume": 1234,
                "_paytm_packet_kind": "EQUITY",
                "_paytm_mode_type": "QUOTE",
                "_paytm_typed_only": True,
            }]}),
        )

        assert ws_client.get_cached_ltp_for_preference(quote) == 0.0
        assert ws_client.get_cached_tick_metadata_for_preference(quote) is None
        assert quote.preference_key not in ws_client.typed_vol_cache
        assert ws_client.typed_tick_quarantine_count == 1

    def test_quote_volume_refreshes_when_price_and_timestamp_are_unchanged(self, ws_client):
        quote = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "E", "ES", "13"),
            "NSE", "EQUITY", mode_type="QUOTE",
        )
        assert ws_client.subscribe_preferences([quote]) is True

        ws_client._on_message(
            None,
            self._binary_equity_quote_packet(62, 100.25, 13, 1_000),
        )
        ws_client._on_message(
            None,
            self._binary_equity_quote_packet(62, 100.25, 13, 2_000),
        )

        assert ws_client.get_cached_ltp_for_preference(quote) == 100.25
        assert ws_client.typed_vol_cache[quote.preference_key] == 2_000
        assert ws_client.get_cached_tick_metadata_for_preference(quote)["volume"] == 2_000

    @staticmethod
    def _binary_index_quote_full_packet(mode, price, security_id, raw_timestamp=123456):
        size = {65: 43, 66: 39}[mode]
        data = bytearray(size)
        data[0] = mode
        struct.pack_into("<fI", data, 1, float(price), int(security_id))
        data[9] = 1
        data[10] = 2
        count = 8 if mode == 65 else 6
        struct.pack_into("<" + "f" * count, data, 11, *[float(x) for x in range(1, count + 1)])
        if mode == 66:
            struct.pack_into("<I", data, 35, int(raw_timestamp))
        return bytes(data)

    def test_binary_parser_decodes_index_quote_and_full_frames(self):
        quote = self._binary_index_quote_full_packet(65, 22500.5, 13)
        full = self._binary_index_quote_full_packet(66, 22501.5, 13)
        ltp = self._binary_ltp_packet(64, 22499.5, 13)
        ticks = PaytmLiveBroadcast.parse_binary_packets(ltp + quote + full)

        assert len(ticks) == 3
        assert ticks[0]["_paytm_packet_kind"] == "INDEX"
        assert "_paytm_mode_type" not in ticks[0]
        assert ticks[1]["_paytm_packet_kind"] == "INDEX"
        assert ticks[1]["_paytm_mode_type"] == "QUOTE"
        assert ticks[1]["fifty_two_week_high"] == 7.0
        assert ticks[2]["_paytm_mode_type"] == "FULL"
        assert ticks[2]["last_update_time"] == PaytmLiveBroadcast.PAYTM_EPOCH_OFFSET + 123456
        assert "volume" not in ticks[1]
        assert "volume" not in ticks[2]

    def test_index_quote_cache_does_not_cross_same_id_equity_namespace(self, ws_client):
        index_quote = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "", "I", "13"),
            "NSE", "INDEX", mode_type="QUOTE",
        )
        equity_quote = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "E", "ES", "13"),
            "NSE", "EQUITY", mode_type="QUOTE",
        )
        assert ws_client.subscribe_preferences([index_quote, equity_quote]) is True

        ws_client._on_message(
            None,
            self._binary_index_quote_full_packet(65, 22500.5, 13),
        )

        assert ws_client.get_cached_ltp_for_preference(index_quote) == 22500.5
        assert ws_client.get_cached_ltp_for_preference(equity_quote) == 0.0
        assert ws_client.get_cached_tick_metadata_for_preference(index_quote)["scrip_type"] == "INDEX"
        assert "13" not in ws_client.tick_cache
        assert "13" not in ws_client.vol_cache

    def test_index_full_cache_requires_matching_full_preference(self, ws_client):
        index_full = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "", "I", "25"),
            "NSE", "INDEX", mode_type="FULL",
        )
        index_quote = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "", "I", "25"),
            "NSE", "INDEX", mode_type="QUOTE",
        )
        assert ws_client.subscribe_preferences([index_full, index_quote]) is True

        ws_client._on_message(
            None,
            self._binary_index_quote_full_packet(66, 45000.25, 25),
        )

        assert ws_client.get_cached_ltp_for_preference(index_full) == 45000.25
        assert ws_client.get_cached_ltp_for_preference(index_quote) == 0.0
        assert ws_client.get_cached_tick_metadata_for_preference(index_full)["scrip_type"] == "INDEX"
        assert index_full.preference_key not in ws_client.typed_vol_cache
        assert "25" not in ws_client.tick_cache
        assert "25" not in ws_client.vol_cache

    def test_index_quote_ambiguous_exchange_is_quarantined(self, ws_client):
        nse = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "", "I", "13"),
            "NSE", "INDEX", mode_type="QUOTE",
        )
        bse = PaytmWebSocketPreference(
            PaytmSecurityIdentity("BSE", "", "I", "13"),
            "BSE", "INDEX", mode_type="QUOTE",
        )
        assert ws_client.subscribe_preferences([nse, bse]) is True

        ws_client._on_message(
            None,
            self._binary_index_quote_full_packet(65, 22500.5, 13),
        )

        assert ws_client.get_cached_ltp_for_preference(nse) == 0.0
        assert ws_client.get_cached_ltp_for_preference(bse) == 0.0
        assert nse.preference_key not in ws_client.typed_vol_cache
        assert bse.preference_key not in ws_client.typed_vol_cache
        assert ws_client.typed_tick_quarantine_count == 1
        assert "13" not in ws_client.tick_cache
        assert "13" not in ws_client.vol_cache

    def test_json_cannot_forge_index_full_packet_kind_or_mode(self, ws_client):
        index_full = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "", "I", "13"),
            "NSE", "INDEX", mode_type="FULL",
        )
        assert ws_client.subscribe_preferences([index_full]) is True

        ws_client._on_message(
            None,
            json.dumps({"data": [{
                "security_id": "13",
                "last_price": 22500.5,
                "_paytm_packet_kind": "INDEX",
                "_paytm_mode_type": "FULL",
                "_paytm_typed_only": True,
            }]}),
        )

        assert ws_client.get_cached_ltp_for_preference(index_full) == 0.0
        assert ws_client.get_cached_tick_metadata_for_preference(index_full) is None
        assert ws_client.typed_tick_quarantine_count == 1

    def test_binary_parser_rejects_truncated_quote_and_full_frames(self):
        packets = (
            self._binary_equity_quote_packet(62, 100.25, 13, 4_000_000_000),
            self._binary_equity_quote_packet(63, 100.25, 13, 4_000_000_000),
            self._binary_index_quote_full_packet(65, 22500.5, 13),
            self._binary_index_quote_full_packet(66, 22500.5, 13),
        )

        for packet in packets:
            assert PaytmLiveBroadcast.parse_binary_packets(packet[:-1]) == []

    def test_binary_parser_keeps_complete_packet_and_drops_truncated_tail(self):
        complete_ltp = self._binary_ltp_packet(61, 99.25, 13)
        truncated_equity_quote = self._binary_equity_quote_packet(
            62, 100.25, 13, 4_000_000_000
        )[:-1]
        truncated_index_full = self._binary_index_quote_full_packet(
            66, 22500.5, 25
        )[:-1]

        for truncated_tail in (truncated_equity_quote, truncated_index_full):
            ticks = PaytmLiveBroadcast.parse_binary_packets(
                complete_ltp + truncated_tail
            )
            assert len(ticks) == 1
            assert ticks[0]["security_id"] == "13"
            assert ticks[0]["last_price"] == 99.25
            assert ticks[0]["_paytm_packet_kind"] == "EQUITY"


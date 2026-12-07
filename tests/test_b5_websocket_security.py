"""
tests/test_b5_websocket_security.py
===================================
Dedicated isolated regression tests for B5 WebSocket security hardening:
- Explicit Origin allowlist validation on /ws/v1 and /api/v1/ws
- Security validation ordering before accept / broadcaster / registration
- Inbound UTF-8 message byte-size limit (WS_MAX_MESSAGE_BYTES)
- Per-process concurrent connection cap & atomic slot lifecycle (WS_MAX_CONNECTIONS)
"""

import asyncio
import json
import os
import threading
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fastapi import status
from starlette.datastructures import Headers
from starlette.websockets import WebSocketDisconnect

import api.main as api_main


class _FakeBroadcaster:
    def __init__(self, fail_register: bool = False):
        self.started = False
        self.is_running = False
        self.fail_register = fail_register
        self.registered = []
        self.unregistered = []
        self.subscriptions = {}
        self.queues = {}

    def start(self):
        self.started = True
        self.is_running = True

    async def register_client(self, client_id: str):
        if self.fail_register:
            raise RuntimeError("Simulated register_client failure")
        self.registered.append(client_id)
        q = asyncio.Queue()
        self.queues[client_id] = q
        return q

    async def unregister_client(self, client_id: str):
        self.unregistered.append(client_id)
        self.queues.pop(client_id, None)

    async def subscribe_topics(self, client_id: str, topics):
        self.subscriptions[client_id] = list(topics)
        return list(topics)

    async def unsubscribe_topics(self, client_id: str, topics):
        return list(topics)


class _MockWebSocket:
    def __init__(self, headers=None, incoming_messages=None, accept_exc=None):
        self.headers = Headers(raw=[
            (k.lower().encode("latin-1"), v.encode("latin-1"))
            for k, v in (headers or [])
        ])
        self._incoming = list(incoming_messages or [])
        self._accept_exc = accept_exc
        self.accepted = False
        self.closed_calls = []
        self.sent_json = []

    async def accept(self):
        if self._accept_exc is not None:
            raise self._accept_exc
        self.accepted = True

    async def close(self, code: int = 1000, reason: str = ""):
        self.closed_calls.append((code, reason))

    async def send_json(self, data):
        self.sent_json.append(data)

    async def receive_text(self) -> str:
        if self._incoming:
            nxt = self._incoming.pop(0)
            if isinstance(nxt, BaseException):
                raise nxt
            return nxt
        raise WebSocketDisconnect(code=1000)


class BaseB5WebSocketSecurityTest(unittest.TestCase):
    def setUp(self):
        with api_main._ws_conn_lock:
            api_main._ws_active_connections = 0

    def tearDown(self):
        with api_main._ws_conn_lock:
            api_main._ws_active_connections = 0


class TestWebSocketOriginValidation(BaseB5WebSocketSecurityTest):
    def _make_ws(self, origin_values=None, api_key="test_trading_key_123"):
        hdrs = []
        if api_key is not None:
            hdrs.append(("x-api-key", api_key))
        for val in (origin_values or []):
            hdrs.append(("origin", val))
        return _MockWebSocket(headers=hdrs)

    def test_01_configured_exact_origin_accepted(self):
        ws = self._make_ws(["https://app.example.com"])
        with patch.dict(os.environ, {"ALLOWED_ORIGINS": "https://app.example.com"}):
            self.assertTrue(api_main._validate_ws_origin(ws))

    def test_01b_configured_exact_origin_accepted_on_both_routes(self):
        # Verify both /ws/v1 (app) and /api/v1/ws (v1_router) resolve to websocket_market_stream
        app_ws_paths = {
            getattr(route, "path", None): getattr(route, "endpoint", None)
            for route in api_main.app.routes
            if getattr(route, "path", None) == "/ws/v1"
        }
        v1_ws_paths = {
            getattr(route, "path", None): getattr(route, "endpoint", None)
            for route in api_main.v1_router.routes
            if getattr(route, "path", None) == "/api/v1/ws"
        }
        self.assertIs(app_ws_paths.get("/ws/v1"), api_main.websocket_market_stream)
        self.assertIs(v1_ws_paths.get("/api/v1/ws"), api_main.websocket_market_stream)

        fake_mb = _FakeBroadcaster()
        ws = _MockWebSocket(
            headers=[
                ("x-api-key", "test_trading_key_123"),
                ("origin", "https://app.example.com"),
            ],
            incoming_messages=[json.dumps({"action": "ping"})],
        )
        with (
            patch.dict(os.environ, {
                "RADAR_API_KEY": "test_trading_key_123",
                "ALLOWED_ORIGINS": "https://app.example.com",
            }, clear=False),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
            patch.object(api_main, "_maybe_start_freshness_telemetry", new=AsyncMock(return_value=False)),
        ):
            asyncio.run(api_main.websocket_market_stream(ws))
        self.assertTrue(ws.accepted)
        self.assertTrue(any(m.get("event_type") == "connected" for m in ws.sent_json))
        self.assertTrue(any(m.get("event_type") == "pong" for m in ws.sent_json))
        self.assertEqual(api_main._get_ws_active_connections(), 0)

    def test_02_untrusted_origin_rejected(self):
        ws = self._make_ws(["https://evil.example.com"])
        with patch.dict(os.environ, {"ALLOWED_ORIGINS": "https://app.example.com"}):
            self.assertFalse(api_main._validate_ws_origin(ws))

    def test_03_origin_suffix_and_subdomain_spoof_rejected(self):
        with patch.dict(os.environ, {"ALLOWED_ORIGINS": "https://app.example.com"}):
            for spoof in (
                "https://evil-app.example.com",
                "https://sub.app.example.com",
                "https://app.example.com.evil.org",
            ):
                ws = self._make_ws([spoof])
                self.assertFalse(api_main._validate_ws_origin(ws), f"Spoof {spoof} must be rejected")

    def test_04_malformed_origin_rejected(self):
        with patch.dict(os.environ, {"ALLOWED_ORIGINS": "https://app.example.com"}):
            for bad in (
                "not-a-url",
                "javascript:alert(1)",
                "ws://app.example.com",
                "https://user:pass@app.example.com",
                "https://app.example.com/path",
                "https://app.example.com?q=1",
                "https://app.example.com#frag",
            ):
                ws = self._make_ws([bad])
                self.assertFalse(api_main._validate_ws_origin(ws), f"Malformed {bad} must be rejected")

    def test_05_origin_null_rejected(self):
        with patch.dict(os.environ, {"ALLOWED_ORIGINS": "https://app.example.com,null"}):
            self.assertFalse(api_main._validate_ws_origin(self._make_ws(["null"])))
            self.assertFalse(api_main._validate_ws_origin(self._make_ws(["NULL"])))

    def test_06_duplicate_origin_headers_rejected(self):
        ws = self._make_ws(["https://app.example.com", "https://app.example.com"])
        with patch.dict(os.environ, {"ALLOWED_ORIGINS": "https://app.example.com"}):
            self.assertFalse(api_main._validate_ws_origin(ws))

    def test_07_wildcard_config_does_not_accept_arbitrary_origins(self):
        ws = self._make_ws(["https://anything.example.com"])
        with patch.dict(os.environ, {"ALLOWED_ORIGINS": "*"}):
            self.assertFalse(api_main._validate_ws_origin(ws))

    def test_08_empty_origin_list_denies_origin_bearing_requests(self):
        ws = self._make_ws(["https://app.example.com"])
        with patch.dict(os.environ, {"ALLOWED_ORIGINS": ""}):
            self.assertFalse(api_main._validate_ws_origin(ws))

    def test_09_missing_origin_with_valid_trading_auth_supported(self):
        fake_mb = _FakeBroadcaster()
        ws = _MockWebSocket(headers=[("x-api-key", "test_trading_key_123")])
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "ALLOWED_ORIGINS": ""}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
            patch.object(api_main, "_maybe_start_freshness_telemetry", new=AsyncMock(return_value=False)),
        ):
            asyncio.run(api_main.websocket_market_stream(ws))
        self.assertTrue(ws.accepted)
        self.assertEqual(len(fake_mb.registered), 1)
        self.assertEqual(api_main._get_ws_active_connections(), 0)

    def test_10_missing_origin_without_valid_auth_rejected(self):
        fake_mb = _FakeBroadcaster()
        ws = _MockWebSocket(headers=[])
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "ALLOWED_ORIGINS": ""}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
        ):
            asyncio.run(api_main.websocket_market_stream(ws))
        self.assertFalse(ws.accepted)
        self.assertFalse(fake_mb.started)
        self.assertEqual(fake_mb.registered, [])
        self.assertEqual(ws.closed_calls[0][0], status.WS_1008_POLICY_VIOLATION)


class TestWebSocketSecurityOrdering(BaseB5WebSocketSecurityTest):
    def test_11_12_13_invalid_origin_skips_accept_register_and_broadcaster(self):
        fake_mb = _FakeBroadcaster()
        ws = _MockWebSocket(headers=[
            ("x-api-key", "test_trading_key_123"),
            ("origin", "https://evil.example.com"),
        ])
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "ALLOWED_ORIGINS": "https://app.example.com"}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
        ):
            asyncio.run(api_main.websocket_market_stream(ws))

        self.assertFalse(ws.accepted)
        self.assertEqual(fake_mb.registered, [])
        self.assertFalse(fake_mb.started)
        self.assertEqual(api_main._get_ws_active_connections(), 0)
        self.assertEqual(ws.closed_calls[0][0], status.WS_1008_POLICY_VIOLATION)

    def test_14_invalid_trading_key_does_not_register_client(self):
        fake_mb = _FakeBroadcaster()
        ws = _MockWebSocket(headers=[
            ("x-api-key", "wrong_key"),
            ("origin", "https://app.example.com"),
        ])
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "ALLOWED_ORIGINS": "https://app.example.com"}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
        ):
            asyncio.run(api_main.websocket_market_stream(ws))

        self.assertFalse(ws.accepted)
        self.assertEqual(fake_mb.registered, [])
        self.assertFalse(fake_mb.started)

    def test_15_no_secret_or_server_config_state_exposed_in_failure_reason(self):
        for env_vals in (
            {"RADAR_API_KEY": "", "ALLOWED_ORIGINS": "https://app.example.com"},
            {"RADAR_API_KEY": "secret_server_key_999", "ALLOWED_ORIGINS": "https://app.example.com"},
        ):
            ws = _MockWebSocket(headers=[("x-api-key", "bad_key")])
            with patch.dict(os.environ, env_vals, clear=False):
                asyncio.run(api_main.websocket_market_stream(ws))
            code, reason = ws.closed_calls[0]
            self.assertEqual(code, status.WS_1008_POLICY_VIOLATION)
            self.assertNotIn("secret_server_key_999", reason)
            self.assertNotIn("RADAR_API_KEY", reason)
            self.assertNotIn("configured", reason.lower())


class TestWebSocketMessageSizeLimit(BaseB5WebSocketSecurityTest):
    def test_16_valid_message_below_limit_processed(self):
        fake_mb = _FakeBroadcaster()
        ws = _MockWebSocket(
            headers=[("x-api-key", "test_trading_key_123")],
            incoming_messages=[json.dumps({"action": "ping"})],
        )
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "WS_MAX_MESSAGE_BYTES": "2048"}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
            patch.object(api_main, "_maybe_start_freshness_telemetry", new=AsyncMock(return_value=False)),
        ):
            asyncio.run(api_main.websocket_market_stream(ws))
        self.assertTrue(any(m.get("event_type") == "pong" for m in ws.sent_json))

    def test_17_message_exactly_at_byte_limit_processed(self):
        fake_mb = _FakeBroadcaster()
        prefix = '{"action":"ping","pad":"'
        suffix = '"}'
        pad_len = 1024 - len(prefix) - len(suffix)
        exact_msg = prefix + ("a" * pad_len) + suffix
        self.assertEqual(len(exact_msg.encode("utf-8")), 1024)

        ws = _MockWebSocket(
            headers=[("x-api-key", "test_trading_key_123")],
            incoming_messages=[exact_msg],
        )
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "WS_MAX_MESSAGE_BYTES": "1024"}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
            patch.object(api_main, "_maybe_start_freshness_telemetry", new=AsyncMock(return_value=False)),
        ):
            asyncio.run(api_main.websocket_market_stream(ws))
        self.assertTrue(any(m.get("event_type") == "pong" for m in ws.sent_json))

    def test_18_message_exceeding_limit_rejected_before_json_loads(self):
        fake_mb = _FakeBroadcaster()
        oversized = '{"action":"ping","pad":"' + ("x" * 1100) + '"}'
        ws = _MockWebSocket(
            headers=[("x-api-key", "test_trading_key_123")],
            incoming_messages=[oversized],
        )
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "WS_MAX_MESSAGE_BYTES": "1024"}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
            patch.object(api_main, "_maybe_start_freshness_telemetry", new=AsyncMock(return_value=False)),
            patch("api.main.json.loads", side_effect=AssertionError("json.loads must not run on oversized payload")),
        ):
            asyncio.run(api_main.websocket_market_stream(ws))
        self.assertEqual(ws.closed_calls[0][0], status.WS_1009_MESSAGE_TOO_BIG)

    def test_19_utf8_multibyte_counted_in_bytes_not_chars(self):
        fake_mb = _FakeBroadcaster()
        # 400 chars of '€' (3 UTF-8 bytes each = 1200 bytes > 1024 byte limit)
        multi = '{"action":"ping","pad":"' + ("€" * 400) + '"}'
        self.assertLess(len(multi), 1024)
        self.assertGreater(len(multi.encode("utf-8")), 1024)

        ws = _MockWebSocket(
            headers=[("x-api-key", "test_trading_key_123")],
            incoming_messages=[multi],
        )
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "WS_MAX_MESSAGE_BYTES": "1024"}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
            patch.object(api_main, "_maybe_start_freshness_telemetry", new=AsyncMock(return_value=False)),
        ):
            asyncio.run(api_main.websocket_market_stream(ws))
        self.assertEqual(ws.closed_calls[0][0], status.WS_1009_MESSAGE_TOO_BIG)

    def test_20_invalid_or_out_of_range_limit_config_falls_back_to_default(self):
        for bad_val in ("", "not_an_int", "0", "-500", "128", "1023", "1048577", "99999999"):
            with patch.dict(os.environ, {"WS_MAX_MESSAGE_BYTES": bad_val}):
                self.assertEqual(api_main._get_ws_max_message_bytes(), 16384)

    def test_21_oversized_rejection_unregisters_client_and_releases_slot(self):
        fake_mb = _FakeBroadcaster()
        oversized = "a" * 2048
        ws = _MockWebSocket(
            headers=[("x-api-key", "test_trading_key_123")],
            incoming_messages=[oversized],
        )
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "WS_MAX_MESSAGE_BYTES": "1024"}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
            patch.object(api_main, "_maybe_start_freshness_telemetry", new=AsyncMock(return_value=False)),
        ):
            asyncio.run(api_main.websocket_market_stream(ws))
        self.assertEqual(len(fake_mb.registered), 1)
        self.assertEqual(fake_mb.unregistered, fake_mb.registered)
        self.assertEqual(api_main._get_ws_active_connections(), 0)


class TestWebSocketConcurrentConnectionLimit(BaseB5WebSocketSecurityTest):
    def test_22_23_24_cap_enforced_and_rejected_does_not_start_broadcaster(self):
        fake_mb = _FakeBroadcaster()
        with patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "WS_MAX_CONNECTIONS": "1"}):
            self.assertTrue(api_main._try_reserve_ws_connection_slot())
            self.assertEqual(api_main._get_ws_active_connections(), 1)

            ws = _MockWebSocket(headers=[("x-api-key", "test_trading_key_123")])
            with patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb):
                asyncio.run(api_main.websocket_market_stream(ws))

            self.assertFalse(ws.accepted)
            self.assertFalse(fake_mb.started)
            self.assertEqual(ws.closed_calls[0][0], status.WS_1013_TRY_AGAIN_LATER)
            api_main._release_ws_connection_slot()
            self.assertEqual(api_main._get_ws_active_connections(), 0)

    def test_25_disconnect_releases_slot(self):
        fake_mb = _FakeBroadcaster()
        ws = _MockWebSocket(headers=[("x-api-key", "test_trading_key_123")])
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "WS_MAX_CONNECTIONS": "2"}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
            patch.object(api_main, "_maybe_start_freshness_telemetry", new=AsyncMock(return_value=False)),
        ):
            asyncio.run(api_main.websocket_market_stream(ws))
        self.assertEqual(api_main._get_ws_active_connections(), 0)

    def test_26_exceptional_exit_releases_slot(self):
        fake_mb = _FakeBroadcaster()
        ws = _MockWebSocket(
            headers=[("x-api-key", "test_trading_key_123")],
            accept_exc=RuntimeError("accept failed"),
        )
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "WS_MAX_CONNECTIONS": "2"}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
        ):
            with self.assertRaises(RuntimeError):
                asyncio.run(api_main.websocket_market_stream(ws))
        self.assertEqual(api_main._get_ws_active_connections(), 0)

    def test_27_cancellation_releases_slot(self):
        fake_mb = _FakeBroadcaster()

        async def _run():
            ws = _MockWebSocket(
                headers=[("x-api-key", "test_trading_key_123")],
                incoming_messages=[asyncio.CancelledError()],
            )
            await api_main.websocket_market_stream(ws)

        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "WS_MAX_CONNECTIONS": "2"}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
            patch.object(api_main, "_maybe_start_freshness_telemetry", new=AsyncMock(return_value=False)),
        ):
            asyncio.run(_run())
        self.assertEqual(api_main._get_ws_active_connections(), 0)

    def test_28_failed_client_registration_releases_slot(self):
        fake_mb = _FakeBroadcaster(fail_register=True)
        ws = _MockWebSocket(headers=[("x-api-key", "test_trading_key_123")])
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "WS_MAX_CONNECTIONS": "2"}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
            patch.object(api_main, "_maybe_start_freshness_telemetry", new=AsyncMock(return_value=False)),
        ):
            with self.assertRaises(RuntimeError):
                asyncio.run(api_main.websocket_market_stream(ws))
        self.assertEqual(api_main._get_ws_active_connections(), 0)

    def test_29_released_slot_permits_later_new_connection(self):
        fake_mb = _FakeBroadcaster()
        with (
            patch.dict(os.environ, {"RADAR_API_KEY": "test_trading_key_123", "WS_MAX_CONNECTIONS": "1"}),
            patch("market.stream_manager.MarketBroadcaster.get_instance", return_value=fake_mb),
            patch.object(api_main, "_maybe_start_freshness_telemetry", new=AsyncMock(return_value=False)),
        ):
            ws1 = _MockWebSocket(headers=[("x-api-key", "test_trading_key_123")])
            asyncio.run(api_main.websocket_market_stream(ws1))
            self.assertTrue(ws1.accepted)
            self.assertEqual(api_main._get_ws_active_connections(), 0)

            ws2 = _MockWebSocket(headers=[("x-api-key", "test_trading_key_123")])
            asyncio.run(api_main.websocket_market_stream(ws2))
            self.assertTrue(ws2.accepted)
            self.assertEqual(api_main._get_ws_active_connections(), 0)

    def test_30_concurrent_reservation_cannot_exceed_limit(self):
        successes = 0
        lock = threading.Lock()
        barrier = threading.Barrier(20)

        def _worker():
            nonlocal successes
            barrier.wait()
            if api_main._try_reserve_ws_connection_slot():
                with lock:
                    successes += 1

        with patch.dict(os.environ, {"WS_MAX_CONNECTIONS": "5"}):
            threads = [threading.Thread(target=_worker) for _ in range(20)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(successes, 5)
        self.assertEqual(api_main._get_ws_active_connections(), 5)

    def test_31_counter_never_negative_and_no_double_release(self):
        api_main._release_ws_connection_slot()
        api_main._release_ws_connection_slot()
        self.assertEqual(api_main._get_ws_active_connections(), 0)
        with patch.dict(os.environ, {"WS_MAX_CONNECTIONS": "bad"}):
            self.assertEqual(api_main._get_ws_max_connections(), 100)


@pytest.mark.parametrize(
    "raw_value,expected",
    [
        (None, 16384),
        ("16384", 16384),
        ("1024", 1024),
        ("1048576", 1048576),
        ("1023", 16384),
        ("1048577", 16384),
        ("0", 16384),
        ("-1", 16384),
        ("not-an-int", 16384),
        ("", 16384),
    ],
)
def test_ws_max_message_bytes_boundary_matrix(monkeypatch, raw_value, expected):
    if raw_value is None:
        monkeypatch.delenv("WS_MAX_MESSAGE_BYTES", raising=False)
    else:
        monkeypatch.setenv("WS_MAX_MESSAGE_BYTES", raw_value)
    assert api_main._get_ws_max_message_bytes() == expected


@pytest.mark.parametrize(
    "raw_value,expected",
    [
        (None, 100),
        ("100", 100),
        ("1", 1),
        ("10000", 10000),
        ("0", 100),
        ("10001", 100),
        ("-5", 100),
        ("not-an-int", 100),
        ("", 100),
    ],
)
def test_ws_max_connections_boundary_matrix(monkeypatch, raw_value, expected):
    if raw_value is None:
        monkeypatch.delenv("WS_MAX_CONNECTIONS", raising=False)
    else:
        monkeypatch.setenv("WS_MAX_CONNECTIONS", raw_value)
    assert api_main._get_ws_max_connections() == expected

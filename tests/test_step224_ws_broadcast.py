"""
RAHUUL_RADAR — STEP 224-C: Automated Backend Tests for WebSocket & MarketBroadcaster
=====================================================================================
Comprehensive unit and integration test suite covering:
1. WebSocket endpoint availability (/api/v1/ws and /ws/v1).
2. Authentication (Category 4 trading key, admin token rejection, duplicate headers, query param rejection).
3. Message protocol (ping/pong, subscribe/unsubscribe, malformed payload validation).
4. MarketBroadcaster (multi-client routing, upstream deduplication, queue overflow, slow-client isolation).
5. Lifecycle & integration (disconnect cleanup, task cancellation, upstream unsubscribe, REST status compatibility).
"""

import os
import sys
import json
import time
import asyncio
import datetime
import threading
import unittest
from typing import List, Dict, Any, Optional

# Ensure repository root is on sys.path
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from starlette.websockets import WebSocket
from api.main import (
    app,
    v1_router,
    _validate_ws_trading_auth,
    websocket_market_stream,
    get_stream_status,
)
from market.stream_manager import MarketBroadcaster, MarketStreamManager
from market.paytm_websocket import PaytmLiveBroadcast


TEST_TRADING_KEY = "test_trading_api_key_step224_xyz"
TEST_ADMIN_TOKEN = "test_admin_token_step224_abc"


def _make_ws(
    headers: List[tuple],
    query: bytes = b"",
    path: str = "/ws/v1",
    rx_fn=None,
    tx_fn=None,
) -> WebSocket:
    """Helper to instantiate an isolated in-memory Starlette WebSocket instance."""
    async def default_rx():
        return {"type": "websocket.disconnect"}

    async def default_tx(msg):
        pass

    scope = {
        "type": "websocket",
        "headers": headers,
        "query_string": query,
        "path": path,
    }
    return WebSocket(scope, receive=rx_fn or default_rx, send=tx_fn or default_tx)


class TestStep224CWebSocketBroadcast(unittest.IsolatedAsyncioTestCase):
    """Automated backend test suite for STEP 224-A & STEP 224-B."""

    def setUp(self):
        # Configure isolated test environment secrets
        self._orig_trading_key = os.environ.get("RADAR_API_KEY")
        self._orig_admin_token = os.environ.get("RADAR_ADMIN_TOKEN")
        os.environ["RADAR_API_KEY"] = TEST_TRADING_KEY
        os.environ["RADAR_ADMIN_TOKEN"] = TEST_ADMIN_TOKEN

        # Upstream spy mocks for PaytmLiveBroadcast
        self._pb = PaytmLiveBroadcast.get_instance()
        self._orig_pb_sub = self._pb.subscribe
        self._orig_pb_unsub = self._pb.unsubscribe
        self.upstream_subscribed: List[str] = []
        self.upstream_unsubscribed: List[str] = []

        self._pb.subscribe = lambda sids: self.upstream_subscribed.extend(sids)
        self._pb.unsubscribe = lambda sids: self.upstream_unsubscribed.extend(sids)

        MarketBroadcaster.reset_for_testing()

    def tearDown(self):
        # Restore environment variables
        if self._orig_trading_key is not None:
            os.environ["RADAR_API_KEY"] = self._orig_trading_key
        else:
            os.environ.pop("RADAR_API_KEY", None)

        if self._orig_admin_token is not None:
            os.environ["RADAR_ADMIN_TOKEN"] = self._orig_admin_token
        else:
            os.environ.pop("RADAR_ADMIN_TOKEN", None)

        # Restore PaytmLiveBroadcast methods
        self._pb.subscribe = self._orig_pb_sub
        self._pb.unsubscribe = self._orig_pb_unsub

        MarketBroadcaster.reset_for_testing()

    # ═════════════════════════════════════════════════════════════════════════
    # 1. Endpoint Availability & Routing Tests
    # ═════════════════════════════════════════════════════════════════════════

    def test_01_endpoint_registered_on_versioned_router(self):
        """1.1 Verify /api/v1/ws is registered under v1_router."""
        router_paths = [r.path for r in v1_router.routes if hasattr(r, "path")]
        self.assertIn("/api/v1/ws", router_paths, "v1_router must contain /api/v1/ws")

    def test_02_endpoint_registered_on_root_app(self):
        """1.2 Verify /ws/v1 is registered on the root FastAPI app."""
        app_paths = [r.path for r in app.routes if hasattr(r, "path")]
        self.assertIn("/ws/v1", app_paths, "Root FastAPI app must contain /ws/v1")

    def test_03_both_routes_invoke_identical_handler(self):
        """1.3 Verify both route definitions point to the identical websocket_market_stream handler."""
        ws_route_root = next((r for r in app.routes if getattr(r, "path", None) == "/ws/v1"), None)
        ws_route_v1 = next((r for r in v1_router.routes if getattr(r, "path", None) == "/api/v1/ws"), None)

        self.assertIsNotNone(ws_route_root)
        self.assertIsNotNone(ws_route_v1)
        self.assertEqual(ws_route_root.endpoint, websocket_market_stream)
        self.assertEqual(ws_route_v1.endpoint, websocket_market_stream)

    # ═════════════════════════════════════════════════════════════════════════
    # 2. Authentication & Authorization Security Tests
    # ═════════════════════════════════════════════════════════════════════════

    def test_04_auth_valid_x_api_key(self):
        """2.1 Valid X-Api-Key authorizes connection."""
        ws = _make_ws([(b"x-api-key", TEST_TRADING_KEY.encode("utf-8"))])
        self.assertTrue(_validate_ws_trading_auth(ws))

    def test_05_auth_valid_authorization_bearer(self):
        """2.2 Valid Authorization Bearer trading key authorizes connection."""
        ws = _make_ws([(b"authorization", f"Bearer {TEST_TRADING_KEY}".encode("utf-8"))])
        self.assertTrue(_validate_ws_trading_auth(ws))

    def test_06_auth_missing_credentials_rejected(self):
        """2.3 Missing credentials fail closed."""
        ws = _make_ws([])
        self.assertFalse(_validate_ws_trading_auth(ws))

    def test_07_auth_invalid_trading_key_rejected(self):
        """2.4 Invalid trading key fails closed."""
        ws = _make_ws([(b"x-api-key", b"invalid_secret_key_123")])
        self.assertFalse(_validate_ws_trading_auth(ws))

    def test_08_auth_admin_token_header_rejected(self):
        """2.5 Admin token in X-Admin-Token is strictly rejected."""
        ws = _make_ws([(b"x-admin-token", TEST_ADMIN_TOKEN.encode("utf-8"))])
        self.assertFalse(_validate_ws_trading_auth(ws), "Admin token must never authorize WebSocket streaming")

    def test_09_auth_admin_token_in_bearer_rejected(self):
        """2.6 Admin token supplied in Bearer header is strictly rejected."""
        ws = _make_ws([(b"authorization", f"Bearer {TEST_ADMIN_TOKEN}".encode("utf-8"))])
        self.assertFalse(_validate_ws_trading_auth(ws), "Admin token in Bearer must be rejected")

    def test_10_auth_duplicate_headers_rejected(self):
        """2.7 Duplicate authentication headers fail closed to prevent pollution attacks."""
        ws_dup_api = _make_ws([
            (b"x-api-key", TEST_TRADING_KEY.encode("utf-8")),
            (b"x-api-key", TEST_TRADING_KEY.encode("utf-8")),
        ])
        self.assertFalse(_validate_ws_trading_auth(ws_dup_api))

        ws_dup_auth = _make_ws([
            (b"authorization", f"Bearer {TEST_TRADING_KEY}".encode("utf-8")),
            (b"authorization", f"Bearer {TEST_TRADING_KEY}".encode("utf-8")),
        ])
        self.assertFalse(_validate_ws_trading_auth(ws_dup_auth))

        ws_dup_admin = _make_ws([
            (b"x-api-key", TEST_TRADING_KEY.encode("utf-8")),
            (b"x-admin-token", TEST_ADMIN_TOKEN.encode("utf-8")),
            (b"x-admin-token", TEST_ADMIN_TOKEN.encode("utf-8")),
        ])
        self.assertFalse(_validate_ws_trading_auth(ws_dup_admin))

    def test_11_auth_query_parameter_credentials_rejected(self):
        """2.8 Credentials passed in query parameters are strictly ignored and rejected."""
        ws = _make_ws(
            headers=[],
            query=f"token={TEST_TRADING_KEY}&api_key={TEST_TRADING_KEY}".encode("utf-8"),
        )
        self.assertFalse(_validate_ws_trading_auth(ws), "Query parameter auth must be rejected")

    async def test_12_unauthenticated_connection_closes_1008_without_registering(self):
        """2.9 Unauthenticated connection closes with code 1008 and never registers with Broadcaster."""
        close_events = []
        broadcaster = MarketBroadcaster.get_instance()
        initial_clients = broadcaster.active_client_count

        async def rx():
            return {"type": "websocket.connect"}

        async def tx(msg):
            if msg["type"] == "websocket.close":
                close_events.append(msg)

        ws = _make_ws([], rx_fn=rx, tx_fn=tx)
        await websocket_market_stream(ws)

        self.assertEqual(len(close_events), 1)
        self.assertEqual(close_events[0].get("code"), 1008)
        self.assertEqual(broadcaster.active_client_count, initial_clients)

    # ═════════════════════════════════════════════════════════════════════════
    # 3. Message Protocol & Input Validation Tests
    # ═════════════════════════════════════════════════════════════════════════

    async def test_13_message_protocol_ping_pong(self):
        """3.1 Client ping returns formatted pong with ISO timestamp."""
        outbound: List[Dict[str, Any]] = []
        step = 0

        async def rx():
            nonlocal step
            if step == 0:
                step += 1
                return {"type": "websocket.connect"}
            elif step == 1:
                step += 1
                return {"type": "websocket.receive", "text": json.dumps({"action": "ping"})}
            await asyncio.sleep(0.02)
            return {"type": "websocket.disconnect", "code": 1000}

        async def tx(msg):
            if msg["type"] == "websocket.send":
                outbound.append(json.loads(msg["text"]))

        ws = _make_ws(
            [(b"x-api-key", TEST_TRADING_KEY.encode("utf-8"))],
            rx_fn=rx,
            tx_fn=tx,
        )
        await websocket_market_stream(ws)

        pong_frame = next((f for f in outbound if f.get("event_type") == "pong"), None)
        self.assertIsNotNone(pong_frame)
        self.assertIn("timestamp", pong_frame)

    async def test_14_message_protocol_subscribe_and_unsubscribe(self):
        """3.2 Client subscribe and unsubscribe actions return confirmations."""
        outbound: List[Dict[str, Any]] = []
        step = 0

        async def rx():
            nonlocal step
            if step == 0:
                step += 1
                return {"type": "websocket.connect"}
            elif step == 1:
                step += 1
                return {"type": "websocket.receive", "text": json.dumps({"action": "subscribe", "topics": ["1333", "2885"]})}
            elif step == 2:
                step += 1
                return {"type": "websocket.receive", "text": json.dumps({"action": "unsubscribe", "topics": ["2885"]})}
            await asyncio.sleep(0.02)
            return {"type": "websocket.disconnect", "code": 1000}

        async def tx(msg):
            if msg["type"] == "websocket.send":
                outbound.append(json.loads(msg["text"]))

        ws = _make_ws(
            [(b"x-api-key", TEST_TRADING_KEY.encode("utf-8"))],
            rx_fn=rx,
            tx_fn=tx,
        )
        await websocket_market_stream(ws)

        sub_frame = next((f for f in outbound if f.get("event_type") == "subscribed"), None)
        self.assertIsNotNone(sub_frame)
        self.assertIn("1333", sub_frame["topics"])
        self.assertIn("2885", sub_frame["topics"])

        unsub_frame = next((f for f in outbound if f.get("event_type") == "unsubscribed"), None)
        self.assertIsNotNone(unsub_frame)
        self.assertIn("2885", unsub_frame["topics"])

    async def test_15_message_protocol_malformed_inputs(self):
        """3.3 Malformed JSON, non-object payloads, unknown actions, and invalid topics return error frames."""
        outbound: List[Dict[str, Any]] = []
        step = 0

        malformed_inputs = [
            "NOT_JSON_STRING{{{",
            json.dumps(["not", "an", "object"]),
            json.dumps({"action": "unknown_action_xyz"}),
            json.dumps({"action": "subscribe", "topics": 12345}),
            json.dumps({"action": "subscribe", "topics": []}),
        ]

        async def rx():
            nonlocal step
            if step == 0:
                step += 1
                return {"type": "websocket.connect"}
            idx = step - 1
            if idx < len(malformed_inputs):
                step += 1
                return {"type": "websocket.receive", "text": malformed_inputs[idx]}
            await asyncio.sleep(0.02)
            return {"type": "websocket.disconnect", "code": 1000}

        async def tx(msg):
            if msg["type"] == "websocket.send":
                outbound.append(json.loads(msg["text"]))

        ws = _make_ws(
            [(b"x-api-key", TEST_TRADING_KEY.encode("utf-8"))],
            rx_fn=rx,
            tx_fn=tx,
        )
        await websocket_market_stream(ws)

        error_frames = [f for f in outbound if f.get("event_type") == "error"]
        self.assertEqual(len(error_frames), len(malformed_inputs))

    # ═════════════════════════════════════════════════════════════════════════
    # 4. MarketBroadcaster Concurrency & Routing Tests
    # ═════════════════════════════════════════════════════════════════════════

    async def test_16_broadcaster_multi_client_topic_routing(self):
        """4.1 Ticks are dispatched exclusively to matching subscribed clients."""
        loop = asyncio.get_running_loop()
        broadcaster = MarketBroadcaster.get_instance()
        broadcaster.start(loop)

        q1 = await broadcaster.register_client("client_a")
        q2 = await broadcaster.register_client("client_b")

        await broadcaster.subscribe_topics("client_a", ["1333"])
        await broadcaster.subscribe_topics("client_b", ["1594"])

        # Dispatch tick for 1333
        broadcaster.on_broker_tick({"data": [{"security_id": "1333", "last_price": 2500.0, "volume": 1000}]})

        # Client A receives; Client B does not
        item_a = await asyncio.wait_for(q1.get(), timeout=1.0)
        self.assertEqual(item_a["data"]["security_id"], "1333")
        self.assertEqual(item_a["data"]["last_price"], 2500.0)
        self.assertTrue(q2.empty())

        await broadcaster.stop()

    async def test_17_broadcaster_upstream_deduplication(self):
        """4.2 Multiple clients subscribing to identical symbols trigger only 1 upstream subscription."""
        loop = asyncio.get_running_loop()
        broadcaster = MarketBroadcaster.get_instance()
        broadcaster.start(loop)

        await broadcaster.register_client("c1")
        await broadcaster.register_client("c2")

        await broadcaster.subscribe_topics("c1", ["1333"])
        self.assertEqual(self.upstream_subscribed.count("1333"), 1)

        # Client 2 subscribes to 1333; upstream count must NOT increase
        await broadcaster.subscribe_topics("c2", ["1333"])
        self.assertEqual(self.upstream_subscribed.count("1333"), 1)

        await broadcaster.stop()

    async def test_18_broadcaster_shared_subscriptions_remain_active(self):
        """4.3 Disconnecting 1 client does not release upstream symbol if another client is subscribed."""
        loop = asyncio.get_running_loop()
        broadcaster = MarketBroadcaster.get_instance()
        broadcaster.start(loop)

        await broadcaster.register_client("c1")
        await broadcaster.register_client("c2")

        await broadcaster.subscribe_topics("c1", ["1333", "2885"])
        await broadcaster.subscribe_topics("c2", ["1333"])

        # Unregister c1: 2885 should be unsubscribed; 1333 should NOT be unsubscribed
        await broadcaster.unregister_client("c1")
        self.assertIn("2885", self.upstream_unsubscribed)
        self.assertNotIn("1333", self.upstream_unsubscribed)

        # Unregister c2: now 1333 should be unsubscribed
        await broadcaster.unregister_client("c2")
        self.assertIn("1333", self.upstream_unsubscribed)

        await broadcaster.stop()

    async def test_19_broadcaster_queue_overflow_drops_oldest_without_blocking_thread(self):
        """4.4 Thread-to-async bridge drops oldest ticks when queue capacity is reached without blocking thread."""
        loop = asyncio.get_running_loop()
        small_broadcaster = MarketBroadcaster(ingress_queue_size=4)
        small_broadcaster.start(loop)

        def worker_thread():
            for i in range(25):
                small_broadcaster.on_broker_tick({"data": [{"security_id": "TEST", "last_price": float(i)}]})

        t = threading.Thread(target=worker_thread)
        t.start()
        t.join(timeout=1.0)

        self.assertFalse(t.is_alive(), "Worker thread must finish without blocking")
        await asyncio.sleep(0.05)

        stats = small_broadcaster.get_stats()
        self.assertGreater(stats["ingress_dropped"], 0)
        await small_broadcaster.stop()

    async def test_20_broadcaster_slow_client_isolation(self):
        """4.5 Slow client with full queue drops oldest event without impacting fast client."""
        loop = asyncio.get_running_loop()
        broadcaster = MarketBroadcaster.get_instance()
        broadcaster.start(loop)

        fast_q = await broadcaster.register_client("fast_c", queue_size=50)
        slow_q = await broadcaster.register_client("slow_c", queue_size=2)

        await broadcaster.subscribe_topics("fast_c", ["TICK"])
        await broadcaster.subscribe_topics("slow_c", ["TICK"])

        for i in range(10):
            broadcaster.on_broker_tick({"data": [{"security_id": "TICK", "last_price": float(i)}]})

        await asyncio.sleep(0.1)

        self.assertEqual(fast_q.qsize(), 10, "Fast client must receive all 10 ticks")
        self.assertEqual(slow_q.qsize(), 2, "Slow client must be bounded at capacity 2")

        await broadcaster.stop()

    async def test_21_broadcaster_callback_lifecycle_and_idempotency(self):
        """4.6 Callback registration with PaytmLiveBroadcast is idempotent and cleanly removed on stop."""
        loop = asyncio.get_running_loop()
        broadcaster = MarketBroadcaster.get_instance()

        broadcaster.start(loop)
        broadcaster.start(loop)  # Repeated start must be no-op

        count = self._pb.callbacks.count(broadcaster.on_broker_tick)
        self.assertEqual(count, 1, "Callback must be registered exactly once")

        await broadcaster.stop()
        self.assertNotIn(broadcaster.on_broker_tick, self._pb.callbacks)
        self.assertFalse(broadcaster.is_running)
        self.assertIsNone(broadcaster._worker_task)

    async def test_22_broadcaster_system_status_broadcast(self):
        """4.7 Broker status event broadcasts to all connected clients."""
        loop = asyncio.get_running_loop()
        broadcaster = MarketBroadcaster.get_instance()
        broadcaster.start(loop)

        q1 = await broadcaster.register_client("client_1")
        q2 = await broadcaster.register_client("client_2")

        broadcaster.on_broker_tick({
            "event_type": "broker_status",
            "data": {"status": "DISCONNECTED", "broker": "paytm"}
        })

        event1 = await asyncio.wait_for(q1.get(), timeout=1.0)
        event2 = await asyncio.wait_for(q2.get(), timeout=1.0)

        self.assertEqual(event1["event_type"], "broker_status")
        self.assertEqual(event1["data"]["status"], "DISCONNECTED")
        self.assertEqual(event2["event_type"], "broker_status")
        self.assertEqual(event2["data"]["status"], "DISCONNECTED")

        await broadcaster.stop()

    # ═════════════════════════════════════════════════════════════════════════
    # 5. Lifecycle & Integration Regression Tests
    # ═════════════════════════════════════════════════════════════════════════

    async def test_23_client_disconnect_cleanup_releases_upstream_subscription(self):
        """5.1 Socket disconnect cleans up client session and releases upstream broker subscription."""
        broadcaster = MarketBroadcaster.get_instance()
        initial_clients = broadcaster.active_client_count

        step = 0
        async def rx():
            nonlocal step
            if step == 0:
                step += 1
                return {"type": "websocket.connect"}
            elif step == 1:
                step += 1
                return {"type": "websocket.receive", "text": json.dumps({"action": "subscribe", "topics": ["4444"]})}
            await asyncio.sleep(0.02)
            return {"type": "websocket.disconnect", "code": 1000}

        async def tx(msg):
            pass

        ws = _make_ws([(b"x-api-key", TEST_TRADING_KEY.encode("utf-8"))], rx_fn=rx, tx_fn=tx)
        await websocket_market_stream(ws)

        # Disconnect must have returned client count to initial and unsubscribed 4444
        self.assertEqual(broadcaster.active_client_count, initial_clients)
        self.assertIn("4444", self.upstream_unsubscribed)

    async def test_24_stream_status_rest_endpoint_regression(self):
        """5.2 GET /stream/status REST endpoint remains fully operational with all telemetry keys."""
        resp = await get_stream_status()
        self.assertIsInstance(resp, dict)
        self.assertEqual(resp.get("status"), "ok")
        self.assertIn("connected", resp)
        self.assertIn("broker", resp)
        self.assertIn("subscribedSymbols", resp)
        self.assertIn("subscribedCount", resp)
        self.assertIn("uptime", resp)
        self.assertIn("lastHeartbeat", resp)
        self.assertIn("latency", resp)
        self.assertIn("reconnectCount", resp)
        self.assertIn("broadcasterRunning", resp)
        self.assertIn("activeClients", resp)


if __name__ == "__main__":
    unittest.main()

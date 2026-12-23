import asyncio
import json
import os
import struct
import time
import unittest
from unittest.mock import MagicMock, patch

import api.main as api_main
from market.market_data_manager import MarketDataManager
from market.paytm_websocket import PaytmLiveBroadcast


def _asgi_get(path: str, headers=None):
    hdrs = [(b"host", b"testserver")]
    for k, v in (headers or {}).items():
        hdrs.append((k.lower().encode("ascii"), v.encode("ascii")))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": hdrs,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    done = asyncio.Event()
    sent = False
    status_code = 500
    chunks = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(msg):
        nonlocal status_code
        if msg["type"] == "http.response.start":
            status_code = msg["status"]
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))
            if not msg.get("more_body", False):
                done.set()

    async def _run():
        try:
            await api_main.app(scope, receive, send)
        finally:
            done.set()

    asyncio.run(_run())
    return status_code, b"".join(chunks).decode("utf-8")


class TestStage13LWSTelemetry(unittest.TestCase):
    def setUp(self):
        PaytmLiveBroadcast._instance = None

    def tearDown(self):
        PaytmLiveBroadcast._instance = None

    def test_01_to_09_metrics_lifecycle_distinctions_and_sanitization(self):
        ws_client = PaytmLiveBroadcast(stale_timeout=15.0)
        ws_client.ws = MagicMock()

        # 1. Socket open updates connection & open timestamp
        ws_client._on_open(ws_client.ws)
        d1 = ws_client.get_diagnostics()
        self.assertTrue(d1["websocket_connected"])
        self.assertIsNotNone(d1["last_open_timestamp"])
        first_open_ts = d1["last_open_timestamp"]

        # 2 & 3. Valid numeric subscription updates request metrics; invalid IDs excluded
        ws_client.subscribe(["", "   ", "BSE:500325", "RELIANCE 1"])
        d_invalid = ws_client.get_diagnostics()
        self.assertEqual(d_invalid["active_subscription_count"], 0)
        self.assertEqual(d_invalid["subscription_request_count"], 0)

        ws_client.subscribe(["2885", "1594", "2885"])
        d_sub = ws_client.get_diagnostics()
        self.assertEqual(d_sub["active_subscription_count"], 2)
        self.assertEqual(d_sub["subscription_request_count"], 1)
        self.assertIsNotNone(d_sub["last_subscription_timestamp"])

        # 4. Pong updates pong timestamp ONLY (not frames or market ticks)
        ws_client._on_pong(ws_client.ws, b"")
        d_pong = ws_client.get_diagnostics()
        self.assertIsNotNone(d_pong["last_pong_timestamp"])
        self.assertEqual(d_pong["frames_received_total"], 0)
        self.assertEqual(d_pong["market_ticks_received_total"], 0)

        # 5. Invalid frames increment frames_received_total, NOT market_ticks_received_total
        ws_client._on_message(ws_client.ws, "not-json")
        ws_client._on_message(ws_client.ws, json.dumps({"data": [{"security_id": "2885", "ltp": -5}]}))
        ws_client._on_message(ws_client.ws, b"\x99\x00\x01")
        d_bad = ws_client.get_diagnostics()
        self.assertEqual(d_bad["frames_received_total"], 3)
        self.assertEqual(d_bad["market_ticks_received_total"], 0)
        self.assertIsNone(d_bad["last_tick_source"])

        # 6 & 7. Valid decoded market ticks increment counter & advance timestamps
        ws_client._on_message(
            ws_client.ws,
            json.dumps({"data": [{"security_id": "2885", "ltp": 2510.25, "timestamp": 1700000001}]}),
        )
        t1 = ws_client.get_diagnostics()["last_market_tick_timestamp"]
        time.sleep(0.01)
        ws_client._on_message(
            ws_client.ws,
            json.dumps({"data": [{"security_id": "2885", "ltp": 2512.50, "timestamp": 1700000002}]}),
        )
        d_tick = ws_client.get_diagnostics()
        self.assertEqual(d_tick["frames_received_total"], 5)
        self.assertEqual(d_tick["market_ticks_received_total"], 2)
        self.assertEqual(d_tick["last_tick_source"], "PAYTM_WEBSOCKET")
        self.assertIsNotNone(d_tick["last_market_tick_age_seconds"])
        self.assertGreater(d_tick["last_market_tick_timestamp"], t1)

        # 8. Disconnect sanitizes JWT/Bearer secrets in last_disconnect_reason
        ws_client._on_error(
            ws_client.ws,
            "Handshake failed url=wss://host?x_jwt_token=SECRET_JWT_123 Bearer SECRET_HDR",
        )
        d_err = ws_client.get_diagnostics()
        self.assertFalse(d_err["websocket_connected"])
        self.assertNotIn("SECRET_JWT_123", d_err["last_disconnect_reason"])
        self.assertNotIn("SECRET_HDR", d_err["last_disconnect_reason"])
        self.assertIn("<REDACTED>", d_err["last_disconnect_reason"])

        # 9. Reconnect resets connection state & advances open timestamp
        time.sleep(0.01)
        ws_client._on_open(ws_client.ws)
        d_reopen = ws_client.get_diagnostics()
        self.assertTrue(d_reopen["websocket_connected"])
        self.assertGreater(d_reopen["last_open_timestamp"], first_open_ts)

    def test_10_yahoo_fallback_does_not_increment_paytm_tick_count(self):
        ws_client = PaytmLiveBroadcast.get_instance()
        mdm = MarketDataManager.__new__(MarketDataManager)
        mdm.market_provider = "paytm"
        mdm.paytm = None
        mdm.angel = None
        mdm.dhan = None
        mdm.yahoo = MagicMock()
        mdm.yahoo.get_last_price.return_value = 1525.0

        price = mdm.get_last_price("INFY.NS")
        self.assertEqual(price, 1525.0)
        self.assertEqual(ws_client.get_diagnostics()["market_ticks_received_total"], 0)

    def test_11_12_telemetry_requires_auth_and_exposes_no_secrets(self):
        with patch.dict(os.environ, {"RADAR_API_KEY": "TEST_STAGE13L_KEY", "ENFORCE_API_AUTH": "true"}):
            # Unauthenticated -> 401
            code_unauth, _ = _asgi_get("/api/v1/telemetry")
            self.assertEqual(code_unauth, 401)

            # Authenticated -> 200 with paytm_websocket diagnostics & zero secrets
            ws_client = PaytmLiveBroadcast.get_instance()
            ws_client.set_token("TOP_SECRET_JWT_VALUE")
            ws_client._on_open(MagicMock())

            code_ok, body_ok = _asgi_get("/api/v1/telemetry", headers={"X-Api-Key": "TEST_STAGE13L_KEY"})
            self.assertEqual(code_ok, 200)
            self.assertNotIn("TOP_SECRET_JWT_VALUE", body_ok)
            self.assertNotIn("TEST_STAGE13L_KEY", body_ok)
            payload = json.loads(body_ok)
            self.assertIn("paytm_websocket", payload)
            ws_diag = payload["paytm_websocket"]
            expected_keys = {
                "websocket_connected",
                "last_open_timestamp",
                "active_subscription_count",
                "subscription_request_count",
                "last_subscription_timestamp",
                "frames_received_total",
                "market_ticks_received_total",
                "last_market_tick_timestamp",
                "last_market_tick_age_seconds",
                "last_pong_timestamp",
                "last_disconnect_reason",
                "last_tick_source",
            }
            self.assertEqual(set(ws_diag.keys()), expected_keys)
            self.assertTrue(ws_diag["websocket_connected"])


if __name__ == "__main__":
    unittest.main()

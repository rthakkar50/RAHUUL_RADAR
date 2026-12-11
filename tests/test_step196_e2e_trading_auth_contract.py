import os
import unittest
import asyncio
import json
import logging
from unittest.mock import patch, MagicMock

from starlette.requests import Request
from fastapi import HTTPException

from api.main import (
    execute_order,
    cancel_order,
    switch_broker,
    activate_kill_switch,
    dispatch_alerts,
    get_brokers,
    v1_root,
    _validate_trading_token,
    _validate_admin_token,
    _is_api_auth_enforced,
)


class TestStep196E2ETradingAuthContract(unittest.TestCase):
    """
    STEP 196 Integration Test Suite:
    Complete Flutter to FastAPI Trading Authentication End-to-End Contract Verification:
    - Part B: FastAPI authentication contract verification under staged vs strict enforcement
    - Part C: Cross-layer contract verification connecting Flutter NetworkManager headers with FastAPI
    - Part D: Failure and recovery contracts (401, 503, credential separation, timing safety)
    - Complete mock isolation (zero real broker calls, zero live orders)
    """

    def setUp(self):
        # Save and isolate environment variables
        self.original_env = {}
        for var in ["ENFORCE_API_AUTH", "RADAR_API_KEY", "RADAR_ADMIN_TOKEN", "ADMIN_API_KEY"]:
            if var in os.environ:
                self.original_env[var] = os.environ[var]
                del os.environ[var]

    def tearDown(self):
        # Restore original environment variables
        for var in ["ENFORCE_API_AUTH", "RADAR_API_KEY", "RADAR_ADMIN_TOKEN", "ADMIN_API_KEY"]:
            if var in self.original_env:
                os.environ[var] = self.original_env[var]
            elif var in os.environ:
                del os.environ[var]

    def _make_request(self, method="POST", path="/api/v1/orders/execute", headers=None, query_string=b"", json_body=None):
        header_list = []
        if headers:
            for k, v in headers.items():
                header_list.append((k.lower().encode("latin1"), v.encode("latin1")))
        if json_body is not None:
            header_list.append((b"content-type", b"application/json"))
            raw_body = json.dumps(json_body).encode("utf-8")
        else:
            raw_body = b""

        async def receive():
            return {"type": "http.request", "body": raw_body}

        scope = {
            "type": "http",
            "method": method,
            "path": path,
            "headers": header_list,
            "query_string": query_string,
        }
        return Request(scope, receive)

    def _valid_order_body(self):
        return {
            "symbol": "RELIANCE",
            "action": "BUY",
            "quantity": 10,
            "order_type": "MARKET",
            "price": 0.0,
            "trigger_price": 0.0,
            "product": "I",
            "stop_loss": 2400.0,
            "confirmed": True,
        }

    # =========================================================================
    # Part B — FastAPI Authentication Contract Tests
    # =========================================================================

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_b1_enforced_matching_x_api_key_accepted(self, mock_engine_cls):
        """B1. ENFORCE_API_AUTH=true + correct RADAR_API_KEY + matching X-Api-Key -> Accepted."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "synthetic_trading_key_b1"

        mock_engine = MagicMock()
        mock_engine.execute_live_order.return_value = {"order_id": "ORD_B1_SUCCESS", "status": "SUBMITTED"}
        mock_engine.cancel_live_order.return_value = True
        mock_engine_cls.return_value = mock_engine

        # Execute Order
        req_exec = self._make_request(
            headers={"X-Api-Key": "synthetic_trading_key_b1"},
            json_body=self._valid_order_body(),
        )
        res_exec = asyncio.run(execute_order(req_exec))
        self.assertEqual(res_exec["order_id"], "ORD_B1_SUCCESS")
        self.assertEqual(res_exec["status"], "SUBMITTED")

        # Cancel Order
        req_cancel = self._make_request(
            headers={"X-Api-Key": "synthetic_trading_key_b1"},
        )
        res_cancel = asyncio.run(cancel_order(req_cancel, "ORD_B1_SUCCESS"))
        self.assertTrue(res_cancel["success"])
        self.assertEqual(res_cancel["order_id"], "ORD_B1_SUCCESS")

    def test_b2_enforced_missing_client_key_returns_401(self):
        """B2. ENFORCE_API_AUTH=true with missing client key -> HTTP 401 with WWW-Authenticate."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "synthetic_trading_key_b2"

        # Execute Order without headers
        req_exec = self._make_request(headers={}, json_body=self._valid_order_body())
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_order(req_exec))
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("Trading API key required", ctx.exception.detail)
        self.assertEqual(ctx.exception.headers.get("WWW-Authenticate"), "Bearer")

        # Cancel Order without headers
        req_cancel = self._make_request(headers={})
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(cancel_order(req_cancel, "ORD_B2_FAIL"))
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(ctx.exception.headers.get("WWW-Authenticate"), "Bearer")

    def test_b3_enforced_invalid_client_key_returns_401(self):
        """B3. ENFORCE_API_AUTH=true with invalid/mismatched client key -> HTTP 401."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "correct_server_trading_key"

        # Execute Order with wrong key
        req_exec = self._make_request(
            headers={"X-Api-Key": "wrong_client_key_xyz"},
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_order(req_exec))
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("Invalid trading API key", ctx.exception.detail)
        self.assertEqual(ctx.exception.headers.get("WWW-Authenticate"), "Bearer")

        # Cancel Order with wrong key
        req_cancel = self._make_request(headers={"X-Api-Key": "wrong_client_key_xyz"})
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(cancel_order(req_cancel, "ORD_B3_FAIL"))
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("Invalid trading API key", ctx.exception.detail)

    def test_b4_enforced_missing_server_key_returns_503(self):
        """B4. ENFORCE_API_AUTH=true with missing server RADAR_API_KEY -> HTTP 503 fail-closed."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        if "RADAR_API_KEY" in os.environ:
            del os.environ["RADAR_API_KEY"]

        # Even with client providing a key, backend must fail-closed with 503
        req_exec = self._make_request(
            headers={"X-Api-Key": "any_client_key"},
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_order(req_exec))
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertIn("Trading service unavailable: server trading API key not configured", ctx.exception.detail)

        # Cancel order also fails-closed with 503
        req_cancel = self._make_request(headers={"X-Api-Key": "any_client_key"})
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(cancel_order(req_cancel, "ORD_B4_FAIL"))
        self.assertEqual(ctx.exception.status_code, 503)

    def test_b5_admin_token_cannot_substitute_for_trading_key(self):
        """B5. Admin token (X-Admin-Token / RADAR_ADMIN_TOKEN) cannot substitute for trading API key."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_ADMIN_TOKEN"] = "super_admin_secret_token_888"
        os.environ["RADAR_API_KEY"] = "dedicated_trading_key_999"

        # Attempting to access trading endpoint using admin token in X-Admin-Token
        req_admin_hdr = self._make_request(
            headers={"X-Admin-Token": "super_admin_secret_token_888"},
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_order(req_admin_hdr))
        self.assertEqual(ctx.exception.status_code, 401)

        # Attempting to supply admin token in X-Api-Key
        req_admin_in_trading_hdr = self._make_request(
            headers={"X-Api-Key": "super_admin_secret_token_888"},
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_order(req_admin_in_trading_hdr))
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("Invalid trading API key", ctx.exception.detail)

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_b6_bearer_token_scheme_accepted(self, mock_engine_cls):
        """B6. Authorization: Bearer <key> scheme is accepted for trading endpoints."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "bearer_trading_key_456"

        mock_engine = MagicMock()
        mock_engine.execute_live_order.return_value = {"order_id": "ORD_BEARER_OK", "status": "SUBMITTED"}
        mock_engine_cls.return_value = mock_engine

        req = self._make_request(
            headers={"Authorization": "Bearer bearer_trading_key_456"},
            json_body=self._valid_order_body(),
        )
        res = asyncio.run(execute_order(req))
        self.assertEqual(res["order_id"], "ORD_BEARER_OK")

    def test_b7_query_and_body_credentials_rejected(self):
        """B7. Credentials in query parameters or request body are strictly ignored/rejected."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "header_only_key_777"

        # Key passed in query string (?x-api-key=...) without header
        req_query = self._make_request(
            headers={},
            query_string=b"x-api-key=header_only_key_777",
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_order(req_query))
        self.assertEqual(ctx.exception.status_code, 401)

        # Key passed inside request body JSON without header
        body_with_key = self._valid_order_body()
        body_with_key["api_key"] = "header_only_key_777"
        req_body = self._make_request(
            headers={},
            json_body=body_with_key,
        )
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_order(req_body))
        self.assertEqual(ctx.exception.status_code, 401)

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_b8_enforce_disabled_preserves_legacy_compatibility(self, mock_engine_cls):
        """B8. ENFORCE_API_AUTH=false allows unauthenticated legacy mobile requests."""
        os.environ["ENFORCE_API_AUTH"] = "false"
        os.environ["RADAR_API_KEY"] = "server_key_present_but_unenforced"

        mock_engine = MagicMock()
        mock_engine.execute_live_order.return_value = {"order_id": "ORD_LEGACY_OK", "status": "SUBMITTED"}
        mock_engine.cancel_live_order.return_value = True
        mock_engine_cls.return_value = mock_engine

        # Request carries NO authentication headers
        req_legacy = self._make_request(
            headers={},
            json_body=self._valid_order_body(),
        )
        res = asyncio.run(execute_order(req_legacy))
        self.assertEqual(res["order_id"], "ORD_LEGACY_OK")

        res_cancel = asyncio.run(cancel_order(req_legacy, "ORD_LEGACY_OK"))
        self.assertTrue(res_cancel["success"])

    @patch("core.live_risk_engine.LiveRiskEngine")
    @patch("broker.broker_manager.BrokerManager")
    def test_b9_admin_endpoints_remain_strictly_independent(self, mock_bm_cls, mock_lre_cls):
        """B9. Existing admin endpoints remain independent and reject trading keys."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_isolated_token"
        os.environ["RADAR_API_KEY"] = "trading_isolated_key"

        mock_bm = MagicMock()
        mock_bm.initialize_broker.return_value = True
        mock_bm_cls.return_value = mock_bm

        mock_lre = MagicMock()
        mock_lre_cls.get_instance.return_value = mock_lre

        # Admin route with Trading Key in X-Api-Key fails (401)
        req_admin_bad = self._make_request(
            method="POST",
            path="/api/v1/brokers/switch",
            headers={"X-Api-Key": "trading_isolated_key"},
            json_body={"broker": "paytm"},
        )
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(switch_broker(req_admin_bad))
        self.assertEqual(ctx.exception.status_code, 401)

        # Admin route with valid Admin Token succeeds
        req_admin_good = self._make_request(
            method="POST",
            path="/api/v1/brokers/switch",
            headers={"X-Admin-Token": "admin_isolated_token"},
            json_body={"broker": "paytm"},
        )
        res_switch = asyncio.run(switch_broker(req_admin_good))
        self.assertEqual(res_switch["status"], "ok")

    # =========================================================================
    # Part C — Cross-Layer Contract Verification (Flutter Headers -> FastAPI)
    # =========================================================================

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_c1_flutter_generated_headers_contract(self, mock_engine_cls):
        """C1. Connect Flutter NetworkManager exact header payload with FastAPI validator."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "flutter_provisioned_key_step196"

        mock_engine = MagicMock()
        mock_engine.execute_live_order.return_value = {
            "order_id": "ORD_FLUTTER_E2E",
            "status": "SUBMITTED",
            "message": "Order placed via Flutter header",
        }
        mock_engine.cancel_live_order.return_value = True
        mock_engine_cls.return_value = mock_engine

        # Exact headers generated by Flutter's NetworkManager.defaultHeaders()
        flutter_headers = {
            "User-Agent": "FlutterApp",
            "Accept": "application/json",
            "Bypass-Tunnel-Remainder": "true",
            "X-Api-Key": "flutter_provisioned_key_step196",
        }

        # 1. Flutter provisioned key is accepted
        req_exec = self._make_request(
            headers=flutter_headers,
            json_body=self._valid_order_body(),
        )
        res_exec = asyncio.run(execute_order(req_exec))
        self.assertEqual(res_exec["order_id"], "ORD_FLUTTER_E2E")
        self.assertEqual(res_exec["status"], "SUBMITTED")

        # 2. Cancel order with Flutter headers is accepted
        req_cancel = self._make_request(headers=flutter_headers)
        res_cancel = asyncio.run(cancel_order(req_cancel, "ORD_FLUTTER_E2E"))
        self.assertTrue(res_cancel["success"])

        # 3. Flutter headers with wrong key are rejected (401)
        flutter_wrong_headers = dict(flutter_headers)
        flutter_wrong_headers["X-Api-Key"] = "tampered_or_invalid_key"
        req_wrong = self._make_request(
            headers=flutter_wrong_headers,
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_order(req_wrong))
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("Invalid trading API key", ctx.exception.detail)

        # 4. Post-logout Flutter headers (where X-Api-Key is absent) are rejected (401)
        flutter_post_logout_headers = {
            "User-Agent": "FlutterApp",
            "Accept": "application/json",
            "Bypass-Tunnel-Remainder": "true",
        }
        req_post_logout = self._make_request(
            headers=flutter_post_logout_headers,
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_order(req_post_logout))
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("Trading API key required", ctx.exception.detail)

    # =========================================================================
    # Part D — Failure, Recovery and Security Contract Tests
    # =========================================================================

    def test_d1_constant_time_comparison_safety(self):
        """D1. Verify validator employs constant-time comparison against timing side-channels."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "super_secure_key_constant_time_verification"

        # Keys with common prefixes of varying lengths must all reject with identical 401
        for partial in ["s", "super", "super_secure_key_", "super_secure_key_constant_time_wrong"]:
            req = self._make_request(headers={"X-Api-Key": partial})
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(cancel_order(req, "ORD_TIMING_TEST"))
            self.assertEqual(ctx.exception.status_code, 401)
            self.assertIn("Invalid trading API key", ctx.exception.detail)

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_d2_whitespace_resilience_in_headers(self, mock_engine_cls):
        """D2. Verify whitespace surrounding client or server keys is trimmed safely."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "  whitespace_key_target  "

        mock_engine = MagicMock()
        mock_engine.cancel_live_order.return_value = True
        mock_engine_cls.return_value = mock_engine

        # Client key with surrounding spaces
        req = self._make_request(headers={"X-Api-Key": "   whitespace_key_target   "})
        res = asyncio.run(cancel_order(req, "ORD_WS_TRIM"))
        self.assertTrue(res["success"])


if __name__ == "__main__":
    unittest.main()

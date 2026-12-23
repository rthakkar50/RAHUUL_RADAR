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
    run_swing_scanner,
    v1_root,
    _validate_trading_token,
    _validate_admin_token,
    _is_api_auth_enforced,
)
from broker.utils.exceptions import (
    BrokerAuthError,
    InsufficientFundsError,
    MarketClosedError,
    InvalidSymbolError,
    NetworkTimeoutError,
    OrderPlacementError,
)


class TestStep189TradingApiAuth(unittest.TestCase):
    """
    STEP 189 Test Suite:
    Comprehensive verification for introducing staged trading API key authentication:
    - POST /api/v1/orders/execute
    - POST /api/v1/orders/cancel/{order_id}
    along with staged enforcement (ENFORCE_API_AUTH), backward-compatibility for legacy clients,
    isolation between admin and trading credentials, and non-regression of public/admin APIs.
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

    # -------------------------------------------------------------------------
    # 0. ENFORCE_API_AUTH parsing truth table
    # -------------------------------------------------------------------------
    def test_00_enforce_api_auth_parsing_rules(self):
        """0. Verify ENFORCE_API_AUTH boolean parsing across truthy, falsy, and unset variants."""
        truthy_values = ["true", "True", "TRUE", "1", "yes", "YES", "t", "T", "enabled", "ENABLED", "on", "ON"]
        for val in truthy_values:
            os.environ["ENFORCE_API_AUTH"] = val
            self.assertTrue(_is_api_auth_enforced(), f"Expected '{val}' to be truthy")

        falsy_values = ["false", "False", "FALSE", "0", "no", "NO", "f", "F", "disabled", "off", "", "   ", "random"]
        for val in falsy_values:
            os.environ["ENFORCE_API_AUTH"] = val
            self.assertFalse(_is_api_auth_enforced(), f"Expected '{val}' to be falsy")

        if "ENFORCE_API_AUTH" in os.environ:
            del os.environ["ENFORCE_API_AUTH"]
        self.assertTrue(_is_api_auth_enforced(), "Unset ENFORCE_API_AUTH should default to True")

    # -------------------------------------------------------------------------
    # 1. Enforcement disabled allows legacy client requests
    # -------------------------------------------------------------------------
    def test_01a_unset_enforcement_rejects_unauthenticated_requests(self):
        """1a. When ENFORCE_API_AUTH is unset, unauthenticated live order requests are rejected."""
        req_exec = self._make_request(method="POST", path="/api/v1/orders/execute", json_body=self._valid_order_body())
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_order(req_exec))
        self.assertEqual(ctx.exception.status_code, 401)

        req_cancel = self._make_request(method="POST", path="/api/v1/orders/cancel/LEGACY_001")
        with self.assertRaises(HTTPException) as ctx_cancel:
            asyncio.run(cancel_order(req_cancel, "LEGACY_001"))
        self.assertEqual(ctx_cancel.exception.status_code, 401)

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_01_enforcement_disabled_allows_legacy_requests(self, mock_engine_cls):
        """1. When ENFORCE_API_AUTH is explicitly false, unauthenticated legacy client requests are allowed."""
        mock_engine = MagicMock()
        mock_engine.execute_live_order.return_value = {"order_id": "LEGACY_001", "status": "SUBMITTED"}
        mock_engine.cancel_live_order.return_value = True
        mock_engine_cls.return_value = mock_engine

        os.environ["ENFORCE_API_AUTH"] = "false"
        req_exec = self._make_request(method="POST", path="/api/v1/orders/execute", json_body=self._valid_order_body())
        res_exec = asyncio.run(execute_order(req_exec))
        self.assertEqual(res_exec["order_id"], "LEGACY_001")
        self.assertEqual(res_exec["status"], "SUBMITTED")

        req_cancel = self._make_request(method="POST", path="/api/v1/orders/cancel/LEGACY_001")
        res_cancel = asyncio.run(cancel_order(req_cancel, "LEGACY_001"))
        self.assertTrue(res_cancel["success"])
        self.assertEqual(res_cancel["order_id"], "LEGACY_001")

    # -------------------------------------------------------------------------
    # 2. Enforcement disabled logs a warning without exposing secrets
    # -------------------------------------------------------------------------
    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_02_enforcement_disabled_logs_warning_without_leaks(self, mock_engine_cls):
        """2. When ENFORCE_API_AUTH is disabled, a sanitized warning is logged without exposing any secret."""
        mock_engine = MagicMock()
        mock_engine.execute_live_order.return_value = {"order_id": "ORD_WARN", "status": "SUBMITTED"}
        mock_engine_cls.return_value = mock_engine

        os.environ["ENFORCE_API_AUTH"] = "false"
        secret_probe = "SUPER_SECRET_CLIENT_DATA_12345"

        with self.assertLogs("api.main", level="WARNING") as cm:
            req = self._make_request(
                method="POST",
                path="/api/v1/orders/execute",
                headers={"X-Custom-Probe": secret_probe},
                json_body=self._valid_order_body(),
            )
            asyncio.run(execute_order(req))

        warning_found = any("ENFORCE_API_AUTH" in log and "legacy clients" in log for log in cm.output)
        self.assertTrue(warning_found, "Expected warning about unauthenticated access when auth is disabled")

        for log_line in cm.output:
            self.assertNotIn(secret_probe, log_line, "Secrets must never be exposed in logs")

    # -------------------------------------------------------------------------
    # 3. Enforcement enabled with missing RADAR_API_KEY returns 503
    # -------------------------------------------------------------------------
    def test_03_enforcement_enabled_missing_server_key_returns_503(self):
        """3. When ENFORCE_API_AUTH=true but RADAR_API_KEY is not set on server, fail-closed with HTTP 503."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        if "RADAR_API_KEY" in os.environ:
            del os.environ["RADAR_API_KEY"]

        req_exec = self._make_request(
            method="POST",
            path="/api/v1/orders/execute",
            headers={"X-Api-Key": "some_client_key"},
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException) as ctx_exec:
            asyncio.run(execute_order(req_exec))
        self.assertEqual(ctx_exec.exception.status_code, 503)
        self.assertIn("server trading API key not configured", ctx_exec.exception.detail)

        req_cancel = self._make_request(
            method="POST",
            path="/api/v1/orders/cancel/ord_123",
            headers={"X-Api-Key": "some_client_key"},
        )
        with self.assertRaises(HTTPException) as ctx_cancel:
            asyncio.run(cancel_order(req_cancel, "ord_123"))
        self.assertEqual(ctx_cancel.exception.status_code, 503)

    # -------------------------------------------------------------------------
    # 4. Enforcement enabled with missing request key returns 401
    # -------------------------------------------------------------------------
    def test_04_enforcement_enabled_missing_request_key_returns_401(self):
        """4. When ENFORCE_API_AUTH=true, requests missing authentication headers return HTTP 401."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "live_trading_key_xyz"

        req_exec = self._make_request(
            method="POST",
            path="/api/v1/orders/execute",
            headers={},
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException) as ctx_exec:
            asyncio.run(execute_order(req_exec))
        self.assertEqual(ctx_exec.exception.status_code, 401)
        self.assertEqual(ctx_exec.exception.headers.get("WWW-Authenticate"), "Bearer")

        req_cancel = self._make_request(
            method="POST",
            path="/api/v1/orders/cancel/ord_123",
            headers={},
        )
        with self.assertRaises(HTTPException) as ctx_cancel:
            asyncio.run(cancel_order(req_cancel, "ord_123"))
        self.assertEqual(ctx_cancel.exception.status_code, 401)
        self.assertEqual(ctx_cancel.exception.headers.get("WWW-Authenticate"), "Bearer")

    # -------------------------------------------------------------------------
    # 5. Enforcement enabled with invalid request key returns 401
    # -------------------------------------------------------------------------
    def test_05_enforcement_enabled_invalid_request_key_returns_401(self):
        """5. When ENFORCE_API_AUTH=true, requests with incorrect API keys return HTTP 401."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "live_trading_key_xyz"

        # Invalid X-Api-Key header
        req_bad_header = self._make_request(
            method="POST",
            path="/api/v1/orders/execute",
            headers={"X-Api-Key": "wrong_key_123"},
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException) as ctx1:
            asyncio.run(execute_order(req_bad_header))
        self.assertEqual(ctx1.exception.status_code, 401)
        self.assertIn("Invalid trading API key", ctx1.exception.detail)

        # Invalid Bearer token
        req_bad_bearer = self._make_request(
            method="POST",
            path="/api/v1/orders/cancel/ord_123",
            headers={"Authorization": "Bearer wrong_bearer_token"},
        )
        with self.assertRaises(HTTPException) as ctx2:
            asyncio.run(cancel_order(req_bad_bearer, "ord_123"))
        self.assertEqual(ctx2.exception.status_code, 401)

    # -------------------------------------------------------------------------
    # 6. Valid X-Api-Key is accepted
    # -------------------------------------------------------------------------
    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_06_valid_x_api_key_accepted(self, mock_engine_cls):
        """6. Requests with a valid X-Api-Key header are successfully authenticated."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "valid_live_api_key_123"

        mock_engine = MagicMock()
        mock_engine.execute_live_order.return_value = {"order_id": "ORD_OK_01", "status": "SUBMITTED"}
        mock_engine.cancel_live_order.return_value = True
        mock_engine_cls.return_value = mock_engine

        req_exec = self._make_request(
            method="POST",
            path="/api/v1/orders/execute",
            headers={"X-Api-Key": "valid_live_api_key_123"},
            json_body=self._valid_order_body(),
        )
        res_exec = asyncio.run(execute_order(req_exec))
        self.assertEqual(res_exec["order_id"], "ORD_OK_01")

        req_cancel = self._make_request(
            method="POST",
            path="/api/v1/orders/cancel/ord_999",
            headers={"X-Api-Key": "valid_live_api_key_123"},
        )
        res_cancel = asyncio.run(cancel_order(req_cancel, "ord_999"))
        self.assertTrue(res_cancel["success"])
        self.assertEqual(res_cancel["order_id"], "ord_999")

    # -------------------------------------------------------------------------
    # 7. Valid Bearer token is accepted
    # -------------------------------------------------------------------------
    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_07_valid_bearer_token_accepted(self, mock_engine_cls):
        """7. Requests with a valid Authorization: Bearer token are successfully authenticated."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "bearer_trading_key_456"

        mock_engine = MagicMock()
        mock_engine.execute_live_order.return_value = {"order_id": "ORD_BEARER_01", "status": "SUBMITTED"}
        mock_engine.cancel_live_order.return_value = True
        mock_engine_cls.return_value = mock_engine

        req_exec = self._make_request(
            method="POST",
            path="/api/v1/orders/execute",
            headers={"Authorization": "Bearer bearer_trading_key_456"},
            json_body=self._valid_order_body(),
        )
        res_exec = asyncio.run(execute_order(req_exec))
        self.assertEqual(res_exec["order_id"], "ORD_BEARER_01")

        req_cancel = self._make_request(
            method="POST",
            path="/api/v1/orders/cancel/ord_bearer",
            headers={"Authorization": "Bearer bearer_trading_key_456"},
        )
        res_cancel = asyncio.run(cancel_order(req_cancel, "ord_bearer"))
        self.assertTrue(res_cancel["success"])

    # -------------------------------------------------------------------------
    # 8. Admin token cannot substitute for RADAR_API_KEY
    # -------------------------------------------------------------------------
    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_08_admin_token_cannot_substitute_trading_key(self, mock_engine_cls):
        """8. Admin credentials cannot authenticate trading endpoints, and vice versa."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "trading_secret_111"
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_999"

        # Attempt to use admin token on trading endpoint
        req_admin_on_trading = self._make_request(
            method="POST",
            path="/api/v1/orders/execute",
            headers={"X-Api-Key": "admin_secret_999"},
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException) as ctx1:
            asyncio.run(execute_order(req_admin_on_trading))
        self.assertEqual(ctx1.exception.status_code, 401)

        req_admin_bearer_on_trading = self._make_request(
            method="POST",
            path="/api/v1/orders/cancel/ord_123",
            headers={"Authorization": "Bearer admin_secret_999"},
        )
        with self.assertRaises(HTTPException) as ctx2:
            asyncio.run(cancel_order(req_admin_bearer_on_trading, "ord_123"))
        self.assertEqual(ctx2.exception.status_code, 401)

        # Attempt to use trading key on admin endpoint
        req_trading_on_admin = self._make_request(
            method="POST",
            path="/api/v1/risk/kill-switch/activate",
            headers={"X-Admin-Token": "trading_secret_111"},
        )
        with self.assertRaises(HTTPException) as ctx3:
            asyncio.run(activate_kill_switch(req_trading_on_admin))
        self.assertEqual(ctx3.exception.status_code, 401)

    # -------------------------------------------------------------------------
    # 9. Query-string and body keys are rejected
    # -------------------------------------------------------------------------
    def test_09_query_string_and_body_keys_rejected(self):
        """9. API keys passed via query parameters or JSON body must be rejected."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "legit_trading_key_777"

        # Key passed in query string only
        req_query = self._make_request(
            method="POST",
            path="/api/v1/orders/execute",
            query_string=b"api_key=legit_trading_key_777",
            headers={},
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException) as ctx_query:
            asyncio.run(execute_order(req_query))
        self.assertEqual(ctx_query.exception.status_code, 401)

        # Key passed in body only
        body_with_key = self._valid_order_body()
        body_with_key["api_key"] = "legit_trading_key_777"
        body_with_key["token"] = "legit_trading_key_777"
        req_body = self._make_request(
            method="POST",
            path="/api/v1/orders/execute",
            headers={},
            json_body=body_with_key,
        )
        with self.assertRaises(HTTPException) as ctx_body:
            asyncio.run(execute_order(req_body))
        self.assertEqual(ctx_body.exception.status_code, 401)

    # -------------------------------------------------------------------------
    # 10. Both trading endpoints authenticate before any side effect
    # -------------------------------------------------------------------------
    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_10_authentication_runs_before_body_parsing_and_side_effects(self, mock_engine_cls):
        """10. Authentication runs before request body deserialization and engine initialization."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "valid_key_123"

        # Send invalid/malformed JSON body with missing auth
        req_malformed_unauth = self._make_request(
            method="POST",
            path="/api/v1/orders/execute",
            headers={},
            json_body={"invalid": "payload"},
        )
        # Must return 401 (auth failure), NOT 400/422 (body validation failure)
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_order(req_malformed_unauth))
        self.assertEqual(ctx.exception.status_code, 401)
        mock_engine_cls.assert_not_called()

        # cancel_order with missing auth must never touch PaytmOrderEngine
        req_cancel_unauth = self._make_request(
            method="POST",
            path="/api/v1/orders/cancel/ord_000",
            headers={},
        )
        with self.assertRaises(HTTPException) as ctx_c:
            asyncio.run(cancel_order(req_cancel_unauth, "ord_000"))
        self.assertEqual(ctx_c.exception.status_code, 401)
        mock_engine_cls.assert_not_called()

    # -------------------------------------------------------------------------
    # 11. Unauthorized requests never place or cancel orders
    # -------------------------------------------------------------------------
    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_11_unauthorized_requests_never_execute_or_cancel(self, mock_engine_cls):
        """11. Verify that unauthorized requests cannot trigger execute_live_order or cancel_live_order."""
        mock_engine = MagicMock()
        mock_engine_cls.return_value = mock_engine

        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "super_secret_trading_key"

        req_bad = self._make_request(
            method="POST",
            path="/api/v1/orders/execute",
            headers={"X-Api-Key": "attacker_key"},
            json_body=self._valid_order_body(),
        )
        with self.assertRaises(HTTPException):
            asyncio.run(execute_order(req_bad))

        mock_engine.execute_live_order.assert_not_called()

        req_cancel_bad = self._make_request(
            method="POST",
            path="/api/v1/orders/cancel/ord_victim",
            headers={"X-Api-Key": "attacker_key"},
        )
        with self.assertRaises(HTTPException):
            asyncio.run(cancel_order(req_cancel_bad, "ord_victim"))

        mock_engine.cancel_live_order.assert_not_called()

    # -------------------------------------------------------------------------
    # 12. Valid authentication preserves existing order behavior and response contracts
    # -------------------------------------------------------------------------
    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_12_valid_auth_preserves_order_behavior_and_contracts(self, mock_engine_cls):
        """12. Valid authentication preserves order validation, broker exceptions, and response schemas."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "contract_test_key"

        mock_engine = MagicMock()
        mock_engine_cls.return_value = mock_engine

        # A: Unconfirmed order returns HTTP 400
        unconfirmed_body = self._valid_order_body()
        unconfirmed_body["confirmed"] = False
        req_unconfirmed = self._make_request(
            method="POST",
            headers={"X-Api-Key": "contract_test_key"},
            json_body=unconfirmed_body,
        )
        with self.assertRaises(HTTPException) as ctx_unconfirmed:
            asyncio.run(execute_order(req_unconfirmed))
        self.assertEqual(ctx_unconfirmed.exception.status_code, 400)
        self.assertIn("confirmation required", ctx_unconfirmed.exception.detail)

        # B: Successful live order execution
        mock_engine.execute_live_order.return_value = {
            "order_id": "ORD_LIVE_12345",
            "status": "SUCCESS",
            "symbol": "RELIANCE",
            "quantity": 10,
        }
        req_valid = self._make_request(
            method="POST",
            headers={"X-Api-Key": "contract_test_key"},
            json_body=self._valid_order_body(),
        )
        res = asyncio.run(execute_order(req_valid))
        self.assertEqual(res["order_id"], "ORD_LIVE_12345")
        self.assertEqual(res["status"], "SUCCESS")

        # C: Broker exceptions mapped to proper HTTP status codes
        exception_status_map = [
            (BrokerAuthError("Auth failed"), 401),
            (InsufficientFundsError("No margin"), 400),
            (MarketClosedError("After hours"), 400),
            (InvalidSymbolError("Bad symbol"), 400),
            (NetworkTimeoutError("Timeout"), 504),
            (OrderPlacementError("Rejected"), 400),
        ]
        for exc, expected_status in exception_status_map:
            mock_engine.execute_live_order.side_effect = exc
            with self.assertRaises(HTTPException) as ctx_exc:
                asyncio.run(execute_order(req_valid))
            self.assertEqual(
                ctx_exc.exception.status_code,
                expected_status,
                f"Expected status {expected_status} for {exc.__class__.__name__}",
            )

        # D: cancel_order response contract
        mock_engine.cancel_live_order.side_effect = None
        mock_engine.cancel_live_order.return_value = True
        req_cancel = self._make_request(
            method="POST",
            headers={"X-Api-Key": "contract_test_key"},
        )
        cancel_res = asyncio.run(cancel_order(req_cancel, "ORD_LIVE_12345"))
        self.assertIn("success", cancel_res)
        self.assertIn("order_id", cancel_res)
        self.assertIn("timestamp", cancel_res)
        self.assertTrue(cancel_res["success"])
        self.assertEqual(cancel_res["order_id"], "ORD_LIVE_12345")

    # -------------------------------------------------------------------------
    # 13. Existing admin authentication remains unchanged
    # -------------------------------------------------------------------------
    @patch("core.live_risk_engine.LiveRiskEngine")
    @patch("broker.broker_manager.BrokerManager")
    def test_13_existing_admin_auth_remains_unaffected(self, mock_bm_cls, mock_lre_cls):
        """13. Ensure STEP 185/187/188 admin authentication mechanism continues to function identically."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_master_secret"
        os.environ["RADAR_API_KEY"] = "trading_secret_123"
        os.environ["ENFORCE_API_AUTH"] = "true"

        mock_bm = MagicMock()
        mock_bm.initialize_broker.return_value = True
        mock_bm_cls.return_value = mock_bm

        mock_lre = MagicMock()
        mock_lre_cls.get_instance.return_value = mock_lre

        # Admin endpoint with valid admin token passes
        req_admin_valid = self._make_request(
            method="POST",
            path="/api/v1/brokers/switch",
            headers={"X-Admin-Token": "admin_master_secret"},
            json_body={"broker": "paytm"},
        )
        res_switch = asyncio.run(switch_broker(req_admin_valid))
        self.assertEqual(res_switch["status"], "ok")

        # Admin endpoint without admin token fails with 401
        req_admin_missing = self._make_request(
            method="POST",
            path="/api/v1/brokers/switch",
            headers={},
            json_body={"broker": "paytm"},
        )
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(switch_broker(req_admin_missing))
        self.assertEqual(ctx.exception.status_code, 401)

        # Admin kill-switch with admin token passes
        req_kill_valid = self._make_request(
            method="POST",
            path="/api/v1/risk/kill-switch/activate",
            headers={"X-Admin-Token": "admin_master_secret"},
        )
        res_kill = asyncio.run(activate_kill_switch(req_kill_valid))
        self.assertIn("kill_switch", res_kill)
        self.assertTrue(res_kill["kill_switch"])

    # -------------------------------------------------------------------------
    # 14. Public health and scanner read-only routes remain unaffected
    # -------------------------------------------------------------------------
    @patch("broker.broker_manager.BrokerManager")
    def test_14_public_routes_remain_accessible_without_auth(self, mock_bm_cls):
        """14. Public endpoints (root, swing scanner, brokers) remain open without requiring credentials."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "isolated_key"
        os.environ["RADAR_ADMIN_TOKEN"] = "isolated_admin"

        mock_bm = MagicMock()
        mock_bm.get_all_brokers.return_value = {"active": "paytm", "available": ["paytm"]}
        mock_bm_cls.return_value = mock_bm

        # Root v1 endpoint
        res_root = asyncio.run(v1_root())
        self.assertEqual(res_root["status"], "online")

        # Scanner endpoint (avoid spawning unmocked 200-symbol background scan thread)
        with patch("api.main._run_background_scan"):
            res_scan = asyncio.run(run_swing_scanner())
        self.assertIn("status", res_scan)

        # Brokers list endpoint
        res_brokers = asyncio.run(get_brokers())
        self.assertEqual(res_brokers["status"], "ok")
        self.assertIn("availableBrokers", res_brokers)


if __name__ == "__main__":
    unittest.main()

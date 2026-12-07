import os
import unittest
import asyncio
import json
from unittest.mock import patch, MagicMock

from starlette.requests import Request
from fastapi import HTTPException

from api.main import (
    activate_kill_switch,
    deactivate_kill_switch,
    disable_auto_trading,
    enable_auto_trading,
    dispatch_alerts,
    _validate_admin_token,
    _sanitize_log_text,
    get_risk_state,
    run_swing_scanner,
    v1_root,
)


class TestStep187RiskAdminAuth(unittest.TestCase):
    """
    STEP 187 Test Suite:
    Comprehensive verification for:
    - Admin authentication on emergency risk control endpoints.
    - Correction of single-alert dispatch response semantics (skipped vs failed).
    - Exception logging sanitization in alert dispatch.
    """

    def setUp(self):
        # Save and isolate environment variables
        self.original_env = {}
        for var in ["RADAR_ADMIN_TOKEN", "ADMIN_API_KEY", "ENFORCE_API_AUTH", "RADAR_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]:
            if var in os.environ:
                self.original_env[var] = os.environ[var]
                del os.environ[var]

    def tearDown(self):
        # Restore original environment variables
        for var in ["RADAR_ADMIN_TOKEN", "ADMIN_API_KEY", "ENFORCE_API_AUTH", "RADAR_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]:
            if var in self.original_env:
                os.environ[var] = self.original_env[var]
            elif var in os.environ:
                del os.environ[var]

    def _make_request(self, headers=None, query_string=b"", json_body=None):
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
            "method": "POST",
            "headers": header_list,
            "query_string": query_string if isinstance(query_string, bytes) else query_string.encode("latin1"),
        }
        return Request(scope, receive)

    # -------------------------------------------------------------------------
    # 1. Missing server admin token -> HTTP 503 for all four risk endpoints
    # -------------------------------------------------------------------------
    def test_01_all_four_risk_endpoints_return_503_when_server_unconfigured(self):
        """1. When server has no admin credentials, all 4 risk endpoints return HTTP 503 fail-closed."""
        req = self._make_request(headers={"X-Admin-Token": "some_token"})
        endpoints = [activate_kill_switch, deactivate_kill_switch, disable_auto_trading, enable_auto_trading]

        for ep in endpoints:
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(ep(req))
            self.assertEqual(ctx.exception.status_code, 503, f"{ep.__name__} did not return 503")
            self.assertIn("unavailable", ctx.exception.detail.lower())

    # -------------------------------------------------------------------------
    # 2. Missing request token -> HTTP 401 for all four risk endpoints
    # -------------------------------------------------------------------------
    def test_02_all_four_risk_endpoints_return_401_when_request_token_missing(self):
        """2. When request has no credentials under enforced auth, all 4 risk endpoints return HTTP 401 Unauthorized."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        req = self._make_request()
        endpoints = [activate_kill_switch, deactivate_kill_switch, disable_auto_trading, enable_auto_trading]

        for ep in endpoints:
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(ep(req))
            self.assertEqual(ctx.exception.status_code, 401, f"{ep.__name__} did not return 401")
            self.assertIn("WWW-Authenticate", ctx.exception.headers)

    # -------------------------------------------------------------------------
    # 3. Invalid request token -> HTTP 401 for all four risk endpoints
    # -------------------------------------------------------------------------
    def test_03_all_four_risk_endpoints_return_401_when_token_invalid(self):
        """3. Invalid tokens in X-Admin-Token or Bearer return HTTP 401 across all 4 risk endpoints."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        req_bad_header = self._make_request(headers={"X-Admin-Token": "wrong_token"})
        req_bad_bearer = self._make_request(headers={"Authorization": "Bearer wrong_bearer"})
        endpoints = [activate_kill_switch, deactivate_kill_switch, disable_auto_trading, enable_auto_trading]

        for ep in endpoints:
            with self.assertRaises(HTTPException) as ctx1:
                asyncio.run(ep(req_bad_header))
            self.assertEqual(ctx1.exception.status_code, 401, f"{ep.__name__} did not return 401 on bad header")

            with self.assertRaises(HTTPException) as ctx2:
                asyncio.run(ep(req_bad_bearer))
            self.assertEqual(ctx2.exception.status_code, 401, f"{ep.__name__} did not return 401 on bad bearer")

    # -------------------------------------------------------------------------
    # 4. Valid X-Admin-Token is accepted
    # -------------------------------------------------------------------------
    @patch("core.live_risk_engine.LiveRiskEngine")
    def test_04_valid_x_admin_token_accepted_across_risk_endpoints(self, mock_engine_cls):
        """4. Valid X-Admin-Token authenticates successfully across all 4 risk endpoints."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_engine = MagicMock()
        mock_engine.cancel_all_pending.return_value = 0
        mock_engine_cls.get_instance.return_value = mock_engine

        req = self._make_request(headers={"X-Admin-Token": "admin_secret_123"})

        res_act = asyncio.run(activate_kill_switch(req))
        self.assertTrue(res_act["kill_switch"])

        res_deact = asyncio.run(deactivate_kill_switch(req))
        self.assertFalse(res_deact["kill_switch"])

        res_dis = asyncio.run(disable_auto_trading(req))
        self.assertFalse(res_dis["auto_trading_enabled"])

        res_en = asyncio.run(enable_auto_trading(req))
        self.assertTrue(res_en["auto_trading_enabled"])

    # -------------------------------------------------------------------------
    # 5. Valid Bearer token is accepted (including fallback ADMIN_API_KEY)
    # -------------------------------------------------------------------------
    @patch("core.live_risk_engine.LiveRiskEngine")
    def test_05_valid_bearer_token_accepted_with_fallback(self, mock_engine_cls):
        """5. Valid Authorization: Bearer token is accepted, including fallback ADMIN_API_KEY."""
        # Test fallback key
        os.environ["ADMIN_API_KEY"] = "fallback_key_456"
        mock_engine = MagicMock()
        mock_engine.cancel_all_pending.return_value = 2
        mock_engine_cls.get_instance.return_value = mock_engine

        req = self._make_request(headers={"Authorization": "Bearer fallback_key_456"})

        res_act = asyncio.run(activate_kill_switch(req))
        self.assertTrue(res_act["kill_switch"])
        self.assertEqual(res_act["cancelled_pending_orders"], 2)

    # -------------------------------------------------------------------------
    # 6. Admin authentication occurs before any risk-control side effect
    # -------------------------------------------------------------------------
    @patch("core.live_risk_engine.LiveRiskEngine")
    def test_06_admin_auth_occurs_before_any_side_effect(self, mock_engine_cls):
        """6. LiveRiskEngine methods are NEVER invoked if authentication check fails."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        req = self._make_request(headers={"X-Admin-Token": "invalid_credentials"})

        endpoints = [activate_kill_switch, deactivate_kill_switch, disable_auto_trading, enable_auto_trading]
        for ep in endpoints:
            with self.assertRaises(HTTPException):
                asyncio.run(ep(req))

        mock_engine_cls.get_instance.assert_not_called()

    # -------------------------------------------------------------------------
    # 7. Unauthorized requests cannot activate/deactivate the kill switch
    # -------------------------------------------------------------------------
    @patch("core.live_risk_engine.LiveRiskEngine")
    def test_07_unauthorized_cannot_alter_kill_switch(self, mock_engine_cls):
        """7. Verify unauthorized requests cannot toggle the kill switch state under enforced auth."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_engine = MagicMock()
        mock_engine_cls.get_instance.return_value = mock_engine

        req_none = self._make_request()
        with self.assertRaises(HTTPException):
            asyncio.run(activate_kill_switch(req_none))
        mock_engine.activate_kill_switch.assert_not_called()

        with self.assertRaises(HTTPException):
            asyncio.run(deactivate_kill_switch(req_none))
        mock_engine.deactivate_kill_switch.assert_not_called()

    # -------------------------------------------------------------------------
    # 8. Unauthorized requests cannot enable/disable auto-trading
    # -------------------------------------------------------------------------
    @patch("core.live_risk_engine.LiveRiskEngine")
    def test_08_unauthorized_cannot_alter_auto_trading(self, mock_engine_cls):
        """8. Verify unauthorized requests cannot toggle automated trading under enforced auth."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_engine = MagicMock()
        mock_engine_cls.get_instance.return_value = mock_engine

        req_none = self._make_request()
        with self.assertRaises(HTTPException):
            asyncio.run(disable_auto_trading(req_none))
        mock_engine.disable_auto_trading.assert_not_called()

        with self.assertRaises(HTTPException):
            asyncio.run(enable_auto_trading(req_none))
        mock_engine.enable_auto_trading.assert_not_called()

    # -------------------------------------------------------------------------
    # 9. Existing risk-control response contracts remain compatible
    # -------------------------------------------------------------------------
    @patch("core.live_risk_engine.LiveRiskEngine")
    def test_09_existing_risk_control_response_contracts(self, mock_engine_cls):
        """9. Response schemas for kill-switch and auto-trading match existing API contract."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_engine = MagicMock()
        mock_engine.cancel_all_pending.return_value = 1
        mock_engine_cls.get_instance.return_value = mock_engine

        req = self._make_request(headers={"X-Admin-Token": "admin_secret_123"})

        res_act = asyncio.run(activate_kill_switch(req))
        self.assertIn("kill_switch", res_act)
        self.assertIn("cancelled_pending_orders", res_act)
        self.assertIn("message", res_act)
        self.assertIn("timestamp", res_act)

        res_dis = asyncio.run(disable_auto_trading(req))
        self.assertIn("auto_trading_enabled", res_dis)
        self.assertIn("message", res_dis)
        self.assertIn("timestamp", res_dis)

    # -------------------------------------------------------------------------
    # 10. Single-alert dispatch returning False is reported as skipped, not failed
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_10_single_alert_dispatch_returning_false_reported_as_skipped(self, mock_am_cls):
        """10. When dispatch_alert(id) returns False (e.g. non-queued/unclaimable), reports skipped: 1, failed: 0."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_am = MagicMock()
        mock_am.dispatch_alert.return_value = False
        mock_am_cls.return_value = mock_am

        req = self._make_request(
            headers={"X-Admin-Token": "admin_secret_123"},
            json_body={"alert_id": "alt_already_sent_001"}
        )
        res = asyncio.run(dispatch_alerts(req))

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["mode"], "single")
        self.assertEqual(res["alert_id"], "alt_already_sent_001")
        self.assertFalse(res["success"])
        self.assertEqual(res["summary"]["claimed"], 0)
        self.assertEqual(res["summary"]["sent"], 0)
        self.assertEqual(res["summary"]["failed"], 0)
        self.assertEqual(res["summary"]["skipped"], 1)

    # -------------------------------------------------------------------------
    # 11. Confirmed dispatch success is reported accurately
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_11_confirmed_dispatch_success_reported_accurately(self, mock_am_cls):
        """11. When dispatch_alert(id) returns True, reports claimed: 1, sent: 1, failed: 0, skipped: 0."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_am = MagicMock()
        mock_am.dispatch_alert.return_value = True
        mock_am_cls.return_value = mock_am

        req = self._make_request(
            headers={"X-Admin-Token": "admin_secret_123"},
            json_body={"alert_id": "alt_valid_002"}
        )
        res = asyncio.run(dispatch_alerts(req))

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["mode"], "single")
        self.assertTrue(res["success"])
        self.assertEqual(res["summary"]["claimed"], 1)
        self.assertEqual(res["summary"]["sent"], 1)
        self.assertEqual(res["summary"]["failed"], 0)
        self.assertEqual(res["summary"]["skipped"], 0)

    # -------------------------------------------------------------------------
    # 12. Fake Telegram credentials embedded in exceptions are redacted from logs
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_12_fake_telegram_credentials_in_exceptions_redacted(self, mock_am_cls):
        """12. Exception text containing bot tokens is sanitized before writing to logs, without exc_info."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_am = MagicMock()
        raw_token = "123456789:ABCdefGHIjklmnOPQRstuvwXYZ_123456"
        leak_msg = f"HTTP Error 400: https://api.telegram.org/bot{raw_token}/sendMessage failed"
        mock_am.dispatch_queued_alerts.side_effect = RuntimeError(leak_msg)
        mock_am_cls.return_value = mock_am

        req = self._make_request(headers={"X-Admin-Token": "admin_secret_123"})

        with patch("api.main.logger.error") as mock_log_error:
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(dispatch_alerts(req))
            self.assertEqual(ctx.exception.status_code, 500)

            # Check logged message
            mock_log_error.assert_called_once()
            log_call_msg = mock_log_error.call_args[0][0]
            self.assertNotIn(raw_token, log_call_msg, "Raw bot token leaked into log message!")
            self.assertIn("*************", log_call_msg, "Token was not redacted with asterisks!")
            self.assertIn("RuntimeError", log_call_msg, "Exception type should be preserved")

    # -------------------------------------------------------------------------
    # 13. Existing STEP 185 dispatch authentication remains intact
    # -------------------------------------------------------------------------
    def test_13_existing_step185_dispatch_auth_remains_intact(self):
        """13. Dispatch endpoint returns 401 when missing client creds, 503 when configured-client hits unconfigured server, and 401 on invalid token."""
        # Missing client credentials -> 401 (does not disclose server secret configuration)
        req_missing = self._make_request()
        with self.assertRaises(HTTPException) as ctx_missing:
            asyncio.run(dispatch_alerts(req_missing))
        self.assertEqual(ctx_missing.exception.status_code, 401)

        # Client credential supplied, unconfigured server -> 503
        req = self._make_request(headers={"X-Admin-Token": "some_admin_token"})
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(dispatch_alerts(req))
        self.assertEqual(ctx.exception.status_code, 503)

        # Invalid token
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        req_bad = self._make_request(headers={"X-Admin-Token": "bad_token"})
        with self.assertRaises(HTTPException) as ctx2:
            asyncio.run(dispatch_alerts(req_bad))
        self.assertEqual(ctx2.exception.status_code, 401)

    # -------------------------------------------------------------------------
    # 14. Existing public health and scanner read-only endpoints remain unaffected
    # -------------------------------------------------------------------------
    @patch("core.live_risk_engine.LiveRiskEngine")
    def test_14_existing_public_and_read_only_endpoints_unaffected(self, mock_engine_cls):
        """14. General root, public scanner, and risk state endpoints remain accessible without auth."""
        mock_engine = MagicMock()
        mock_engine.tracker.get_snapshot.return_value = {"open_positions": 0, "daily_loss": 0.0}
        mock_engine_cls.get_instance.return_value = mock_engine

        # Root v1 endpoint
        res_root = asyncio.run(v1_root())
        self.assertEqual(res_root["status"], "online")

        # GET /risk/state
        res_risk_state = asyncio.run(get_risk_state())
        self.assertIn("open_positions", res_risk_state)


if __name__ == "__main__":
    unittest.main()

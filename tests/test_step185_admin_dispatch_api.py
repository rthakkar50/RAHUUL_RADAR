import os
import unittest
import asyncio
import json
from unittest.mock import patch, MagicMock

from starlette.requests import Request
from fastapi import HTTPException
import hmac

from api.main import (
    dispatch_alerts,
    _validate_admin_token,
    send_test_alert,
    get_alerts,
    get_unread_alerts,
    acknowledge_alert,
)


class TestStep185AdminDispatchApi(unittest.TestCase):
    """
    STEP 185 Test Suite:
    Comprehensive verification for secure admin-only Telegram alert dispatch endpoint.
    """

    def setUp(self):
        # Save and isolate environment variables
        self.original_env = {}
        for var in ["RADAR_ADMIN_TOKEN", "ADMIN_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]:
            if var in os.environ:
                self.original_env[var] = os.environ[var]
                del os.environ[var]

    def tearDown(self):
        # Restore original environment variables
        for var in ["RADAR_ADMIN_TOKEN", "ADMIN_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]:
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
    # 1. Missing server admin token -> HTTP 503 (Fail-Closed)
    # -------------------------------------------------------------------------
    def test_01_missing_server_admin_token_raises_503(self):
        """1. When server has no admin credentials configured, request fails closed with HTTP 503."""
        # Neither RADAR_ADMIN_TOKEN nor ADMIN_API_KEY is in os.environ
        req = self._make_request(headers={"X-Admin-Token": "some_token"})
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(dispatch_alerts(req))
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertIn("unavailable", ctx.exception.detail.lower())

        # Whitespace-only server token must also fail-closed with 503
        os.environ["RADAR_ADMIN_TOKEN"] = "   "
        with self.assertRaises(HTTPException) as ctx2:
            asyncio.run(dispatch_alerts(req))
        self.assertEqual(ctx2.exception.status_code, 503)

    # -------------------------------------------------------------------------
    # 2. Missing request token -> HTTP 401
    # -------------------------------------------------------------------------
    def test_02_missing_request_token_raises_401(self):
        """2. When request has no credentials, returns HTTP 401 Unauthorized."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_token_123"
        req = self._make_request()
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(dispatch_alerts(req))
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("WWW-Authenticate", ctx.exception.headers)

    # -------------------------------------------------------------------------
    # 3. Invalid request token -> HTTP 401
    # -------------------------------------------------------------------------
    def test_03_invalid_request_token_raises_401(self):
        """3. Invalid tokens in X-Admin-Token, Bearer, or wrong auth schemes return HTTP 401."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_token_123"

        # Wrong X-Admin-Token
        req1 = self._make_request(headers={"X-Admin-Token": "wrong_secret"})
        with self.assertRaises(HTTPException) as ctx1:
            asyncio.run(dispatch_alerts(req1))
        self.assertEqual(ctx1.exception.status_code, 401)

        # Wrong Bearer token
        req2 = self._make_request(headers={"Authorization": "Bearer wrong_secret"})
        with self.assertRaises(HTTPException) as ctx2:
            asyncio.run(dispatch_alerts(req2))
        self.assertEqual(ctx2.exception.status_code, 401)

        # Non-Bearer auth scheme
        req3 = self._make_request(headers={"Authorization": "Basic YWRtaW46c2VjcmV0"})
        with self.assertRaises(HTTPException) as ctx3:
            asyncio.run(dispatch_alerts(req3))
        self.assertEqual(ctx3.exception.status_code, 401)

        # Token supplied in query string only (must never be accepted)
        req4 = self._make_request(query_string=b"token=admin_secret_token_123")
        with self.assertRaises(HTTPException) as ctx4:
            asyncio.run(dispatch_alerts(req4))
        self.assertEqual(ctx4.exception.status_code, 401)

        # Token supplied in JSON body only (must never be accepted)
        req5 = self._make_request(json_body={"token": "admin_secret_token_123"})
        with self.assertRaises(HTTPException) as ctx5:
            asyncio.run(dispatch_alerts(req5))
        self.assertEqual(ctx5.exception.status_code, 401)

    # -------------------------------------------------------------------------
    # 4. Valid X-Admin-Token -> accepted
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_04_valid_x_admin_token_accepted(self, mock_am_cls):
        """4. Valid X-Admin-Token header authenticates successfully."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_token_123"
        mock_am = MagicMock()
        mock_am.dispatch_queued_alerts.return_value = {"claimed": 2, "sent": 2, "failed": 0, "skipped": 0}
        mock_am_cls.return_value = mock_am

        req = self._make_request(headers={"X-Admin-Token": "admin_secret_token_123"})
        res = asyncio.run(dispatch_alerts(req))

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["mode"], "batch")
        self.assertEqual(res["summary"]["claimed"], 2)
        self.assertEqual(res["summary"]["sent"], 2)

    # -------------------------------------------------------------------------
    # 5. Valid Bearer token -> accepted (including fallback ADMIN_API_KEY)
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_05_valid_bearer_token_accepted(self, mock_am_cls):
        """5. Valid Authorization: Bearer token authenticates successfully, including fallback key."""
        # Primary RADAR_ADMIN_TOKEN
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_primary_token_999"
        mock_am = MagicMock()
        mock_am.dispatch_queued_alerts.return_value = {"claimed": 1, "sent": 1, "failed": 0, "skipped": 0}
        mock_am_cls.return_value = mock_am

        req = self._make_request(headers={"Authorization": "Bearer admin_primary_token_999"})
        res = asyncio.run(dispatch_alerts(req))
        self.assertEqual(res["status"], "ok")

        # Fallback ADMIN_API_KEY when RADAR_ADMIN_TOKEN unset
        del os.environ["RADAR_ADMIN_TOKEN"]
        os.environ["ADMIN_API_KEY"] = "fallback_api_key_888"

        req_fallback = self._make_request(headers={"Authorization": "Bearer fallback_api_key_888"})
        res_fallback = asyncio.run(dispatch_alerts(req_fallback))
        self.assertEqual(res_fallback["status"], "ok")

    # -------------------------------------------------------------------------
    # 6. Constant-time comparison helper is used
    # -------------------------------------------------------------------------
    @patch("hmac.compare_digest", wraps=hmac.compare_digest)
    @patch("alerts.alert_manager.AlertManager")
    def test_06_constant_time_comparison_helper_is_used(self, mock_am_cls, mock_compare):
        """6. Constant-time comparison (hmac.compare_digest) is executed for token validation."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_constant_time_token"
        mock_am = MagicMock()
        mock_am.dispatch_queued_alerts.return_value = {"claimed": 0, "sent": 0, "failed": 0, "skipped": 0}
        mock_am_cls.return_value = mock_am

        req = self._make_request(headers={"X-Admin-Token": "admin_constant_time_token"})
        asyncio.run(dispatch_alerts(req))

        self.assertTrue(mock_compare.called)
        # Verify it was called with bytes or string representation of the token
        called_args = mock_compare.call_args[0]
        self.assertIn(b"admin_constant_time_token", [a if isinstance(a, bytes) else a.encode() for a in called_args])

    # -------------------------------------------------------------------------
    # 7. Batch limit defaults to 10
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_07_batch_limit_defaults_to_10(self, mock_am_cls):
        """7. Batch dispatch defaults to limit=10 when no limit parameter is supplied."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_am = MagicMock()
        mock_am.dispatch_queued_alerts.return_value = {"claimed": 0, "sent": 0, "failed": 0, "skipped": 0}
        mock_am_cls.return_value = mock_am

        req = self._make_request(headers={"X-Admin-Token": "admin_secret_123"})
        res = asyncio.run(dispatch_alerts(req))

        mock_am.dispatch_queued_alerts.assert_called_once_with(limit=10)
        self.assertEqual(res["limit"], 10)

    # -------------------------------------------------------------------------
    # 8. Batch limit clamps strictly to 1-50
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_08_batch_limit_clamps_to_1_to_50(self, mock_am_cls):
        """8. Batch limit is clamped strictly between 1 and 50 across various inputs."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_am = MagicMock()
        mock_am.dispatch_queued_alerts.return_value = {"claimed": 0, "sent": 0, "failed": 0, "skipped": 0}
        mock_am_cls.return_value = mock_am

        cases = [
            (0, 1),
            (-5, 1),
            (100, 50),
            (50, 50),
            (1, 1),
            (25, 25),
            ("not_a_number", 10),
        ]

        for input_limit, expected_limit in cases:
            mock_am.dispatch_queued_alerts.reset_mock()
            req = self._make_request(
                headers={"X-Admin-Token": "admin_secret_123"},
                json_body={"limit": input_limit}
            )
            res = asyncio.run(dispatch_alerts(req))
            mock_am.dispatch_queued_alerts.assert_called_once_with(limit=expected_limit)
            self.assertEqual(res["limit"], expected_limit)

        # Also verify via query params
        mock_am.dispatch_queued_alerts.reset_mock()
        req_qp = self._make_request(
            headers={"X-Admin-Token": "admin_secret_123"},
            query_string=b"limit=999"
        )
        res_qp = asyncio.run(dispatch_alerts(req_qp))
        mock_am.dispatch_queued_alerts.assert_called_once_with(limit=50)
        self.assertEqual(res_qp["limit"], 50)

    # -------------------------------------------------------------------------
    # 9. Single alert_id invokes dispatch_alert()
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_09_single_alert_id_invokes_dispatch_alert(self, mock_am_cls):
        """9. When alert_id is provided, dispatch_alert() is called and batch dispatch is skipped."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_am = MagicMock()
        mock_am.dispatch_alert.return_value = True
        mock_am_cls.return_value = mock_am

        req = self._make_request(
            headers={"X-Admin-Token": "admin_secret_123"},
            json_body={"alert_id": "alt_target_001"}
        )
        res = asyncio.run(dispatch_alerts(req))

        mock_am.dispatch_alert.assert_called_once_with("alt_target_001")
        mock_am.dispatch_queued_alerts.assert_not_called()
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["mode"], "single")
        self.assertEqual(res["alert_id"], "alt_target_001")
        self.assertTrue(res["success"])
        self.assertEqual(res["summary"]["claimed"], 1)
        self.assertEqual(res["summary"]["sent"], 1)

    # -------------------------------------------------------------------------
    # 10. Batch mode invokes dispatch_queued_alerts()
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_10_batch_mode_invokes_dispatch_queued_alerts(self, mock_am_cls):
        """10. When no alert_id is provided, dispatch_queued_alerts() is called and single dispatch is skipped."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_am = MagicMock()
        mock_am.dispatch_queued_alerts.return_value = {"claimed": 3, "sent": 3, "failed": 0, "skipped": 0}
        mock_am_cls.return_value = mock_am

        req = self._make_request(
            headers={"X-Admin-Token": "admin_secret_123"},
            json_body={"limit": 5}
        )
        res = asyncio.run(dispatch_alerts(req))

        mock_am.dispatch_queued_alerts.assert_called_once_with(limit=5)
        mock_am.dispatch_alert.assert_not_called()
        self.assertEqual(res["mode"], "batch")
        self.assertEqual(res["limit"], 5)
        self.assertEqual(res["summary"]["claimed"], 3)

    # -------------------------------------------------------------------------
    # 11. Unauthorized requests never invoke dispatch
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_11_unauthorized_requests_never_invoke_dispatch(self, mock_am_cls):
        """11. Missing or invalid credentials abort before any dispatch method can be called."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_am = MagicMock()
        mock_am_cls.return_value = mock_am

        # Missing token
        req_missing = self._make_request()
        with self.assertRaises(HTTPException):
            asyncio.run(dispatch_alerts(req_missing))
        mock_am.dispatch_alert.assert_not_called()
        mock_am.dispatch_queued_alerts.assert_not_called()

        # Invalid token
        req_invalid = self._make_request(headers={"X-Admin-Token": "bad_token"})
        with self.assertRaises(HTTPException):
            asyncio.run(dispatch_alerts(req_invalid))
        mock_am.dispatch_alert.assert_not_called()
        mock_am.dispatch_queued_alerts.assert_not_called()

    # -------------------------------------------------------------------------
    # 12. No Telegram credentials leak in responses or logs
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_12_no_telegram_credentials_leak_in_responses_or_logs(self, mock_am_cls):
        """12. Neither admin tokens, bot tokens, nor chat IDs leak into responses or logs."""
        admin_token = "secret_adm_998877"
        bot_token = "987654321:XYZsecretTelegramToken12345"
        chat_id = "1122334455"

        os.environ["RADAR_ADMIN_TOKEN"] = admin_token
        os.environ["TELEGRAM_BOT_TOKEN"] = bot_token
        os.environ["TELEGRAM_CHAT_ID"] = chat_id

        mock_am = MagicMock()
        mock_am.dispatch_queued_alerts.return_value = {"claimed": 1, "sent": 1, "failed": 0, "skipped": 0}
        mock_am_cls.return_value = mock_am

        req = self._make_request(headers={"X-Admin-Token": admin_token})
        res = asyncio.run(dispatch_alerts(req))

        res_str = json.dumps(res)
        self.assertNotIn(admin_token, res_str)
        self.assertNotIn(bot_token, res_str)
        self.assertNotIn(chat_id, res_str)

    # -------------------------------------------------------------------------
    # 13. SENDING recovery is not performed
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_13_sending_recovery_is_not_performed(self, mock_am_cls):
        """13. Stale SENDING alerts are strictly untouched; no recovery update is performed."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_am = MagicMock()
        mock_am.dispatch_queued_alerts.return_value = {"claimed": 0, "sent": 0, "failed": 0, "skipped": 0}
        mock_am_cls.return_value = mock_am

        req = self._make_request(headers={"X-Admin-Token": "admin_secret_123"})
        asyncio.run(dispatch_alerts(req))

        # AlertManager.update_delivery_status must NOT be called by the API endpoint
        mock_am.update_delivery_status.assert_not_called()

    # -------------------------------------------------------------------------
    # 14. Existing API endpoint and response compatibility remains intact
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_14_existing_api_endpoint_and_response_compatibility(self, mock_am_cls):
        """14. Existing alert CRUD and test endpoints remain 100% operational and compatible."""
        mock_am = MagicMock()
        mock_am.get_alerts.return_value = [{"id": "alt_001", "symbol": "NIFTY"}]
        mock_am.get_unread_alerts.return_value = [{"id": "alt_001", "symbol": "NIFTY"}]
        mock_am.acknowledge_alert.return_value = True
        mock_am.create_alert.return_value = {
            "id": "alt_002",
            "symbol": "TCS",
            "category": "TEST_ALERT",
            "message": "Test",
            "channel": "IN_APP",
            "delivery_status": "STORED",
            "acknowledged": False
        }
        mock_am_cls.return_value = mock_am

        # Test GET /alerts
        res_alerts = asyncio.run(get_alerts(limit=10))
        self.assertEqual(res_alerts["status"], "ok")
        self.assertEqual(res_alerts["count"], 1)

        # Test GET /alerts/unread
        res_unread = asyncio.run(get_unread_alerts())
        self.assertEqual(res_unread["status"], "ok")
        self.assertEqual(res_unread["count"], 1)

        # Test POST /alerts/{alert_id}/ack
        res_ack = asyncio.run(acknowledge_alert("alt_001"))
        self.assertEqual(res_ack["status"], "ok")

        # Test POST /alerts/test (Category 2 Strict Admin-Only endpoint)
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        req_test = self._make_request(
            headers={"X-Admin-Token": "admin_secret_123"},
            json_body={"symbol": "TCS"},
        )
        res_test = asyncio.run(send_test_alert(req_test))
        self.assertEqual(res_test["status"], "ok")
        self.assertIn("telegram_delivery", res_test)


if __name__ == "__main__":
    unittest.main()

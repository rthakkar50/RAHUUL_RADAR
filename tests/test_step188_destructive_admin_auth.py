import os
import unittest
import asyncio
import json
from unittest.mock import patch, MagicMock

from starlette.requests import Request
from fastapi import HTTPException

from api.main import (
    switch_broker,
    clear_alert_history,
    reset_paper_account_alias,
    activate_kill_switch,
    dispatch_alerts,
    get_brokers,
    run_swing_scanner,
    v1_root,
)


class TestStep188DestructiveAdminAuth(unittest.TestCase):
    """
    STEP 188 Test Suite:
    Comprehensive verification for securing:
    - POST /api/v1/brokers/switch
    - DELETE /api/v1/alerts/history
    - DELETE /api/v1/paper/reset
    along with non-regression of STEP 185/187 endpoints and public APIs.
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

    def _make_request(self, method="POST", headers=None, query_string=b"", json_body=None):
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
            "headers": header_list,
            "query_string": query_string if isinstance(query_string, bytes) else query_string.encode("latin1"),
        }
        return Request(scope, receive)

    # -------------------------------------------------------------------------
    # 1. Missing server admin token -> HTTP 503 for all three endpoints
    # -------------------------------------------------------------------------
    def test_01_missing_server_admin_token_raises_503(self):
        """1. When server has no admin credentials, all 3 destructive endpoints return HTTP 503 fail-closed."""
        req_post = self._make_request(method="POST", headers={"X-Admin-Token": "some_token"})
        req_del = self._make_request(method="DELETE", headers={"X-Admin-Token": "some_token"})

        with self.assertRaises(HTTPException) as ctx1:
            asyncio.run(switch_broker(req_post))
        self.assertEqual(ctx1.exception.status_code, 503)

        with self.assertRaises(HTTPException) as ctx2:
            asyncio.run(clear_alert_history(req_del))
        self.assertEqual(ctx2.exception.status_code, 503)

        with self.assertRaises(HTTPException) as ctx3:
            asyncio.run(reset_paper_account_alias(req_del))
        self.assertEqual(ctx3.exception.status_code, 503)

    # -------------------------------------------------------------------------
    # 2. Missing request token -> HTTP 401 for all three endpoints
    # -------------------------------------------------------------------------
    def test_02_missing_request_token_raises_401(self):
        """2. When request has no credentials, all 3 destructive endpoints return HTTP 401 Unauthorized."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        req_post = self._make_request(method="POST")
        req_del = self._make_request(method="DELETE")

        with self.assertRaises(HTTPException) as ctx1:
            asyncio.run(switch_broker(req_post))
        self.assertEqual(ctx1.exception.status_code, 401)
        self.assertIn("WWW-Authenticate", ctx1.exception.headers)

        with self.assertRaises(HTTPException) as ctx2:
            asyncio.run(clear_alert_history(req_del))
        self.assertEqual(ctx2.exception.status_code, 401)

        with self.assertRaises(HTTPException) as ctx3:
            asyncio.run(reset_paper_account_alias(req_del))
        self.assertEqual(ctx3.exception.status_code, 401)

    # -------------------------------------------------------------------------
    # 3. Invalid request token -> HTTP 401 for all three endpoints
    # -------------------------------------------------------------------------
    def test_03_invalid_request_token_raises_401(self):
        """3. Invalid tokens in X-Admin-Token or Bearer return HTTP 401 across all 3 endpoints."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        req_bad_hdr = self._make_request(method="POST", headers={"X-Admin-Token": "wrong_key"})
        req_bad_bearer = self._make_request(method="DELETE", headers={"Authorization": "Bearer wrong_bearer"})

        with self.assertRaises(HTTPException) as ctx1:
            asyncio.run(switch_broker(req_bad_hdr))
        self.assertEqual(ctx1.exception.status_code, 401)

        with self.assertRaises(HTTPException) as ctx2:
            asyncio.run(clear_alert_history(req_bad_bearer))
        self.assertEqual(ctx2.exception.status_code, 401)

        with self.assertRaises(HTTPException) as ctx3:
            asyncio.run(reset_paper_account_alias(req_bad_hdr))
        self.assertEqual(ctx3.exception.status_code, 401)

    # -------------------------------------------------------------------------
    # 4. Valid X-Admin-Token -> accepted across all three endpoints
    # -------------------------------------------------------------------------
    @patch("application.paper_trading_service.PaperTradingEngine")
    @patch("alerts.alert_manager.AlertManager")
    @patch("broker.broker_manager.BrokerManager")
    def test_04_valid_x_admin_token_accepted(self, mock_bm_cls, mock_am_cls, mock_pte_cls):
        """4. Valid X-Admin-Token authenticates successfully across all 3 endpoints."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"

        # Mock broker
        mock_bm = MagicMock()
        mock_bm.initialize_broker.return_value = True
        mock_bm_cls.return_value = mock_bm

        # Mock alert manager
        mock_am = MagicMock()
        mock_am.clear_alert_history.return_value = 5
        mock_am_cls.return_value = mock_am

        # Mock paper trading
        mock_pte = MagicMock()
        mock_pte.engine.starting_capital = 100000.0
        mock_pte_cls.get_instance.return_value = mock_pte

        # 1. switch_broker
        req_switch = self._make_request(
            method="POST",
            headers={"X-Admin-Token": "admin_secret_123"},
            json_body={"broker": "paytm"}
        )
        res_switch = asyncio.run(switch_broker(req_switch))
        self.assertEqual(res_switch["status"], "ok")
        self.assertEqual(res_switch["activeBroker"], "paytm")

        # 2. clear_alert_history
        req_alerts = self._make_request(
            method="DELETE",
            headers={"X-Admin-Token": "admin_secret_123"}
        )
        res_alerts = asyncio.run(clear_alert_history(req_alerts))
        self.assertEqual(res_alerts["status"], "ok")
        self.assertEqual(res_alerts["cleared_count"], 5)

        # 3. reset_paper_account_alias
        req_paper = self._make_request(
            method="DELETE",
            headers={"X-Admin-Token": "admin_secret_123"}
        )
        res_paper = asyncio.run(reset_paper_account_alias(req_paper))
        self.assertEqual(res_paper["status"], "ok")
        self.assertIn("successfully reset", res_paper["message"])

    # -------------------------------------------------------------------------
    # 5. Valid Bearer token -> accepted (including fallback ADMIN_API_KEY)
    # -------------------------------------------------------------------------
    @patch("application.paper_trading_service.PaperTradingEngine")
    @patch("alerts.alert_manager.AlertManager")
    @patch("broker.broker_manager.BrokerManager")
    def test_05_valid_bearer_token_accepted_with_fallback(self, mock_bm_cls, mock_am_cls, mock_pte_cls):
        """5. Valid Authorization: Bearer token is accepted, including fallback ADMIN_API_KEY."""
        os.environ["ADMIN_API_KEY"] = "fallback_key_456"

        mock_bm = MagicMock()
        mock_bm.initialize_broker.return_value = True
        mock_bm_cls.return_value = mock_bm

        req_switch = self._make_request(
            method="POST",
            headers={"Authorization": "Bearer fallback_key_456"},
            json_body={"broker": "zerodha"}
        )
        res_switch = asyncio.run(switch_broker(req_switch))
        self.assertEqual(res_switch["status"], "ok")
        self.assertEqual(res_switch["activeBroker"], "zerodha")

    # -------------------------------------------------------------------------
    # 6. Authentication occurs before any side effect
    # -------------------------------------------------------------------------
    @patch("application.paper_trading_service.PaperTradingEngine")
    @patch("alerts.alert_manager.AlertManager")
    @patch("broker.broker_manager.BrokerManager")
    def test_06_auth_occurs_before_any_side_effect(self, mock_bm_cls, mock_am_cls, mock_pte_cls):
        """6. Destructive operations are NEVER invoked when authentication fails."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        req_bad = self._make_request(method="POST", headers={"X-Admin-Token": "invalid_creds"})

        with self.assertRaises(HTTPException):
            asyncio.run(switch_broker(req_bad))
        mock_bm_cls.assert_not_called()

        with self.assertRaises(HTTPException):
            asyncio.run(clear_alert_history(req_bad))
        mock_am_cls.assert_not_called()

        with self.assertRaises(HTTPException):
            asyncio.run(reset_paper_account_alias(req_bad))
        mock_pte_cls.get_instance.assert_not_called()

    # -------------------------------------------------------------------------
    # 7. Unauthorized broker switch never invokes broker-switch logic
    # -------------------------------------------------------------------------
    @patch("broker.broker_manager.BrokerManager")
    def test_07_unauthorized_broker_switch_never_switches(self, mock_bm_cls):
        """7. Verify unauthorized requests cannot switch the active broker."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_bm = MagicMock()
        mock_bm_cls.return_value = mock_bm

        req_none = self._make_request(method="POST", json_body={"broker": "angelone"})
        with self.assertRaises(HTTPException):
            asyncio.run(switch_broker(req_none))

        mock_bm.initialize_broker.assert_not_called()

    # -------------------------------------------------------------------------
    # 8. Unauthorized alert-history deletion never executes deletion
    # -------------------------------------------------------------------------
    @patch("alerts.alert_manager.AlertManager")
    def test_08_unauthorized_alert_history_deletion_never_deletes(self, mock_am_cls):
        """8. Verify unauthorized requests cannot purge alert history."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_am = MagicMock()
        mock_am_cls.return_value = mock_am

        req_none = self._make_request(method="DELETE")
        with self.assertRaises(HTTPException):
            asyncio.run(clear_alert_history(req_none))

        mock_am.clear_alert_history.assert_not_called()

    # -------------------------------------------------------------------------
    # 9. Unauthorized paper reset never executes reset logic
    # -------------------------------------------------------------------------
    @patch("application.paper_trading_service.PaperTradingEngine")
    def test_09_unauthorized_paper_reset_never_resets(self, mock_pte_cls):
        """9. Verify unauthorized requests cannot reset paper trading positions or cash."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"
        mock_pte = MagicMock()
        mock_pte_cls.get_instance.return_value = mock_pte

        req_none = self._make_request(method="DELETE")
        with self.assertRaises(HTTPException):
            asyncio.run(reset_paper_account_alias(req_none))

        mock_pte_cls.get_instance.assert_not_called()

    # -------------------------------------------------------------------------
    # 10. Existing response structures remain unchanged
    # -------------------------------------------------------------------------
    @patch("application.paper_trading_service.PaperTradingEngine")
    @patch("alerts.alert_manager.AlertManager")
    @patch("broker.broker_manager.BrokerManager")
    def test_10_existing_response_structures_remain_unchanged(self, mock_bm_cls, mock_am_cls, mock_pte_cls):
        """10. Response dictionaries contain exact expected keys matching existing API contracts."""
        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_123"

        mock_bm = MagicMock()
        mock_bm.initialize_broker.return_value = True
        mock_bm_cls.return_value = mock_bm

        mock_am = MagicMock()
        mock_am.clear_alert_history.return_value = 3
        mock_am_cls.return_value = mock_am

        mock_pte = MagicMock()
        mock_pte.engine.starting_capital = 100000.0
        mock_pte_cls.get_instance.return_value = mock_pte

        req = self._make_request(method="POST", headers={"X-Admin-Token": "admin_secret_123"}, json_body={"broker": "paytm"})

        # switch_broker keys: status, message, activeBroker
        res_switch = asyncio.run(switch_broker(req))
        self.assertIn("status", res_switch)
        self.assertIn("message", res_switch)
        self.assertIn("activeBroker", res_switch)

        # clear_alert_history keys: status, cleared_count, message
        req_del = self._make_request(method="DELETE", headers={"X-Admin-Token": "admin_secret_123"})
        res_alerts = asyncio.run(clear_alert_history(req_del))
        self.assertIn("status", res_alerts)
        self.assertIn("cleared_count", res_alerts)
        self.assertIn("message", res_alerts)

        # reset_paper keys: status, message
        res_paper = asyncio.run(reset_paper_account_alias(req_del))
        self.assertIn("status", res_paper)
        self.assertIn("message", res_paper)

    # -------------------------------------------------------------------------
    # 11. Existing risk-control and dispatch authentication remain intact
    # -------------------------------------------------------------------------
    def test_11_existing_risk_control_and_dispatch_auth_remain_intact(self):
        """11. Prior STEP 185/187 endpoints retain strict authentication enforcement under enforced auth."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        req_unauth = self._make_request()

        with self.assertRaises(HTTPException) as ctx_risk:
            asyncio.run(activate_kill_switch(req_unauth))
        self.assertIn(ctx_risk.exception.status_code, [401, 503])

        with self.assertRaises(HTTPException) as ctx_dispatch:
            asyncio.run(dispatch_alerts(req_unauth))
        self.assertIn(ctx_dispatch.exception.status_code, [401, 503])

    # -------------------------------------------------------------------------
    # 12. Public health and scanner endpoints remain unaffected
    # -------------------------------------------------------------------------
    @patch("broker.broker_manager.BrokerManager")
    def test_12_public_health_and_scanner_endpoints_unaffected(self, mock_bm_cls):
        """12. Public read-only endpoints (v1_root, get_brokers) remain accessible without auth."""
        mock_bm = MagicMock()
        mock_bm.get_all_brokers.return_value = {"active": "paytm", "available": ["paytm"]}
        mock_bm_cls.return_value = mock_bm

        res_root = asyncio.run(v1_root())
        self.assertEqual(res_root["status"], "online")

        res_brokers = asyncio.run(get_brokers())
        self.assertEqual(res_brokers["status"], "ok")
        self.assertIn("availableBrokers", res_brokers)


if __name__ == "__main__":
    unittest.main()

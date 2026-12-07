"""
Permanent Regression Tests for Paytm API Order Book Adapter
Validates:
- Phase A: Client ID Configuration Gates & Precedence
- Phase B: Endpoint URL, HTTP Method, Authentication Headers & Local Snapshot Safety
- Phase C: Raw Evidence & Field Preservation without Silent Suppression
- Phase D: Empty and Malformed Envelopes & Identity Safety
- Phase E: HTTP and Network Error Handling
- Phase F: Backward Compatibility of Existing Broker Methods
"""

import os
import sys
import unittest
from unittest.mock import patch, MagicMock
import requests

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from broker.paytm.paytm_broker import PaytmBroker
from broker.models.order import Order, OrderType, OrderStatus
from broker.utils.exceptions import (
    BrokerException,
    BrokerAuthError,
    TokenExpiredError,
    NetworkTimeoutError,
)
from config.config import AppConfig


class TestPaytmClientIdGates(unittest.TestCase):
    """
    Phase A: Client ID Configuration Gates & Precedence.
    Validates that missing or invalid client IDs fail closed before any HTTP request occurs.
    """

    @classmethod
    def setUpClass(cls):
        os.environ["PAYTM_API_KEY"] = "MOCK_KEY"
        os.environ["PAYTM_API_SECRET"] = "MOCK_SECRET"

    def setUp(self):
        with patch("broker.paytm.paytm_broker.PaytmMoneyProvider"), \
             patch("broker.paytm.paytm_broker.PaytmLiveBroadcast"):
            self.broker = PaytmBroker()
        self.broker.is_connected = True
        self.broker.access_token = "MOCK_JWT"
        self.broker._headers = {"x-jwt-token": "MOCK_JWT", "Content-Type": "application/json"}

    def test_valid_configured_client_id_permits_execution(self):
        """Valid configured client ID permits HTTP execution and returns order book."""
        self.broker.expected_client_id = "PM123456"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": [{"order_no": "ORD1", "client_id": "PM123456"}]}'
        mock_resp.json.return_value = {"status": "success", "data": [{"order_no": "ORD1", "client_id": "PM123456"}]}

        with patch("requests.get", return_value=mock_resp) as mock_get:
            result = self.broker.get_api_order_book()
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["order_no"], "ORD1")
            self.assertEqual(result[0]["client_id"], "PM123456")
            mock_get.assert_called_once()

    def test_missing_client_id_raises_broker_auth_error_zero_http(self):
        """Missing expected_client_id (None) raises BrokerAuthError with zero HTTP calls."""
        self.broker.expected_client_id = None
        with patch("requests.get") as mock_get:
            with self.assertRaises(BrokerAuthError):
                self.broker.get_api_order_book()
            mock_get.assert_not_called()

    def test_empty_string_client_id_raises_broker_auth_error_zero_http(self):
        """Empty string client ID raises BrokerAuthError with zero HTTP calls."""
        self.broker.expected_client_id = ""
        with patch("requests.get") as mock_get:
            with self.assertRaises(BrokerAuthError):
                self.broker.get_api_order_book()
            mock_get.assert_not_called()

    def test_whitespace_only_client_id_raises_broker_auth_error_zero_http(self):
        """Whitespace-only client ID raises BrokerAuthError with zero HTTP calls."""
        self.broker.expected_client_id = "   \t\n  "
        with patch("requests.get") as mock_get:
            with self.assertRaises(BrokerAuthError):
                self.broker.get_api_order_book()
            mock_get.assert_not_called()

    def test_primary_placeholder_rejected_zero_http(self):
        """Internal label 'PRIMARY' is rejected with zero HTTP calls."""
        for val in ["PRIMARY", "primary", "  PRIMARY  "]:
            self.broker.expected_client_id = val
            with patch("requests.get") as mock_get:
                with self.assertRaises(BrokerAuthError):
                    self.broker.get_api_order_book()
                mock_get.assert_not_called()

    def test_default_placeholder_rejected_zero_http(self):
        """Default/fallback labels ('DEFAULT', 'NONE', 'NULL', 'UNCONFIGURED', 'N/A') are rejected."""
        for val in ["DEFAULT", "NONE", "NULL", "UNCONFIGURED", "N/A", "UNDEFINED"]:
            self.broker.expected_client_id = val
            with patch("requests.get") as mock_get:
                with self.assertRaises(BrokerAuthError):
                    self.broker.get_api_order_book()
                mock_get.assert_not_called()

    def test_your_paytm_client_id_placeholder_rejected_zero_http(self):
        """Placeholders starting with 'YOUR_' or 'YOUR_PAYTM_CLIENT_ID' are rejected."""
        for val in ["YOUR_PAYTM_CLIENT_ID", "your_paytm_client_id", "YOUR_CLIENT_ID", "YOUR_ACCOUNT"]:
            self.broker.expected_client_id = val
            with patch("requests.get") as mock_get:
                with self.assertRaises(BrokerAuthError):
                    self.broker.get_api_order_book()
                mock_get.assert_not_called()

    def test_mock_client_placeholder_rejected_zero_http(self):
        """Placeholders starting with 'MOCK' or template tokens are rejected."""
        for val in ["MOCK_CLIENT", "MOCK_USER", "CHANGE_ME", "PLACEHOLDER"]:
            self.broker.expected_client_id = val
            with patch("requests.get") as mock_get:
                with self.assertRaises(BrokerAuthError):
                    self.broker.get_api_order_book()
                mock_get.assert_not_called()

    def test_env_var_precedence_over_config_file(self):
        """PAYTM_CLIENT_ID env var strictly takes precedence over file configuration."""
        mock_cfg = MagicMock()
        mock_cfg.get_paytm_client_id.return_value = "PM_FROM_CONFIG"
        with patch.dict(os.environ, {"PAYTM_CLIENT_ID": "PM_FROM_ENV"}, clear=False):
            with patch("broker.paytm.paytm_broker.PaytmMoneyProvider"), \
                 patch("broker.paytm.paytm_broker.PaytmLiveBroadcast"):
                broker = PaytmBroker()
            # Direct instantiation with AppConfig resolution
            self.assertEqual(broker.expected_client_id, "PM_FROM_ENV")

    def test_config_file_fallback_when_env_absent(self):
        """Falls back to explicit config client ID when env var is absent."""
        env_copy = os.environ.copy()
        env_copy.pop("PAYTM_CLIENT_ID", None)
        mock_cfg = MagicMock()
        mock_cfg.get_paytm_client_id.return_value = "PM_FROM_CONFIG"
        with patch.dict(os.environ, env_copy, clear=True):
            with patch("broker.paytm.paytm_broker.PaytmMoneyProvider"), \
                 patch("broker.paytm.paytm_broker.PaytmLiveBroadcast"):
                broker = PaytmBroker(config=mock_cfg)
            self.assertEqual(broker.expected_client_id, "PM_FROM_CONFIG")


class TestPaytmApiOrderBookEndpointAndAuth(unittest.TestCase):
    """
    Phase B: Endpoint URL, HTTP Method, Authentication Headers & Local Snapshot Safety.
    """

    @classmethod
    def setUpClass(cls):
        os.environ["PAYTM_API_KEY"] = "MOCK_KEY"
        os.environ["PAYTM_API_SECRET"] = "MOCK_SECRET"

    def setUp(self):
        with patch("broker.paytm.paytm_broker.PaytmMoneyProvider"), \
             patch("broker.paytm.paytm_broker.PaytmLiveBroadcast"):
            self.broker = PaytmBroker()
        self.broker.expected_client_id = "PM_VALID_TEST"
        self.broker.is_connected = True
        self.broker.access_token = "TEST_JWT_123"
        self.broker._headers = {"x-jwt-token": "TEST_JWT_123", "Content-Type": "application/json"}

    def test_exact_endpoint_url(self):
        """Queries the official endpoint https://developer.paytmmoney.com/orders/v1/order-book."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": []}'
        mock_resp.json.return_value = {"status": "success", "data": []}

        with patch("requests.get", return_value=mock_resp) as mock_get:
            self.broker.get_api_order_book()
            called_url = mock_get.call_args[0][0]
            self.assertEqual(called_url, "https://developer.paytmmoney.com/orders/v1/order-book")

    def test_http_method_is_get(self):
        """Method must issue an HTTP GET request, never POST or PUT."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": []}'
        mock_resp.json.return_value = {"status": "success", "data": []}

        with patch("requests.get", return_value=mock_resp) as mock_get, \
             patch("requests.post") as mock_post, \
             patch("requests.put") as mock_put:
            self.broker.get_api_order_book()
            mock_get.assert_called_once()
            mock_post.assert_not_called()
            mock_put.assert_not_called()

    def test_x_jwt_token_header_supplied(self):
        """x-jwt-token session header is correctly propagated from session state."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": []}'
        mock_resp.json.return_value = {"status": "success", "data": []}

        with patch("requests.get", return_value=mock_resp) as mock_get:
            self.broker.get_api_order_book()
            headers = mock_get.call_args[1].get("headers", {})
            self.assertEqual(headers.get("x-jwt-token"), "TEST_JWT_123")

    def test_content_type_header_supplied(self):
        """Content-Type header is application/json."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": []}'
        mock_resp.json.return_value = {"status": "success", "data": []}

        with patch("requests.get", return_value=mock_resp) as mock_get:
            self.broker.get_api_order_book()
            headers = mock_get.call_args[1].get("headers", {})
            self.assertEqual(headers.get("Content-Type"), "application/json")

    def test_request_uses_local_header_snapshot(self):
        """Request passes a local copy of headers so subsequent self._headers mutation does not affect request."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": []}'
        mock_resp.json.return_value = {"status": "success", "data": []}

        def side_effect(url, headers, timeout):
            # Mutate instance headers mid-flight
            self.broker._headers["x-jwt-token"] = "MUTATED_TOKEN"
            self.assertEqual(headers["x-jwt-token"], "TEST_JWT_123")
            return mock_resp

        with patch("requests.get", side_effect=side_effect):
            self.broker.get_api_order_book()

    def test_method_does_not_mutate_global_environment_variables(self):
        """Executing get_api_order_book() does not add, remove, or modify os.environ."""
        env_before = dict(os.environ)
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": []}'
        mock_resp.json.return_value = {"status": "success", "data": []}

        with patch("requests.get", return_value=mock_resp):
            self.broker.get_api_order_book()

        self.assertEqual(dict(os.environ), env_before)

    def test_missing_connection_state_fails_safely(self):
        """When broker is disconnected, raises BrokerAuthError without issuing HTTP request."""
        self.broker.is_connected = False
        with patch("requests.get") as mock_get:
            with self.assertRaises(BrokerAuthError):
                self.broker.get_api_order_book()
            mock_get.assert_not_called()

    def test_missing_session_token_fails_safely(self):
        """When session token is missing, raises TokenExpiredError without issuing HTTP request."""
        self.broker.access_token = None
        self.broker.read_access_token = None
        self.broker._headers = {}
        with patch("requests.get") as mock_get:
            with self.assertRaises(TokenExpiredError):
                self.broker.get_api_order_book()
            mock_get.assert_not_called()


class TestPaytmApiOrderBookResponsePreservation(unittest.TestCase):
    """
    Phase C: Response Preservation without Early Coercion or Silent Suppression.
    """

    @classmethod
    def setUpClass(cls):
        os.environ["PAYTM_API_KEY"] = "MOCK_KEY"
        os.environ["PAYTM_API_SECRET"] = "MOCK_SECRET"

    def setUp(self):
        with patch("broker.paytm.paytm_broker.PaytmMoneyProvider"), \
             patch("broker.paytm.paytm_broker.PaytmLiveBroadcast"):
            self.broker = PaytmBroker()
        self.broker.expected_client_id = "PM_EXPECTED_01"
        self.broker.is_connected = True
        self.broker.access_token = "MOCK_JWT"
        self.broker._headers = {"x-jwt-token": "MOCK_JWT", "Content-Type": "application/json"}

    def test_all_response_fields_preserved_verbatim(self):
        """All 17 documented order telemetry fields are preserved exactly in the returned dictionary."""
        order_fixture = {
            "client_id": "PM_EXPECTED_01",
            "order_no": "210419000000001",
            "traded_qty": 50,
            "avg_traded_price": 1450.75,
            "remaining_quantity": 25,
            "display_status": "Partially Executed",
            "status": "PARTIAL",
            "order_status": "PARTIALLY_FILLED",
            "txn_type": "BUY",
            "quantity": 75,
            "symbol": "INFY",
            "security_id": "772",
            "exchange": "NSE",
            "segment": "E",
            "product": "I",
            "order_type": "LMT",
            "price": 1450.0,
            "trigger_price": 0.0,
        }
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"{}"
        mock_resp.json.return_value = {"status": "success", "data": [order_fixture]}

        with patch("requests.get", return_value=mock_resp):
            records = self.broker.get_api_order_book()

        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertEqual(rec["client_id"], "PM_EXPECTED_01")
        self.assertEqual(rec["order_no"], "210419000000001")
        self.assertEqual(rec["traded_qty"], 50)
        self.assertEqual(rec["avg_traded_price"], 1450.75)
        self.assertEqual(rec["remaining_quantity"], 25)
        self.assertEqual(rec["display_status"], "Partially Executed")
        self.assertEqual(rec["status"], "PARTIAL")
        self.assertEqual(rec["order_status"], "PARTIALLY_FILLED")
        self.assertEqual(rec["txn_type"], "BUY")
        self.assertEqual(rec["quantity"], 75)
        self.assertEqual(rec["symbol"], "INFY")
        self.assertEqual(rec["security_id"], "772")
        self.assertEqual(rec["exchange"], "NSE")
        self.assertEqual(rec["segment"], "E")
        self.assertEqual(rec["product"], "I")
        self.assertEqual(rec["order_type"], "LMT")
        self.assertEqual(rec["price"], 1450.0)
        self.assertEqual(rec["trigger_price"], 0.0)

    def test_display_status_status_order_status_remain_separate(self):
        """display_status, status, and order_status remain completely separate fields."""
        order_fixture = {
            "order_no": "ORD_SEP_1",
            "client_id": "PM_EXPECTED_01",
            "display_status": "Executed",
            "status": "COMPLETE",
            "order_status": "COMPLETED",
        }
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"{}"
        mock_resp.json.return_value = {"status": "success", "data": [order_fixture]}

        with patch("requests.get", return_value=mock_resp):
            records = self.broker.get_api_order_book()

        rec = records[0]
        self.assertEqual(rec["display_status"], "Executed")
        self.assertEqual(rec["status"], "COMPLETE")
        self.assertEqual(rec["order_status"], "COMPLETED")
        self.assertNotEqual(rec["display_status"], rec["status"])

    def test_mismatched_client_id_remains_visible_not_filtered(self):
        """Orders from unexpected/mismatched client_ids are preserved visibly for discrepancy auditing."""
        order_fixture = {
            "order_no": "ORD_MISMATCH_99",
            "client_id": "OTHER_TRADING_ACCOUNT_888",
            "quantity": 100,
        }
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"{}"
        mock_resp.json.return_value = {"status": "success", "data": [order_fixture]}

        with patch("requests.get", return_value=mock_resp):
            records = self.broker.get_api_order_book()

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["order_no"], "ORD_MISMATCH_99")
        self.assertEqual(records[0]["client_id"], "OTHER_TRADING_ACCOUNT_888")
        self.assertNotEqual(records[0]["client_id"], self.broker.expected_client_id)

    def test_returns_list_of_dicts_not_dataclasses(self):
        """Raw dictionaries are returned without premature mapping to Order dataclasses."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"{}"
        mock_resp.json.return_value = {"status": "success", "data": [{"order_no": "ORD_D1", "client_id": "PM_EXPECTED_01"}]}

        with patch("requests.get", return_value=mock_resp):
            records = self.broker.get_api_order_book()

        self.assertIsInstance(records, list)
        self.assertIsInstance(records[0], dict)
        self.assertNotIsInstance(records[0], Order)


class TestPaytmApiOrderBookEmptyAndMalformed(unittest.TestCase):
    """
    Phase D: Empty and Malformed Responses & Identity Safety.
    """

    @classmethod
    def setUpClass(cls):
        os.environ["PAYTM_API_KEY"] = "MOCK_KEY"
        os.environ["PAYTM_API_SECRET"] = "MOCK_SECRET"

    def setUp(self):
        with patch("broker.paytm.paytm_broker.PaytmMoneyProvider"), \
             patch("broker.paytm.paytm_broker.PaytmLiveBroadcast"):
            self.broker = PaytmBroker()
        self.broker.expected_client_id = "PM_VALID_ACCOUNT"
        self.broker.is_connected = True
        self.broker.access_token = "MOCK_JWT"
        self.broker._headers = {"x-jwt-token": "MOCK_JWT", "Content-Type": "application/json"}

    def test_valid_empty_list_returns_empty_list(self):
        """Empty data list returns [] without error."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": []}'
        mock_resp.json.return_value = {"status": "success", "data": []}

        with patch("requests.get", return_value=mock_resp):
            result = self.broker.get_api_order_book()
        self.assertEqual(result, [])

    def test_missing_data_key_raises_broker_exception(self):
        """Response envelope missing 'data' key raises BrokerException."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success"}'
        mock_resp.json.return_value = {"status": "success"}

        with patch("requests.get", return_value=mock_resp):
            with self.assertRaises(BrokerException) as ctx:
                self.broker.get_api_order_book()
            self.assertIn("missing 'data' field", str(ctx.exception))

    def test_data_null_returns_empty_list(self):
        """Response envelope with 'data': null returns []."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": null}'
        mock_resp.json.return_value = {"status": "success", "data": None}

        with patch("requests.get", return_value=mock_resp):
            result = self.broker.get_api_order_book()
        self.assertEqual(result, [])

    def test_data_is_dictionary_instead_of_list_raises_broker_exception(self):
        """Response envelope where 'data' is a dict instead of list raises BrokerException."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": {"order_no": "ORD1"}}'
        mock_resp.json.return_value = {"status": "success", "data": {"order_no": "ORD1"}}

        with patch("requests.get", return_value=mock_resp):
            with self.assertRaises(BrokerException) as ctx:
                self.broker.get_api_order_book()
            self.assertIn("'data' is not a list", str(ctx.exception))

    def test_malformed_individual_record_skipped_gracefully(self):
        """Malformed non-dict records in data list are skipped while valid records are preserved."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"{}"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                None,
                12345,
                "not_a_dictionary",
                {"order_no": "VALID_ORD_1", "client_id": "PM_VALID_ACCOUNT"},
            ],
        }

        with patch("requests.get", return_value=mock_resp):
            records = self.broker.get_api_order_book()

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["order_no"], "VALID_ORD_1")

    def test_non_dictionary_record_skipped_gracefully(self):
        """Lists or nested structures within data are skipped."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"{}"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                ["nested", "list"],
                {"order_no": "VALID_ORD_2", "client_id": "PM_VALID_ACCOUNT"},
            ],
        }

        with patch("requests.get", return_value=mock_resp):
            records = self.broker.get_api_order_book()

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["order_no"], "VALID_ORD_2")

    def test_empty_order_no_record_skipped_gracefully(self):
        """Records with missing, None, or whitespace-only order_no are skipped."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"{}"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                {"order_no": "", "client_id": "PM_VALID_ACCOUNT"},
                {"order_no": "   ", "client_id": "PM_VALID_ACCOUNT"},
                {"client_id": "PM_VALID_ACCOUNT"},  # Missing order_no key
                {"order_no": "VALID_ORD_3", "client_id": "PM_VALID_ACCOUNT"},
            ],
        }

        with patch("requests.get", return_value=mock_resp):
            records = self.broker.get_api_order_book()

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["order_no"], "VALID_ORD_3")

    def test_missing_client_id_in_record_is_preserved_for_audit(self):
        """Record lacking client_id is preserved as returned rather than fabricating an identity."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"{}"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [{"order_no": "ORD_WITHOUT_CID"}],
        }

        with patch("requests.get", return_value=mock_resp):
            records = self.broker.get_api_order_book()

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["order_no"], "ORD_WITHOUT_CID")
        self.assertNotIn("client_id", records[0])

    def test_whitespace_client_id_is_preserved_for_audit(self):
        """Record with whitespace client_id is preserved verbatim for discrepancy auditing."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"{}"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [{"order_no": "ORD_WS_CID", "client_id": "   "}],
        }

        with patch("requests.get", return_value=mock_resp):
            records = self.broker.get_api_order_book()

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["client_id"], "   ")

    def test_empty_order_book_does_not_set_verification_flags_or_client_id(self):
        """Empty order book must never set verification flags or create self.client_id."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": []}'
        mock_resp.json.return_value = {"status": "success", "data": []}

        with patch("requests.get", return_value=mock_resp):
            res = self.broker.get_api_order_book()

        self.assertEqual(res, [])
        self.assertFalse(hasattr(self.broker, "client_id"))
        self.assertFalse(hasattr(self.broker, "is_identity_verified"))
        self.assertFalse(hasattr(self.broker, "is_authenticated_session"))


class TestPaytmApiOrderBookHttpErrors(unittest.TestCase):
    """
    Phase E: HTTP and Network Error Handling.
    """

    @classmethod
    def setUpClass(cls):
        os.environ["PAYTM_API_KEY"] = "MOCK_KEY"
        os.environ["PAYTM_API_SECRET"] = "MOCK_SECRET"

    def setUp(self):
        with patch("broker.paytm.paytm_broker.PaytmMoneyProvider"), \
             patch("broker.paytm.paytm_broker.PaytmLiveBroadcast"):
            self.broker = PaytmBroker()
        self.broker.expected_client_id = "PM_VALID_ACCOUNT"
        self.broker.is_connected = True
        self.broker.access_token = "MOCK_JWT"
        self.broker._headers = {"x-jwt-token": "MOCK_JWT", "Content-Type": "application/json"}

    def test_http_200_valid_json(self):
        """HTTP 200 with valid data parses successfully."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": [{"order_no": "ORD100"}]}'
        mock_resp.json.return_value = {"status": "success", "data": [{"order_no": "ORD100"}]}

        with patch("requests.get", return_value=mock_resp):
            res = self.broker.get_api_order_book()
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["order_no"], "ORD100")

    def test_http_401_raises_token_expired_error_and_resets_connected(self):
        """HTTP 401 raises TokenExpiredError and resets is_connected to False."""
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        mock_resp.text = "Unauthorized"

        with patch("requests.get", return_value=mock_resp):
            with self.assertRaises(TokenExpiredError):
                self.broker.get_api_order_book()

        self.assertFalse(self.broker.is_connected)

    def test_http_400_raises_broker_exception(self):
        """HTTP 400 Bad Request raises BrokerException."""
        mock_resp = MagicMock()
        mock_resp.status_code = 400
        mock_resp.text = "Bad Request"

        with patch("requests.get", return_value=mock_resp):
            with self.assertRaises(BrokerException) as ctx:
                self.broker.get_api_order_book()
            self.assertIn("HTTP 400", str(ctx.exception))

    def test_http_403_raises_broker_exception(self):
        """HTTP 403 Forbidden raises BrokerException."""
        mock_resp = MagicMock()
        mock_resp.status_code = 403
        mock_resp.text = "Forbidden"

        with patch("requests.get", return_value=mock_resp):
            with self.assertRaises(BrokerException) as ctx:
                self.broker.get_api_order_book()
            self.assertIn("HTTP 403", str(ctx.exception))

    def test_http_500_raises_broker_exception(self):
        """HTTP 500 Internal Server Error raises BrokerException."""
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.text = "Internal Server Error"

        with patch("requests.get", return_value=mock_resp):
            with self.assertRaises(BrokerException) as ctx:
                self.broker.get_api_order_book()
            self.assertIn("HTTP 500", str(ctx.exception))

    def test_http_502_raises_broker_exception(self):
        """HTTP 502 Bad Gateway raises BrokerException."""
        mock_resp = MagicMock()
        mock_resp.status_code = 502
        mock_resp.text = "Bad Gateway"

        with patch("requests.get", return_value=mock_resp):
            with self.assertRaises(BrokerException) as ctx:
                self.broker.get_api_order_book()
            self.assertIn("HTTP 502", str(ctx.exception))

    def test_timeout_raises_network_timeout_error(self):
        """requests.exceptions.Timeout raises NetworkTimeoutError."""
        with patch("requests.get", side_effect=requests.exceptions.Timeout("Connection timed out")):
            with self.assertRaises(NetworkTimeoutError):
                self.broker.get_api_order_book()

    def test_connection_error_raises_broker_exception(self):
        """requests.exceptions.ConnectionError raises BrokerException."""
        with patch("requests.get", side_effect=requests.exceptions.ConnectionError("Connection refused")):
            with self.assertRaises(BrokerException) as ctx:
                self.broker.get_api_order_book()
            self.assertIn("network error", str(ctx.exception).lower())

    def test_invalid_json_raises_broker_exception(self):
        """Non-JSON response content on HTTP 200 raises BrokerException."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"<html><head><title>502</title></head></html>"
        mock_resp.json.side_effect = ValueError("No JSON object could be decoded")

        with patch("requests.get", return_value=mock_resp):
            with self.assertRaises(BrokerException) as ctx:
                self.broker.get_api_order_book()
            self.assertIn("JSON", str(ctx.exception))

    def test_unexpected_response_object_raises_broker_exception(self):
        """Top-level JSON list instead of envelope dictionary raises BrokerException."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'[{"order_no": "ORD1"}]'
        mock_resp.json.return_value = [{"order_no": "ORD1"}]

        with patch("requests.get", return_value=mock_resp):
            with self.assertRaises(BrokerException) as ctx:
                self.broker.get_api_order_book()
            self.assertIn("expected dict envelope", str(ctx.exception))


class TestPaytmBrokerBackwardCompatibility(unittest.TestCase):
    """
    Phase F: Backward Compatibility of Existing Broker Methods.
    """

    @classmethod
    def setUpClass(cls):
        os.environ["PAYTM_API_KEY"] = "MOCK_KEY"
        os.environ["PAYTM_API_SECRET"] = "MOCK_SECRET"

    def setUp(self):
        with patch("broker.paytm.paytm_broker.PaytmMoneyProvider"), \
             patch("broker.paytm.paytm_broker.PaytmLiveBroadcast"):
            self.broker = PaytmBroker()
        self.broker.is_connected = True
        self.broker.access_token = "MOCK_JWT"
        self.broker._headers = {"x-jwt-token": "MOCK_JWT", "Content-Type": "application/json"}

    def test_get_orders_still_uses_user_orders_endpoint(self):
        """Existing get_orders() queries /user/orders, not /order-book."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"status": "success", "data": []}'
        mock_resp.json.return_value = {"status": "success", "data": []}

        with patch("requests.get", return_value=mock_resp) as mock_get:
            self.broker.get_orders()
            called_url = mock_get.call_args[0][0]
            self.assertEqual(called_url, "https://developer.paytmmoney.com/orders/v1/user/orders")

    def test_get_orders_still_returns_order_dataclasses(self):
        """Existing get_orders() continues to parse records into Order dataclasses."""
        mock_order = {
            "order_no": "ORD_LEGACY_1",
            "symbol": "SBIN",
            "quantity": 100,
            "order_type": "LIMIT",
            "price": 550.0,
            "display_status": "Executed",
            "txn_type": "BUY",
            "traded_qty": 100,
            "avg_traded_price": 550.0,
        }
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"{}"
        mock_resp.json.return_value = {"status": "success", "data": [mock_order]}

        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()

        self.assertEqual(len(orders), 1)
        self.assertIsInstance(orders[0], Order)
        self.assertEqual(orders[0].order_id, "ORD_LEGACY_1")
        self.assertEqual(orders[0].status, OrderStatus.COMPLETE)

    def test_get_trade_book_still_uses_user_trades_endpoint(self):
        """Existing get_trade_book() queries /user/trades."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"data": []}'
        mock_resp.json.return_value = {"data": []}

        with patch("requests.get", return_value=mock_resp) as mock_get:
            self.broker.get_trade_book()
            called_url = mock_get.call_args[0][0]
            self.assertEqual(called_url, "https://developer.paytmmoney.com/orders/v1/user/trades")

    def test_get_trade_book_still_returns_raw_dictionaries(self):
        """Existing get_trade_book() returns raw trade dicts."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"data": [{"trade_no": "TR1", "order_no": "ORD1"}]}'
        mock_resp.json.return_value = {"data": [{"trade_no": "TR1", "order_no": "ORD1"}]}

        with patch("requests.get", return_value=mock_resp):
            trades = self.broker.get_trade_book()

        self.assertEqual(len(trades), 1)
        self.assertIsInstance(trades[0], dict)
        self.assertEqual(trades[0]["trade_no"], "TR1")

    def test_existing_parser_status_allowlist_behavior_unaffected(self):
        """Parser methods on PaytmBroker continue to operate with strict allowlists."""
        self.assertEqual(self.broker._parse_order_status("Executed"), OrderStatus.COMPLETE)
        self.assertEqual(self.broker._parse_order_status("Trigger Pending"), OrderStatus.TRIGGER_PENDING)
        self.assertEqual(self.broker._parse_order_status("Partially Filled"), OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(self.broker._parse_order_status("Cancelled"), OrderStatus.CANCELLED)
        self.assertEqual(self.broker._parse_order_status("UNKNOWN_TRANSITION"), OrderStatus.UNKNOWN)

    def test_paytm_broker_init_without_configured_client_id_succeeds(self):
        """PaytmBroker() instantiates normally without configured client ID, protecting non-trading startup."""
        env_copy = os.environ.copy()
        env_copy.pop("PAYTM_CLIENT_ID", None)
        with patch.dict(os.environ, env_copy, clear=True):
            with patch("broker.paytm.paytm_broker.PaytmMoneyProvider"), \
                 patch("broker.paytm.paytm_broker.PaytmLiveBroadcast"):
                broker = PaytmBroker()

        self.assertIsNone(broker.expected_client_id)
        # Search symbol / LTP / general methods remain callable
        symbols = broker.search_symbol("RELIANCE")
        self.assertIn("RELIANCE", symbols)


if __name__ == "__main__":
    unittest.main()

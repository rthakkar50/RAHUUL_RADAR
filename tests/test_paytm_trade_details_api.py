"""
Tests for PaytmBroker.get_api_trade_details() read-only API adapter.
=====================================================================
Uses mocked requests.get and documentation-derived fixtures (NOT actual
captured Paytm live payloads). Never initiates login, order calls, or live HTTP.
"""

import logging
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from broker.paytm.paytm_broker import (
    BrokerAuthError,
    BrokerException,
    PaytmBroker,
    TokenExpiredError,
)


class TestPaytmTradeDetailsApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["PAYTM_API_KEY"] = "MOCK_KEY"
        os.environ["PAYTM_API_SECRET"] = "MOCK_SECRET"

    def setUp(self):
        with (
            patch("broker.paytm.paytm_broker.PaytmMoneyProvider"),
            patch("broker.paytm.paytm_broker.PaytmLiveBroadcast"),
        ):
            self.broker = PaytmBroker()
        self.broker.is_connected = True
        self.broker.access_token = "SECRET_JWT_TOKEN_XYZ"
        self.broker._headers = {"x-jwt-token": "SECRET_JWT_TOKEN_XYZ", "Content-Type": "application/json"}

    def test_1_2_3_4_9_correct_endpoint_params_and_raw_record_preservation(self):
        # Documentation-derived fixture (NOT an actual captured live Paytm payload)
        doc_fixture = {
            "client_id": "PM_DOC_01",
            "trade_no": "TRD_1001",
            "quantity": 10,
            "traded_price": 2495.5,
            "exch_trade_time": "2026-11-28 10:15:30",
            "exch_order_no": "110000000001",
            "exch_order_time": "2026-11-28 10:15:29",
        }
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"status": "success", "data": [doc_fixture]}

        with (
            patch("broker.paytm.paytm_broker.requests.get", return_value=mock_resp) as mock_get,
            patch.object(self.broker, "login") as mock_login,
            patch.object(self.broker, "place_order") as mock_place,
            patch.object(self.broker, "modify_order") as mock_modify,
            patch.object(self.broker, "cancel_order") as mock_cancel,
        ):
            records = self.broker.get_api_trade_details(order_no="ORD123", segment="E", leg_no="1")

        mock_get.assert_called_once()
        called_url = mock_get.call_args.args[0]
        called_kwargs = mock_get.call_args.kwargs
        self.assertEqual(called_url, "https://developer.paytmmoney.com/orders/v1/trade-details")
        self.assertEqual(called_kwargs["params"], {"order_no": "ORD123", "segment": "E", "leg_no": "1"})
        self.assertEqual(called_kwargs["timeout"], 5)
        self.assertEqual(records, [doc_fixture])
        mock_login.assert_not_called()
        mock_place.assert_not_called()
        mock_modify.assert_not_called()
        mock_cancel.assert_not_called()

    def test_5_6_7_8_invalid_or_missing_params_rejected_before_http(self):
        with patch("broker.paytm.paytm_broker.requests.get") as mock_get:
            for kwargs in (
                {"order_no": "", "segment": "E", "leg_no": "1"},
                {"order_no": None, "segment": "E", "leg_no": "1"},
                {"order_no": "ORD1", "segment": "", "leg_no": "1"},
                {"order_no": "ORD1", "segment": None, "leg_no": "1"},
                {"order_no": "ORD1", "segment": "EQ", "leg_no": "1"},
                {"order_no": "ORD1", "segment": "NSE", "leg_no": "1"},
                {"order_no": "ORD1", "segment": "E", "leg_no": ""},
                {"order_no": "ORD1", "segment": "E", "leg_no": None},
            ):
                with self.subTest(kwargs=kwargs):
                    with self.assertRaises(ValueError):
                        self.broker.get_api_trade_details(**kwargs)
        mock_get.assert_not_called()

    def test_10_empty_successful_trade_list_returns_empty_list(self):
        for payload in ({"status": "success", "data": []}, {"status": "success", "data": None}):
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.json.return_value = payload
            with patch("broker.paytm.paytm_broker.requests.get", return_value=mock_resp):
                self.assertEqual(self.broker.get_api_trade_details("ORD1", "D", "1"), [])

    def test_11_http_401_raises_token_expired_and_disconnects(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        with patch("broker.paytm.paytm_broker.requests.get", return_value=mock_resp):
            with self.assertRaises(TokenExpiredError):
                self.broker.get_api_trade_details("ORD1", "E", "1")
        self.assertFalse(self.broker.is_connected)

    def test_12_13_14_15_16_errors_and_malformed_responses_fail_closed(self):
        # Non-200 HTTP
        for code in (400, 403, 500, 502):
            mock_resp = MagicMock()
            mock_resp.status_code = code
            with patch("broker.paytm.paytm_broker.requests.get", return_value=mock_resp):
                with self.assertRaises(BrokerException):
                    self.broker.get_api_trade_details("ORD1", "E", "1")

        # Malformed JSON
        bad_json = MagicMock()
        bad_json.status_code = 200
        bad_json.json.side_effect = ValueError("invalid json")
        with patch("broker.paytm.paytm_broker.requests.get", return_value=bad_json):
            with self.assertRaises(BrokerException):
                self.broker.get_api_trade_details("ORD1", "E", "1")

        # Missing data, non-dict envelope, non-list data, non-dict record
        for bad_body in (
            {"status": "success"},
            ["not", "a", "dict"],
            {"status": "success", "data": {"trade_no": "TR1"}},
            {"status": "success", "data": ["not_a_dict_record"]},
            {"status": "error", "message": "failed"},
        ):
            r = MagicMock()
            r.status_code = 200
            r.json.return_value = bad_body
            with patch("broker.paytm.paytm_broker.requests.get", return_value=r):
                with self.assertRaises(BrokerException):
                    self.broker.get_api_trade_details("ORD1", "E", "1")

    def test_19_no_secrets_exposed_in_logs(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        with (
            patch("broker.paytm.paytm_broker.requests.get", return_value=mock_resp),
            self.assertLogs(self.broker.logger, level="DEBUG") if False else unittest.mock.patch.object(self.broker.logger, "error") as mock_err,
        ):
            with self.assertRaises(BrokerException):
                self.broker.get_api_trade_details("ORD1", "E", "1")
        for call in mock_err.call_args_list:
            self.assertNotIn("SECRET_JWT_TOKEN_XYZ", str(call))


if __name__ == "__main__":
    unittest.main()

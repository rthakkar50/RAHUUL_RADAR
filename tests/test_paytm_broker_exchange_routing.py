"""
Permanent regression tests for Phase 4A PaytmBroker.place_order() explicit exchange routing.
"""

import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from broker.base.base_broker import OrderType
from broker.paytm.paytm_broker import OrderPlacementError, PaytmBroker


def _ok_post_resp(order_no: str = "ORD-EX-1"):
    resp = MagicMock()
    resp.status_code = 200
    resp.headers = {"content-type": "application/json"}
    body = {"status": "success", "data": {"order_no": order_no}}
    resp.json.return_value = body
    resp.text = json.dumps(body)
    return resp


class TestPaytmBrokerExchangeRouting(unittest.TestCase):
    """Validates explicit NSE/BSE exchange routing and backward compatibility in PaytmBroker.place_order()."""

    def setUp(self):
        env_patch = patch.dict(os.environ, {
            "PAYTM_API_KEY": "synthetic_test_paytm_key",
            "PAYTM_API_SECRET": "synthetic_test_paytm_secret",
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)

        self.broker = PaytmBroker()
        self.broker.is_connected = True
        self.broker._headers = {"x-jwt-token": "test-token", "Content-Type": "application/json"}
        mock_dp = MagicMock()
        mock_dp._get_security_id.return_value = "2885"
        self.broker._data_provider = mock_dp

    def test_1_explicit_nse_produces_nse_payload(self):
        with patch("broker.paytm.paytm_broker.requests.post", return_value=_ok_post_resp("ORD-NSE-1")) as mock_post:
            ord_no = self.broker.place_order("RELIANCE", 10, OrderType.MARKET, action="BUY", product="I", exchange="NSE")
        self.assertEqual(ord_no, "ORD-NSE-1")
        payload = mock_post.call_args.kwargs["json"]
        self.assertEqual(payload["exchange"], "NSE")
        self.assertEqual(payload["product"], "I")
        self.assertEqual(payload["txn_type"], "BUY")
        self.assertEqual(payload["quantity"], 10)

    def test_2_explicit_bse_produces_bse_payload_and_preserves_market_sell(self):
        with patch("broker.paytm.paytm_broker.requests.post", return_value=_ok_post_resp("ORD-BSE-1")) as mock_post:
            ord_no = self.broker.place_order("INFY", 8, OrderType.MARKET, action="SELL", product="C", exchange="BSE")
        self.assertEqual(ord_no, "ORD-BSE-1")
        payload = mock_post.call_args.kwargs["json"]
        self.assertEqual(payload["exchange"], "BSE")
        self.assertEqual(payload["product"], "C")
        self.assertEqual(payload["txn_type"], "SELL")
        self.assertEqual(payload["quantity"], 8)
        self.assertEqual(payload["order_type"], "MARKET")

    def test_3_8_legacy_call_without_exchange_defaults_to_nse(self):
        with patch("broker.paytm.paytm_broker.requests.post", return_value=_ok_post_resp("ORD-LEG-1")) as mock_post:
            ord_no = self.broker.place_order("TCS", 5, OrderType.LIMIT, 3500.0, 0.0, "BUY", "I")
        self.assertEqual(ord_no, "ORD-LEG-1")
        payload = mock_post.call_args.kwargs["json"]
        self.assertEqual(payload["exchange"], "NSE")
        self.assertEqual(payload["price"], 3500.0)
        self.assertEqual(payload["order_type"], "LIMIT")

    def test_4_invalid_exchange_rejected_before_http_dispatch(self):
        for bad_exch in ("MCX", "NFO", "", "   ", None, 123):
            with patch("broker.paytm.paytm_broker.requests.post") as mock_post:
                with self.assertRaises(OrderPlacementError):
                    self.broker.place_order("RELIANCE", 5, OrderType.MARKET, action="BUY", product="I", exchange=bad_exch)
                mock_post.assert_not_called()

    def test_5_6_7_product_i_and_c_and_market_sell_quantity_preserved(self):
        for prod in ("I", "C"):
            with patch("broker.paytm.paytm_broker.requests.post", return_value=_ok_post_resp()) as mock_post:
                self.broker.place_order("RELIANCE", 12, OrderType.MARKET, action="SELL", product=prod, exchange="BSE")
            payload = mock_post.call_args.kwargs["json"]
            self.assertEqual(payload["product"], prod)
            self.assertEqual(payload["exchange"], "BSE")
            self.assertEqual(payload["txn_type"], "SELL")
            self.assertEqual(payload["quantity"], 12)


if __name__ == "__main__":
    unittest.main()

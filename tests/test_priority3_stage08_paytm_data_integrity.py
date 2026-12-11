"""
Priority 3 Stage 08: Isolated mocked tests for PaytmBroker funds & holdings
data integrity, provenance, and timestamp handling.
"""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from broker.models.order import Funds, Position
from broker.paytm.paytm_broker import PaytmBroker


def _make_connected_paytm(client_id="CLIENT_S08"):
    broker = PaytmBroker(config={"client_id": client_id})
    broker.is_connected = True
    broker._headers = {"x-jwt-token": "mock_jwt_token"}
    return broker


def _mock_response(status_code=200, json_payload=None):
    res = MagicMock()
    res.status_code = status_code
    res.content = b"{}" if json_payload is not None else b""
    res.json.return_value = json_payload
    res.text = str(json_payload)
    return res


class TestPaytmDataIntegrityStage08(unittest.TestCase):
    @patch("broker.paytm.paytm_broker.requests.get")
    def test_01_02_03_07_09_funds_preserves_total_capital_cash_margin_ts_and_account(self, mock_get):
        mock_get.return_value = _mock_response(
            200,
            {
                "data": {
                    "available_balance": 125000.50,
                    "used_margin": 25000.25,
                    "total_capital": 150000.75,
                    "collateral": 5000.0,
                    "as_of": "2026-12-11T09:30:00+05:30",
                }
            },
        )
        broker = _make_connected_paytm("PML_9988")
        funds = broker.get_funds()

        self.assertIsInstance(funds, Funds)
        self.assertEqual(funds.available_cash, 125000.50)
        self.assertEqual(funds.available_margin, 125000.50)
        self.assertEqual(funds.used_margin, 25000.25)
        self.assertEqual(funds.collateral, 5000.0)
        self.assertEqual(funds.total_capital, 150000.75)
        self.assertFalse(hasattr(funds, "total_equity"))
        self.assertEqual(funds.broker_timestamp, "2026-12-11T09:30:00+05:30")
        self.assertIsNotNone(funds.retrieved_at)
        self.assertEqual(funds.data_availability, "COMPLETE")
        self.assertEqual(funds.account_id, "PAYTM:PML_9988")
        self.assertEqual(funds.provenance["total_capital_field"], "data.total_capital")
        self.assertEqual(funds.provenance["retrieved_at_source"], "local_retrieval_clock")

    @patch("broker.paytm.paytm_broker.requests.get")
    def test_04_funds_missing_fields_remain_none_never_fabricated(self, mock_get):
        mock_get.return_value = _mock_response(
            200,
            {
                "data": {
                    "available_balance": 50000.0,
                    # used_margin, total_capital, collateral, timestamp all omitted
                }
            },
        )
        broker = _make_connected_paytm("PML_1122")
        funds = broker.get_funds()

        self.assertEqual(funds.available_cash, 50000.0)
        self.assertIsNone(funds.used_margin)
        self.assertIsNone(funds.total_capital)
        self.assertIsNone(funds.collateral)
        self.assertIsNone(funds.broker_timestamp)
        self.assertIsNotNone(funds.retrieved_at)
        self.assertEqual(funds.data_availability, "PARTIAL")
        self.assertIsNone(funds.provenance["total_capital_field"])
        self.assertIsNone(funds.provenance["broker_timestamp_field"])

    @patch("broker.paytm.paytm_broker.requests.get")
    def test_05_06_08_holdings_missing_current_price_remains_null_no_fabricated_mtm(self, mock_get):
        mock_get.return_value = _mock_response(
            200,
            {
                "data": [
                    {
                        "symbol": "RELIANCE",
                        "quantity": 10,
                        "avg_price": 2400.0,
                        "current_price": None,
                        "exchange": "NSE",
                    },
                    {
                        "symbol": "INFY",
                        "quantity": 5,
                        "avg_price": 1500.0,
                        "current_price": float("nan"),
                    },
                ]
            },
        )
        broker = _make_connected_paytm("PML_3344")
        holdings = broker.get_holdings()

        self.assertEqual(len(holdings), 2)
        for h in holdings:
            self.assertIsInstance(h, Position)
            self.assertIsNone(h.ltp)
            self.assertIsNone(h.unrealized_pnl)
            self.assertIsNone(h.total_pnl)
            self.assertFalse(h.price_available)
            self.assertEqual(h.data_availability, "PRICE_UNAVAILABLE")
            self.assertIsNone(h.broker_timestamp)
            self.assertIsNotNone(h.retrieved_at)
            self.assertEqual(h.account_id, "PAYTM:PML_3344")
            self.assertIsNone(h.provenance["ltp_field"])
            self.assertEqual(h.provenance["retrieved_at_source"], "local_retrieval_clock")

        self.assertEqual(holdings[0].symbol, "RELIANCE")
        self.assertEqual(holdings[0].qty, 10)
        self.assertEqual(holdings[0].avg_price, 2400.0)
        self.assertEqual(holdings[0].exchange, "NSE")

    @patch("broker.paytm.paytm_broker.requests.get")
    def test_10_holdings_valid_current_price_and_broker_timestamp_preserved(self, mock_get):
        mock_get.return_value = _mock_response(
            200,
            {
                "timestamp": "2026-12-11T10:15:00+05:30",
                "data": [
                    {
                        "symbol": "TCS",
                        "quantity": 4,
                        "avg_price": 3800.0,
                        "current_price": 3950.0,
                        "exchange": "NSE",
                    }
                ],
            },
        )
        broker = _make_connected_paytm("PML_5566")
        holdings = broker.get_holdings()

        self.assertEqual(len(holdings), 1)
        h = holdings[0]
        self.assertEqual(h.avg_price, 3800.0)
        self.assertEqual(h.ltp, 3950.0)
        self.assertEqual(h.unrealized_pnl, 600.0)
        self.assertEqual(h.total_pnl, 600.0)
        self.assertTrue(h.price_available)
        self.assertEqual(h.data_availability, "AVAILABLE")
        self.assertEqual(h.broker_timestamp, "2026-12-11T10:15:00+05:30")
        self.assertEqual(h.provenance["ltp_field"], "current_price")
        self.assertEqual(h.provenance["broker_timestamp_field"], "timestamp")


if __name__ == "__main__":
    unittest.main()

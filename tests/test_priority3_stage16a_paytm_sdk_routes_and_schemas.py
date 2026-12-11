"""Isolated mocked tests for Stage 16-A Paytm official SDK routes and schemas."""

import math
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from broker.paytm.paytm_broker import PaytmBroker


def _make_broker(monkey_client_id="CLIENT_SDK_01"):
    with patch.dict(
        os.environ,
        {
            "PAYTM_API_KEY": "test_key",
            "PAYTM_API_SECRET": "test_secret",
            "PAYTM_ACCESS_TOKEN": "test_jwt",
        },
        clear=False,
    ):
        cfg = SimpleNamespace(get_paytm_client_id=lambda: monkey_client_id)
        broker = PaytmBroker(config=cfg)
        broker.is_connected = True
        broker._headers = {"x-jwt-token": "test_jwt"}
        return broker


def _mock_resp(status_code, payload):
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = b"{}"
    resp.json.return_value = payload
    resp.text = str(payload)
    return resp


class TestStage16APaytmSdkRoutesAndSchemas(unittest.TestCase):
    @patch("broker.paytm.paytm_broker.requests.get")
    def test_01_nested_funds_summary_preserves_sdk_fields_without_guessing(self, mock_get):
        broker = _make_broker("CID_101")
        mock_get.return_value = _mock_resp(
            200,
            {
                "data": {
                    "funds_summary": {
                        "adhoc_limit": 1000.0,
                        "funds_added": 5000.0,
                        "opening_balance": 25000.0,
                        "trade_balance": 30000.0,
                        "utilised_amount": 4500.0,
                        "withdrawal_balance": 25500.0,
                        "collaterals": 2000.0,
                        "timestamp": "2026-12-11T15:30:00+05:30",
                    }
                },
                "meta": {"request_id": "req-1"},
            },
        )

        funds = broker.get_funds()

        called_url = mock_get.call_args[0][0]
        self.assertTrue(called_url.endswith("/accounts/v1/funds/summary"))
        self.assertEqual(funds.account_id, "PAYTM:CID_101")
        self.assertEqual(funds.adhoc_limit, 1000.0)
        self.assertEqual(funds.funds_added, 5000.0)
        self.assertEqual(funds.opening_balance, 25000.0)
        self.assertEqual(funds.trade_balance, 30000.0)
        self.assertEqual(funds.utilised_amount, 4500.0)
        self.assertEqual(funds.withdrawal_balance, 25500.0)
        self.assertEqual(funds.collaterals, 2000.0)
        # Must NOT guess trade_balance == available_balance or utilised_amount == used_margin or fabricate total_capital
        self.assertIsNone(funds.available_cash)
        self.assertIsNone(funds.available_margin)
        self.assertIsNone(funds.used_margin)
        self.assertIsNone(funds.total_capital)
        self.assertIsNone(funds.collateral)
        self.assertEqual(funds.data_availability, "COMPLETE")
        self.assertEqual(funds.broker_timestamp, "2026-12-11T15:30:00+05:30")
        self.assertEqual(funds.provenance["trade_balance_field"], "data.funds_summary.trade_balance")

    @patch("broker.paytm.paytm_broker.requests.get")
    def test_02_nested_funds_missing_and_nonfinite_remain_none(self, mock_get):
        broker = _make_broker("CID_102")
        mock_get.return_value = _mock_resp(
            200,
            {
                "data": {
                    "funds_summary": {
                        "opening_balance": 10000.0,
                        "trade_balance": float("nan"),
                        "collaterals": None,
                    }
                }
            },
        )

        funds = broker.get_funds()
        self.assertEqual(funds.opening_balance, 10000.0)
        self.assertIsNone(funds.trade_balance)
        self.assertIsNone(funds.collaterals)
        self.assertIsNone(funds.adhoc_limit)
        self.assertIsNone(funds.utilised_amount)
        self.assertEqual(funds.data_availability, "PARTIAL")

    @patch("broker.paytm.paytm_broker.requests.get")
    def test_03_holdings_uses_official_route_and_parses_data_results(self, mock_get):
        broker = _make_broker("CID_103")
        mock_get.return_value = _mock_resp(
            200,
            {
                "data": {
                    "results": [
                        {
                            "nse_symbol": "RELIANCE",
                            "quantity": 10,
                            "cost_price": 2400.0,
                            "last_traded_price": 2500.0,
                            "isin": "INE002A01018",
                            "security_id": "2885",
                            "exchange": "NSE",
                        },
                        {
                            "nse_symbol": "TCS",
                            "quantity": 5,
                            "cost_price": 3500.0,
                            "last_traded_price": None,
                            "exchange": "NSE",
                        },
                    ]
                }
            },
        )

        holdings = broker.get_holdings()
        called_url = mock_get.call_args[0][0]
        self.assertTrue(called_url.endswith("/holdings/v1/get-user-holdings-data"))
        self.assertEqual(len(holdings), 2)

        h0 = holdings[0]
        self.assertEqual(h0.symbol, "RELIANCE")
        self.assertEqual(h0.qty, 10)
        self.assertEqual(h0.cost_price, 2400.0)
        self.assertEqual(h0.last_traded_price, 2500.0)
        self.assertEqual(h0.ltp, 2500.0)
        self.assertEqual(h0.unrealized_pnl, 1000.0)
        self.assertEqual(h0.account_id, "PAYTM:CID_103")
        self.assertEqual(h0.provenance["avg_price_field"], "cost_price")
        self.assertEqual(h0.provenance["ltp_field"], "last_traded_price")

        h1 = holdings[1]
        self.assertIsNone(h1.ltp)
        self.assertIsNone(h1.last_traded_price)
        self.assertIsNone(h1.unrealized_pnl)
        self.assertFalse(h1.price_available)
        self.assertEqual(h1.data_availability, "PRICE_UNAVAILABLE")

    @patch("broker.paytm.paytm_broker.requests.get")
    def test_04_positions_uses_official_route_and_parses_sdk_fields(self, mock_get):
        broker = _make_broker("CID_104")
        mock_get.return_value = _mock_resp(
            200,
            {
                "data": [
                    {
                        "client_id": "CID_104",
                        "symbol": "INFY",
                        "net_qty": 4,
                        "net_val": 6000.0,
                        "buy_avg": 1450.0,
                        "last_traded_price": 1500.0,
                        "realised_profit": 250.0,
                        "product": "I",
                        "exchange": "NSE",
                    },
                    {
                        "client_id": "CID_104",
                        "symbol": "SBIN",
                        "net_qty": 2,
                        "buy_avg": 800.0,
                        "last_traded_price": None,
                        "realised_profit": None,
                    },
                ]
            },
        )

        positions = broker.get_positions()
        called_url = mock_get.call_args[0][0]
        self.assertTrue(called_url.endswith("/orders/v1/position"))
        self.assertEqual(len(positions), 2)

        p0 = positions[0]
        self.assertEqual(p0.account_id, "PAYTM:CID_104")
        self.assertEqual(p0.broker_client_id, "CID_104")
        self.assertEqual(p0.net_val, 6000.0)
        self.assertEqual(p0.last_traded_price, 1500.0)
        self.assertEqual(p0.realised_profit, 250.0)
        self.assertEqual(p0.realized_pnl, 250.0)
        self.assertEqual(p0.unrealized_pnl, 200.0)
        self.assertEqual(p0.provenance["realized_pnl_field"], "realised_profit")
        self.assertEqual(p0.provenance["ltp_field"], "last_traded_price")

        p1 = positions[1]
        self.assertIsNone(p1.ltp)
        self.assertIsNone(p1.realized_pnl)
        self.assertIsNone(p1.unrealized_pnl)
        self.assertEqual(p1.data_availability, "PRICE_UNAVAILABLE")

    @patch("broker.paytm.paytm_broker.requests.get")
    def test_05_holdings_value_uses_official_route_and_preserves_cv_iv_timestamp(self, mock_get):
        broker = _make_broker("CID_105")
        mock_get.return_value = _mock_resp(
            200,
            {
                "data": {
                    "results": [
                        {"cv": 125000.5, "iv": 110000.0, "timestamp": "2026-12-11T15:30:00+05:30"}
                    ]
                }
            },
        )

        hv = broker.get_holdings_value()
        called_url = mock_get.call_args[0][0]
        self.assertTrue(called_url.endswith("/holdings/v1/get-holdings-value"))
        self.assertEqual(hv["account_id"], "PAYTM:CID_105")
        self.assertEqual(hv["data_availability"], "AVAILABLE")
        self.assertEqual(len(hv["results"]), 1)
        self.assertEqual(hv["results"][0]["cv"], 125000.5)
        self.assertEqual(hv["results"][0]["iv"], 110000.0)
        self.assertEqual(hv["results"][0]["timestamp"], "2026-12-11T15:30:00+05:30")
        self.assertEqual(hv["provenance"]["source"], "paytm_holdings_value_api")

    @patch("broker.paytm.paytm_broker.requests.get")
    def test_06_no_primary_or_placeholder_fallback_when_expected_client_id_missing(self, mock_get):
        broker = _make_broker("PRIMARY")
        self.assertIsNone(broker.expected_client_id)
        mock_get.return_value = _mock_resp(
            200,
            {"data": {"funds_summary": {"trade_balance": 1000.0}}},
        )
        funds = broker.get_funds()
        self.assertIsNone(funds.account_id)


if __name__ == "__main__":
    unittest.main()

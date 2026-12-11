"""
Priority 3 Stage 10: Isolated mocked tests for PaytmBroker.get_positions()
LTP integrity, P&L integrity, account_id, timestamps, and provenance.
"""

import math
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from broker.models.order import Position
from broker.paytm.paytm_broker import PaytmBroker


def _make_connected_paytm(client_id="PML_POS_10"):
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


class TestPaytmPositionsDataIntegrityStage10(unittest.TestCase):
    @patch("broker.paytm.paytm_broker.requests.get")
    def test_01_04_08_09_11_12_valid_position_preserves_ltp_pnl_identity_and_provenance(self, mock_get):
        mock_get.return_value = _mock_response(
            200,
            {
                "timestamp": "2026-12-11T11:00:00+05:30",
                "data": [
                    {
                        "symbol": "RELIANCE",
                        "net_qty": 10,
                        "buy_price": 2400.0,
                        "ltp": 2450.0,
                        "realized_pnl": 200.0,
                        "unrealized_pnl": 500.0,
                        "product": "I",
                        "exchange": "NSE",
                    }
                ],
            },
        )
        broker = _make_connected_paytm("PML_POS_10")
        positions = broker.get_positions()

        self.assertEqual(len(positions), 1)
        p = positions[0]
        self.assertIsInstance(p, Position)
        self.assertEqual(p.symbol, "RELIANCE")
        self.assertEqual(p.qty, 10)
        self.assertEqual(p.avg_price, 2400.0)
        self.assertEqual(p.ltp, 2450.0)
        self.assertEqual(p.realized_pnl, 200.0)
        self.assertEqual(p.unrealized_pnl, 500.0)
        self.assertEqual(p.total_pnl, 700.0)
        self.assertEqual(p.product, "I")
        self.assertEqual(p.exchange, "NSE")
        self.assertTrue(p.price_available)
        self.assertEqual(p.data_availability, "AVAILABLE")
        self.assertEqual(p.account_id, "PAYTM:PML_POS_10")
        self.assertEqual(p.broker_timestamp, "2026-12-11T11:00:00+05:30")
        self.assertIsNotNone(p.retrieved_at)
        self.assertEqual(p.provenance["source"], "paytm_positions_api")
        self.assertEqual(p.provenance["ltp_field"], "ltp")
        self.assertEqual(p.provenance["avg_price_field"], "buy_price")
        self.assertEqual(p.provenance["realized_pnl_field"], "realized_pnl")
        self.assertEqual(p.provenance["broker_timestamp_field"], "timestamp")
        self.assertEqual(p.provenance["retrieved_at_source"], "local_retrieval_clock")

    @patch("broker.paytm.paytm_broker.requests.get")
    def test_02_03_missing_nan_inf_ltp_remains_none_never_uses_buy_price(self, mock_get):
        mock_get.return_value = _mock_response(
            200,
            {
                "data": [
                    {"symbol": "INFY", "net_qty": 5, "buy_price": 1500.0},
                    {"symbol": "TCS", "net_qty": 3, "buy_price": 3800.0, "ltp": math.nan},
                    {"symbol": "SBIN", "net_qty": 8, "buy_price": 750.0, "ltp": math.inf},
                ]
            },
        )
        broker = _make_connected_paytm("PML_POS_20")
        positions = broker.get_positions()

        self.assertEqual(len(positions), 3)
        for p in positions:
            self.assertIsNone(p.ltp)
            self.assertFalse(p.price_available)
            self.assertEqual(p.data_availability, "PRICE_UNAVAILABLE")
            self.assertIsNone(p.realized_pnl)
            self.assertIsNone(p.unrealized_pnl)
            self.assertIsNone(p.total_pnl)
            self.assertIsNone(p.broker_timestamp)
            self.assertIsNotNone(p.retrieved_at)
            self.assertEqual(p.account_id, "PAYTM:PML_POS_20")
            self.assertIsNone(p.provenance["ltp_field"])

        self.assertEqual(positions[0].avg_price, 1500.0)
        self.assertEqual(positions[1].avg_price, 3800.0)
        self.assertEqual(positions[2].avg_price, 750.0)

    @patch("broker.paytm.paytm_broker.requests.get")
    def test_05_06_07_10_missing_realized_or_unrealized_pnl_stays_none_and_total_pnl_none(self, mock_get):
        mock_get.return_value = _mock_response(
            200,
            {
                "data": [
                    {
                        "symbol": "HDFCBANK",
                        "net_qty": 4,
                        "buy_price": 1600.0,
                        "ltp": 1650.0,
                        # realized_pnl omitted, unrealized_pnl omitted -> unrealized computed, realized None
                    },
                    {
                        "symbol": "ICICIBANK",
                        "net_qty": 6,
                        "buy_price": 1100.0,
                        "ltp": 1120.0,
                        "realized_pnl": 150.0,
                        "unrealized_pnl": math.nan,
                    },
                ]
            },
        )
        broker = _make_connected_paytm("PML_POS_30")
        positions = broker.get_positions()

        p0, p1 = positions
        self.assertIsNone(p0.realized_pnl)
        self.assertEqual(p0.unrealized_pnl, 200.0)
        self.assertIsNone(p0.total_pnl)
        self.assertEqual(p0.data_availability, "PARTIAL")
        self.assertEqual(p0.provenance["unrealized_pnl_field"], "computed_from_ltp_and_buy_price")

        self.assertEqual(p1.realized_pnl, 150.0)
        self.assertIsNone(p1.unrealized_pnl)
        self.assertIsNone(p1.total_pnl)
        self.assertEqual(p1.data_availability, "PARTIAL")


if __name__ == "__main__":
    unittest.main()

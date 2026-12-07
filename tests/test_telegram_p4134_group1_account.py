import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

BASE_DIR = Path(__file__).parent.parent.absolute()
sys.path.insert(0, str(BASE_DIR))

from broker.utils.exceptions import BrokerAuthError, NetworkTimeoutError, TokenExpiredError
from core.telegram_intelligence import TelegramIntelligence
import telegram_controller as tc


class TestP4134Group1AccountCommands(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.intel = TelegramIntelligence(
            rate_limit_file=Path(self.tmpdir.name) / "rl.json",
            db_path=Path(self.tmpdir.name) / "p4134.db",
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    # --- /broker (get_broker_summary) ---

    def test_01_broker_summary_valid_and_escaping(self):
        payload = {
            "activeBroker": "paytm",
            "availableBrokers": [
                {
                    "name": "paytm",
                    "displayName": "Paytm_Money*Test`1",
                    "connected": True,
                    "authenticated": True,
                    "health": "ONLINE",
                },
                {
                    "name": "dhan",
                    "displayName": "Dhan HQ",
                    "connected": False,
                    "authenticated": False,
                    "health": "AUTH_REQUIRED",
                },
            ],
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.get_broker_summary()
        self.assertIn("BROKER INTEGRATION SUMMARY", out)
        self.assertIn("Paytm\\_Money\\*Test\\`1", out)
        self.assertIn("CONNECTED` | `AUTHENTICATED", out)
        self.assertIn("DISCONNECTED` | `AUTH_REQUIRED", out)
        self.assertNotIn("75,000.00", out)

    def test_02_broker_summary_unavailable_and_malformed(self):
        for bad in ({}, None, "bad", {"availableBrokers": "not-a-list"}):
            with patch.object(self.intel, "_fetch_api", return_value=bad):
                out = self.intel.get_broker_summary()
            self.assertNotIn("75,000.00", out)
            self.assertIn("BROKER INTEGRATION SUMMARY", out)

        with patch.object(self.intel, "_fetch_api", side_effect=TimeoutError("timeout")):
            out = self.intel.get_broker_summary()
        self.assertIn("unavailable", out.lower())

    # --- /funds (get_broker_funds) ---

    def test_03_funds_valid_and_invalid_numeric(self):
        broker = MagicMock(is_connected=True)
        broker.get_funds.return_value = SimpleNamespace(
            available_cash=12345.5,
            available_margin=15000.0,
            used_margin=float("nan"),
            collateral=True,
        )
        bm = MagicMock(active_broker=broker)
        with patch("broker.broker_manager.BrokerManager", return_value=bm):
            out = self.intel.get_broker_funds()
        self.assertIn("12,345.50", out)
        self.assertIn("15,000.00", out)
        self.assertIn("N/A", out)
        self.assertNotIn("75,000.00", out)
        broker.place_order.assert_not_called()

    def test_04_funds_unconfigured_disconnected_auth_and_timeout(self):
        with patch("broker.broker_manager.BrokerManager", return_value=MagicMock(active_broker=None)):
            self.assertIn("No active broker configured", self.intel.get_broker_funds())

        with patch("broker.broker_manager.BrokerManager", return_value=MagicMock(active_broker=MagicMock(is_connected=False))):
            self.assertIn("Authentication required", self.intel.get_broker_funds())

        for exc, expected in (
            (BrokerAuthError("auth"), "authentication required"),
            (TokenExpiredError("exp"), "session expired"),
            (NetworkTimeoutError("to"), "timed out"),
        ):
            broker = MagicMock(is_connected=True)
            broker.get_funds.side_effect = exc
            with patch("broker.broker_manager.BrokerManager", return_value=MagicMock(active_broker=broker)):
                out = self.intel.get_broker_funds()
            self.assertIn(expected, out.lower())
            self.assertNotIn("75,000.00", out)

    # --- /holdings (get_broker_holdings) ---

    def test_05_holdings_valid_empty_malformed_and_length_limit(self):
        broker = MagicMock(is_connected=True)
        broker.get_holdings.return_value = [
            SimpleNamespace(symbol="TCS_A*1", qty=5, avg_price=3500.0, ltp=3600.0, unrealized_pnl=500.0),
            SimpleNamespace(symbol="BAD_NUM", qty=True, avg_price="bad", ltp=math.inf, unrealized_pnl=None),
        ]
        with patch("broker.broker_manager.BrokerManager", return_value=MagicMock(active_broker=broker)):
            out = self.intel.get_broker_holdings()
        self.assertIn("LIVE BROKER HOLDINGS", out)
        self.assertIn("TCS\\_A\\*1", out)
        self.assertIn("3,500.00", out)
        self.assertIn("N/A", out)
        self.assertNotIn("RELIANCE.NS", out)

        broker.get_holdings.return_value = []
        with patch("broker.broker_manager.BrokerManager", return_value=MagicMock(active_broker=broker)):
            self.assertIn("No live broker holdings found", self.intel.get_broker_holdings())

        broker.get_holdings.return_value = "invalid"
        with patch("broker.broker_manager.BrokerManager", return_value=MagicMock(active_broker=broker)):
            self.assertIn("invalid", self.intel.get_broker_holdings().lower())

        broker.get_holdings.return_value = [
            SimpleNamespace(symbol="S" * 400, qty=1, avg_price=10.0, ltp=10.0, unrealized_pnl=0.0)
            for _ in range(12)
        ]
        with patch("broker.broker_manager.BrokerManager", return_value=MagicMock(active_broker=broker)):
            self.assertLessEqual(len(self.intel.get_broker_holdings()), 3500)

    def test_06_holdings_auth_and_timeout(self):
        broker = MagicMock(is_connected=True)
        broker.get_holdings.side_effect = TokenExpiredError("expired")
        with patch("broker.broker_manager.BrokerManager", return_value=MagicMock(active_broker=broker)):
            self.assertIn("expired", self.intel.get_broker_holdings().lower())

        broker.get_holdings.side_effect = NetworkTimeoutError("timeout")
        with patch("broker.broker_manager.BrokerManager", return_value=MagicMock(active_broker=broker)):
            self.assertIn("timed out", self.intel.get_broker_holdings().lower())

    # --- /orders (get_broker_orders) ---

    def test_07_orders_valid_empty_auth_and_live_separation(self):
        payload = {
            "broker_connected": True,
            "status": "OK",
            "orders": [
                {
                    "order_id": "OID_1*2",
                    "symbol": "HDFCBANK.NS",
                    "transaction_type": "BUY",
                    "quantity": 10,
                    "price": 1650.25,
                    "status": "OPEN",
                }
            ],
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload) as mock_fetch:
            out = self.intel.get_broker_orders()
        mock_fetch.assert_called_once_with("/api/v1/orders/book")
        self.assertIn("LIVE BROKER ORDER BOOK", out)
        self.assertIn("OID\\_1\\*2", out)
        self.assertIn("HDFCBANK.NS", out)
        self.assertNotIn("ORD_PAYTM_9921", out)

        with patch.object(self.intel, "_fetch_api", return_value={"broker_connected": True, "orders": []}):
            self.assertIn("No live broker orders found", self.intel.get_broker_orders())

        with patch.object(self.intel, "_fetch_api", return_value={"broker_connected": False, "status": "BROKER_AUTH_ERROR"}):
            out_auth = self.intel.get_broker_orders()
        self.assertIn("BROKER\\_AUTH\\_ERROR", out_auth)
        self.assertNotIn("ORD_PAYTM_9921", out_auth)

    def test_08_orders_unavailable_malformed_and_timeout(self):
        for bad in ({}, None, "bad", {"broker_connected": True, "orders": "bad"}):
            with patch.object(self.intel, "_fetch_api", return_value=bad):
                out = self.intel.get_broker_orders()
            self.assertNotIn("ORD_PAYTM_9921", out)

        with patch.object(self.intel, "_fetch_api", side_effect=TimeoutError("to")):
            self.assertIn("unavailable", self.intel.get_broker_orders().lower())

    # --- Controller Auth & Outbound Suppression ---

    def test_09_group1_unauthorized_rejected_and_outbound_suppressed(self):
        cmds = ["/broker", "/funds", "/holdings", "/orders"]
        with patch.object(tc, "is_authorized", return_value=False), \
             patch.object(tc, "send_message") as mock_send, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "get_broker_summary") as m_b, \
             patch.object(tc.intel, "get_broker_funds") as m_f, \
             patch.object(tc.intel, "get_broker_holdings") as m_h, \
             patch.object(tc.intel, "get_broker_orders") as m_o:
            for c in cmds:
                tc.handle_text_command(c, "tok", "111")
            m_b.assert_not_called()
            m_f.assert_not_called()
            m_h.assert_not_called()
            m_o.assert_not_called()
            mock_send.assert_not_called()

        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
             patch("urllib.request.urlopen") as mock_urlopen, \
             patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "_fetch_api", return_value={}), \
             patch("broker.broker_manager.BrokerManager", return_value=MagicMock(active_broker=None)):
            for c in cmds:
                tc.handle_text_command(c, "123456:DUMMY_TOKEN_1234567890123", "987654321")
            mock_urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()

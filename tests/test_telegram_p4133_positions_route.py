import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BASE_DIR = Path(__file__).parent.parent.absolute()
sys.path.insert(0, str(BASE_DIR))

import telegram_controller as tc


class TestP4133PositionsRoute(unittest.TestCase):
    def test_01_single_authoritative_positions_route_in_controller(self):
        src = (BASE_DIR / "telegram_controller.py").read_text(encoding="utf-8")
        # Exactly one dispatch branch matching "/positions"
        dispatch_hits = [
            line for line in src.splitlines()
            if '"/positions"' in line and ("elif cmd" in line or "cmd in" in line)
        ]
        self.assertEqual(len(dispatch_hits), 1, f"Expected 1 /positions dispatch route, found: {dispatch_hits}")
        self.assertIn('"/open", "/positions"', dispatch_hits[0])
        self.assertNotIn("get_broker_positions()", src)

    def test_02_positions_dispatches_to_open_positions_not_broker_mock(self):
        with patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc, "send_message", return_value=True) as mock_send, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "get_open_positions_report", return_value="OPEN_POS_OK") as mock_open, \
             patch.object(tc.intel, "get_broker_positions") as mock_broker:
            tc.handle_text_command("/positions", "123456:DUMMY_TOKEN_1234567890123", "987654321")
            mock_open.assert_called_once()
            mock_broker.assert_not_called()
            mock_send.assert_called_with("123456:DUMMY_TOKEN_1234567890123", "987654321", "OPEN_POS_OK")

    def test_03_valid_open_positions_from_portfolio_api(self):
        portfolio_payload = {
            "positions": [
                {
                    "symbol": "INFY.NS",
                    "direction": "BUY",
                    "qty": 15,
                    "entry_price": 1500.0,
                    "cmp": 1540.0,
                    "sl": 1460.0,
                    "target": 1600.0,
                    "pnl": 600.0,
                }
            ]
        }
        with patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc, "send_message", return_value=True) as mock_send, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "_fetch_api", return_value=portfolio_payload):
            tc.handle_text_command("/positions", "123456:DUMMY_TOKEN_1234567890123", "987654321")
            reply = mock_send.call_args[0][2]
            self.assertIn("OPEN PAPER POSITIONS", reply)
            self.assertIn("INFY.NS", reply)
            self.assertIn("600.00", reply)
            self.assertNotIn("TVSMOTOR.NS", reply)

    def test_04_empty_positions_response(self):
        with patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc, "send_message", return_value=True) as mock_send, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "_fetch_api", return_value={"positions": []}):
            tc.handle_text_command("/positions", "123456:DUMMY_TOKEN_1234567890123", "987654321")
            reply = mock_send.call_args[0][2]
            self.assertIn("No active open positions", reply)
            self.assertNotIn("TVSMOTOR.NS", reply)

    def test_05_provider_unavailable_handled_safely(self):
        with patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc, "send_message", return_value=True) as mock_send, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "_fetch_api", side_effect=TimeoutError("backend timeout")):
            tc.handle_text_command("/positions", "123456:DUMMY_TOKEN_1234567890123", "987654321")
            reply = mock_send.call_args[0][2]
            self.assertIn("Portfolio data unavailable", reply)

    def test_06_unauthorized_command_and_callback_rejected(self):
        with patch.object(tc, "is_authorized", return_value=False), \
             patch.object(tc, "send_message") as mock_send, \
             patch.object(tc, "edit_message") as mock_edit, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "get_open_positions_report") as mock_open, \
             patch.object(tc.intel, "get_broker_positions") as mock_broker:
            tc.handle_text_command("/positions", "tok", "111")
            tc.handle_callback("action_port_positions", "cb1", 111, 10, "tok")
            tc.handle_callback("action_paper_orders", "cb2", 111, 10, "tok")
            mock_open.assert_not_called()
            mock_broker.assert_not_called()
            mock_edit.assert_not_called()
            mock_send.assert_not_called()

    def test_07_outbound_disabled_suppresses_delivery(self):
        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
             patch("urllib.request.urlopen") as mock_urlopen, \
             patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "_fetch_api", return_value={"positions": []}):
            tc.handle_text_command("/positions", "123456:DUMMY_TOKEN_1234567890123", "987654321")
            mock_urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BASE_DIR = Path(__file__).parent.parent.absolute()
sys.path.insert(0, str(BASE_DIR))

from core.telegram_intelligence import TelegramIntelligence
import telegram_controller as tc


class TestP4138TradingCommandsSafe(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.intel = TelegramIntelligence(
            rate_limit_file=Path(self.tmpdir.name) / "rl.json",
            db_path=Path(self.tmpdir.name) / "p4138.db",
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_01_trade_safe_non_executing_response(self):
        out = self.intel.execute_paper_trade_cmd("RELIANCE", "BUY")
        self.assertIn("Paper trade execution is not available through Telegram yet. No trade was placed.", out)
        self.assertNotIn("PAPER TRADE EXECUTED", out)
        self.assertNotIn("2,500.00", out)
        self.assertNotIn("Quantity", out)

    def test_02_preview_safe_read_only_response(self):
        out = self.intel.get_broker_order_preview("RELIANCE")
        self.assertIn("Order preview is currently unavailable because verified market price and margin data are not available. No order was placed.", out)
        self.assertNotIn("2,500.00", out)
        self.assertNotIn("25,000.00", out)
        self.assertNotIn("27.50", out)

    def test_03_close_safe_non_executing_response(self):
        out = self.intel.close_paper_trade_cmd("RELIANCE")
        self.assertIn("Position closing through Telegram is not implemented. No position was closed.", out)
        self.assertNotIn("PAPER POSITION CLOSED", out)
        self.assertNotIn("2,600.00", out)
        self.assertNotIn("992.50", out)

    def test_04_markdown_escaping_missing_inputs_and_length_limits(self):
        for fn in (
            self.intel.execute_paper_trade_cmd,
            self.intel.get_broker_order_preview,
            self.intel.close_paper_trade_cmd,
        ):
            out_special = fn("SYM_A*B`C")
            self.assertIn("SYM\\_A\\*B\\`C.NS", out_special)
            self.assertLessEqual(len(out_special), 3500)

            for empty in ("", None, "   "):
                out_empty = fn(empty)
                self.assertLessEqual(len(out_empty), 3500)
                self.assertNotIn("`.NS`", out_empty)

    def test_05_zero_execution_reachability_in_telegram_modules(self):
        forbidden = (
            "paytm_order_engine",
            "PaperTradingEngine",
            "place_order",
            "cancel_order",
            "/orders/execute",
            "/orders/preview",
            "/paper-trading/orders",
            "/paper-trading/positions",
        )
        for rel in ("telegram_controller.py", "core/telegram_service.py", "core/telegram_intelligence.py"):
            src = (BASE_DIR / rel).read_text(encoding="utf-8")
            for token in forbidden:
                self.assertNotIn(token, src, f"Forbidden execution reference '{token}' found in {rel}")

    def test_06_controller_dispatch_missing_arg_auth_and_outbound_suppression(self):
        with patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc, "send_message", return_value=True) as mock_send, \
             patch.object(tc.service, "audit_command"):
            tc.handle_text_command("/trade", "tok", "987654321")
            self.assertIn("No trade was placed.", mock_send.call_args[0][2])

            tc.handle_text_command("/preview", "tok", "987654321")
            self.assertIn("No order was placed.", mock_send.call_args[0][2])

            tc.handle_text_command("/close", "tok", "987654321")
            self.assertIn("No position was closed.", mock_send.call_args[0][2])

        with patch.object(tc, "is_authorized", return_value=False), \
             patch.object(tc, "send_message") as mock_send, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "execute_paper_trade_cmd") as m_t, \
             patch.object(tc.intel, "get_broker_order_preview") as m_p, \
             patch.object(tc.intel, "close_paper_trade_cmd") as m_c:
            for c in ("/trade RELIANCE", "/preview RELIANCE", "/close RELIANCE"):
                tc.handle_text_command(c, "tok", "111")
            m_t.assert_not_called()
            m_p.assert_not_called()
            m_c.assert_not_called()
            mock_send.assert_not_called()

        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
             patch("urllib.request.urlopen") as mock_urlopen, \
             patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc.service, "audit_command"):
            for c in ("/trade RELIANCE", "/preview RELIANCE", "/close RELIANCE"):
                tc.handle_text_command(c, "123456:DUMMY_TOKEN_1234567890123", "987654321")
            mock_urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()

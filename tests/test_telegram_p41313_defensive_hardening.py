import io
import math
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

BASE_DIR = Path(__file__).parent.parent.absolute()
sys.path.insert(0, str(BASE_DIR))

from core.telegram_intelligence import TelegramIntelligence
import telegram_controller as tc


def _http_err(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://api.telegram.org/bot/editMessageText", code, "err", {}, io.BytesIO(b""))


class TestP41313DefensiveHardening(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.intel = TelegramIntelligence(
            rate_limit_file=Path(self.tmpdir.name) / "rl.json",
            db_path=Path(self.tmpdir.name) / "p41313.db",
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    # --- Step A: edit_message() HTTP 400 fallback ---

    def test_01_edit_message_markdown_success_and_no_duplicate(self):
        ok_ctx = MagicMock()
        ok_ctx.__enter__.return_value = SimpleNamespace(status=200)
        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true"}), \
             patch("urllib.request.urlopen", return_value=ok_ctx) as mock_urlopen:
            self.assertTrue(tc.edit_message("123456:DUMMY_TOKEN_1234567890123", "987654321", 10, "hi"))
            mock_urlopen.assert_called_once()

    def test_02_edit_message_http_400_fallback_success_and_failure(self):
        ok_ctx = MagicMock()
        ok_ctx.__enter__.return_value = SimpleNamespace(status=200)
        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true"}), \
             patch("urllib.request.urlopen", side_effect=[_http_err(400), ok_ctx]) as mock_urlopen:
            self.assertTrue(tc.edit_message("123456:DUMMY_TOKEN_1234567890123", "987654321", 10, "bad_md*"))
            self.assertEqual(mock_urlopen.call_count, 2)
            second_body = mock_urlopen.call_args_list[1][0][0].data.decode("utf-8")
            self.assertNotIn("parse_mode", second_body)

        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true"}), \
             patch("urllib.request.urlopen", side_effect=[_http_err(400), _http_err(400)]) as mock_urlopen:
            self.assertFalse(tc.edit_message("123456:DUMMY_TOKEN_1234567890123", "987654321", 10, "bad"))
            self.assertEqual(mock_urlopen.call_count, 2)

    def test_03_edit_message_other_http_errors_timeout_and_outbound_disabled(self):
        for code in (401, 403, 429):
            with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true"}), \
                 patch("urllib.request.urlopen", side_effect=_http_err(code)) as mock_urlopen:
                self.assertFalse(tc.edit_message("123456:DUMMY_TOKEN_1234567890123", "987654321", 10, "hi"))
                mock_urlopen.assert_called_once()

        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true"}), \
             patch("urllib.request.urlopen", side_effect=TimeoutError("timeout")):
            self.assertFalse(tc.edit_message("123456:DUMMY_TOKEN_1234567890123", "987654321", 10, "hi"))

        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
             patch("urllib.request.urlopen") as mock_urlopen:
            self.assertFalse(tc.edit_message("123456:DUMMY_TOKEN_1234567890123", "987654321", 10, "hi"))
            mock_urlopen.assert_not_called()

    # --- Step B: format_order_event_alert() ---

    def test_04_format_order_event_alert_valid_missing_invalid_escaping_and_length(self):
        valid = self.intel.format_order_event_alert(
            "ORDER_EXECUTED",
            {"symbol": "INFY_A*1`", "price": 1500.5, "quantity": 10, "order_id": "OID_1*2", "status": "FILLED_OK"},
        )
        self.assertIn("ORDER EVENT: ORDER_EXECUTED", valid)
        self.assertIn("INFY\\_A\\*1\\`", valid)
        self.assertIn("1,500.50", valid)
        self.assertIn("Quantity: `10`", valid)
        self.assertIn("OID\\_1\\*2", valid)

        for bad_num in (None, True, False, "abc", float("nan"), math.inf):
            out = self.intel.format_order_event_alert("ORDER_SUBMISSION_UNKNOWN", {"symbol": "TCS", "price": bad_num, "quantity": bad_num})
            self.assertIn("Price: `N/A`", out)
            self.assertIn("Quantity: `N/A`", out)
            self.assertNotIn("Status:", out)

        big = self.intel.format_order_event_alert("ORDER_REJECTED", {"symbol": "TCS", "reason": "R" * 5000})
        self.assertLessEqual(len(big), 3500)

    # --- Step C: get_enterprise_dashboard() ---

    def test_05_enterprise_dashboard_none_malformed_and_no_fabricated_metrics(self):
        with patch.object(self.intel.service, "run_heartbeat_check", return_value=None), \
             patch.object(self.intel, "_fetch_api", side_effect=[None, {"qualified_results": [None, {"signal": None}]}, {"summary": {"initial_capital": None, "total_equity": True, "today_pnl": float("nan"), "overall_return_pct": math.inf, "open_positions_count": "bad"}}]):
            out = self.intel.get_enterprise_dashboard()
        self.assertIn("ENTERPRISE DASHBOARD", out)
        self.assertIn("N/A", out)
        self.assertNotIn("32.4", out)
        self.assertNotIn("100.0%", out)
        self.assertNotIn("100,000.00", out)
        self.assertNotIn("BULLISH", out)

    # --- Step D: get_open_positions_report() ---

    def test_06_open_positions_valid_malformed_none_escaping_and_length(self):
        for bad in (None, "bad", {}):
            with patch.object(self.intel, "_fetch_api", return_value=bad):
                out = self.intel.get_open_positions_report()
            self.assertIn("unavailable", out.lower())

        with patch.object(self.intel, "_fetch_api", return_value={"positions": "not-a-list"}):
            self.assertIn("No active open positions", self.intel.get_open_positions_report())

        payload = {
            "positions": [
                "bad-row",
                {
                    "symbol": "TCS_A*1",
                    "direction": "BUY",
                    "qty": True,
                    "entry_price": None,
                    "cmp": float("nan"),
                    "sl": math.inf,
                    "target": "bad",
                    "pnl": -250.5,
                },
            ]
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.get_open_positions_report()
        self.assertIn("OPEN PAPER POSITIONS", out)
        self.assertIn("TCS\\_A\\*1", out)
        self.assertIn("Qty: `N/A`", out)
        self.assertIn("-250.50", out)
        self.assertLessEqual(len(out), 3500)


if __name__ == "__main__":
    unittest.main()

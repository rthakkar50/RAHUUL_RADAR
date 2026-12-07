"""
Sprint M7 Unit Tests — Telegram Trading Intelligence Layer
Verifies Trade Alerts, Watchlist, Open Positions, Daily Summary, Order Alerts, Security, and Rate Limiting.
"""
import unittest
from unittest.mock import patch, MagicMock
import os
import json
import tempfile
from datetime import date

from core.telegram_intelligence import TelegramIntelligence
import telegram_controller


class TestSprintM7TelegramIntelligence(unittest.TestCase):

    def setUp(self):
        self.tmp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".json").name
        self.tmp_db = tempfile.NamedTemporaryFile(delete=False, suffix=".db").name
        self.now = [1_700_000_000.0]
        self.intel = TelegramIntelligence(
            rate_limit_file=self.tmp_file,
            db_path=self.tmp_db,
            clock=lambda: self.now[0],
        )

    def tearDown(self):
        for p in (self.tmp_file, self.tmp_db):
            if os.path.exists(p):
                os.remove(p)

    # ── Module 1: High Quality Trade Alerts & Filters ───────────────────────

    def test_high_quality_trade_alert_eligibility_success(self):
        setup = {
            "decision": "STRONG BUY",
            "score": 85.0,
            "confidence": 88.5,
            "risk_reward": 2.5,
            "passed_quality_gates": True,
            "symbol": "RELIANCE",
            "price": 2450.0,
            "sl": 2400.0
        }
        eligible, reason = self.intel.evaluate_trade_alert_eligibility(setup)
        self.assertTrue(eligible, f"Expected eligible, got: {reason}")

    def test_low_confidence_trade_alert_rejected(self):
        setup = {
            "decision": "STRONG BUY",
            "score": 85.0,
            "confidence": 75.0,  # Below 80%
            "risk_reward": 2.5,
            "passed_quality_gates": True
        }
        eligible, reason = self.intel.evaluate_trade_alert_eligibility(setup)
        self.assertFalse(eligible)
        self.assertIn("Confidence", reason)

    def test_low_rr_trade_alert_rejected(self):
        setup = {
            "decision": "STRONG BUY",
            "score": 85.0,
            "confidence": 90.0,
            "risk_reward": 1.5,  # Below 2.0
            "passed_quality_gates": True
        }
        eligible, reason = self.intel.evaluate_trade_alert_eligibility(setup)
        self.assertFalse(eligible)
        self.assertIn("Risk/Reward", reason)

    def test_non_strong_decision_rejected(self):
        setup = {
            "decision": "BUY",  # Not STRONG BUY
            "confidence": 90.0,
            "risk_reward": 2.5,
            "passed_quality_gates": True
        }
        eligible, reason = self.intel.evaluate_trade_alert_eligibility(setup)
        self.assertFalse(eligible)
        self.assertIn("STRONG BUY", reason)

    def test_trade_alert_formatting(self):
        setup = {
            "decision": "STRONG BUY",
            "symbol": "RELIANCE.NS",
            "price": 2450.0,
            "entry_price": 2450.0,
            "sl": 2400.0,
            "target_1": 2550.0,
            "target_2": 2600.0,
            "confidence": 88.5,
            "risk_reward": 2.5,
        }
        msg = self.intel.format_trade_alert(setup)
        self.assertIn("🟢 *STRONG BUY*", msg)
        self.assertIn("RELIANCE.NS", msg)
        self.assertIn("2,450.00", msg)
        self.assertIn("2,400.00", msg)
        self.assertIn("2,550.00", msg)
        self.assertIn("2,600.00", msg)

    def test_trade_alert_missing_and_none_targets_no_fabrication(self):
        # Missing target_1 and target_2 must render N/A, never 2550.0 or 2600.0
        msg_missing = self.intel.format_trade_alert({
            "decision": "STRONG BUY",
            "symbol": "TCS.NS",
            "entry_price": 3900.0,
            "sl": 3800.0,
        })
        self.assertIn("• *Target 1*: `N/A`", msg_missing)
        self.assertIn("• *Target 2*: `N/A`", msg_missing)
        self.assertNotIn("2,550.00", msg_missing)
        self.assertNotIn("2,600.00", msg_missing)

        # None targets must render N/A without TypeError
        msg_none = self.intel.format_trade_alert({
            "decision": "STRONG BUY",
            "symbol": "TCS.NS",
            "entry_price": 3900.0,
            "sl": 3800.0,
            "target_1": None,
            "target_2": None,
        })
        self.assertIn("• *Target 1*: `N/A`", msg_none)
        self.assertIn("• *Target 2*: `N/A`", msg_none)
        self.assertNotIn("2,550.00", msg_none)
        self.assertNotIn("2,600.00", msg_none)

    def test_trade_alert_non_numeric_and_zero_prices(self):
        msg_bad = self.intel.format_trade_alert({
            "signal": "STRONG SELL",
            "symbol": "INFY.NS",
            "entry_price": "invalid",
            "sl": "bad_sl",
            "target_1": "bad_t1",
            "target_2": float("nan"),
        })
        self.assertIn("• *Entry*: `N/A`", msg_bad)
        self.assertIn("• *Stop Loss*: `N/A`", msg_bad)
        self.assertIn("• *Target 1*: `N/A`", msg_bad)
        self.assertIn("• *Target 2*: `N/A`", msg_bad)

        # Missing entry and sl
        msg_missing_esl = self.intel.format_trade_alert({
            "signal": "STRONG BUY",
            "symbol": "INFY.NS",
            "target_1": 1600.0,
        })
        self.assertIn("• *Entry*: `N/A`", msg_missing_esl)
        self.assertIn("• *Stop Loss*: `N/A`", msg_missing_esl)
        self.assertIn("• *Target 1*: `₹1,600.00`", msg_missing_esl)
        self.assertIn("• *Target 2*: `N/A`", msg_missing_esl)

        # Valid zero values must be preserved as ₹0.00, not treated as missing
        msg_zero = self.intel.format_trade_alert({
            "signal": "STRONG BUY",
            "symbol": "INFY.NS",
            "entry_price": 0.0,
            "sl": 0.0,
            "target_1": 0.0,
            "target_2": 0,
        })
        self.assertIn("• *Entry*: `₹0.00`", msg_zero)
        self.assertIn("• *Stop Loss*: `₹0.00`", msg_zero)
        self.assertIn("• *Target 1*: `₹0.00`", msg_zero)
        self.assertIn("• *Target 2*: `₹0.00`", msg_zero)

    def test_trade_alert_markdown_escaping_and_unicode(self):
        msg = self.intel.format_trade_alert({
            "signal": "STRONG_BUY_*[TEST]`",
            "symbol": "M&M_FIN*[A]`",
            "entry_price": 1200.0,
            "sl": 1150.0,
            "target_1": 1300.0,
            "target_2": 1350.0,
        })
        # Static markdown headers preserved
        self.assertIn("🚨 *TRADE ALERT:", msg)
        self.assertIn("• *Signal*:", msg)
        # Dynamic characters escaped by TelegramService.escape_markdown
        self.assertIn("STRONG\\_BUY\\_\\*\\[TEST]\\`", msg)
        self.assertIn("M&M\\_FIN\\*\\[A]\\`.NS", msg)

        # Gujarati / Unicode preserved
        msg_uni = self.intel.format_trade_alert({
            "signal": "મજબૂત ખરીદી",
            "symbol": "રિલાયન્સ_NS",
            "entry_price": 2450.0,
            "sl": 2400.0,
            "target_1": 2550.0,
            "target_2": 2600.0,
        })
        self.assertIn("મજબૂત ખરીદી", msg_uni)
        self.assertIn("રિલાયન્સ\\_NS.NS", msg_uni)

    # ── Module 2: Watchlist (/watchlist) ────────────────────────────────────

    def test_watchlist_command_ranking(self):
        import sqlite3
        # Empty DB returns honest empty state (no mock stocks)
        empty_msg = self.intel.get_ranked_watchlist(limit=10)
        self.assertIn("No watchlist stocks configured", empty_msg)

        # Populated DB ranks real stored symbols
        conn = sqlite3.connect(self.tmp_db)
        conn.execute("CREATE TABLE IF NOT EXISTS telegram_watchlist (id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, added_at TEXT)")
        conn.execute("INSERT INTO telegram_watchlist (symbol, added_at) VALUES (?, ?)", ("DIVISLAB.NS", "2026-11-28"))
        conn.commit()
        conn.close()

        msg = self.intel.get_ranked_watchlist(limit=10)
        self.assertIn("1.", msg)
        self.assertIn("DIVISLAB.NS", msg)

    # ── Module 3: Open Positions (/positions) ────────────────────────────────

    def test_open_positions_report(self):
        with patch.object(self.intel, "_fetch_api", return_value={"positions": []}):
            msg = self.intel.get_open_positions_report()
        self.assertIn("OPEN POSITIONS", msg)

    # ── Module 4: Daily / EOD Summary ────────────────────────────────────────

    def test_daily_summary_formatting(self):
        with patch.object(
            self.intel,
            "_fetch_api",
            return_value={
                "summary": {"total_equity": 105000.0},
                "qualified_results": [{"symbol": "TCS.NS"}],
                "risk_status": "NORMAL",
            },
        ):
            msg = self.intel.generate_eod_report()
        self.assertIn("END-OF-DAY MARKET BRIEF", msg)
        self.assertIn("Swing Qualified", msg)

    # ── Module 5: Order Alerts ───────────────────────────────────────────────

    def test_order_event_alerts(self):
        details = {"symbol": "INFY", "quantity": 10, "price": 1500.0, "action": "BUY"}

        exec_msg = self.intel.format_order_event_alert("ORDER_EXECUTED", details)
        self.assertIn("ORDER EVENT: ORDER_EXECUTED", exec_msg)
        self.assertIn("INFY", exec_msg)

        details_hit = {"symbol": "INFY", "price": 1600.0, "pnl": 1000.0}
        tgt_msg = self.intel.format_order_event_alert("TARGET_HIT", details_hit)
        self.assertIn("ORDER EVENT: TARGET_HIT", tgt_msg)
        self.assertIn("1,600.00", tgt_msg)

        sl_msg = self.intel.format_order_event_alert("STOP_LOSS_HIT", details_hit)
        self.assertIn("ORDER EVENT: STOP_LOSS_HIT", sl_msg)

        rej_msg = self.intel.format_order_event_alert("ORDER_REJECTED", {"symbol": "TCS", "reason": "Insufficient funds"})
        self.assertIn("ORDER EVENT: ORDER_REJECTED", rej_msg)
        self.assertIn("TCS", rej_msg)

    # ── Module 6: Security (Token & Credential Redaction) ───────────────────

    def test_security_sanitization_never_exposes_tokens(self):
        jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4gRG9lIiwiaWF0IjoxNTE2MjM5MDIyfQ.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        raw_msg = f"Alert setup info: access_token: '{jwt}', api_secret='ABC123XYZ999'"
        clean_msg = TelegramIntelligence.sanitize_text(raw_msg)

        self.assertNotIn(jwt, clean_msg)
        self.assertIn("*************", clean_msg)
        self.assertNotIn("ABC123XYZ999", clean_msg)

    # ── Module 7: Rate Limiting (Max 10 trade alerts/day, 3/min) ────────────

    def test_rate_limiting_enforces_max_10_trade_alerts_per_day(self):
        for i in range(10):
            if i > 0 and i % 3 == 0:
                self.now[0] += 61.0
            self.assertTrue(self.intel.can_send_trade_alert(), f"Alert {i+1} should be allowed")
            self.intel._increment_trade_alert_count()

        # 11th alert must be rejected by daily rate limiter even after >60s
        self.now[0] += 61.0
        self.assertFalse(self.intel.can_send_trade_alert(), "11th alert must be rejected by rate limiter")

    # ── Controller Commands Integration ──────────────────────────────────────

    def test_telegram_controller_watchlist_positions_summary_commands(self):
        token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
        chat_id = "999888777"

        with patch("telegram_controller.get_config", return_value={"telegram_authorized_chat_id": chat_id}), \
             patch.object(telegram_controller.intel, "_fetch_api", return_value={"summary": {"realized_pnl": 0.0}, "positions": [], "qualified_results": []}):
            with patch("telegram_controller.send_message") as mock_send:
                telegram_controller.handle_command("/watchlist", token, chat_id)
                mock_send.assert_called_once()
                self.assertIn("WATCHLIST", mock_send.call_args[0][2])

            with patch("telegram_controller.send_message") as mock_send:
                telegram_controller.handle_command("/positions", token, chat_id)
                mock_send.assert_called_once()
                self.assertIn("OPEN POSITIONS", mock_send.call_args[0][2])

            with patch("telegram_controller.send_message") as mock_send:
                telegram_controller.handle_command("/eod_report", token, chat_id)
                mock_send.assert_called_once()
                self.assertIn("END-OF-DAY MARKET BRIEF", mock_send.call_args[0][2])

            with patch("telegram_controller.send_message") as mock_send:
                telegram_controller.handle_command("/dashboard", token, chat_id)
                mock_send.assert_called_once()
                self.assertIn("ENTERPRISE DASHBOARD", mock_send.call_args[0][2])

            with patch("telegram_controller.send_message") as mock_send:
                telegram_controller.handle_command("/market", token, chat_id)
                mock_send.assert_called_once()
                self.assertIn("MARKET COPILOT", mock_send.call_args[0][2])

            with patch.object(telegram_controller.intel, "generate_export_file", return_value="/tmp/portfolio_export.csv"), \
                 patch.object(telegram_controller.service, "send_document", return_value=True), \
                 patch("telegram_controller.send_message") as mock_send:
                telegram_controller.handle_command("/export", token, chat_id)
                mock_send.assert_called_once()
                self.assertIn("Export generated successfully", mock_send.call_args[0][2])


if __name__ == "__main__":
    unittest.main()

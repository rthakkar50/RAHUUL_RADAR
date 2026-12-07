#!/usr/bin/env python3
"""
Step 176: Regression Test Suite for Swing Telegram Credential Precedence & Log Redaction.

Tests:
1. Injected primary keys override central fallback.
2. Injected legacy keys override central primary keys.
3. Invalid injected token falls back to valid central token.
4. Invalid injected chat ID falls back to valid central chat ID.
5. Environment fallback still works.
6. Telegram delivery exception containing a fake token does not leak it into logs.
7. Scanner continues after Telegram delivery exception.
8. Existing WATCH/NEUTRAL/STRONG BUY/STRONG SELL eligibility remains unchanged.

All tests operate strictly offline with zero external network calls.
"""
import os
import sys
import unittest
import logging
from pathlib import Path
from unittest.mock import patch, MagicMock

BASE_DIR = Path(__file__).parent.parent.absolute()
sys.path.insert(0, str(BASE_DIR))

from application.swing_scanner_service import SwingScannerService
from core.telegram_service import TelegramService


class MockScanResult:
    """Mock scan result conforming to ScannerEngine output contract."""
    def __init__(self, symbol="RELIANCE.NS", price=2500.0, volume=100000, signal="BUY", score=85.0, confidence=85.0):
        self.symbol = symbol
        self.price = price
        self.volume = volume
        self.signal = signal
        self.adjusted_score = score
        self.confidence = confidence
        self.trend_direction = "STRONG_BULL"
        self.company_name = "Reliance Industries"
        self.sector = "Energy"
        self.momentum_score = 75.0
        self.relative_strength_score = 80.0
        self.composite_relative_strength = {"market_alpha": 80.0}
        self.breakdown_detail = {"Radar_Analysis": {}}


class TestStep176SwingAlertSecurity(unittest.TestCase):
    """Test suite for credential precedence and log redaction hardening in Swing Scanner."""

    def setUp(self):
        # Isolate environment
        self.env_patcher = patch.dict(os.environ, {}, clear=True)
        self.env_patcher.start()

        self.mock_stocks = [{"symbol": "RELIANCE.NS", "sector": "Energy", "company_name": "Reliance"}]

        self.mock_pipeline_res = {
            "recommended_entry": 2500.0,
            "stop_loss": 2400.0,
            "target_1": 2700.0,
            "target_2": 2800.0,
            "risk_reward": 2.0,
            "calibrated_confidence": 85.0,
            "reasons": ["High momentum breakout", "Strong volume expansion"],
            "Market Trend": "Strong Bullish"
        }

    def tearDown(self):
        self.env_patcher.stop()

    def _run_scanner_with_mocks(self, service, scan_result, mock_send):
        """Helper to execute swing scan with isolated dependencies."""
        mock_scanner_engine = MagicMock()
        mock_scanner_engine.scan_market.return_value = [scan_result]
        mock_scanner_engine.last_scan_stats = {
            "universe": 1, "engine_success": 1, "no_data": 0, "errors": 0, "excluded": 0
        }

        mock_mgr = MagicMock()
        mock_mgr.get_live_price.return_value = 2500.0
        mock_mgr.paytm = None
        mock_mgr.yahoo = None

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=self.mock_stocks), \
             patch("application.swing_scanner_service.MarketDataManager", return_value=mock_mgr), \
             patch("application.swing_scanner_service.ScannerEngine", return_value=mock_scanner_engine), \
             patch("core.master_signal_pipeline.MasterSignalPipeline.run", return_value=self.mock_pipeline_res), \
             patch("telegram_controller.send_message", mock_send):

            results = service.execute_swing_scan(market_data_manager=mock_mgr)
            return results

    def test_01_injected_primary_keys_override_central_fallback(self):
        """1. Injected primary keys (telegram_bot_token, telegram_authorized_chat_id) override central fallback."""
        injected_tok = "111111111:ABCdefGHIjklMNOpqrSTUvwxYZ_111111111"
        injected_chat = "100000001"

        central_tok = "999999999:ABCdefGHIjklMNOpqrSTUvwxYZ_999999999"
        central_chat = "900000009"

        service = SwingScannerService()
        service.config = {
            "telegram_bot_token": injected_tok,
            "telegram_authorized_chat_id": injected_chat
        }

        mock_send = MagicMock(return_value=True)
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        with patch.object(TelegramService, "resolve_credentials", return_value={"bot_token": central_tok, "chat_id": central_chat}), \
             patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible")):

            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertIn("qualified_results", results)
            mock_send.assert_called_once()
            called_token, called_chat, _ = mock_send.call_args[0]
            self.assertEqual(called_token, injected_tok, "Injected primary token must override central fallback")
            self.assertEqual(called_chat, injected_chat, "Injected primary chat ID must override central fallback")

    def test_02_injected_legacy_keys_override_central_primary_keys(self):
        """2. Injected legacy keys (telegram_token, telegram_chat_id) override central primary keys."""
        injected_legacy_tok = "222222222:ABCdefGHIjklMNOpqrSTUvwxYZ_222222222"
        injected_legacy_chat = "200000002"

        central_primary_tok = "999999999:ABCdefGHIjklMNOpqrSTUvwxYZ_999999999"
        central_primary_chat = "900000009"

        service = SwingScannerService()
        service.config = {
            "telegram_token": injected_legacy_tok,
            "telegram_chat_id": injected_legacy_chat
        }

        mock_send = MagicMock(return_value=True)
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        with patch.object(TelegramService, "resolve_credentials", return_value={"bot_token": central_primary_tok, "chat_id": central_primary_chat}), \
             patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible")):

            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertIn("qualified_results", results)
            mock_send.assert_called_once()
            called_token, called_chat, _ = mock_send.call_args[0]
            self.assertEqual(called_token, injected_legacy_tok, "Injected legacy token must take precedence over central primary key")
            self.assertEqual(called_chat, injected_legacy_chat, "Injected legacy chat ID must take precedence over central primary key")

    def test_03_invalid_injected_token_falls_back_to_valid_central_token(self):
        """3. Invalid/placeholder injected token falls back to valid central token."""
        valid_central_tok = "333333333:ABCdefGHIjklMNOpqrSTUvwxYZ_333333333"
        valid_chat = "300000003"

        service = SwingScannerService()
        service.config = {
            "telegram_bot_token": "your_telegram_bot_token_here",  # Invalid placeholder
            "telegram_authorized_chat_id": valid_chat
        }

        mock_send = MagicMock(return_value=True)
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        with patch.object(TelegramService, "resolve_credentials", return_value={"bot_token": valid_central_tok, "chat_id": valid_chat}), \
             patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible")):

            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertIn("qualified_results", results)
            mock_send.assert_called_once()
            called_token, called_chat, _ = mock_send.call_args[0]
            self.assertEqual(called_token, valid_central_tok, "Invalid injected token must fall back to valid central token")
            self.assertEqual(called_chat, valid_chat)

    def test_04_invalid_injected_chat_id_falls_back_to_valid_central_chat_id(self):
        """4. Invalid/placeholder injected chat ID falls back to valid central chat ID."""
        valid_tok = "444444444:ABCdefGHIjklMNOpqrSTUvwxYZ_444444444"
        valid_central_chat = "400000004"

        service = SwingScannerService()
        service.config = {
            "telegram_bot_token": valid_tok,
            "telegram_authorized_chat_id": "dummy_chat_id"  # Invalid placeholder
        }

        mock_send = MagicMock(return_value=True)
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        with patch.object(TelegramService, "resolve_credentials", return_value={"bot_token": valid_tok, "chat_id": valid_central_chat}), \
             patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible")):

            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertIn("qualified_results", results)
            mock_send.assert_called_once()
            called_token, called_chat, _ = mock_send.call_args[0]
            self.assertEqual(called_token, valid_tok)
            self.assertEqual(called_chat, valid_central_chat, "Invalid injected chat ID must fall back to valid central chat ID")

    def test_05_environment_fallback_still_works(self):
        """5. Environment-variable fallback works when no valid injected or central config exists."""
        env_tok = "555555555:ABCdefGHIjklMNOpqrSTUvwxYZ_555555555"
        env_chat = "500000005"

        os.environ["TELEGRAM_BOT_TOKEN"] = env_tok
        os.environ["TELEGRAM_CHAT_ID"] = env_chat

        service = SwingScannerService()
        service.config = {}  # Empty injected config

        mock_send = MagicMock(return_value=True)
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        # TelegramService naturally falls back to os.environ when config is empty
        with patch.object(TelegramService, "_read_raw_config", return_value={}), \
             patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible")):

            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertIn("qualified_results", results)
            mock_send.assert_called_once()
            called_token, called_chat, _ = mock_send.call_args[0]
            self.assertEqual(called_token, env_tok)
            self.assertEqual(called_chat, env_chat)

    def test_06_exception_log_redaction_prevents_token_leakage(self):
        """6. Telegram delivery exception containing a fake bot token does not leak it into logs."""
        fake_token_id = "9876543210"
        fake_token_hash = "AAHsecretTokenString1234567890123"
        fake_token = f"{fake_token_id}:{fake_token_hash}"

        service = SwingScannerService()
        service.config = {
            "telegram_bot_token": fake_token,
            "telegram_authorized_chat_id": "123456789"
        }

        # Exception simulating Telegram API error containing raw token in URL
        err_msg = f"HTTP 502 Bad Gateway: Failed calling https://api.telegram.org/bot{fake_token}/sendMessage"
        mock_send = MagicMock(side_effect=RuntimeError(err_msg))
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        with self.assertLogs("SwingScannerService", level="WARNING") as log_cm, \
             patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible")):

            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            # Scanner continues without raising
            self.assertIn("qualified_results", results)

            # Inspect logged warning messages
            logged_output = " ".join(log_cm.output)

            # Secret token parts must NOT appear
            self.assertNotIn(fake_token_id, logged_output, "Token ID must not appear in exception logs")
            self.assertNotIn(fake_token_hash, logged_output, "Token hash must not appear in exception logs")

            # Redacted marker and diagnostic information must be preserved
            self.assertIn("*************", logged_output, "Sanitized token must be replaced with asterisks")
            self.assertIn("HTTP 502 Bad Gateway", logged_output, "Diagnostic error details must be preserved")

    def test_07_scanner_continues_after_telegram_delivery_exception(self):
        """7. Scanner execution proceeds normally and returns complete result dict after Telegram exception."""
        service = SwingScannerService()
        service.config = {
            "telegram_bot_token": "777777777:ABCdefGHIjklMNOpqrSTUvwxYZ_777777777",
            "telegram_authorized_chat_id": "700000007"
        }

        mock_send = MagicMock(side_effect=TimeoutError("Telegram connection timed out after 10s"))
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        with patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible")):
            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertIn("qualified_results", results)
            self.assertEqual(len(results["qualified_results"]), 1)
            self.assertEqual(results["qualified_results"][0]["Symbol"], "RELIANCE.NS")
            self.assertIn(results["qualified_results"][0]["Signal"], ["BUY", "STRONG BUY"])

    def test_08_existing_eligibility_remains_unchanged(self):
        """8. Existing WATCH/NEUTRAL setups are filtered and do not trigger alert dispatch."""
        valid_tok = "888888888:ABCdefGHIjklMNOpqrSTUvwxYZ_888888888"
        valid_chat = "800000008"

        service = SwingScannerService()
        service.config = {
            "telegram_bot_token": valid_tok,
            "telegram_authorized_chat_id": valid_chat
        }

        mock_send = MagicMock(return_value=True)

        # Case A: WATCH signal setup
        scan_res_watch = MockScanResult(signal="WATCH", score=65.0, confidence=50.0)
        results = self._run_scanner_with_mocks(service, scan_res_watch, mock_send)
        self.assertIn("qualified_results", results)
        mock_send.assert_not_called()

        # Case B: NEUTRAL signal setup
        mock_send.reset_mock()
        scan_res_neutral = MockScanResult(signal="NEUTRAL", score=50.0, confidence=50.0)
        results = self._run_scanner_with_mocks(service, scan_res_neutral, mock_send)
        self.assertIn("qualified_results", results)
        mock_send.assert_not_called()


if __name__ == "__main__":
    unittest.main()

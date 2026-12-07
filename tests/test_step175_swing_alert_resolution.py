#!/usr/bin/env python3
"""
Step 175: Regression Test Suite for Swing Scanner Central Telegram Credential Integration.

Tests:
1. New config key resolution (telegram_bot_token, telegram_authorized_chat_id).
2. Legacy config key resolution (telegram_token, telegram_chat_id).
3. Environment-variable fallback (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID).
4. Missing credentials skip dispatch safely without crashing scan.
5. Invalid/placeholder credentials skip dispatch safely.
6. Existing STRONG BUY / STRONG SELL eligibility behavior is preserved (WATCH/NEUTRAL suppressed).
7. Telegram delivery exceptions do not crash scanner execution.
8. Existing scanner behavior remains compatible with default AppConfig and DI.

All tests operate strictly offline with zero external network calls.
"""
import os
import sys
import unittest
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


class TestStep175SwingAlertResolution(unittest.TestCase):
    """Test suite for Swing Scanner central credential integration."""

    def setUp(self):
        # Isolate environment
        self.env_patcher = patch.dict(os.environ, {}, clear=True)
        self.env_patcher.start()

        # Mock symbols returned by universe
        self.mock_stocks = [{"symbol": "RELIANCE.NS", "sector": "Energy", "company_name": "Reliance"}]

        # Standard pipeline result for high-conviction setup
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

    def test_01_new_config_key_works(self):
        """1. Injected self.config with new keys (telegram_bot_token, telegram_authorized_chat_id) dispatches alert."""
        valid_tok = "111111111:ABCdefGHIjklMNOpqrSTUvwxYZ_111111111"
        valid_chat = "987654321"

        service = SwingScannerService()
        service.config = {
            "telegram_bot_token": valid_tok,
            "telegram_authorized_chat_id": valid_chat
        }

        mock_send = MagicMock(return_value=True)
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        with patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible trade signal")):
            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertGreater(len(results), 0)
            mock_send.assert_called_once()
            called_token, called_chat, alert_msg = mock_send.call_args[0]
            self.assertEqual(called_token, valid_tok)
            self.assertEqual(called_chat, valid_chat)
            self.assertIn("RELIANCE.NS", alert_msg)

    def test_02_legacy_config_key_works(self):
        """2. Injected self.config with legacy keys (telegram_token, telegram_chat_id) dispatches alert."""
        valid_tok = "222222222:ABCdefGHIjklMNOpqrSTUvwxYZ_222222222"
        valid_chat = "876543210"

        service = SwingScannerService()
        service.config = {
            "telegram_token": valid_tok,
            "telegram_chat_id": valid_chat
        }

        mock_send = MagicMock(return_value=True)
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        with patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible trade signal")):
            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertGreater(len(results), 0)
            mock_send.assert_called_once()
            called_token, called_chat, _ = mock_send.call_args[0]
            self.assertEqual(called_token, valid_tok)
            self.assertEqual(called_chat, valid_chat)

    def test_03_environment_variable_fallback_works(self):
        """3. When self.config has no credentials, environment variables are used as fallback."""
        env_tok = "333333333:ABCdefGHIjklMNOpqrSTUvwxYZ_333333333"
        env_chat = "765432109"

        os.environ["TELEGRAM_BOT_TOKEN"] = env_tok
        os.environ["TELEGRAM_CHAT_ID"] = env_chat

        service = SwingScannerService()
        service.config = {}  # Empty in-memory config

        mock_send = MagicMock(return_value=True)
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        with patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible trade signal")):
            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertGreater(len(results), 0)
            mock_send.assert_called_once()
            called_token, called_chat, _ = mock_send.call_args[0]
            self.assertEqual(called_token, env_tok)
            self.assertEqual(called_chat, env_chat)

    def test_04_missing_credentials_skip_dispatch_safely(self):
        """4. Missing credentials skip dispatch safely without failing scan."""
        service = SwingScannerService()
        service.config = {}  # Empty config, empty env

        mock_send = MagicMock(return_value=True)
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        # Mock central service to report no config from disk
        with patch.object(TelegramService, "_read_raw_config", return_value={}), \
             patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible trade signal")):
            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertGreater(len(results), 0)
            mock_send.assert_not_called()

    def test_05_invalid_credentials_skip_dispatch_safely(self):
        """5. Placeholder or malformed tokens skip dispatch safely."""
        service = SwingScannerService()
        service.config = {
            "telegram_bot_token": "your_telegram_bot_token_here",
            "telegram_authorized_chat_id": "your_chat_id_here"
        }

        mock_send = MagicMock(return_value=True)
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        with patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible trade signal")):
            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertGreater(len(results), 0)
            mock_send.assert_not_called()

    def test_06_eligibility_preserves_filtering_for_watch_neutral(self):
        """6. Existing eligibility gate prevents alerts for WATCH or NEUTRAL setups."""
        valid_tok = "111111111:ABCdefGHIjklMNOpqrSTUvwxYZ_111111111"
        valid_chat = "987654321"

        service = SwingScannerService()
        service.config = {
            "telegram_bot_token": valid_tok,
            "telegram_authorized_chat_id": valid_chat
        }

        mock_send = MagicMock(return_value=True)
        # ScanResult with WATCH signal
        scan_res = MockScanResult(signal="WATCH", score=65.0, confidence=50.0)

        # Do NOT mock evaluate_trade_alert_eligibility; test real TelegramIntelligence filtering
        results = self._run_scanner_with_mocks(service, scan_res, mock_send)

        self.assertGreater(len(results), 0)
        # WATCH signals must be suppressed by the real evaluate_trade_alert_eligibility gate
        mock_send.assert_not_called()

    def test_07_delivery_exceptions_do_not_crash_scanner(self):
        """7. Exceptions during Telegram send_message do not crash scanner execution."""
        valid_tok = "111111111:ABCdefGHIjklMNOpqrSTUvwxYZ_111111111"
        valid_chat = "987654321"

        service = SwingScannerService()
        service.config = {
            "telegram_bot_token": valid_tok,
            "telegram_authorized_chat_id": valid_chat
        }

        mock_send = MagicMock(side_effect=RuntimeError("Simulated Telegram API network timeout"))
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        with patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible trade signal")):
            # Scanner must catch the exception gracefully and return valid results
            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertIn("qualified_results", results)
            self.assertGreater(len(results["qualified_results"]), 0)
            self.assertEqual(results["qualified_results"][0]["Symbol"], "RELIANCE.NS")
            mock_send.assert_called_once()

    def test_08_existing_scanner_compatibility_with_appconfig_object(self):
        """8. Compatible with standard AppConfig instance object as self.config."""
        valid_tok = "444444444:ABCdefGHIjklMNOpqrSTUvwxYZ_444444444"
        valid_chat = "654321098"

        service = SwingScannerService()
        # Set attributes on the existing AppConfig instance
        service.config.telegram_bot_token = valid_tok
        service.config.telegram_chat_id = valid_chat

        mock_send = MagicMock(return_value=True)
        scan_res = MockScanResult(signal="STRONG BUY", score=88.0, confidence=85.0)

        with patch("core.telegram_intelligence.TelegramIntelligence.evaluate_trade_alert_eligibility", return_value=(True, "Eligible trade signal")):
            results = self._run_scanner_with_mocks(service, scan_res, mock_send)

            self.assertGreater(len(results), 0)
            mock_send.assert_called_once()
            called_token, called_chat, _ = mock_send.call_args[0]
            self.assertEqual(called_token, valid_tok)
            self.assertEqual(called_chat, valid_chat)


if __name__ == "__main__":
    unittest.main()

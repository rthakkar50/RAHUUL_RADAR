import logging
import unittest
from unittest.mock import MagicMock, patch
from core.telegram_service import TelegramService

class HeartbeatTests(unittest.TestCase):
    def setUp(self):
        self.service = TelegramService.__new__(TelegramService)
        self.service.logger = logging.getLogger("heartbeat-test")
        self.service._last_subsystem_states = {n: None for n in ("api", "db", "scanner", "paper")}
        self.service._heartbeat_failures = {n: 0 for n in self.service._last_subsystem_states}
        self.service.send_message = MagicMock()
        self.service.get_config = lambda: {"telegram_authorized_chat_id": "test"}

    def probe(self, result):
        resolver = MagicMock()
        resolver.fetch_api_with_retry.return_value = result
        with patch("core.backend_url_resolver.BackendUrlResolver.get_instance", return_value=resolver), \
             patch("core.telegram_service.os.path.exists", return_value=True), \
             patch.object(self.service, "connect_db") as db:
            db.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = (1,)
            return self.service.run_heartbeat_check("test-token")

    def test_transport_failure_does_not_mark_components_offline(self):
        resolver = MagicMock()
        resolver.fetch_api_with_retry.side_effect = TimeoutError()
        with patch("core.backend_url_resolver.BackendUrlResolver.get_instance", return_value=resolver), \
             patch("core.telegram_service.os.path.exists", return_value=True), \
             patch.object(self.service, "connect_db") as db:
            db.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = (1,)
            for _ in range(3):
                result = self.service.run_heartbeat_check("test-token")
        self.assertFalse(result["api"])
        self.assertIsNone(result["scanner"])
        self.assertIsNone(result["paper"])
        self.assertTrue(self.service._last_subsystem_states["db"])
        self.assertEqual(self.service.send_message.call_count, 1)
        self.assertIn("API", self.service.send_message.call_args.args[2])

    def test_flapping_and_recovery(self):
        good = {"status":"online", "scanner_health":"HEALTHY", "paper_trading_health":"HEALTHY"}
        bad = {**good, "scanner_health":"UNHEALTHY"}
        self.probe(good)
        self.probe(bad)
        self.probe(good)
        self.assertEqual(self.service.send_message.call_count, 0)
        for _ in range(4):
            self.probe(bad)
        self.assertEqual(self.service.send_message.call_count, 1)
        self.assertIn("SCANNER", self.service.send_message.call_args.args[2])
        self.probe(good)
        self.probe(good)
        self.assertEqual(self.service.send_message.call_count, 2)

    def test_unknown_does_not_recover_or_confirm_failure(self):
        good = {"status":"online", "scanner_health":"HEALTHY", "paper_trading_health":"HEALTHY"}
        bad = {**good, "paper_trading_health":"UNHEALTHY"}
        unknown = {**good, "paper_trading_health":"STALE"}
        self.probe(good)
        self.probe(bad)
        self.probe(unknown)
        for _ in range(3):
            self.probe(bad)
        self.probe(unknown)
        self.assertFalse(self.service._last_subsystem_states["paper"])
        self.assertEqual(self.service.send_message.call_count, 1)
        self.probe(good)
        self.assertEqual(self.service.send_message.call_count, 2)

    def test_missing_fields_are_unknown_not_healthy(self):
        result = self.probe({"status":"online"})
        self.assertIsNone(result["scanner"])
        self.assertIsNone(result["paper"])
        self.assertEqual(self.service.send_message.call_count, 0)

    def test_database_failure_is_independent(self):
        resolver = MagicMock()
        resolver.fetch_api_with_retry.return_value = {"status":"online", "scanner_health":"HEALTHY", "paper_trading_health":"HEALTHY"}
        with patch("core.backend_url_resolver.BackendUrlResolver.get_instance", return_value=resolver), \
             patch("core.telegram_service.os.path.exists", return_value=False):
            for _ in range(3):
                result = self.service.run_heartbeat_check("test-token")
        self.assertFalse(result["db"])
        self.assertTrue(result["api"])
        self.assertEqual(self.service.send_message.call_count, 1)
        self.assertIn("DB", self.service.send_message.call_args.args[2])

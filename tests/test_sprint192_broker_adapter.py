import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BASE_DIR = Path(__file__).parent.parent.absolute()
sys.path.insert(0, str(BASE_DIR))

from core.telegram_intelligence import TelegramIntelligence

class TestSprint192BrokerAdapter(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.intel = TelegramIntelligence.get_instance()

    def test_01_broker_summary(self):
        with patch("core.backend_url_resolver.BackendUrlResolver.fetch_api_with_retry", return_value={}):
            summary = self.intel.get_broker_summary()
        self.assertIn("BROKER", summary.upper())

    def test_02_broker_funds(self):
        funds = self.intel.get_broker_funds()
        self.assertIn("FUNDS", funds.upper())

    def test_03_broker_holdings(self):
        holdings = self.intel.get_broker_holdings()
        self.assertIn("HOLDINGS", holdings.upper())

    def test_04_broker_order_preview(self):
        preview = self.intel.get_broker_order_preview("RELIANCE.NS")
        self.assertIn("ORDER PREVIEW", preview.upper())
        self.assertIn("RELIANCE.NS", preview)

if __name__ == "__main__":
    unittest.main()

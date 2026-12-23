import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BASE_DIR = Path(__file__).parent.parent.absolute()
sys.path.insert(0, str(BASE_DIR))

from core.telegram_intelligence import TelegramIntelligence

class TestSprint191Analytics(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.intel = TelegramIntelligence.get_instance()

    def test_01_analytics_report(self):
        with patch(
            "core.backend_url_resolver.BackendUrlResolver.fetch_api_with_retry",
            return_value={"total_trades": 5, "win_rate": 60.0, "profit_factor": 1.8, "expectancy": 250.0},
        ):
            rep = self.intel.get_analytics_report()
        self.assertIn("PERFORMANCE ANALYTICS", rep)

    def test_02_strategy_report(self):
        rep = self.intel.get_strategy_report()
        self.assertIn("STRATEGY", rep.upper())

    def test_03_heatmap_report(self):
        with patch("core.backend_url_resolver.BackendUrlResolver.fetch_api_with_retry", return_value={}):
            rep = self.intel.get_heatmap_report()
        self.assertIn("HEATMAP", rep.upper())

    def test_04_replay_report(self):
        rep = self.intel.get_replay_report()
        self.assertIn("REPLAY", rep.upper())

if __name__ == "__main__":
    unittest.main()

import asyncio
import unittest
from unittest.mock import patch

import api.main as api_main


class TestStage14APortfolioOptimizer(unittest.TestCase):
    def test_reads_open_positions_and_populates_allocations(self):
        fake_portfolio = {
            "summary": {"total_portfolio_value": 200000.0},
            "open_positions": [
                {"symbol": "INFY.NS", "sector": "IT", "qty": 20, "cmp": 1500.0},
                {"symbol": "RELIANCE.NS", "sector": "Energy", "qty": 10, "cmp": 3000.0},
            ],
            "closed_positions": [],
        }
        fake_risk = {"risk_metrics": {"margin_used_pct": 30.0}}

        with patch("api.main.get_portfolio", return_value=fake_portfolio), \
             patch("api.main.get_risk_report", return_value=fake_risk), \
             patch("api.main._get_provider_metadata", return_value={"provider_health": "HEALTHY"}):
            res = asyncio.run(api_main.get_ai_portfolio_optimizer_analysis())

        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(res["allocations"]), 2)
        self.assertEqual(res["health_metrics"]["sectorBalanceScore"], 40.0)
        self.assertEqual(res["health_metrics"]["totalPortfolioValue"], 200000.0)
        self.assertIn("swingAllocationPct", res["health_metrics"])
        self.assertIn("estimatedLoss", res["stress_test"][0])

    def test_empty_open_positions_returns_empty_state(self):
        fake_portfolio = {
            "summary": {"total_portfolio_value": 100000.0},
            "open_positions": [],
            "closed_positions": [],
        }
        with patch("api.main.get_portfolio", return_value=fake_portfolio), \
             patch("api.main.get_risk_report", return_value={}), \
             patch("api.main._get_provider_metadata", return_value={"provider_health": "HEALTHY"}):
            res = asyncio.run(api_main.get_ai_portfolio_optimizer_analysis())

        self.assertEqual(res["allocations"], [])
        self.assertEqual(res["health_metrics"]["cashAllocationPct"], 100.0)


if __name__ == "__main__":
    unittest.main()

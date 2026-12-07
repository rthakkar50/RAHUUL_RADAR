import math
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


class TestP4135Group2MarketCommands(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.intel = TelegramIntelligence(
            rate_limit_file=Path(self.tmpdir.name) / "rl.json",
            db_path=Path(self.tmpdir.name) / "p4135.db",
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    # --- /market & /marketai (get_market_intelligence_report) ---

    def test_01_market_valid_stale_and_escaping(self):
        payload = {
            "market_status": "OPEN",
            "provider": "Paytm_Live*1`",
            "timestamp": "2026-11-30T10:00:00+05:30",
            "stale": True,
            "market_summary": {"nifty_ltp": 24800.5, "bias": "BULLISH_TEST"},
            "scanner_health": {"status": "SYNCED"},
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.get_market_intelligence_report()
        self.assertIn("MARKET COPILOT", out)
        self.assertIn("Paytm\\_Live\\*1\\`", out)
        self.assertIn("Stale", out)
        self.assertIn("24800.5", out)
        self.assertNotIn("84/100", out)

    def test_02_market_unavailable_empty_malformed_and_timeout(self):
        for bad in ({}, None, "bad", {"market_summary": "bad"}):
            with patch.object(self.intel, "_fetch_api", return_value=bad):
                out = self.intel.get_market_intelligence_report()
            self.assertIn("MARKET COPILOT", out)
            self.assertIn("unavailable", out.lower())
            self.assertNotIn("84/100", out)

        with patch.object(self.intel, "_fetch_api", side_effect=TimeoutError("timeout")):
            out = self.intel.get_market_intelligence_report()
        self.assertIn("unavailable", out.lower())

    # --- /heatmap (get_heatmap_report) ---

    def test_03_heatmap_valid_empty_stale_and_length(self):
        payload = {
            "stale": True,
            "qualified_results": [
                {"symbol": "TCS.NS", "sector": "IT_Tech*1", "signal": "BUY"},
                {"symbol": "INFY.NS", "sector": "IT_Tech*1", "signal": "STRONG BUY"},
                {"symbol": "SBIN.NS", "sector": "Banking", "signal": "SELL"},
            ],
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.get_heatmap_report()
        self.assertIn("SCANNER SECTOR HEATMAP", out)
        self.assertIn("IT\\_Tech\\*1", out)
        self.assertIn("`2` signals (`BUY: 2` | `SELL: 0`)", out)
        self.assertIn("Stale", out)
        self.assertNotIn("+₹4,500", out)

        with patch.object(self.intel, "_fetch_api", return_value={"qualified_results": []}):
            self.assertIn("No qualified scanner signals", self.intel.get_heatmap_report())

        with patch.object(self.intel, "_fetch_api", side_effect=TimeoutError("to")):
            self.assertIn("unavailable", self.intel.get_heatmap_report().lower())

        big = {"qualified_results": [{"sector": f"SEC_{i}_" + ("X" * 500), "signal": "BUY"} for i in range(10)]}
        with patch.object(self.intel, "_fetch_api", return_value=big):
            self.assertLessEqual(len(self.intel.get_heatmap_report()), 3500)

    # --- /analytics & /report (get_analytics_report) ---

    def test_04_analytics_valid_invalid_numerics_and_unavailable(self):
        payload = {
            "total_trades": 12,
            "open_trades": 2,
            "closed_trades": 10,
            "win_rate": 60.0,
            "loss_rate": 40.0,
            "profit_factor": float("nan"),
            "expectancy": True,
            "maximum_drawdown": math.inf,
            "sharpe_ratio": "bad",
            "timestamp": "2026-11-30T17:00:00",
            "stale": True,
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload) as mock_fetch:
            out = self.intel.get_analytics_report()
        mock_fetch.assert_called_once_with("/api/v1/paper-trading/performance")
        self.assertIn("PAPER TRADING PERFORMANCE ANALYTICS", out)
        self.assertIn("60.00%", out)
        self.assertIn("Unavailable", out)
        self.assertIn("N/A", out)
        self.assertIn("Stale", out)
        self.assertNotIn("2.45", out)
        self.assertNotIn("100.0%", out)

        for bad in ({}, None, "bad"):
            with patch.object(self.intel, "_fetch_api", return_value=bad):
                self.assertIn("unavailable", self.intel.get_analytics_report().lower())

        with patch.object(self.intel, "_fetch_api", side_effect=PermissionError("401 unauthorized")):
            self.assertIn("unavailable", self.intel.get_analytics_report().lower())

    # --- /regime, /marketbreadth, /sectors ---

    def test_05_regime_breadth_and_sectors_truthful(self):
        with patch.object(self.intel, "_fetch_api", return_value={"regime": "SIDEWAYS", "source": "macro", "timestamp": "2026-11-30"}):
            out = self.intel.get_market_regime_report()
        self.assertIn("SIDEWAYS", out)
        self.assertNotIn("VIX: 13.4", out)

        with patch.object(self.intel, "_fetch_api", return_value={}):
            self.assertIn("unavailable", self.intel.get_market_regime_report().lower())

        breadth = self.intel.get_market_breadth_report()
        self.assertIn("not implemented", breadth.lower())
        self.assertNotIn("142", breadth)

        sectors = self.intel.get_sector_rotation_report()
        self.assertIn("not implemented", sectors.lower())
        self.assertNotIn("850 Cr", sectors)

    # --- Controller Auth & Outbound Suppression ---

    def test_06_group2_unauthorized_rejected_and_outbound_suppressed(self):
        cmds = ["/market", "/marketai", "/heatmap", "/analytics", "/report", "/regime", "/sectors", "/marketbreadth"]
        with patch.object(tc, "is_authorized", return_value=False), \
             patch.object(tc, "send_message") as mock_send, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "get_market_intelligence_report") as m_m, \
             patch.object(tc.intel, "get_heatmap_report") as m_h, \
             patch.object(tc.intel, "get_analytics_report") as m_a:
            for c in cmds:
                tc.handle_text_command(c, "tok", "111")
            m_m.assert_not_called()
            m_h.assert_not_called()
            m_a.assert_not_called()
            mock_send.assert_not_called()

        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
             patch("urllib.request.urlopen") as mock_urlopen, \
             patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "_fetch_api", return_value={}):
            for c in cmds:
                tc.handle_text_command(c, "123456:DUMMY_TOKEN_1234567890123", "987654321")
            mock_urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()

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


class TestP41314RemainingMocks(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.intel = TelegramIntelligence(
            rate_limit_file=Path(self.tmpdir.name) / "rl.json",
            db_path=Path(self.tmpdir.name) / "p41314.db",
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_01_closed_positions_valid_empty_malformed_and_escaping(self):
        payload = {
            "trades": [
                {"symbol": "INFY_A*1", "action": "BUY", "entry_price": 1500.0, "exit_price": 1560.0, "pnl": 600.0},
                {"symbol": "BAD", "action": "SELL", "entry_price": None, "exit_price": float("nan"), "pnl": True},
            ]
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.get_closed_positions_report()
        self.assertIn("CLOSED TRADE HISTORY", out)
        self.assertIn("INFY\\_A\\*1", out)
        self.assertIn("1,560.00", out)
        self.assertIn("N/A", out)

        with patch.object(self.intel, "_fetch_api", return_value={"trades": []}):
            self.assertIn("No closed trades recorded", self.intel.get_closed_positions_report())

        for bad in ({}, None, "bad", {"trades": "bad"}):
            with patch.object(self.intel, "_fetch_api", return_value=bad):
                out_bad = self.intel.get_closed_positions_report()
            self.assertTrue("unavailable" in out_bad.lower() or "no closed" in out_bad.lower())

        big = {"trades": [{"symbol": "S" * 450, "action": "BUY"} for _ in range(10)]}
        with patch.object(self.intel, "_fetch_api", return_value=big):
            self.assertLessEqual(len(self.intel.get_closed_positions_report()), 3500)

    def test_02_performance_and_statistics_use_live_paper_analytics(self):
        payload = {"total_trades": 4, "open_trades": 1, "closed_trades": 3, "win_rate": 66.67, "loss_rate": 33.33, "profit_factor": 1.9, "expectancy": 250.0, "maximum_drawdown": 2.1, "sharpe_ratio": 1.4}
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.get_performance_report()
            out_stat = self.intel.get_statistics_report()
        self.assertEqual(out, out_stat)
        self.assertIn("PAPER TRADING PERFORMANCE ANALYTICS", out)
        self.assertIn("66.67%", out)
        self.assertNotIn("100.0%", out)
        self.assertNotIn("2.45", out)

        with patch.object(self.intel, "_fetch_api", side_effect=TimeoutError("to")):
            self.assertIn("unavailable", self.intel.get_performance_report().lower())

    def test_03_journal_valid_empty_stale_malformed_and_no_fabricated_tcs(self):
        payload = {
            "stale": True,
            "journal_entries": [
                {"symbol": "HDFC_A*1", "result": "WIN", "entry_price": 1600.0, "pnl": 400.0, "trade_date": "2026-11-30"},
                {"symbol": "BAD", "result": "OPEN", "entry_price": math.inf, "pnl": False, "trade_date": None},
            ],
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.get_journal_report()
        self.assertIn("PAPER TRADING JOURNAL", out)
        self.assertIn("HDFC\\_A\\*1", out)
        self.assertIn("Stale", out)
        self.assertIn("N/A", out)
        self.assertNotIn("3,850", out)

        with patch.object(self.intel, "_fetch_api", return_value={"journal_entries": []}):
            out_empty = self.intel.get_journal_report()
        self.assertIn("No paper trading journal entries", out_empty)
        self.assertNotIn("TCS.NS", out_empty)

        with patch.object(self.intel, "_fetch_api", side_effect=PermissionError("401")):
            self.assertIn("unavailable", self.intel.get_journal_report().lower())

    def test_04_exposure_and_sector_truthful(self):
        exp_payload = {"total_exposure": 20000.0, "exposure_pct": 20.0, "available_margin": float("nan"), "open_trades": True, "max_open_trades": 5, "stale": True, "timestamp": "2026-11-30"}
        with patch.object(self.intel, "_fetch_api", return_value=exp_payload):
            out_exp = self.intel.get_exposure_report()
        self.assertIn("LIVE CAPITAL EXPOSURE", out_exp)
        self.assertIn("20,000.00", out_exp)
        self.assertIn("20.0%", out_exp)
        self.assertIn("N/A", out_exp)
        self.assertIn("Stale", out_exp)
        self.assertNotIn("25,000", out_exp)

        with patch.object(self.intel, "_fetch_api", return_value={}):
            self.assertIn("unavailable", self.intel.get_exposure_report().lower())

        sec_out = self.intel.get_sector_report()
        self.assertIn("not implemented", sec_out.lower())
        self.assertNotIn("45%", sec_out)
        self.assertNotIn("30%", sec_out)

    def test_05_controller_auth_callbacks_and_outbound_suppression(self):
        cmds = ["/closed", "/performance", "/history", "/statistics", "/journal", "/exposure", "/sector"]
        with patch.object(tc, "is_authorized", return_value=False), \
             patch.object(tc, "send_message") as mock_send, \
             patch.object(tc, "edit_message") as mock_edit, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "get_closed_positions_report") as m_c, \
             patch.object(tc.intel, "get_performance_report") as m_p, \
             patch.object(tc.intel, "get_journal_report") as m_j, \
             patch.object(tc.intel, "get_exposure_report") as m_e, \
             patch.object(tc.intel, "get_sector_report") as m_s:
            for c in cmds:
                tc.handle_text_command(c, "tok", "111")
            tc.handle_callback("action_paper_perf", "cb1", 111, 10, "tok")
            tc.handle_callback("action_paper_journal", "cb2", 111, 10, "tok")
            tc.handle_callback("action_port_sector", "cb3", 111, 10, "tok")
            m_c.assert_not_called()
            m_p.assert_not_called()
            m_j.assert_not_called()
            m_e.assert_not_called()
            m_s.assert_not_called()
            mock_edit.assert_not_called()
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

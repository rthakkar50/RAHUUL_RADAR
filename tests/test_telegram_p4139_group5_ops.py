import csv
import json
import math
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BASE_DIR = Path(__file__).parent.parent.absolute()
sys.path.insert(0, str(BASE_DIR))

from core.telegram_intelligence import TelegramIntelligence
import telegram_controller as tc


class TestP4139Group5OpsCommands(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "p4139.db"
        self.intel = TelegramIntelligence(
            rate_limit_file=Path(self.tmpdir.name) / "rl.json",
            db_path=self.db_path,
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_01_replay_truthful_not_implemented(self):
        out = self.intel.get_replay_report()
        self.assertIn("not implemented", out.lower())
        self.assertNotIn("RELIANCE.NS", out)
        self.assertNotIn("2,500", out)

    def test_02_export_valid_empty_and_path_traversal_blocked(self):
        payload = {
            "positions": [
                {"symbol": "TCS.NS", "direction": "BUY", "qty": 5, "entry_price": 3800.0, "cmp": 3850.0, "sl": 3700.0, "target": 4000.0, "unrealized_pnl": 250.0, "status": "OPEN"}
            ]
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            csv_path = self.intel.generate_export_file("csv", "portfolio")
            self.assertTrue(os.path.exists(csv_path))
            with open(csv_path, "r", encoding="utf-8") as f:
                rows = list(csv.reader(f))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1][0], "TCS.NS")

        with patch.object(self.intel, "_fetch_api", return_value={}):
            json_path = self.intel.generate_export_file("json", "../../evil")
            self.assertTrue(os.path.exists(json_path))
            self.assertNotIn("..", json_path)
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["records"], [])
            self.assertFalse(data["data_available"])

        # Unsupported formats rejected
        self.assertEqual(self.intel.generate_export_file("../../etc/passwd", "portfolio"), "")
        self.assertEqual(self.intel.generate_export_file("exe", "portfolio"), "")

    def test_03_admin_read_only_and_no_secrets_or_fabricated_cpu(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("CREATE TABLE telegram_retry_queue (id INTEGER PRIMARY KEY, chat_id TEXT, message TEXT)")
        conn.execute("INSERT INTO telegram_retry_queue (chat_id, message) VALUES ('123', 'msg')")
        conn.commit()
        conn.close()

        with patch.object(self.intel.service, "run_heartbeat_check", return_value={"api": True, "db": True}), \
             patch.object(self.intel.service, "is_outbound_enabled", return_value=True), \
             patch.object(self.intel.service, "is_scheduled_reports_enabled", return_value=False), \
             patch.object(self.intel.service, "ws_connected", True):
            out = self.intel.get_admin_report()
        self.assertIn("SYSTEM ADMIN STATUS (READ-ONLY)", out)
        self.assertIn("Retry Queue*: `1 Messages Pending`", out)
        self.assertIn("Outbound Gate*: `ENABLED`", out)
        self.assertIn("Scheduled Reports*: `DISABLED`", out)
        self.assertNotIn("12.4%", out)
        self.assertNotIn("38.2%", out)

    def test_04_risk_valid_invalid_numerics_stale_and_unavailable(self):
        payload = {
            "risk_used": 500.0,
            "risk_used_pct": 25.0,
            "risk_remaining": 1500.0,
            "risk_remaining_pct": 75.0,
            "total_exposure": float("nan"),
            "exposure_pct": True,
            "available_margin": math.inf,
            "open_trades": 2,
            "max_open_trades": 5,
            "timestamp": "2026-11-30T18:00:00",
            "stale": True,
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.get_portfolio_risk_report()
            out_cb = self.intel.get_risk_report()
        self.assertEqual(out, out_cb)
        self.assertIn("LIVE RISK ENGINE REPORT", out)
        self.assertIn("500.00", out)
        self.assertIn("25.0%", out)
        self.assertIn("N/A", out)
        self.assertIn("Stale", out)
        self.assertNotIn("18/100", out)

        for bad in ({}, None, "bad"):
            with patch.object(self.intel, "_fetch_api", return_value=bad):
                self.assertIn("unavailable", self.intel.get_portfolio_risk_report().lower())

        with patch.object(self.intel, "_fetch_api", side_effect=TimeoutError("to")):
            self.assertIn("unavailable", self.intel.get_portfolio_risk_report().lower())

    def test_05_group5_unauthorized_and_outbound_suppressed(self):
        cmds = ["/replay", "/export csv", "/admin", "/risk"]
        with patch.object(tc, "is_authorized", return_value=False), \
             patch.object(tc, "send_message") as mock_send, \
             patch.object(tc, "edit_message") as mock_edit, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "get_replay_report") as m_r, \
             patch.object(tc.intel, "generate_export_file") as m_e, \
             patch.object(tc.intel, "get_admin_report") as m_a, \
             patch.object(tc.intel, "get_portfolio_risk_report") as m_k, \
             patch.object(tc.intel, "get_risk_report") as m_kc:
            for c in cmds:
                tc.handle_text_command(c, "tok", "111")
            tc.handle_callback("menu_admin", "cb1", 111, 10, "tok")
            tc.handle_callback("action_port_risk", "cb2", 111, 10, "tok")
            m_r.assert_not_called()
            m_e.assert_not_called()
            m_a.assert_not_called()
            m_k.assert_not_called()
            m_kc.assert_not_called()
            mock_edit.assert_not_called()
            mock_send.assert_not_called()

        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
             patch("urllib.request.urlopen") as mock_urlopen, \
             patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel.service, "run_heartbeat_check", return_value={"api": False, "db": True}), \
             patch.object(tc.intel, "_fetch_api", return_value={}):
            for c in cmds:
                tc.handle_text_command(c, "123456:DUMMY_TOKEN_1234567890123", "987654321")
            tc.handle_callback("menu_admin", "cb1", 987654321, 10, "123456:DUMMY_TOKEN_1234567890123")
            tc.handle_callback("action_port_risk", "cb2", 987654321, 10, "123456:DUMMY_TOKEN_1234567890123")
            mock_urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()

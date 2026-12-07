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


class TestP4136Group3StrategyIntelligence(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "p4136.db"
        self.intel = TelegramIntelligence(
            rate_limit_file=Path(self.tmpdir.name) / "rl.json",
            db_path=self.db_path,
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    # --- Strategy commands ---

    def test_01_strategy_metadata_and_not_implemented_commands(self):
        lst = self.intel.list_strategies()
        self.assertIn("Metadata Only", lst)
        self.assertNotIn("78.4%", lst)
        self.assertNotIn("Alpha Swing Quantum", lst)

        self.assertIn("not implemented", self.intel.run_custom_strategy("X").lower())
        self.assertIn("not implemented", self.intel.create_custom_strategy("X").lower())
        self.assertIn("not implemented", self.intel.delete_custom_strategy("X").lower())
        self.assertIn("not implemented", self.intel.get_strategy_report().lower())
        self.assertIn("not implemented", self.intel.get_best_strategy_report().lower())
        self.assertIn("not implemented", self.intel.get_best_scanner_report().lower())

        src = (BASE_DIR / "telegram_controller.py").read_text(encoding="utf-8")
        dispatch_hits = [line for line in src.splitlines() if '"/strategy"' in line and ("elif cmd" in line or "cmd in" in line)]
        self.assertEqual(len(dispatch_hits), 1)

    # --- /explain ---

    def test_02_explain_scanner_match_missing_fields_stale_and_escaping(self):
        payload = {
            "stale": True,
            "qualified_results": [
                {
                    "symbol": "TCS.NS",
                    "signal": "STRONG_BUY",
                    "score": 87.5,
                    "confidence": float("nan"),
                    "entry_price": 3800.0,
                    "sl": None,
                    "target_1": math.inf,
                    "reasons": "Trend_Align*1`",
                }
            ],
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.explain_stock_decision("TCS")
        self.assertIn("AI EXPLANATION (ADVISORY): TCS.NS", out)
        self.assertIn("STRONG\\_BUY", out)
        self.assertIn("3,800.00", out)
        self.assertIn("N/A", out)
        self.assertIn("Trend\\_Align\\*1\\`", out)
        self.assertIn("Stale", out)
        self.assertNotIn("2,500.00", out)

    def test_03_explain_db_fallback_and_unavailable(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "CREATE TABLE master_ai_decisions (id INTEGER PRIMARY KEY, symbol TEXT, signal TEXT, score REAL, price REAL, reasons TEXT, timestamp TEXT)"
        )
        conn.execute(
            "INSERT INTO master_ai_decisions (symbol, signal, score, price, reasons, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            ("INFY.NS", "BUY", 82.0, 1520.0, "Volume surge", "2026-11-30T10:00:00"),
        )
        conn.commit()
        conn.close()

        with patch.object(self.intel, "_fetch_api", return_value={"qualified_results": []}):
            out_db = self.intel.explain_stock_decision("INFY")
        self.assertIn("HISTORICAL DB", out_db)
        self.assertIn("1,520.00", out_db)

        with patch.object(self.intel, "_fetch_api", side_effect=TimeoutError("to")):
            out_miss = self.intel.explain_stock_decision("UNKNOWN")
        self.assertIn("No verified scanner signal", out_miss)
        self.assertNotIn("42/100", out_miss)

        # Length bound
        with patch.object(
            self.intel,
            "_fetch_api",
            return_value={"qualified_results": [{"symbol": "TCS.NS", "signal": "BUY", "reasons": "R" * 5000}]},
        ):
            self.assertLessEqual(len(self.intel.explain_stock_decision("TCS")), 3500)

    # --- /learning ---

    def test_04_learning_forensics_valid_empty_invalid_and_unavailable(self):
        valid = {
            "stale": True,
            "analytics": {"total_trades": 5, "win_rate": 60.0, "profit_factor": float("nan"), "avg_r_multiple": 1.8},
        }
        with patch.object(self.intel, "_fetch_api", return_value=valid):
            out = self.intel.get_learning_intelligence_report()
        self.assertIn("HISTORICAL TRADE FORENSICS", out)
        self.assertIn("Completed Trades*: `5`", out)
        self.assertIn("60.00%", out)
        self.assertIn("Unavailable", out)
        self.assertIn("Stale", out)
        self.assertNotIn("142 Trades", out)

        with patch.object(self.intel, "_fetch_api", return_value={"analytics": {"total_trades": 0}}):
            self.assertIn("No completed trade records", self.intel.get_learning_intelligence_report())

        for bad in ({}, None, "bad", {"analytics": "bad"}):
            with patch.object(self.intel, "_fetch_api", return_value=bad):
                out_bad = self.intel.get_learning_intelligence_report()
            self.assertNotIn("142 Trades", out_bad)

        with patch.object(self.intel, "_fetch_api", side_effect=TimeoutError("to")):
            self.assertIn("unavailable", self.intel.get_learning_intelligence_report().lower())

    # --- Controller Auth & Outbound Suppression ---

    def test_05_group3_unauthorized_rejected_and_outbound_suppressed(self):
        cmds = ["/strategy", "/runstrategy X", "/createstrategy X", "/deletestrategy X", "/explain TCS", "/learning", "/beststrategy", "/bestscanner"]
        with patch.object(tc, "is_authorized", return_value=False), \
             patch.object(tc, "send_message") as mock_send, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "explain_stock_decision") as m_exp, \
             patch.object(tc.intel, "list_strategies") as m_lst, \
             patch.object(tc.intel, "get_learning_intelligence_report") as m_lrn:
            for c in cmds:
                tc.handle_text_command(c, "tok", "111")
            m_exp.assert_not_called()
            m_lst.assert_not_called()
            m_lrn.assert_not_called()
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

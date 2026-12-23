"""
Tests for fail-closed unattributed realized loss entry protection.
====================================================================
Verifies that LiveRiskEngine.validate_order() blocks new exposure-increasing
entries when position_fill_applications contains unresolved negative realized_pnl,
while preserving protective SELL reductions and existing daily_loss_limit checks.
"""

import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from broker.models.order import Funds
from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    OrderRiskRequest,
    RiskDecision,
)


class TestLiveRiskUnattributedPnlGuard(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_unattr_pnl.db")
        self.tracker = DailyRiskTracker(db_path=self.db_path)
        self.tracker.configure_account_drawdown(
            "PAYTM:TEST_001",
            enabled=False,
            updated_by="TEST_SUITE",
            reason="Regression test setup",
        )

        with patch.object(DailyRiskTracker, "get_instance", return_value=self.tracker):
            self.engine = LiveRiskEngine(config_path="nonexistent_config_for_defaults.json")
        self.engine.tracker = self.tracker

        self.mock_broker = MagicMock()
        self.mock_broker.is_connected = True
        self.mock_broker.get_funds.return_value = Funds(
            available_margin=500000.0, used_margin=0.0, available_cash=500000.0, collateral=0.0
        )
        self._bm_patcher = patch("broker.paytm.paytm_broker.PaytmBroker", return_value=self.mock_broker)
        self._bm_patcher.start()

    def tearDown(self):
        self._bm_patcher.stop()
        self.tmpdir.cleanup()

    def _seed_position(self, symbol="RELIANCE", qty=10, entry=2500.0, product="I"):
        buy_id = self.tracker.reserve_order_intent(symbol, "BUY", qty, entry, product=product, exchange="NSE", account_id="PAYTM:TEST_001")
        self.tracker.confirm_order_submitted(buy_id, f"ORD-B-{symbol}")
        f = self.tracker.record_fill(
            buy_id, qty, entry, order_no=f"ORD-B-{symbol}",
            broker_client_id="PM_01", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.tracker.apply_fill_to_position(f.fill_id)

    def _seed_sell_fill_and_apply(self, symbol="RELIANCE", qty=10, exit_price=2400.0, order_no="ORD-S-1"):
        sell_id = self.tracker.reserve_order_intent(symbol, "SELL", qty, exit_price, product="I", exchange="NSE", account_id="PAYTM:TEST_001")
        self.tracker.confirm_order_submitted(sell_id, order_no)
        f = self.tracker.record_fill(
            sell_id, qty, exit_price, order_no=order_no,
            broker_client_id="PM_01", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        return self.tracker.apply_fill_to_position(f.fill_id)

    def test_1_no_unattributed_pnl_allows_normal_entry(self):
        req = OrderRiskRequest(symbol="TCS", action="BUY", quantity=5, price=3500.0, stop_loss=3450.0, account_id="PAYTM:TEST_001")
        res = self.engine.validate_order(req)
        self.assertEqual(res.decision, RiskDecision.APPROVED)

    def test_2_unresolved_negative_sell_pnl_blocks_buy_entry(self):
        self._seed_position("RELIANCE", qty=10, entry=2500.0)
        app = self._seed_sell_fill_and_apply("RELIANCE", qty=10, exit_price=2400.0, order_no="ORD-S-LOSS1")
        self.assertEqual(app.realized_pnl, -1000.0)
        self.assertEqual(app.pnl_attribution_status, "EXECUTION_DATE_UNVERIFIED")

        req = OrderRiskRequest(symbol="TCS", action="BUY", quantity=5, price=3500.0, stop_loss=3450.0, account_id="PAYTM:TEST_001")
        res = self.engine.validate_order(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)
        self.assertIn("Unresolved realized P&L attribution", res.reasons[0])
        self.assertEqual(self.tracker.daily_realized_pnl, 0.0)

    def test_3_unresolved_negative_pnl_blocks_unheld_sell_entry(self):
        self._seed_position("RELIANCE", qty=10, entry=2500.0)
        self._seed_sell_fill_and_apply("RELIANCE", qty=10, exit_price=2400.0, order_no="ORD-S-LOSS2")

        # Unheld SELL (not a protective exit) must be rejected
        req = OrderRiskRequest(symbol="INFY", action="SELL", quantity=5, price=1500.0, stop_loss=1550.0, account_id="PAYTM:TEST_001")
        res = self.engine.validate_order(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)

    def test_4_5_multiple_negative_and_positive_unattributed_do_not_offset(self):
        # Large positive unattributed gain (+5000) + smaller negative unattributed loss (-500)
        self._seed_position("TCS", qty=10, entry=3000.0)
        self._seed_sell_fill_and_apply("TCS", qty=10, exit_price=3500.0, order_no="ORD-S-WIN")

        self._seed_position("RELIANCE", qty=10, entry=2500.0)
        self._seed_sell_fill_and_apply("RELIANCE", qty=10, exit_price=2450.0, order_no="ORD-S-LOSS3")

        self._seed_position("INFY", qty=10, entry=1500.0)
        self._seed_sell_fill_and_apply("INFY", qty=10, exit_price=1480.0, order_no="ORD-S-LOSS4")

        req = OrderRiskRequest(symbol="SBIN", action="BUY", quantity=10, price=800.0, stop_loss=780.0, account_id="PAYTM:TEST_001")
        res = self.engine.validate_order(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)
        self.assertIn("2 unverified negative fill application(s)", res.reasons[0])

    def test_6_correctly_attributed_daily_pnl_uses_daily_loss_limit(self):
        self._seed_position("RELIANCE", qty=10, entry=2500.0)
        app = self._seed_sell_fill_and_apply("RELIANCE", qty=10, exit_price=2400.0, order_no="ORD-S-VER")
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "UPDATE position_fill_applications SET pnl_attribution_status = 'VERIFIED_TODAY' WHERE fill_id = ?",
            (app.fill_id,),
        )
        conn.commit()
        conn.close()

        req = OrderRiskRequest(symbol="TCS", action="BUY", quantity=5, price=3500.0, stop_loss=3450.0, account_id="PAYTM:TEST_001")
        res = self.engine.validate_order(req)
        self.assertEqual(res.decision, RiskDecision.APPROVED)

        # When verified daily_realized_pnl hits daily_loss_limit, normal limit still blocks
        self.tracker._get_or_init_account_daily_locked("PAYTM:TEST_001")["daily_realized_pnl"] = -self.engine.config.daily_loss_limit
        res_limit = self.engine.validate_order(req)
        self.assertEqual(res_limit.decision, RiskDecision.REJECTED)
        self.assertIn("Daily Loss Limit hit", res_limit.reasons[0])

    def test_7_old_unresolved_negative_record_not_silently_ignored(self):
        self._seed_position("RELIANCE", qty=10, entry=2500.0)
        app = self._seed_sell_fill_and_apply("RELIANCE", qty=10, exit_price=2400.0, order_no="ORD-S-OLD")
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "UPDATE position_fill_applications SET observed_at = '2025-01-01T10:00:00', applied_at = '2025-01-01T10:00:05' WHERE fill_id = ?",
            (app.fill_id,),
        )
        conn.commit()
        conn.close()

        req = OrderRiskRequest(symbol="TCS", action="BUY", quantity=5, price=3500.0, stop_loss=3450.0, account_id="PAYTM:TEST_001")
        res = self.engine.validate_order(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)
        self.assertIn("Unresolved realized P&L attribution", res.reasons[0])

    def test_8_9_10_protective_sell_remains_permitted_and_tables_unchanged(self):
        self._seed_position("RELIANCE", qty=10, entry=2500.0)
        self._seed_sell_fill_and_apply("RELIANCE", qty=10, exit_price=2400.0, order_no="ORD-S-LOSS8")

        # Hold another long position TCS
        self._seed_position("TCS", qty=8, entry=3500.0)
        fills_before = self.tracker.get_order_fills("ORD-S-LOSS8")
        apps_before = self.tracker.get_position_fill_applications(identifier="ORD-S-LOSS8")

        # Validate protective SELL reduction on TCS via both validate_order and authorize_protective_exit
        req_sell = OrderRiskRequest(symbol="TCS", action="SELL", quantity=4, price=3480.0, account_id="PAYTM:TEST_001")
        res_val = self.engine.validate_order(req_sell)
        res_prot = self.engine.authorize_protective_exit(req_sell)
        self.assertEqual(res_val.decision, RiskDecision.APPROVED)
        self.assertEqual(res_prot.decision, RiskDecision.APPROVED)

        # Positions, order_fills, and position_fill_applications remain unchanged by validation
        self.assertEqual(self.tracker._account_open_positions["PAYTM:TEST_001"]["TCS"]["qty"], 8)
        self.assertEqual(self.tracker.get_order_fills("ORD-S-LOSS8"), fills_before)
        self.assertEqual(self.tracker.get_position_fill_applications(identifier="ORD-S-LOSS8"), apps_before)

    def test_11_database_read_failure_rejects_new_exposure(self):
        with patch.object(self.tracker, "get_unattributed_realized_losses", side_effect=sqlite3.OperationalError("db locked")):
            req = OrderRiskRequest(symbol="TCS", action="BUY", quantity=5, price=3500.0, stop_loss=3450.0, account_id="PAYTM:TEST_001")
            res = self.engine.validate_order(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)
        self.assertIn("failed closed", res.reasons[0])

    def test_12_kill_switch_and_margin_protections_remain_intact(self):
        self.engine.activate_kill_switch()
        req = OrderRiskRequest(symbol="TCS", action="BUY", quantity=5, price=3500.0, stop_loss=3450.0, account_id="PAYTM:TEST_001")
        res_ks = self.engine.validate_order(req)
        self.assertEqual(res_ks.decision, RiskDecision.REJECTED)
        self.assertIn("KILL SWITCH", res_ks.reasons[0])

        self.engine.deactivate_kill_switch()
        acc_st = self.tracker._get_or_init_account_daily_locked("PAYTM:TEST_001")
        acc_st["kill_switch"] = False
        acc_st["auto_trading"] = True
        self.mock_broker.is_connected = False
        res_margin = self.engine.validate_order(req)
        self.assertEqual(res_margin.decision, RiskDecision.REJECTED)
        self.assertIn("disconnected", res_margin.reasons[0].lower())


if __name__ == "__main__":
    unittest.main()

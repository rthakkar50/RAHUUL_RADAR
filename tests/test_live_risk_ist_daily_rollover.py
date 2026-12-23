"""
Tests for Asia/Kolkata daily risk date and midnight rollover safety.
====================================================================
Uses deterministic mocked clock values and isolated temporary SQLite databases.
"""

import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import warnings
from datetime import datetime, timezone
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
    _current_ist_date_str,
)


class TestLiveRiskIstDailyRollover(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_ist_rollover.db")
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

    def _make_engine(self, tracker):
        with patch.object(DailyRiskTracker, "get_instance", return_value=tracker):
            eng = LiveRiskEngine(config_path="nonexistent_config_for_defaults.json")
        eng.tracker = tracker
        tracker.configure_account_drawdown(
            "PAYTM:TEST_001",
            enabled=False,
            updated_by="TEST_SUITE",
            reason="Regression test setup",
        )
        return eng

    def test_1_2_initial_date_uses_asia_kolkata_across_utc_ist_boundary(self):
        # 2026-11-28 18:35 UTC == 2026-11-29 00:05 IST (next day in IST, still Nov 28 in UTC!)
        utc_dt = datetime(2026, 11, 28, 18, 35, 0, tzinfo=timezone.utc)
        self.assertEqual(_current_ist_date_str(utc_dt), "2026-11-29")

        # 2026-11-28 18:25 UTC == 2026-11-28 23:55 IST
        utc_before = datetime(2026, 11, 28, 18, 25, 0, tzinfo=timezone.utc)
        self.assertEqual(_current_ist_date_str(utc_before), "2026-11-28")

        with patch("core.live_risk_engine._current_ist_date_str", return_value="2026-11-29"):
            tracker = DailyRiskTracker(db_path=self.db_path)
            self.assertEqual(tracker._today, "2026-11-29")
            self.assertEqual(tracker.get_snapshot()["trade_date"], "2026-11-29")

    def test_3_15_same_date_does_not_reset_daily_counters(self):
        with patch("core.live_risk_engine._current_ist_date_str", return_value="2026-11-28"):
            tracker = DailyRiskTracker(db_path=self.db_path)
            tracker.register_order_attempt("RELIANCE", "BUY", 10, 2500.0)
            tracker.daily_realized_pnl = -1200.0
            tracker._persist_daily_state()

            # Repeated snapshot calls on same date must not reset counters
            snap1 = tracker.get_snapshot()
            snap2 = tracker.get_snapshot()
            self.assertEqual(snap1["orders_today"], 1)
            self.assertEqual(snap2["daily_realized_pnl"], -1200.0)

    def test_4_5_7_8_9_10_11_12_16_midnight_rollover_preserves_state_and_resets_daily_counters(self):
        with patch("core.live_risk_engine._current_ist_date_str", return_value="2026-11-28"):
            tracker = DailyRiskTracker(db_path=self.db_path)
            eng = self._make_engine(tracker)

            # Day 1: seed an open position, a pending order, daily loss, orders_today, kill_switch=True
            buy_id = tracker.reserve_order_intent("RELIANCE", "BUY", 10, 2500.0, product="I", exchange="NSE", account_id="PAYTM:TEST_001")
            tracker.confirm_order_submitted(buy_id, "ORD-DAY1-B")
            f = tracker.record_fill(
                buy_id, 10, 2500.0, order_no="ORD-DAY1-B",
                broker_client_id="PM_01", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK",
            )
            tracker.apply_fill_to_position(f.fill_id)
            sell_id = tracker.reserve_order_intent("RELIANCE", "SELL", 4, 2510.0, product="I", exchange="NSE", account_id="PAYTM:TEST_001")
            tracker.confirm_order_submitted(sell_id, "ORD-DAY1-S")

            tracker.register_order_attempt("RELIANCE", "BUY", 10, 2500.0)
            tracker.daily_realized_pnl = -5000.0
            tracker.consecutive_losses = 2
            tracker._persist_daily_state()
            tracker.activate_kill_switch()  # sets kill_switch=True, auto_trading=False

            # Day 1 daily_loss_limit blocks new entry
            snap_day1 = tracker.get_snapshot()
            self.assertEqual(snap_day1["trade_date"], "2026-11-28")
            self.assertEqual(snap_day1["daily_realized_pnl"], -5000.0)

        # Advance IST clock across midnight to 2026-11-29 without restarting tracker
        with patch("core.live_risk_engine._current_ist_date_str", return_value="2026-11-29"):
            snap_day2 = tracker.get_snapshot()
            self.assertEqual(snap_day2["trade_date"], "2026-11-29")
            self.assertEqual(snap_day2["daily_realized_pnl"], 0.0)
            self.assertEqual(snap_day2["orders_today"], 0)
            self.assertEqual(snap_day2["consecutive_losses"], 0)
            # Kill switch and auto_trading=False must persist across midnight!
            self.assertTrue(snap_day2["kill_switch"])
            self.assertFalse(snap_day2["auto_trading"])
            # open_positions and pending_orders must remain intact!
            self.assertEqual(tracker._account_open_positions["PAYTM:TEST_001"]["RELIANCE"]["qty"], 10)
            self.assertEqual(len(tracker.get_active_pending_orders("RELIANCE", account_id="PAYTM:TEST_001")), 1)

            # Historical Day 1 daily_state row must be preserved in SQLite
            conn = sqlite3.connect(self.db_path)
            conn.row_factory = sqlite3.Row
            row_day1 = conn.execute("SELECT * FROM daily_state WHERE trade_date = '2026-11-28'").fetchone()
            row_day2 = conn.execute("SELECT * FROM daily_state WHERE trade_date = '2026-11-29'").fetchone()
            conn.close()
            self.assertIsNotNone(row_day1)
            self.assertEqual(float(row_day1["realized_pnl"]), -5000.0)
            self.assertEqual(int(row_day1["orders_count"]), 1)
            self.assertIsNotNone(row_day2)
            self.assertEqual(float(row_day2["realized_pnl"]), 0.0)

            # If kill switch is explicitly deactivated on Day 2, daily_loss_limit starts fresh at 0.0
            tracker.deactivate_kill_switch()
            acc_st = tracker._get_or_init_account_daily_locked("PAYTM:TEST_001")
            acc_st["kill_switch"] = False
            acc_st["auto_trading"] = True
            req = OrderRiskRequest(symbol="TCS", action="BUY", quantity=5, price=3500.0, stop_loss=3450.0, account_id="PAYTM:TEST_001")
            self.assertEqual(eng.validate_order(req).decision, RiskDecision.APPROVED)

            # And Day 2 daily_loss_limit still blocks if Day 2 hits -5000.0
            tracker._get_or_init_account_daily_locked("PAYTM:TEST_001")["daily_realized_pnl"] = -5000.0
            res_limit = eng.validate_order(req)
            self.assertEqual(res_limit.decision, RiskDecision.REJECTED)
            self.assertIn("Daily Loss Limit hit", res_limit.reasons[0])

    def test_6_concurrent_threads_perform_single_rollover_safely(self):
        with patch("core.live_risk_engine._current_ist_date_str", return_value="2026-11-28"):
            tracker = DailyRiskTracker(db_path=self.db_path)

        barrier = threading.Barrier(8)
        snaps = []
        errors = []

        def _worker():
            try:
                barrier.wait(timeout=5.0)
                snaps.append(tracker.get_snapshot())
            except Exception as exc:
                errors.append(exc)

        with patch("core.live_risk_engine._current_ist_date_str", return_value="2026-11-29"):
            threads = [threading.Thread(target=_worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(snaps), 8)
        self.assertTrue(all(s["trade_date"] == "2026-11-29" for s in snaps))

    def test_13_unattributed_negative_pnl_continues_blocking_after_rollover(self):
        with patch("core.live_risk_engine._current_ist_date_str", return_value="2026-11-28"):
            tracker = DailyRiskTracker(db_path=self.db_path)
            eng = self._make_engine(tracker)

            buy_id = tracker.reserve_order_intent("RELIANCE", "BUY", 10, 2500.0, product="I", exchange="NSE", account_id="PAYTM:TEST_001")
            tracker.confirm_order_submitted(buy_id, "ORD-U-B")
            fb = tracker.record_fill(
                buy_id, 10, 2500.0, order_no="ORD-U-B",
                broker_client_id="PM_01", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK",
            )
            tracker.apply_fill_to_position(fb.fill_id)

            sell_id = tracker.reserve_order_intent("RELIANCE", "SELL", 10, 2400.0, product="I", exchange="NSE", account_id="PAYTM:TEST_001")
            tracker.confirm_order_submitted(sell_id, "ORD-U-S")
            fs = tracker.record_fill(
                sell_id, 10, 2400.0, order_no="ORD-U-S",
                broker_client_id="PM_01", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK",
            )
            tracker.apply_fill_to_position(fs.fill_id)

        # Roll over to next IST day: unattributed negative P&L MUST STILL BLOCK new entries
        with patch("core.live_risk_engine._current_ist_date_str", return_value="2026-11-29"):
            req = OrderRiskRequest(symbol="TCS", action="BUY", quantity=5, price=3500.0, stop_loss=3450.0, account_id="PAYTM:TEST_001")
            res = eng.validate_order(req)
            self.assertEqual(res.decision, RiskDecision.REJECTED)
            self.assertIn("Unresolved realized P&L attribution", res.reasons[0])

    def test_14_db_failure_during_rollover_leaves_in_memory_state_unchanged(self):
        with patch("core.live_risk_engine._current_ist_date_str", return_value="2026-11-28"):
            tracker = DailyRiskTracker(db_path=self.db_path)
            tracker.daily_realized_pnl = -750.0
            tracker.orders_today = 3
            tracker._persist_daily_state()

        with (
            patch("core.live_risk_engine._current_ist_date_str", return_value="2026-11-29"),
            patch.object(tracker, "_get_connection", side_effect=sqlite3.OperationalError("disk full")),
        ):
            with self.assertRaises(sqlite3.OperationalError):
                tracker.get_snapshot()

        # In-memory state must not be partially updated to 2026-11-29
        self.assertEqual(tracker._today, "2026-11-28")
        self.assertEqual(tracker.daily_realized_pnl, -750.0)
        self.assertEqual(tracker.orders_today, 3)


if __name__ == "__main__":
    unittest.main()

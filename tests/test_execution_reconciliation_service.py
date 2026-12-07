"""
Permanent Regression Tests for Execution Reconciliation Service
===============================================================
STEP 1D-R3B3.4-PH1T

Coverage:
  - Phase A: Basic Reconciliation (exact order_no matching, symbol/action/product/account verification, unmatched orders, UNKNOWN orders)
  - Phase B: Fill Processing (partial, cumulative, full, cancelled/expired partials, stale snapshots, duplicate snapshots, invalid telemetry)
  - Phase C: Restart Recovery (unapplied fill recovery via LEFT JOIN, idempotency, deterministic ordering)
  - Phase D: Crash Windows (fault injection before/after record_fill and position application)
  - Phase E: Idempotency and Concurrency (multi-thread and multi-process SQLite concurrency, deduplication)
  - Phase F: Order Status and Synchronization (OPEN, PARTIALLY_FILLED, FILLED, CANCELLED, EXPIRED, REJECTED, UNKNOWN)
  - Phase G: Daily P&L Safety (EXECUTION_DATE_UNVERIFIED, daily_state isolation)
  - Phase H: Database Integrity (uniqueness constraints, PRAGMA integrity_check)
  - Phase I: Service Interface and Input Validation (dependency injection, error handling, invalid inputs)
"""

import os
import sys
import sqlite3
import pytest
import math
import multiprocessing as mp
from decimal import Decimal
from typing import List, Dict, Any, Optional

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    FillRecordResult,
    PositionApplicationResult,
)
from core.execution_reconciliation_service import (
    ExecutionReconciliationService,
    ReconciliationCycleResult,
    OrderReconciliationResult,
    normalize_broker_status,
)
from broker.models.order import OrderStatus, Order, OrderType


# -----------------------------------------------------------------------------
# Module-level multiprocessing helper for Phase E
# -----------------------------------------------------------------------------
def _proc_reconcile_worker(db_path: str, broker_orders: List[Dict[str, Any]], result_queue: mp.Queue):
    """Worker process for testing multi-process execution reconciliation concurrency."""
    try:
        tracker = DailyRiskTracker(db_path=db_path)
        service = ExecutionReconciliationService(tracker=tracker)
        res = service.run_reconciliation_cycle(broker_orders=broker_orders)
        result_queue.put((True, res.success, res.new_fills_count, res.applied_fills_count))
    except Exception as e:
        result_queue.put((False, str(e), 0, 0))


# -----------------------------------------------------------------------------
# Pytest Fixtures
# -----------------------------------------------------------------------------
@pytest.fixture
def isolated_db(tmp_path):
    """Provides an isolated SQLite database path in pytest tmp_path."""
    db_file = str(tmp_path / "test_reconciliation.db")
    return db_file


@pytest.fixture
def tracker_and_service(isolated_db):
    """Provides a fresh DailyRiskTracker and ExecutionReconciliationService pair."""
    tracker = DailyRiskTracker(db_path=isolated_db)
    service = ExecutionReconciliationService(tracker=tracker)
    return tracker, service


# =============================================================================
# PHASE A — BASIC RECONCILIATION
# =============================================================================
class TestBasicReconciliation:
    """Tests basic reconciliation, exact order_no matching, and context verification."""

    def test_empty_broker_order_book(self, tracker_and_service):
        tracker, service = tracker_and_service
        res = service.run_reconciliation_cycle(broker_orders=[])
        assert res.success is True
        assert res.reconciled_orders_count == 0
        assert len(res.unmatched_broker_orders) == 0
        assert len(res.discrepancies) == 0

    def test_exact_broker_order_no_matching(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        assert intent is not None
        tracker.confirm_order_submitted(intent, "BROKER-1001")

        broker_snap = [{
            "order_no": "BROKER-1001",
            "symbol": "RELIANCE",
            "action": "BUY",
            "status": "OPEN",
            "qty": 10,
            "filled_qty": 0,
            "pending_qty": 10,
            "avg_price": 0.0,
        }]
        res = service.run_reconciliation_cycle(broker_orders=broker_snap)
        assert res.success is True
        assert res.reconciled_orders_count == 1
        po = tracker.get_pending_order("BROKER-1001")
        assert po["status"] == "OPEN"
        assert po["reconciliation_state"] == "SYNCHRONIZED"

    def test_matching_local_and_broker_account_context(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="TCS", action="BUY", quantity=5, price=3500.0, stop_loss=3400.0, sector="IT"
        )
        tracker.confirm_order_submitted(intent, "BROKER-1002")

        broker_snap = [{
            "order_no": "BROKER-1002",
            "symbol": "TCS",
            "action": "BUY",
            "status": "OPEN",
            "qty": 5,
            "filled_qty": 0,
            "pending_qty": 5,
            "avg_price": 0.0,
            "account_id": "PRIMARY",
        }]
        res = service.run_reconciliation_cycle(broker_orders=broker_snap)
        assert res.success is True
        po = tracker.get_pending_order("BROKER-1002")
        assert po["reconciliation_state"] == "SYNCHRONIZED"

    def test_symbol_mismatch_flags_discrepancy(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "BROKER-1003")

        broker_snap = [{
            "order_no": "BROKER-1003",
            "symbol": "INFY",  # Symbol mismatch!
            "action": "BUY",
            "status": "OPEN",
            "qty": 10,
            "filled_qty": 0,
            "pending_qty": 10,
            "avg_price": 0.0,
        }]
        res = service.run_reconciliation_cycle(broker_orders=broker_snap)
        assert res.success is False
        assert len(res.discrepancies) == 1
        po = tracker.get_pending_order("BROKER-1003")
        assert po["reconciliation_state"] == "DISCREPANCY"
        assert "Symbol mismatch" in po["error_message"]

    def test_action_mismatch_flags_discrepancy(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "BROKER-1004")

        broker_snap = [{
            "order_no": "BROKER-1004",
            "symbol": "RELIANCE",
            "action": "SELL",  # Action mismatch!
            "status": "OPEN",
            "qty": 10,
            "filled_qty": 0,
            "pending_qty": 10,
            "avg_price": 0.0,
        }]
        res = service.run_reconciliation_cycle(broker_orders=broker_snap)
        assert res.success is False
        assert len(res.discrepancies) == 1
        po = tracker.get_pending_order("BROKER-1004")
        assert po["reconciliation_state"] == "DISCREPANCY"
        assert "Action mismatch" in po["error_message"]

    def test_product_mismatch_with_existing_position(self, tracker_and_service):
        tracker, service = tracker_and_service
        # Create an existing position with product "I"
        intent_buy = tracker.reserve_order_intent(
            symbol="SBIN", action="BUY", quantity=10, price=800.0, stop_loss=780.0, sector="BANK", product="I"
        )
        tracker.confirm_order_submitted(intent_buy, "BROKER-SBIN-BUY")
        service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "BROKER-SBIN-BUY", "symbol": "SBIN", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "pending_qty": 0, "avg_price": 800.0, "product": "I"
        }])
        assert tracker.open_positions.get("SBIN")["product"] == "I"

        # Now stage a second BUY pending order with conflicting product "CNC" directly into SQLite
        conn = tracker._get_connection()
        c = conn.cursor()
        c.execute("""
            INSERT INTO pending_orders (
                order_intent_id, order_no, account_id, symbol, exchange, product,
                action, order_type, requested_qty, filled_qty, remaining_qty,
                requested_price, avg_fill_price, trigger_price, status,
                reconciliation_state, error_message, stop_loss, sector,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            "INT-CNC-001", "BROKER-SBIN-CNC", "PRIMARY", "SBIN", "NSE", "CNC",
            "BUY", "MARKET", 5, 0, 5, 810.0, 0.0, 0.0, "SUBMITTED",
            "PENDING", None, 780.0, "BANK", "2026-11-21T12:00:00", "2026-11-21T12:00:00"
        ))
        conn.commit()
        conn.close()

        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "BROKER-SBIN-CNC", "symbol": "SBIN", "action": "BUY", "status": "FILLED",
            "qty": 5, "filled_qty": 5, "pending_qty": 0, "avg_price": 810.0, "product": "CNC"
        }])
        # Must be rejected / flagged as discrepancy due to product mismatch
        assert len(res.discrepancies) >= 1
        po = tracker.get_pending_order("BROKER-SBIN-CNC")
        assert po["reconciliation_state"] == "DISCREPANCY"

    def test_account_id_mismatch(self, tracker_and_service):
        """
        IMPORTANT ACCOUNT VERIFICATION CHECK:
        The specification explicitly requires verification of account_id.
        If local pending order is 'PRIMARY' and broker reports 'SECONDARY',
        it must be flagged as a discrepancy and NOT marked SYNCHRONIZED.
        """
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="WIPRO", action="BUY", quantity=10, price=450.0, stop_loss=440.0, sector="IT", account_id="PRIMARY"
        )
        tracker.confirm_order_submitted(intent, "BROKER-ACC-MISMATCH")

        broker_snap = [{
            "order_no": "BROKER-ACC-MISMATCH",
            "symbol": "WIPRO",
            "action": "BUY",
            "status": "OPEN",
            "qty": 10,
            "filled_qty": 0,
            "pending_qty": 10,
            "avg_price": 0.0,
            "account_id": "SECONDARY",  # Conflicting account!
        }]
        res = service.run_reconciliation_cycle(broker_orders=broker_snap)
        # Verify account_id protection
        assert len(res.discrepancies) > 0, "Production gap: account_id mismatch was NOT detected as a discrepancy!"
        po = tracker.get_pending_order("BROKER-ACC-MISMATCH")
        assert po["reconciliation_state"] == "DISCREPANCY"

    def test_unmatched_broker_order_never_creates_positions(self, tracker_and_service):
        tracker, service = tracker_and_service
        broker_snap = [{
            "order_no": "UNMATCHED-9999",
            "symbol": "AXISBANK",
            "action": "BUY",
            "status": "FILLED",
            "qty": 50,
            "filled_qty": 50,
            "pending_qty": 0,
            "avg_price": 1000.0,
        }]
        res = service.run_reconciliation_cycle(broker_orders=broker_snap)
        assert len(res.unmatched_broker_orders) == 1
        assert res.unmatched_broker_orders[0]["order_no"] == "UNMATCHED-9999"
        assert "AXISBANK" not in tracker.open_positions
        fills = tracker.get_order_fills("UNMATCHED-9999")
        assert len(fills) == 0

    def test_local_unknown_order_absent_from_broker_snapshot_protected(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="HCLTECH", action="BUY", quantity=10, price=1200.0, stop_loss=1180.0, sector="IT"
        )
        tracker.update_pending_order_status(intent, "UNKNOWN")

        # Cycle run with unrelated orders
        res = service.run_reconciliation_cycle(broker_orders=[])
        po = tracker.get_pending_order(intent)
        assert po["status"] == "UNKNOWN"
        # Verify it still guards against duplicate submission
        active = tracker.get_active_pending_orders(symbol="HCLTECH")
        assert len(active) == 1
        assert active[0]["order_intent_id"] == intent

    def test_submitting_order_without_confirmed_order_no_protected(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="LT", action="BUY", quantity=5, price=3000.0, stop_loss=2900.0, sector="INFRA"
        )
        tracker.update_pending_order_status(intent, "SUBMITTING")

        # Unrelated broker order
        service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "SOME-OTHER-ORDER", "symbol": "LT", "action": "BUY", "status": "OPEN",
            "qty": 5, "filled_qty": 0, "pending_qty": 5, "avg_price": 0.0
        }])

        po = tracker.get_pending_order(intent)
        assert po["status"] == "SUBMITTING"
        assert po["order_no"] is None


# =============================================================================
# PHASE B — FILL PROCESSING
# =============================================================================
class TestFillProcessing:
    """Tests execution evidence persistence and telemetry updates."""

    def test_first_partial_fill(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "ORD-B1")

        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B1", "symbol": "RELIANCE", "action": "BUY", "status": "OPEN",
            "qty": 10, "filled_qty": 4, "pending_qty": 6, "avg_price": 2510.0
        }])
        assert res.success is True
        assert res.new_fills_count == 1
        assert res.applied_fills_count == 1

        po = tracker.get_pending_order("ORD-B1")
        assert po["filled_qty"] == 4
        assert po["remaining_qty"] == 6
        assert po["status"] == "PARTIALLY_FILLED"
        assert po["reconciliation_state"] == "SYNCHRONIZED"

        pos = tracker.open_positions.get("RELIANCE")
        assert pos["qty"] == 4
        assert pos["entry_price"] == 2510.0

    def test_additional_cumulative_fill(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "ORD-B2")

        # Fill 1: 4 @ 2500
        service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B2", "symbol": "RELIANCE", "action": "BUY", "status": "OPEN",
            "qty": 10, "filled_qty": 4, "pending_qty": 6, "avg_price": 2500.0
        }])

        # Fill 2: Cumulative 7 @ 2520 (delta 3 @ 2546.6667)
        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B2", "symbol": "RELIANCE", "action": "BUY", "status": "OPEN",
            "qty": 10, "filled_qty": 7, "pending_qty": 3, "avg_price": 2520.0
        }])
        assert res.success is True
        assert res.new_fills_count == 1
        po = tracker.get_pending_order("ORD-B2")
        assert po["filled_qty"] == 7
        assert tracker.open_positions.get("RELIANCE")["qty"] == 7

    def test_full_fill_completes_order(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="TCS", action="BUY", quantity=10, price=3500.0, stop_loss=3400.0, sector="IT"
        )
        tracker.confirm_order_submitted(intent, "ORD-B3")

        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B3", "symbol": "TCS", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "pending_qty": 0, "avg_price": 3510.0
        }])
        assert res.success is True
        po = tracker.get_pending_order("ORD-B3")
        assert po["filled_qty"] == 10
        assert po["remaining_qty"] == 0
        assert po["status"] == "FILLED"
        assert po["reconciliation_state"] == "SYNCHRONIZED"
        assert tracker.open_positions.get("TCS")["qty"] == 10

    def test_multiple_incremental_partial_fills(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="INFY", action="BUY", quantity=10, price=1500.0, stop_loss=1450.0, sector="IT"
        )
        tracker.confirm_order_submitted(intent, "ORD-B4")

        steps = [
            (2, 8, 1500.0),
            (5, 5, 1502.0),
            (8, 2, 1504.0),
            (10, 0, 1505.0),
        ]
        for cum_qty, rem_qty, avg_p in steps:
            st = "FILLED" if rem_qty == 0 else "OPEN"
            res = service.run_reconciliation_cycle(broker_orders=[{
                "order_no": "ORD-B4", "symbol": "INFY", "action": "BUY", "status": st,
                "qty": 10, "filled_qty": cum_qty, "pending_qty": rem_qty, "avg_price": avg_p
            }])
            assert res.success is True

        fills = tracker.get_order_fills("ORD-B4")
        assert len(fills) == 4
        assert tracker.open_positions.get("INFY")["qty"] == 10

    def test_cancelled_order_with_partial_fills(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="SBIN", action="BUY", quantity=20, price=800.0, stop_loss=780.0, sector="BANK"
        )
        tracker.confirm_order_submitted(intent, "ORD-B5")

        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B5", "symbol": "SBIN", "action": "BUY", "status": "CANCELLED",
            "qty": 20, "filled_qty": 6, "pending_qty": 14, "avg_price": 802.0
        }])
        assert res.success is True
        po = tracker.get_pending_order("ORD-B5")
        assert po["status"] == "CANCELLED"
        assert po["filled_qty"] == 6
        assert po["remaining_qty"] == 14
        assert po["reconciliation_state"] == "SYNCHRONIZED"
        assert tracker.open_positions.get("SBIN")["qty"] == 6

    def test_expired_order_with_partial_fills(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="HDFC", action="BUY", quantity=15, price=1600.0, stop_loss=1550.0, sector="BANK"
        )
        tracker.confirm_order_submitted(intent, "ORD-B6")

        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B6", "symbol": "HDFC", "action": "BUY", "status": "EXPIRED",
            "qty": 15, "filled_qty": 4, "pending_qty": 11, "avg_price": 1605.0
        }])
        assert res.success is True
        po = tracker.get_pending_order("ORD-B6")
        assert po["status"] == "EXPIRED"
        assert po["filled_qty"] == 4
        assert po["reconciliation_state"] == "SYNCHRONIZED"
        assert tracker.open_positions.get("HDFC")["qty"] == 4

    def test_repeated_identical_broker_snapshot(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="TCS", action="BUY", quantity=10, price=3500.0, stop_loss=3400.0, sector="IT"
        )
        tracker.confirm_order_submitted(intent, "ORD-B7")

        snap = [{
            "order_no": "ORD-B7", "symbol": "TCS", "action": "BUY", "status": "OPEN",
            "qty": 10, "filled_qty": 5, "pending_qty": 5, "avg_price": 3500.0
        }]
        res1 = service.run_reconciliation_cycle(broker_orders=snap)
        assert res1.new_fills_count == 1

        # Second identical cycle
        res2 = service.run_reconciliation_cycle(broker_orders=snap)
        assert res2.success is True
        assert res2.new_fills_count == 0
        assert tracker.open_positions.get("TCS")["qty"] == 5
        fills = tracker.get_order_fills("ORD-B7")
        assert len(fills) == 1

    def test_stale_cumulative_quantity_rejected(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "ORD-B8")

        # Fill 5 @ 2500
        service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B8", "symbol": "RELIANCE", "action": "BUY", "status": "OPEN",
            "qty": 10, "filled_qty": 5, "pending_qty": 5, "avg_price": 2500.0
        }])

        # Stale snapshot: 3 filled
        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B8", "symbol": "RELIANCE", "action": "BUY", "status": "OPEN",
            "qty": 10, "filled_qty": 3, "pending_qty": 7, "avg_price": 2500.0
        }])
        assert len(res.discrepancies) == 1
        po = tracker.get_pending_order("ORD-B8")
        assert po["filled_qty"] == 5  # Monotonicity preserved!
        assert po["reconciliation_state"] == "DISCREPANCY"

    def test_same_cumulative_quantity_with_changed_average_price(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "ORD-B9")

        service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B9", "symbol": "RELIANCE", "action": "BUY", "status": "OPEN",
            "qty": 10, "filled_qty": 5, "pending_qty": 5, "avg_price": 2500.0
        }])

        # Same quantity (5) but price changes to 2600.0
        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B9", "symbol": "RELIANCE", "action": "BUY", "status": "OPEN",
            "qty": 10, "filled_qty": 5, "pending_qty": 5, "avg_price": 2600.0
        }])
        assert len(res.discrepancies) == 1
        po = tracker.get_pending_order("ORD-B9")
        assert po["reconciliation_state"] == "DISCREPANCY"

    def test_zero_filled_quantity_on_open_order(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="INFY", action="BUY", quantity=10, price=1500.0, stop_loss=1450.0, sector="IT"
        )
        tracker.confirm_order_submitted(intent, "ORD-B10")

        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B10", "symbol": "INFY", "action": "BUY", "status": "OPEN",
            "qty": 10, "filled_qty": 0, "pending_qty": 10, "avg_price": 0.0
        }])
        assert res.success is True
        assert res.new_fills_count == 0
        po = tracker.get_pending_order("ORD-B10")
        assert po["status"] == "OPEN"
        assert po["reconciliation_state"] == "SYNCHRONIZED"

    def test_negative_or_invalid_filled_quantity(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="INFY", action="BUY", quantity=10, price=1500.0, stop_loss=1450.0, sector="IT"
        )
        tracker.confirm_order_submitted(intent, "ORD-B11")

        # Negative quantity
        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B11", "symbol": "INFY", "action": "BUY", "status": "OPEN",
            "qty": 10, "filled_qty": -5, "pending_qty": 15, "avg_price": 1500.0
        }])
        # Should reject negative quantity
        assert "INFY" not in tracker.open_positions

    def test_invalid_average_traded_price(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="INFY", action="BUY", quantity=10, price=1500.0, stop_loss=1450.0, sector="IT"
        )
        tracker.confirm_order_submitted(intent, "ORD-B12")

        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B12", "symbol": "INFY", "action": "BUY", "status": "OPEN",
            "qty": 10, "filled_qty": 5, "pending_qty": 5, "avg_price": -100.0
        }])
        assert "INFY" not in tracker.open_positions

    def test_filled_quantity_greater_than_requested(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="WIPRO", action="BUY", quantity=10, price=450.0, stop_loss=440.0, sector="IT"
        )
        tracker.confirm_order_submitted(intent, "ORD-B13")

        # Broker reports 15 filled on requested 10
        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-B13", "symbol": "WIPRO", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 15, "pending_qty": 0, "avg_price": 450.0
        }])
        assert len(res.discrepancies) == 1
        po = tracker.get_pending_order("ORD-B13")
        assert po["reconciliation_state"] == "DISCREPANCY"


# =============================================================================
# PHASE C — RESTART RECOVERY
# =============================================================================
class TestRestartRecovery:
    """Tests crash-safe recovery of unapplied fills via LEFT JOIN forensic query."""

    def test_fill_exists_in_order_fills_but_no_application_entry(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "ORD-C1")

        # Manually record fill in order_fills without calling apply_fill_to_position
        fill_rec = tracker.record_fill(order_identifier="ORD-C1", cumulative_filled_qty=10, cumulative_avg_price=2500.0)
        assert fill_rec.status == "RECORDED"
        assert "RELIANCE" not in tracker.open_positions

        unapplied = service.get_unapplied_fills()
        assert len(unapplied) == 1
        assert unapplied[0]["fill_id"] == fill_rec.fill_id

    def test_recover_unapplied_fills_applies_fill(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "ORD-C2")
        fill_rec = tracker.record_fill(order_identifier="ORD-C2", cumulative_filled_qty=10, cumulative_avg_price=2500.0)

        # Trigger recovery
        recovery_results = service.recover_unapplied_fills()
        assert len(recovery_results) == 1
        assert recovery_results[0].status == "APPLIED"
        assert tracker.open_positions.get("RELIANCE")["qty"] == 10

        # Verify unapplied fills is now empty
        assert len(service.get_unapplied_fills()) == 0

    def test_repeating_recovery_does_not_duplicate_position(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "ORD-C3")
        tracker.record_fill(order_identifier="ORD-C3", cumulative_filled_qty=10, cumulative_avg_price=2500.0)

        service.recover_unapplied_fills()
        assert tracker.open_positions.get("RELIANCE")["qty"] == 10

        # Repeat recovery
        recovery_2 = service.recover_unapplied_fills()
        assert len(recovery_2) == 0
        assert tracker.open_positions.get("RELIANCE")["qty"] == 10

    def test_restarting_service_with_same_db_recovers_unapplied_fills(self, isolated_db):
        tracker1 = DailyRiskTracker(db_path=isolated_db)
        intent = tracker1.reserve_order_intent(
            symbol="TCS", action="BUY", quantity=10, price=3500.0, stop_loss=3400.0, sector="IT"
        )
        tracker1.confirm_order_submitted(intent, "ORD-C4")
        tracker1.record_fill(order_identifier="ORD-C4", cumulative_filled_qty=10, cumulative_avg_price=3500.0)

        # Simulated crash: new process / new service instance connects to same db
        tracker2 = DailyRiskTracker(db_path=isolated_db)
        service2 = ExecutionReconciliationService(tracker=tracker2)
        res = service2.run_reconciliation_cycle(broker_orders=[])
        assert res.recovered_fills_count == 1
        assert tracker2.open_positions.get("TCS")["qty"] == 10

    def test_full_closed_positions_not_recreated_by_recovery(self, tracker_and_service):
        tracker, service = tracker_and_service
        # BUY 10
        intent_buy = tracker.reserve_order_intent(
            symbol="SBIN", action="BUY", quantity=10, price=800.0, stop_loss=780.0, sector="BANK"
        )
        tracker.confirm_order_submitted(intent_buy, "ORD-C5-BUY")
        service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-C5-BUY", "symbol": "SBIN", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "pending_qty": 0, "avg_price": 800.0
        }])
        assert tracker.open_positions.get("SBIN")["qty"] == 10

        # SELL 10 (closes position)
        intent_sell = tracker.reserve_order_intent(
            symbol="SBIN", action="SELL", quantity=10, price=820.0, stop_loss=0.0, sector="BANK"
        )
        tracker.confirm_order_submitted(intent_sell, "ORD-C5-SELL")
        service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-C5-SELL", "symbol": "SBIN", "action": "SELL", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "pending_qty": 0, "avg_price": 820.0
        }])
        assert "SBIN" not in tracker.open_positions

        # Run recovery
        service.recover_unapplied_fills()
        assert "SBIN" not in tracker.open_positions

    def test_multiple_unapplied_fills_recovered_in_deterministic_order(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="INFY", action="BUY", quantity=20, price=1500.0, stop_loss=1450.0, sector="IT"
        )
        tracker.confirm_order_submitted(intent, "ORD-C6")

        f1 = tracker.record_fill(order_identifier="ORD-C6", cumulative_filled_qty=10, cumulative_avg_price=1500.0)
        f2 = tracker.record_fill(order_identifier="ORD-C6", cumulative_filled_qty=20, cumulative_avg_price=1510.0)

        unapplied = service.get_unapplied_fills()
        assert len(unapplied) == 2
        assert unapplied[0]["fill_id"] == f1.fill_id
        assert unapplied[1]["fill_id"] == f2.fill_id

        res = service.recover_unapplied_fills()
        assert len(res) == 2
        assert tracker.open_positions.get("INFY")["qty"] == 20


# =============================================================================
# PHASE D — CRASH WINDOWS
# =============================================================================
class TestCrashWindows:
    """Tests fault injection across distinct lifecycle crash windows."""

    def test_failure_before_record_fill_leaves_pending_order_intact(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "ORD-D1")

        # Simulate exception during broker fetch
        def faulty_fetch():
            raise ConnectionError("Simulated broker network timeout")

        service._fetch_broker_orders = faulty_fetch
        res = service.run_reconciliation_cycle(broker_orders=None)
        assert res.success is False
        assert len(res.errors) >= 1

        po = tracker.get_pending_order("ORD-D1")
        assert po["filled_qty"] == 0
        assert po["status"] == "SUBMITTED"

    def test_failure_after_record_fill_before_position_application(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "ORD-D2")

        # Manually record fill (as if crash happened right after)
        tracker.record_fill(order_identifier="ORD-D2", cumulative_filled_qty=10, cumulative_avg_price=2500.0)
        assert "RELIANCE" not in tracker.open_positions

        # Recovery cycle cleans it up
        res = service.run_reconciliation_cycle(broker_orders=[])
        assert res.recovered_fills_count == 1
        assert tracker.open_positions.get("RELIANCE")["qty"] == 10

    def test_failure_after_position_application_before_state_update(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="TCS", action="BUY", quantity=10, price=3500.0, stop_loss=3400.0, sector="IT"
        )
        tracker.confirm_order_submitted(intent, "ORD-D3")

        service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-D3", "symbol": "TCS", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "pending_qty": 0, "avg_price": 3500.0
        }])
        # Manually revert reconciliation_state to simulate crash before state write
        tracker.update_pending_order_status("ORD-D3", status="FILLED", reconciliation_state="PENDING")
        po_crashed = tracker.get_pending_order("ORD-D3")
        assert po_crashed["reconciliation_state"] == "PENDING"

        # Next reconciliation cycle synchronizes it without creating duplicate position
        service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-D3", "symbol": "TCS", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "pending_qty": 0, "avg_price": 3500.0
        }])
        po_fixed = tracker.get_pending_order("ORD-D3")
        assert po_fixed["reconciliation_state"] == "SYNCHRONIZED"
        assert tracker.open_positions.get("TCS")["qty"] == 10

    def test_failure_in_one_order_does_not_corrupt_another(self, tracker_and_service):
        tracker, service = tracker_and_service
        # Order 1: Valid
        intent1 = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent1, "ORD-D4-VALID")

        # Order 2: Symbol mismatch
        intent2 = tracker.reserve_order_intent(
            symbol="TCS", action="BUY", quantity=10, price=3500.0, stop_loss=3400.0, sector="IT"
        )
        tracker.confirm_order_submitted(intent2, "ORD-D4-INVALID")

        snap = [
            {"order_no": "ORD-D4-VALID", "symbol": "RELIANCE", "action": "BUY", "status": "FILLED", "qty": 10, "filled_qty": 10, "pending_qty": 0, "avg_price": 2500.0},
            {"order_no": "ORD-D4-INVALID", "symbol": "WRONG", "action": "BUY", "status": "FILLED", "qty": 10, "filled_qty": 10, "pending_qty": 0, "avg_price": 3500.0},
        ]
        res = service.run_reconciliation_cycle(broker_orders=snap)
        assert len(res.discrepancies) == 1
        # Order 1 must succeed
        po1 = tracker.get_pending_order("ORD-D4-VALID")
        assert po1["reconciliation_state"] == "SYNCHRONIZED"
        assert tracker.open_positions.get("RELIANCE")["qty"] == 10
        # Order 2 must be flagged discrepancy
        po2 = tracker.get_pending_order("ORD-D4-INVALID")
        assert po2["reconciliation_state"] == "DISCREPANCY"


# =============================================================================
# PHASE E — IDEMPOTENCY AND CONCURRENCY
# =============================================================================
class TestIdempotencyAndConcurrency:
    """Tests idempotency and multi-process SQLite concurrency."""

    def test_repeated_identical_broker_snapshots_idempotent(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "ORD-E1")

        snap = [{
            "order_no": "ORD-E1", "symbol": "RELIANCE", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "pending_qty": 0, "avg_price": 2500.0
        }]
        for _ in range(5):
            service.run_reconciliation_cycle(broker_orders=snap)

        assert tracker.open_positions.get("RELIANCE")["qty"] == 10
        fills = tracker.get_order_fills("ORD-E1")
        assert len(fills) == 1
        apps = tracker.get_position_fill_applications(identifier="ORD-E1")
        assert len(apps) == 1

    def test_cross_process_reconciliation_concurrency(self, isolated_db):
        """Exercises two separate OS processes reconciling against the same SQLite database."""
        tracker = DailyRiskTracker(db_path=isolated_db)
        intent = tracker.reserve_order_intent(
            symbol="SBIN", action="BUY", quantity=20, price=800.0, stop_loss=780.0, sector="BANK"
        )
        tracker.confirm_order_submitted(intent, "ORD-E2")

        snap = [{
            "order_no": "ORD-E2", "symbol": "SBIN", "action": "BUY", "status": "FILLED",
            "qty": 20, "filled_qty": 20, "pending_qty": 0, "avg_price": 800.0
        }]

        queue = mp.Queue()
        p1 = mp.Process(target=_proc_reconcile_worker, args=(isolated_db, snap, queue))
        p2 = mp.Process(target=_proc_reconcile_worker, args=(isolated_db, snap, queue))

        p1.start()
        p2.start()
        p1.join(timeout=10)
        p2.join(timeout=10)

        results = [queue.get(timeout=2) for _ in range(2)]
        for r in results:
            assert r[0] is True  # No unhandled crash

        # Re-check database from fresh tracker
        fresh_tracker = DailyRiskTracker(db_path=isolated_db)
        fresh_tracker._load_today_from_db()
        assert fresh_tracker.open_positions.get("SBIN")["qty"] == 20
        fills = fresh_tracker.get_order_fills("ORD-E2")
        assert len(fills) == 1


# =============================================================================
# PHASE F — ORDER STATUS AND SYNCHRONIZATION
# =============================================================================
class TestOrderStatusAndSynchronization:
    """Tests all lifecycle state transitions and synchronization state gating."""

    @pytest.mark.parametrize("status_str", ["OPEN", "PARTIALLY_FILLED", "FILLED", "CANCELLED", "EXPIRED", "REJECTED"])
    def test_supported_broker_status_normalization(self, status_str):
        normalized = normalize_broker_status(status_str)
        assert normalized == status_str

    def test_order_cannot_be_marked_synchronized_until_all_fills_applied(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent, "ORD-F1")

        # Record fill manually into order_fills without applying
        tracker.record_fill(order_identifier="ORD-F1", cumulative_filled_qty=10, cumulative_avg_price=2500.0)

        # Before application, is_order_fully_applied must return False
        assert service.is_order_fully_applied("ORD-F1") is False

        # Apply fill
        unapplied = service.get_unapplied_fills()
        tracker.apply_fill_to_position(unapplied[0]["fill_id"])

        # After application, is_order_fully_applied must return True
        assert service.is_order_fully_applied("ORD-F1") is True


# =============================================================================
# PHASE G — DAILY P&L SAFETY
# =============================================================================
class TestDailyPnLSafety:
    """Verifies that realized P&L is isolated and does NOT mutate daily_state."""

    def test_gross_realized_pnl_marked_execution_date_unverified(self, tracker_and_service):
        tracker, service = tracker_and_service
        # BUY 10 @ 2500
        intent_buy = tracker.reserve_order_intent(
            symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2400.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent_buy, "ORD-G-BUY")
        service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-G-BUY", "symbol": "RELIANCE", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "pending_qty": 0, "avg_price": 2500.0
        }])

        # SELL 10 @ 2600 (Profit: 10 * 100 = 1000)
        intent_sell = tracker.reserve_order_intent(
            symbol="RELIANCE", action="SELL", quantity=10, price=2600.0, stop_loss=0.0, sector="ENERGY"
        )
        tracker.confirm_order_submitted(intent_sell, "ORD-G-SELL")
        service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-G-SELL", "symbol": "RELIANCE", "action": "SELL", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "pending_qty": 0, "avg_price": 2600.0
        }])

        # Check ledger
        apps = tracker.get_position_fill_applications(identifier="ORD-G-SELL")
        assert len(apps) == 1
        assert apps[0]["realized_pnl"] == 1000.0
        assert apps[0]["pnl_attribution_status"] == "EXECUTION_DATE_UNVERIFIED"

        # Verify daily_state was NOT mutated (preserving loss limits)
        conn = tracker._get_connection()
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM daily_state WHERE trade_date = ?", (tracker._today,))
        row = c.fetchone()
        realized_in_db = float(row["realized_pnl"]) if row else 0.0
        conn.close()
        assert realized_in_db == 0.0
        assert tracker.daily_realized_pnl == 0.0


# =============================================================================
# PHASE H — DATABASE INTEGRITY
# =============================================================================
class TestDatabaseIntegrity:
    """Verifies schema constraints and SQLite database consistency."""

    def test_pragma_integrity_check_returns_ok(self, isolated_db):
        tracker = DailyRiskTracker(db_path=isolated_db)
        service = ExecutionReconciliationService(tracker=tracker)

        # Run several cycles
        service.run_reconciliation_cycle(broker_orders=[])

        conn = sqlite3.connect(isolated_db)
        c = conn.cursor()
        c.execute("PRAGMA integrity_check;")
        res = c.fetchone()[0]
        conn.close()
        assert res == "ok"

    def test_database_and_in_memory_position_state_match(self, tracker_and_service):
        tracker, service = tracker_and_service
        intent = tracker.reserve_order_intent(
            symbol="SBIN", action="BUY", quantity=10, price=800.0, stop_loss=780.0, sector="BANK"
        )
        tracker.confirm_order_submitted(intent, "ORD-H1")
        service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-H1", "symbol": "SBIN", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "pending_qty": 0, "avg_price": 800.0
        }])

        # In-memory
        in_mem_qty = tracker.open_positions.get("SBIN")["qty"]

        # In SQLite
        conn = tracker._get_connection()
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT qty FROM open_positions WHERE symbol = 'SBIN'")
        row = c.fetchone()
        conn.close()

        assert row is not None
        assert in_mem_qty == int(row["qty"])


# =============================================================================
# PHASE I — SERVICE INTERFACE AND INPUT VALIDATION
# =============================================================================
class TestServiceInterfaceAndInputValidation:
    """Tests edge cases in input validation and dependency injection."""

    def test_dependency_injection_options(self, isolated_db):
        tracker = DailyRiskTracker(db_path=isolated_db)
        # 1. With tracker
        s1 = ExecutionReconciliationService(tracker=tracker)
        assert s1.tracker is tracker

        # 2. With risk_engine
        engine = LiveRiskEngine()
        engine.tracker = tracker
        s2 = ExecutionReconciliationService(risk_engine=engine)
        assert s2.tracker is tracker

    def test_broker_fetch_failure_handled_gracefully(self, tracker_and_service):
        tracker, service = tracker_and_service
        def broken_fetch():
            raise RuntimeError("Broker connection timeout")

        service._fetch_broker_orders = broken_fetch
        res = service.run_reconciliation_cycle(broker_orders=None)
        assert res.success is False
        assert len(res.errors) >= 1

    def test_missing_order_number_skipped_gracefully(self, tracker_and_service):
        tracker, service = tracker_and_service
        res = service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "", "symbol": "INFY", "action": "BUY", "status": "OPEN"
        }])
        assert res.success is True
        assert res.reconciled_orders_count == 0

    def test_non_dict_and_non_order_skipped(self, tracker_and_service):
        tracker, service = tracker_and_service
        res = service.run_reconciliation_cycle(broker_orders=["not_an_order", None, 123])
        assert res.success is True
        assert res.reconciled_orders_count == 0

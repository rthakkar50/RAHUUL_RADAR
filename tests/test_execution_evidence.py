"""
Unit & Integration Tests: Durable Execution Evidence & Multi-Day Position Persistence
======================================================================================
Step 1D-R3B3.2T Permanent Regression Suite for:
  - Durable order_fills evidence table and indexes
  - Atomic record_fill() execution telemetry
  - Cumulative snapshot math & Decimal precision
  - Idempotency and intra/cross-process concurrency
  - Out-of-order & malformed snapshot rejection
  - Atomic rollback safety under SQLite trigger failures
  - Multi-day open-position recovery across date boundaries
  - Strict position accounting isolation (no position creation from fills)
"""

import os
import sys
import math
import sqlite3
import tempfile
import threading
import subprocess
from datetime import datetime, date
from decimal import Decimal
from typing import Dict, Any, List

import pytest

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    RiskConfig,
    FillRecordResult,
)


@pytest.fixture
def tmp_db_path(tmp_path):
    """Provides an isolated temporary database path for each test."""
    db_file = tmp_path / "test_risk_state.db"
    return str(db_file)


@pytest.fixture
def isolated_tracker(tmp_db_path):
    """Provides an isolated DailyRiskTracker instance with an initialized SQLite DB."""
    DailyRiskTracker._instance = None
    tracker = DailyRiskTracker(db_path=tmp_db_path)
    return tracker


# =============================================================================
# Phase B: Schema and Migration Tests
# =============================================================================

class TestSchemaAndMigration:
    """Verifies DDL schema, columns, types, indexes, and additive migration stability."""

    def test_order_fills_table_initialization(self, isolated_tracker):
        """Verifies order_fills table is created upon database initialization."""
        conn = isolated_tracker._get_connection()
        try:
            c = conn.cursor()
            c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='order_fills'")
            row = c.fetchone()
            assert row is not None
            assert row[0] == "order_fills"
        finally:
            conn.close()

    def test_all_required_columns_and_types(self, isolated_tracker):
        """Verifies all 19 required columns and their SQLite types in order_fills."""
        conn = isolated_tracker._get_connection()
        try:
            c = conn.cursor()
            c.execute("PRAGMA table_info(order_fills)")
            cols = {row[1]: row[2].upper() for row in c.fetchall()}

            expected_cols = {
                "fill_id": "TEXT",
                "order_intent_id": "TEXT",
                "order_no": "TEXT",
                "account_id": "TEXT",
                "symbol": "TEXT",
                "action": "TEXT",
                "exchange": "TEXT",
                "product": "TEXT",
                "previous_cumulative_qty": "INTEGER",
                "cumulative_filled_qty": "INTEGER",
                "delta_qty": "INTEGER",
                "previous_cumulative_avg_price": "REAL",
                "cumulative_avg_price": "REAL",
                "previous_cumulative_value": "REAL",
                "cumulative_value": "REAL",
                "delta_value": "REAL",
                "effective_fill_price": "REAL",
                "observed_at": "TEXT",
                "created_at": "TEXT",
            }

            for col_name, col_type in expected_cols.items():
                assert col_name in cols, f"Missing column '{col_name}' in order_fills"
                assert cols[col_name] == col_type, f"Column '{col_name}' type mismatch: expected {col_type}, got {cols[col_name]}"
        finally:
            conn.close()

    def test_required_indexes_and_unique_constraint(self, isolated_tracker):
        """Verifies required indexes and uniqueness constraint on (order_no, cumulative_filled_qty)."""
        conn = isolated_tracker._get_connection()
        try:
            c = conn.cursor()
            c.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='order_fills'")
            indexes = {row[0] for row in c.fetchall()}

            assert "idx_order_fills_order_no" in indexes
            assert "idx_order_fills_order_intent_id" in indexes
            assert "idx_order_fills_symbol" in indexes

            # Verify UNIQUE constraint prevents duplicate (order_no, cumulative_filled_qty)
            now_iso = datetime.now().isoformat()
            c.execute("""
                INSERT INTO order_fills (
                    fill_id, order_intent_id, order_no, account_id, symbol, action,
                    exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                    delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                    previous_cumulative_value, cumulative_value, delta_value,
                    effective_fill_price, observed_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, ("F1", "I1", "ORD100", "PRIMARY", "INFY", "BUY", "NSE", "I",
                  0, 5, 5, 0.0, 1500.0, 0.0, 7500.0, 7500.0, 1500.0, now_iso, now_iso))
            conn.commit()

            with pytest.raises(sqlite3.IntegrityError):
                c.execute("""
                    INSERT INTO order_fills (
                        fill_id, order_intent_id, order_no, account_id, symbol, action,
                        exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                        delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                        previous_cumulative_value, cumulative_value, delta_value,
                        effective_fill_price, observed_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, ("F2", "I2", "ORD100", "PRIMARY", "INFY", "BUY", "NSE", "I",
                      0, 5, 5, 0.0, 1500.0, 0.0, 7500.0, 7500.0, 1500.0, now_iso, now_iso))
                conn.commit()
        finally:
            conn.close()

    def test_repeated_tracker_initialization_no_duplicate_objects(self, tmp_db_path):
        """Verifies repeatedly instantiating DailyRiskTracker on same DB is idempotent."""
        for _ in range(3):
            DailyRiskTracker._instance = None
            t = DailyRiskTracker(db_path=tmp_db_path)
            conn = t._get_connection()
            c = conn.cursor()
            c.execute("PRAGMA integrity_check")
            assert c.fetchone()[0] == "ok"
            conn.close()

    def test_existing_pending_orders_and_positions_survive_initialization(self, tmp_db_path):
        """Verifies pending_orders and open_positions survive initialization without data loss."""
        DailyRiskTracker._instance = None
        t1 = DailyRiskTracker(db_path=tmp_db_path)
        intent = t1.reserve_order_intent("RELIANCE", "BUY", 10, 2500.0, order_intent_id="INT-SURVIVE-1")
        t1.confirm_order_submitted(intent, "ORD-SURVIVE-1")

        conn = t1._get_connection()
        conn.execute("""
            INSERT INTO open_positions (symbol, trade_date, qty, entry_price, stop_loss, sector, product)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, ("SBIN", "2026-11-20", 50, 750.0, 730.0, "BANKING", "I"))
        conn.commit()
        conn.close()

        # Re-initialize tracker
        DailyRiskTracker._instance = None
        t2 = DailyRiskTracker(db_path=tmp_db_path)
        po = t2.get_pending_order("INT-SURVIVE-1")
        assert po is not None
        assert po["order_no"] == "ORD-SURVIVE-1"
        assert "SBIN" in t2.open_positions
        assert t2.open_positions["SBIN"]["qty"] == 50

    def test_fill_records_remain_stored_after_repeated_initialization(self, isolated_tracker, tmp_db_path):
        """Verifies fill records remain persisted and retrievable across restarts."""
        intent = isolated_tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0, order_intent_id="INT-TCS-01")
        isolated_tracker.confirm_order_submitted(intent, "PM-TCS-01")
        res = isolated_tracker.record_fill("PM-TCS-01", cumulative_filled_qty=4, cumulative_avg_price=3500.0)
        assert res.success is True

        # Re-initialize
        DailyRiskTracker._instance = None
        t_fresh = DailyRiskTracker(db_path=tmp_db_path)
        fills = t_fresh.get_order_fills("PM-TCS-01")
        assert len(fills) == 1
        assert fills[0]["fill_id"] == "FILL-PM-TCS-01-4"
        assert fills[0]["delta_qty"] == 4
        assert fills[0]["effective_fill_price"] == 3500.0


# =============================================================================
# Phase C: Cumulative Fill Math Tests
# =============================================================================

class TestCumulativeFillMath:
    """Verifies cumulative delta calculations and Decimal precision."""

    def test_first_buy_partial_fill_math(self, isolated_tracker):
        """
        Verifies first partial fill:
          prev: 0 @ 0.0, new: 4 @ 2490.0
          delta_qty = 4, delta_value = 9960.0, effective_fill_price = 2490.0
        """
        intent = isolated_tracker.reserve_order_intent("RELIANCE", "BUY", 10, 2500.0, order_intent_id="INT-MATH-01")
        isolated_tracker.confirm_order_submitted(intent, "ORD-MATH-01")

        res = isolated_tracker.record_fill("ORD-MATH-01", cumulative_filled_qty=4, cumulative_avg_price=2490.0)
        assert res.success is True
        assert res.status == "RECORDED"
        assert res.fill_id == "FILL-ORD-MATH-01-4"
        assert res.delta_qty == 4
        assert res.effective_fill_price == 2490.0
        assert res.cumulative_filled_qty == 4
        assert res.cumulative_avg_price == 2490.0

        po = isolated_tracker.get_pending_order("ORD-MATH-01")
        assert po["filled_qty"] == 4
        assert po["remaining_qty"] == 6
        assert po["status"] == "PARTIALLY_FILLED"
        assert po["avg_fill_price"] == 2490.0

        fills = isolated_tracker.get_order_fills("ORD-MATH-01")
        assert len(fills) == 1
        assert fills[0]["previous_cumulative_qty"] == 0
        assert fills[0]["cumulative_filled_qty"] == 4
        assert fills[0]["delta_qty"] == 4
        assert fills[0]["previous_cumulative_value"] == 0.0
        assert fills[0]["cumulative_value"] == 9960.0
        assert fills[0]["delta_value"] == 9960.0
        assert fills[0]["effective_fill_price"] == 2490.0

    def test_second_incremental_buy_fill_math(self, isolated_tracker):
        """
        Verifies prompt specification:
          prev: 4 @ 2490.00
          new: 10 @ 2500.00
          delta_qty = 6
          delta_value = (10 * 2500.00) - (4 * 2490.00) = 25000 - 9960 = 15040.00
          effective_fill_price = 15040.00 / 6 = 2506.6667
        """
        intent = isolated_tracker.reserve_order_intent("RELIANCE", "BUY", 10, 2500.0, order_intent_id="INT-MATH-02")
        isolated_tracker.confirm_order_submitted(intent, "ORD-MATH-02")

        # Snapshot 1
        isolated_tracker.record_fill("ORD-MATH-02", cumulative_filled_qty=4, cumulative_avg_price=2490.0)

        # Snapshot 2
        res2 = isolated_tracker.record_fill("ORD-MATH-02", cumulative_filled_qty=10, cumulative_avg_price=2500.0)
        assert res2.success is True
        assert res2.status == "RECORDED"
        assert res2.fill_id == "FILL-ORD-MATH-02-10"
        assert res2.delta_qty == 6
        assert abs(res2.effective_fill_price - 2506.6667) < 0.001
        assert res2.cumulative_filled_qty == 10
        assert res2.cumulative_avg_price == 2500.0

        po = isolated_tracker.get_pending_order("ORD-MATH-02")
        assert po["filled_qty"] == 10
        assert po["remaining_qty"] == 0
        assert po["status"] == "FILLED"
        assert po["avg_fill_price"] == 2500.0

        fills = isolated_tracker.get_order_fills("ORD-MATH-02")
        assert len(fills) == 2
        f2 = fills[1]
        assert f2["previous_cumulative_qty"] == 4
        assert f2["cumulative_filled_qty"] == 10
        assert f2["delta_qty"] == 6
        assert f2["previous_cumulative_value"] == 9960.0
        assert f2["cumulative_value"] == 25000.0
        assert f2["delta_value"] == 15040.0
        assert abs(f2["effective_fill_price"] - 2506.6667) < 0.001

    def test_full_cumulative_fill_in_single_step(self, isolated_tracker):
        """Verifies an order that fills completely in one snapshot."""
        intent = isolated_tracker.reserve_order_intent("HDFC", "BUY", 5, 1000.0, order_intent_id="INT-MATH-03")
        isolated_tracker.confirm_order_submitted(intent, "ORD-MATH-03")

        res = isolated_tracker.record_fill("ORD-MATH-03", cumulative_filled_qty=5, cumulative_avg_price=1000.0)
        assert res.success is True
        assert res.status == "RECORDED"
        assert res.delta_qty == 5
        assert res.effective_fill_price == 1000.0

        po = isolated_tracker.get_pending_order("ORD-MATH-03")
        assert po["status"] == "FILLED"
        assert po["remaining_qty"] == 0

    def test_first_sell_fill_evidence_math(self, isolated_tracker):
        """Verifies SELL order fill recording and arithmetic."""
        # Setup confirmed position in DB
        conn = isolated_tracker._get_connection()
        conn.execute("""
            INSERT INTO open_positions (symbol, trade_date, qty, entry_price, stop_loss, sector, product)
            VALUES ('INFY', '2026-11-20', 20, 1500.0, 1450.0, 'IT', 'I')
        """)
        conn.commit()
        conn.close()
        isolated_tracker.open_positions["INFY"] = {"qty": 20, "entry_price": 1500.0, "stop_loss": 1450.0, "sector": "IT", "product": "I"}

        intent = isolated_tracker.reserve_order_intent("INFY", "SELL", 10, 1600.0, order_intent_id="INT-SELL-01")
        isolated_tracker.confirm_order_submitted(intent, "ORD-SELL-01")

        res = isolated_tracker.record_fill("ORD-SELL-01", cumulative_filled_qty=10, cumulative_avg_price=1620.0)
        assert res.success is True
        assert res.status == "RECORDED"
        assert res.fill_id == "FILL-ORD-SELL-01-10"
        assert res.delta_qty == 10
        assert res.effective_fill_price == 1620.0

        fills = isolated_tracker.get_order_fills("ORD-SELL-01")
        assert len(fills) == 1
        assert fills[0]["action"] == "SELL"
        assert fills[0]["cumulative_filled_qty"] == 10


# =============================================================================
# Phase D: Idempotency Tests
# =============================================================================

class TestIdempotencyAndConcurrency:
    """Verifies duplicate snapshot handling and thread/process concurrency safety."""

    def test_identical_repeated_snapshot_returns_duplicate(self, isolated_tracker):
        """Verifies identical repeated snapshot returns DUPLICATE with delta_qty=0."""
        intent = isolated_tracker.reserve_order_intent("ITC", "BUY", 10, 400.0, order_intent_id="INT-IDEM-01")
        isolated_tracker.confirm_order_submitted(intent, "ORD-IDEM-01")

        res1 = isolated_tracker.record_fill("ORD-IDEM-01", cumulative_filled_qty=5, cumulative_avg_price=400.0)
        assert res1.status == "RECORDED"

        # Identical duplicate snapshot
        res2 = isolated_tracker.record_fill("ORD-IDEM-01", cumulative_filled_qty=5, cumulative_avg_price=400.0)
        assert res2.success is True
        assert res2.status == "DUPLICATE"
        assert res2.delta_qty == 0

    def test_no_second_fill_row_or_telemetry_mutation_on_duplicate(self, isolated_tracker):
        """Verifies repeated duplicates never insert rows or mutate pending order filled_qty."""
        intent = isolated_tracker.reserve_order_intent("ITC", "BUY", 10, 400.0, order_intent_id="INT-IDEM-02")
        isolated_tracker.confirm_order_submitted(intent, "ORD-IDEM-02")

        isolated_tracker.record_fill("ORD-IDEM-02", cumulative_filled_qty=6, cumulative_avg_price=400.0)
        for _ in range(4):
            isolated_tracker.record_fill("ORD-IDEM-02", cumulative_filled_qty=6, cumulative_avg_price=400.0)

        fills = isolated_tracker.get_order_fills("ORD-IDEM-02")
        assert len(fills) == 1

        po = isolated_tracker.get_pending_order("ORD-IDEM-02")
        assert po["filled_qty"] == 6
        assert po["remaining_qty"] == 4

    def test_deterministic_fill_id_is_stable(self, isolated_tracker):
        """Verifies deterministic fill_id format 'FILL-{order_no}-{qty}'."""
        intent = isolated_tracker.reserve_order_intent("WIPRO", "BUY", 10, 500.0, order_intent_id="INT-IDEM-03")
        isolated_tracker.confirm_order_submitted(intent, "PM-WIPRO-99")

        res = isolated_tracker.record_fill("PM-WIPRO-99", cumulative_filled_qty=7, cumulative_avg_price=500.0)
        assert res.fill_id == "FILL-PM-WIPRO-99-7"

    def test_database_unique_constraint_prevents_duplicate_fill_evidence(self, isolated_tracker):
        """Verifies raw SQLite INSERT with duplicate (order_no, cumulative_filled_qty) fails."""
        intent = isolated_tracker.reserve_order_intent("WIPRO", "BUY", 10, 500.0, order_intent_id="INT-IDEM-04")
        isolated_tracker.confirm_order_submitted(intent, "PM-WIPRO-100")
        isolated_tracker.record_fill("PM-WIPRO-100", cumulative_filled_qty=5, cumulative_avg_price=500.0)

        conn = isolated_tracker._get_connection()
        now_iso = datetime.now().isoformat()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("""
                INSERT INTO order_fills (
                    fill_id, order_intent_id, order_no, account_id, symbol, action,
                    exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                    delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                    previous_cumulative_value, cumulative_value, delta_value,
                    effective_fill_price, observed_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, ("FILL-ANOTHER-KEY", "INT-IDEM-04", "PM-WIPRO-100", "PRIMARY", "WIPRO", "BUY",
                  "NSE", "I", 0, 5, 5, 0.0, 500.0, 0.0, 2500.0, 2500.0, 500.0, now_iso, now_iso))
        conn.close()

    def test_concurrent_threads_same_snapshot_exactly_one_fill(self, isolated_tracker):
        """
        Concurrency Test: 10 concurrent threads attempt to record the same snapshot.
        Verifies exactly 1 thread records the fill, others return DUPLICATE,
        and exactly 1 row is written to order_fills.
        """
        intent = isolated_tracker.reserve_order_intent("CIPLA", "BUY", 20, 1200.0, order_intent_id="INT-TH-01")
        isolated_tracker.confirm_order_submitted(intent, "PM-CIPLA-01")

        results = []
        errors = []

        def worker():
            try:
                res = isolated_tracker.record_fill("PM-CIPLA-01", cumulative_filled_qty=10, cumulative_avg_price=1200.0)
                results.append(res)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0
        assert len(results) == 10

        recorded_count = sum(1 for r in results if r.status == "RECORDED")
        duplicate_count = sum(1 for r in results if r.status == "DUPLICATE")

        assert recorded_count == 1
        assert duplicate_count == 9

        fills = isolated_tracker.get_order_fills("PM-CIPLA-01")
        assert len(fills) == 1

    def test_cross_process_same_snapshot_exactly_one_fill(self, tmp_db_path):
        """
        Cross-Process Concurrency Test: 4 separate OS processes attempt to record
        the same snapshot against the same database file simultaneously.
        Verifies exactly 1 process records the fill, others return DUPLICATE,
        and exactly 1 row exists in order_fills.
        """
        DailyRiskTracker._instance = None
        t = DailyRiskTracker(db_path=tmp_db_path)
        intent = t.reserve_order_intent("TATAMOTORS", "BUY", 20, 900.0, order_intent_id="INT-XP-01")
        t.confirm_order_submitted(intent, "PM-XP-01")

        script = """
import sys
sys.path.insert(0, sys.argv[3])
from core.live_risk_engine import DailyRiskTracker
db_path = sys.argv[1]
order_no = sys.argv[2]
try:
    DailyRiskTracker._instance = None
    t = DailyRiskTracker(db_path=db_path)
    res = t.record_fill(order_no, cumulative_filled_qty=10, cumulative_avg_price=900.0)
    print(res.status)
except Exception as e:
    print('ERROR:', e)
"""
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        procs = []
        for _ in range(4):
            p = subprocess.Popen(
                [sys.executable, "-c", script, tmp_db_path, "PM-XP-01", repo_root],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            procs.append(p)

        statuses = []
        for p in procs:
            out, err = p.communicate()
            statuses.append(out.strip())

        recorded_count = statuses.count("RECORDED")
        duplicate_count = statuses.count("DUPLICATE")

        assert recorded_count == 1
        assert duplicate_count == 3

        fills = t.get_order_fills("PM-XP-01")
        assert len(fills) == 1


# =============================================================================
# Phase E: Invalid and Out-of-Order Snapshots
# =============================================================================

class TestInvalidAndOutOfOrderSnapshots:
    """Verifies system protection against out-of-order, malformed, or corrupt execution data."""

    def test_lower_cumulative_quantity_discrepancy(self, isolated_tracker):
        """Verifies snapshot with lower quantity than already recorded is flagged as discrepancy."""
        intent = isolated_tracker.reserve_order_intent("AXISBANK", "BUY", 10, 1000.0, order_intent_id="INT-INV-01")
        isolated_tracker.confirm_order_submitted(intent, "PM-AXIS-01")
        isolated_tracker.record_fill("PM-AXIS-01", cumulative_filled_qty=6, cumulative_avg_price=1000.0)

        # Incoming snapshot with lower quantity (4 < 6)
        res = isolated_tracker.record_fill("PM-AXIS-01", cumulative_filled_qty=4, cumulative_avg_price=1000.0)
        assert res.success is False
        assert res.status == "DISCREPANCY"
        assert "less than recorded filled quantity" in res.discrepancy_reason

        po = isolated_tracker.get_pending_order("PM-AXIS-01")
        assert po["filled_qty"] == 6  # Preserved
        assert po["reconciliation_state"] == "DISCREPANCY"
        assert len(isolated_tracker.get_order_fills("PM-AXIS-01")) == 1

    def test_same_quantity_with_changed_average_price(self, isolated_tracker):
        """Verifies same quantity with changed average price is flagged without mutating records."""
        intent = isolated_tracker.reserve_order_intent("AXISBANK", "BUY", 10, 1000.0, order_intent_id="INT-INV-02")
        isolated_tracker.confirm_order_submitted(intent, "PM-AXIS-02")
        isolated_tracker.record_fill("PM-AXIS-02", cumulative_filled_qty=5, cumulative_avg_price=1000.0)

        res = isolated_tracker.record_fill("PM-AXIS-02", cumulative_filled_qty=5, cumulative_avg_price=1050.0)
        assert res.success is False
        assert res.status == "DISCREPANCY"
        assert "Average traded price changed" in res.discrepancy_reason

        po = isolated_tracker.get_pending_order("PM-AXIS-02")
        assert po["avg_fill_price"] == 1000.0  # Not mutated
        assert po["reconciliation_state"] == "DISCREPANCY"
        assert len(isolated_tracker.get_order_fills("PM-AXIS-02")) == 1

    def test_cumulative_quantity_exceeding_requested_quantity(self, isolated_tracker):
        """Verifies snapshot exceeding requested quantity is flagged and rejected."""
        intent = isolated_tracker.reserve_order_intent("AXISBANK", "BUY", 10, 1000.0, order_intent_id="INT-INV-03")
        isolated_tracker.confirm_order_submitted(intent, "PM-AXIS-03")

        res = isolated_tracker.record_fill("PM-AXIS-03", cumulative_filled_qty=15, cumulative_avg_price=1000.0)
        assert res.success is False
        assert res.status == "DISCREPANCY"
        assert "exceeds requested quantity" in res.discrepancy_reason

        po = isolated_tracker.get_pending_order("PM-AXIS-03")
        assert po["filled_qty"] == 0
        assert po["reconciliation_state"] == "DISCREPANCY"
        assert len(isolated_tracker.get_order_fills("PM-AXIS-03")) == 0

    def test_negative_quantity_rejected(self, isolated_tracker):
        """Verifies negative quantity snapshot is safely rejected."""
        intent = isolated_tracker.reserve_order_intent("KOTAK", "BUY", 10, 1800.0, order_intent_id="INT-INV-04")
        isolated_tracker.confirm_order_submitted(intent, "PM-KOTAK-01")

        res = isolated_tracker.record_fill("PM-KOTAK-01", cumulative_filled_qty=-5, cumulative_avg_price=1800.0)
        assert res.success is False
        assert res.status == "REJECTED"
        assert len(isolated_tracker.get_order_fills("PM-KOTAK-01")) == 0

    def test_zero_quantity_no_fill_behavior(self, isolated_tracker):
        """Verifies 0 filled snapshot on an unfilled order is treated as DUPLICATE no-op."""
        intent = isolated_tracker.reserve_order_intent("KOTAK", "BUY", 10, 1800.0, order_intent_id="INT-INV-05")
        isolated_tracker.confirm_order_submitted(intent, "PM-KOTAK-02")

        res = isolated_tracker.record_fill("PM-KOTAK-02", cumulative_filled_qty=0, cumulative_avg_price=0.0)
        assert res.success is True
        assert res.status == "DUPLICATE"
        assert res.delta_qty == 0
        assert len(isolated_tracker.get_order_fills("PM-KOTAK-02")) == 0

    def test_negative_execution_price_rejected(self, isolated_tracker):
        """Verifies negative price snapshot is rejected."""
        intent = isolated_tracker.reserve_order_intent("KOTAK", "BUY", 10, 1800.0, order_intent_id="INT-INV-06")
        isolated_tracker.confirm_order_submitted(intent, "PM-KOTAK-03")

        res = isolated_tracker.record_fill("PM-KOTAK-03", cumulative_filled_qty=5, cumulative_avg_price=-50.0)
        assert res.success is False
        assert res.status == "REJECTED"

    def test_nan_and_infinite_execution_prices_rejected(self, isolated_tracker):
        """Verifies NaN, +Inf, -Inf prices are safely rejected without exception."""
        intent = isolated_tracker.reserve_order_intent("KOTAK", "BUY", 10, 1800.0, order_intent_id="INT-INV-07")
        isolated_tracker.confirm_order_submitted(intent, "PM-KOTAK-04")

        for bad_price in (float("nan"), float("inf"), float("-inf")):
            res = isolated_tracker.record_fill("PM-KOTAK-04", cumulative_filled_qty=5, cumulative_avg_price=bad_price)
            assert res.success is False
            assert res.status == "REJECTED"

    def test_non_positive_delta_value_discrepancy(self, isolated_tracker):
        """
        Verifies impossible price collapse resulting in delta_value <= 0 is flagged:
          prev: 4 @ 100.0 (value 400.0)
          new: 5 @ 10.0 (value 50.0) -> delta_value = -350.0
        """
        intent = isolated_tracker.reserve_order_intent("MARUTI", "BUY", 10, 100.0, order_intent_id="INT-INV-08")
        isolated_tracker.confirm_order_submitted(intent, "PM-MARUTI-01")
        isolated_tracker.record_fill("PM-MARUTI-01", cumulative_filled_qty=4, cumulative_avg_price=100.0)

        res = isolated_tracker.record_fill("PM-MARUTI-01", cumulative_filled_qty=5, cumulative_avg_price=10.0)
        assert res.success is False
        assert res.status == "DISCREPANCY"
        assert "non-positive" in res.discrepancy_reason
        assert len(isolated_tracker.get_order_fills("PM-MARUTI-01")) == 1

    def test_rejected_snapshot_never_mutates_actual_positions(self, isolated_tracker):
        """Verifies rejected or discrepancy snapshots never create or mutate open positions."""
        intent = isolated_tracker.reserve_order_intent("MARUTI", "BUY", 10, 100.0, order_intent_id="INT-INV-09")
        isolated_tracker.confirm_order_submitted(intent, "PM-MARUTI-02")

        # Send bad snapshot
        isolated_tracker.record_fill("PM-MARUTI-02", cumulative_filled_qty=20, cumulative_avg_price=100.0)

        assert len(isolated_tracker.open_positions) == 0
        conn = isolated_tracker._get_connection()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM open_positions")
        assert c.fetchone()[0] == 0
        conn.close()


# =============================================================================
# Phase F: Atomic Transaction Tests
# =============================================================================

class TestAtomicTransactions:
    """Verifies atomic all-or-nothing execution of fill insertion and telemetry update."""

    def test_pending_order_update_failure_rolls_back_fill(self, isolated_tracker):
        """
        Installs a SQLite trigger that aborts pending_orders UPDATE.
        Verifies transaction rolls back completely: 0 rows in order_fills,
        filled_qty remains 0, and integrity check is ok.
        """
        intent = isolated_tracker.reserve_order_intent("BAJAJ", "BUY", 10, 1500.0, order_intent_id="INT-ATOMIC-01")
        isolated_tracker.confirm_order_submitted(intent, "PM-BAJAJ-01")

        conn = isolated_tracker._get_connection()
        conn.execute("""
            CREATE TRIGGER abort_pending_orders_update
            BEFORE UPDATE ON pending_orders
            FOR EACH ROW
            WHEN NEW.filled_qty > 0
            BEGIN
                SELECT RAISE(ABORT, 'Simulated update failure');
            END;
        """)
        conn.commit()
        conn.close()

        res = isolated_tracker.record_fill("PM-BAJAJ-01", cumulative_filled_qty=5, cumulative_avg_price=1500.0)
        assert res.success is False
        assert res.status == "DISCREPANCY"

        # Check order_fills has 0 rows
        fills = isolated_tracker.get_order_fills("PM-BAJAJ-01")
        assert len(fills) == 0

        # Check pending order filled_qty is 0
        po = isolated_tracker.get_pending_order("PM-BAJAJ-01")
        assert po["filled_qty"] == 0
        assert po["status"] == "SUBMITTED"

        # Verify integrity
        conn = isolated_tracker._get_connection()
        c = conn.cursor()
        c.execute("PRAGMA integrity_check")
        assert c.fetchone()[0] == "ok"
        conn.close()

    def test_non_existent_pending_order_rolls_back(self, isolated_tracker):
        """Verifies attempting to record fill for unknown order rolls back cleanly."""
        res = isolated_tracker.record_fill("PM-NONEXISTENT", cumulative_filled_qty=5, cumulative_avg_price=100.0)
        assert res.success is False
        assert res.status == "NOT_FOUND"

        conn = isolated_tracker._get_connection()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM order_fills")
        assert c.fetchone()[0] == 0
        conn.close()


# =============================================================================
# Phase G: Multi-Day Position Recovery Tests
# =============================================================================

class TestMultiDayPositionRecovery:
    """Verifies that open_positions load regardless of trade_date across restarts."""

    def test_multi_day_positions_loaded_across_dates(self, tmp_db_path):
        """
        Inserts positions with:
          - A date 3 days ago ('2026-11-18')
          - Yesterday's date ('2026-11-20')
          - Today's date
        Verifies fresh tracker loads all 3 positions, preserving exact trade_dates.
        """
        DailyRiskTracker._instance = None
        t1 = DailyRiskTracker(db_path=tmp_db_path)
        conn = t1._get_connection()
        today_str = str(date.today())

        conn.execute("""
            INSERT INTO open_positions (symbol, trade_date, qty, entry_price, stop_loss, sector, product)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, ("TCS", "2026-11-18", 10, 3500.0, 3400.0, "IT", "C"))

        conn.execute("""
            INSERT INTO open_positions (symbol, trade_date, qty, entry_price, stop_loss, sector, product)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, ("INFY", "2026-11-20", 25, 1500.0, 1450.0, "IT", "I"))

        conn.execute("""
            INSERT INTO open_positions (symbol, trade_date, qty, entry_price, stop_loss, sector, product)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, ("RELIANCE", today_str, 5, 2500.0, 2450.0, "ENERGY", "I"))

        conn.commit()
        conn.close()

        # Initialize fresh tracker
        DailyRiskTracker._instance = None
        fresh_tracker = DailyRiskTracker(db_path=tmp_db_path)

        assert len(fresh_tracker.open_positions) == 3
        assert "TCS" in fresh_tracker.open_positions
        assert fresh_tracker.open_positions["TCS"]["trade_date"] == "2026-11-18"
        assert fresh_tracker.open_positions["TCS"]["qty"] == 10
        assert fresh_tracker.open_positions["TCS"]["entry_price"] == 3500.0
        assert fresh_tracker.open_positions["TCS"]["stop_loss"] == 3400.0
        assert fresh_tracker.open_positions["TCS"]["sector"] == "IT"
        assert fresh_tracker.open_positions["TCS"]["product"] == "C"

        assert "INFY" in fresh_tracker.open_positions
        assert fresh_tracker.open_positions["INFY"]["trade_date"] == "2026-11-20"
        assert fresh_tracker.open_positions["INFY"]["qty"] == 25

        assert "RELIANCE" in fresh_tracker.open_positions
        assert fresh_tracker.open_positions["RELIANCE"]["trade_date"] == today_str
        assert fresh_tracker.open_positions["RELIANCE"]["qty"] == 5

    def test_repeated_initialization_preserves_multi_day_positions(self, tmp_db_path):
        """Verifies repeated tracker initializations neither erase nor duplicate multi-day positions."""
        DailyRiskTracker._instance = None
        t = DailyRiskTracker(db_path=tmp_db_path)
        conn = t._get_connection()
        conn.execute("""
            INSERT INTO open_positions (symbol, trade_date, qty, entry_price, stop_loss, sector, product)
            VALUES ('HCLTECH', '2026-11-15', 30, 1200.0, 1150.0, 'IT', 'C')
        """)
        conn.commit()
        conn.close()

        for _ in range(3):
            DailyRiskTracker._instance = None
            fresh = DailyRiskTracker(db_path=tmp_db_path)
            assert len(fresh.open_positions) == 1
            assert fresh.open_positions["HCLTECH"]["qty"] == 30
            assert fresh.open_positions["HCLTECH"]["trade_date"] == "2026-11-15"

    def test_daily_state_date_reset_semantics_preserved(self, tmp_db_path, monkeypatch):
        """Verifies daily_state remains strictly date-filtered for today's session."""
        # Freeze the tracker's IST business date across all reconstructed instances.
        monkeypatch.setattr(DailyRiskTracker, "_get_current_ist_date", lambda self: "2026-11-21")
        DailyRiskTracker._instance = None
        t = DailyRiskTracker(db_path=tmp_db_path)
        conn = t._get_connection()

        # Insert yesterday's state
        conn.execute("""
            INSERT INTO daily_state (trade_date, realized_pnl, orders_count, consecutive_losses, kill_switch, auto_trading)
            VALUES ('2026-11-20', -4500.0, 12, 3, 0, 1)
        """)
        conn.commit()
        conn.close()

        # Fresh tracker initialized today must have clean daily counters
        DailyRiskTracker._instance = None
        fresh_today = DailyRiskTracker(db_path=tmp_db_path)
        assert fresh_today.daily_realized_pnl == 0.0
        assert fresh_today.orders_today == 0
        assert fresh_today.consecutive_losses == 0

        # Now insert today's state
        conn = fresh_today._get_connection()
        today_str = fresh_today._today
        conn.execute("""
            INSERT OR REPLACE INTO daily_state (trade_date, realized_pnl, orders_count, consecutive_losses, kill_switch, auto_trading)
            VALUES (?, 2500.0, 4, 1, 0, 1)
        """, (today_str,))
        conn.commit()
        conn.close()

        # Fresh tracker initialized today loads today's counters
        DailyRiskTracker._instance = None
        fresh_loaded = DailyRiskTracker(db_path=tmp_db_path)
        assert fresh_loaded.daily_realized_pnl == 2500.0
        assert fresh_loaded.orders_today == 4
        assert fresh_loaded.consecutive_losses == 1


# =============================================================================
# Phase H: Strict Position Accounting Boundary Tests
# =============================================================================

class TestStrictPositionAccountingBoundary:
    """Verifies that record_fill() strictly records fill evidence and NEVER mutates positions."""

    def test_record_fill_does_not_create_open_position(self, isolated_tracker):
        """Verifies recording a BUY fill creates zero positions in memory or database."""
        intent = isolated_tracker.reserve_order_intent("LT", "BUY", 10, 3000.0, order_intent_id="INT-BND-01")
        isolated_tracker.confirm_order_submitted(intent, "PM-LT-01")

        res = isolated_tracker.record_fill("PM-LT-01", cumulative_filled_qty=10, cumulative_avg_price=3000.0)
        assert res.success is True

        assert len(isolated_tracker.open_positions) == 0
        conn = isolated_tracker._get_connection()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM open_positions")
        assert c.fetchone()[0] == 0
        conn.close()

    def test_record_fill_does_not_change_existing_position_quantity(self, isolated_tracker):
        """Verifies recording a fill does not mutate existing open position quantities."""
        conn = isolated_tracker._get_connection()
        conn.execute("""
            INSERT INTO open_positions (symbol, trade_date, qty, entry_price, stop_loss, sector, product)
            VALUES ('LT', '2026-11-20', 10, 3000.0, 2900.0, 'INFRA', 'I')
        """)
        conn.commit()
        conn.close()
        isolated_tracker.open_positions["LT"] = {"qty": 10, "entry_price": 3000.0, "stop_loss": 2900.0, "sector": "INFRA", "product": "I"}

        intent = isolated_tracker.reserve_order_intent("SIEMENS", "BUY", 5, 4000.0, order_intent_id="INT-BND-02")
        isolated_tracker.confirm_order_submitted(intent, "PM-SIEMENS-01")

        isolated_tracker.record_fill("PM-SIEMENS-01", cumulative_filled_qty=5, cumulative_avg_price=4000.0)

        assert isolated_tracker.open_positions["LT"]["qty"] == 10
        conn = isolated_tracker._get_connection()
        c = conn.cursor()
        c.execute("SELECT qty FROM open_positions WHERE symbol = 'LT'")
        assert c.fetchone()[0] == 10
        conn.close()

    def test_record_fill_does_not_calculate_realized_pnl(self, isolated_tracker):
        """Verifies daily_realized_pnl remains completely unchanged by fill recording."""
        intent = isolated_tracker.reserve_order_intent("ONGC", "BUY", 100, 200.0, order_intent_id="INT-BND-03")
        isolated_tracker.confirm_order_submitted(intent, "PM-ONGC-01")

        initial_pnl = isolated_tracker.daily_realized_pnl
        isolated_tracker.record_fill("PM-ONGC-01", cumulative_filled_qty=100, cumulative_avg_price=205.0)

        assert isolated_tracker.daily_realized_pnl == initial_pnl

    def test_record_fill_does_not_close_or_reduce_sell_position(self, isolated_tracker):
        """Verifies SELL fill does not decrement open_positions in this step."""
        conn = isolated_tracker._get_connection()
        conn.execute("""
            INSERT INTO open_positions (symbol, trade_date, qty, entry_price, stop_loss, sector, product)
            VALUES ('COALINDIA', '2026-11-20', 50, 400.0, 380.0, 'ENERGY', 'I')
        """)
        conn.commit()
        conn.close()
        isolated_tracker.open_positions["COALINDIA"] = {"qty": 50, "entry_price": 400.0, "stop_loss": 380.0, "sector": "ENERGY", "product": "I"}

        intent = isolated_tracker.reserve_order_intent("COALINDIA", "SELL", 20, 420.0, order_intent_id="INT-BND-04")
        isolated_tracker.confirm_order_submitted(intent, "PM-COAL-01")

        res = isolated_tracker.record_fill("PM-COAL-01", cumulative_filled_qty=20, cumulative_avg_price=420.0)
        assert res.success is True

        # In this step, open_positions remains untouched
        assert isolated_tracker.open_positions["COALINDIA"]["qty"] == 50

    def test_register_order_executed_still_functions_independently(self, isolated_tracker):
        """Verifies register_order_executed() continues functioning as before for testing/legacy."""
        isolated_tracker.register_order_executed("BPCL", "BUY", 15, 350.0, 340.0, "ENERGY", "I")
        assert "BPCL" in isolated_tracker.open_positions
        assert isolated_tracker.open_positions["BPCL"]["qty"] == 15


# =============================================================================
# Phase I: LiveRiskEngine Delegates and Account Scope Tests
# =============================================================================

class TestLiveRiskEngineDelegatesAndAccountScope:
    """Verifies LiveRiskEngine delegators and account identity boundary."""

    def test_live_risk_engine_delegates(self, tmp_db_path):
        """Verifies LiveRiskEngine.record_fill and get_order_fills delegate correctly."""
        DailyRiskTracker._instance = None
        LiveRiskEngine._instance = None

        engine = LiveRiskEngine()
        engine.tracker = DailyRiskTracker(db_path=tmp_db_path)

        intent = engine.reserve_order_intent("SUNPHARMA", "BUY", 10, 1100.0, order_intent_id="INT-DEL-01")
        engine.confirm_order_submitted(intent, "PM-SUN-01")

        res = engine.record_fill("PM-SUN-01", cumulative_filled_qty=5, cumulative_avg_price=1100.0)
        assert res.success is True
        assert res.status == "RECORDED"

        fills = engine.get_order_fills("PM-SUN-01")
        assert len(fills) == 1
        assert fills[0]["fill_id"] == "FILL-PM-SUN-01-5"

    def test_account_identity_recorded_correctly(self, isolated_tracker):
        """Verifies account_id defaults to PRIMARY and is preserved in fill evidence."""
        intent = isolated_tracker.reserve_order_intent(
            "DRREDDY", "BUY", 5, 5000.0, account_id="PRIMARY", order_intent_id="INT-ACC-01"
        )
        isolated_tracker.confirm_order_submitted(intent, "PM-DRR-01")

        res = isolated_tracker.record_fill("PM-DRR-01", cumulative_filled_qty=5, cumulative_avg_price=5000.0)
        assert res.success is True

        fills = isolated_tracker.get_order_fills("PM-DRR-01")
        assert len(fills) == 1
        assert fills[0]["account_id"] == "PRIMARY"

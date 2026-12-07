"""
Unit & Integration Tests: Durable Actual Position Accounting Engine
===================================================================
Step 1D-R3B3.3-P3T Permanent Regression Suite for:
  - Phase A: First BUY position creation & metadata provenance
  - Phase B: Additional BUY accumulation & weighted-average precision
  - Phase C: Partial SELL quantity reduction & gross realized P&L
  - Phase D: Full SELL position closure & ledger preservation
  - Phase E: Invalid & discrepant operations rejection (oversell, product mismatch, non-positive price)
  - Phase F: Idempotency & intra/cross-process concurrency
  - Phase G: Transaction crash-safety & atomic rollback guarantees
  - Phase H: Null-safe sector exposure calculations
  - Phase I: Process restart persistence & SQLite recovery
  - Phase J: Realized P&L date attribution isolation (EXECUTION_DATE_UNVERIFIED)
  - Phase K: Legacy compatibility & LiveRiskEngine delegates
"""

import os
import sys
import math
import sqlite3
import tempfile
import threading
import multiprocessing
import uuid
from decimal import Decimal
from typing import Dict, Any, List, Optional

import pytest

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    PositionApplicationResult,
    FillRecordResult,
)


@pytest.fixture
def tmp_db_path(tmp_path):
    """Provides an isolated temporary database path for each test."""
    db_file = tmp_path / "test_position_accounting.db"
    return str(db_file)


@pytest.fixture
def tracker(tmp_db_path):
    """Provides an isolated DailyRiskTracker instance with an initialized SQLite DB."""
    DailyRiskTracker._instance = None
    return DailyRiskTracker(db_path=tmp_db_path)


@pytest.fixture
def engine(tracker):
    """Provides a LiveRiskEngine instance backed by the isolated tracker."""
    eng = LiveRiskEngine()
    eng.tracker = tracker
    return eng


def helper_create_order_and_fill(
    tracker: DailyRiskTracker,
    symbol: str,
    action: str,
    qty: int,
    price: float,
    stop_loss: Optional[float] = None,
    sector: Optional[str] = None,
    product: str = "I",
    order_no: Optional[str] = None,
    observed_at: str = "2026-11-21T10:00:00",
) -> str:
    """Helper to reserve an intent, confirm submission, record a fill, and return fill_id."""
    order_no = order_no or f"ORD-{uuid.uuid4().hex[:8].upper()}"
    intent_id = tracker.reserve_order_intent(
        symbol=symbol,
        action=action,
        quantity=qty,
        price=price,
        stop_loss=stop_loss,
        sector=sector,
        product=product,
    )
    tracker.confirm_order_submitted(intent_id, order_no)
    fill_res = tracker.record_fill(
        order_identifier=intent_id,
        cumulative_filled_qty=qty,
        cumulative_avg_price=price,
        observed_at=observed_at,
    )
    assert fill_res.success, f"Failed to record fill: {fill_res.discrepancy_reason}"
    return fill_res.fill_id


def _proc_worker(db_path: str, fill_id: str, queue):
    """Top-level worker function for multiprocessing to avoid pickling error."""
    DailyRiskTracker._instance = None
    t = DailyRiskTracker(db_path=db_path)
    res = t.apply_fill_to_position(fill_id)
    queue.put((res.success, res.status))


# =============================================================================
# A. First BUY and Metadata Tests
# =============================================================================

class TestFirstBuyAndMetadata:
    """Verifies first BUY position creation, precision, persistence, and metadata inheritance."""

    def test_first_buy_creates_exactly_one_open_position(self, tracker):
        fill_id = helper_create_order_and_fill(
            tracker, symbol="TCS", action="BUY", qty=10, price=3500.0,
            stop_loss=3400.0, sector="IT", product="I"
        )
        res = tracker.apply_fill_to_position(fill_id)

        assert res.success is True
        assert res.status == "APPLIED"
        assert res.applied_qty == 10
        assert res.effective_fill_price == 3500.0
        assert res.post_qty == 10
        assert res.post_entry_price == 3500.0
        assert res.position_closed is False
        assert res.metadata_status == "INHERITED"

        assert len(tracker.open_positions) == 1
        assert "TCS" in tracker.open_positions

    def test_first_buy_exact_quantity_and_entry_price(self, tracker):
        fill_id = helper_create_order_and_fill(
            tracker, symbol="INFY", action="BUY", qty=45, price=1825.50,
            stop_loss=1780.0, sector="IT"
        )
        res = tracker.apply_fill_to_position(fill_id)

        assert res.post_qty == 45
        assert res.post_entry_price == 1825.50
        assert tracker.open_positions["INFY"]["qty"] == 45
        assert tracker.open_positions["INFY"]["entry_price"] == 1825.50

    def test_first_buy_persisted_to_sqlite_and_matches_in_memory(self, tracker, tmp_db_path):
        fill_id = helper_create_order_and_fill(
            tracker, symbol="HDFCBANK", action="BUY", qty=25, price=1650.75,
            stop_loss=1600.0, sector="BANKING", product="I"
        )
        tracker.apply_fill_to_position(fill_id)

        # Check in SQLite
        conn = sqlite3.connect(tmp_db_path)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM open_positions WHERE symbol = 'HDFCBANK'")
        row = c.fetchone()
        conn.close()

        assert row is not None
        assert row["symbol"] == "HDFCBANK"
        assert int(row["qty"]) == 25
        assert float(row["entry_price"]) == 1650.75
        assert float(row["stop_loss"]) == 1600.0
        assert row["sector"] == "BANKING"
        assert row["product"] == "I"

        # Check in memory
        mem = tracker.open_positions["HDFCBANK"]
        assert mem["qty"] == 25
        assert mem["entry_price"] == 1650.75
        assert mem["stop_loss"] == 1600.0
        assert mem["sector"] == "BANKING"
        assert mem["product"] == "I"

    def test_first_buy_missing_stop_loss_uses_zero_sentinel(self, tracker, tmp_db_path):
        # Stage legacy pending order with stop_loss = NULL
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO pending_orders (
                order_intent_id, order_no, account_id, symbol, exchange, product,
                action, order_type, requested_qty, filled_qty, remaining_qty,
                requested_price, avg_fill_price, trigger_price, status,
                reconciliation_state, error_message, created_at, updated_at,
                stop_loss, sector
            ) VALUES ('INT-NO-SL', 'ORD-NO-SL', 'PRIMARY', 'SBIN', 'NSE', 'I',
                      'BUY', 'MARKET', 10, 10, 0, 800.0, 800.0, 0.0, 'FILLED',
                      'SYNCHRONIZED', NULL, '2026-11-21T10:00:00', '2026-11-21T10:00:00',
                      NULL, 'BANKING')
        """)
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-NO-SL', 'INT-NO-SL', 'ORD-NO-SL', 'PRIMARY', 'SBIN', 'BUY',
                      'NSE', 'I', 0, 10, 10, 0.0, 800.0, 0.0, 8000.0, 8000.0, 800.0,
                      '2026-11-21T10:00:00', '2026-11-21T10:00:00')
        """)
        conn.commit()
        conn.close()

        res = tracker.apply_fill_to_position("FILL-NO-SL")
        assert res.success is True
        assert tracker.open_positions["SBIN"]["stop_loss"] == 0.0
        assert tracker.open_positions["SBIN"]["sector"] == "BANKING"

    def test_first_buy_missing_sector_uses_general_fallback(self, tracker, tmp_db_path):
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO pending_orders (
                order_intent_id, order_no, account_id, symbol, exchange, product,
                action, order_type, requested_qty, filled_qty, remaining_qty,
                requested_price, avg_fill_price, trigger_price, status,
                reconciliation_state, error_message, created_at, updated_at,
                stop_loss, sector
            ) VALUES ('INT-NO-SEC', 'ORD-NO-SEC', 'PRIMARY', 'WIPRO', 'NSE', 'I',
                      'BUY', 'MARKET', 20, 20, 0, 500.0, 500.0, 0.0, 'FILLED',
                      'SYNCHRONIZED', NULL, '2026-11-21T10:00:00', '2026-11-21T10:00:00',
                      480.0, NULL)
        """)
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-NO-SEC', 'INT-NO-SEC', 'ORD-NO-SEC', 'PRIMARY', 'WIPRO', 'BUY',
                      'NSE', 'I', 0, 20, 20, 0.0, 500.0, 0.0, 10000.0, 10000.0, 500.0,
                      '2026-11-21T10:00:00', '2026-11-21T10:00:00')
        """)
        conn.commit()
        conn.close()

        res = tracker.apply_fill_to_position("FILL-NO-SEC")
        assert res.success is True
        assert tracker.open_positions["WIPRO"]["sector"] == "GENERAL"

    def test_first_buy_missing_pending_order_metadata_unavailable_in_ledger(self, tracker, tmp_db_path):
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-ORPHAN-BUY', 'INT-ORPHAN', 'ORD-ORPHAN', 'PRIMARY', 'ITC', 'BUY',
                      'NSE', 'I', 0, 15, 15, 0.0, 450.0, 0.0, 6750.0, 6750.0, 450.0,
                      '2026-11-21T10:00:00', '2026-11-21T10:00:00')
        """)
        conn.commit()
        conn.close()

        res = tracker.apply_fill_to_position("FILL-ORPHAN-BUY")
        assert res.success is True
        assert res.metadata_status == "METADATA_UNAVAILABLE"
        assert tracker.open_positions["ITC"]["stop_loss"] == 0.0
        assert tracker.open_positions["ITC"]["sector"] == "GENERAL"


# =============================================================================
# B. Additional BUY Accumulation Tests
# =============================================================================

class TestAdditionalBuyAccumulation:
    """Verifies accumulation of position quantity, weighted-average entry, and metadata preservation."""

    def test_additional_buy_increases_quantity(self, tracker):
        f1 = helper_create_order_and_fill(tracker, "TCS", "BUY", 10, 3500.0, 3400.0, "IT")
        tracker.apply_fill_to_position(f1)
        assert tracker.open_positions["TCS"]["qty"] == 10

        # Partial fill 2 on same order or second fill
        conn = tracker._get_connection()
        c = conn.cursor()
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-TCS-ACCUM', 'INT-TCS', 'ORD-TCS', 'PRIMARY', 'TCS', 'BUY',
                      'NSE', 'I', 10, 25, 15, 3500.0, 3560.0, 35000.0, 89000.0, 54000.0, 3600.0,
                      '2026-11-21T10:15:00', '2026-11-21T10:15:00')
        """)
        conn.commit()
        conn.close()

        res2 = tracker.apply_fill_to_position("FILL-TCS-ACCUM")
        assert res2.success is True
        assert res2.post_qty == 25
        assert tracker.open_positions["TCS"]["qty"] == 25

    def test_additional_buy_weighted_average_entry_price(self, tracker):
        # Tranche 1: 10 @ 100.0 = 1000.0
        f1 = helper_create_order_and_fill(tracker, "ACCUM_SYM", "BUY", 10, 100.0, 90.0, "IND")
        tracker.apply_fill_to_position(f1)

        # Tranche 2: 10 @ 110.0 = 1100.0 -> total 20 @ 105.0
        conn = tracker._get_connection()
        c = conn.cursor()
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-ACCUM-2', 'INT-ACCUM', 'ORD-ACCUM', 'PRIMARY', 'ACCUM_SYM', 'BUY',
                      'NSE', 'I', 10, 20, 10, 100.0, 105.0, 1000.0, 2100.0, 1100.0, 110.0,
                      '2026-11-21T10:10:00', '2026-11-21T10:10:00')
        """)
        conn.commit()
        conn.close()

        res2 = tracker.apply_fill_to_position("FILL-ACCUM-2")
        assert res2.post_qty == 20
        assert res2.post_entry_price == 105.0
        assert tracker.open_positions["ACCUM_SYM"]["entry_price"] == 105.0

    def test_additional_buy_preserves_existing_stop_loss_when_incoming_is_lower(self, tracker, tmp_db_path):
        # Initial position: SL = 950.0
        f1 = helper_create_order_and_fill(tracker, "INFY", "BUY", 10, 1000.0, 950.0, "IT")
        tracker.apply_fill_to_position(f1)

        # Stage fill with lower incoming SL = 900.0
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO pending_orders (
                order_intent_id, order_no, account_id, symbol, exchange, product,
                action, order_type, requested_qty, filled_qty, remaining_qty,
                requested_price, avg_fill_price, trigger_price, status,
                reconciliation_state, error_message, created_at, updated_at,
                stop_loss, sector
            ) VALUES ('INT-INFY-LOW', 'ORD-INFY-LOW', 'PRIMARY', 'INFY', 'NSE', 'I',
                      'BUY', 'LIMIT', 10, 10, 0, 1020.0, 1020.0, 0.0, 'FILLED',
                      'SYNCHRONIZED', NULL, '2026-11-21T10:10:00', '2026-11-21T10:10:00',
                      900.0, 'IT')
        """)
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-INFY-LOW', 'INT-INFY-LOW', 'ORD-INFY-LOW', 'PRIMARY', 'INFY', 'BUY',
                      'NSE', 'I', 10, 20, 10, 1000.0, 1010.0, 10000.0, 20200.0, 10200.0, 1020.0,
                      '2026-11-21T10:10:00', '2026-11-21T10:10:00')
        """)
        conn.commit()
        conn.close()

        res = tracker.apply_fill_to_position("FILL-INFY-LOW")
        assert res.success is True
        # Existing Stop Loss 950.0 MUST NOT be loosened to 900.0
        assert tracker.open_positions["INFY"]["stop_loss"] == 950.0

    def test_additional_buy_preserves_existing_stop_loss_when_incoming_is_higher(self, tracker, tmp_db_path):
        f1 = helper_create_order_and_fill(tracker, "INFY2", "BUY", 10, 1000.0, 950.0, "IT")
        tracker.apply_fill_to_position(f1)

        # Stage fill with higher incoming SL = 980.0
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO pending_orders (
                order_intent_id, order_no, account_id, symbol, exchange, product,
                action, order_type, requested_qty, filled_qty, remaining_qty,
                requested_price, avg_fill_price, trigger_price, status,
                reconciliation_state, error_message, created_at, updated_at,
                stop_loss, sector
            ) VALUES ('INT-INFY-HIGH', 'ORD-INFY-HIGH', 'PRIMARY', 'INFY2', 'NSE', 'I',
                      'BUY', 'LIMIT', 10, 10, 0, 1050.0, 1050.0, 0.0, 'FILLED',
                      'SYNCHRONIZED', NULL, '2026-11-21T10:10:00', '2026-11-21T10:10:00',
                      980.0, 'IT')
        """)
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-INFY-HIGH', 'INT-INFY-HIGH', 'ORD-INFY-HIGH', 'PRIMARY', 'INFY2', 'BUY',
                      'NSE', 'I', 10, 20, 10, 1000.0, 1025.0, 10000.0, 20500.0, 10500.0, 1050.0,
                      '2026-11-21T10:10:00', '2026-11-21T10:10:00')
        """)
        conn.commit()
        conn.close()

        res = tracker.apply_fill_to_position("FILL-INFY-HIGH")
        assert res.success is True
        # Existing Stop Loss 950.0 MUST NOT be altered
        assert tracker.open_positions["INFY2"]["stop_loss"] == 950.0

    def test_additional_buy_preserves_existing_sector_on_conflicting_incoming(self, tracker, tmp_db_path):
        f1 = helper_create_order_and_fill(tracker, "INFY3", "BUY", 10, 1000.0, 950.0, "IT")
        tracker.apply_fill_to_position(f1)

        # Stage fill with conflicting sector = "AUTO"
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO pending_orders (
                order_intent_id, order_no, account_id, symbol, exchange, product,
                action, order_type, requested_qty, filled_qty, remaining_qty,
                requested_price, avg_fill_price, trigger_price, status,
                reconciliation_state, error_message, created_at, updated_at,
                stop_loss, sector
            ) VALUES ('INT-INFY-AUTO', 'ORD-INFY-AUTO', 'PRIMARY', 'INFY3', 'NSE', 'I',
                      'BUY', 'LIMIT', 10, 10, 0, 1000.0, 1000.0, 0.0, 'FILLED',
                      'SYNCHRONIZED', NULL, '2026-11-21T10:10:00', '2026-11-21T10:10:00',
                      950.0, 'AUTO')
        """)
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-INFY-AUTO', 'INT-INFY-AUTO', 'ORD-INFY-AUTO', 'PRIMARY', 'INFY3', 'BUY',
                      'NSE', 'I', 10, 20, 10, 1000.0, 1000.0, 10000.0, 20000.0, 10000.0, 1000.0,
                      '2026-11-21T10:10:00', '2026-11-21T10:10:00')
        """)
        conn.commit()
        conn.close()

        res = tracker.apply_fill_to_position("FILL-INFY-AUTO")
        assert res.success is True
        assert tracker.open_positions["INFY3"]["sector"] == "IT"

    def test_additional_buy_preserves_product_and_trade_date(self, tracker, tmp_db_path):
        f1 = helper_create_order_and_fill(tracker, "INFY4", "BUY", 10, 1000.0, 950.0, "IT", product="I")
        tracker.apply_fill_to_position(f1)
        original_trade_date = tracker.open_positions["INFY4"]["trade_date"]

        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-INFY-LATER', 'INT-INFY', 'ORD-INFY', 'PRIMARY', 'INFY4', 'BUY',
                      'NSE', 'I', 10, 20, 10, 1000.0, 1000.0, 10000.0, 20000.0, 10000.0, 1000.0,
                      '2026-11-25T10:00:00', '2026-11-25T10:00:00')
        """)
        conn.commit()
        conn.close()

        tracker.apply_fill_to_position("FILL-INFY-LATER")
        assert tracker.open_positions["INFY4"]["product"] == "I"
        assert tracker.open_positions["INFY4"]["trade_date"] == original_trade_date


# =============================================================================
# C. Partial SELL Tests
# =============================================================================

class TestPartialSell:
    """Verifies partial position exit, quantity reduction, entry price preservation, and gross P&L."""

    def test_partial_sell_reduces_exact_quantity(self, tracker):
        f_buy = helper_create_order_and_fill(tracker, "RELIANCE", "BUY", 20, 2500.0, 2400.0, "ENERGY")
        tracker.apply_fill_to_position(f_buy)
        assert tracker.open_positions["RELIANCE"]["qty"] == 20

        f_sell = helper_create_order_and_fill(tracker, "RELIANCE", "SELL", 8, 2600.0)
        res_sell = tracker.apply_fill_to_position(f_sell)

        assert res_sell.success is True
        assert res_sell.applied_qty == 8
        assert res_sell.post_qty == 12
        assert res_sell.position_closed is False
        assert tracker.open_positions["RELIANCE"]["qty"] == 12

    def test_partial_sell_preserves_entry_price_and_metadata(self, tracker):
        f_buy = helper_create_order_and_fill(tracker, "RELIANCE2", "BUY", 20, 2500.0, 2400.0, "ENERGY")
        tracker.apply_fill_to_position(f_buy)

        f_sell = helper_create_order_and_fill(tracker, "RELIANCE2", "SELL", 5, 2650.0)
        res_sell = tracker.apply_fill_to_position(f_sell)

        assert res_sell.post_entry_price == 2500.0
        assert tracker.open_positions["RELIANCE2"]["entry_price"] == 2500.0
        assert tracker.open_positions["RELIANCE2"]["stop_loss"] == 2400.0
        assert tracker.open_positions["RELIANCE2"]["sector"] == "ENERGY"
        assert tracker.open_positions["RELIANCE2"]["product"] == "I"

    def test_partial_sell_calculates_exact_gross_realized_pnl(self, tracker):
        # Buy 10 @ 200.0
        f_buy = helper_create_order_and_fill(tracker, "TATAMOTORS", "BUY", 10, 200.0, 190.0, "AUTO")
        tracker.apply_fill_to_position(f_buy)

        # Sell 4 @ 225.0 -> Gross P&L = 4 * (225 - 200) = 100.0
        f_sell = helper_create_order_and_fill(tracker, "TATAMOTORS", "SELL", 4, 225.0)
        res_sell = tracker.apply_fill_to_position(f_sell)

        assert res_sell.realized_pnl == 100.0

    def test_partial_sell_loss_gross_realized_pnl(self, tracker):
        # Buy 10 @ 200.0
        f_buy = helper_create_order_and_fill(tracker, "TATAMOTORS2", "BUY", 10, 200.0, 190.0, "AUTO")
        tracker.apply_fill_to_position(f_buy)

        # Sell 4 @ 185.0 -> Gross P&L = 4 * (185 - 200) = -60.0
        f_sell = helper_create_order_and_fill(tracker, "TATAMOTORS2", "SELL", 4, 185.0)
        res_sell = tracker.apply_fill_to_position(f_sell)

        assert res_sell.realized_pnl == -60.0

    def test_multiple_partial_sells_sequential_reductions(self, tracker):
        f_buy = helper_create_order_and_fill(tracker, "MULTI_SELL", "BUY", 30, 100.0, 90.0, "TEST")
        tracker.apply_fill_to_position(f_buy)

        # Sell tranche 1: 10 @ 110.0 -> P&L = 100.0, rem = 20
        f_s1 = helper_create_order_and_fill(tracker, "MULTI_SELL", "SELL", 10, 110.0)
        r1 = tracker.apply_fill_to_position(f_s1)
        assert r1.post_qty == 20
        assert r1.realized_pnl == 100.0

        # Sell tranche 2: 10 @ 120.0 -> P&L = 200.0, rem = 10
        f_s2 = helper_create_order_and_fill(tracker, "MULTI_SELL", "SELL", 10, 120.0)
        r2 = tracker.apply_fill_to_position(f_s2)
        assert r2.post_qty == 10
        assert r2.realized_pnl == 200.0
        assert tracker.open_positions["MULTI_SELL"]["qty"] == 10


# =============================================================================
# D. Full SELL Closure Tests
# =============================================================================

class TestFullSellClosure:
    """Verifies complete position closure, row deletion, and audit persistence."""

    def test_full_sell_closes_position_completely(self, tracker):
        f_buy = helper_create_order_and_fill(tracker, "BAJFINANCE", "BUY", 15, 6500.0, 6300.0, "FINANCE")
        tracker.apply_fill_to_position(f_buy)

        f_sell = helper_create_order_and_fill(tracker, "BAJFINANCE", "SELL", 15, 6700.0)
        res = tracker.apply_fill_to_position(f_sell)

        assert res.success is True
        assert res.applied_qty == 15
        assert res.post_qty == 0
        assert res.post_entry_price == 0.0
        assert res.position_closed is True
        # Realized P&L: 15 * (6700 - 6500) = 3000.0
        assert res.realized_pnl == 3000.0

    def test_full_sell_removes_from_sqlite_and_cache(self, tracker, tmp_db_path):
        f_buy = helper_create_order_and_fill(tracker, "BAJFINANCE2", "BUY", 10, 6500.0, 6300.0, "FINANCE")
        tracker.apply_fill_to_position(f_buy)

        f_sell = helper_create_order_and_fill(tracker, "BAJFINANCE2", "SELL", 10, 6600.0)
        tracker.apply_fill_to_position(f_sell)

        # Removed from in-memory cache
        assert "BAJFINANCE2" not in tracker.open_positions

        # Removed from SQLite open_positions
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("SELECT * FROM open_positions WHERE symbol = 'BAJFINANCE2'")
        assert c.fetchone() is None
        conn.close()

    def test_position_fill_applications_retains_permanent_ledger_after_closure(self, tracker, tmp_db_path):
        f_buy = helper_create_order_and_fill(tracker, "LEDGER_TEST", "BUY", 10, 100.0, 90.0, "IND")
        tracker.apply_fill_to_position(f_buy)

        f_sell = helper_create_order_and_fill(tracker, "LEDGER_TEST", "SELL", 10, 110.0)
        tracker.apply_fill_to_position(f_sell)

        # Ledger must contain both BUY and SELL application records
        apps = tracker.get_position_fill_applications(symbol="LEDGER_TEST")
        assert len(apps) == 2
        assert apps[0]["action"] == "BUY"
        assert apps[0]["applied_qty"] == 10
        assert apps[1]["action"] == "SELL"
        assert apps[1]["applied_qty"] == 10
        assert apps[1]["realized_pnl"] == 100.0

    def test_duplicate_application_after_full_closure_does_not_recreate_position(self, tracker):
        f_buy = helper_create_order_and_fill(tracker, "DUP_CLOSE", "BUY", 10, 100.0, 90.0, "IND")
        tracker.apply_fill_to_position(f_buy)

        f_sell = helper_create_order_and_fill(tracker, "DUP_CLOSE", "SELL", 10, 110.0)
        r_close = tracker.apply_fill_to_position(f_sell)
        assert r_close.position_closed is True

        # Re-apply the same closing fill
        r_dup = tracker.apply_fill_to_position(f_sell)
        assert r_dup.success is True
        assert r_dup.status == "ALREADY_APPLIED"
        assert r_dup.post_qty == 0
        assert r_dup.position_closed is True
        assert "DUP_CLOSE" not in tracker.open_positions


# =============================================================================
# E. Invalid and Discrepant SELL Scenarios
# =============================================================================

class TestInvalidAndDiscrepantScenarios:
    """Verifies that invalid or inconsistent operations are rejected without mutating state."""

    def test_sell_without_open_position_discrepancy(self, tracker, tmp_db_path):
        # Stage a SELL fill for a symbol never bought
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-ORPHAN-SELL', 'INT-ORPHAN', 'ORD-ORPHAN', 'PRIMARY', 'TITAN', 'SELL',
                      'NSE', 'I', 0, 10, 10, 0.0, 3200.0, 0.0, 32000.0, 32000.0, 3200.0,
                      '2026-11-21T10:00:00', '2026-11-21T10:00:00')
        """)
        conn.commit()
        conn.close()

        res = tracker.apply_fill_to_position("FILL-ORPHAN-SELL")
        assert res.success is False
        assert res.status == "DISCREPANCY"
        assert "no open position exists" in res.discrepancy_reason.lower()
        assert "TITAN" not in tracker.open_positions

    def test_overselling_discrepancy_rejected(self, tracker, tmp_db_path):
        # Held 10 shares
        f_buy = helper_create_order_and_fill(tracker, "MARUTI", "BUY", 10, 10000.0, 9800.0, "AUTO")
        tracker.apply_fill_to_position(f_buy)

        # Stage a SELL fill attempting to sell 25 shares
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-OVERSELL', 'INT-OVER', 'ORD-OVER', 'PRIMARY', 'MARUTI', 'SELL',
                      'NSE', 'I', 0, 25, 25, 0.0, 10200.0, 0.0, 255000.0, 255000.0, 10200.0,
                      '2026-11-21T10:00:00', '2026-11-21T10:00:00')
        """)
        conn.commit()
        conn.close()

        res = tracker.apply_fill_to_position("FILL-OVERSELL")
        assert res.success is False
        assert res.status == "DISCREPANCY"
        assert "exceeds open position qty" in res.discrepancy_reason.lower()
        # Original 10 shares must remain intact
        assert tracker.open_positions["MARUTI"]["qty"] == 10

    def test_product_mismatch_discrepancy(self, tracker, tmp_db_path):
        f_buy = helper_create_order_and_fill(tracker, "PROD_MISMATCH", "BUY", 10, 100.0, 90.0, "IND", product="I")
        tracker.apply_fill_to_position(f_buy)

        # Stage second BUY with product="CNC" (Delivery)
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO pending_orders (
                order_intent_id, order_no, account_id, symbol, exchange, product,
                action, order_type, requested_qty, filled_qty, remaining_qty,
                requested_price, avg_fill_price, trigger_price, status,
                reconciliation_state, error_message, created_at, updated_at
            ) VALUES ('INT-CNC', 'ORD-CNC', 'PRIMARY', 'PROD_MISMATCH', 'NSE', 'CNC',
                      'BUY', 'LIMIT', 10, 10, 0, 100.0, 100.0, 0.0, 'FILLED',
                      'SYNCHRONIZED', NULL, '2026-11-21T10:10:00', '2026-11-21T10:10:00')
        """)
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-CNC', 'INT-CNC', 'ORD-CNC', 'PRIMARY', 'PROD_MISMATCH', 'BUY',
                      'NSE', 'CNC', 10, 20, 10, 100.0, 100.0, 1000.0, 2000.0, 1000.0, 100.0,
                      '2026-11-21T10:10:00', '2026-11-21T10:10:00')
        """)
        conn.commit()
        conn.close()

        res = tracker.apply_fill_to_position("FILL-CNC")
        assert res.success is False
        assert res.status == "DISCREPANCY"
        assert "product type mismatch" in res.discrepancy_reason.lower()
        assert tracker.open_positions["PROD_MISMATCH"]["qty"] == 10

    def test_invalid_fill_price_rejected(self, tracker, tmp_db_path):
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at
            ) VALUES ('FILL-ZERO-PRICE', 'INT-Z', 'ORD-Z', 'PRIMARY', 'ZERO_SYM', 'BUY',
                      'NSE', 'I', 0, 10, 10, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
                      '2026-11-21T10:00:00', '2026-11-21T10:00:00')
        """)
        conn.commit()
        conn.close()

        res = tracker.apply_fill_to_position("FILL-ZERO-PRICE")
        assert res.success is False
        assert res.status == "REJECTED"


# =============================================================================
# F. Idempotency and Concurrency Tests
# =============================================================================

class TestIdempotencyAndConcurrency:
    """Verifies thread-safety, cross-process idempotency, and deterministic cache synchronization."""

    def test_concurrent_same_fill_application_threads(self, tracker):
        f_id = helper_create_order_and_fill(tracker, "CONC_SAME", "BUY", 10, 500.0, 480.0, "TECH")
        barrier = threading.Barrier(8)
        results = []

        def worker():
            barrier.wait()
            r = tracker.apply_fill_to_position(f_id)
            results.append(r)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        applied = [r for r in results if r.status == "APPLIED"]
        already_applied = [r for r in results if r.status == "ALREADY_APPLIED"]

        assert len(applied) == 1
        assert len(already_applied) == 7
        assert tracker.open_positions["CONC_SAME"]["qty"] == 10

        # Ledger has exactly 1 application
        apps = tracker.get_position_fill_applications(identifier=f_id)
        assert len(apps) == 1

    def test_concurrent_different_fills_same_symbol_threads(self, tracker, tmp_db_path):
        # Stage 5 sequential fills for CONC_DIFF
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO pending_orders (
                order_intent_id, order_no, account_id, symbol, exchange, product,
                action, order_type, requested_qty, filled_qty, remaining_qty,
                requested_price, avg_fill_price, trigger_price, status,
                reconciliation_state, error_message, created_at, updated_at,
                stop_loss, sector
            ) VALUES ('INT-DIFF', 'ORD-DIFF', 'PRIMARY', 'CONC_DIFF', 'NSE', 'I',
                      'BUY', 'LIMIT', 50, 50, 0, 100.0, 100.0, 0.0, 'FILLED',
                      'SYNCHRONIZED', NULL, '2026-11-21T10:00:00', '2026-11-21T10:00:00',
                      90.0, 'TECH')
        """)
        # 5 fills of 10 shares each at prices: 100, 110, 120, 130, 140
        # Expected total: 50 shares
        # Expected total value: 1000 + 1100 + 1200 + 1300 + 1400 = 6000
        # Expected weighted avg: 6000 / 50 = 120.0
        for i, pr in enumerate([100.0, 110.0, 120.0, 130.0, 140.0], start=1):
            c.execute(f"""
                INSERT INTO order_fills (
                    fill_id, order_intent_id, order_no, account_id, symbol, action,
                    exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                    delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                    previous_cumulative_value, cumulative_value, delta_value,
                    effective_fill_price, observed_at, created_at
                ) VALUES ('FILL-DIFF-{i}', 'INT-DIFF', 'ORD-DIFF', 'PRIMARY', 'CONC_DIFF', 'BUY',
                          'NSE', 'I', {(i-1)*10}, {i*10}, 10, {pr}, {pr}, {(i-1)*10*pr}, {i*10*pr}, {10*pr}, {pr},
                          '2026-11-21T10:00:0{i}', '2026-11-21T10:00:0{i}')
            """)
        conn.commit()
        conn.close()

        barrier = threading.Barrier(5)
        results = []

        def worker(fill_id):
            barrier.wait()
            r = tracker.apply_fill_to_position(fill_id)
            results.append(r)

        threads = [threading.Thread(target=worker, args=(f"FILL-DIFF-{i}",)) for i in range(1, 6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(results) == 5
        assert all(r.success for r in results)

        # In SQLite
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("SELECT qty, entry_price FROM open_positions WHERE symbol = 'CONC_DIFF'")
        db_qty, db_entry = c.fetchone()
        conn.close()

        assert db_qty == 50
        assert db_entry == 120.0

        # In-memory MUST match SQLite exactly (no race condition regression)
        assert tracker.open_positions["CONC_DIFF"]["qty"] == 50
        assert tracker.open_positions["CONC_DIFF"]["entry_price"] == 120.0

    def test_concurrent_same_fill_cross_process(self, tmp_db_path):
        tracker = DailyRiskTracker(db_path=tmp_db_path)
        f_id = helper_create_order_and_fill(tracker, "PROC_SYM", "BUY", 10, 200.0, 190.0, "IND")

        ctx = multiprocessing.get_context("spawn")
        queue = ctx.Queue()
        p1 = ctx.Process(target=_proc_worker, args=(tmp_db_path, f_id, queue))
        p2 = ctx.Process(target=_proc_worker, args=(tmp_db_path, f_id, queue))

        p1.start()
        p2.start()
        p1.join()
        p2.join()

        r1 = queue.get()
        r2 = queue.get()

        statuses = {r1[1], r2[1]}
        assert statuses == {"APPLIED", "ALREADY_APPLIED"}

        # Database has exactly one position and one ledger record
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("SELECT qty FROM open_positions WHERE symbol = 'PROC_SYM'")
        assert c.fetchone()[0] == 10
        c.execute("SELECT count(*) FROM position_fill_applications WHERE fill_id = ?", (f_id,))
        assert c.fetchone()[0] == 1
        conn.close()


# =============================================================================
# G. Transaction Rollback Tests
# =============================================================================

class TestTransactionRollback:
    """Verifies atomic rollback guarantees under constraint violations and fault injection."""

    def test_rollback_on_application_ledger_trigger_failure(self, tracker, tmp_db_path):
        f_buy = helper_create_order_and_fill(tracker, "TRIGGER_FAIL", "BUY", 10, 100.0, 90.0, "IND")

        # Install a temporary SQLite trigger on position_fill_applications that aborts inserts
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("""
            CREATE TRIGGER fail_app_insert
            BEFORE INSERT ON position_fill_applications
            BEGIN
                SELECT RAISE(ABORT, 'Simulated fault in application ledger');
            END;
        """)
        conn.commit()
        conn.close()

        # Attempt to apply fill
        res = tracker.apply_fill_to_position(f_buy)
        assert res.success is False
        assert res.status == "DISCREPANCY"
        assert "Simulated fault" in res.discrepancy_reason

        # In-memory cache must NOT have the position
        assert "TRIGGER_FAIL" not in tracker.open_positions

        # Database open_positions must NOT have the position (rolled back!)
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("SELECT * FROM open_positions WHERE symbol = 'TRIGGER_FAIL'")
        assert c.fetchone() is None

        # Drop the fault trigger and retry
        c.execute("DROP TRIGGER fail_app_insert")
        conn.commit()
        conn.close()

        # Retry must succeed cleanly
        retry_res = tracker.apply_fill_to_position(f_buy)
        assert retry_res.success is True
        assert retry_res.status == "APPLIED"
        assert tracker.open_positions["TRIGGER_FAIL"]["qty"] == 10


# =============================================================================
# H. Null-Safe Sector Exposure Tests
# =============================================================================

class TestNullSafeSectorExposure:
    """Verifies that sector_exposure calculation never crashes on missing or None sectors."""

    def test_sector_exposure_with_sector_none(self, tracker):
        tracker.open_positions["SEC_NONE"] = {
            "qty": 10, "entry_price": 100.0, "sector": None
        }
        # Must not raise AttributeError
        assert tracker.sector_exposure("IT") == 0.0

    def test_sector_exposure_with_missing_sector_key(self, tracker):
        tracker.open_positions["SEC_MISSING"] = {
            "qty": 10, "entry_price": 100.0
        }
        assert tracker.sector_exposure("IT") == 0.0

    def test_sector_exposure_known_sector_correct_and_case_insensitive(self, tracker):
        tracker.open_positions["VALID1"] = {
            "qty": 10, "entry_price": 150.0, "sector": "Auto"
        }
        tracker.open_positions["VALID2"] = {
            "qty": 5, "entry_price": 200.0, "sector": "AUTO"
        }
        # 10*150 + 5*200 = 1500 + 1000 = 2500.0
        assert tracker.sector_exposure("AUTO") == 2500.0
        assert tracker.sector_exposure("auto") == 2500.0

    def test_sector_exposure_query_none_or_empty_returns_zero(self, tracker):
        tracker.open_positions["VALID"] = {
            "qty": 10, "entry_price": 150.0, "sector": "IT"
        }
        assert tracker.sector_exposure(None) == 0.0
        assert tracker.sector_exposure("") == 0.0


# =============================================================================
# I. Restart and Persistence Tests
# =============================================================================

class TestRestartAndPersistence:
    """Verifies SQLite durability, multi-day open position loading, and post-restart idempotency."""

    def test_restart_restores_open_positions_and_metadata(self, tracker, tmp_db_path):
        f1 = helper_create_order_and_fill(tracker, "RESTART_SYM", "BUY", 20, 500.0, 480.0, "PHARMA")
        tracker.apply_fill_to_position(f1)

        # Fresh instance simulating process restart
        tracker_new = DailyRiskTracker(db_path=tmp_db_path)

        assert "RESTART_SYM" in tracker_new.open_positions
        pos = tracker_new.open_positions["RESTART_SYM"]
        assert pos["qty"] == 20
        assert pos["entry_price"] == 500.0
        assert pos["stop_loss"] == 480.0
        assert pos["sector"] == "PHARMA"
        assert pos["product"] == "I"

    def test_already_applied_remains_idempotent_after_restart(self, tracker, tmp_db_path):
        f1 = helper_create_order_and_fill(tracker, "RESTART_IDEM", "BUY", 10, 100.0, 90.0, "IND")
        tracker.apply_fill_to_position(f1)

        tracker_new = DailyRiskTracker(db_path=tmp_db_path)
        res = tracker_new.apply_fill_to_position(f1)

        assert res.success is True
        assert res.status == "ALREADY_APPLIED"
        assert res.post_qty == 10
        assert tracker_new.open_positions["RESTART_IDEM"]["qty"] == 10

    def test_closed_positions_not_restored_as_open_on_restart(self, tracker, tmp_db_path):
        f_buy = helper_create_order_and_fill(tracker, "CLOSED_SYM", "BUY", 10, 100.0)
        tracker.apply_fill_to_position(f_buy)

        f_sell = helper_create_order_and_fill(tracker, "CLOSED_SYM", "SELL", 10, 110.0)
        tracker.apply_fill_to_position(f_sell)

        tracker_new = DailyRiskTracker(db_path=tmp_db_path)
        assert "CLOSED_SYM" not in tracker_new.open_positions

    def test_sqlite_pragma_integrity_check(self, tracker, tmp_db_path):
        f_buy = helper_create_order_and_fill(tracker, "INTEGRITY_SYM", "BUY", 10, 100.0)
        tracker.apply_fill_to_position(f_buy)

        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("PRAGMA integrity_check")
        row = c.fetchone()
        conn.close()

        assert row[0] == "ok"


# =============================================================================
# J. Daily P&L Attribution Tests
# =============================================================================

class TestDailyPnlAttribution:
    """Verifies that unverified execution dates never modify daily_state.realized_pnl."""

    def test_realized_pnl_recorded_with_unverified_status(self, tracker):
        f_buy = helper_create_order_and_fill(tracker, "PNL_SYM", "BUY", 10, 100.0)
        tracker.apply_fill_to_position(f_buy)

        f_sell = helper_create_order_and_fill(tracker, "PNL_SYM", "SELL", 10, 150.0)
        res = tracker.apply_fill_to_position(f_sell)

        assert res.realized_pnl == 500.0
        assert res.pnl_attribution_status == "EXECUTION_DATE_UNVERIFIED"

    def test_daily_state_realized_pnl_untouched_by_exit_fills(self, tracker, tmp_db_path):
        f_buy = helper_create_order_and_fill(tracker, "PNL_SYM2", "BUY", 10, 100.0)
        tracker.apply_fill_to_position(f_buy)

        # Profitable exit
        f_sell = helper_create_order_and_fill(tracker, "PNL_SYM2", "SELL", 10, 150.0)
        tracker.apply_fill_to_position(f_sell)

        # In-memory daily realized P&L must remain 0.0
        assert tracker.daily_realized_pnl == 0.0

        # SQLite daily_state realized_pnl must remain 0.0
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("SELECT realized_pnl FROM daily_state WHERE trade_date = ?", (tracker._today,))
        row = c.fetchone()
        conn.close()

        db_pnl = float(row[0]) if (row and row[0] is not None) else 0.0
        assert db_pnl == 0.0

    def test_observed_at_separated_from_applied_at_in_ledger(self, tracker):
        f_buy = helper_create_order_and_fill(tracker, "TIME_SYM", "BUY", 10, 100.0, observed_at="2026-11-20T15:30:00")
        tracker.apply_fill_to_position(f_buy)

        apps = tracker.get_position_fill_applications(symbol="TIME_SYM")
        assert len(apps) == 1
        assert apps[0]["observed_at"] == "2026-11-20T15:30:00"
        assert apps[0]["applied_at"] != apps[0]["observed_at"]


# =============================================================================
# K. Legacy Compatibility & Engine Delegates
# =============================================================================

class TestLegacyCompatibilityAndDelegates:
    """Verifies that original register_order_executed and LiveRiskEngine delegates work seamlessly."""

    def test_legacy_register_order_executed_still_works(self, tracker):
        # Calls the pre-existing legacy method
        tracker.register_order_executed("LEGACY_SYM", "BUY", 10, 100.0, sl=90.0, sector="IND", product="I")
        assert "LEGACY_SYM" in tracker.open_positions
        assert tracker.open_positions["LEGACY_SYM"]["qty"] == 10

        tracker.register_order_executed("LEGACY_SYM", "SELL", 10, 110.0)
        assert "LEGACY_SYM" not in tracker.open_positions

    def test_live_risk_engine_delegates_to_tracker(self, engine):
        f_buy = helper_create_order_and_fill(engine.tracker, "DELEGATE_SYM", "BUY", 10, 100.0, 90.0, "IND")
        res = engine.apply_fill_to_position(f_buy)

        assert res.success is True
        assert res.status == "APPLIED"

        apps = engine.get_position_fill_applications(symbol="DELEGATE_SYM")
        assert len(apps) == 1
        assert apps[0]["symbol"] == "DELEGATE_SYM"

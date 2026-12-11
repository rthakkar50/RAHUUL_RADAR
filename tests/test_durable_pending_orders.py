"""
Permanent Automated Regression Tests for Durable Pending Orders Foundation
===========================================================================
STEP 1D-R3B1T: Verifies SQLite schema initialization, atomic reservations,
duplicate BUY prevention, CANCEL_PENDING and UNKNOWN protections, SELL quantity
accounting, multi-threaded and cross-process concurrency safety, and validate_order()
fail-closed integrity against isolated temporary databases.
"""

import os
import sys
import sqlite3
import tempfile
import threading
import subprocess
from datetime import datetime
import pytest

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    RiskConfig,
    OrderRiskRequest,
    RiskDecision,
    DuplicatePendingOrderError,
    InsufficientPositionError,
    ACTIVE_PENDING_STATES,
    TERMINAL_PENDING_STATES,
)


# ─────────────────────────────────────────────────────────────────────────────
# Pytest Fixtures
# ─────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def tmp_db_path(tmp_path):
    """Provides a fresh, isolated temporary SQLite database path."""
    db_file = tmp_path / "isolated_risk_state.db"
    return str(db_file)


@pytest.fixture
def tracker(tmp_db_path):
    """Provides a fresh DailyRiskTracker instance backed by an isolated DB."""
    DailyRiskTracker._instance = None
    t = DailyRiskTracker(db_path=tmp_db_path)
    yield t
    DailyRiskTracker._instance = None


@pytest.fixture
def engine(tmp_path, tmp_db_path):
    """Provides a fresh LiveRiskEngine instance backed by an isolated tracker and config."""
    import json
    cfg_data = {
        "capital": 1000000.0,
        "risk_pct": 1.0,
        "daily_loss_limit": 5000.0,
        "daily_profit_target": 15000.0,
        "max_consecutive_losses": 3,
        "max_open_trades": 5,
        "max_orders_per_day": 20,
        "total_exposure_limit_pct": 80.0,
        "sector_exposure_limit_pct": 30.0,
        "intraday_margin_pct": 20.0,
        "delivery_margin_pct": 100.0,
        "max_position_size_pct": 10.0,
        "kill_switch_active": False,
        "auto_trading_enabled": True,
    }
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps(cfg_data))

    DailyRiskTracker._instance = None
    LiveRiskEngine._instance = None

    eng = LiveRiskEngine(config_path=str(cfg_file))
    eng.tracker = DailyRiskTracker(db_path=tmp_db_path)
    eng.tracker.configure_account_drawdown(
        "PAYTM:TEST_INT_01", enabled=False, updated_by="TEST_FIXTURE", reason="Non-drawdown unit test fixture"
    )
    yield eng

    DailyRiskTracker._instance = None
    LiveRiskEngine._instance = None


# ─────────────────────────────────────────────────────────────────────────────
# 1. Database Schema & Configuration Tests
# ─────────────────────────────────────────────────────────────────────────────

class TestDatabaseSchemaAndConfig:
    def test_database_schema_initialization(self, tracker, tmp_db_path):
        """Verifies pending_orders table exists with expected schema."""
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='pending_orders'")
        assert c.fetchone() is not None, "pending_orders table must exist"
        conn.close()

    def test_required_columns_and_types(self, tracker, tmp_db_path):
        """Verifies all required schema fields exist in pending_orders table."""
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("PRAGMA table_info(pending_orders)")
        cols = {row[1]: row[2].upper() for row in c.fetchall()}
        conn.close()

        expected_columns = {
            "order_intent_id": "TEXT",
            "order_no": "TEXT",
            "account_id": "TEXT",
            "symbol": "TEXT",
            "exchange": "TEXT",
            "product": "TEXT",
            "action": "TEXT",
            "order_type": "TEXT",
            "requested_qty": "INTEGER",
            "filled_qty": "INTEGER",
            "remaining_qty": "INTEGER",
            "requested_price": "REAL",
            "avg_fill_price": "REAL",
            "trigger_price": "REAL",
            "status": "TEXT",
            "reconciliation_state": "TEXT",
            "error_message": "TEXT",
            "created_at": "TEXT",
            "updated_at": "TEXT",
        }
        for col_name, col_type in expected_columns.items():
            assert col_name in cols, f"Missing column: {col_name}"
            assert cols[col_name] == col_type, f"Column {col_name} type mismatch: {cols[col_name]} vs {col_type}"

    def test_required_indexes_exist(self, tracker, tmp_db_path):
        """Verifies required performance and uniqueness indexes exist."""
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("SELECT name, sql FROM sqlite_master WHERE type='index'")
        indexes = {row[0]: row[1] or "" for row in c.fetchall()}
        conn.close()

        assert "idx_pending_orders_order_no" in indexes
        assert "idx_pending_orders_symbol_status" in indexes
        assert "idx_active_buy_symbol" in indexes
        assert "UNIQUE" in indexes["idx_active_buy_symbol"].upper()

    def test_wal_mode_and_busy_timeout(self, tracker, tmp_db_path):
        """Verifies WAL mode is enabled and busy_timeout is configured."""
        conn = tracker._get_connection()
        c = conn.cursor()
        c.execute("PRAGMA journal_mode")
        journal_mode = c.fetchone()[0].lower()
        c.execute("PRAGMA busy_timeout")
        busy_timeout = c.fetchone()[0]
        conn.close()

        assert journal_mode == "wal", f"Expected WAL mode, got {journal_mode}"
        assert busy_timeout == 5000, f"Expected busy_timeout=5000, got {busy_timeout}"


# ─────────────────────────────────────────────────────────────────────────────
# 2. Order Intent Reservation & Protection Lifecycle Tests
# ─────────────────────────────────────────────────────────────────────────────

class TestOrderIntentReservationLifecycle:
    def test_successful_buy_reservation(self, tracker):
        """Verifies successful BUY reservation generates INT- ID in PREPARED status."""
        intent_id = tracker.reserve_order_intent(
            symbol="TCS",
            action="BUY",
            quantity=10,
            price=3500.0,
            order_type="LIMIT",
        )
        assert intent_id.startswith("INT-")
        rec = tracker.get_pending_order(intent_id)
        assert rec is not None
        assert rec["symbol"] == "TCS"
        assert rec["action"] == "BUY"
        assert rec["order_type"] == "LIMIT"
        assert rec["requested_qty"] == 10
        assert rec["filled_qty"] == 0
        assert rec["remaining_qty"] == 10
        assert rec["requested_price"] == 3500.0
        assert rec["avg_fill_price"] is None
        assert rec["status"] == "PREPARED"

    def test_market_order_price_handling(self, tracker):
        """Verifies MARKET order stores 0.0 requested price and null avg_fill_price."""
        intent_id = tracker.reserve_order_intent(
            symbol="INFY",
            action="BUY",
            quantity=25,
            price=1500.0,  # Reference price passed
            order_type="MARKET",
        )
        rec = tracker.get_pending_order(intent_id)
        assert rec["order_type"] == "MARKET"
        assert rec["requested_price"] == 0.0
        assert rec["avg_fill_price"] is None

    def test_duplicate_active_buy_rejection(self, tracker):
        """Verifies second active BUY reservation for same symbol is rejected."""
        tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        with pytest.raises(DuplicatePendingOrderError) as exc_info:
            tracker.reserve_order_intent("TCS", "BUY", 5, 3500.0)
        assert "Active pending BUY order already exists" in str(exc_info.value)

    def test_cancel_pending_remains_protected(self, tracker):
        """Verifies CANCEL_PENDING status blocks new BUY reservations."""
        intent_id = tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        tracker.update_pending_order_status(intent_id, "CANCEL_PENDING")
        with pytest.raises(DuplicatePendingOrderError):
            tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)

    def test_unknown_remains_protected_after_restart(self, tracker, tmp_db_path):
        """Verifies UNKNOWN status survives instance restart and blocks new BUY reservations."""
        intent_id = tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        tracker.update_pending_order_status(intent_id, "UNKNOWN")

        # Simulate process restart with fresh tracker instance pointing to same DB
        DailyRiskTracker._instance = None
        restarted_tracker = DailyRiskTracker(db_path=tmp_db_path)
        with pytest.raises(DuplicatePendingOrderError):
            restarted_tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)

    def test_submitting_remains_protected(self, tracker):
        """Verifies SUBMITTING status blocks new BUY reservations."""
        intent_id = tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        tracker.update_pending_order_status(intent_id, "SUBMITTING")
        with pytest.raises(DuplicatePendingOrderError):
            tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)

    @pytest.mark.parametrize("terminal_status", list(TERMINAL_PENDING_STATES))
    def test_terminal_statuses_release_active_reservation(self, tracker, terminal_status):
        """Verifies that transitioning to any terminal status allows a new BUY reservation."""
        intent_id = tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        tracker.update_pending_order_status(intent_id, terminal_status)
        new_intent = tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        assert new_intent.startswith("INT-")
        assert new_intent != intent_id

    def test_terminal_records_are_retained_and_not_deleted(self, tracker):
        """Verifies terminal orders are retained in the database for audit integrity."""
        intent_id = tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        tracker.update_pending_order_status(
            intent_id,
            "CANCELLED",
            remaining_qty=0,
            error_message="User requested cancellation",
        )
        rec = tracker.get_pending_order(intent_id)
        assert rec is not None
        assert rec["status"] == "CANCELLED"
        assert rec["remaining_qty"] == 0
        assert rec["error_message"] == "User requested cancellation"

    def test_broker_order_no_lookup_and_confirmation(self, tracker):
        """Verifies confirm_order_submitted() links broker order_no and allows lookup by order_no."""
        intent_id = tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        success = tracker.confirm_order_submitted(intent_id, "PAYTM_ORDER_98765")
        assert success is True

        # Look up by order_no
        rec = tracker.get_pending_order("PAYTM_ORDER_98765")
        assert rec is not None
        assert rec["order_intent_id"] == intent_id
        assert rec["order_no"] == "PAYTM_ORDER_98765"
        assert rec["status"] == "SUBMITTED"

    def test_duplicate_broker_order_no_rejection(self, tracker):
        """Verifies database uniqueness prevents linking same broker order_no to two intents."""
        intent_1 = tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        tracker.confirm_order_submitted(intent_1, "UNIQUE_BROKER_NO_1")

        # Mark first order COMPLETE so second intent can be reserved
        tracker.update_pending_order_status(intent_1, "COMPLETE")
        intent_2 = tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)

        # Attempt to link same order_no to second intent
        second_confirm = tracker.confirm_order_submitted(intent_2, "UNIQUE_BROKER_NO_1")
        assert second_confirm is False


# ─────────────────────────────────────────────────────────────────────────────
# 3. Position Accounting & SELL Reservation Rules
# ─────────────────────────────────────────────────────────────────────────────

class TestPositionAccountingAndSellRules:
    def test_buy_against_existing_confirmed_position_rejected(self, tracker):
        """Verifies BUY intent is rejected if symbol is already held in open_positions."""
        tracker.register_order_executed("SBIN", "BUY", 100, 500.0)
        with pytest.raises(DuplicatePendingOrderError) as exc_info:
            tracker.reserve_order_intent("SBIN", "BUY", 20, 510.0)
        assert "Confirmed open position already exists" in str(exc_info.value)

    def test_sell_against_zero_confirmed_position_rejected(self, tracker):
        """Verifies SELL intent is rejected if no confirmed position exists."""
        with pytest.raises(InsufficientPositionError) as exc_info:
            tracker.reserve_order_intent("WIPRO", "SELL", 10, 450.0)
        assert "No confirmed position exists to sell" in str(exc_info.value)

    def test_sell_against_unfilled_pending_buy_rejected(self, tracker):
        """Verifies SELL intent is rejected if only an unfilled pending BUY exists."""
        tracker.reserve_order_intent("INFY", "BUY", 50, 1500.0)
        with pytest.raises(InsufficientPositionError) as exc_info:
            tracker.reserve_order_intent("INFY", "SELL", 50, 1500.0)
        assert "BUY order" in str(exc_info.value)
        assert "still pending execution" in str(exc_info.value)

    def test_exact_available_sell_quantity_reservation(self, tracker):
        """Verifies reserving exact confirmed quantity succeeds."""
        tracker.register_order_executed("RELIANCE", "BUY", 100, 2500.0)
        sell_intent = tracker.reserve_order_intent("RELIANCE", "SELL", 100, 2550.0)
        assert sell_intent.startswith("INT-")
        rec = tracker.get_pending_order(sell_intent)
        assert rec["requested_qty"] == 100
        assert rec["action"] == "SELL"

    def test_overselling_rejection(self, tracker):
        """Verifies requesting SELL quantity greater than confirmed held quantity is rejected."""
        tracker.register_order_executed("ITC", "BUY", 50, 400.0)
        with pytest.raises(InsufficientPositionError) as exc_info:
            tracker.reserve_order_intent("ITC", "SELL", 51, 405.0)
        assert "Requested quantity 51 exceeds available quantity 50" in str(exc_info.value)

    def test_multiple_pending_sell_reservations_cannot_exceed_held_quantity(self, tracker):
        """Verifies sum of multiple active SELL reservations cannot exceed confirmed position."""
        tracker.register_order_executed("HDFCBANK", "BUY", 100, 1600.0)

        # 1st reservation: 40 shares (60 available)
        s1 = tracker.reserve_order_intent("HDFCBANK", "SELL", 40, 1650.0)
        assert s1.startswith("INT-")

        # 2nd reservation: 60 shares (0 available)
        s2 = tracker.reserve_order_intent("HDFCBANK", "SELL", 60, 1660.0)
        assert s2.startswith("INT-")

        # 3rd reservation: 1 share (fails because available is 0)
        with pytest.raises(InsufficientPositionError) as exc_info:
            tracker.reserve_order_intent("HDFCBANK", "SELL", 1, 1670.0)
        assert "exceeds available quantity 0" in str(exc_info.value)

    def test_partial_fill_updates_preserve_quantities(self, tracker):
        """Verifies partial fill updates update filled_qty, remaining_qty, and avg_fill_price."""
        intent = tracker.reserve_order_intent("LT", "BUY", 100, 3000.0)
        tracker.update_pending_order_status(
            intent,
            "PARTIALLY_FILLED",
            filled_qty=40,
            remaining_qty=60,
            avg_fill_price=3002.50,
        )
        rec = tracker.get_pending_order(intent)
        assert rec["status"] == "PARTIALLY_FILLED"
        assert rec["requested_qty"] == 100
        assert rec["filled_qty"] == 40
        assert rec["remaining_qty"] == 60
        assert rec["avg_fill_price"] == 3002.50

    def test_cancel_after_partial_fill_retains_confirmed_filled_qty(self, tracker):
        """Verifies cancellation after partial fill retains filled_qty as permanent audit proof."""
        intent = tracker.reserve_order_intent("LT", "BUY", 100, 3000.0)
        tracker.update_pending_order_status(
            intent,
            "PARTIALLY_FILLED",
            filled_qty=40,
            remaining_qty=60,
            avg_fill_price=3002.50,
        )
        tracker.update_pending_order_status(
            intent,
            "CANCELLED",
            remaining_qty=0,
        )
        rec = tracker.get_pending_order(intent)
        assert rec["status"] == "CANCELLED"
        assert rec["filled_qty"] == 40
        assert rec["remaining_qty"] == 0

    def test_transaction_rollback_after_failed_reservation(self, tracker):
        """Verifies failed reservation cleanly rolls back transaction without corrupting state."""
        tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        try:
            tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        except DuplicatePendingOrderError:
            pass

        # Ensure database is clean and responds normally to valid requests
        other_intent = tracker.reserve_order_intent("INFY", "BUY", 10, 1500.0)
        assert other_intent.startswith("INT-")


# ─────────────────────────────────────────────────────────────────────────────
# 4. LiveRiskEngine Integration & Fail-Closed Tests
# ─────────────────────────────────────────────────────────────────────────────

class TestLiveRiskEngineIntegration:
    ACC = "PAYTM:TEST_INT_01"

    def test_validate_order_rejects_conflicting_pending_buy(self, engine):
        """validate_order() rejects BUY when active pending BUY exists."""
        engine.reserve_order_intent("TCS", "BUY", 10, 3500.0, account_id=self.ACC)
        req = OrderRiskRequest(symbol="TCS", action="BUY", quantity=5, price=3500.0, account_id=self.ACC)
        res = engine.validate_order(req)
        assert not res.is_approved
        assert res.decision == RiskDecision.REJECTED
        assert any("Repeated BUY blocked: Active pending order" in r for r in res.reasons)

    def test_validate_order_rejects_sell_with_no_confirmed_position(self, engine):
        """validate_order() rejects SELL when no confirmed position exists."""
        req = OrderRiskRequest(symbol="WIPRO", action="SELL", quantity=10, price=400.0, account_id=self.ACC)
        res = engine.validate_order(req)
        assert not res.is_approved
        assert res.decision == RiskDecision.REJECTED
        assert any("SELL blocked: No confirmed position exists" in r for r in res.reasons)

    def test_validate_order_rejects_sell_against_unfilled_pending_buy(self, engine):
        """validate_order() rejects SELL when BUY is still pending."""
        engine.reserve_order_intent("INFY", "BUY", 10, 1500.0, account_id=self.ACC)
        req = OrderRiskRequest(symbol="INFY", action="SELL", quantity=10, price=1500.0, account_id=self.ACC)
        res = engine.validate_order(req)
        assert not res.is_approved
        assert res.decision == RiskDecision.REJECTED
        assert any("SELL blocked: BUY order" in r and "still pending execution" in r for r in res.reasons)

    def test_validate_order_rejects_overselling(self, engine):
        """validate_order() rejects SELL exceeding available shares after subtracting pending sells."""
        engine.tracker._account_open_positions[self.ACC] = {
            "SBIN": {"qty": 100, "entry_price": 500.0, "stop_loss": 490.0, "sector": "BANK", "product": "I"}
        }
        engine.reserve_order_intent("SBIN", "SELL", 80, 510.0, account_id=self.ACC)

        # 20 shares available, requesting 25 should fail
        req = OrderRiskRequest(symbol="SBIN", action="SELL", quantity=25, price=510.0, account_id=self.ACC)
        res = engine.validate_order(req)
        assert not res.is_approved
        assert res.decision == RiskDecision.REJECTED
        assert any("Overselling blocked" in r for r in res.reasons)

    def test_validate_order_fails_closed_on_db_exception(self, engine, monkeypatch):
        """Verifies validate_order() fails closed if the database raises an unexpected error."""
        def broken_lookup(*args, **kwargs):
            raise sqlite3.OperationalError("Simulated database failure")

        monkeypatch.setattr(engine.tracker, "get_active_pending_order_for_symbol", broken_lookup)
        req = OrderRiskRequest(symbol="TCS", action="BUY", quantity=10, price=3500.0, account_id=self.ACC)
        res = engine.validate_order(req)
        assert not res.is_approved
        assert res.decision == RiskDecision.REJECTED
        assert any("Pending order safety check failed closed" in r for r in res.reasons)

    def test_engine_delegates_compatibility(self, engine):
        """Verifies LiveRiskEngine exposes pass-through delegates for pending order methods."""
        intent = engine.reserve_order_intent("TITAN", "BUY", 5, 3000.0)
        assert intent.startswith("INT-")
        rec = engine.get_pending_order(intent)
        assert rec["symbol"] == "TITAN"

        active_orders = engine.get_active_pending_orders("TITAN")
        assert len(active_orders) == 1

        active_sym = engine.get_active_pending_order_for_symbol("TITAN", action="BUY")
        assert active_sym is not None

        engine.confirm_order_submitted(intent, "BROKER_TITAN_1")
        engine.update_pending_order_status(intent, "COMPLETE")
        active_after = engine.get_active_pending_orders("TITAN")
        assert len(active_after) == 0


# ─────────────────────────────────────────────────────────────────────────────
# 5. Concurrency Tests (Thread & Process Isolation)
# ─────────────────────────────────────────────────────────────────────────────

class TestConcurrencyAndIsolation:
    def test_same_symbol_concurrent_buy_threads(self, tmp_db_path):
        """
        Concurrency Test A: 20 concurrent worker threads attempt to reserve BUY
        for the exact same symbol on the same isolated database.
        Asserts exactly ONE succeeds and 19 fail with DuplicatePendingOrderError.
        """
        num_threads = 20
        barrier = threading.Barrier(num_threads)
        successes = []
        duplicates = []
        errors = []

        def worker():
            try:
                DailyRiskTracker._instance = None
                t = DailyRiskTracker(db_path=tmp_db_path)
                barrier.wait()  # Synchronize start to maximize race probability
                intent = t.reserve_order_intent("TITAN", "BUY", 10, 3200.0)
                successes.append(intent)
            except DuplicatePendingOrderError as e:
                duplicates.append(str(e))
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker) for _ in range(num_threads)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        assert len(errors) == 0, f"Unexpected errors during thread race: {errors}"
        assert len(successes) == 1, f"Expected exactly 1 success, got {len(successes)}"
        assert len(duplicates) == num_threads - 1, f"Expected {num_threads - 1} duplicates, got {len(duplicates)}"

        # Verify database has exactly 1 active BUY row for TITAN
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM pending_orders WHERE symbol = 'TITAN' AND action = 'BUY'")
        row_count = c.fetchone()[0]
        conn.close()
        assert row_count == 1

    def test_cross_process_concurrent_buy(self, tmp_db_path):
        """
        Concurrency Test B: 5 separate OS processes simultaneously attempt to reserve
        a BUY order for the same symbol against the same temporary SQLite database.
        Asserts exactly 1 process succeeds, other workers receive a controlled conflict
        (duplicate order rejection or database lock), no database corruption occurs,
        and no duplicate active reservation remains.
        """
        num_procs = 5
        script = """
import sys
import sqlite3
sys.path.insert(0, sys.argv[3])
from core.live_risk_engine import DailyRiskTracker, DuplicatePendingOrderError
db_path = sys.argv[1]
sym = sys.argv[2]
try:
    DailyRiskTracker._instance = None
    t = DailyRiskTracker(db_path=db_path)
    intent = t.reserve_order_intent(sym, 'BUY', 10, 1000.0)
    print('SUCCESS')
except (DuplicatePendingOrderError, sqlite3.OperationalError) as e:
    print('CONTROLLED_CONFLICT')
except Exception as e:
    print('ERROR:', e)
"""
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        procs = [
            subprocess.Popen(
                [sys.executable, "-c", script, tmp_db_path, "COALINDIA", repo_root],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(num_procs)
        ]

        results = [p.communicate()[0].strip() for p in procs]
        success_count = results.count("SUCCESS")
        conflict_count = results.count("CONTROLLED_CONFLICT")

        assert success_count == 1, f"Expected 1 SUCCESS across processes, got {success_count}. Outputs: {results}"
        assert conflict_count == num_procs - 1, f"Expected {num_procs - 1} controlled conflicts across processes. Outputs: {results}"

        # Direct DB verification: no corruption, exactly 1 active BUY row
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("PRAGMA integrity_check")
        integrity = c.fetchone()[0]
        assert integrity == "ok", f"Database integrity check failed: {integrity}"

        c.execute("SELECT COUNT(*) FROM pending_orders WHERE symbol = 'COALINDIA' AND action = 'BUY'")
        assert c.fetchone()[0] == 1
        conn.close()

    def test_concurrent_sell_reservations_cannot_oversell(self, tmp_db_path):
        """
        Concurrency Test C: Confirmed position of 100 shares. 10 concurrent threads each
        attempt to reserve 20 shares (200 shares total).
        Asserts exactly 5 succeed (100 shares) and 5 fail with InsufficientPositionError.
        """
        DailyRiskTracker._instance = None
        main_tracker = DailyRiskTracker(db_path=tmp_db_path)
        main_tracker.register_order_executed("SBIN", "BUY", 100, 500.0)

        num_threads = 10
        barrier = threading.Barrier(num_threads)
        successes = []
        insufficient = []
        errors = []

        def worker():
            try:
                DailyRiskTracker._instance = None
                t = DailyRiskTracker(db_path=tmp_db_path)
                barrier.wait()
                intent = t.reserve_order_intent("SBIN", "SELL", 20, 510.0)
                successes.append(intent)
            except InsufficientPositionError as e:
                insufficient.append(str(e))
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker) for _ in range(num_threads)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        assert len(errors) == 0, f"Unexpected errors during SELL concurrency race: {errors}"
        assert len(successes) == 5, f"Expected exactly 5 SELL reservations (100 shares), got {len(successes)}"
        assert len(insufficient) == 5, f"Expected exactly 5 rejections for overselling, got {len(insufficient)}"

        # Verify cumulative reserved quantity in DB is exactly 100
        conn = sqlite3.connect(tmp_db_path)
        c = conn.cursor()
        c.execute("SELECT SUM(requested_qty), SUM(remaining_qty) FROM pending_orders WHERE symbol = 'SBIN' AND action = 'SELL'")
        req_sum, rem_sum = c.fetchone()
        conn.close()

        assert req_sum == 100
        assert rem_sum == 100

"""
Unit & Integration Tests: Pending Order Risk Metadata Persistence Foundation
=============================================================================
Step 1D-R3B3.3-P1T Permanent Regression Suite for:
  - Fresh pending_orders schema stop_loss and sector columns
  - Additive migration for legacy pending_orders tables
  - NULL metadata preservation for historical/omitted records
  - Positional and keyword backward compatibility
  - LiveRiskEngine delegate forwarding
  - Input validation for stop_loss (numeric, finite, non-negative)
  - Input validation for sector (non-empty string, uppercase normalization)
  - Boolean stop_loss behavior evaluation
  - Read and recovery helpers (get_pending_order, get_active_pending_orders)
"""

import os
import sys
import math
import sqlite3
import tempfile
from typing import Dict, Any, List

import pytest

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    DuplicatePendingOrderError,
)


@pytest.fixture
def tmp_db_path(tmp_path):
    """Provides an isolated temporary database path for each test."""
    db_file = tmp_path / "test_risk_metadata.db"
    return str(db_file)


@pytest.fixture
def isolated_tracker(tmp_db_path):
    """Provides an isolated DailyRiskTracker instance with an initialized SQLite DB."""
    DailyRiskTracker._instance = None
    tracker = DailyRiskTracker(db_path=tmp_db_path)
    return tracker


# =============================================================================
# Phase B: Fresh Database Schema Tests
# =============================================================================

class TestFreshDatabaseSchema:
    """Verifies that freshly initialized databases define stop_loss and sector columns."""

    def test_fresh_schema_includes_stop_loss_and_sector(self, isolated_tracker):
        """Verifies stop_loss and sector exist in pending_orders table definition."""
        conn = isolated_tracker._get_connection()
        try:
            c = conn.cursor()
            c.execute("PRAGMA table_info(pending_orders)")
            cols = {row[1]: row[2].upper() for row in c.fetchall()}

            assert "stop_loss" in cols, "stop_loss column missing in fresh pending_orders"
            assert "sector" in cols, "sector column missing in fresh pending_orders"
        finally:
            conn.close()

    def test_column_types_and_nullable_behavior(self, isolated_tracker):
        """Verifies stop_loss has REAL type and sector has TEXT type, both nullable."""
        conn = isolated_tracker._get_connection()
        try:
            c = conn.cursor()
            c.execute("PRAGMA table_info(pending_orders)")
            col_info = {row[1]: {"type": row[2].upper(), "notnull": row[3], "dflt": row[4]} for row in c.fetchall()}

            assert col_info["stop_loss"]["type"] == "REAL"
            assert col_info["stop_loss"]["notnull"] == 0, "stop_loss must be nullable"

            assert col_info["sector"]["type"] == "TEXT"
            assert col_info["sector"]["notnull"] == 0, "sector must be nullable"
        finally:
            conn.close()

    def test_new_records_without_metadata_store_sql_null(self, isolated_tracker):
        """Verifies reservations omitting metadata store SQL NULL in database."""
        intent_id = isolated_tracker.reserve_order_intent("INFY", "BUY", 10, 1500.0)

        conn = isolated_tracker._get_connection()
        try:
            c = conn.cursor()
            c.execute("SELECT stop_loss, sector FROM pending_orders WHERE order_intent_id = ?", (intent_id,))
            row = c.fetchone()
            assert row is not None
            assert row[0] is None, f"Expected NULL stop_loss, got {row[0]!r}"
            assert row[1] is None, f"Expected NULL sector, got {row[1]!r}"
        finally:
            conn.close()

    def test_records_with_explicit_metadata_store_values(self, isolated_tracker):
        """Verifies reservations with explicit metadata store expected values in database."""
        intent_id = isolated_tracker.reserve_order_intent(
            "RELIANCE", "BUY", 10, 2500.0,
            stop_loss=2450.5,
            sector="ENERGY",
            order_intent_id="INT-EXPLICIT-01"
        )

        conn = isolated_tracker._get_connection()
        try:
            c = conn.cursor()
            c.execute("SELECT stop_loss, sector FROM pending_orders WHERE order_intent_id = ?", (intent_id,))
            row = c.fetchone()
            assert row is not None
            assert row[0] == 2450.5
            assert row[1] == "ENERGY"
        finally:
            conn.close()


# =============================================================================
# Phase C: Additive Migration Tests
# =============================================================================

class TestAdditiveMigration:
    """Verifies that pre-existing databases without stop_loss/sector migrate additively."""

    def test_additive_migration_on_legacy_schema(self, tmp_path):
        """
        Creates an isolated legacy database without stop_loss and sector columns,
        seeds 3 pending order records, initializes DailyRiskTracker, and asserts:
          - Columns are added via ALTER TABLE
          - Existing records remain intact
          - Historical stop_loss and sector are NULL (never assigned 0.0 or 'GENERAL')
          - Existing columns, indexes, and integrity remain intact
          - Repeated initialization is idempotent
        """
        legacy_db = str(tmp_path / "legacy_pending.db")
        conn = sqlite3.connect(legacy_db)
        try:
            conn.execute("""
                CREATE TABLE pending_orders (
                    order_intent_id TEXT PRIMARY KEY,
                    order_no TEXT UNIQUE,
                    account_id TEXT NOT NULL DEFAULT 'PRIMARY',
                    symbol TEXT NOT NULL,
                    exchange TEXT NOT NULL DEFAULT 'NSE',
                    product TEXT NOT NULL DEFAULT 'I',
                    action TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    requested_qty INTEGER NOT NULL,
                    filled_qty INTEGER NOT NULL DEFAULT 0,
                    remaining_qty INTEGER NOT NULL,
                    requested_price REAL NOT NULL,
                    avg_fill_price REAL DEFAULT NULL,
                    trigger_price REAL DEFAULT 0.0,
                    status TEXT NOT NULL,
                    reconciliation_state TEXT NOT NULL DEFAULT 'SYNCHRONIZED',
                    error_message TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE INDEX idx_pending_orders_order_no ON pending_orders (order_no);
            """)
            conn.execute("""
                CREATE INDEX idx_pending_orders_symbol_status ON pending_orders (symbol, status);
            """)

            # Seed 3 legacy records
            conn.execute("""
                INSERT INTO pending_orders VALUES (
                    'INT-LEG-01', 'ORD-LEG-01', 'PRIMARY', 'TCS', 'NSE', 'I', 'BUY', 'LIMIT',
                    10, 0, 10, 3500.0, NULL, 0.0, 'SUBMITTED', 'SYNCHRONIZED', NULL,
                    '2026-11-20T10:00:00', '2026-11-20T10:00:00'
                )
            """)
            conn.execute("""
                INSERT INTO pending_orders VALUES (
                    'INT-LEG-02', 'ORD-LEG-02', 'PRIMARY', 'INFY', 'NSE', 'I', 'BUY', 'LIMIT',
                    20, 5, 15, 1500.0, 1500.0, 0.0, 'PARTIALLY_FILLED', 'SYNCHRONIZED', NULL,
                    '2026-11-20T11:00:00', '2026-11-20T11:05:00'
                )
            """)
            conn.execute("""
                INSERT INTO pending_orders VALUES (
                    'INT-LEG-03', 'ORD-LEG-03', 'PRIMARY', 'SBIN', 'NSE', 'I', 'SELL', 'MARKET',
                    50, 0, 50, 0.0, NULL, 0.0, 'PREPARED', 'SYNCHRONIZED', NULL,
                    '2026-11-20T12:00:00', '2026-11-20T12:00:00'
                )
            """)
            conn.commit()
        finally:
            conn.close()

        # Initialize tracker on legacy DB to trigger additive migration
        DailyRiskTracker._instance = None
        tracker = DailyRiskTracker(db_path=legacy_db)

        # 1. Assert columns added
        conn = tracker._get_connection()
        try:
            c = conn.cursor()
            c.execute("PRAGMA table_info(pending_orders)")
            migrated_cols = {row[1] for row in c.fetchall()}
            assert "stop_loss" in migrated_cols
            assert "sector" in migrated_cols

            # 2. Assert all 3 existing records remain intact and historical fields are NULL
            c.execute("""
                SELECT order_intent_id, order_no, symbol, action, requested_qty,
                       filled_qty, status, stop_loss, sector
                FROM pending_orders
                ORDER BY order_intent_id ASC
            """)
            rows = c.fetchall()
            assert len(rows) == 3

            # Record 1 (TCS)
            r1 = rows[0]
            assert r1[0] == "INT-LEG-01"
            assert r1[1] == "ORD-LEG-01"
            assert r1[2] == "TCS"
            assert r1[3] == "BUY"
            assert r1[4] == 10
            assert r1[5] == 0
            assert r1[6] == "SUBMITTED"
            assert r1[7] is None, "Historical stop_loss must be NULL"
            assert r1[8] is None, "Historical sector must be NULL"

            # Record 2 (INFY)
            r2 = rows[1]
            assert r2[0] == "INT-LEG-02"
            assert r2[1] == "ORD-LEG-02"
            assert r2[2] == "INFY"
            assert r2[5] == 5
            assert r2[6] == "PARTIALLY_FILLED"
            assert r2[7] is None
            assert r2[8] is None

            # Record 3 (SBIN)
            r3 = rows[2]
            assert r3[0] == "INT-LEG-03"
            assert r3[3] == "SELL"
            assert r3[7] is None
            assert r3[8] is None

            # 3. Assert PRAGMA integrity_check
            c.execute("PRAGMA integrity_check")
            assert c.fetchone()[0] == "ok"
        finally:
            conn.close()

        # 4. Repeated initialization is idempotent
        for _ in range(3):
            DailyRiskTracker._instance = None
            t_rep = DailyRiskTracker(db_path=legacy_db)
            conn = t_rep._get_connection()
            try:
                c = conn.cursor()
                c.execute("PRAGMA integrity_check")
                assert c.fetchone()[0] == "ok"
                c.execute("SELECT COUNT(*) FROM pending_orders")
                assert c.fetchone()[0] == 3
            finally:
                conn.close()


# =============================================================================
# Phase D: Backward Compatibility Tests
# =============================================================================

class TestBackwardCompatibility:
    """Verifies that all pre-existing calling conventions function identically without TypeError."""

    def test_original_minimal_positional_arguments(self, isolated_tracker):
        """Verifies 4-arg call: reserve_order_intent(symbol, action, quantity, price)."""
        intent_id = isolated_tracker.reserve_order_intent("INFY", "BUY", 10, 1500.0)
        assert intent_id.startswith("INT-")
        po = isolated_tracker.get_pending_order(intent_id)
        assert po["symbol"] == "INFY"
        assert po["action"] == "BUY"
        assert po["requested_qty"] == 10
        assert po["requested_price"] == 0.0  # Default MARKET order sets requested_price to 0.0
        assert po["stop_loss"] is None
        assert po["sector"] is None

    def test_original_full_positional_arguments(self, isolated_tracker):
        """Verifies 10-arg call with all legacy positional parameters."""
        intent_id = isolated_tracker.reserve_order_intent(
            "TCS", "BUY", 5, 3500.0, "LIMIT", "I", 0.0, "NSE", "PRIMARY", "INT-POS-LEGACY-01"
        )
        assert intent_id == "INT-POS-LEGACY-01"
        po = isolated_tracker.get_pending_order("INT-POS-LEGACY-01")
        assert po["symbol"] == "TCS"
        assert po["order_type"] == "LIMIT"
        assert po["exchange"] == "NSE"
        assert po["account_id"] == "PRIMARY"
        assert po["stop_loss"] is None
        assert po["sector"] is None

    def test_existing_keyword_arguments_without_metadata(self, isolated_tracker):
        """Verifies existing keyword-only invocations without stop_loss or sector."""
        intent_id = isolated_tracker.reserve_order_intent(
            symbol="WIPRO",
            action="BUY",
            quantity=15,
            price=450.0,
            order_type="MARKET",
            product="I",
            trigger_price=0.0,
            exchange="NSE",
            account_id="PRIMARY",
        )
        po = isolated_tracker.get_pending_order(intent_id)
        assert po["symbol"] == "WIPRO"
        assert po["stop_loss"] is None
        assert po["sector"] is None

    def test_live_risk_engine_delegate_passthrough(self, tmp_db_path):
        """Verifies LiveRiskEngine.reserve_order_intent forwards stop_loss and sector."""
        DailyRiskTracker._instance = None
        LiveRiskEngine._instance = None
        engine = LiveRiskEngine()
        engine.tracker = DailyRiskTracker(db_path=tmp_db_path)

        intent_id = engine.reserve_order_intent(
            "HDFCBANK", "BUY", 20, 1600.0,
            stop_loss=1575.5,
            sector="BANKING",
            order_intent_id="INT-ENG-META-01"
        )
        assert intent_id == "INT-ENG-META-01"
        po = engine.get_pending_order("INT-ENG-META-01")
        assert po["stop_loss"] == 1575.5
        assert po["sector"] == "BANKING"

    def test_duplicate_buy_protection_still_functions(self, isolated_tracker):
        """Verifies duplicate same-symbol BUY reservation remains blocked as before."""
        isolated_tracker.reserve_order_intent("HDFCBANK", "BUY", 10, 1600.0)
        with pytest.raises(DuplicatePendingOrderError):
            isolated_tracker.reserve_order_intent("HDFCBANK", "BUY", 10, 1600.0)


# =============================================================================
# Phase E: Metadata Validation Tests
# =============================================================================

class TestMetadataValidation:
    """Verifies strict input validation rules for stop_loss and sector."""

    def test_valid_positive_finite_stop_loss(self, isolated_tracker):
        """Verifies valid positive float stop_loss is persisted with rounding."""
        intent_id = isolated_tracker.reserve_order_intent(
            "RELIANCE", "BUY", 10, 2500.0, stop_loss=2450.12345
        )
        po = isolated_tracker.get_pending_order(intent_id)
        assert po["stop_loss"] == 2450.1235

    def test_valid_zero_stop_loss(self, isolated_tracker):
        """Verifies explicit zero stop_loss (0.0) is accepted."""
        intent_id = isolated_tracker.reserve_order_intent(
            "RELIANCE", "BUY", 10, 2500.0, stop_loss=0.0
        )
        po = isolated_tracker.get_pending_order(intent_id)
        assert po["stop_loss"] == 0.0

    def test_valid_numeric_string_stop_loss(self, isolated_tracker):
        """Verifies valid numeric string stop_loss is accepted and converted to float."""
        intent_id = isolated_tracker.reserve_order_intent(
            "RELIANCE", "BUY", 10, 2500.0, stop_loss="2450.50"
        )
        po = isolated_tracker.get_pending_order(intent_id)
        assert po["stop_loss"] == 2450.50

    def test_valid_sector_normalization(self, isolated_tracker):
        """Verifies sector is trimmed and uppercase normalized."""
        intent_id = isolated_tracker.reserve_order_intent(
            "RELIANCE", "BUY", 10, 2500.0, sector="  energy  "
        )
        po = isolated_tracker.get_pending_order(intent_id)
        assert po["sector"] == "ENERGY"

    @pytest.mark.parametrize("bad_sl", [
        -1.0,
        -0.0001,
        -100.5,
        float("nan"),
        float("inf"),
        float("-inf"),
        "invalid_numeric",
        "123abc",
        [],
        {},
    ])
    def test_invalid_stop_loss_cases_rejected(self, isolated_tracker, bad_sl):
        """Verifies negative, NaN, infinity, and non-numeric Stop Loss raise ValueError."""
        with pytest.raises(ValueError, match="Invalid stop_loss"):
            isolated_tracker.reserve_order_intent(
                "ITC", "BUY", 10, 400.0, stop_loss=bad_sl, order_intent_id="INT-BAD-SL"
            )
        # Verify no partial reservation row was created
        assert isolated_tracker.get_pending_order("INT-BAD-SL") is None

    @pytest.mark.parametrize("bad_sector", [
        "",
        "   ",
        "\t\n",
        123,
        12.34,
        [],
        {},
    ])
    def test_invalid_sector_cases_rejected(self, isolated_tracker, bad_sector):
        """Verifies empty, whitespace-only, and non-string sectors raise ValueError."""
        with pytest.raises(ValueError, match="Invalid sector"):
            isolated_tracker.reserve_order_intent(
                "ITC", "BUY", 10, 400.0, sector=bad_sector, order_intent_id="INT-BAD-SEC"
            )
        assert isolated_tracker.get_pending_order("INT-BAD-SEC") is None

    def test_boolean_stop_loss_behavior(self, isolated_tracker):
        """
        STEP 1D-R3B3.3-P1-H1T:
        Explicitly verifies that boolean True and False are strictly rejected
        with the dedicated error message 'boolean values are not permitted'.
        Verifies that no database rows, active pending orders, or orphaned intents
        are created, and subsequent valid reservations with stop_loss=0.0 succeed.
        """
        for b in (True, False):
            sym = f"TESTSYM_{b}"
            intent_id = f"INT-BOOL-{b}"
            with pytest.raises(ValueError, match="boolean values are not permitted") as exc_info:
                isolated_tracker.reserve_order_intent(
                    sym, "BUY", 10, 100.0, stop_loss=b, order_intent_id=intent_id
                )
            assert f"Invalid stop_loss {b!r}: boolean values are not permitted." in str(exc_info.value)

            # Phase C: Database side-effect assertions
            # 1. No pending_order reservation row created by identifier
            assert isolated_tracker.get_pending_order(intent_id) is None
            # 2. No active pending order remains for the symbol
            assert len(isolated_tracker.get_active_pending_orders(sym)) == 0
            assert isolated_tracker.get_active_pending_order_for_symbol(sym) is None

        # Verify subsequent valid reservation with stop_loss=0.0 still succeeds
        valid_intent = isolated_tracker.reserve_order_intent(
            "TESTSYM_True", "BUY", 10, 100.0, stop_loss=0.0, order_intent_id="INT-VALID-ZERO"
        )
        assert valid_intent == "INT-VALID-ZERO"
        po = isolated_tracker.get_pending_order("INT-VALID-ZERO")
        assert po is not None
        assert po["symbol"] == "TESTSYM_TRUE"
        assert po["stop_loss"] == 0.0
        assert po["status"] == "PREPARED"


# =============================================================================
# Phase F: Read and Recovery Helpers Tests
# =============================================================================

class TestReadAndRecoveryHelpers:
    """Verifies that all query helpers return stop_loss and sector accurately."""

    def test_get_pending_order_returns_metadata(self, isolated_tracker):
        """Verifies get_pending_order returns stop_loss and sector for populated & NULL rows."""
        intent_1 = isolated_tracker.reserve_order_intent(
            "MARUTI", "BUY", 5, 10000.0, stop_loss=9800.0, sector="AUTO", order_intent_id="INT-RD-01"
        )
        intent_2 = isolated_tracker.reserve_order_intent(
            "TATASTEEL", "BUY", 50, 150.0, order_intent_id="INT-RD-02"
        )

        po1 = isolated_tracker.get_pending_order("INT-RD-01")
        assert po1["stop_loss"] == 9800.0
        assert po1["sector"] == "AUTO"

        po2 = isolated_tracker.get_pending_order("INT-RD-02")
        assert po2["stop_loss"] is None
        assert po2["sector"] is None

    def test_get_active_pending_orders_includes_metadata(self, isolated_tracker):
        """Verifies get_active_pending_orders includes stop_loss and sector."""
        isolated_tracker.reserve_order_intent("AXISBANK", "BUY", 10, 1100.0, stop_loss=1080.0, sector="BANKING")
        isolated_tracker.reserve_order_intent("COALINDIA", "BUY", 20, 400.0, stop_loss=390.0, sector="ENERGY")

        active = isolated_tracker.get_active_pending_orders()
        assert len(active) >= 2
        symbols = {a["symbol"]: (a["stop_loss"], a["sector"]) for a in active}
        assert symbols["AXISBANK"] == (1080.0, "BANKING")
        assert symbols["COALINDIA"] == (390.0, "ENERGY")

    def test_get_active_pending_order_for_symbol_includes_metadata(self, isolated_tracker):
        """Verifies get_active_pending_order_for_symbol includes stop_loss and sector."""
        isolated_tracker.reserve_order_intent("CIPLA", "BUY", 10, 1200.0, stop_loss=1170.0, sector="PHARMA")
        po = isolated_tracker.get_active_pending_order_for_symbol("CIPLA")
        assert po is not None
        assert po["stop_loss"] == 1170.0
        assert po["sector"] == "PHARMA"

    def test_recovery_across_fresh_tracker_restart(self, tmp_db_path):
        """Verifies metadata remains intact when fresh tracker instance loads DB."""
        DailyRiskTracker._instance = None
        t1 = DailyRiskTracker(db_path=tmp_db_path)
        intent = t1.reserve_order_intent(
            "BAJAJFINSV", "BUY", 10, 1600.0, stop_loss=1550.0, sector="FINANCE", order_intent_id="INT-RESTART-01"
        )
        t1.confirm_order_submitted(intent, "ORD-RESTART-01")

        # Restart tracker
        DailyRiskTracker._instance = None
        t2 = DailyRiskTracker(db_path=tmp_db_path)
        po = t2.get_pending_order("ORD-RESTART-01")
        assert po is not None
        assert po["stop_loss"] == 1550.0
        assert po["sector"] == "FINANCE"
        assert po["status"] == "SUBMITTED"


# =============================================================================
# Phase G: Strict Scope Boundary Tests
# =============================================================================

class TestStrictScopeBoundary:
    """Verifies that tests do not assume un-implemented caller wiring in paytm_order_engine."""

    def test_scope_isolation_does_not_depend_on_paytm_order_engine(self, isolated_tracker):
        """
        Confirms that the risk metadata persistence contract operates self-contained
        in core/live_risk_engine.py and does not depend on execute_live_order() wiring,
        which is reserved for STEP 1D-R3B3.3-P2.
        """
        intent = isolated_tracker.reserve_order_intent(
            "NESTLEIND", "BUY", 2, 22000.0, stop_loss=21500.0, sector="FMCG"
        )
        assert intent is not None
        po = isolated_tracker.get_pending_order(intent)
        assert po["stop_loss"] == 21500.0
        assert po["sector"] == "FMCG"

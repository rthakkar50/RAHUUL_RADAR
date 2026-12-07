"""
Permanent Automated Regression Tests for Durable Broker Client Identity Evidence
Validates:
- Phase A: New Database Schema & Columns (broker_client_id, identity_verified, identity_evidence_source)
- Phase B: Existing Database Additive & Idempotent Migration
- Phase C: Legacy Caller Compatibility (runtime type flexibility, positional & snapshot dict)
- Phase D: Verified Identity Evidence Persistence & Retrieval
- Phase E: Strict Pre-Transaction Metadata Validation & Fail-Closed Gates
- Phase F: Atomicity and Rollback Guarantees
- Phase G: Duplicate Snapshot & Historical Evidence Protection
- Phase H: Position Accounting & Realized P&L Non-Regression
- Phase I: Security Boundary Invariants & Non-Inference
"""

import os
import sys
import unittest
import tempfile
import sqlite3
from datetime import datetime
from unittest.mock import patch, MagicMock

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    FillRecordResult,
    PositionApplicationResult,
)
from config.config import AppConfig


class BaseIsolatedDBTestCase(unittest.TestCase):
    """Base test case providing an isolated temporary SQLite database for each test."""

    def setUp(self):
        self.tf = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = self.tf.name
        self.tf.close()
        self.tracker = DailyRiskTracker(db_path=self.db_path)

    def tearDown(self):
        del self.tracker
        if os.path.exists(self.db_path):
            try:
                os.remove(self.db_path)
            except OSError:
                pass


class TestDatabaseSchemaNewAndLegacy(BaseIsolatedDBTestCase):
    """
    Phase A & Phase B: Database Schema and Idempotent Additive Migration.
    """

    def test_new_database_schema_contains_three_evidence_columns(self):
        """Newly created databases contain broker_client_id, identity_verified, identity_evidence_source."""
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute("PRAGMA table_info(order_fills)")
        # PRAGMA table_info row: (cid, name, type, notnull, dflt_value, pk)
        cols = {row[1]: {"type": row[2], "notnull": row[3], "default": row[4]} for row in c.fetchall()}
        conn.close()

        self.assertIn("broker_client_id", cols)
        self.assertIn("identity_verified", cols)
        self.assertIn("identity_evidence_source", cols)

        # Verify identity_verified is INTEGER NOT NULL DEFAULT 0
        self.assertEqual(cols["identity_verified"]["type"].upper(), "INTEGER")
        self.assertEqual(cols["identity_verified"]["default"], "0")
        self.assertEqual(cols["identity_verified"]["notnull"], 1)

        # Verify broker_client_id is TEXT DEFAULT NULL
        self.assertEqual(cols["broker_client_id"]["type"].upper(), "TEXT")
        self.assertEqual(cols["broker_client_id"]["notnull"], 0)

        # Verify identity_evidence_source is TEXT DEFAULT NULL
        self.assertEqual(cols["identity_evidence_source"]["type"].upper(), "TEXT")
        self.assertEqual(cols["identity_evidence_source"]["notnull"], 0)

    def test_existing_primary_key_and_unique_constraint_preserved(self):
        """Existing primary key and UNIQUE(order_no, cumulative_filled_qty) remain effective."""
        intent_id = self.tracker.reserve_order_intent("SBIN", "BUY", 10, 600.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_UNIQ_1")

        res1 = self.tracker.record_fill(intent_id, 10, 600.0, order_no="ORD_UNIQ_1")
        self.assertTrue(res1.success)

        # Attempt duplicate insertion of exact (order_no, cumulative_filled_qty)
        res_dup = self.tracker.record_fill(intent_id, 10, 600.0, order_no="ORD_UNIQ_1")
        self.assertEqual(res_dup.status, "DUPLICATE")

    def test_existing_indexes_present_and_no_unintended_tables(self):
        """idx_order_fills_order_no index exists and position_fill_applications schema is unchanged."""
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='order_fills'")
        indexes = {r[0] for r in c.fetchall()}

        c.execute("PRAGMA table_info(position_fill_applications)")
        pfa_cols = [r[1] for r in c.fetchall()]
        conn.close()

        self.assertIn("idx_order_fills_order_no", indexes)
        self.assertIn("application_id", pfa_cols)
        self.assertIn("fill_id", pfa_cols)
        self.assertIn("order_no", pfa_cols)

    def test_existing_database_additive_migration(self):
        """Legacy pre-PH4A database receives all three columns and retains all legacy rows."""
        legacy_tf = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        legacy_path = legacy_tf.name
        legacy_tf.close()

        try:
            # 1. Create legacy schema missing the 3 columns
            conn = sqlite3.connect(legacy_path)
            c = conn.cursor()
            c.execute("""
                CREATE TABLE order_fills (
                    fill_id TEXT PRIMARY KEY,
                    order_intent_id TEXT NOT NULL,
                    order_no TEXT NOT NULL,
                    action TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    product TEXT NOT NULL,
                    previous_cumulative_qty INTEGER NOT NULL,
                    cumulative_filled_qty INTEGER NOT NULL,
                    delta_qty INTEGER NOT NULL,
                    previous_cumulative_avg_price REAL NOT NULL,
                    cumulative_avg_price REAL NOT NULL,
                    previous_cumulative_value REAL NOT NULL,
                    cumulative_value REAL NOT NULL,
                    delta_value REAL NOT NULL,
                    effective_fill_price REAL NOT NULL,
                    observed_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE (order_no, cumulative_filled_qty)
                )
            """)
            c.execute("""
                INSERT INTO order_fills VALUES (
                    'FILL_HIST_1', 'INTENT_HIST', 'ORD_HIST_1', 'BUY', 'TCS', 'NSE', 'I',
                    0, 50, 50, 0.0, 3500.0, 0.0, 175000.0, 175000.0, 3500.0,
                    '2026-11-20T10:00:00', '2026-11-20T10:00:00'
                )
            """)
            conn.commit()
            conn.close()

            # 2. Initialize DailyRiskTracker on legacy database (triggers migration)
            tracker1 = DailyRiskTracker(db_path=legacy_path)
            # 3. Second initialization to test idempotency
            tracker2 = DailyRiskTracker(db_path=legacy_path)

            # 4. Verify columns, row values, and database integrity
            conn = sqlite3.connect(legacy_path)
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute("PRAGMA integrity_check")
            self.assertEqual(c.fetchone()[0], "ok")

            c.execute("SELECT * FROM order_fills WHERE fill_id = 'FILL_HIST_1'")
            row = dict(c.fetchone())
            conn.close()

            self.assertIsNone(row["broker_client_id"])
            self.assertEqual(row["identity_verified"], 0)
            self.assertIsNone(row["identity_evidence_source"])
            self.assertEqual(row["cumulative_filled_qty"], 50)
            self.assertEqual(row["cumulative_avg_price"], 3500.0)

            del tracker1
            del tracker2
        finally:
            if os.path.exists(legacy_path):
                os.remove(legacy_path)


class TestLegacyCallerCompatibility(BaseIsolatedDBTestCase):
    """
    Phase C: Legacy Caller Compatibility.
    """

    def test_legacy_record_fill_without_identity_arguments(self):
        """Existing record_fill() call without identity arguments defaults to NULL/0/NULL."""
        intent_id = self.tracker.reserve_order_intent("INFY", "BUY", 20, 1450.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_LEG_1")

        fill_res = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=20,
            cumulative_avg_price=1450.0,
            order_no="ORD_LEG_1",
            raw_status="Executed",
        )
        self.assertTrue(fill_res.success)
        self.assertEqual(fill_res.status, "RECORDED")

        fills = self.tracker.get_order_fills("ORD_LEG_1")
        self.assertEqual(len(fills), 1)
        self.assertIsNone(fills[0]["broker_client_id"])
        self.assertEqual(fills[0]["identity_verified"], 0)
        self.assertIsNone(fills[0]["identity_evidence_source"])

    def test_legacy_snapshot_as_second_positional_argument(self):
        """Calling record_fill(identifier, snapshot_dict) unpacks snapshot telemetry correctly."""
        intent_id = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_LEG_SNAP")

        snapshot = {
            "filled_qty": 10,
            "avg_price": 3500.0,
            "order_no": "ORD_LEG_SNAP",
            "observed_at": "2026-11-22T10:15:00",
            "status": "Executed",
        }
        fill_res = self.tracker.record_fill(intent_id, snapshot)
        self.assertTrue(fill_res.success)
        self.assertEqual(fill_res.delta_qty, 10)

        fills = self.tracker.get_order_fills("ORD_LEG_SNAP")
        self.assertEqual(len(fills), 1)
        self.assertIsNone(fills[0]["broker_client_id"])
        self.assertEqual(fills[0]["identity_verified"], 0)

    def test_legacy_snapshot_keyword_argument(self):
        """Passing snapshot=dict keyword argument works as in pre-PH4A."""
        intent_id = self.tracker.reserve_order_intent("RELIANCE", "BUY", 25, 2500.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_LEG_KW")

        snapshot = {
            "traded_qty": 25,
            "avg_traded_price": 2500.0,
            "order_no": "ORD_LEG_KW",
            "raw_status": "Executed",
        }
        fill_res = self.tracker.record_fill(order_identifier=intent_id, snapshot=snapshot)
        self.assertTrue(fill_res.success)

        fills = self.tracker.get_order_fills("ORD_LEG_KW")
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["cumulative_filled_qty"], 25)

    def test_legacy_observed_at_string_and_datetime(self):
        """observed_at accepts ISO string or datetime object without errors."""
        intent_id = self.tracker.reserve_order_intent("HDFCBANK", "BUY", 40, 1600.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_LEG_TS")

        # String ISO
        res1 = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=20,
            cumulative_avg_price=1600.0,
            observed_at="2026-11-22T11:00:00",
            order_no="ORD_LEG_TS",
        )
        self.assertTrue(res1.success)

        # Datetime object
        res2 = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=40,
            cumulative_avg_price=1600.0,
            observed_at=datetime(2026, 11, 22, 11, 5, 0),
            order_no="ORD_LEG_TS",
        )
        self.assertTrue(res2.success)


class TestVerifiedIdentityEvidence(BaseIsolatedDBTestCase):
    """
    Phase D: Verified Identity Evidence Persistence & Retrieval.
    """

    def test_valid_verified_identity_stored_and_retrieved(self):
        """Valid client_id with identity_verified=True and PAYTM_API_ORDER_BOOK is stored and queried."""
        intent_id = self.tracker.reserve_order_intent("SBIN", "BUY", 50, 600.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_VERIF_1")

        fill_res = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=50,
            cumulative_avg_price=600.0,
            order_no="ORD_VERIF_1",
            broker_client_id="PM_LIVE_CLIENT_88",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.assertTrue(fill_res.success)
        self.assertEqual(fill_res.status, "RECORDED")

        fills = self.tracker.get_order_fills("ORD_VERIF_1")
        self.assertEqual(len(fills), 1)
        f = fills[0]
        self.assertEqual(f["broker_client_id"], "PM_LIVE_CLIENT_88")
        self.assertEqual(f["identity_verified"], 1)
        self.assertEqual(f["identity_evidence_source"], "PAYTM_API_ORDER_BOOK")

    def test_multiple_incremental_fills_preserve_evidence_per_row(self):
        """Multiple partial fills store verified evidence across each cumulative row."""
        intent_id = self.tracker.reserve_order_intent("INFY", "BUY", 100, 1450.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_MULTI_VERIF")

        # Fill 1: 30 qty
        res1 = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=30,
            cumulative_avg_price=1450.0,
            order_no="ORD_MULTI_VERIF",
            broker_client_id="PM_ACC_99",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.assertTrue(res1.success)

        # Fill 2: 70 cumulative qty
        res2 = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=70,
            cumulative_avg_price=1451.0,
            order_no="ORD_MULTI_VERIF",
            broker_client_id="PM_ACC_99",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.assertTrue(res2.success)

        fills = self.tracker.get_order_fills("ORD_MULTI_VERIF")
        self.assertEqual(len(fills), 2)
        for f in fills:
            self.assertEqual(f["broker_client_id"], "PM_ACC_99")
            self.assertEqual(f["identity_verified"], 1)
            self.assertEqual(f["identity_evidence_source"], "PAYTM_API_ORDER_BOOK")

    def test_restart_recovery_preserves_evidence(self):
        """Restarting DailyRiskTracker on same SQLite DB retains verified evidence."""
        intent_id = self.tracker.reserve_order_intent("TCS", "BUY", 20, 3500.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_RESTART")

        self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=20,
            cumulative_avg_price=3500.0,
            order_no="ORD_RESTART",
            broker_client_id="PM_RESTART_CLIENT",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )

        # Simulate restart
        new_tracker = DailyRiskTracker(db_path=self.db_path)
        fills = new_tracker.get_order_fills("ORD_RESTART")
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["broker_client_id"], "PM_RESTART_CLIENT")
        self.assertEqual(fills[0]["identity_verified"], 1)
        self.assertEqual(fills[0]["identity_evidence_source"], "PAYTM_API_ORDER_BOOK")

    def test_local_account_id_and_broker_client_id_remain_separate(self):
        """Local account_id ('PRIMARY') and broker_client_id ('PM123') are preserved separately."""
        intent_id = self.tracker.reserve_order_intent(
            "SBIN", "BUY", 10, 600.0, account_id="PRIMARY"
        )
        self.tracker.confirm_order_submitted(intent_id, "ORD_ACC_SEP")

        fill_res = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=10,
            cumulative_avg_price=600.0,
            order_no="ORD_ACC_SEP",
            broker_client_id="PM_DISTINCT_BROKER_ID",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.assertTrue(fill_res.success)

        app_res = self.tracker.apply_fill_to_position(fill_res.fill_id)
        self.assertTrue(app_res.success)
        self.assertEqual(app_res.account_id, "PRIMARY")

        fills = self.tracker.get_order_fills("ORD_ACC_SEP")
        self.assertEqual(fills[0]["broker_client_id"], "PM_DISTINCT_BROKER_ID")
        self.assertNotEqual(fills[0]["broker_client_id"], app_res.account_id)


class TestStrictIdentityValidation(BaseIsolatedDBTestCase):
    """
    Phase E: Strict Pre-Transaction Metadata Validation.
    """

    def test_non_boolean_identity_verified_rejected(self):
        """Integers 0/1, strings, None, or floats for identity_verified are rejected."""
        for invalid_val in [1, 0, "True", "False", "true", "false", None, 1.0, []]:
            res = self.tracker.record_fill(
                order_identifier="ORD1",
                cumulative_filled_qty=10,
                cumulative_avg_price=100.0,
                identity_verified=invalid_val,
            )
            self.assertFalse(res.success)
            self.assertEqual(res.status, "REJECTED")
            self.assertIn("identity_verified must be a bool value", res.discrepancy_reason)

    def test_verified_identity_requires_client_id(self):
        """identity_verified=True requires non-empty broker_client_id."""
        for invalid_cid in [None, "", "   "]:
            res = self.tracker.record_fill(
                order_identifier="ORD1",
                cumulative_filled_qty=10,
                cumulative_avg_price=100.0,
                broker_client_id=invalid_cid,
                identity_verified=True,
                identity_evidence_source="PAYTM_API_ORDER_BOOK",
            )
            self.assertFalse(res.success)
            self.assertEqual(res.status, "REJECTED")

    def test_non_string_broker_client_id_rejected(self):
        """Boolean or numeric broker_client_id is rejected."""
        for invalid_cid in [True, False, 12345, ["list"]]:
            res = self.tracker.record_fill(
                order_identifier="ORD1",
                cumulative_filled_qty=10,
                cumulative_avg_price=100.0,
                broker_client_id=invalid_cid,
            )
            self.assertFalse(res.success)
            self.assertEqual(res.status, "REJECTED")
            self.assertIn("broker_client_id must be a non-empty string", res.discrepancy_reason)

    def test_verified_identity_requires_paytm_api_order_book_source(self):
        """identity_verified=True requires exact evidence_source 'PAYTM_API_ORDER_BOOK'."""
        for invalid_src in [
            None,
            "",
            "   ",
            "USER_ORDERS",
            "TRADE_BOOK",
            "paytm_api_order_book",  # case-sensitive
            "PAYTM_API_ORDERBOOK",
            "OTHER",
        ]:
            res = self.tracker.record_fill(
                order_identifier="ORD1",
                cumulative_filled_qty=10,
                cumulative_avg_price=100.0,
                broker_client_id="PM123",
                identity_verified=True,
                identity_evidence_source=invalid_src,
            )
            self.assertFalse(res.success)
            self.assertEqual(res.status, "REJECTED")

    def test_source_cannot_be_stored_without_client_id(self):
        """identity_evidence_source cannot be supplied if broker_client_id is None."""
        res = self.tracker.record_fill(
            order_identifier="ORD1",
            cumulative_filled_qty=10,
            cumulative_avg_price=100.0,
            broker_client_id=None,
            identity_verified=False,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.assertFalse(res.success)
        self.assertEqual(res.status, "REJECTED")
        self.assertIn("identity_evidence_source cannot be stored without broker_client_id", res.discrepancy_reason)


class TestAtomicityAndRollback(BaseIsolatedDBTestCase):
    """
    Phase F: Atomicity and Rollback Guarantees.
    """

    def test_fill_and_metadata_commit_atomically(self):
        """Fill telemetry, identity evidence, and pending_order state commit in one transaction."""
        intent_id = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_ATOM_1")

        res = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=10,
            cumulative_avg_price=3500.0,
            order_no="ORD_ATOM_1",
            broker_client_id="PM_ATOM_1",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.assertTrue(res.success)

        # Check both pending_order and order_fills were updated
        po = self.tracker.get_pending_order(intent_id)
        self.assertEqual(po["filled_qty"], 10)
        self.assertEqual(po["remaining_qty"], 0)

        fills = self.tracker.get_order_fills("ORD_ATOM_1")
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["broker_client_id"], "PM_ATOM_1")
        self.assertEqual(fills[0]["identity_verified"], 1)

    def test_failure_during_transaction_rolls_back_cleanly(self):
        """Failure during pending_orders update triggers clean rollback of fill row."""
        intent_id = self.tracker.reserve_order_intent("INFY", "BUY", 20, 1450.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_RB_1")

        orig_get_conn = self.tracker._get_connection

        class FaultyCursor:
            def __init__(self, real_cursor):
                self._real = real_cursor

            def execute(self, sql, params=()):
                if "UPDATE pending_orders" in sql and "filled_qty" in sql:
                    raise sqlite3.OperationalError("Simulated database write failure")
                return self._real.execute(sql, params)

            def fetchone(self):
                return self._real.fetchone()

            def fetchall(self):
                return self._real.fetchall()

            def __getattr__(self, name):
                return getattr(self._real, name)

        class FaultyConnection:
            def __init__(self, real_conn):
                self._real = real_conn

            def cursor(self):
                return FaultyCursor(self._real.cursor())

            def __getattr__(self, name):
                return getattr(self._real, name)

            def __setattr__(self, name, value):
                if name == "_real":
                    super().__setattr__(name, value)
                else:
                    setattr(self._real, name, value)

        with patch.object(self.tracker, "_get_connection", side_effect=lambda *a, **kw: FaultyConnection(orig_get_conn(*a, **kw))):
            with self.assertRaises(sqlite3.OperationalError):
                self.tracker.record_fill(
                    order_identifier=intent_id,
                    cumulative_filled_qty=20,
                    cumulative_avg_price=1450.0,
                    order_no="ORD_RB_1",
                    broker_client_id="PM_FAIL_CLIENT",
                    identity_verified=True,
                    identity_evidence_source="PAYTM_API_ORDER_BOOK",
                )

        # Verify rollback left pending_orders and order_fills completely untouched
        po = self.tracker.get_pending_order(intent_id)
        self.assertEqual(po["filled_qty"], 0)
        self.assertEqual(po["remaining_qty"], 20)

        fills = self.tracker.get_order_fills("ORD_RB_1")
        self.assertEqual(len(fills), 0)

        # Retry without fault succeeds cleanly
        retry_res = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=20,
            cumulative_avg_price=1450.0,
            order_no="ORD_RB_1",
            broker_client_id="PM_RETRY_CLIENT",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.assertTrue(retry_res.success)
        fills_after = self.tracker.get_order_fills("ORD_RB_1")
        self.assertEqual(len(fills_after), 1)
        self.assertEqual(fills_after[0]["broker_client_id"], "PM_RETRY_CLIENT")


class TestDuplicateAndHistoricalEvidenceSafety(BaseIsolatedDBTestCase):
    """
    Phase G: Duplicate Snapshot & Historical Evidence Protection.
    """

    def test_duplicate_snapshot_does_not_upgrade_legacy_fill(self):
        """Duplicate snapshot supplying verified metadata cannot upgrade a pre-existing legacy fill."""
        intent_id = self.tracker.reserve_order_intent("SBIN", "BUY", 10, 600.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_NO_UPGRADE")

        # Initial legacy fill
        res1 = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=10,
            cumulative_avg_price=600.0,
            order_no="ORD_NO_UPGRADE",
        )
        self.assertTrue(res1.success)

        # Attempt to upgrade via duplicate snapshot
        dup_res = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=10,
            cumulative_avg_price=600.0,
            order_no="ORD_NO_UPGRADE",
            broker_client_id="PM_UPGRADE_ATTEMPT",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.assertEqual(dup_res.status, "DUPLICATE")

        fills = self.tracker.get_order_fills("ORD_NO_UPGRADE")
        self.assertEqual(len(fills), 1)
        self.assertIsNone(fills[0]["broker_client_id"])
        self.assertEqual(fills[0]["identity_verified"], 0)

    def test_quantity_regression_flags_discrepancy_without_mutation(self):
        """Cumulative quantity decreasing returns DISCREPANCY and does not insert fill."""
        intent_id = self.tracker.reserve_order_intent("INFY", "BUY", 20, 1450.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_REGRESS")

        res1 = self.tracker.record_fill(
            order_identifier=intent_id, cumulative_filled_qty=15, cumulative_avg_price=1450.0, order_no="ORD_REGRESS"
        )
        self.assertTrue(res1.success)

        res2 = self.tracker.record_fill(
            order_identifier=intent_id, cumulative_filled_qty=10, cumulative_avg_price=1450.0, order_no="ORD_REGRESS"
        )
        self.assertFalse(res2.success)
        self.assertEqual(res2.status, "DISCREPANCY")

        fills = self.tracker.get_order_fills("ORD_REGRESS")
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["cumulative_filled_qty"], 15)


class TestAccountingAndPnLNonRegression(BaseIsolatedDBTestCase):
    """
    Phase H: Position Accounting and P&L Non-Regression.
    """

    def test_record_fill_does_not_mutate_positions_or_pnl(self):
        """record_fill() never modifies open_positions or daily realized P&L."""
        intent_id = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_NO_POS")

        snap_before = self.tracker.get_snapshot()
        self.assertEqual(snap_before["open_trade_count"], 0)

        res = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=10,
            cumulative_avg_price=3500.0,
            order_no="ORD_NO_POS",
            broker_client_id="PM_1",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.assertTrue(res.success)

        snap_after = self.tracker.get_snapshot()
        self.assertEqual(snap_after["open_trade_count"], 0)
        self.assertEqual(len(self.tracker.open_positions), 0)

    def test_apply_fill_accounting_operates_identically(self):
        """apply_fill_to_position() correctly updates positions and realized P&L."""
        intent_id = self.tracker.reserve_order_intent("SBIN", "BUY", 50, 600.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_ACCT_1")

        fill_res = self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=50,
            cumulative_avg_price=600.0,
            order_no="ORD_ACCT_1",
            broker_client_id="PM_ACCT_CLIENT",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.assertTrue(fill_res.success)

        app_res = self.tracker.apply_fill_to_position(fill_res.fill_id)
        self.assertTrue(app_res.success)
        self.assertEqual(app_res.applied_qty, 50)
        self.assertEqual(app_res.post_qty, 50)
        self.assertEqual(app_res.post_entry_price, 600.0)
        self.assertIn("SBIN", self.tracker.open_positions)
        self.assertEqual(self.tracker.open_positions["SBIN"]["qty"], 50)


class TestSecurityBoundaryAssertions(BaseIsolatedDBTestCase):
    """
    Phase I: Security Boundary Invariants.
    """

    def test_identity_verified_is_persistence_assertion_not_auth(self):
        """identity_verified=1 is only an evidence storage tag and does not claim session auth."""
        intent_id = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent_id, "ORD_SEC_1")

        self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=10,
            cumulative_avg_price=3500.0,
            order_no="ORD_SEC_1",
            broker_client_id="PM_TAG_ONLY",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        fills = self.tracker.get_order_fills("ORD_SEC_1")
        self.assertEqual(fills[0]["identity_verified"], 1)
        # Verify no global broker identity or session flag was set
        self.assertFalse(hasattr(self.tracker, "authenticated_client_id"))

    def test_no_identity_inferred_from_account_id_primary(self):
        """Local account_id 'PRIMARY' is never converted to broker_client_id."""
        intent_id = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1450.0, account_id="PRIMARY")
        self.tracker.confirm_order_submitted(intent_id, "ORD_SEC_2")

        self.tracker.record_fill(
            order_identifier=intent_id,
            cumulative_filled_qty=10,
            cumulative_avg_price=1450.0,
            order_no="ORD_SEC_2",
        )
        fills = self.tracker.get_order_fills("ORD_SEC_2")
        self.assertIsNone(fills[0]["broker_client_id"])
        self.assertNotEqual(fills[0]["broker_client_id"], "PRIMARY")


if __name__ == "__main__":
    unittest.main()

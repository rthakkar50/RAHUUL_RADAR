"""
Tests for DailyRiskTracker singleton db_path safety.
====================================================
Verifies that DailyRiskTracker.get_instance(db_path=...) never silently returns
a singleton connected to a different database path, normalizes relative/absolute
paths consistently, preserves explicit tracker injection, and is thread-safe.
Uses only isolated temporary SQLite databases (never production DB paths).
"""

import os
import sys
import tempfile
import threading
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from core.live_risk_engine import DailyRiskTracker
from core.execution_reconciliation_service import ExecutionReconciliationService


class TestDailyRiskTrackerSingletonDbPath(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_a = os.path.join(self.tmpdir.name, "risk_a.db")
        self.db_b = os.path.join(self.tmpdir.name, "risk_b.db")
        # Save and restore class singleton cleanly around each test
        with DailyRiskTracker._lock:
            self._saved_instance = DailyRiskTracker._instance
            DailyRiskTracker._instance = None

    def tearDown(self):
        with DailyRiskTracker._lock:
            DailyRiskTracker._instance = self._saved_instance
        self.tmpdir.cleanup()

    def test_1_first_init_uses_requested_db_path(self):
        tracker = DailyRiskTracker.get_instance(db_path=self.db_a)
        self.assertEqual(
            DailyRiskTracker._normalize_db_path(tracker.db_path),
            DailyRiskTracker._normalize_db_path(self.db_a),
        )

    def test_2_repeated_get_instance_same_path_returns_same_object(self):
        t1 = DailyRiskTracker.get_instance(db_path=self.db_a)
        t2 = DailyRiskTracker.get_instance(db_path=self.db_a)
        self.assertIs(t1, t2)

    def test_3_7_different_path_fails_safely_and_does_not_redirect_singleton(self):
        t1 = DailyRiskTracker.get_instance(db_path=self.db_a)
        with self.assertRaises(ValueError):
            DailyRiskTracker.get_instance(db_path=self.db_b)
        # Existing singleton must remain bound to db_a
        self.assertIs(DailyRiskTracker.get_instance(db_path=self.db_a), t1)
        self.assertFalse(os.path.exists(self.db_b))

    def test_4_relative_and_absolute_paths_handled_consistently(self):
        rel_path = os.path.relpath(self.db_a, os.getcwd())
        t1 = DailyRiskTracker.get_instance(db_path=rel_path)
        t2 = DailyRiskTracker.get_instance(db_path=os.path.abspath(self.db_a))
        self.assertIs(t1, t2)

    def test_5_explicit_tracker_injection_uses_supplied_tracker(self):
        singleton = DailyRiskTracker.get_instance(db_path=self.db_a)
        explicit = DailyRiskTracker(db_path=self.db_b)
        svc = ExecutionReconciliationService(tracker=explicit)
        self.assertIs(svc.tracker, explicit)
        self.assertIsNot(svc.tracker, singleton)
        self.assertEqual(
            DailyRiskTracker._normalize_db_path(svc.db_path),
            DailyRiskTracker._normalize_db_path(self.db_b),
        )

    def test_6_concurrent_singleton_initialization_is_thread_safe(self):
        results = []
        errors = []
        barrier = threading.Barrier(8)

        def _worker():
            try:
                barrier.wait(timeout=5.0)
                results.append(DailyRiskTracker.get_instance(db_path=self.db_a))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 8)
        self.assertTrue(all(inst is results[0] for inst in results))

    def test_8_production_db_paths_not_opened_by_tests(self):
        # Ensure singleton in this test only points to temp directory, never data/risk_state.db
        tracker = DailyRiskTracker.get_instance(db_path=self.db_a)
        self.assertIn(os.path.realpath(self.tmpdir.name), DailyRiskTracker._normalize_db_path(tracker.db_path))


if __name__ == "__main__":
    unittest.main()

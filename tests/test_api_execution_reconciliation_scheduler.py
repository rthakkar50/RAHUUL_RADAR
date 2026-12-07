"""
Tests for ExecutionReconciliationService automatic runtime integration in api/main.py.
======================================================================================
Uses isolated temporary SQLite databases, mocked broker/network boundaries, and
FastAPI startup/shutdown lifecycle hooks. Never touches production DB or live broker.
"""

import asyncio
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import api.main as api_main
from core.live_risk_engine import DailyRiskTracker


class _FakeConfig:
    def __init__(self, client_id="PM_SCHED_001"):
        self._client_id = client_id

    def get_paytm_client_id(self):
        return self._client_id


class TestApiExecutionReconciliationScheduler(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_sched_risk.db")

        with DailyRiskTracker._lock:
            self._saved_tracker_instance = DailyRiskTracker._instance
            DailyRiskTracker._instance = None

        self.tracker = DailyRiskTracker(db_path=self.db_path)
        self._tracker_patcher = patch.object(DailyRiskTracker, "get_instance", return_value=self.tracker)
        self._tracker_patcher.start()
        self.addCleanup(self._tracker_patcher.stop)

        # Seed a confirmed position + submitted protective SELL order
        buy_id = self.tracker.reserve_order_intent("RELIANCE", "BUY", 10, 2500.0, product="I", exchange="NSE")
        self.tracker.confirm_order_submitted(buy_id, "ORD-BUY-S1")
        buy_fill = self.tracker.record_fill(
            order_identifier=buy_id,
            cumulative_filled_qty=10,
            cumulative_avg_price=2500.0,
            order_no="ORD-BUY-S1",
            broker_client_id="PM_SCHED_001",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.tracker.apply_fill_to_position(buy_fill.fill_id)
        self.sell_id = self.tracker.reserve_order_intent("RELIANCE", "SELL", 10, 2490.0, product="I", exchange="NSE")
        self.tracker.confirm_order_submitted(self.sell_id, "ORD-SELL-S1")

        self._saved_broker = getattr(api_main.app.state, "broker", None)
        self._saved_rec_state = getattr(api_main.app.state, "reconciliation_recovery", None)
        self._saved_state_task = getattr(api_main.app.state, "execution_reconciliation_task", None)
        self._saved_task = api_main._reconciliation_task
        self._saved_stop = api_main._reconciliation_stop_event
        api_main._reconciliation_task = None
        api_main._reconciliation_stop_event = None
        api_main.app.state.broker = None
        api_main.app.state.reconciliation_recovery = None
        api_main.app.state.execution_reconciliation_task = None

    def tearDown(self):
        api_main._reconciliation_task = self._saved_task
        api_main._reconciliation_stop_event = self._saved_stop
        api_main.app.state.broker = self._saved_broker
        api_main.app.state.reconciliation_recovery = self._saved_rec_state
        api_main.app.state.execution_reconciliation_task = self._saved_state_task
        with DailyRiskTracker._lock:
            DailyRiskTracker._instance = self._saved_tracker_instance
        self.tmpdir.cleanup()

    def _make_broker(self, connected=True, orders=None):
        broker = MagicMock()
        broker.is_connected = connected
        broker.expected_client_id = "PM_SCHED_001"
        broker.access_token = "tok_sched_test"
        broker.get_api_order_book.return_value = list(orders or [])
        return broker

    def test_1_default_flag_false_creates_no_scheduler(self):
        async def _run():
            with (
                patch.dict(os.environ, {}, clear=False),
                patch.object(api_main, "_delayed_startup_scan"),
                patch.object(api_main, "_maybe_start_freshness_telemetry", return_value=False),
            ):
                os.environ.pop("EXECUTION_RECONCILIATION_ENABLED", None)
                await api_main.startup_event()
                self.assertIsNone(api_main._reconciliation_task)
                self.assertIsNone(getattr(api_main.app.state, "execution_reconciliation_task", None))
                await api_main.shutdown_event()

        asyncio.run(_run())

    def test_2_3_explicit_true_starts_single_scheduler_and_prevents_duplicates(self):
        broker = self._make_broker(connected=False)
        api_main.app.state.broker = broker

        async def _run():
            api_main.app.state.reconciliation_recovery = {"attempted": True, "completed": True, "success": True}
            with patch.dict(os.environ, {"EXECUTION_RECONCILIATION_ENABLED": "true", "EXECUTION_RECONCILIATION_INTERVAL_SECONDS": "5"}):
                started1 = await api_main._maybe_start_execution_reconciliation()
                t1 = api_main._reconciliation_task
                started2 = await api_main._maybe_start_execution_reconciliation()
                t2 = api_main._reconciliation_task
                self.assertTrue(started1)
                self.assertTrue(started2)
                self.assertIsNotNone(t1)
                self.assertIs(t1, t2)
                await api_main._stop_execution_reconciliation()
                self.assertIsNone(api_main._reconciliation_task)

        asyncio.run(_run())

    def test_4_failed_startup_recovery_prevents_scheduler_startup(self):
        async def _run():
            api_main.app.state.reconciliation_recovery = {"attempted": True, "completed": True, "success": False}
            with patch.dict(os.environ, {"EXECUTION_RECONCILIATION_ENABLED": "true"}):
                started = await api_main._maybe_start_execution_reconciliation()
                self.assertFalse(started)
                self.assertIsNone(api_main._reconciliation_task)

        asyncio.run(_run())

    def test_5_disconnected_broker_is_skipped_safely(self):
        broker = self._make_broker(connected=False)
        api_main.app.state.broker = broker

        async def _run():
            api_main.app.state.reconciliation_recovery = {"attempted": True, "completed": True, "success": True}
            with patch.dict(os.environ, {"EXECUTION_RECONCILIATION_ENABLED": "true"}):
                await api_main._maybe_start_execution_reconciliation()
                await asyncio.sleep(0.05)
                await api_main._stop_execution_reconciliation()
            broker.get_api_order_book.assert_not_called()

        asyncio.run(_run())

    def test_6_missing_client_identity_fails_closed(self):
        broker = self._make_broker(connected=True)
        api_main.app.state.broker = broker

        async def _run():
            api_main.app.state.reconciliation_recovery = {"attempted": True, "completed": True, "success": True}
            with (
                patch.dict(os.environ, {"EXECUTION_RECONCILIATION_ENABLED": "true"}),
                patch("config.config.AppConfig", return_value=_FakeConfig(client_id=None)),
            ):
                await api_main._maybe_start_execution_reconciliation()
                await asyncio.sleep(0.05)
                await api_main._stop_execution_reconciliation()
            broker.get_api_order_book.assert_not_called()

        asyncio.run(_run())

    def test_7_10_13_17_authenticated_broker_reconciles_off_loop_and_never_places_orders(self):
        # First snapshot: UNKNOWN status -> must remain pending, never resubmitted
        unknown_snap = [{
            "order_no": "ORD-SELL-S1",
            "symbol": "RELIANCE",
            "txn_type": "S",
            "display_status": "EXECUTING",
            "quantity": 10,
            "product": "I",
            "client_id": "PM_SCHED_001",
        }]
        full_snap = [{
            "order_no": "ORD-SELL-S1",
            "symbol": "RELIANCE",
            "exchange": "NSE",
            "txn_type": "S",
            "display_status": "COMPLETE",
            "quantity": 10,
            "filled_qty": 10,
            "pending_qty": 0,
            "avg_traded_price": 2492.0,
            "product": "I",
            "client_id": "PM_SCHED_001",
        }]
        broker = self._make_broker(connected=True)
        main_thread_id = threading.get_ident()
        call_threads = []

        def _get_book():
            call_threads.append(threading.get_ident())
            return unknown_snap if len(call_threads) == 1 else full_snap

        broker.get_api_order_book.side_effect = _get_book
        api_main.app.state.broker = broker

        async def _run():
            api_main.app.state.reconciliation_recovery = {"attempted": True, "completed": True, "success": True}
            with (
                patch.dict(os.environ, {"EXECUTION_RECONCILIATION_ENABLED": "true"}),
                patch("config.config.AppConfig", return_value=_FakeConfig("PM_SCHED_001")),
            ):
                await api_main._maybe_start_execution_reconciliation()
                # Wait for first tick
                for _ in range(40):
                    if len(call_threads) >= 1:
                        break
                    await asyncio.sleep(0.02)
                await api_main._stop_execution_reconciliation()

        asyncio.run(_run())

        self.assertGreaterEqual(len(call_threads), 1)
        self.assertTrue(all(tid != main_thread_id for tid in call_threads))
        broker.place_order.assert_not_called()
        broker.modify_order.assert_not_called()
        broker.cancel_order.assert_not_called()
        broker.square_off.assert_not_called()
        broker.exit_position.assert_not_called()

        # Verify UNKNOWN snapshot did not close position or mark FILLED
        po = self.tracker.get_pending_order("ORD-SELL-S1")
        self.assertEqual(po["status"], "SUBMITTED")
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)

        # Now run a second cycle with full_snap directly through scheduler
        async def _run_full():
            with (
                patch.dict(os.environ, {"EXECUTION_RECONCILIATION_ENABLED": "true"}),
                patch("config.config.AppConfig", return_value=_FakeConfig("PM_SCHED_001")),
            ):
                await api_main._maybe_start_execution_reconciliation()
                for _ in range(40):
                    if len(call_threads) >= 2:
                        break
                    await asyncio.sleep(0.02)
                await api_main._stop_execution_reconciliation()

        asyncio.run(_run_full())
        po2 = self.tracker.get_pending_order("ORD-SELL-S1")
        self.assertEqual(po2["status"], "FILLED")
        self.assertNotIn("RELIANCE", self.tracker.open_positions)

    def test_8_manual_lock_prevents_overlapping_scheduled_cycle(self):
        broker = self._make_broker(connected=True)
        api_main.app.state.broker = broker

        async def _run():
            api_main.app.state.reconciliation_recovery = {"attempted": True, "completed": True, "success": True}
            api_main._RECONCILIATION_LOCK.acquire()
            try:
                with (
                    patch.dict(os.environ, {"EXECUTION_RECONCILIATION_ENABLED": "true"}),
                    patch("config.config.AppConfig", return_value=_FakeConfig("PM_SCHED_001")),
                ):
                    await api_main._maybe_start_execution_reconciliation()
                    await asyncio.sleep(0.08)
                    await api_main._stop_execution_reconciliation()
            finally:
                api_main._RECONCILIATION_LOCK.release()
            broker.get_api_order_book.assert_not_called()

        asyncio.run(_run())

    def test_9_14_15_16_scheduled_cycle_blocks_manual_lock_and_shutdown_waits_for_active_cycle(self):
        entered_book = threading.Event()
        release_book = threading.Event()

        def _slow_book():
            entered_book.set()
            release_book.wait(timeout=3.0)
            return []

        broker = self._make_broker(connected=True)
        broker.get_api_order_book.side_effect = _slow_book
        api_main.app.state.broker = broker

        async def _run():
            api_main.app.state.reconciliation_recovery = {"attempted": True, "completed": True, "success": True}
            with (
                patch.dict(os.environ, {"EXECUTION_RECONCILIATION_ENABLED": "true"}),
                patch("config.config.AppConfig", return_value=_FakeConfig("PM_SCHED_001")),
            ):
                await api_main._maybe_start_execution_reconciliation()
                # Wait until scheduled cycle is inside get_api_order_book holding _RECONCILIATION_LOCK
                for _ in range(50):
                    if entered_book.is_set():
                        break
                    await asyncio.sleep(0.02)
                self.assertTrue(entered_book.is_set())

                # Manual endpoint lock acquisition must fail (busy) while scheduled cycle runs
                self.assertFalse(api_main._RECONCILIATION_LOCK.acquire(blocking=False))

                # Initiate shutdown while active cycle is still running
                shutdown_task = asyncio.create_task(api_main._stop_execution_reconciliation())
                await asyncio.sleep(0.05)
                self.assertFalse(shutdown_task.done())

                # Release active cycle and verify shutdown completes cleanly
                release_book.set()
                await shutdown_task
                self.assertIsNone(api_main._reconciliation_task)
                self.assertIsNone(getattr(api_main.app.state, "execution_reconciliation_task", None))

        asyncio.run(_run())

    def test_11_12_failure_triggers_bounded_backoff_and_success_resets_it(self):
        broker = self._make_broker(connected=True)
        api_main.app.state.broker = broker
        timeouts_seen = []
        attempt = {"n": 0}

        def _flaky_book():
            attempt["n"] += 1
            if attempt["n"] <= 2:
                raise RuntimeError("transient network error")
            return []

        broker.get_api_order_book.side_effect = _flaky_book

        orig_wait_for = asyncio.wait_for

        async def _spy_wait_for(aw, timeout=None):
            if api_main._reconciliation_stop_event is not None and timeout is not None:
                timeouts_seen.append(timeout)
                if len(timeouts_seen) >= 3:
                    api_main._reconciliation_stop_event.set()
                # Short-circuit sleep to keep test fast while capturing exact computed timeout
                return await orig_wait_for(aw, timeout=0.01)
            return await orig_wait_for(aw, timeout=timeout)

        async def _run():
            api_main.app.state.reconciliation_recovery = {"attempted": True, "completed": True, "success": True}
            with (
                patch.dict(os.environ, {
                    "EXECUTION_RECONCILIATION_ENABLED": "true",
                    "EXECUTION_RECONCILIATION_INTERVAL_SECONDS": "5",
                    "EXECUTION_RECONCILIATION_MAX_BACKOFF_SECONDS": "15",
                }),
                patch("config.config.AppConfig", return_value=_FakeConfig("PM_SCHED_001")),
                patch("api.main.asyncio.wait_for", side_effect=_spy_wait_for),
            ):
                await api_main._maybe_start_execution_reconciliation()
                await api_main._reconciliation_task
                api_main._reconciliation_task = None
                api_main._reconciliation_stop_event = None

        asyncio.run(_run())
        # Attempt 1 fails -> backoff 10.0; Attempt 2 fails -> capped at 15.0; Attempt 3 succeeds -> reset to 5.0
        self.assertEqual(timeouts_seen[:3], [10.0, 15.0, 5.0])


if __name__ == "__main__":
    unittest.main()

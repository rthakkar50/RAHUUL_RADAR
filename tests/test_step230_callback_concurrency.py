"""
RAHUUL_RADAR — STEP 230-B: PaytmLiveBroadcast Callback Concurrency & Lifecycle Regression Tests
=================================================================================================
Automated regression test suite verifying the STEP 230-A callback remediation in
`market/paytm_websocket.py`:
1. Callback registration (single registration, idempotency, order preservation).
2. Callback removal (safe removal, absent callback safety, repeated removal).
3. Snapshot dispatch (lock released before invocation, snapshot isolation, add/remove during dispatch).
4. Re-entrancy (self-removal, removing others, registering others during active dispatch).
5. Exception isolation (individual callback errors caught and logged without breaking others).
6. Concurrent stress (multi-threaded churn, barrier coordination, deadlock freedom).
7. Lifecycle regression (cache hydration before callbacks, disconnect/reconnect survival, binary messages).

Strictly mocked. Zero external network calls. Zero real broker connections.
"""

import os
import sys
import json
import time
import logging
import threading
import unittest
from typing import Dict, List, Any
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.paytm_websocket import PaytmLiveBroadcast


class BasePaytmCallbackTestCase(unittest.TestCase):
    """Hermetic test fixture isolating PaytmLiveBroadcast instance without real sockets."""

    def setUp(self):
        PaytmLiveBroadcast._instance = None
        self.pb = PaytmLiveBroadcast(stale_timeout=5.0)

    def tearDown(self):
        try:
            self.pb.disconnect()
        finally:
            self.pb.callbacks.clear()
            PaytmLiveBroadcast._instance = None


# ═════════════════════════════════════════════════════════════════════════════
# 1. Callback Registration
# ═════════════════════════════════════════════════════════════════════════════

class TestCallbackRegistration(BasePaytmCallbackTestCase):
    """Tests covering add_callback() behavior and idempotency."""

    def test_01_add_callback_registers_successfully(self):
        """1.1 add_callback() registers a callback in the collection."""
        def sample_cb(data):
            pass

        self.pb.add_callback(sample_cb)
        self.assertEqual(len(self.pb.callbacks), 1)
        self.assertIn(sample_cb, self.pb.callbacks)

    def test_02_add_callback_idempotency_prevents_duplicates(self):
        """1.2 Repeated registration of the identical callback does not create duplicates."""
        def sample_cb(data):
            pass

        self.pb.add_callback(sample_cb)
        self.pb.add_callback(sample_cb)
        self.pb.add_callback(sample_cb)

        self.assertEqual(len(self.pb.callbacks), 1, "Duplicate callback entries must be prevented")

    def test_03_callback_invocation_order_preserves_registration_order(self):
        """1.3 Callbacks are invoked strictly in the order they were registered."""
        order_received = []

        def cb_alpha(data):
            order_received.append("alpha")

        def cb_beta(data):
            order_received.append("beta")

        def cb_gamma(data):
            order_received.append("gamma")

        self.pb.add_callback(cb_alpha)
        self.pb.add_callback(cb_beta)
        self.pb.add_callback(cb_gamma)

        msg = json.dumps({"data": [{"security_id": "2885", "last_price": 2900.0}]})
        self.pb._on_message(None, msg)

        self.assertEqual(order_received, ["alpha", "beta", "gamma"])

    def test_04_adding_different_callbacks_preserves_existing(self):
        """1.4 Registering different distinct callbacks preserves all of them."""
        received = []

        def cb1(d):
            received.append(1)

        def cb2(d):
            received.append(2)

        self.pb.add_callback(cb1)
        self.pb.add_callback(cb2)

        self.assertEqual(len(self.pb.callbacks), 2)
        msg = json.dumps({"data": []})
        self.pb._on_message(None, msg)
        self.assertEqual(received, [1, 2])


# ═════════════════════════════════════════════════════════════════════════════
# 2. Callback Removal
# ═════════════════════════════════════════════════════════════════════════════

class TestCallbackRemoval(BasePaytmCallbackTestCase):
    """Tests covering remove_callback() safety, absent safety, and isolation."""

    def test_05_remove_callback_removes_requested(self):
        """2.1 remove_callback() safely removes the specified callback."""
        def cb(d):
            pass

        self.pb.add_callback(cb)
        self.assertIn(cb, self.pb.callbacks)

        self.pb.remove_callback(cb)
        self.assertNotIn(cb, self.pb.callbacks)
        self.assertEqual(len(self.pb.callbacks), 0)

    def test_06_remove_absent_callback_is_harmless(self):
        """2.2 Removing a callback that was never added is a harmless no-op."""
        def unadded_cb(d):
            pass

        self.assertEqual(len(self.pb.callbacks), 0)
        # Must not raise KeyError or ValueError
        self.pb.remove_callback(unadded_cb)
        self.assertEqual(len(self.pb.callbacks), 0)

    def test_07_repeated_removal_is_safe(self):
        """2.3 Repeatedly calling remove_callback() on the same callback is safe."""
        def cb(d):
            pass

        self.pb.add_callback(cb)
        self.pb.remove_callback(cb)
        self.pb.remove_callback(cb)
        self.pb.remove_callback(cb)
        self.assertEqual(len(self.pb.callbacks), 0)

    def test_08_removing_one_callback_preserves_others(self):
        """2.4 Removing one callback does not remove or disturb other registered callbacks."""
        called = []

        def cb1(d):
            called.append(1)

        def cb2(d):
            called.append(2)

        def cb3(d):
            called.append(3)

        self.pb.add_callback(cb1)
        self.pb.add_callback(cb2)
        self.pb.add_callback(cb3)

        self.pb.remove_callback(cb2)
        self.assertEqual(self.pb.callbacks, [cb1, cb3])

        msg = json.dumps({"data": []})
        self.pb._on_message(None, msg)
        self.assertEqual(called, [1, 3])


# ═════════════════════════════════════════════════════════════════════════════
# 3. Snapshot Dispatch Semantics
# ═════════════════════════════════════════════════════════════════════════════

class TestSnapshotDispatch(BasePaytmCallbackTestCase):
    """Tests verifying snapshot creation under lock and off-lock callback execution."""

    def test_09_snapshot_taken_under_lock(self):
        """3.1 Snapshot extraction acquires and releases self._lock."""
        lock_acquired = False
        real_lock = threading.Lock()

        class SpyLock:
            def __enter__(self):
                nonlocal lock_acquired
                lock_acquired = True
                return real_lock.__enter__()

            def __exit__(self, *args):
                return real_lock.__exit__(*args)

            def acquire(self, *args, **kwargs):
                return real_lock.acquire(*args, **kwargs)

            def release(self, *args, **kwargs):
                return real_lock.release(*args, **kwargs)

            def locked(self):
                return real_lock.locked()

        orig_lock = self.pb._lock
        self.pb._lock = SpyLock()
        try:
            self.pb._on_message(None, json.dumps({"data": []}))
        finally:
            self.pb._lock = orig_lock

        self.assertTrue(lock_acquired, "_on_message must acquire _lock to snapshot callbacks")

    def test_10_callback_execution_occurs_after_releasing_lock(self):
        """3.2 Callback execution occurs after releasing self._lock."""
        lock_state_in_callback = []

        def probe_lock(d):
            lock_state_in_callback.append(self.pb._lock.locked())

        self.pb.add_callback(probe_lock)
        self.pb._on_message(None, json.dumps({"data": []}))

        self.assertEqual(lock_state_in_callback, [False], "_lock must NOT be held during callback execution")

    def test_11_callback_collection_changes_during_dispatch_do_not_raise_mutation_error(self):
        """3.3 Mutating the callback list during message dispatch does not raise collection error."""
        dispatch_ran = []

        def mutator_cb(d):
            # Mutate while iterating snapshot
            self.pb.add_callback(lambda x: None)
            self.pb.remove_callback(mutator_cb)
            dispatch_ran.append(True)

        self.pb.add_callback(mutator_cb)

        # Must run cleanly without RuntimeError: list changed size during iteration
        msg = json.dumps({"data": [{"security_id": "1333", "last_price": 1400.0}]})
        self.pb._on_message(None, msg)
        self.assertEqual(dispatch_ran, [True])

    def test_12_callback_removed_during_dispatch_finishes_current_but_omitted_next(self):
        """3.4 A callback removed during dispatch receives the current message, but not the next."""
        cb2_calls = []

        def cb1(d):
            # cb1 removes cb2 while message 1 is in-flight
            self.pb.remove_callback(cb2)

        def cb2(d):
            cb2_calls.append(d["data"][0]["seq"])

        self.pb.add_callback(cb1)
        self.pb.add_callback(cb2)

        # Message 1: cb2 was in snapshot 1, so it receives message 1
        msg1 = json.dumps({"data": [{"seq": 1}]})
        self.pb._on_message(None, msg1)
        self.assertEqual(cb2_calls, [1], "cb2 should finish current snapshot dispatch")

        # Message 2: cb2 is removed, so it must not receive message 2
        msg2 = json.dumps({"data": [{"seq": 2}]})
        self.pb._on_message(None, msg2)
        self.assertEqual(cb2_calls, [1], "cb2 must not receive subsequent messages after removal")

    def test_13_callback_added_during_dispatch_receives_only_subsequent_messages(self):
        """3.5 A callback registered during dispatch is not in the active snapshot and starts on message 2."""
        cb_new_calls = []

        def cb_new(d):
            cb_new_calls.append(d["data"][0]["seq"])

        def cb_initiator(d):
            # Register cb_new during dispatch of message 1
            self.pb.add_callback(cb_new)

        self.pb.add_callback(cb_initiator)

        # Message 1
        msg1 = json.dumps({"data": [{"seq": 1}]})
        self.pb._on_message(None, msg1)
        self.assertEqual(cb_new_calls, [], "Newly added callback must not be invoked for current message")

        # Message 2
        msg2 = json.dumps({"data": [{"seq": 2}]})
        self.pb._on_message(None, msg2)
        self.assertEqual(cb_new_calls, [2], "Newly added callback must receive subsequent message")


# ═════════════════════════════════════════════════════════════════════════════
# 4. Re-entrancy
# ═════════════════════════════════════════════════════════════════════════════

class TestReentrancy(BasePaytmCallbackTestCase):
    """Tests verifying re-entrant callback registration and removal without deadlocks."""

    def test_14_callback_removes_itself_without_deadlock(self):
        """4.1 A callback can safely remove itself during dispatch without deadlocking."""
        called_count = 0

        def self_removing_cb(d):
            nonlocal called_count
            called_count += 1
            self.pb.remove_callback(self_removing_cb)

        self.pb.add_callback(self_removing_cb)

        msg = json.dumps({"data": []})
        self.pb._on_message(None, msg)
        self.assertEqual(called_count, 1)
        self.assertNotIn(self_removing_cb, self.pb.callbacks)

        # Second message should not invoke it
        self.pb._on_message(None, msg)
        self.assertEqual(called_count, 1)

    def test_15_callback_removes_another_callback_safely(self):
        """4.2 A callback can safely remove multiple other callbacks during dispatch."""
        target_called = []

        def target_a(d):
            target_called.append("a")

        def target_b(d):
            target_called.append("b")

        def remover_cb(d):
            self.pb.remove_callback(target_a)
            self.pb.remove_callback(target_b)

        # Order: remover, target_a, target_b
        self.pb.add_callback(remover_cb)
        self.pb.add_callback(target_a)
        self.pb.add_callback(target_b)

        # In current message, all were in snapshot
        self.pb._on_message(None, json.dumps({"data": []}))
        self.assertEqual(target_called, ["a", "b"])

        # In next message, both target_a and target_b are absent
        target_called.clear()
        self.pb._on_message(None, json.dumps({"data": []}))
        self.assertEqual(target_called, [])
        self.assertEqual(self.pb.callbacks, [remover_cb])

    def test_16_callback_registers_another_callback_safely(self):
        """4.3 A callback can safely register another callback during dispatch."""
        def secondary_cb(d):
            pass

        def primary_cb(d):
            self.pb.add_callback(secondary_cb)

        self.pb.add_callback(primary_cb)
        self.pb._on_message(None, json.dumps({"data": []}))

        self.assertEqual(self.pb.callbacks, [primary_cb, secondary_cb])

    def test_17_reentrant_snapshot_semantics_verified(self):
        """4.4 Complex re-entrant addition and self-removal in one turn executes cleanly."""
        execution_trace = []

        def dynamic_cb(d):
            execution_trace.append("dynamic")

        def complex_cb(d):
            execution_trace.append("complex_entry")
            self.pb.remove_callback(complex_cb)
            self.pb.add_callback(dynamic_cb)
            execution_trace.append("complex_exit")

        self.pb.add_callback(complex_cb)

        # Message 1
        self.pb._on_message(None, json.dumps({"data": []}))
        self.assertEqual(execution_trace, ["complex_entry", "complex_exit"])
        self.assertEqual(self.pb.callbacks, [dynamic_cb])

        # Message 2
        self.pb._on_message(None, json.dumps({"data": []}))
        self.assertEqual(execution_trace, ["complex_entry", "complex_exit", "dynamic"])


# ═════════════════════════════════════════════════════════════════════════════
# 5. Exception Isolation
# ═════════════════════════════════════════════════════════════════════════════

class TestExceptionIsolation(BasePaytmCallbackTestCase):
    """Tests verifying errors in individual callbacks do not disrupt others or leak secrets."""

    def test_18_callback_exception_does_not_block_remaining_callbacks(self):
        """5.1 An exception in one callback does not prevent subsequent callbacks from receiving the tick."""
        received = []

        def failing_cb_1(d):
            raise RuntimeError("Consumer database connection lost")

        def healthy_cb_2(d):
            received.append("healthy_2")

        def failing_cb_3(d):
            raise ValueError("Invalid format in consumer")

        def healthy_cb_4(d):
            received.append("healthy_4")

        self.pb.add_callback(failing_cb_1)
        self.pb.add_callback(healthy_cb_2)
        self.pb.add_callback(failing_cb_3)
        self.pb.add_callback(healthy_cb_4)

        msg = json.dumps({"data": [{"security_id": "2885", "last_price": 2910.0}]})
        self.pb._on_message(None, msg)

        self.assertEqual(received, ["healthy_2", "healthy_4"])

    def test_19_error_logging_without_credential_leak(self):
        """5.2 Callback exception is logged to error stream without leaking credentials."""
        secret_token = "SECRET_PAYTM_TOKEN_9999"

        def leaky_failing_cb(d):
            # Callback error message
            raise Exception("Failure in processing event")

        self.pb.set_token(secret_token)
        self.pb.add_callback(leaky_failing_cb)

        with self.assertLogs("PaytmWebSocket", level="ERROR") as log_capture:
            self.pb._on_message(None, json.dumps({"data": []}))

        self.assertTrue(any("Error in WebSocket callback" in r for r in log_capture.output))
        for record in log_capture.output:
            self.assertNotIn(secret_token, record, "Secret token leaked in error log")

    def test_20_malformed_json_and_byte_payloads_handled_safely(self):
        """5.3 Malformed JSON and undecodable payloads are handled safely without crashing."""
        called = []

        def cb(d):
            called.append(d)

        self.pb.add_callback(cb)

        # Malformed JSON string
        self.pb._on_message(None, "{not-a-valid-json}")
        self.assertEqual(called, [], "Malformed JSON must be ignored safely")

        # Non-JSON bytes
        self.pb._on_message(None, b"\xff\xfe\xfd")
        self.assertEqual(called, [], "Undecodable bytes must not crash _on_message")


# ═════════════════════════════════════════════════════════════════════════════
# 6. Concurrent Stress
# ═════════════════════════════════════════════════════════════════════════════

class TestConcurrentStress(BasePaytmCallbackTestCase):
    """Stress tests verifying absence of race conditions and deadlocks under concurrent access."""

    def test_21_concurrent_add_remove_during_continuous_dispatch(self):
        """6.1 Continuous add/remove churn alongside continuous dispatch raises zero collection errors."""
        persistent_calls = []
        stop_event = threading.Event()
        churn_errors = []

        def persistent_cb(d):
            persistent_calls.append(d["data"][0]["seq"])

        self.pb.add_callback(persistent_cb)

        def churn_worker(worker_id):
            try:
                for i in range(100):
                    if stop_event.is_set():
                        break
                    dummy_cb = lambda d: None
                    self.pb.add_callback(dummy_cb)
                    time.sleep(0.0001)
                    self.pb.remove_callback(dummy_cb)
            except Exception as e:
                churn_errors.append((worker_id, e))

        threads = [threading.Thread(target=churn_worker, args=(i,), daemon=True) for i in range(3)]
        for t in threads:
            t.start()

        try:
            for seq in range(60):
                msg = json.dumps({"data": [{"seq": seq, "security_id": "2885", "last_price": 2900.0}]})
                self.pb._on_message(None, msg)
                time.sleep(0.0002)
        finally:
            stop_event.set()
            for t in threads:
                t.join(timeout=1.0)

        self.assertEqual(churn_errors, [], f"Churn thread errors: {churn_errors}")
        self.assertEqual(len(persistent_calls), 60, f"Expected 60 messages, got {len(persistent_calls)}")
        # Only persistent_cb remains
        self.assertEqual(self.pb.callbacks, [persistent_cb])

    def test_22_barrier_synchronized_dispatch_and_removal(self):
        """6.2 Barrier synchronization guarantees removed callback finishes current dispatch and stops."""
        barrier = threading.Barrier(2)
        started_event = threading.Event()
        target_called_sequences = []

        def slow_cb(d):
            # Signal that dispatch has started and snapshot is taken
            started_event.set()
            # Wait for remover thread to call remove_callback
            try:
                barrier.wait(timeout=2.0)
            except threading.BrokenBarrierError:
                pass

        def target_cb(d):
            target_called_sequences.append(d["data"][0]["seq"])

        self.pb.add_callback(slow_cb)
        self.pb.add_callback(target_cb)

        remover_error = []

        def remover_thread_fn():
            try:
                # Wait until slow_cb is actively running
                self.assertTrue(started_event.wait(timeout=1.0))
                # Remove target_cb while message 1 dispatch is in progress
                self.pb.remove_callback(target_cb)
                barrier.wait(timeout=2.0)
            except Exception as e:
                remover_error.append(e)

        remover_t = threading.Thread(target=remover_thread_fn, daemon=True)
        remover_t.start()

        # Message 1
        msg1 = json.dumps({"data": [{"seq": 1}]})
        self.pb._on_message(None, msg1)
        remover_t.join(timeout=2.0)

        self.assertEqual(remover_error, [])
        # In message 1, target_cb was in snapshot, so it executed
        self.assertEqual(target_called_sequences, [1])

        # Message 2
        msg2 = json.dumps({"data": [{"seq": 2}]})
        self.pb._on_message(None, msg2)
        # target_cb must not receive message 2
        self.assertEqual(target_called_sequences, [1])

    def test_23_multi_threaded_dispatchers_and_listeners(self):
        """6.3 Multi-threaded message dispatch alongside multi-threaded listener modifications."""
        persistent_count = 0
        counter_lock = threading.Lock()
        stop_event = threading.Event()
        errors = []

        def persistent_cb(d):
            nonlocal persistent_count
            with counter_lock:
                persistent_count += 1

        self.pb.add_callback(persistent_cb)

        def dispatcher_worker(d_id):
            try:
                for i in range(50):
                    if stop_event.is_set():
                        break
                    msg = json.dumps({"data": [{"seq": i, "security_id": "2885"}]})
                    self.pb._on_message(None, msg)
                    time.sleep(0.0001)
            except Exception as e:
                errors.append((f"dispatcher_{d_id}", e))

        def listener_worker(l_id):
            try:
                for i in range(50):
                    if stop_event.is_set():
                        break
                    cb = lambda d: None
                    self.pb.add_callback(cb)
                    self.pb.remove_callback(cb)
                    time.sleep(0.0001)
            except Exception as e:
                errors.append((f"listener_{l_id}", e))

        threads = [
            threading.Thread(target=dispatcher_worker, args=(1,), daemon=True),
            threading.Thread(target=dispatcher_worker, args=(2,), daemon=True),
            threading.Thread(target=listener_worker, args=(1,), daemon=True),
            threading.Thread(target=listener_worker, args=(2,), daemon=True),
        ]

        for t in threads:
            t.start()

        for t in threads:
            t.join(timeout=3.0)

        self.assertEqual(errors, [])
        self.assertEqual(persistent_count, 100)
        self.assertEqual(self.pb.callbacks, [persistent_cb])

    def test_24_deterministic_invocation_counts_under_concurrency(self):
        """6.4 Invocation counts match exact messages delivered during callback registration window."""
        received_seqs = []

        def monitored_cb(d):
            received_seqs.append(d["data"][0]["seq"])

        # Dispatch 5 messages prior to registration
        for i in range(5):
            self.pb._on_message(None, json.dumps({"data": [{"seq": i}]}))

        # Register
        self.pb.add_callback(monitored_cb)

        # Dispatch 10 messages while registered
        for i in range(5, 15):
            self.pb._on_message(None, json.dumps({"data": [{"seq": i}]}))

        # Unregister
        self.pb.remove_callback(monitored_cb)

        # Dispatch 5 messages after unregistration
        for i in range(15, 20):
            self.pb._on_message(None, json.dumps({"data": [{"seq": i}]}))

        self.assertEqual(received_seqs, list(range(5, 15)))


# ═════════════════════════════════════════════════════════════════════════════
# 7. Lifecycle Regression
# ═════════════════════════════════════════════════════════════════════════════

class TestLifecycleRegression(BasePaytmCallbackTestCase):
    """Tests verifying callback behavior across disconnect/reconnect and cache hydration."""

    def test_25_callbacks_survive_disconnect_and_reconnect(self):
        """7.1 Registered callbacks remain active and functional across disconnect calls."""
        received = []

        def callback(d):
            received.append(d["data"][0]["security_id"])

        self.pb.add_callback(callback)
        self.assertEqual(len(self.pb.callbacks), 1)

        # Disconnect
        self.pb.disconnect()
        self.assertFalse(self.pb.is_connected())
        self.assertEqual(len(self.pb.callbacks), 1, "Callbacks must not be cleared on socket disconnect")

        # Simulate re-connection message arriving
        self.pb._connected = True
        msg = json.dumps({"data": [{"security_id": "11536", "last_price": 3800.0}]})
        self.pb._on_message(None, msg)

        self.assertEqual(received, ["11536"])

    def test_26_tick_and_vol_cache_updated_before_callback_dispatch(self):
        """7.2 Underlying tick_cache and vol_cache are updated prior to callback execution."""
        cached_ltp_in_callback = None
        cached_vol_in_callback = None

        def inspect_cache(d):
            nonlocal cached_ltp_in_callback, cached_vol_in_callback
            cached_ltp_in_callback = self.pb.get_cached_ltp("2885")
            cached_vol_in_callback = self.pb.get_cached_vol("2885")

        self.pb.add_callback(inspect_cache)

        msg = json.dumps({"data": [{"security_id": "2885", "last_price": 2950.25, "volume": 50000}]})
        self.pb._on_message(None, msg)

        self.assertEqual(cached_ltp_in_callback, 2950.25)
        self.assertEqual(cached_vol_in_callback, 50000)

    def test_27_binary_utf8_messages_processed_consistently(self):
        """7.3 Byte-encoded UTF-8 messages are decoded and dispatched identically to string messages."""
        received_data = []

        def cb(d):
            received_data.append(d["data"][0]["security_id"])

        self.pb.add_callback(cb)

        # Pass bytes instead of str
        byte_msg = json.dumps({"data": [{"security_id": "1594", "last_price": 1600.0}]}).encode("utf-8")
        self.pb._on_message(None, byte_msg)

        self.assertEqual(received_data, ["1594"])
        self.assertEqual(self.pb.get_cached_ltp("1594"), 1600.0)


if __name__ == "__main__":
    unittest.main()

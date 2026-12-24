"""
tests/test_freshness_telemetry_worker.py
========================================
Permanent automated unit test suite for FreshnessTelemetryWorker.
Validates constructor safety, subscription ownership via MarketBroadcaster ref counts,
Stream A raw ingress packet callback, Stream B 1-Hz periodic cache evaluation,
bounded queue overflow protection, dedicated SQLite WAL batch writer, health state machine,
graceful idempotent shutdown, and fail-closed negative safety contracts.

Step: PH4C-T2B2E4-P4-R2B
Implementation Under Test: ops/monitoring/freshness_telemetry_worker.py
"""

import asyncio
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, AsyncMock, patch

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from ops.monitoring.freshness_telemetry_worker import (
    FreshnessTelemetryWorker,
    DEFAULT_20_BASKET,
    CLIENT_ID_TELEMETRY,
    PROVISIONAL_MAX_OBS_AGE_SECONDS,
    PROVISIONAL_MAX_EXCH_AGE_SECONDS,
)


def run_async(coro):
    """Executes an async coroutine synchronously inside standard test methods."""
    return asyncio.run(coro)


class TestConstructorAndSafety(unittest.TestCase):
    """Phase 1: Validates constructor safety, dependency injection, and path restrictions."""

    def setUp(self):
        self.mock_broadcaster = MagicMock()
        self.mock_ws = MagicMock()

    def test_constructor_creates_no_sqlite_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            test_db = os.path.join(tmpdir, "no_create.db")
            worker = FreshnessTelemetryWorker(
                broadcaster=self.mock_broadcaster,
                ws_broadcast=self.mock_ws,
                db_path=test_db,
            )
            self.assertFalse(os.path.exists(test_db), "Constructor must not create SQLite file on init.")
            self.assertEqual(worker.state, "STOPPED")

    def test_constructor_starts_no_threads(self):
        threads_before = threading.enumerate()
        worker = FreshnessTelemetryWorker(
            broadcaster=self.mock_broadcaster,
            ws_broadcast=self.mock_ws,
            db_path="/tmp/test_threads.db",
        )
        threads_after = threading.enumerate()
        self.assertEqual(len(threads_before), len(threads_after), "Constructor must not spawn background threads.")
        self.assertIsNone(worker._sampler_thread)
        self.assertIsNone(worker._writer_thread)

    def test_constructor_no_websocket_or_auth_calls(self):
        worker = FreshnessTelemetryWorker(
            broadcaster=self.mock_broadcaster,
            ws_broadcast=self.mock_ws,
            db_path="/tmp/test_no_ws.db",
        )
        self.assertEqual(self.mock_ws.connect.call_count, 0)
        self.assertEqual(self.mock_ws.add_callback.call_count, 0)
        self.assertEqual(self.mock_broadcaster.register_client.call_count, 0)

    def test_dependency_injection_respected(self):
        worker = FreshnessTelemetryWorker(
            broadcaster=self.mock_broadcaster,
            ws_broadcast=self.mock_ws,
            db_path="/tmp/test_di.db",
        )
        self.assertIs(worker.broadcaster, self.mock_broadcaster)
        self.assertIs(worker.ws_broadcast, self.mock_ws)

    def test_radar_db_path_strictly_rejected(self):
        forbidden_paths = [
            "data/radar.db",
            "/var/www/rahuul_radar/data/radar.db",
            "/tmp/radar.db",
            "./radar.db",
        ]
        for bad_path in forbidden_paths:
            with self.subTest(path=bad_path):
                with self.assertRaises(ValueError):
                    FreshnessTelemetryWorker(
                        broadcaster=self.mock_broadcaster,
                        ws_broadcast=self.mock_ws,
                        db_path=bad_path,
                    )

    def test_temporary_telemetry_db_path_supported(self):
        with tempfile.NamedTemporaryFile(suffix="_staging_telemetry.db") as tf:
            worker = FreshnessTelemetryWorker(
                broadcaster=self.mock_broadcaster,
                ws_broadcast=self.mock_ws,
                db_path=tf.name,
            )
            self.assertEqual(worker.db_path, os.path.abspath(tf.name))

    def test_default_basket_contains_20_unique_instruments(self):
        self.assertEqual(len(DEFAULT_20_BASKET), 20)
        symbols = [item["symbol"] for item in DEFAULT_20_BASKET]
        sec_ids = [item["security_id"] for item in DEFAULT_20_BASKET]
        self.assertEqual(len(set(symbols)), 20, "All 20 symbols must be unique.")
        self.assertEqual(len(set(sec_ids)), 20, "All 20 security IDs must be unique.")

    def test_basket_contains_10_liquid_and_10_midcap(self):
        liquid = [item for item in DEFAULT_20_BASKET if item.get("tier") == "LIQUID"]
        midcap = [item for item in DEFAULT_20_BASKET if item.get("tier") == "MIDCAP"]
        self.assertEqual(len(liquid), 10, "Must contain exactly 10 LIQUID instruments.")
        self.assertEqual(len(midcap), 10, "Must contain exactly 10 MIDCAP instruments.")

    def test_custom_basket_supported(self):
        custom = [
            {"symbol": "CUSTOM1", "security_id": "90001", "tier": "LIQUID"},
            {"symbol": "CUSTOM2", "security_id": "90002", "tier": "MIDCAP"},
        ]
        worker = FreshnessTelemetryWorker(
            broadcaster=self.mock_broadcaster,
            ws_broadcast=self.mock_ws,
            basket=custom,
            db_path="/tmp/custom_telemetry.db",
        )
        self.assertEqual(len(worker._basket), 2)
        self.assertEqual(worker._basket_symbols, ["CUSTOM1", "CUSTOM2"])
        self.assertIn("90001", worker._sec_to_info)


class TestSubscriptionOwnership(unittest.TestCase):
    """Phase 2: Validates MarketBroadcaster reference counting integration."""

    def setUp(self):
        self.mock_broadcaster = MagicMock()
        self.mock_broadcaster.register_client = AsyncMock(return_value=asyncio.Queue())
        self.mock_broadcaster.subscribe_topics = AsyncMock(return_value=["RELIANCE", "TCS"])
        self.mock_broadcaster.unregister_client = AsyncMock()

        self.mock_ws = MagicMock()
        self.mock_ws.add_callback = MagicMock()
        self.mock_ws.remove_callback = MagicMock()
        self.mock_ws.is_connected = MagicMock(return_value=True)

        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "sub_test.db")

        self.worker = FreshnessTelemetryWorker(
            broadcaster=self.mock_broadcaster,
            ws_broadcast=self.mock_ws,
            db_path=self.db_path,
            sampling_interval_sec=0.1,
        )

    def tearDown(self):
        run_async(self.worker.stop())
        self.tmpdir.cleanup()

    def test_start_uses_market_broadcaster_reference_counting(self):
        async def _test():
            started = await self.worker.start()
            self.assertTrue(started)
            self.mock_broadcaster.register_client.assert_awaited_once_with(CLIENT_ID_TELEMETRY)
            self.mock_broadcaster.subscribe_topics.assert_awaited_once_with(
                CLIENT_ID_TELEMETRY,
                self.worker._basket_symbols,
            )
            self.mock_ws.add_callback.assert_called_once_with(self.worker._on_raw_packet_callback)
            # Must NEVER directly call ws_broadcast subscribe or unsubscribe
            self.assertEqual(self.mock_ws.subscribe.call_count, 0)
            self.assertEqual(self.mock_ws.unsubscribe.call_count, 0)
        run_async(_test())

    def test_startup_idempotency_prevents_duplicate_callbacks(self):
        async def _test():
            res1 = await self.worker.start()
            res2 = await self.worker.start()
            self.assertTrue(res1)
            self.assertTrue(res2)
            self.assertEqual(self.mock_broadcaster.register_client.await_count, 1)
            self.assertEqual(self.mock_broadcaster.subscribe_topics.await_count, 1)
            self.assertEqual(self.mock_ws.add_callback.call_count, 1)
        run_async(_test())

    def test_partial_startup_failure_releases_acquired_client(self):
        async def _test():
            self.mock_broadcaster.subscribe_topics = AsyncMock(side_effect=RuntimeError("Subscribe rejected"))
            res = await self.worker.start()
            self.assertFalse(res)
            self.assertEqual(self.worker.state, "FAILED")
            # Must cleanly unregister client to prevent leaked subscriptions
            self.mock_broadcaster.unregister_client.assert_awaited_once_with(CLIENT_ID_TELEMETRY)
            self.assertEqual(self.mock_ws.add_callback.call_count, 0)
        run_async(_test())

    def test_shutdown_unregisters_telemetry_client_only(self):
        async def _test():
            await self.worker.start()
            await self.worker.stop()
            self.mock_broadcaster.unregister_client.assert_awaited_once_with(CLIENT_ID_TELEMETRY)
            self.mock_ws.remove_callback.assert_called_once_with(self.worker._on_raw_packet_callback)
            # Never disconnect the WebSocket itself or stop MarketBroadcaster
            self.assertEqual(self.mock_ws.disconnect.call_count, 0)
            self.assertEqual(self.mock_broadcaster.stop.call_count, 0)
        run_async(_test())


class TestStreamACallback(unittest.TestCase):
    """Phase 3: Validates raw ingress packet handling via add_callback hook."""

    def setUp(self):
        self.mock_broadcaster = MagicMock()
        self.mock_ws = MagicMock()
        self.mock_ws.reconnect_count = 2

        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "stream_a.db")

        self.worker = FreshnessTelemetryWorker(
            broadcaster=self.mock_broadcaster,
            ws_broadcast=self.mock_ws,
            db_path=self.db_path,
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_stream_a_enqueues_valid_raw_packet(self):
        payload = {
            "data": [
                {
                    "security_id": "2885",  # RELIANCE
                    "last_price": 2500.75,
                    "exchange_timestamp": "1732456789",
                }
            ]
        }
        self.worker._on_raw_packet_callback(payload)
        self.assertEqual(self.worker._queue.qsize(), 1)
        record = self.worker._queue.get_nowait()

        self.assertEqual(record["table"], "raw_packet_events")
        self.assertEqual(record["symbol"], "RELIANCE")
        self.assertEqual(record["security_id"], "2885")
        self.assertEqual(record["basket_tier"], "LIQUID")
        self.assertEqual(record["packet_price"], 2500.75)
        self.assertEqual(record["exchange_timestamp"], "1732456789")
        self.assertEqual(record["reconnect_generation"], 2)
        self.assertEqual(record["is_missing_exchange_ts"], 0)
        self.assertIsNotNone(record["callback_observed_utc"])
        self.assertIsNotNone(record["callback_observed_mono"])

    def test_stream_a_missing_exchange_ts_logged_as_null(self):
        payload = {
            "data": [
                {
                    "security_id": "11536",  # TCS
                    "last_price": 4100.0,
                    # exchange_timestamp omitted
                }
            ]
        }
        self.worker._on_raw_packet_callback(payload)
        record = self.worker._queue.get_nowait()
        self.assertIsNone(record["exchange_timestamp"], "Missing timestamp must remain None/NULL, never zero.")
        self.assertEqual(record["is_missing_exchange_ts"], 1)

    def test_stream_a_disallows_uninitialized_epoch_offset(self):
        payload = {
            "data": [
                {
                    "security_id": "2885",
                    "last_price": 2500.0,
                    "exchange_timestamp": 315532800,  # Uninitialized Paytm epoch offset
                }
            ]
        }
        self.worker._on_raw_packet_callback(payload)
        record = self.worker._queue.get_nowait()
        self.assertIsNone(record["exchange_timestamp"], "Offset 315532800 must be rejected as uninitialized.")
        self.assertEqual(record["is_missing_exchange_ts"], 1)

    def test_stream_a_inter_tick_interval_calculation(self):
        # First tick has no prior monotonic reference -> interval is None
        self.worker._on_raw_packet_callback({
            "data": [{"security_id": "1333", "last_price": 1600.0}]
        })
        rec1 = self.worker._queue.get_nowait()
        self.assertIsNone(rec1["inter_tick_interval_sec"])

        time.sleep(0.02)
        # Second tick for same symbol calculates monotonic delta
        self.worker._on_raw_packet_callback({
            "data": [{"security_id": "1333", "last_price": 1600.5}]
        })
        rec2 = self.worker._queue.get_nowait()
        self.assertIsNotNone(rec2["inter_tick_interval_sec"])
        self.assertGreater(rec2["inter_tick_interval_sec"], 0.01)

    def test_stream_a_ignores_unrelated_symbols(self):
        payload = {
            "data": [
                {"security_id": "99999", "last_price": 100.0}  # Not in 20 basket
            ]
        }
        self.worker._on_raw_packet_callback(payload)
        self.assertEqual(self.worker._queue.qsize(), 0)

    def test_stream_a_queue_overflow_counter(self):
        small_queue_worker = FreshnessTelemetryWorker(
            broadcaster=self.mock_broadcaster,
            ws_broadcast=self.mock_ws,
            db_path=self.db_path,
            queue_maxsize=2,
        )
        packet = {"data": [{"security_id": "2885", "last_price": 2500.0}]}
        small_queue_worker._on_raw_packet_callback(packet)
        small_queue_worker._on_raw_packet_callback(packet)
        self.assertEqual(small_queue_worker._queue.qsize(), 2)
        self.assertEqual(small_queue_worker._queue_overflow_drops, 0)

        # Third packet overflows queue non-blockingly
        small_queue_worker._on_raw_packet_callback(packet)
        self.assertEqual(small_queue_worker._queue_overflow_drops, 1)

    def test_stream_a_swallows_callback_exceptions(self):
        # Malformed packet structure does not raise or bubble
        malformed = {"data": "not_a_list"}
        try:
            self.worker._on_raw_packet_callback(malformed)
        except Exception:
            self.fail("Callback must swallow internal exceptions and never bubble.")


class TestStreamBSampler(unittest.TestCase):
    """Phase 4: Validates periodic 1.0-Hz independent cache evaluation."""

    def setUp(self):
        self.mock_broadcaster = MagicMock()
        self.mock_ws = MagicMock()
        self.mock_ws.is_connected = MagicMock(return_value=True)
        self.mock_ws.reconnect_count = 0

        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "stream_b.db")

        self.worker = FreshnessTelemetryWorker(
            broadcaster=self.mock_broadcaster,
            ws_broadcast=self.mock_ws,
            db_path=self.db_path,
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_stream_b_samples_every_configured_symbol_independently(self):
        self.mock_ws.get_cached_tick_metadata = MagicMock(return_value=None)
        self.worker._sample_cache_once()
        self.assertEqual(self.worker._queue.qsize(), 20, "Must enqueue exactly one sample per configured symbol.")

    def test_stream_b_valid_cached_metadata_evaluates_fresh(self):
        now_mono = time.monotonic()
        now_utc_ts = int(time.time()) - 1
        self.mock_ws.get_cached_tick_metadata = MagicMock(return_value={
            "security_id": "2885",
            "price": 2510.0,
            "source": "PAYTM_WEBSOCKET",
            "exchange_timestamp": str(now_utc_ts),
            "received_monotonic": now_mono - 0.5,
        })
        self.worker._sample_cache_once()

        # Find RELIANCE sample
        found = False
        while not self.worker._queue.empty():
            item = self.worker._queue.get_nowait()
            if item["symbol"] == "RELIANCE":
                found = True
                self.assertEqual(item["cached_price"], 2510.0)
                self.assertIsNotNone(item["delta_obs_seconds"])
                self.assertLess(item["delta_obs_seconds"], 2.0)
                self.assertEqual(item["is_stale_provisional"], 0)
                self.assertEqual(item["is_missing_metadata"], 0)
                self.assertEqual(item["ws_connected"], 1)
        self.assertTrue(found)

    def test_stream_b_missing_metadata_flags_fail_closed_stale(self):
        self.mock_ws.get_cached_tick_metadata = MagicMock(return_value=None)
        self.worker._sample_cache_once()
        item = self.worker._queue.get_nowait()
        self.assertEqual(item["is_missing_metadata"], 1)
        self.assertIsNone(item["cached_price"])
        self.assertIsNone(item["delta_obs_seconds"])
        self.assertEqual(item["is_stale_provisional"], 1, "Missing metadata must be fail-closed stale.")

    def test_stream_b_disconnected_websocket_flags_stale(self):
        self.mock_ws.is_connected.return_value = False
        self.mock_ws.get_cached_tick_metadata.return_value = {
            "security_id": "2885",
            "price": 2500.0,
            "received_monotonic": time.monotonic() - 0.1,
        }
        self.worker._sample_cache_once()
        found_stale = False
        while not self.worker._queue.empty():
            item = self.worker._queue.get_nowait()
            if item["symbol"] == "RELIANCE":
                found_stale = True
                self.assertEqual(item["ws_connected"], 0)
                self.assertEqual(item["is_stale_provisional"], 1, "Disconnected socket must flag stale.")
        self.assertTrue(found_stale)

    def test_stream_b_reconnect_generation_and_pre_reconnect_detection(self):
        # Step 1: Baseline sample on reconnect_count = 0
        self.mock_ws.reconnect_count = 0
        self.mock_ws.get_cached_tick_metadata.return_value = {
            "security_id": "2885",
            "price": 2500.0,
            "received_monotonic": time.monotonic() - 10.0,  # Old tick from before disconnect
        }
        self.worker._sample_cache_once()
        while not self.worker._queue.empty():
            self.worker._queue.get_nowait()

        # Step 2: Connection drops and re-establishes (reconnect_count increments to 1)
        time.sleep(0.01)
        self.mock_ws.reconnect_count = 1
        # Tick metadata has NOT arrived yet on new connection; still holds pre-reconnect received_monotonic
        self.worker._sample_cache_once()

        pre_reconnect_flagged = False
        while not self.worker._queue.empty():
            item = self.worker._queue.get_nowait()
            if item["symbol"] == "RELIANCE":
                pre_reconnect_flagged = True
                self.assertEqual(item["reconnect_generation"], 1)
                self.assertEqual(item["is_pre_reconnect"], 1, "Pre-disconnect tick must be reliably flagged.")
        self.assertTrue(pre_reconnect_flagged)

    def test_stream_b_heartbeat_does_not_refresh_observation_age(self):
        # Simulates socket heartbeat pong updating last_pong_time but NOT tick_metadata_cache
        t_tick = time.monotonic() - 8.0
        self.mock_ws.get_cached_tick_metadata.return_value = {
            "security_id": "2885",
            "price": 2500.0,
            "received_monotonic": t_tick,
        }
        self.worker._sample_cache_once()
        while not self.worker._queue.empty():
            item = self.worker._queue.get_nowait()
            if item["symbol"] == "RELIANCE":
                # Age must be evaluated strictly from received_monotonic, not socket heartbeat
                self.assertGreaterEqual(item["delta_obs_seconds"], 7.9)
                self.assertEqual(item["is_stale_provisional"], 1)


class TestQueueAndDatabaseWriter(unittest.TestCase):
    """Phase 5: Validates bounded queue, SQLite WAL batch writer, and transactions."""

    def setUp(self):
        self.mock_broadcaster = MagicMock()
        self.mock_broadcaster.register_client = AsyncMock(return_value=asyncio.Queue())
        self.mock_broadcaster.subscribe_topics = AsyncMock(return_value=[])
        self.mock_broadcaster.unregister_client = AsyncMock()

        self.mock_ws = MagicMock()
        self.mock_ws.is_connected = MagicMock(return_value=True)

        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "writer_test.db")

        self.worker = FreshnessTelemetryWorker(
            broadcaster=self.mock_broadcaster,
            ws_broadcast=self.mock_ws,
            db_path=self.db_path,
            sampling_interval_sec=0.05,
        )

    def tearDown(self):
        run_async(self.worker.stop())
        self.tmpdir.cleanup()

    def test_sqlite_wal_mode_and_schema_initialized(self):
        async def _test():
            await self.worker.start()
            # The dedicated writer initializes SQLite on a background thread.
            # Poll for the committed schema rather than assuming a fixed 100 ms delay.
            deadline = time.monotonic() + 5.0
            journal_mode = None
            tables = []
            while time.monotonic() < deadline:
                if os.path.exists(self.db_path):
                    try:
                        conn = sqlite3.connect(self.db_path, timeout=0.2)
                        try:
                            cur = conn.cursor()
                            cur.execute("PRAGMA journal_mode;")
                            journal_mode = str(cur.fetchone()[0]).lower()
                            cur.execute("SELECT name FROM sqlite_master WHERE type='table';")
                            tables = [row[0] for row in cur.fetchall()]
                        finally:
                            conn.close()
                    except sqlite3.OperationalError:
                        # The writer may still be applying the initial WAL/schema transaction.
                        time.sleep(0.05)
                        continue

                    if (journal_mode == "wal"
                            and "raw_packet_events" in tables
                            and "cache_samples" in tables):
                        break
                time.sleep(0.05)

            self.assertTrue(os.path.exists(self.db_path))
            self.assertEqual(journal_mode, "wal")
            self.assertIn("raw_packet_events", tables)
            self.assertIn("cache_samples", tables)

            await self.worker.stop()
        run_async(_test())

    def test_batch_write_commits_records_cleanly(self):
        async def _test():
            await self.worker.start()

            # Push raw events
            for i in range(15):
                self.worker._on_raw_packet_callback({
                    "data": [{"security_id": "2885", "last_price": 2500.0 + i, "exchange_timestamp": "1732456789"}]
                })

            # Wait for writer batch cycle
            time.sleep(0.6)
            await self.worker.stop()

            # Inspect database content
            conn = sqlite3.connect(self.db_path)
            cur = conn.cursor()
            cur.execute("SELECT count(*) FROM raw_packet_events WHERE symbol='RELIANCE';")
            raw_cnt = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM cache_samples;")
            sample_cnt = cur.fetchone()[0]
            conn.close()

            self.assertEqual(raw_cnt, 15)
            self.assertGreater(sample_cnt, 0)
        run_async(_test())

    def test_queue_drain_on_shutdown(self):
        async def _test():
            await self.worker.start()

            # Enqueue records right before stop
            for i in range(30):
                self.worker._queue.put_nowait({
                    "table": "raw_packet_events",
                    "callback_observed_utc": datetime.now(timezone.utc).isoformat(),
                    "callback_observed_mono": time.monotonic(),
                    "enqueue_mono": time.monotonic(),
                    "symbol": "TCS",
                    "security_id": "11536",
                    "basket_tier": "LIQUID",
                    "packet_price": 4000.0,
                    "exchange_timestamp": "1732456789",
                    "inter_tick_interval_sec": 0.5,
                    "reconnect_generation": 0,
                    "is_missing_exchange_ts": 0,
                })

            # Stop worker; writer must drain remaining queue items
            await self.worker.stop()
            self.assertEqual(self.worker._queue.qsize(), 0, "Queue must be completely drained on shutdown.")

            conn = sqlite3.connect(self.db_path)
            cur = conn.cursor()
            cur.execute("SELECT count(*) FROM raw_packet_events WHERE symbol='TCS';")
            drained_cnt = cur.fetchone()[0]
            conn.close()
            self.assertEqual(drained_cnt, 30)
        run_async(_test())


class TestHealthStates(unittest.TestCase):
    """Phase 6: Validates worker health state transitions and diagnostics."""

    def setUp(self):
        self.mock_broadcaster = MagicMock()
        self.mock_broadcaster.register_client = AsyncMock(return_value=asyncio.Queue())
        self.mock_broadcaster.subscribe_topics = AsyncMock(return_value=[])
        self.mock_broadcaster.unregister_client = AsyncMock()

        self.mock_ws = MagicMock()
        self.mock_ws.is_connected = MagicMock(return_value=True)

        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "health_test.db")

        self.worker = FreshnessTelemetryWorker(
            broadcaster=self.mock_broadcaster,
            ws_broadcast=self.mock_ws,
            db_path=self.db_path,
        )

    def tearDown(self):
        run_async(self.worker.stop())
        self.tmpdir.cleanup()

    def test_initial_state_is_stopped(self):
        self.assertEqual(self.worker.state, "STOPPED")
        health = self.worker.get_health_status()
        self.assertEqual(health["status"], "STOPPED")
        self.assertFalse(health["is_running"])

    def test_healthy_state_after_start(self):
        async def _test():
            await self.worker.start()
            self.assertEqual(self.worker.state, "HEALTHY")
            health = self.worker.get_health_status()
            self.assertEqual(health["status"], "HEALTHY")
            self.assertTrue(health["is_running"])
            self.assertTrue(health["sampler_alive"])
            self.assertTrue(health["writer_alive"])
            await self.worker.stop()
        run_async(_test())

    def test_degraded_state_when_queue_overflows(self):
        async def _test():
            await self.worker.start()
            with self.worker._lock:
                self.worker._queue_overflow_drops = 5
            self.assertEqual(self.worker.state, "DEGRADED")
            health = self.worker.get_health_status()
            self.assertEqual(health["status"], "DEGRADED")
            self.assertEqual(health["queue_overflow_drops"], 5)
            await self.worker.stop()
        run_async(_test())

    def test_failed_state_when_threads_terminate_unexpectedly(self):
        async def _test():
            await self.worker.start()
            # Simulate unexpected death of sampler thread
            fake_dead_thread = MagicMock()
            fake_dead_thread.is_alive.return_value = False
            self.worker._sampler_thread = fake_dead_thread

            self.assertEqual(self.worker.state, "FAILED")
            health = self.worker.get_health_status()
            self.assertEqual(health["status"], "FAILED")
            self.assertFalse(health["sampler_alive"])
            # Must NEVER report HEALTHY if a worker thread is dead
            self.assertNotEqual(health["status"], "HEALTHY")
            await self.worker.stop()
        run_async(_test())


class TestShutdownLifecycle(unittest.TestCase):
    """Phase 7: Validates clean, idempotent shutdown sequence."""

    def setUp(self):
        self.mock_broadcaster = MagicMock()
        self.mock_broadcaster.register_client = AsyncMock(return_value=asyncio.Queue())
        self.mock_broadcaster.subscribe_topics = AsyncMock(return_value=[])
        self.mock_broadcaster.unregister_client = AsyncMock()

        self.mock_ws = MagicMock()
        self.mock_ws.is_connected = MagicMock(return_value=True)

        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "shutdown_test.db")

        self.worker = FreshnessTelemetryWorker(
            broadcaster=self.mock_broadcaster,
            ws_broadcast=self.mock_ws,
            db_path=self.db_path,
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_stop_without_start_is_safe(self):
        async def _test():
            await self.worker.stop()
            self.assertEqual(self.worker.state, "STOPPED")
        run_async(_test())

    def test_repeated_stop_is_idempotent(self):
        async def _test():
            await self.worker.start()
            await self.worker.stop()
            await self.worker.stop()
            self.assertEqual(self.worker.state, "STOPPED")
            # unregister called exactly once
            self.assertEqual(self.mock_broadcaster.unregister_client.await_count, 1)
        run_async(_test())


class TestNegativeSafetyContracts(unittest.TestCase):
    """Phase 8: Proves the worker never executes orders, touches risk, or creates connections."""

    def test_worker_never_imports_order_or_risk_engines(self):
        # Inspect ops.monitoring.freshness_telemetry_worker imports
        worker_mod = sys.modules["ops.monitoring.freshness_telemetry_worker"]
        forbidden_terms = [
            "PaytmOrderEngine",
            "LiveRiskEngine",
            "DailyRiskTracker",
            "BaseBroker",
            "execute_live_order",
            "place_order",
        ]
        for term in forbidden_terms:
            self.assertFalse(hasattr(worker_mod, term), f"Worker module must never expose or import '{term}'.")

    def test_worker_never_invokes_trading_or_connection_methods(self):
        mock_broadcaster = MagicMock()
        mock_broadcaster.register_client = AsyncMock(return_value=asyncio.Queue())
        mock_broadcaster.subscribe_topics = AsyncMock(return_value=[])
        mock_broadcaster.unregister_client = AsyncMock()

        mock_ws = MagicMock()
        mock_ws.is_connected.return_value = True

        worker = FreshnessTelemetryWorker(
            broadcaster=mock_broadcaster,
            ws_broadcast=mock_ws,
            db_path="/tmp/negative_test.db",
        )

        async def _run():
            await worker.start()
            worker._on_raw_packet_callback({"data": [{"security_id": "2885", "last_price": 2500.0}]})
            worker._sample_cache_once()
            await worker.stop()

        run_async(_run())

        # Verify zero socket connect/disconnect calls
        self.assertEqual(mock_ws.connect.call_count, 0)
        self.assertEqual(mock_ws.disconnect.call_count, 0)
        self.assertEqual(mock_ws.reconnect.call_count, 0)


if __name__ == "__main__":
    unittest.main()

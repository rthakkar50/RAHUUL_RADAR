"""
tests/test_telemetry_late_attachment.py
=======================================
Permanent automated regression test suite for late provider telemetry attachment (PH4C-T2B2E6).

Covers:
  Scenario A: Active broadcaster running, provider appears late -> worker attaches and starts.
  Scenario B: Mismatched provider appears -> worker never starts.
  Scenario C: Feature flag disabled -> zero watcher tasks, zero workers created.
  Scenario D: Concurrent startup attempts -> at most 1 watcher and 1 worker created.
  Scenario E: Shutdown while watcher is waiting -> watcher cancelled and awaited cleanly.
  Scenario F: Worker starts successfully -> watcher terminates immediately.
  Scenario G: No active broadcaster -> no watcher started during ordinary startup.
  Scenario H: Failed worker start cleanup behavior remains correct.
  Scenario I: AST assertion guaranteeing no forbidden singleton creation or constructors in watcher.
"""

import ast
import asyncio
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, AsyncMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import api.main as main_mod
from api.main import (
    app,
    shutdown_event,
    _maybe_start_freshness_telemetry,
    get_telemetry_worker,
    get_telemetry_watcher_task,
    _resolve_telemetry_runtime_references,
    _resolve_telemetry_polling_config,
    _DEFAULT_TELEMETRY_POLL_INTERVAL,
    _DEFAULT_TELEMETRY_MAX_POLL_INTERVAL,
    _MIN_TELEMETRY_POLL_INTERVAL,
    _MAX_TELEMETRY_POLL_UPPER_LIMIT,
)
from market.stream_manager import MarketBroadcaster
from market.paytm_websocket import PaytmLiveBroadcast


class BaseTelemetryLateAttachmentTestCase(unittest.IsolatedAsyncioTestCase):
    """Base test fixture ensuring strict test isolation and deterministic cleanup."""

    async def asyncSetUp(self):
        self._orig_env_enabled = os.environ.get("FRESHNESS_TELEMETRY_ENABLED")
        self._orig_env_db = os.environ.get("FRESHNESS_TELEMETRY_DB_PATH")
        self._orig_env_interval = os.environ.get("FRESHNESS_TELEMETRY_POLL_INTERVAL")
        self._orig_env_max_interval = os.environ.get("FRESHNESS_TELEMETRY_MAX_POLL_INTERVAL")

        self._orig_mb_instance = getattr(MarketBroadcaster, "_instance", None)
        self._orig_pb_instance = getattr(PaytmLiveBroadcast, "_instance", None)
        self._orig_worker = getattr(main_mod, "telemetry_worker", None)
        self._orig_watcher = getattr(main_mod, "_telemetry_watcher_task", None)

        self._tmp_dir = tempfile.TemporaryDirectory()
        self.test_db_path = os.path.join(self._tmp_dir.name, "test_telemetry.db")
        os.environ["FRESHNESS_TELEMETRY_DB_PATH"] = self.test_db_path
        os.environ["FRESHNESS_TELEMETRY_POLL_INTERVAL"] = "0.02"
        os.environ["FRESHNESS_TELEMETRY_MAX_POLL_INTERVAL"] = "0.05"

        # Reset module state
        MarketBroadcaster._instance = None
        PaytmLiveBroadcast._instance = None
        main_mod.telemetry_worker = None
        main_mod._freshness_telemetry_worker = None
        main_mod._telemetry_watcher_task = None
        main_mod._telemetry_startup_lock = None
        main_mod._telemetry_startup_lock_loop = None

        if hasattr(app, "state"):
            for attr in ("broadcaster", "market_broadcaster", "ws_broadcast", "paytm_ws", "freshness_telemetry_worker"):
                if hasattr(app.state, attr):
                    try:
                        delattr(app.state, attr)
                    except Exception:
                        pass

    async def asyncTearDown(self):
        # 1. Cleanly cancel and await any lingering watcher task
        watcher = getattr(main_mod, "_telemetry_watcher_task", None)
        if watcher is not None and not watcher.done():
            watcher.cancel()
            try:
                await watcher
            except (asyncio.CancelledError, Exception):
                pass
        main_mod._telemetry_watcher_task = None

        # 2. Stop any active telemetry worker
        worker = getattr(main_mod, "telemetry_worker", None)
        if worker is not None:
            try:
                await worker.stop()
            except Exception:
                pass
        main_mod.telemetry_worker = None
        main_mod._freshness_telemetry_worker = None

        # 3. Clean up broadcaster tasks if real instance
        mb = getattr(MarketBroadcaster, "_instance", None)
        if isinstance(mb, MarketBroadcaster):
            try:
                mb._cleanup_tasks_sync()
            except Exception:
                pass

        # 4. Restore singletons
        MarketBroadcaster._instance = self._orig_mb_instance
        PaytmLiveBroadcast._instance = self._orig_pb_instance

        # 5. Restore env
        if self._orig_env_enabled is not None:
            os.environ["FRESHNESS_TELEMETRY_ENABLED"] = self._orig_env_enabled
        else:
            os.environ.pop("FRESHNESS_TELEMETRY_ENABLED", None)

        if self._orig_env_db is not None:
            os.environ["FRESHNESS_TELEMETRY_DB_PATH"] = self._orig_env_db
        else:
            os.environ.pop("FRESHNESS_TELEMETRY_DB_PATH", None)

        if self._orig_env_interval is not None:
            os.environ["FRESHNESS_TELEMETRY_POLL_INTERVAL"] = self._orig_env_interval
        else:
            os.environ.pop("FRESHNESS_TELEMETRY_POLL_INTERVAL", None)

        if self._orig_env_max_interval is not None:
            os.environ["FRESHNESS_TELEMETRY_MAX_POLL_INTERVAL"] = self._orig_env_max_interval
        else:
            os.environ.pop("FRESHNESS_TELEMETRY_MAX_POLL_INTERVAL", None)

        self._tmp_dir.cleanup()


class TestLateTelemetryAttachment(BaseTelemetryLateAttachmentTestCase):
    """Verifies all required scenarios for late provider telemetry attachment."""

    def _create_mock_broadcaster(self, is_running: bool = True):
        mock_mb = MagicMock()
        mock_mb.is_running = is_running
        mock_mb.on_broker_tick = lambda d: None
        mock_mb._is_callback_registered = True
        mock_mb.stop = AsyncMock()
        mock_mb.register_client = AsyncMock(return_value=asyncio.Queue())
        mock_mb.subscribe_topics = AsyncMock(return_value=["RELIANCE"])
        mock_mb.unregister_client = AsyncMock()
        return mock_mb

    def _create_mock_paytm_ws(self, broadcaster=None):
        mock_pb = MagicMock()
        mock_pb.is_connected = MagicMock(return_value=True)
        mock_pb.disconnect = MagicMock()
        mock_pb.add_callback = MagicMock()
        mock_pb.remove_callback = MagicMock()
        if broadcaster is not None:
            mock_pb.callbacks = [broadcaster.on_broker_tick]
        else:
            mock_pb.callbacks = []
        return mock_pb

    async def test_scenario_a_late_provider_attachment_success(self):
        """Scenario A: Broadcaster running, provider appears late -> worker attaches and starts."""
        os.environ["FRESHNESS_TELEMETRY_ENABLED"] = "true"

        mock_mb = self._create_mock_broadcaster(is_running=True)
        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = None

        # 1. Initial attempt: broadcaster is running, but Paytm is absent
        started = await _maybe_start_freshness_telemetry()
        self.assertFalse(started, "Initial start must return False when Paytm is absent.")
        self.assertIsNone(get_telemetry_worker(), "Worker must not be created initially.")

        # Watcher task must be spawned and active
        watcher_task = get_telemetry_watcher_task()
        self.assertIsNotNone(watcher_task, "Watcher task must be spawned.")
        self.assertFalse(watcher_task.done(), "Watcher task must be running.")

        # 2. Simulate late arrival of matching PaytmLiveBroadcast
        mock_pb = self._create_mock_paytm_ws(broadcaster=mock_mb)
        PaytmLiveBroadcast._instance = mock_pb

        # 3. Wait for watcher to poll and attach
        max_wait = 1.0
        elapsed = 0.0
        step = 0.03
        while elapsed < max_wait:
            await asyncio.sleep(step)
            elapsed += step
            if get_telemetry_worker() is not None:
                break

        worker = get_telemetry_worker()
        self.assertIsNotNone(worker, f"FreshnessTelemetryWorker must be attached by watcher within {max_wait}s.")
        self.assertEqual(worker.state, "HEALTHY")

        # Watcher task must have terminated
        await asyncio.sleep(0.05)
        self.assertTrue(watcher_task.done(), "Watcher task must exit once worker starts.")

    async def test_scenario_b_mismatched_provider_never_starts(self):
        """Scenario B: Mismatched provider appears -> worker never starts."""
        os.environ["FRESHNESS_TELEMETRY_ENABLED"] = "true"

        mock_mb = self._create_mock_broadcaster(is_running=True)
        MarketBroadcaster._instance = mock_mb

        # Broadcaster expects mock_mb.on_broker_tick in callbacks, but pb has unrelated callbacks
        mismatched_pb = MagicMock()
        mismatched_pb.callbacks = [lambda d: None]  # not mock_mb.on_broker_tick
        PaytmLiveBroadcast._instance = mismatched_pb

        started = await _maybe_start_freshness_telemetry()
        self.assertFalse(started, "Start must fail with mismatched provider.")
        self.assertIsNone(get_telemetry_worker())

        # Let watcher run several intervals
        await asyncio.sleep(0.15)
        self.assertIsNone(get_telemetry_worker(), "Worker must never start with mismatched provider.")

    async def test_scenario_c_disabled_flag_zero_watcher_and_worker(self):
        """Scenario C: Feature flag disabled -> zero watcher tasks and zero workers."""
        for val in ("false", "0", "no", "", "off"):
            os.environ["FRESHNESS_TELEMETRY_ENABLED"] = val
            mock_mb = self._create_mock_broadcaster(is_running=True)
            MarketBroadcaster._instance = mock_mb
            PaytmLiveBroadcast._instance = None

            started = await _maybe_start_freshness_telemetry()
            self.assertFalse(started)
            self.assertIsNone(get_telemetry_watcher_task(), f"No watcher should start when flag is '{val}'.")
            self.assertIsNone(get_telemetry_worker(), f"No worker should start when flag is '{val}'.")

    async def test_scenario_d_concurrent_startup_attempts_single_flight(self):
        """Scenario D: Concurrent startup attempts -> at most 1 watcher and 1 worker created."""
        os.environ["FRESHNESS_TELEMETRY_ENABLED"] = "true"

        mock_mb = self._create_mock_broadcaster(is_running=True)
        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = None

        # Fire 5 concurrent startup attempts
        results = await asyncio.gather(
            _maybe_start_freshness_telemetry(),
            _maybe_start_freshness_telemetry(),
            _maybe_start_freshness_telemetry(),
            _maybe_start_freshness_telemetry(),
            _maybe_start_freshness_telemetry(),
        )
        self.assertEqual(results, [False, False, False, False, False])

        # Exactly 1 watcher task must exist
        watcher_task = get_telemetry_watcher_task()
        self.assertIsNotNone(watcher_task)
        self.assertFalse(watcher_task.done())

        # Now attach matching provider and trigger concurrent calls again
        mock_pb = self._create_mock_paytm_ws(broadcaster=mock_mb)
        PaytmLiveBroadcast._instance = mock_pb

        results2 = await asyncio.gather(
            _maybe_start_freshness_telemetry(),
            _maybe_start_freshness_telemetry(),
            _maybe_start_freshness_telemetry(),
        )
        self.assertTrue(any(results2), "At least one call must return True.")
        worker = get_telemetry_worker()
        self.assertIsNotNone(worker)
        self.assertEqual(worker.state, "HEALTHY")

    async def test_scenario_e_shutdown_while_watcher_waiting(self):
        """Scenario E: Shutdown while watcher is waiting -> clean cancellation."""
        os.environ["FRESHNESS_TELEMETRY_ENABLED"] = "true"

        mock_mb = self._create_mock_broadcaster(is_running=True)
        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = None

        started = await _maybe_start_freshness_telemetry()
        self.assertFalse(started)

        watcher_task = get_telemetry_watcher_task()
        self.assertIsNotNone(watcher_task)
        self.assertFalse(watcher_task.done())

        # Trigger graceful shutdown
        await shutdown_event()

        self.assertTrue(watcher_task.done(), "Watcher task must be finished/cancelled on shutdown.")
        self.assertIsNone(get_telemetry_watcher_task(), "Watcher task reference must be cleared.")

    async def test_scenario_f_worker_starts_watcher_terminates(self):
        """Scenario F: Worker starts successfully -> watcher terminates without duplicate startup."""
        os.environ["FRESHNESS_TELEMETRY_ENABLED"] = "true"

        mock_mb = self._create_mock_broadcaster(is_running=True)
        mock_pb = self._create_mock_paytm_ws(broadcaster=mock_mb)
        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = mock_pb

        # When matching references are present upfront:
        started = await _maybe_start_freshness_telemetry()
        self.assertTrue(started)
        self.assertIsNotNone(get_telemetry_worker())
        self.assertIsNone(get_telemetry_watcher_task(), "Watcher should never start when worker starts immediately.")

        # Subsequent call returns True and does not start watcher
        started2 = await _maybe_start_freshness_telemetry()
        self.assertTrue(started2)
        self.assertIsNone(get_telemetry_watcher_task())

    async def test_scenario_g_no_broadcaster_no_watcher(self):
        """Scenario G: No active broadcaster -> no watcher started during ordinary startup."""
        os.environ["FRESHNESS_TELEMETRY_ENABLED"] = "true"

        # Case 1: MarketBroadcaster._instance is None
        MarketBroadcaster._instance = None
        PaytmLiveBroadcast._instance = None

        started = await _maybe_start_freshness_telemetry()
        self.assertFalse(started)
        self.assertIsNone(get_telemetry_watcher_task(), "Watcher must not start when broadcaster is None.")

        # Case 2: MarketBroadcaster._instance exists but is_running is False
        mock_mb = self._create_mock_broadcaster(is_running=False)
        MarketBroadcaster._instance = mock_mb

        started2 = await _maybe_start_freshness_telemetry()
        self.assertFalse(started2)
        self.assertIsNone(get_telemetry_watcher_task(), "Watcher must not start when broadcaster is not running.")

    async def test_scenario_h_failed_worker_start_cleanup(self):
        """Scenario H: Failed worker start cleanup behavior remains correct."""
        os.environ["FRESHNESS_TELEMETRY_ENABLED"] = "true"

        mock_mb = self._create_mock_broadcaster(is_running=True)
        mock_pb = self._create_mock_paytm_ws(broadcaster=mock_mb)
        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = mock_pb

        with patch("ops.monitoring.freshness_telemetry_worker.FreshnessTelemetryWorker.start", new_callable=AsyncMock) as mock_start:
            mock_start.return_value = False  # Simulate failed worker start

            started = await _maybe_start_freshness_telemetry()
            self.assertFalse(started)
            self.assertIsNone(get_telemetry_worker(), "Worker must not be retained if start() returns False.")

    def test_scenario_i_ast_zero_singleton_instantiation_in_watcher(self):
        """Scenario I: AST assertion guaranteeing no forbidden singleton creation or constructors in watcher."""
        api_path = os.path.join(REPO_ROOT, "api", "main.py")
        with open(api_path, "r") as f:
            tree = ast.parse(f.read())

        target_funcs = {
            "_telemetry_watcher_loop",
            "_is_broadcaster_running",
            "_maybe_start_freshness_telemetry",
            "get_telemetry_watcher_task",
            "_resolve_telemetry_runtime_references"
        }

        forbidden_getters = {"get_instance"}
        forbidden_constructors = {
            "MarketBroadcaster",
            "PaytmLiveBroadcast",
            "PaytmMoneyProvider",
            "PaytmBroker",
            "BrokerManager"
        }

        found_funcs = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in target_funcs:
                found_funcs.add(node.name)
                for inner in ast.walk(node):
                    if isinstance(inner, ast.Call):
                        call_name = ""
                        if isinstance(inner.func, ast.Name):
                            call_name = inner.func.id
                        elif isinstance(inner.func, ast.Attribute):
                            call_name = inner.func.attr
                        self.assertNotIn(
                            call_name,
                            forbidden_getters,
                            f"Function {node.name} calls forbidden singleton getter: {call_name}"
                        )
                        self.assertNotIn(
                            call_name,
                            forbidden_constructors,
                            f"Function {node.name} instantiates forbidden singleton class: {call_name}"
                        )

        self.assertEqual(
            found_funcs,
            target_funcs,
            f"All target functions must exist in api/main.py. Missing: {target_funcs - found_funcs}"
        )

    def test_polling_config_defaults_and_empty(self):
        """Polling config uses documented defaults when unset or empty."""
        for val in (None, "", "   "):
            if val is None:
                os.environ.pop("FRESHNESS_TELEMETRY_POLL_INTERVAL", None)
                os.environ.pop("FRESHNESS_TELEMETRY_MAX_POLL_INTERVAL", None)
            else:
                os.environ["FRESHNESS_TELEMETRY_POLL_INTERVAL"] = val
                os.environ["FRESHNESS_TELEMETRY_MAX_POLL_INTERVAL"] = val

            initial, maximum = _resolve_telemetry_polling_config()
            self.assertEqual(initial, _DEFAULT_TELEMETRY_POLL_INTERVAL)
            self.assertEqual(maximum, _DEFAULT_TELEMETRY_MAX_POLL_INTERVAL)

    def test_polling_config_rejects_zero_and_negative(self):
        """Polling config rejects zero and negative values, falling back to safe defaults."""
        for bad in ("0", "0.0", "-0.0", "-1", "-0.5", "-100"):
            os.environ["FRESHNESS_TELEMETRY_POLL_INTERVAL"] = bad
            os.environ["FRESHNESS_TELEMETRY_MAX_POLL_INTERVAL"] = bad
            initial, maximum = _resolve_telemetry_polling_config()
            self.assertEqual(initial, _DEFAULT_TELEMETRY_POLL_INTERVAL, f"Failed for {bad!r}")
            self.assertEqual(maximum, _DEFAULT_TELEMETRY_MAX_POLL_INTERVAL, f"Failed for {bad!r}")
            self.assertGreater(initial, 0.0)
            self.assertGreaterEqual(maximum, initial)

    def test_polling_config_rejects_invalid_text_nan_and_infinity(self):
        """Polling config rejects non-numeric text, NaN, and infinity."""
        for bad in ("abc", "1.2.3", "none", "nan", "NaN", "inf", "-inf", "Infinity", "-Infinity"):
            os.environ["FRESHNESS_TELEMETRY_POLL_INTERVAL"] = bad
            os.environ["FRESHNESS_TELEMETRY_MAX_POLL_INTERVAL"] = bad
            initial, maximum = _resolve_telemetry_polling_config()
            self.assertEqual(initial, _DEFAULT_TELEMETRY_POLL_INTERVAL, f"Failed for {bad!r}")
            self.assertEqual(maximum, _DEFAULT_TELEMETRY_MAX_POLL_INTERVAL, f"Failed for {bad!r}")

    def test_polling_config_enforces_positive_floor_and_upper_limit(self):
        """Polling config clamps tiny positive values to floor and huge values to upper limit."""
        os.environ["FRESHNESS_TELEMETRY_POLL_INTERVAL"] = "1e-9"
        os.environ["FRESHNESS_TELEMETRY_MAX_POLL_INTERVAL"] = "999999"
        initial, maximum = _resolve_telemetry_polling_config()
        self.assertEqual(initial, _MIN_TELEMETRY_POLL_INTERVAL)
        self.assertGreater(initial, 0.0)
        self.assertEqual(maximum, _MAX_TELEMETRY_POLL_UPPER_LIMIT)

        os.environ["FRESHNESS_TELEMETRY_POLL_INTERVAL"] = "1e12"
        os.environ["FRESHNESS_TELEMETRY_MAX_POLL_INTERVAL"] = "1e12"
        initial2, maximum2 = _resolve_telemetry_polling_config()
        self.assertEqual(initial2, _MAX_TELEMETRY_POLL_UPPER_LIMIT)
        self.assertEqual(maximum2, _MAX_TELEMETRY_POLL_UPPER_LIMIT)

    def test_polling_config_max_never_below_initial(self):
        """Polling config raises max_interval to initial_interval when configured below it."""
        os.environ["FRESHNESS_TELEMETRY_POLL_INTERVAL"] = "3.0"
        os.environ["FRESHNESS_TELEMETRY_MAX_POLL_INTERVAL"] = "1.0"
        initial, maximum = _resolve_telemetry_polling_config()
        self.assertEqual(initial, 3.0)
        self.assertEqual(maximum, 3.0)

    async def test_watcher_with_zero_and_nan_env_never_sleeps_zero(self):
        """Watcher loop never calls asyncio.sleep(0) even if env is configured to '0' or 'nan'."""
        os.environ["FRESHNESS_TELEMETRY_ENABLED"] = "true"
        os.environ["FRESHNESS_TELEMETRY_POLL_INTERVAL"] = "0"
        os.environ["FRESHNESS_TELEMETRY_MAX_POLL_INTERVAL"] = "nan"

        mock_mb = self._create_mock_broadcaster(is_running=True)
        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = None

        sleep_calls = []
        orig_sleep = asyncio.sleep

        async def spy_sleep(delay, *args, **kwargs):
            sleep_calls.append(delay)
            await orig_sleep(0.01)

        with patch("api.main.asyncio.sleep", side_effect=spy_sleep):
            await _maybe_start_freshness_telemetry()
            watcher_task = get_telemetry_watcher_task()
            self.assertIsNotNone(watcher_task)
            await orig_sleep(0.03)
            await shutdown_event()

        self.assertTrue(len(sleep_calls) >= 1, "Watcher should have called asyncio.sleep at least once.")
        for d in sleep_calls:
            self.assertGreaterEqual(d, _MIN_TELEMETRY_POLL_INTERVAL, f"Sleep delay {d} must be >= minimum floor.")


if __name__ == "__main__":
    unittest.main()

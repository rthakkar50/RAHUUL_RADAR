"""
RAHUUL_RADAR — STEP 231-B: FastAPI Graceful Shutdown & WebSocket Resource Cleanup Regression Tests
==================================================================================================
Automated regression test suite verifying the STEP 231-A FastAPI graceful shutdown handler
and WebSocket resource cleanup in `api/main.py`:
1. Uninitialized singleton handling (clean execution when singletons are None, no unintended get_instance()).
2. Normal shutdown sequence (MarketBroadcaster.stop() awaited, PaytmLiveBroadcast.disconnect() executed afterward,
   callback unregistered, strict cleanup order).
3. Exception isolation (broadcaster stop error, callback removal error, or broker disconnect error never suppresses
   subsequent cleanup; errors logged and safely caught).
4. Non-blocking disconnect (synchronous disconnect executed in worker thread via asyncio.to_thread(),
   concurrent coroutines remain fully responsive on the event loop).
5. Repeated shutdown (idempotency, consecutive calls raise no exceptions and recreate no resources).
6. State preservation (trading API keys, admin tokens, caches preserved; no broker connection attempts;
   FastAPI startup handler remains functional).

Strictly mocked and isolated in-process. Zero external network calls. Zero real broker connections.
"""

import os
import sys
import asyncio
import logging
import threading
import unittest
from typing import List, Optional
from unittest.mock import patch, MagicMock, AsyncMock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from api.main import (
    app,
    startup_event,
    shutdown_event,
    _SCANNER_CACHE,
    _INTRADAY_CACHE,
)
from market.stream_manager import MarketBroadcaster
from market.paytm_websocket import PaytmLiveBroadcast
from market.paytm_provider import PaytmMoneyProvider


class BaseShutdownTestCase(unittest.IsolatedAsyncioTestCase):
    """Base test fixture ensuring complete isolation of singleton and environment state."""

    async def asyncSetUp(self):
        self._orig_mb_instance = getattr(MarketBroadcaster, "_instance", None)
        self._orig_pb_instance = getattr(PaytmLiveBroadcast, "_instance", None)
        # Default test state: uninitialized singletons
        MarketBroadcaster._instance = None
        PaytmLiveBroadcast._instance = None

    async def asyncTearDown(self):
        # Clean up any test tasks or instances
        if getattr(MarketBroadcaster, "_instance", None) is not None:
            try:
                MarketBroadcaster._instance._cleanup_tasks_sync()
            except Exception:
                pass
        MarketBroadcaster._instance = self._orig_mb_instance
        PaytmLiveBroadcast._instance = self._orig_pb_instance


# -----------------------------------------------------------------------------
# 1. Uninitialized Singleton Handling
# -----------------------------------------------------------------------------
class TestUninitializedSingletonHandling(BaseShutdownTestCase):
    """Verifies shutdown completes cleanly when components were never started."""

    async def test_01_both_singletons_uninitialized_succeeds(self):
        """1.1 Shutdown succeeds with zero exceptions when neither singleton was initialized."""
        MarketBroadcaster._instance = None
        PaytmLiveBroadcast._instance = None

        # Must execute cleanly without error
        await shutdown_event()

    async def test_02_only_broadcaster_uninitialized_succeeds(self):
        """1.2 Shutdown disconnects Paytm cleanly when MarketBroadcaster was never initialized."""
        mock_pb = MagicMock()
        mock_pb.disconnect = MagicMock()
        PaytmLiveBroadcast._instance = mock_pb
        MarketBroadcaster._instance = None

        await shutdown_event()

        mock_pb.disconnect.assert_called_once()

    async def test_03_only_paytm_uninitialized_succeeds(self):
        """1.3 Shutdown stops MarketBroadcaster cleanly when PaytmLiveBroadcast was never initialized."""
        mock_mb = MagicMock()
        mock_mb.stop = AsyncMock()
        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = None

        await shutdown_event()

        mock_mb.stop.assert_awaited_once()

    async def test_04_shutdown_does_not_call_broadcaster_get_instance(self):
        """1.4 Shutdown inspects _instance and never calls MarketBroadcaster.get_instance()."""
        MarketBroadcaster._instance = None
        PaytmLiveBroadcast._instance = None

        with patch.object(MarketBroadcaster, "get_instance", side_effect=AssertionError("get_instance called")):
            await shutdown_event()

    async def test_05_shutdown_does_not_call_paytm_get_instance(self):
        """1.5 Shutdown inspects _instance and never calls PaytmLiveBroadcast.get_instance()."""
        MarketBroadcaster._instance = None
        PaytmLiveBroadcast._instance = None

        with patch.object(PaytmLiveBroadcast, "get_instance", side_effect=AssertionError("get_instance called")):
            await shutdown_event()


# -----------------------------------------------------------------------------
# 2. Normal Shutdown Sequence
# -----------------------------------------------------------------------------
class TestNormalShutdownSequence(BaseShutdownTestCase):
    """Verifies deterministic ordering, callback unregistration, and full sequence."""

    async def test_06_broadcaster_stop_awaited_before_paytm_disconnect(self):
        """2.1 MarketBroadcaster.stop() is awaited strictly before PaytmLiveBroadcast.disconnect()."""
        execution_order: List[str] = []

        async def mock_stop():
            execution_order.append("broadcaster_stop")

        def mock_disconnect():
            execution_order.append("paytm_disconnect")

        mock_mb = MagicMock()
        mock_mb.stop = AsyncMock(side_effect=mock_stop)
        mock_mb.on_broker_tick = lambda d: None

        mock_pb = MagicMock()
        mock_pb.disconnect = MagicMock(side_effect=mock_disconnect)
        mock_pb.remove_callback = MagicMock(side_effect=lambda cb: execution_order.append("callback_remove"))

        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = mock_pb

        await shutdown_event()

        self.assertIn("broadcaster_stop", execution_order)
        self.assertIn("paytm_disconnect", execution_order)
        self.assertLess(
            execution_order.index("broadcaster_stop"),
            execution_order.index("paytm_disconnect"),
            "MarketBroadcaster.stop() must precede PaytmLiveBroadcast.disconnect()",
        )

    async def test_07_broadcaster_callback_unregistered_from_paytm(self):
        """2.2 Broadcaster callback is unregistered from PaytmLiveBroadcast during shutdown."""
        dummy_tick_cb = lambda d: None
        mock_mb = MagicMock()
        mock_mb.stop = AsyncMock()
        mock_mb.on_broker_tick = dummy_tick_cb

        mock_pb = MagicMock()
        mock_pb.disconnect = MagicMock()
        mock_pb.remove_callback = MagicMock()

        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = mock_pb

        await shutdown_event()

        mock_pb.remove_callback.assert_called_with(dummy_tick_cb)

    async def test_08_real_instances_cleanup_contract(self):
        """2.3 Real MarketBroadcaster and PaytmLiveBroadcast instances clean up correctly."""
        MarketBroadcaster.reset_for_testing()
        pb = PaytmLiveBroadcast()
        PaytmLiveBroadcast._instance = pb

        broadcaster = MarketBroadcaster.get_instance()
        broadcaster.start()

        # Pre-condition: callback registered with PaytmLiveBroadcast
        self.assertTrue(broadcaster._is_callback_registered)
        self.assertIn(broadcaster.on_broker_tick, pb.callbacks)

        await shutdown_event()

        # Post-condition: broadcaster stopped and callback removed
        self.assertFalse(broadcaster._running)
        self.assertFalse(broadcaster._is_callback_registered)
        self.assertNotIn(broadcaster.on_broker_tick, pb.callbacks)
        self.assertFalse(pb.is_connected())

    async def test_09_shutdown_logs_order_and_success(self):
        """2.4 Successful shutdown logs diagnostic lifecycle information."""
        mock_mb = MagicMock()
        mock_mb.stop = AsyncMock()
        mock_pb = MagicMock()
        mock_pb.disconnect = MagicMock()

        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = mock_pb

        with patch("api.main.logger.info") as mock_log_info:
            await shutdown_event()

            log_messages = [call.args[0] for call in mock_log_info.call_args_list]
            self.assertTrue(any("Initiating graceful shutdown" in msg for msg in log_messages))
            self.assertTrue(any("MarketBroadcaster stopped cleanly" in msg for msg in log_messages))
            self.assertTrue(any("PaytmLiveBroadcast disconnected cleanly" in msg for msg in log_messages))
            self.assertTrue(any("Graceful shutdown of market streaming resources complete" in msg for msg in log_messages))


# -----------------------------------------------------------------------------
# 3. Exception Isolation
# -----------------------------------------------------------------------------
class TestExceptionIsolation(BaseShutdownTestCase):
    """Verifies that failure in one cleanup phase never suppresses other cleanup steps."""

    async def test_10_broadcaster_stop_exception_does_not_block_paytm_disconnect(self):
        """3.1 If MarketBroadcaster.stop() raises an error, PaytmLiveBroadcast.disconnect() is still executed."""
        mock_mb = MagicMock()
        mock_mb.stop = AsyncMock(side_effect=RuntimeError("Broadcaster worker task cancellation timeout"))

        mock_pb = MagicMock()
        mock_pb.disconnect = MagicMock()

        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = mock_pb

        # Must NOT re-raise
        await shutdown_event()

        mock_pb.disconnect.assert_called_once()

    async def test_11_callback_removal_exception_does_not_block_paytm_disconnect(self):
        """3.2 If callback removal raises an error, PaytmLiveBroadcast.disconnect() is still executed."""
        mock_mb = MagicMock()
        mock_mb.stop = AsyncMock()
        mock_mb.on_broker_tick = lambda d: None

        mock_pb = MagicMock()
        mock_pb.remove_callback = MagicMock(side_effect=RuntimeError("Callback removal deadlock error"))
        mock_pb.disconnect = MagicMock()

        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = mock_pb

        await shutdown_event()

        mock_pb.disconnect.assert_called_once()

    async def test_12_paytm_disconnect_exception_is_handled_safely(self):
        """3.3 If PaytmLiveBroadcast.disconnect() raises an error, shutdown_event exits cleanly."""
        mock_mb = MagicMock()
        mock_mb.stop = AsyncMock()

        mock_pb = MagicMock()
        mock_pb.disconnect = MagicMock(side_effect=RuntimeError("Socket close errno 57 socket not connected"))

        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = mock_pb

        # Must exit safely without raising
        await shutdown_event()

    async def test_13_cascading_exceptions_in_both_cleanup_phases_handled_safely(self):
        """3.4 Multiple exceptions across both broadcaster and broker phases are safely trapped."""
        mock_mb = MagicMock()
        mock_mb.stop = AsyncMock(side_effect=RuntimeError("Fatal broadcaster stop fault"))

        mock_pb = MagicMock()
        mock_pb.disconnect = MagicMock(side_effect=RuntimeError("Fatal broker disconnect fault"))

        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = mock_pb

        await shutdown_event()

        mock_mb.stop.assert_awaited_once()
        mock_pb.disconnect.assert_called_once()

    async def test_14_exception_logging_captures_failure_details(self):
        """3.5 Exceptions during shutdown are logged to error logger with traceback."""
        mock_mb = MagicMock()
        mock_mb.stop = AsyncMock(side_effect=ValueError("Corrupted broadcaster queue"))

        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = None

        with patch("api.main.logger.error") as mock_log_error:
            await shutdown_event()

            mock_log_error.assert_called_once()
            error_msg = mock_log_error.call_args[0][0]
            self.assertIn("Error stopping MarketBroadcaster during shutdown", error_msg)
            self.assertIn("Corrupted broadcaster queue", error_msg)


# -----------------------------------------------------------------------------
# 4. Non-Blocking Disconnect
# -----------------------------------------------------------------------------
class TestNonBlockingDisconnect(BaseShutdownTestCase):
    """Verifies that synchronous broker teardown runs off the asyncio event loop."""

    async def test_15_paytm_disconnect_executes_in_worker_thread(self):
        """4.1 PaytmLiveBroadcast.disconnect() runs in a worker thread, distinct from the event loop thread."""
        main_thread = threading.current_thread()
        disconnect_thread: Optional[threading.Thread] = None

        def record_thread():
            nonlocal disconnect_thread
            disconnect_thread = threading.current_thread()

        mock_pb = MagicMock()
        mock_pb.disconnect = record_thread
        PaytmLiveBroadcast._instance = mock_pb

        await shutdown_event()

        self.assertIsNotNone(disconnect_thread, "disconnect must have been called")
        self.assertNotEqual(
            disconnect_thread,
            main_thread,
            "disconnect must execute on a separate worker thread, not the main asyncio thread",
        )

    async def test_16_event_loop_remains_responsive_during_slow_disconnect(self):
        """4.2 An independent asyncio task continues running while pb.disconnect() executes in a worker thread."""
        disconnect_started = threading.Event()
        disconnect_proceed = threading.Event()

        def slow_disconnect():
            disconnect_started.set()
            # Wait deterministically for the concurrent asyncio task to signal completion
            disconnect_proceed.wait(timeout=5.0)

        mock_pb = MagicMock()
        mock_pb.disconnect = slow_disconnect
        PaytmLiveBroadcast._instance = mock_pb

        coroutine_ticks = 0

        async def concurrent_event_loop_task():
            nonlocal coroutine_ticks
            # Wait until disconnect has actually begun running in its worker thread
            while not disconnect_started.is_set():
                await asyncio.sleep(0.001)

            # While disconnect is blocked waiting for disconnect_proceed, verify the event loop ticks freely
            for _ in range(5):
                coroutine_ticks += 1
                await asyncio.sleep(0.005)

            # Signal disconnect to complete
            disconnect_proceed.set()

        await asyncio.gather(
            shutdown_event(),
            concurrent_event_loop_task(),
        )

        self.assertEqual(
            coroutine_ticks,
            5,
            "Event loop coroutines must remain fully responsive during slow worker thread disconnect",
        )

    async def test_17_asyncio_to_thread_invoked_for_disconnect(self):
        """4.3 Verifies asyncio.to_thread is specifically used to delegate disconnect execution."""
        mock_pb = MagicMock()
        mock_pb.disconnect = MagicMock()
        PaytmLiveBroadcast._instance = mock_pb

        with patch("asyncio.to_thread", wraps=asyncio.to_thread) as spy_to_thread:
            await shutdown_event()
            spy_to_thread.assert_called_with(mock_pb.disconnect)


# -----------------------------------------------------------------------------
# 5. Repeated Shutdown
# -----------------------------------------------------------------------------
class TestRepeatedShutdown(BaseShutdownTestCase):
    """Verifies that consecutive shutdown invocations are completely idempotent."""

    async def test_18_consecutive_shutdown_invocations_succeed_without_error(self):
        """5.1 Calling shutdown_event() 3 consecutive times succeeds with zero exceptions."""
        mock_mb = MagicMock()
        mock_mb.stop = AsyncMock()
        mock_pb = MagicMock()
        mock_pb.disconnect = MagicMock()

        MarketBroadcaster._instance = mock_mb
        PaytmLiveBroadcast._instance = mock_pb

        # Run 3 times consecutively
        await shutdown_event()
        await shutdown_event()
        await shutdown_event()

        self.assertEqual(mock_mb.stop.await_count, 3)
        self.assertEqual(mock_pb.disconnect.call_count, 3)

    async def test_19_repeated_shutdown_does_not_recreate_resources(self):
        """5.2 Repeated shutdown does not recreate or reset singleton instances to non-None values."""
        MarketBroadcaster._instance = None
        PaytmLiveBroadcast._instance = None

        await shutdown_event()
        await shutdown_event()

        self.assertIsNone(MarketBroadcaster._instance)
        self.assertIsNone(PaytmLiveBroadcast._instance)

    async def test_20_real_instances_idempotent_shutdown_contract(self):
        """5.3 Real MarketBroadcaster and PaytmLiveBroadcast instances handle repeated shutdowns cleanly."""
        MarketBroadcaster.reset_for_testing()
        pb = PaytmLiveBroadcast()
        PaytmLiveBroadcast._instance = pb

        broadcaster = MarketBroadcaster.get_instance()
        broadcaster.start()

        # First shutdown
        await shutdown_event()
        self.assertFalse(broadcaster._running)
        self.assertIsNone(broadcaster._worker_task)

        # Second shutdown
        await shutdown_event()
        self.assertFalse(broadcaster._running)
        self.assertIsNone(broadcaster._worker_task)

        # Third shutdown
        await shutdown_event()
        self.assertFalse(broadcaster._running)


# -----------------------------------------------------------------------------
# 6. State Preservation & Lifecycle Invariants
# -----------------------------------------------------------------------------
class TestStatePreservation(BaseShutdownTestCase):
    """Verifies that unrelated application state, auth tokens, and startup handlers are preserved."""

    async def test_21_server_trading_api_keys_and_admin_tokens_preserved(self):
        """6.1 Server trading API keys and admin token environment configurations are untouched."""
        test_key = "test_trading_key_xyz_123"
        test_admin = "test_admin_token_abc_456"
        os.environ["RADAR_API_KEY"] = test_key
        os.environ["RADAR_ADMIN_TOKEN"] = test_admin

        try:
            await shutdown_event()
            self.assertEqual(os.environ.get("RADAR_API_KEY"), test_key)
            self.assertEqual(os.environ.get("RADAR_ADMIN_TOKEN"), test_admin)
        finally:
            os.environ.pop("RADAR_API_KEY", None)
            os.environ.pop("RADAR_ADMIN_TOKEN", None)

    async def test_22_scanner_and_intraday_caches_preserved(self):
        """6.2 Global scanner and intraday memory caches are untouched by shutdown."""
        sentinel_scanner = {"data": [{"symbol": "RELIANCE", "rank": 1}], "last_updated": 1700000000.0}
        sentinel_intraday = {"data": [{"symbol": "INFY", "rank": 2}], "last_updated": 1700000000.0}

        _SCANNER_CACHE["test_key"] = sentinel_scanner
        _INTRADAY_CACHE["test_key"] = sentinel_intraday

        try:
            await shutdown_event()
            self.assertEqual(_SCANNER_CACHE.get("test_key"), sentinel_scanner)
            self.assertEqual(_INTRADAY_CACHE.get("test_key"), sentinel_intraday)
        finally:
            _SCANNER_CACHE.pop("test_key", None)
            _INTRADAY_CACHE.pop("test_key", None)

    async def test_23_shutdown_does_not_initiate_paytm_provider_connect(self):
        """6.3 Shutdown does not initiate a new broker connection via PaytmMoneyProvider."""
        with patch.object(PaytmMoneyProvider, "connect", side_effect=AssertionError("Broker connect called")):
            await shutdown_event()

    async def test_24_fastapi_app_shutdown_handler_registration(self):
        """6.4 shutdown_event is registered as an official shutdown handler on FastAPI app."""
        self.assertIn(
            shutdown_event,
            app.router.on_shutdown,
            "shutdown_event must be present in app.router.on_shutdown list",
        )

    async def test_25_startup_handler_remains_intact_and_registered(self):
        """6.5 startup_event remains registered and unchanged in app.router.on_startup."""
        self.assertIn(
            startup_event,
            app.router.on_startup,
            "startup_event must remain registered in app.router.on_startup",
        )


if __name__ == "__main__":
    unittest.main()

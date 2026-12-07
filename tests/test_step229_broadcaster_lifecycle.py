"""
RAHUUL_RADAR — STEP 229-B: Backend Cold-Start, Async Lookup & Broadcaster Concurrency Regression Tests
=====================================================================================================
Automated regression test suite verifying the STEP 229-A remediations in `market/stream_manager.py`:
1. Cold-start credential validation (token verification, placeholder rejection, log safety, no repeated connect).
2. Single-flight connection behavior (duplicate connect prevention, cooldown enforcement, recovery).
3. Queued subscription replay (unconnected subscriptions recorded and safely replayed on open without duplicates).
4. Async instrument lookup (worker-thread offload, lock-free await, responsive event loop, exception safety).
5. Broadcaster concurrency and telemetry (safe iteration during alias mutation, deadlock freedom, queue overflow).
6. Lifecycle and regression (idempotent start/stop, MarketStreamManager compatibility, STEP 226 invariants).

Strictly mocked. Zero external network calls. Zero real broker connections.
"""

import os
import sys
import time
import json
import asyncio
import logging
import threading
import unittest
from typing import Dict, List, Set, Any, Optional
from unittest.mock import patch, MagicMock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.stream_manager import MarketBroadcaster, MarketStreamManager
from market.paytm_websocket import PaytmLiveBroadcast
from market.paytm_auth_manager import PaytmAuthManager
from market.paytm_provider import PaytmMoneyProvider
from market.dhan_provider import DhanProvider


SYMBOL_MAP: Dict[str, str] = {
    "RELIANCE": "2885",
    "TCS": "11536",
    "INFY": "1594",
    "HDFCBANK": "1333",
}

BSE_SYMBOL_MAP: Dict[str, str] = {
    "TCS": "532540",
    "TCS.BO": "532540",
    "RELIANCE": "500325",
    "RELIANCE.BO": "500325",
    "INFY": "500209",
    "INFY.BO": "500209",
    "HDFCBANK": "500180",
    "HDFCBANK.BO": "500180",
    "532540": "532540",
    "500325": "500325",
}


class BaseBroadcasterTestCase(unittest.IsolatedAsyncioTestCase):
    """Base setup guaranteeing strict isolation and no leaked background threads."""

    async def asyncSetUp(self):
        self._urlretrieve_patcher = patch(
            "urllib.request.urlretrieve",
            side_effect=RuntimeError("Network access forbidden in unit tests"),
        )
        self._urlretrieve_patcher.start()

        self._orig_bse_sym_to_id = dict(DhanProvider._bse_symbol_to_security_id)
        self._orig_bse_id_to_meta = dict(DhanProvider._bse_security_id_to_metadata)
        DhanProvider._bse_symbol_to_security_id = dict(BSE_SYMBOL_MAP)
        DhanProvider._bse_security_id_to_metadata = {
            sec_id: {"SEM_SMST_SECURITY_ID": sec_id, "SEM_EXM_EXCH_ID": "BSE"}
            for sec_id in ("532540", "500325", "500209", "500180")
        }

        PaytmLiveBroadcast._instance = None
        MarketBroadcaster.reset_for_testing()

        self._orig_env = dict(os.environ)
        # Clear any live broker env variables for hermetic testing
        for k in [
            "PAYTM_API_KEY",
            "PAYTM_API_SECRET",
            "PAYTM_REQUEST_TOKEN",
            "PAYTM_ACCESS_TOKEN",
            "PAYTM_PUBLIC_ACCESS_TOKEN",
            "PAYTM_READ_ACCESS_TOKEN",
        ]:
            os.environ.pop(k, None)

        self._pb = PaytmLiveBroadcast.get_instance()
        self._auth = PaytmAuthManager.get_instance()
        self.broadcaster = MarketBroadcaster.get_instance()

        self.upstream_subscribed: List[List[str]] = []
        self.upstream_unsubscribed: List[List[str]] = []
        self._orig_pb_sub = self._pb.subscribe
        self._orig_pb_unsub = self._pb.unsubscribe

        self._pb.subscribe = lambda sids: self.upstream_subscribed.append(list(sids))
        self._pb.unsubscribe = lambda sids: self.upstream_unsubscribed.append(list(sids))

    async def asyncTearDown(self):
        try:
            if self.broadcaster.is_running:
                await self.broadcaster.stop()
        finally:
            self._urlretrieve_patcher.stop()
            DhanProvider._bse_symbol_to_security_id = self._orig_bse_sym_to_id
            DhanProvider._bse_security_id_to_metadata = self._orig_bse_id_to_meta

            self._pb.subscribe = self._orig_pb_sub
            self._pb.unsubscribe = self._orig_pb_unsub

            # Join any connect thread that might be running
            worker_t = getattr(self.broadcaster, "_broker_connect_thread", None)
            if worker_t and worker_t.is_alive():
                worker_t.join(timeout=1.0)

            MarketBroadcaster.reset_for_testing()
            PaytmLiveBroadcast._instance = None

            os.environ.clear()
            os.environ.update(self._orig_env)

    def _assert_invariants(self):
        with self.broadcaster._lock:
            for sid, count in self.broadcaster._upstream_ref_counts.items():
                self.assertGreater(count, 0, f"Non-positive ref count for {sid}: {count}")
                subs = self.broadcaster._upstream_subscribers.get(sid, set())
                self.assertEqual(
                    count,
                    len(subs),
                    f"Ref count mismatch for {sid}: count={count}, subscribers={subs}",
                )
            self.assertEqual(
                set(self.broadcaster._upstream_ref_counts.keys()),
                set(self.broadcaster._upstream_subscribers.keys()),
            )


# ═════════════════════════════════════════════════════════════════════════════
# 1. Cold-start credential validation
# ═════════════════════════════════════════════════════════════════════════════

class TestStep229CredentialValidation(BaseBroadcasterTestCase):
    """Tests covering credential safety and detection in cold-start broker flows."""

    def test_01_authenticated_public_token_permits_connection(self):
        """1.1 Valid authenticated Paytm public access token permits connection initialization."""
        with patch.object(self._auth, "is_authenticated", return_value=True), \
             patch.object(self._auth, "public_access_token", "eyJhbGciOiJIUzI1NiJ9.valid_jwt_payload"):
            self.assertTrue(self.broadcaster._has_valid_broker_credentials())

    def test_02_complete_oauth_credentials_permit_connection_flow(self):
        """1.2 Complete valid OAuth credentials permit connection even if not currently authenticated."""
        with patch.object(self._auth, "is_authenticated", return_value=False), \
             patch.object(self._auth, "api_key", "461586a1b2c3"), \
             patch.object(self._auth, "api_secret", "sec9988776655"), \
             patch.object(self._auth, "request_token", "req1122334455"), \
             patch.object(self._auth, "public_access_token", None):
            self.assertTrue(self.broadcaster._has_valid_broker_credentials())

    async def test_03_missing_credentials_prevent_connect(self):
        """1.3 Missing credentials fail validation and prevent provider.connect()."""
        connect_called = []
        with patch.object(self._auth, "is_authenticated", return_value=False), \
             patch.object(self._auth, "api_key", ""), \
             patch.object(self._auth, "api_secret", None), \
             patch.object(self._auth, "request_token", "  "), \
             patch.object(self._auth, "public_access_token", None), \
             patch.object(PaytmMoneyProvider, "connect", lambda s: connect_called.append(1) or True):
            self.assertFalse(self.broadcaster._has_valid_broker_credentials())
            self.broadcaster.start(asyncio.get_running_loop())
            res = self.broadcaster._ensure_upstream_connected()
            self.assertFalse(res)
            self.assertEqual(connect_called, [])

    def test_04_placeholder_and_incomplete_credentials_fail_safely(self):
        """1.4 Placeholder and partial credentials fail validation safely."""
        placeholders = [
            "MOCK_PUBLIC_ACCESS_TOKEN",
            "YOUR_PAYTM_ACCESS_TOKEN",
            "YOUR_API_KEY",
            "   ",
            "",
            None,
        ]
        for ph in placeholders:
            self.assertFalse(
                self.broadcaster._is_valid_credential_value(ph),
                f"Placeholder '{ph}' should be considered invalid",
            )

        # Incomplete OAuth (e.g. missing request_token)
        with patch.object(self._auth, "is_authenticated", return_value=False), \
             patch.object(self._auth, "api_key", "valid_key"), \
             patch.object(self._auth, "api_secret", "valid_secret"), \
             patch.object(self._auth, "request_token", None):
            self.assertFalse(self.broadcaster._has_valid_broker_credentials())

    async def test_05_credential_validation_does_not_expose_secrets_in_logs(self):
        """1.5 Secret credential values are never logged during validation or connection attempts."""
        secret_key = "TOP_SECRET_PAYTM_KEY_99999"
        secret_jwt = "TOP_SECRET_JWT_TOKEN_88888"

        with patch.object(self._auth, "is_authenticated", return_value=False), \
             patch.object(self._auth, "api_key", secret_key), \
             patch.object(self._auth, "api_secret", ""), \
             patch.object(self._auth, "request_token", ""), \
             patch.object(self._auth, "public_access_token", secret_jwt):

            with self.assertLogs("MarketStreamManager", level="DEBUG") as log_capture:
                self.broadcaster.start(asyncio.get_running_loop())
                self.broadcaster._ensure_upstream_connected()

            for record in log_capture.output:
                self.assertNotIn(secret_key, record, "API secret key leaked in log record")
                self.assertNotIn(secret_jwt, record, "JWT token leaked in log record")

    async def test_06_missing_credentials_do_not_create_repeated_connection_attempts(self):
        """1.6 Missing credentials log warning once and do not spin in an uncontrolled connect loop."""
        with patch.object(self._auth, "is_authenticated", return_value=False), \
             patch.object(self._auth, "api_key", ""), \
             patch.object(self._auth, "api_secret", ""), \
             patch.object(self._auth, "request_token", ""), \
             patch.object(self._auth, "public_access_token", ""):

            self.broadcaster.start(asyncio.get_running_loop())
            self.assertFalse(self.broadcaster._ensure_upstream_connected())
            self.assertTrue(self.broadcaster._missing_creds_logged)

            # Subsequent checks should exit early without attempting thread launches
            self.assertFalse(self.broadcaster._ensure_upstream_connected())
            self.assertFalse(self.broadcaster._broker_connect_in_flight)
            self.assertIsNone(self.broadcaster._broker_connect_thread)


# ═════════════════════════════════════════════════════════════════════════════
# 2. Single-flight connection behavior
# ═════════════════════════════════════════════════════════════════════════════

class TestStep229SingleFlightConnection(BaseBroadcasterTestCase):
    """Tests covering single-flight execution, deduplication, cooldown, and error recovery."""

    async def test_07_concurrent_start_and_subscribe_initiate_single_connect(self):
        """2.1 Concurrent start() and first subscribe_topics() initiate only one provider.connect() attempt."""
        connect_tids = []
        connect_started = threading.Event()
        finish_connect = threading.Event()

        def mock_connect(provider_self):
            connect_tids.append(threading.get_ident())
            connect_started.set()
            finish_connect.wait(timeout=2.0)
            return True

        with patch.object(self._auth, "is_authenticated", return_value=True), \
             patch.object(self._auth, "public_access_token", "jwt_abc_123"), \
             patch.object(PaytmMoneyProvider, "connect", mock_connect), \
             patch.object(PaytmMoneyProvider, "_get_security_id", lambda s, sym: SYMBOL_MAP.get(sym, sym)):

            self.broadcaster.start(asyncio.get_running_loop())
            self.assertTrue(connect_started.wait(timeout=1.0), "Connect worker did not start")

            await self.broadcaster.register_client("c1")
            # Concurrently call start() again and subscribe
            self.broadcaster.start(asyncio.get_running_loop())
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE"])

            finish_connect.set()
            # Allow background worker thread to finish
            for _ in range(50):
                if not self.broadcaster._broker_connect_in_flight:
                    break
                await asyncio.sleep(0.01)

        self.assertEqual(len(connect_tids), 1, f"Expected 1 provider.connect() call, got {len(connect_tids)}")
        # Verify provider.connect was called off the event loop
        loop_tid = threading.get_ident()
        self.assertNotEqual(connect_tids[0], loop_tid, "provider.connect() must not execute on event loop thread")

    async def test_08_multiple_subscribers_during_inflight_connect_do_not_duplicate_threads(self):
        """2.2 Multiple clients subscribing during in-flight connection do not launch duplicate threads."""
        connect_call_count = 0
        connect_lock = threading.Lock()
        started_event = threading.Event()
        release_event = threading.Event()

        def slow_connect(provider_self):
            nonlocal connect_call_count
            with connect_lock:
                connect_call_count += 1
            started_event.set()
            release_event.wait(timeout=2.0)
            return True

        with patch.object(self._auth, "is_authenticated", return_value=True), \
             patch.object(self._auth, "public_access_token", "jwt_token_valid"), \
             patch.object(PaytmMoneyProvider, "connect", slow_connect), \
             patch.object(PaytmMoneyProvider, "_get_security_id", lambda s, sym: SYMBOL_MAP.get(sym, sym)):

            self.broadcaster.start(asyncio.get_running_loop())
            self.assertTrue(started_event.wait(timeout=1.0))

            for i in range(5):
                cid = f"client_{i}"
                await self.broadcaster.register_client(cid)
                await self.broadcaster.subscribe_topics(cid, [f"TCS", f"RELIANCE"])

            release_event.set()
            for _ in range(50):
                if not self.broadcaster._broker_connect_in_flight:
                    break
                await asyncio.sleep(0.01)

        self.assertEqual(connect_call_count, 1, "Only a single connection thread must run")

    async def test_09_connected_broker_does_not_trigger_redundant_connect(self):
        """2.3 Existing connected PaytmLiveBroadcast does not trigger connect()."""
        connect_called = []
        with patch.object(self._pb, "is_connected", return_value=True), \
             patch.object(self._auth, "is_authenticated", return_value=True), \
             patch.object(self._auth, "public_access_token", "jwt_123"), \
             patch.object(PaytmMoneyProvider, "connect", lambda s: connect_called.append(1) or True):

            self.broadcaster.start(asyncio.get_running_loop())
            res = self.broadcaster._ensure_upstream_connected()
            self.assertFalse(res)
            self.assertEqual(connect_called, [])

    async def test_10_failed_connect_resets_inflight_and_records_failure_ts(self):
        """2.4 Failed connection resets in-flight flag and sets failure timestamp."""
        failed_event = threading.Event()

        def fail_connect(provider_self):
            failed_event.set()
            return False

        with patch.object(self._auth, "is_authenticated", return_value=True), \
             patch.object(self._auth, "public_access_token", "jwt_123"), \
             patch.object(PaytmMoneyProvider, "connect", fail_connect):

            self.broadcaster.start(asyncio.get_running_loop())
            self.assertTrue(failed_event.wait(timeout=1.0))

            for _ in range(50):
                if not self.broadcaster._broker_connect_in_flight:
                    break
                await asyncio.sleep(0.01)

            self.assertFalse(self.broadcaster._broker_connect_in_flight)
            self.assertGreater(self.broadcaster._last_broker_connect_failure_ts, 0.0)

    async def test_11_failed_connect_respects_30s_cooldown(self):
        """2.5 Failed connection respects 30-second cooldown threshold before retrying."""
        connect_attempts = []

        def fail_connect(provider_self):
            connect_attempts.append(time.monotonic())
            return False

        with patch.object(self._auth, "is_authenticated", return_value=True), \
             patch.object(self._auth, "public_access_token", "jwt_123"), \
             patch.object(PaytmMoneyProvider, "connect", fail_connect):

            self.broadcaster.start(asyncio.get_running_loop())
            for _ in range(50):
                if connect_attempts and not self.broadcaster._broker_connect_in_flight:
                    break
                await asyncio.sleep(0.01)

            self.assertEqual(len(connect_attempts), 1)

            # Attempting connect within cooldown must be rejected
            res = self.broadcaster._ensure_upstream_connected()
            self.assertFalse(res)
            self.assertEqual(len(connect_attempts), 1)

    async def test_12_connect_can_be_retried_after_cooldown_expires(self):
        """2.6 Connection attempt succeeds after 30-second cooldown expires."""
        connect_attempts = []
        allow_finish = threading.Event()

        def mock_connect(provider_self):
            connect_attempts.append(time.monotonic())
            allow_finish.wait(timeout=1.0)
            return True

        with patch.object(self._auth, "is_authenticated", return_value=True), \
             patch.object(self._auth, "public_access_token", "jwt_123"), \
             patch.object(PaytmMoneyProvider, "connect", mock_connect):

            self.broadcaster.start(asyncio.get_running_loop())
            allow_finish.set()

            for _ in range(50):
                if connect_attempts and not self.broadcaster._broker_connect_in_flight:
                    break
                await asyncio.sleep(0.01)

            self.assertEqual(len(connect_attempts), 1)

            # Simulate cooldown expiry by shifting failure timestamp backward by 35 seconds
            with self.broadcaster._lock:
                self.broadcaster._last_broker_connect_failure_ts = time.monotonic() - 35.0

            allow_finish.clear()
            res = self.broadcaster._ensure_upstream_connected()
            self.assertTrue(res)
            allow_finish.set()

            for _ in range(50):
                if len(connect_attempts) >= 2 and not self.broadcaster._broker_connect_in_flight:
                    break
                await asyncio.sleep(0.01)

            self.assertEqual(len(connect_attempts), 2)

    async def test_13_daemon_worker_behavior_and_safe_cleanup(self):
        """2.7 Connect worker thread is created with daemon=True and named 'PaytmColdStartConnect'."""
        started_event = threading.Event()
        release_event = threading.Event()

        def block_worker(provider_self):
            started_event.set()
            release_event.wait(timeout=2.0)
            return True

        with patch.object(self._auth, "is_authenticated", return_value=True), \
             patch.object(self._auth, "public_access_token", "jwt_123"), \
             patch.object(PaytmMoneyProvider, "connect", block_worker):

            self.broadcaster.start(asyncio.get_running_loop())
            self.assertTrue(started_event.wait(timeout=1.0))

            t = self.broadcaster._broker_connect_thread
            self.assertIsNotNone(t)
            self.assertTrue(t.daemon)
            self.assertEqual(t.name, "PaytmColdStartConnect")

            release_event.set()
            t.join(timeout=1.0)
            self.assertFalse(t.is_alive())


# ═════════════════════════════════════════════════════════════════════════════
# 3. Queued subscription replay
# ═════════════════════════════════════════════════════════════════════════════

class TestStep229QueuedSubscriptionReplay(BaseBroadcasterTestCase):
    """Tests verifying disconnected subscriptions are recorded and safely replayed on broker connect."""

    async def test_14_subscriptions_while_disconnected_are_recorded_in_broadcaster_and_upstream(self):
        """3.1 Subscriptions created while Paytm is disconnected remain recorded."""
        self.assertFalse(self._pb.is_connected())

        await self.broadcaster.register_client("c1")
        with patch.object(PaytmMoneyProvider, "_get_security_id", lambda s, sym: SYMBOL_MAP.get(sym, sym)):
            subs = await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "TCS"])

        self.assertEqual(subs, ["RELIANCE", "TCS"])
        self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 1, "11536": 1})
        self.assertEqual(self.upstream_subscribed, [["2885", "11536"]])
        self._assert_invariants()

    async def test_15_simulated_on_open_replays_active_instruments(self):
        """3.2 Simulate PaytmLiveBroadcast._on_open() replaying recorded subscriptions over WebSocket."""
        # Record subscriptions while disconnected
        await self.broadcaster.register_client("c1")
        with patch.object(PaytmMoneyProvider, "_get_security_id", lambda s, sym: SYMBOL_MAP.get(sym, sym)):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "TCS"])

        # Create real subscription state inside _pb
        self._pb.subscribed_instruments.add("2885")
        self._pb.subscribed_instruments.add("11536")

        sent_payloads = []
        fake_ws = MagicMock()
        fake_ws.send = lambda text: sent_payloads.append(json.loads(text))

        # Invoke actual PaytmLiveBroadcast on-open lifecycle handler
        self._pb.ws = fake_ws
        self._pb._on_open(fake_ws)

        self.assertTrue(self._pb.is_connected())
        self.assertEqual(len(sent_payloads), 1)
        payload = sent_payloads[0]
        self.assertIsInstance(payload, list)
        self.assertEqual(len(payload), 2)
        expected_2885 = {
            "actionType": "ADD",
            "modeType": "LTP",
            "scripType": "EQUITY",
            "exchangeType": "NSE",
            "scripId": "2885",
        }
        expected_11536 = {
            "actionType": "ADD",
            "modeType": "LTP",
            "scripType": "EQUITY",
            "exchangeType": "NSE",
            "scripId": "11536",
        }
        self.assertIn(expected_2885, payload)
        self.assertIn(expected_11536, payload)

    async def test_16_duplicate_ids_not_unnecessarily_replayed(self):
        """3.3 Duplicate topic aliases do not generate duplicate replay entries."""
        await self.broadcaster.register_client("c1")
        with patch.object(PaytmMoneyProvider, "_get_security_id", lambda s, sym: SYMBOL_MAP.get(sym, sym)):
            # Same sec_id under multiple aliases
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "RELIANCE.NS", "2885", "ticker:2885"])

        self._pb.subscribed_instruments.add("2885")
        sent_payloads = []
        fake_ws = MagicMock()
        fake_ws.send = lambda text: sent_payloads.append(json.loads(text))

        self._pb.ws = fake_ws
        self._pb._on_open(fake_ws)

        self.assertEqual(len(sent_payloads), 1)
        payload = sent_payloads[0]
        self.assertIsInstance(payload, list)
        expected_2885 = {
            "actionType": "ADD",
            "modeType": "LTP",
            "scripType": "EQUITY",
            "exchangeType": "NSE",
            "scripId": "2885",
        }
        self.assertEqual(payload, [expected_2885])

    async def test_17_unsubscribed_instruments_not_resurrected_on_open(self):
        """3.4 Unsubscribed instruments prior to connection are never resurrected on connection open."""
        await self.broadcaster.register_client("c1")
        with patch.object(PaytmMoneyProvider, "_get_security_id", lambda s, sym: SYMBOL_MAP.get(sym, sym)):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "TCS"])
            self._pb.subscribed_instruments.update(["2885", "11536"])

            # Unsubscribe RELIANCE
            await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE"])
            self._pb.subscribed_instruments.discard("2885")

        sent_payloads = []
        fake_ws = MagicMock()
        fake_ws.send = lambda text: sent_payloads.append(json.loads(text))

        self._pb.ws = fake_ws
        self._pb._on_open(fake_ws)

        self.assertEqual(len(sent_payloads), 1)
        payload = sent_payloads[0]
        self.assertIsInstance(payload, list)
        expected_11536 = {
            "actionType": "ADD",
            "modeType": "LTP",
            "scripType": "EQUITY",
            "exchangeType": "NSE",
            "scripId": "11536",
        }
        unwanted_2885 = {
            "actionType": "ADD",
            "modeType": "LTP",
            "scripType": "EQUITY",
            "exchangeType": "NSE",
            "scripId": "2885",
        }
        self.assertEqual(payload, [expected_11536])
        self.assertNotIn(unwanted_2885, payload)
        self.assertTrue(all(item.get("scripId") != "2885" for item in payload))

    async def test_18_step226_invariants_preserved_during_and_after_replay(self):
        """3.5 Client ownership and ref-count invariants hold through full offline-to-online lifecycle."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")

        with patch.object(PaytmMoneyProvider, "_get_security_id", lambda s, sym: SYMBOL_MAP.get(sym, sym)):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE"])
            await self.broadcaster.subscribe_topics("c2", ["RELIANCE.NS", "TCS"])

            self._assert_invariants()
            self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 2, "11536": 1})

            # Simulate connect
            self._pb._connected = True

            # Unregister c1 -> ref count for 2885 decrements to 1; 11536 stays at 1
            await self.broadcaster.unregister_client("c1")
            self._assert_invariants()
            self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 1, "11536": 1})

            # Unregister c2 -> all clean up
            await self.broadcaster.unregister_client("c2")
            self._assert_invariants()
            self.assertEqual(self.broadcaster._upstream_ref_counts, {})


# ═════════════════════════════════════════════════════════════════════════════
# 4. Async instrument lookup
# ═════════════════════════════════════════════════════════════════════════════

class TestStep229AsyncInstrumentLookup(BaseBroadcasterTestCase):
    """Tests verifying blocking instrument lookup is offloaded outside the event loop thread."""

    async def test_19_cached_symbols_and_numeric_sec_ids_use_fast_path(self):
        """4.1 Numeric security IDs, control topics, and cached mappings do not invoke thread offload."""
        await self.broadcaster.register_client("c1")

        with self.broadcaster._lock:
            self.broadcaster._symbol_to_sec_id["CACHEDSYM"] = "7777"

        with patch("asyncio.to_thread") as mock_to_thread:
            # Numeric, control topic, and pre-cached
            res = await self.broadcaster._resolve_security_ids_async(["2885", "*", "GLOBAL", "CACHEDSYM"])
            mock_to_thread.assert_not_called()
            self.assertEqual(res["2885"], "2885")
            self.assertEqual(res["*"], "*")
            self.assertEqual(res["GLOBAL"], "GLOBAL")
            self.assertEqual(res["CACHEDSYM"], "7777")

    async def test_20_uncached_lookup_executes_on_worker_thread(self):
        """4.2 Uncached instrument resolution runs on a worker thread outside the asyncio event loop."""
        await self.broadcaster.register_client("c1")
        loop_tid = threading.get_ident()
        lookup_tids = []

        def mock_lookup(provider_self, sym):
            lookup_tids.append(threading.get_ident())
            return SYMBOL_MAP.get(sym, sym)

        with patch.object(PaytmMoneyProvider, "_get_security_id", mock_lookup):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE"])

        self.assertEqual(len(lookup_tids), 1)
        self.assertNotEqual(lookup_tids[0], loop_tid, "Instrument lookup executed on the asyncio event loop thread!")

    async def test_21_subscribe_unsubscribe_unregister_all_use_offloaded_resolver(self):
        """4.3 subscribe_topics, unsubscribe_topics, and unregister_client all use offloaded resolver."""
        await self.broadcaster.register_client("c1")
        loop_tid = threading.get_ident()
        lookup_tids = []

        def mock_lookup(provider_self, sym):
            lookup_tids.append(threading.get_ident())
            return {"SUB_TEST": "1001", "UNSUB_TEST": "1002", "UNREG_TEST": "1003"}.get(sym, sym)

        with patch.object(PaytmMoneyProvider, "_get_security_id", mock_lookup):
            # 1. Subscribe
            await self.broadcaster.subscribe_topics("c1", ["SUB_TEST"])

            # 2. Unsubscribe uncached
            # Inject uncached topic into client subs without sec_id mapping
            with self.broadcaster._lock:
                self.broadcaster._client_topics["c1"].add("UNSUB_TEST")
            await self.broadcaster.unsubscribe_topics("c1", ["UNSUB_TEST"])

            # 3. Unregister client with uncached owned topic
            with self.broadcaster._lock:
                self.broadcaster._client_topics["c1"].add("UNREG_TEST")
            await self.broadcaster.unregister_client("c1")

        self.assertEqual(len(lookup_tids), 3)
        for tid in lookup_tids:
            self.assertNotEqual(tid, loop_tid, "Offloaded resolver ran synchronously on event loop")

    async def test_22_delayed_lookup_keeps_event_loop_responsive(self):
        """4.4 Delayed instrument resolution does not block concurrent coroutines on the event loop."""
        await self.broadcaster.register_client("c1")
        loop_ticks = []

        def slow_lookup(provider_self, sym):
            time.sleep(0.04)
            return "8888"

        async def concurrent_ticker():
            for i in range(4):
                loop_ticks.append(i)
                await asyncio.sleep(0.008)

        with patch.object(PaytmMoneyProvider, "_get_security_id", slow_lookup):
            await asyncio.gather(
                self.broadcaster.subscribe_topics("c1", ["SLOWCO"]),
                concurrent_ticker(),
            )

        self.assertEqual(loop_ticks, [0, 1, 2, 3], "Event loop was blocked by slow instrument lookup!")

    async def test_23_broadcaster_lock_not_held_across_await(self):
        """4.5 Broadcaster lock is NOT held while awaiting offloaded resolution."""
        await self.broadcaster.register_client("c1")
        lock_held_during_lookup = []

        def check_lock(provider_self, sym):
            lock_held_during_lookup.append(self.broadcaster._lock.locked())
            return "9999"

        with patch.object(PaytmMoneyProvider, "_get_security_id", check_lock):
            await self.broadcaster.subscribe_topics("c1", ["CHECK_LOCK_SYM"])

        self.assertEqual(lock_held_during_lookup, [False], "Broadcaster _lock was held during provider lookup!")

    async def test_24_failed_lookup_does_not_corrupt_state(self):
        """4.6 Exception during instrument resolution fails safely without corrupting subscription state."""
        await self.broadcaster.register_client("c1")

        def buggy_lookup(provider_self, sym):
            raise RuntimeError("Database/CSV corrupted during instrument lookup")

        with patch.object(PaytmMoneyProvider, "_get_security_id", buggy_lookup):
            # Broadcaster catches lookup error and falls back to clean symbol
            subs = await self.broadcaster.subscribe_topics("c1", ["BUGGYSYM"])
            self.assertEqual(subs, ["BUGGYSYM"])
            # Invariants still intact
            self._assert_invariants()

            # Unregister client also recovers safely
            await self.broadcaster.unregister_client("c1")
            self._assert_invariants()

    async def test_25_alias_normalization_and_unmapped_fallback_correct(self):
        """4.7 Case, whitespace, prefixes (.NS, .BO, TICKER:) and fallback work as expected."""
        await self.broadcaster.register_client("c1")

        with patch.object(PaytmMoneyProvider, "_get_security_id", lambda s, sym: SYMBOL_MAP.get(sym, sym)):
            subs = await self.broadcaster.subscribe_topics(
                "c1",
                ["  reliance.ns  ", "TCS.BO", "ticker:infy", "UNKNOWN_CORP"],
            )

        self.assertEqual(subs, ["RELIANCE.NS", "TCS.BO", "TICKER:INFY", "UNKNOWN_CORP"])

        # 1. Verify symbol resolution and exchange identity separation
        # RELIANCE.NS maps to NSE 2885; INFY maps to NSE 1594; UNKNOWN_CORP falls back to clean symbol
        self.assertIn("2885", self.broadcaster._upstream_ref_counts)
        self.assertIn("1594", self.broadcaster._upstream_ref_counts)
        self.assertIn("UNKNOWN_CORP", self.broadcaster._upstream_ref_counts)
        # TCS.BO resolves to exchange-qualified BSE:532540, NOT NSE 11536
        self.assertIn("BSE:532540", self.broadcaster._upstream_ref_counts)
        self.assertNotIn("11536", self.broadcaster._upstream_ref_counts)
        self.assertEqual(self.broadcaster._upstream_ref_counts["BSE:532540"], 1)
        self.assertEqual(self.broadcaster._upstream_subscribers.get("BSE:532540"), {"c1"})
        self.assertEqual(self.broadcaster._client_topic_sec_ids["c1"]["TCS.BO"], "BSE:532540")
        self._assert_invariants()

        # 2. Verify upstream Paytm safety gate: BSE:532540 never sent to Paytm subscribe
        flat_upstream_sub = [sid for batch in self.upstream_subscribed for sid in batch]
        self.assertIn("2885", flat_upstream_sub)
        self.assertIn("1594", flat_upstream_sub)
        self.assertNotIn("BSE:532540", flat_upstream_sub)
        self.assertNotIn("532540", flat_upstream_sub)

        # 3. Verify BSE-only subscription on second client does not trigger Paytm connection
        await self.broadcaster.register_client("c2")
        with patch.object(self.broadcaster, "_ensure_upstream_connected") as mock_connect:
            c2_subs = await self.broadcaster.subscribe_topics("c2", ["TCS.BO"])
            self.assertEqual(c2_subs, ["TCS.BO"])
            mock_connect.assert_not_called()

        self.assertEqual(self.broadcaster._upstream_ref_counts["BSE:532540"], 2)
        self.assertEqual(self.broadcaster._upstream_subscribers.get("BSE:532540"), {"c1", "c2"})
        self._assert_invariants()

        # 4. Verify BSE cleanup does not call PaytmLiveBroadcast.unsubscribe()
        self.upstream_unsubscribed.clear()
        await self.broadcaster.unsubscribe_topics("c2", ["TCS.BO"])
        self.assertEqual(self.upstream_unsubscribed, [])
        self.assertEqual(self.broadcaster._upstream_ref_counts["BSE:532540"], 1)
        self.assertEqual(self.broadcaster._upstream_subscribers.get("BSE:532540"), {"c1"})
        self._assert_invariants()

        # 5. Verify unregistering c1 releases NSE upstream while withholding BSE:532540
        self.upstream_unsubscribed.clear()
        await self.broadcaster.unregister_client("c1")
        flat_unsub = [sid for batch in self.upstream_unsubscribed for sid in batch]
        self.assertIn("2885", flat_unsub)
        self.assertIn("1594", flat_unsub)
        self.assertNotIn("BSE:532540", flat_unsub)
        self.assertNotIn("532540", flat_unsub)

        # 6. Verify full cleanup and idempotence: no BSE subscription leaks
        await self.broadcaster.unregister_client("c2")
        self.assertEqual(self.broadcaster._upstream_ref_counts, {})
        self.assertEqual(self.broadcaster._upstream_subscribers, {})
        self._assert_invariants()

        # Repeated unregister remains idempotent
        await self.broadcaster.unregister_client("c1")
        await self.broadcaster.unregister_client("c2")
        self.assertEqual(self.broadcaster._upstream_ref_counts, {})
        self._assert_invariants()


# ═════════════════════════════════════════════════════════════════════════════
# 5. Broadcaster concurrency and telemetry
# ═════════════════════════════════════════════════════════════════════════════

class TestStep229BroadcasterConcurrencyTelemetry(BaseBroadcasterTestCase):
    """Tests verifying thread-safety under simultaneous tick dispatch, alias mutation, and telemetry reads."""

    async def test_26_concurrent_tick_dispatch_and_symbol_map_mutation(self):
        """5.1 Tick dispatch while _sec_id_to_symbols is mutated under lock does not raise collection error."""
        self.broadcaster.start(asyncio.get_running_loop())
        q = await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["2885"])

        stop_event = threading.Event()
        errors = []

        def alias_mutator():
            try:
                i = 0
                while not stop_event.is_set():
                    with self.broadcaster._lock:
                        self.broadcaster._sec_id_to_symbols.setdefault("2885", set()).add(f"ALIAS_{i % 30}")
                    time.sleep(0.0005)
                    i += 1
            except Exception as e:
                errors.append(e)

        t = threading.Thread(target=alias_mutator, daemon=True)
        t.start()

        try:
            for i in range(80):
                await self.broadcaster._dispatch_to_clients({
                    "data": [{"security_id": "2885", "last_price": 2800.0 + i, "volume": 100}]
                })
                await asyncio.sleep(0.001)
        finally:
            stop_event.set()
            t.join(timeout=1.0)

        self.assertEqual(errors, [], f"Collection mutation error occurred: {errors}")
        self.assertGreater(q.qsize(), 0)

    async def test_27_concurrent_subscribe_unsubscribe_and_get_stats(self):
        """5.2 Concurrent subscription changes and get_stats() calls do not deadlock or fail."""
        self.broadcaster.start(asyncio.get_running_loop())
        q = await self.broadcaster.register_client("c1")
        stop_event = threading.Event()
        stats_errors = []

        def stats_poller():
            try:
                while not stop_event.is_set():
                    stats = self.broadcaster.get_stats()
                    self.assertIsInstance(stats, dict)
                    time.sleep(0.001)
            except Exception as e:
                stats_errors.append(e)

        t = threading.Thread(target=stats_poller, daemon=True)
        t.start()

        try:
            with patch.object(PaytmMoneyProvider, "_get_security_id", lambda s, sym: SYMBOL_MAP.get(sym, sym)):
                for _ in range(25):
                    await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "TCS"])
                    await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE"])
                    await asyncio.sleep(0.001)
        finally:
            stop_event.set()
            t.join(timeout=1.0)

        self.assertEqual(stats_errors, [], f"get_stats() errors: {stats_errors}")

    async def test_28_client_snapshots_safe_during_registration_churn(self):
        """5.3 Client snapshots remain safe and consistent during rapid registration and unregistration."""
        self.broadcaster.start(asyncio.get_running_loop())
        stay_q = await self.broadcaster.register_client("stay")
        await self.broadcaster.subscribe_topics("stay", ["2885"])

        async def churn_task(idx):
            cid = f"churn_{idx}"
            q = await self.broadcaster.register_client(cid)
            await self.broadcaster.subscribe_topics(cid, ["2885"])
            await asyncio.sleep(0.001)
            await self.broadcaster.unregister_client(cid)

        # Dispatch ticks concurrently with client churn
        churn_coros = [churn_task(i) for i in range(10)]

        async def tick_dispatcher():
            for i in range(30):
                await self.broadcaster._dispatch_to_clients({
                    "data": [{"security_id": "2885", "last_price": 2850.0 + i}]
                })
                await asyncio.sleep(0.001)

        await asyncio.gather(*churn_coros, tick_dispatcher())
        self.assertGreater(stay_q.qsize(), 0)

    async def test_29_queue_overflow_continues_isolating_slow_clients(self):
        """5.4 Slow client with full queue drops oldest event without impacting fast client."""
        self.broadcaster.start(asyncio.get_running_loop())
        # Create small queues: fast has plenty of room, slow has capacity of 2
        fast_q = await self.broadcaster.register_client("fast_client", queue_size=100)
        slow_q = await self.broadcaster.register_client("slow_client", queue_size=2)

        await self.broadcaster.subscribe_topics("fast_client", ["2885"])
        await self.broadcaster.subscribe_topics("slow_client", ["2885"])

        # Push 6 ticks
        for i in range(6):
            await self.broadcaster._dispatch_to_clients({
                "data": [{"security_id": "2885", "last_price": 100.0 + i}]
            })

        # Fast client received all 6
        self.assertEqual(fast_q.qsize(), 6)

        # Slow client queue is bounded at 2 and dropped 4
        self.assertEqual(slow_q.qsize(), 2)
        stats = self.broadcaster.get_stats()
        self.assertGreaterEqual(stats["client_dropped"], 4)

    async def test_30_shared_statistics_and_properties_consistent(self):
        """5.5 active_client_count and is_running properties reflect locked state correctly."""
        self.broadcaster.start(asyncio.get_running_loop())
        self.assertTrue(self.broadcaster.is_running)
        self.assertEqual(self.broadcaster.active_client_count, 0)

        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")
        self.assertEqual(self.broadcaster.active_client_count, 2)

        stats = self.broadcaster.get_stats()
        self.assertEqual(stats["active_clients"], 2)
        self.assertTrue(stats["running"])

        await self.broadcaster.unregister_client("c1")
        self.assertEqual(self.broadcaster.active_client_count, 1)


# ═════════════════════════════════════════════════════════════════════════════
# 6. Lifecycle and regression
# ═════════════════════════════════════════════════════════════════════════════

class TestStep229LifecycleAndRegression(BaseBroadcasterTestCase):
    """Tests covering start/stop idempotency, MarketStreamManager compatibility, and STEP 226 invariants."""

    async def test_31_start_is_idempotent(self):
        """6.1 start() called multiple times on the same loop does not re-create worker task."""
        loop = asyncio.get_running_loop()
        self.broadcaster.start(loop)
        task1 = self.broadcaster._worker_task
        self.assertIsNotNone(task1)

        self.broadcaster.start(loop)
        task2 = self.broadcaster._worker_task
        self.assertIs(task1, task2)

    async def test_32_stop_cancels_worker_and_resets_queue_cleanly(self):
        """6.2 stop() cancels worker task and cleanly resets loop and ingress queue."""
        self.broadcaster.start(asyncio.get_running_loop())
        await self.broadcaster.stop()
        self.assertFalse(self.broadcaster.is_running)
        self.assertIsNone(self.broadcaster._worker_task)
        self.assertIsNone(self.broadcaster._ingress_queue)
        self.assertIsNone(self.broadcaster._loop)

    async def test_33_repeated_stop_is_safe(self):
        """6.3 Calling stop() repeatedly does not raise errors or leave dirty state."""
        self.broadcaster.start(asyncio.get_running_loop())
        await self.broadcaster.stop()
        await self.broadcaster.stop()
        self.assertFalse(self.broadcaster.is_running)

    async def test_34_market_stream_manager_compatibility(self):
        """6.4 MarketStreamManager public APIs and get_status() remain 100% backward compatible."""
        msm = MarketStreamManager()
        self.assertTrue(msm.connect("paytm"))
        self.assertTrue(msm.is_connected)

        msm.subscribe(["RELIANCE", "TCS"])
        self.assertIn("RELIANCE", msm.subscribed_symbols)

        # Dispatch tick into listener
        received = []
        msm.register_listener(lambda t: received.append(t))
        msm.dispatch_tick({"data": [{"security_id": "2885", "last_price": 2900.0}]})
        self.assertEqual(len(received), 1)

        st = msm.get_status()
        self.assertEqual(st["status"], "ok")
        self.assertTrue(st["connected"])
        self.assertEqual(st["broker"], "paytm")
        self.assertIn("broadcasterRunning", st)
        self.assertIn("activeClients", st)

        msm.unsubscribe(["RELIANCE"])
        self.assertNotIn("RELIANCE", msm.subscribed_symbols)
        msm.disconnect()
        self.assertFalse(msm.is_connected)

    async def test_35_step226_invariants_hold_across_all_operations(self):
        """6.5 Invariant _upstream_ref_counts[sid] == len(_upstream_subscribers[sid]) holds strictly."""
        self.broadcaster.start(asyncio.get_running_loop())
        q1 = await self.broadcaster.register_client("c1")
        q2 = await self.broadcaster.register_client("c2")

        with patch.object(PaytmMoneyProvider, "_get_security_id", lambda s, sym: SYMBOL_MAP.get(sym, sym)):
            # Batch 1
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "RELIANCE.NS", "TCS"])
            self._assert_invariants()

            # Batch 2
            await self.broadcaster.subscribe_topics("c2", ["RELIANCE", "INFY"])
            self._assert_invariants()

            # Remove 1 alias from c1 (RELIANCE still held via RELIANCE.NS)
            await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE"])
            self._assert_invariants()

            # Unregister c2
            await self.broadcaster.unregister_client("c2")
            self._assert_invariants()

            # Unregister c1 -> all released
            await self.broadcaster.unregister_client("c1")
            self._assert_invariants()
            self.assertEqual(self.broadcaster._upstream_ref_counts, {})


if __name__ == "__main__":
    unittest.main()

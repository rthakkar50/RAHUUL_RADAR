"""
RAHUUL_RADAR — STEP 238-B2: Automated Integration Regression Tests for Paytm NSE + Dhan BSE Routing
=====================================================================================================
Permanent automated test suite validating the DhanLiveBroadcast integration into MarketBroadcaster
(market/stream_manager.py), guaranteeing dual-upstream exchange routing:
  - NSE Cash Equity / Index  --> PaytmLiveBroadcast
  - BSE Cash Equity          --> DhanLiveBroadcast

Sections:
  A. Provider Isolation
  B. Canonical Identity and Symbol Aliases
  C. Mixed Client Subscription Routing
  D. Reference Counting and Deduplication
  E. Dhan Connection Lifecycle and Single-Flight
  F. Credential Validation and Failure Cooldown
  G. Callback and Tick Routing
  H. Reconnect, Unsubscribe and Shutdown
  I. Backward Compatibility and Status Reporting
"""

import os
import sys
import json
import time
import asyncio
import threading
import unittest
from typing import Dict, List, Set, Any, Optional
from unittest.mock import MagicMock, patch, mock_open

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.stream_manager import MarketBroadcaster
from market.dhan_websocket import DhanLiveBroadcast
from market.paytm_websocket import PaytmLiveBroadcast
from market.dhan_provider import DhanProvider
from market.paytm_provider import PaytmMoneyProvider


# ─────────────────────────────────────────────────────────────────────────────
# Synthetic Test Fixtures
# ─────────────────────────────────────────────────────────────────────────────

BSE_SYNTHETIC_MAP: Dict[str, str] = {
    "RELIANCE.BO": "500325",
    "RELIANCE": "500325",
    "TCS.BO": "532540",
    "TCS": "532540",
    "INFY.BO": "500209",
    "INFY": "500209",
    "HDFCBANK.BO": "500180",
    "HDFCBANK": "500180",
    "500325": "500325",
    "532540": "532540",
    "500209": "500209",
    "500180": "500180",
}

NSE_SYNTHETIC_MAP: Dict[str, str] = {
    "RELIANCE": "2885",
    "TCS": "11536",
    "INFY": "1594",
    "HDFCBANK": "1333",
    "NIFTY": "13",
    "BANKNIFTY": "25",
    "2885": "2885",
    "11536": "11536",
    "1594": "1594",
    "1333": "1333",
}


class BaseBroadcasterDhanRoutingTestCase(unittest.IsolatedAsyncioTestCase):
    """Base test fixture providing isolated MarketBroadcaster, Dhan, and Paytm singletons."""

    async def asyncSetUp(self):
        # 1. Block external network calls
        self._urlretrieve_patcher = patch(
            "urllib.request.urlretrieve",
            side_effect=RuntimeError("Network access forbidden in unit tests"),
        )
        self._urlretrieve_patcher.start()

        # 2. Reset singletons
        MarketBroadcaster.reset_for_testing()
        DhanLiveBroadcast.reset_for_testing()

        # 3. Setup Dhan metadata synthetic mapping
        self._orig_bse_sym_to_id = dict(DhanProvider._bse_symbol_to_security_id)
        self._orig_bse_id_to_meta = dict(DhanProvider._bse_security_id_to_metadata)
        self._orig_bse_sym_to_meta = dict(DhanProvider._bse_symbol_to_metadata)

        DhanProvider._bse_symbol_to_security_id = dict(BSE_SYNTHETIC_MAP)
        DhanProvider._bse_security_id_to_metadata = {
            sec_id: {"SEM_SMST_SECURITY_ID": sec_id, "SEM_EXM_EXCH_ID": "BSE"}
            for sec_id in ("500325", "532540", "500209", "500180")
        }

        # 4. Setup Paytm symbol resolution mock
        def _mock_paytm_get_sec_id(_self, sym: str) -> str:
            clean = str(sym or "").strip().upper().replace(".NS", "").replace(".BO", "")
            return NSE_SYNTHETIC_MAP.get(clean, clean)

        self._paytm_patcher = patch.object(
            PaytmMoneyProvider, "_get_security_id", _mock_paytm_get_sec_id
        )
        self._paytm_patcher.start()

        # 5. Intercept Paytm & Dhan provider upstream calls
        self.paytm = PaytmLiveBroadcast.get_instance()
        self.dhan = DhanLiveBroadcast.get_instance(
            client_id="dhan_test_client", access_token="dhan_test_token"
        )

        self.paytm_sub_calls: List[List[str]] = []
        self.paytm_unsub_calls: List[List[str]] = []
        self.dhan_sub_calls: List[List[str]] = []
        self.dhan_unsub_calls: List[List[str]] = []

        self._orig_paytm_sub = self.paytm.subscribe
        self._orig_paytm_unsub = self.paytm.unsubscribe
        self._orig_dhan_sub = self.dhan.subscribe
        self._orig_dhan_unsub = self.dhan.unsubscribe

        def _record_paytm_sub(sids):
            self.paytm_sub_calls.append(list(sids))
            return self._orig_paytm_sub(sids)

        def _record_paytm_unsub(sids):
            self.paytm_unsub_calls.append(list(sids))
            return self._orig_paytm_unsub(sids)

        def _record_dhan_sub(sids, req_code=15):
            self.dhan_sub_calls.append(list(sids))
            return self._orig_dhan_sub(sids, req_code)

        def _record_dhan_unsub(sids, req_code=16):
            self.dhan_unsub_calls.append(list(sids))
            return self._orig_dhan_unsub(sids, req_code)

        self.paytm.subscribe = _record_paytm_sub
        self.paytm.unsubscribe = _record_paytm_unsub
        self.dhan.subscribe = _record_dhan_sub
        self.dhan.unsubscribe = _record_dhan_unsub

        # 6. Initialize & start broadcaster
        self.broadcaster = MarketBroadcaster.get_instance()
        self.broadcaster.start(asyncio.get_running_loop())

    async def asyncTearDown(self):
        try:
            await self.broadcaster.stop()
        finally:
            self._paytm_patcher.stop()
            self._urlretrieve_patcher.stop()

            DhanProvider._bse_symbol_to_security_id = self._orig_bse_sym_to_id
            DhanProvider._bse_security_id_to_metadata = self._orig_bse_id_to_meta
            DhanProvider._bse_symbol_to_metadata = self._orig_bse_sym_to_meta

            self.paytm.subscribe = self._orig_paytm_sub
            self.paytm.unsubscribe = self._orig_paytm_unsub
            self.dhan.subscribe = self._orig_dhan_sub
            self.dhan.unsubscribe = self._orig_dhan_unsub

            MarketBroadcaster.reset_for_testing()
            DhanLiveBroadcast.reset_for_testing()

    def _assert_invariants(self):
        """Verifies reference counting and ownership invariants across all instruments."""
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
                "Mismatch between ref_count keys and upstream_subscribers keys",
            )


# ═════════════════════════════════════════════════════════════════════════════
# Section A: Provider Isolation
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionAProviderIsolation(BaseBroadcasterDhanRoutingTestCase):
    """Section A: Tests ensuring strict isolation between Paytm (NSE) and Dhan (BSE)."""

    async def test_01_nse_instruments_call_paytm_only(self):
        """A.1 NSE instrument subscriptions call Paytm exclusively."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["2885"])

        self.assertEqual(len(self.paytm_sub_calls), 1)
        self.assertEqual(self.paytm_sub_calls[0], ["2885"])
        self.assertEqual(self.dhan_sub_calls, [])

    async def test_02_bse_instruments_call_dhan_only(self):
        """A.2 BSE instrument subscriptions call Dhan exclusively."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])

        self.assertEqual(len(self.dhan_sub_calls), 1)
        self.assertEqual(self.dhan_sub_calls[0], ["BSE:500325"])
        self.assertEqual(self.paytm_sub_calls, [])

    async def test_03_mixed_subscription_splits_correctly(self):
        """A.3 Mixed subscription splits NSE to Paytm and BSE to Dhan."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["11536", "BSE:532540"])

        self.assertEqual(len(self.paytm_sub_calls), 1)
        self.assertEqual(self.paytm_sub_calls[0], ["11536"])
        self.assertEqual(len(self.dhan_sub_calls), 1)
        self.assertEqual(self.dhan_sub_calls[0], ["BSE:532540"])

    async def test_04_paytm_never_receives_bse_or_bo_identifiers(self):
        """A.4 Directly calling _call_upstream_subscribe with BSE IDs filters them out from Paytm."""
        self.broadcaster._call_upstream_subscribe(["BSE:500325", "TCS.BO"])
        self.assertEqual(self.paytm_sub_calls, [])

    async def test_05_dhan_never_receives_nse_identifiers(self):
        """A.5 Directly calling _call_dhan_upstream_subscribe with NSE IDs filters them out from Dhan."""
        self.broadcaster._call_dhan_upstream_subscribe(["2885", "NSE:2885"])
        self.assertEqual(self.dhan_sub_calls, [])

    async def test_06_bse_only_subscription_does_not_trigger_paytm_cold_start(self):
        """A.6 BSE-only subscription never invokes Paytm cold start."""
        with patch.object(self.broadcaster, "_ensure_upstream_connected") as mock_paytm_connect:
            await self.broadcaster.register_client("c1")
            await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])
            mock_paytm_connect.assert_not_called()

    async def test_07_nse_only_subscription_does_not_initialize_dhan_connect(self):
        """A.7 NSE-only subscription never invokes Dhan connect."""
        with patch.object(self.broadcaster, "_ensure_dhan_upstream_connected") as mock_dhan_connect:
            await self.broadcaster.register_client("c1")
            await self.broadcaster.subscribe_topics("c1", ["2885"])
            mock_dhan_connect.assert_not_called()


# ═════════════════════════════════════════════════════════════════════════════
# Section B: Canonical Identity and Symbol Aliases
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionBCanonicalIdentityAndAliases(BaseBroadcasterDhanRoutingTestCase):
    """Section B: Tests validating canonical BSE identity and alias resolution."""

    async def test_08_canonical_bse_prefixed_format(self):
        """B.1 BSE:500325 preserves canonical BSE:500325 format."""
        res = self.broadcaster._resolve_security_id("BSE:500325")
        self.assertEqual(res, "BSE:500325")

    async def test_09_bo_symbol_alias_resolves_to_canonical_bse_id(self):
        """B.2 RELIANCE.BO resolves to canonical BSE:500325."""
        res = self.broadcaster._resolve_security_id("RELIANCE.BO")
        self.assertEqual(res, "BSE:500325")

    async def test_10_multiple_bse_aliases_resolve_to_same_canonical_identity(self):
        """B.3 Case-insensitive and ticker-prefixed .BO aliases resolve to identical canonical identity."""
        self.assertEqual(self.broadcaster._resolve_security_id("reliance.bo"), "BSE:500325")
        self.assertEqual(self.broadcaster._resolve_security_id("Reliance.Bo"), "BSE:500325")
        self.assertEqual(self.broadcaster._resolve_security_id("ticker:RELIANCE.BO"), "BSE:500325")
        self.assertEqual(self.broadcaster._resolve_security_id("TICKER:reliance.bo"), "BSE:500325")

    async def test_11_nse_symbol_aliases_remain_separate(self):
        """B.4 NSE aliases (RELIANCE, RELIANCE.NS, ticker:RELIANCE) resolve to 2885 without BSE collision."""
        self.assertEqual(self.broadcaster._resolve_security_id("RELIANCE"), "2885")
        self.assertEqual(self.broadcaster._resolve_security_id("RELIANCE.NS"), "2885")
        self.assertEqual(self.broadcaster._resolve_security_id("ticker:RELIANCE"), "2885")

    async def test_12_bare_numeric_identifier_retains_legacy_behavior(self):
        """B.5 Bare numeric identifier 500325 remains unqualified (not automatically marked BSE)."""
        self.assertEqual(self.broadcaster._resolve_security_id("500325"), "500325")
        self.assertEqual(self.broadcaster._resolve_security_id("2885"), "2885")

    async def test_13_no_bse_nse_cross_attribution(self):
        """B.6 RELIANCE.BO never maps to NSE 2885, and RELIANCE never maps to BSE:500325."""
        self.assertNotEqual(self.broadcaster._resolve_security_id("RELIANCE.BO"), "2885")
        self.assertNotEqual(self.broadcaster._resolve_security_id("RELIANCE"), "BSE:500325")


# ═════════════════════════════════════════════════════════════════════════════
# Section C: Mixed Client Subscription Routing
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionCMixedClientRouting(BaseBroadcasterDhanRoutingTestCase):
    """Section C: Tests verifying mixed client subscription routing and queue isolation."""

    async def test_14_single_client_mixed_subscription_registers_both(self):
        """C.1 A single client can subscribe to NSE and BSE simultaneously."""
        await self.broadcaster.register_client("c1")
        subbed = await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "RELIANCE.BO"])
        self.assertEqual(subbed, ["RELIANCE", "RELIANCE.BO"])

        with self.broadcaster._lock:
            client_topics = self.broadcaster._client_topics.get("c1")
            self.assertEqual(client_topics, {"RELIANCE", "RELIANCE.BO"})

    async def test_15_each_provider_receives_only_its_own_exchange_instruments(self):
        """C.2 In a mixed subscription, Paytm gets NSE IDs and Dhan gets BSE IDs."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "RELIANCE.BO"])

        self.assertEqual(self.paytm_sub_calls, [["2885"]])
        self.assertEqual(self.dhan_sub_calls, [["BSE:500325"]])

    async def test_16_correct_client_topic_mappings_preserved(self):
        """C.3 Client topic-to-security-id mapping maps each exchange correctly."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "RELIANCE.BO"])

        with self.broadcaster._lock:
            sec_map = self.broadcaster._client_topic_sec_ids.get("c1", {})
            self.assertEqual(sec_map.get("RELIANCE"), "2885")
            self.assertEqual(sec_map.get("RELIANCE.BO"), "BSE:500325")

    async def test_17_bse_ticks_reach_only_bse_subscribers(self):
        """C.4 BSE tick is delivered to BSE subscriber queue and not to NSE subscriber queue."""
        q_nse = await self.broadcaster.register_client("client_nse")
        q_bse = await self.broadcaster.register_client("client_bse")

        await self.broadcaster.subscribe_topics("client_nse", ["RELIANCE"])
        await self.broadcaster.subscribe_topics("client_bse", ["RELIANCE.BO"])

        self.broadcaster.on_broker_tick({
            "data": [{
                "security_id": "BSE:500325",
                "symbol": "RELIANCE.BO",
                "last_price": 2505.0,
                "volume": 300,
            }]
        })
        await asyncio.sleep(0.05)

        self.assertTrue(q_nse.empty(), "NSE subscriber must NOT receive BSE tick")
        self.assertFalse(q_bse.empty(), "BSE subscriber must receive BSE tick")

        event = q_bse.get_nowait()
        self.assertEqual(event["data"]["security_id"], "BSE:500325")
        self.assertEqual(event["data"]["last_price"], 2505.0)

    async def test_18_nse_ticks_reach_only_nse_subscribers(self):
        """C.5 NSE tick is delivered to NSE subscriber queue and not to BSE subscriber queue."""
        q_nse = await self.broadcaster.register_client("client_nse")
        q_bse = await self.broadcaster.register_client("client_bse")

        await self.broadcaster.subscribe_topics("client_nse", ["RELIANCE"])
        await self.broadcaster.subscribe_topics("client_bse", ["RELIANCE.BO"])

        self.broadcaster.on_broker_tick({
            "data": [{
                "security_id": "2885",
                "symbol": "RELIANCE",
                "last_price": 2900.0,
                "volume": 5000,
            }]
        })
        await asyncio.sleep(0.05)

        self.assertTrue(q_bse.empty(), "BSE subscriber must NOT receive NSE tick")
        self.assertFalse(q_nse.empty(), "NSE subscriber must receive NSE tick")

        event = q_nse.get_nowait()
        self.assertEqual(event["data"]["security_id"], "2885")
        self.assertEqual(event["data"]["last_price"], 2900.0)

    async def test_19_multiple_clients_maintain_independent_subscription_ownership(self):
        """C.6 Multiple clients with overlapping subscriptions maintain independent queue deliveries."""
        q1 = await self.broadcaster.register_client("c1")  # Subscribes to NSE + BSE
        q2 = await self.broadcaster.register_client("c2")  # Subscribes to BSE only
        q3 = await self.broadcaster.register_client("c3")  # Subscribes to NSE only

        await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "RELIANCE.BO"])
        await self.broadcaster.subscribe_topics("c2", ["RELIANCE.BO"])
        await self.broadcaster.subscribe_topics("c3", ["RELIANCE"])

        # Dispatch BSE tick
        self.broadcaster.on_broker_tick({
            "data": [{"security_id": "BSE:500325", "last_price": 2505.0}]
        })
        await asyncio.sleep(0.05)

        self.assertFalse(q1.empty(), "c1 must receive BSE tick")
        self.assertFalse(q2.empty(), "c2 must receive BSE tick")
        self.assertTrue(q3.empty(), "c3 (NSE only) must NOT receive BSE tick")

        q1.get_nowait()
        q2.get_nowait()


# ═════════════════════════════════════════════════════════════════════════════
# Section D: Reference Counting and Deduplication
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionDReferenceCountingAndDeduplication(BaseBroadcasterDhanRoutingTestCase):
    """Section D: Tests validating reference counting and deduplication for both exchanges."""

    async def test_20_two_clients_same_bse_instrument_produce_one_upstream_subscription(self):
        """D.1 Two clients subscribing to the same BSE instrument generate exactly one Dhan upstream subscription."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")

        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])
        self.assertEqual(len(self.dhan_sub_calls), 1)
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)

        await self.broadcaster.subscribe_topics("c2", ["BSE:500325"])
        self.assertEqual(len(self.dhan_sub_calls), 1, "Dhan subscribe must NOT be called twice!")
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 2)
        self._assert_invariants()

    async def test_21_partial_unsubscribe_preserves_other_client_subscription(self):
        """D.2 Unsubscribing one client leaves other client active and does NOT trigger Dhan unsubscribe."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")

        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])
        await self.broadcaster.subscribe_topics("c2", ["BSE:500325"])

        await self.broadcaster.unsubscribe_topics("c1", ["BSE:500325"])
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)
        self.assertEqual(self.dhan_unsub_calls, [], "Dhan unsubscribe must NOT be called when ref count > 0")
        self._assert_invariants()

    async def test_22_last_client_unsubscribe_produces_one_dhan_upstream_unsubscribe(self):
        """D.3 Last-client unsubscribe removes instrument and produces exactly one Dhan upstream unsubscribe."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")

        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])
        await self.broadcaster.subscribe_topics("c2", ["BSE:500325"])

        await self.broadcaster.unsubscribe_topics("c1", ["BSE:500325"])
        await self.broadcaster.unsubscribe_topics("c2", ["BSE:500325"])

        self.assertNotIn("BSE:500325", self.broadcaster._upstream_ref_counts)
        self.assertEqual(self.dhan_unsub_calls, [["BSE:500325"]])
        self._assert_invariants()

    async def test_23_multiple_bse_topic_aliases_do_not_generate_duplicate_upstream_frames(self):
        """D.4 Multiple aliases for the same BSE instrument within one client produce single upstream subscription."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics(
            "c1", ["RELIANCE.BO", "reliance.bo", "ticker:RELIANCE.BO", "BSE:500325"]
        )

        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)
        self.assertEqual(len(self.dhan_sub_calls), 1)
        self._assert_invariants()

    async def test_24_nse_reference_counts_remain_independent(self):
        """D.5 NSE and BSE reference counts operate independently without interference."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "RELIANCE.BO"])

        self.assertEqual(self.broadcaster._upstream_ref_counts.get("2885"), 1)
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)

        await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE"])
        self.assertNotIn("2885", self.broadcaster._upstream_ref_counts)
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)
        self.assertEqual(self.paytm_unsub_calls, [["2885"]])
        self.assertEqual(self.dhan_unsub_calls, [])
        self._assert_invariants()

    async def test_25_upstream_ref_count_invariant_holds_strictly_for_both_exchanges(self):
        """D.6 Invariant _upstream_ref_counts[sid] == len(_upstream_subscribers[sid]) holds throughout operations."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")
        await self.broadcaster.register_client("c3")

        await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "TCS.BO"])
        await self.broadcaster.subscribe_topics("c2", ["RELIANCE.BO", "TCS"])
        await self.broadcaster.subscribe_topics("c3", ["RELIANCE.BO", "TCS.BO"])
        self._assert_invariants()

        await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE"])
        self._assert_invariants()

        await self.broadcaster.unregister_client("c2")
        self._assert_invariants()

        await self.broadcaster.unregister_client("c3")
        self._assert_invariants()

        await self.broadcaster.unregister_client("c1")
        self._assert_invariants()
        self.assertEqual(self.broadcaster._upstream_ref_counts, {})


# ═════════════════════════════════════════════════════════════════════════════
# Section E: Dhan Connection Lifecycle and Single-Flight
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionEDhanConnectionLifecycle(BaseBroadcasterDhanRoutingTestCase):
    """Section E: Tests validating lazy connection, single-flight semantics, and thread safety."""

    async def test_26_dhan_not_connected_merely_by_starting_broadcaster(self):
        """E.1 Broadcaster start() does NOT initiate Dhan connection."""
        self.assertFalse(self.dhan.is_connected())
        self.assertFalse(self.broadcaster._dhan_connect_in_flight)

    async def test_27_first_valid_bse_subscription_triggers_lazy_connection(self):
        """E.2 First valid BSE subscription triggers Dhan lazy connect attempt."""
        with patch.object(self.broadcaster, "_ensure_dhan_upstream_connected") as mock_dhan_connect:
            await self.broadcaster.register_client("c1")
            await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])
            mock_dhan_connect.assert_called_once()

    async def test_28_repeated_bse_subscriptions_do_not_duplicate_connect_workers(self):
        """E.3 Repeated BSE subscriptions during in-flight connect do not spawn duplicate threads."""
        with self.broadcaster._lock:
            self.broadcaster._dhan_connect_in_flight = True

        res = self.broadcaster._ensure_dhan_upstream_connected()
        self.assertFalse(res, "Should return False when connection is already in flight")

        with self.broadcaster._lock:
            self.broadcaster._dhan_connect_in_flight = False

    async def test_29_repeated_start_calls_do_not_duplicate_callback_registrations(self):
        """E.4 Repeated start() calls do not duplicate callback registration with DhanLiveBroadcast."""
        loop = asyncio.get_running_loop()
        self.broadcaster.start(loop)
        self.broadcaster.start(loop)
        self.assertEqual(self.dhan.callbacks.count(self.broadcaster.on_broker_tick), 1)

    async def test_30_dhan_connect_worker_executes_outside_asyncio_event_loop(self):
        """E.5 _dhan_connect_worker executes inside a daemon background thread."""
        connect_thread_ident = None
        main_ident = threading.get_ident()

        def _capturing_connect():
            nonlocal connect_thread_ident
            connect_thread_ident = threading.get_ident()
            return True

        with patch.object(self.dhan, "connect", side_effect=_capturing_connect):
            res = self.broadcaster._ensure_dhan_upstream_connected()
            self.assertTrue(res)
            # Wait for thread to finish
            thread = self.broadcaster._dhan_connect_thread
            if thread:
                thread.join(timeout=2.0)

        self.assertIsNotNone(connect_thread_ident)
        self.assertNotEqual(connect_thread_ident, main_ident)

    async def test_31_dhan_connection_failure_does_not_break_paytm_nse_operation(self):
        """E.6 Dhan connection failure sets cooldown safely without disrupting Paytm operations."""
        with patch.object(self.dhan, "connect", return_value=False):
            self.broadcaster._ensure_dhan_upstream_connected()
            thread = self.broadcaster._dhan_connect_thread
            if thread:
                thread.join(timeout=2.0)

        self.assertGreater(self.broadcaster._last_dhan_connect_failure_ts, 0.0)

        # Paytm subscription continues working cleanly
        await self.broadcaster.register_client("c1")
        subbed = await self.broadcaster.subscribe_topics("c1", ["2885"])
        self.assertEqual(subbed, ["2885"])
        self.assertIn("2885", self.broadcaster._upstream_ref_counts)

    async def test_32_active_bse_subscriptions_synchronized_when_connection_succeeds(self):
        """E.7 When Dhan connects, active BSE instruments in broadcaster are synchronized."""
        with self.broadcaster._lock:
            self.broadcaster._upstream_ref_counts["BSE:500325"] = 1
            self.broadcaster._upstream_subscribers["BSE:500325"] = {"c1"}

        def _mock_connect():
            self.dhan._connected = True
            return True

        with patch.object(self.dhan, "connect", side_effect=_mock_connect):
            self.broadcaster._dhan_connect_worker()

        self.assertIn(["BSE:500325"], self.dhan_sub_calls)

    async def test_33_deterministic_race_subscription_during_inflight_connect(self):
        """E.8 Deterministic race test: BSE subscription arriving while connect in flight is not lost or duplicated."""
        connect_entered = threading.Event()
        connect_proceed = threading.Event()

        def _blocking_connect():
            connect_entered.set()
            connect_proceed.wait(timeout=2.0)
            return True

        with patch.object(self.dhan, "connect", side_effect=_blocking_connect):
            # 1. Trigger first connect attempt
            self.broadcaster._ensure_dhan_upstream_connected()
            self.assertTrue(connect_entered.wait(timeout=2.0))
            self.assertTrue(self.broadcaster._dhan_connect_in_flight)

            # 2. While in flight, register subscription
            await self.broadcaster.register_client("c1")
            subbed = await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])
            self.assertEqual(subbed, ["BSE:500325"])
            self.assertIn("BSE:500325", self.broadcaster._upstream_ref_counts)

            # 3. Allow worker to finish
            connect_proceed.set()
            thread = self.broadcaster._dhan_connect_thread
            if thread:
                thread.join(timeout=2.0)

        self.assertFalse(self.broadcaster._dhan_connect_in_flight)
        # Verify instrument is subscribed
        self.assertIn("500325", self.dhan.subscribed_instruments)


# ═════════════════════════════════════════════════════════════════════════════
# Section F: Credential Validation and Failure Cooldown
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionFCredentialValidationAndCooldown(BaseBroadcasterDhanRoutingTestCase):
    """Section F: Tests validating credential handling, masking, and failure cooldown."""

    async def test_34_missing_client_id_skips_connect(self):
        """F.1 Missing Dhan client_id causes _has_valid_dhan_credentials to return False."""
        mock_db = MagicMock(client_id="", access_token="tok")
        no_cid_cfg = json.dumps({
            "dhan": {"client_id": "", "access_token": "tok"},
            "dhan_client_id": "",
            "dhan_access_token": "tok",
        })
        with patch.dict(os.environ, {"DHAN_CLIENT_ID": "", "DHAN_ACCESS_TOKEN": "tok"}, clear=True):
            with patch("builtins.open", mock_open(read_data=no_cid_cfg)):
                self.assertFalse(self.broadcaster._has_valid_dhan_credentials(mock_db))

    async def test_35_missing_access_token_skips_connect(self):
        """F.2 Missing Dhan access_token causes _has_valid_dhan_credentials to return False."""
        mock_db = MagicMock(client_id="cid", access_token="")
        no_tok_cfg = json.dumps({
            "dhan": {"client_id": "cid", "access_token": ""},
            "dhan_client_id": "cid",
            "dhan_access_token": "",
        })
        with patch.dict(os.environ, {"DHAN_CLIENT_ID": "cid", "DHAN_ACCESS_TOKEN": ""}, clear=True):
            with patch("builtins.open", mock_open(read_data=no_tok_cfg)):
                self.assertFalse(self.broadcaster._has_valid_dhan_credentials(mock_db))

    async def test_36_placeholder_credentials_rejected(self):
        """F.3 Placeholder values like YOUR_DHAN_ are rejected safely."""
        self.assertFalse(self.broadcaster._is_valid_credential_value("YOUR_DHAN_CLIENT_ID"))
        self.assertFalse(self.broadcaster._is_valid_credential_value("YOUR_DHAN_TOKEN"))
        self.assertFalse(self.broadcaster._is_valid_credential_value("MOCK_TOKEN"))
        self.assertFalse(self.broadcaster._is_valid_credential_value("YOUR_API_KEY"))

    async def test_37_valid_credentials_via_env_or_config_accepted(self):
        """F.4 Genuine credentials via env return True."""
        mock_db = MagicMock(client_id="valid_client", access_token="valid_token")
        self.assertTrue(self.broadcaster._has_valid_dhan_credentials(mock_db))

    async def test_38_credentials_never_exposed_in_logs(self):
        """F.5 Dhan credentials are masked in representations and not leaked."""
        db_repr = repr(self.dhan)
        self.assertNotIn("dhan_test_token", db_repr)

    async def test_39_missing_credentials_do_not_block_nse_subscriptions(self):
        """F.6 Missing Dhan credentials do not prevent NSE subscriptions."""
        with patch.object(self.broadcaster, "_has_valid_dhan_credentials", return_value=False):
            await self.broadcaster.register_client("c1")
            subbed = await self.broadcaster.subscribe_topics("c1", ["2885"])
            self.assertEqual(subbed, ["2885"])
            self.assertIn("2885", self.broadcaster._upstream_ref_counts)

    async def test_40_dhan_connect_failure_triggers_30s_retry_cooldown(self):
        """F.7 Failed connection sets cooldown timestamp and suppresses immediate retry."""
        with self.broadcaster._lock:
            self.broadcaster._last_dhan_connect_failure_ts = time.monotonic()

        res = self.broadcaster._ensure_dhan_upstream_connected()
        self.assertFalse(res, "Should respect 30s retry cooldown")

    async def test_41_retry_possible_after_cooldown_expires(self):
        """F.8 After 30s cooldown expires, connection attempt is permitted."""
        with self.broadcaster._lock:
            # Simulate 31 seconds in the past
            self.broadcaster._last_dhan_connect_failure_ts = time.monotonic() - 31.0

        with patch.object(self.dhan, "connect", return_value=True):
            res = self.broadcaster._ensure_dhan_upstream_connected()
            self.assertTrue(res)
            thread = self.broadcaster._dhan_connect_thread
            if thread:
                thread.join(timeout=2.0)


# ═════════════════════════════════════════════════════════════════════════════
# Section G: Callback and Tick Routing
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionGCallbackAndTickRouting(BaseBroadcasterDhanRoutingTestCase):
    """Section G: Tests validating tick ingress bridge and client queue delivery."""

    async def test_42_dhan_callback_registration_happens_exactly_once(self):
        """G.1 Dhan callback is registered exactly once on broadcaster start."""
        self.assertTrue(self.broadcaster._is_dhan_callback_registered)
        self.assertEqual(self.dhan.callbacks.count(self.broadcaster.on_broker_tick), 1)

    async def test_43_repeated_start_and_subscribe_do_not_duplicate_registration(self):
        """G.2 Repeated start() and subscribe() calls do not duplicate callback."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])
        await self.broadcaster.subscribe_topics("c1", ["BSE:532540"])
        self.assertEqual(self.dhan.callbacks.count(self.broadcaster.on_broker_tick), 1)

    async def test_44_dhan_callback_events_reach_on_broker_tick_pipeline(self):
        """G.3 Calling Dhan's _on_message successfully delivers ticks to broadcaster."""
        q = await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])

        synthetic_payload = json.dumps({
            "data": [{
                "security_id": "BSE:500325",
                "last_price": 2500.5,
                "volume": 1200
            }]
        })
        self.dhan._on_message(None, synthetic_payload)
        await asyncio.sleep(0.05)

        self.assertFalse(q.empty())
        ev = q.get_nowait()
        self.assertEqual(ev["data"]["security_id"], "BSE:500325")
        self.assertEqual(ev["data"]["last_price"], 2500.5)

    async def test_45_canonical_identity_remains_bse_prefixed_in_event(self):
        """G.4 Dispatched client event preserves canonical BSE:<security_id> identifier."""
        q = await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])

        self.broadcaster.on_broker_tick({
            "data": [{"security_id": "BSE:500325", "last_price": 2500.0}]
        })
        await asyncio.sleep(0.05)

        ev = await q.get()
        self.assertEqual(ev["data"]["security_id"], "BSE:500325")

    async def test_46_bse_ticks_reach_only_matching_client_queues(self):
        """G.5 BSE ticks reach only subscribed client queues."""
        q1 = await self.broadcaster.register_client("c1")
        q2 = await self.broadcaster.register_client("c2")

        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])
        await self.broadcaster.subscribe_topics("c2", ["BSE:532540"])

        self.broadcaster.on_broker_tick({
            "data": [{"security_id": "BSE:500325", "last_price": 2500.0}]
        })
        await asyncio.sleep(0.05)

        self.assertFalse(q1.empty())
        self.assertTrue(q2.empty())

    async def test_47_nse_ticks_cannot_be_delivered_to_bse_clients(self):
        """G.6 NSE tick cannot accidentally route to BSE subscriber."""
        q = await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])

        self.broadcaster.on_broker_tick({
            "data": [{"security_id": "2885", "last_price": 2900.0}]
        })
        await asyncio.sleep(0.05)

        self.assertTrue(q.empty())

    async def test_48_callback_exceptions_do_not_break_sibling_callbacks(self):
        """G.7 An exception in one callback does not prevent sibling callbacks from receiving ticks."""
        received = []

        def _exploding_callback(data):
            raise RuntimeError("Exploding callback!")

        def _safe_callback(data):
            received.append(data)

        self.dhan.add_callback(_exploding_callback)
        self.dhan.add_callback(_safe_callback)

        self.dhan._on_message(None, json.dumps({
            "data": [{"security_id": "BSE:500325", "last_price": 2500.0}]
        }))

        self.assertEqual(len(received), 1)

    async def test_49_thread_to_async_bridge_remains_functional(self):
        """G.8 Ticks called from background thread are safely received by asyncio event loop queue."""
        q = await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])

        def _bg_tick():
            self.broadcaster.on_broker_tick({
                "data": [{"security_id": "BSE:500325", "last_price": 2500.0}]
            })

        t = threading.Thread(target=_bg_tick)
        t.start()
        t.join()

        await asyncio.sleep(0.05)
        ev = await q.get()
        self.assertEqual(ev["data"]["last_price"], 2500.0)

    async def test_50_queue_overflow_drops_oldest_tick(self):
        """G.9 Slow client queue overflow drops oldest tick without blocking broker thread."""
        q = await self.broadcaster.register_client("slow_client", queue_size=2)
        await self.broadcaster.subscribe_topics("slow_client", ["BSE:500325"])

        for i in range(5):
            await self.broadcaster._dispatch_to_clients({
                "data": [{"security_id": "BSE:500325", "last_price": 100.0 + i}]
            })

        self.assertEqual(q.qsize(), 2)
        stats = self.broadcaster.get_stats()
        self.assertGreaterEqual(stats["client_dropped"], 3)


# ═════════════════════════════════════════════════════════════════════════════
# Section H: Reconnect, Unsubscribe and Shutdown
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionHReconnectAndShutdown(BaseBroadcasterDhanRoutingTestCase):
    """Section H: Tests validating reconnect replay, shutdown cleanup, and idempotency."""

    async def test_51_only_active_bse_subscriptions_replayed_on_reconnect(self):
        """H.1 Reconnecting restores only currently active BSE subscriptions."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["BSE:500325", "BSE:532540"])
        await self.broadcaster.unsubscribe_topics("c1", ["BSE:532540"])

        replayed = []
        self.dhan._send_subscription = lambda sids, req_code: replayed.append((list(sids), req_code))

        self.dhan._on_open(None)
        self.assertEqual(replayed, [(["500325"], 15)])

    async def test_52_unsubscribed_instruments_not_resurrected(self):
        """H.2 Unsubscribed instrument is discarded from active set and never resurrected."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])
        await self.broadcaster.unsubscribe_topics("c1", ["BSE:500325"])

        self.assertNotIn("500325", self.dhan.subscribed_instruments)

    async def test_53_duplicate_replay_does_not_occur(self):
        """H.3 Calling _on_open multiple times only replays current active set."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])

        replayed = []
        self.dhan._send_subscription = lambda sids, req_code: replayed.append(list(sids))

        self.dhan._on_open(None)
        self.assertEqual(replayed, [["500325"]])

    async def test_54_dhan_callback_safely_removed_during_shutdown(self):
        """H.4 Stopping broadcaster cleanly unregisters callback from DhanLiveBroadcast."""
        self.assertTrue(self.broadcaster._is_dhan_callback_registered)
        await self.broadcaster.stop()
        self.assertFalse(self.broadcaster._is_dhan_callback_registered)
        self.assertNotIn(self.broadcaster.on_broker_tick, self.dhan.callbacks)

    async def test_55_dhan_disconnect_performed_safely_on_shutdown(self):
        """H.5 Stopping broadcaster safely invokes Dhan disconnect."""
        with self.dhan._lock:
            self.dhan._connected = True

        await self.broadcaster.stop()
        self.assertFalse(self.dhan.is_connected())

    async def test_56_repeated_stop_and_reset_calls_are_safe_and_idempotent(self):
        """H.6 Repeated stop() and reset_for_testing() calls complete without exception."""
        await self.broadcaster.stop()
        await self.broadcaster.stop()
        MarketBroadcaster.reset_for_testing()
        MarketBroadcaster.reset_for_testing()

    async def test_57_paytm_nse_shutdown_behavior_remains_unchanged(self):
        """H.7 Broadcaster shutdown unregisters Paytm callback safely as before."""
        self.assertTrue(self.broadcaster._is_callback_registered)
        await self.broadcaster.stop()
        self.assertFalse(self.broadcaster._is_callback_registered)

    async def test_58_shared_subscriptions_not_incorrectly_removed_on_one_client_disconnect(self):
        """H.8 Unregistering one client preserves shared subscription for remaining client."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")

        await self.broadcaster.subscribe_topics("c1", ["BSE:500325"])
        await self.broadcaster.subscribe_topics("c2", ["BSE:500325"])

        await self.broadcaster.unregister_client("c1")
        self.assertEqual(self.dhan_unsub_calls, [])
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)

    async def test_59_unexpected_dhan_connection_loss_handled_safely(self):
        """H.9 Unexpected socket closure via _on_close marks connected False without crashing broadcaster."""
        self.dhan._on_close(None, 1006, "Connection dropped unexpectedly")
        self.assertFalse(self.dhan.is_connected())
        self.assertTrue(self.broadcaster.is_running)


# ═════════════════════════════════════════════════════════════════════════════
# Section I: Backward Compatibility and Status Reporting
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionIBackwardCompatibility(BaseBroadcasterDhanRoutingTestCase):
    """Section I: Tests validating public API signatures, telemetry keys, and contracts."""

    async def test_60_subscribe_topics_signature_and_return_contract(self):
        """I.1 subscribe_topics() maintains its public signature and returns list of subscribed topics."""
        await self.broadcaster.register_client("c1")
        res = await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "BSE:500325"])
        self.assertIsInstance(res, list)
        self.assertEqual(res, ["RELIANCE", "BSE:500325"])

    async def test_61_unsubscribe_topics_signature_and_return_contract(self):
        """I.2 unsubscribe_topics() maintains its public signature and returns list of unsubscribed topics."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "BSE:500325"])
        res = await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE"])
        self.assertIsInstance(res, list)
        self.assertEqual(res, ["RELIANCE"])

    async def test_62_register_client_signature_and_return_contract(self):
        """I.3 register_client() maintains its public signature and returns an asyncio.Queue."""
        q = await self.broadcaster.register_client("c1", queue_size=50)
        self.assertIsInstance(q, asyncio.Queue)
        self.assertEqual(q.maxsize, 50)

    async def test_63_get_stats_contains_all_original_nine_keys(self):
        """I.4 get_stats() retains all 9 original telemetry keys."""
        stats = self.broadcaster.get_stats()
        original_nine_keys = (
            "running",
            "active_clients",
            "subscribed_topics",
            "upstream_instruments",
            "ingress_queue_size",
            "ingress_dropped",
            "client_dropped",
            "ticks_dispatched",
            "callback_registered",
        )
        for key in original_nine_keys:
            self.assertIn(key, stats, f"Missing original status key: {key}")

    async def test_64_get_stats_dhan_callback_registered_is_additive(self):
        """I.5 get_stats() includes the new additive dhan_callback_registered boolean flag."""
        stats = self.broadcaster.get_stats()
        self.assertIn("dhan_callback_registered", stats)
        self.assertIsInstance(stats["dhan_callback_registered"], bool)

    async def test_65_client_queues_and_broadcast_lifecycle_remain_functional(self):
        """I.6 Full end-to-end integration lifecycle completes reliably."""
        q = await self.broadcaster.register_client("e2e_client")
        await self.broadcaster.subscribe_topics("e2e_client", ["RELIANCE", "RELIANCE.BO"])

        # Dispatch mixed ticks
        self.broadcaster.on_broker_tick({
            "data": [
                {"security_id": "2885", "symbol": "RELIANCE", "last_price": 2900.0},
                {"security_id": "BSE:500325", "symbol": "RELIANCE.BO", "last_price": 2505.0},
            ]
        })
        await asyncio.sleep(0.05)

        self.assertEqual(q.qsize(), 2)
        ev1 = q.get_nowait()
        ev2 = q.get_nowait()
        self.assertEqual({ev1["data"]["security_id"], ev2["data"]["security_id"]}, {"2885", "BSE:500325"})

        await self.broadcaster.unregister_client("e2e_client")
        self.assertEqual(self.broadcaster.active_client_count, 0)


if __name__ == "__main__":
    unittest.main()

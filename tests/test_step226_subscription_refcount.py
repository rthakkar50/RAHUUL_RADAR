"""
RAHUUL_RADAR — STEP 226-B: Backend Subscription Reference-Count Regression Tests
=================================================================================
Dedicated automated regression suite for STEP 226-A MarketBroadcaster subscription
bookkeeping remediation in `market/stream_manager.py`.

Zero production access. Zero real broker connections. Zero edits to source files.
"""

import os
import sys
import time
import asyncio
import threading
import unittest
from typing import Dict, List, Optional
from unittest.mock import patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.stream_manager import MarketBroadcaster, MarketStreamManager
from market.paytm_websocket import PaytmLiveBroadcast
from market.paytm_provider import PaytmMoneyProvider
from market.dhan_provider import DhanProvider


SYMBOL_MAP: Dict[str, str] = {
    "RELIANCE": "2885",
    "TCS": "11536",
    "INFY": "1594",
    "HDFCBANK": "1333",
}

BSE_SYMBOL_MAP: Dict[str, str] = {
    "RELIANCE": "500325",
    "RELIANCE.BO": "500325",
    "TCS": "532540",
    "TCS.BO": "532540",
    "INFY": "500209",
    "INFY.BO": "500209",
    "HDFCBANK": "500180",
    "HDFCBANK.BO": "500180",
    "500325": "500325",
    "532540": "532540",
    "500209": "500209",
    "500180": "500180",
}


class TestStep226SubscriptionRefCount(unittest.IsolatedAsyncioTestCase):
    """Regression suite covering STEP 226-A reference counting, alias handling, ownership, and concurrency."""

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
            for sec_id in ("500325", "532540", "500209", "500180")
        }

        MarketBroadcaster.reset_for_testing()
        self._pb = PaytmLiveBroadcast.get_instance()
        self._orig_pb_sub = self._pb.subscribe
        self._orig_pb_unsub = self._pb.unsubscribe

        self.sub_calls: List[List[str]] = []
        self.unsub_calls: List[List[str]] = []
        self.lock_states_in_lookup: List[bool] = []

        self._pb.subscribe = lambda sids: self.sub_calls.append(list(sids))
        self._pb.unsubscribe = lambda sids: self.unsub_calls.append(list(sids))

        self.broadcaster = MarketBroadcaster.get_instance()
        self.broadcaster.start(asyncio.get_running_loop())

    async def asyncTearDown(self):
        try:
            await self.broadcaster.stop()
        finally:
            self._urlretrieve_patcher.stop()
            DhanProvider._bse_symbol_to_security_id = self._orig_bse_sym_to_id
            DhanProvider._bse_security_id_to_metadata = self._orig_bse_id_to_meta
            self._pb.subscribe = self._orig_pb_sub
            self._pb.unsubscribe = self._orig_pb_unsub
            MarketBroadcaster.reset_for_testing()

    def _mock_get_security_id(self, delay: float = 0.0):
        broadcaster = self.broadcaster
        lock_states = self.lock_states_in_lookup

        def _resolver(_self, sym: str) -> str:
            lock_states.append(broadcaster._lock.locked())
            if delay > 0:
                time.sleep(delay)
            return SYMBOL_MAP.get(sym, sym)

        return _resolver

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

    # ── 1. Duplicate subscriptions ───────────────────────────────────────────

    async def test_01_duplicate_subscription_same_client_does_not_increment_refcount(self):
        """1. Repeating the same topic by one client keeps ref count at 1."""
        await self.broadcaster.register_client("c1")

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            first = await self.broadcaster.subscribe_topics("c1", ["reliance", "RELIANCE"])
            second = await self.broadcaster.subscribe_topics("c1", ["RELIANCE"])

        self.assertEqual(first, ["RELIANCE"])
        self.assertEqual(second, ["RELIANCE"])
        self.assertEqual(self.sub_calls, [["2885"]])
        self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 1})
        self._assert_invariants()

    # ── 2. Multiple aliases on same client ───────────────────────────────────

    async def test_02_multiple_aliases_same_client_count_as_one_upstream_subscriber(self):
        """2. Multiple aliases resolving to the same security ID count as 1 distinct client."""
        await self.broadcaster.register_client("c1")

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            await self.broadcaster.subscribe_topics(
                "c1",
                ["RELIANCE", "RELIANCE.NS", "reliance.bo", "ticker:RELIANCE", "2885", "ticker:2885", "2885.NS"],
            )

        # Only NSE security ID is forwarded to Paytm upstream; BSE:500325 is safely withheld
        self.assertEqual(self.sub_calls, [["2885"]])
        self.assertEqual(self.broadcaster._upstream_subscribers.get("2885"), {"c1"})
        self.assertEqual(self.broadcaster._upstream_subscribers.get("BSE:500325"), {"c1"})
        self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 1, "BSE:500325": 1})
        self._assert_invariants()

    # ── 3 & 4. Partial vs final alias removal ────────────────────────────────

    async def test_03_removing_one_alias_preserves_upstream_while_another_alias_active(self):
        """3. Removing one alias preserves upstream subscription while another alias remains active."""
        await self.broadcaster.register_client("c1")

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "RELIANCE.NS", "2885"])
            unsub = await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE", "2885"])

        self.assertEqual(unsub, ["RELIANCE", "2885"])
        self.assertEqual(self.unsub_calls, [])
        self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 1})
        self.assertEqual(self.broadcaster._upstream_subscribers.get("2885"), {"c1"})
        self.assertIn("c1", self.broadcaster._topic_subscribers.get("2885", set()))
        self._assert_invariants()

    async def test_04_removing_final_alias_releases_upstream_once(self):
        """4. Removing the final remaining alias releases upstream subscription exactly once."""
        await self.broadcaster.register_client("c1")

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "RELIANCE.NS"])
            await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE"])
            self.assertEqual(self.unsub_calls, [])

            final_unsub = await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE.NS"])
            repeat_unsub = await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE.NS"])

        self.assertEqual(final_unsub, ["RELIANCE.NS"])
        self.assertEqual(repeat_unsub, [])
        self.assertEqual(self.unsub_calls, [["2885"]])
        self.assertEqual(self.broadcaster._upstream_ref_counts, {})
        self.assertEqual(self.broadcaster._upstream_subscribers, {})
        self._assert_invariants()

    # ── 5. Multi-client distinct counting ────────────────────────────────────

    async def test_05_second_client_subscribing_same_security_increments_distinct_count(self):
        """5. A second client subscribing via alias increments distinct-client count to 2."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE"])
            self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 1})

            await self.broadcaster.subscribe_topics("c2", ["RELIANCE.NS"])
            self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 2})
            self.assertEqual(self.broadcaster._upstream_subscribers.get("2885"), {"c1", "c2"})

        self.assertEqual(self.sub_calls, [["2885"]])
        self._assert_invariants()

    # ── 6. Cross-client unsubscribe isolation ────────────────────────────────

    async def test_06_unsubscribing_unowned_topic_does_not_affect_other_client(self):
        """6. Unsubscribing a topic not held by client never affects another client's subscription."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "TCS"])
            await self.broadcaster.subscribe_topics("c2", ["INFY"])

            c2_unsub = await self.broadcaster.unsubscribe_topics(
                "c2",
                ["RELIANCE", "RELIANCE.NS", "2885", "TCS", "11536"],
            )

        self.assertEqual(c2_unsub, [])
        self.assertEqual(self.unsub_calls, [])
        self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 1, "11536": 1, "1594": 1})
        self.assertIn("c1", self.broadcaster._upstream_subscribers.get("2885", set()))
        self.assertIn("c1", self.broadcaster._upstream_subscribers.get("11536", set()))
        self._assert_invariants()

    # ── 7. Canonical alias prefix/suffix consistency ─────────────────────────

    async def test_07_unsubscribe_handles_ns_bo_ticker_and_numeric_consistently(self):
        """7. Subscribe/unsubscribe handles .NS, .BO, ticker:, and numeric IDs consistently."""
        await self.broadcaster.register_client("c1")
        aliases = ["TCS.NS", "TCS.BO", "ticker:TCS", "ticker:11536", "11536.NS", "11536"]

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            for idx, alias in enumerate(aliases):
                self.sub_calls.clear()
                self.unsub_calls.clear()
                subbed = await self.broadcaster.subscribe_topics("c1", [alias])
                self.assertEqual(subbed, [alias.strip().upper()])

                if alias == "TCS.BO":
                    # BSE-only subscription resolves to BSE:532540 and does not invoke Paytm upstream
                    self.assertEqual(self.sub_calls, [], f"BSE {alias} should not call Paytm subscribe")
                    self.assertEqual(self.broadcaster._upstream_ref_counts, {"BSE:532540": 1})
                    self.assertEqual(self.broadcaster._upstream_subscribers.get("BSE:532540"), {"c1"})

                    unsubbed = await self.broadcaster.unsubscribe_topics("c1", [alias])
                    self.assertEqual(unsubbed, [alias.strip().upper()])
                    self.assertEqual(self.unsub_calls, [], f"BSE {alias} should not call Paytm unsubscribe")
                    self.assertEqual(self.broadcaster._upstream_ref_counts, {})
                else:
                    # NSE aliases map to 11536 and interact with Paytm upstream
                    self.assertEqual(self.sub_calls, [["11536"]], f"Failed subscribe for {alias}")
                    self.assertEqual(self.broadcaster._upstream_ref_counts, {"11536": 1})
                    self.assertEqual(self.broadcaster._upstream_subscribers.get("11536"), {"c1"})

                    unsubbed = await self.broadcaster.unsubscribe_topics("c1", [alias])
                    self.assertEqual(unsubbed, [alias.strip().upper()])
                    self.assertEqual(self.unsub_calls, [["11536"]], f"Failed unsubscribe for {alias} (step {idx})")
                    self.assertEqual(self.broadcaster._upstream_ref_counts, {})

                self._assert_invariants()

    # ── 8. Unmapped fallback consistency ─────────────────────────────────────

    async def test_08_unmapped_symbol_fallback_subscribes_and_unsubscribes_consistently(self):
        """8. Unmapped fallback symbol subscribes and unsubscribes consistently across aliases."""
        await self.broadcaster.register_client("c1")

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            await self.broadcaster.subscribe_topics("c1", ["CUSTOMFALLBACK", "CUSTOMFALLBACK.NS"])
            self.assertEqual(self.sub_calls, [["CUSTOMFALLBACK"]])
            self.assertEqual(self.broadcaster._upstream_ref_counts, {"CUSTOMFALLBACK": 1})

            await self.broadcaster.unsubscribe_topics("c1", ["CUSTOMFALLBACK"])
            self.assertEqual(self.unsub_calls, [])
            self.assertEqual(self.broadcaster._upstream_ref_counts, {"CUSTOMFALLBACK": 1})

            await self.broadcaster.unsubscribe_topics("c1", ["CUSTOMFALLBACK.NS"])
            self.assertEqual(self.unsub_calls, [["CUSTOMFALLBACK"]])
            self.assertEqual(self.broadcaster._upstream_ref_counts, {})

        self._assert_invariants()

    # ── 9 & 10. Client unregister behavior ───────────────────────────────────

    async def test_09_repeated_unregister_client_is_idempotent(self):
        """9. Repeated unregister_client() releases all subscriptions exactly once."""
        await self.broadcaster.register_client("c1")

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "RELIANCE.NS", "ticker:RELIANCE", "*", "global"])

        await self.broadcaster.unregister_client("c1")
        await self.broadcaster.unregister_client("c1")

        self.assertEqual(self.unsub_calls, [["2885"]])
        self.assertEqual(self.broadcaster.active_client_count, 0)
        self.assertEqual(self.broadcaster._upstream_ref_counts, {})
        self.assertEqual(self.broadcaster._upstream_subscribers, {})
        self.assertEqual(self.broadcaster._topic_subscribers, {})
        self._assert_invariants()

    async def test_10_unregister_one_client_preserves_other_client_subscriptions(self):
        """10. Unregistering one client preserves subscriptions active for other clients."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "TCS"])
            await self.broadcaster.subscribe_topics("c2", ["RELIANCE.BO", "INFY"])

        # Prior to unregister: RELIANCE (2885) and TCS (11536) on c1; RELIANCE.BO (BSE:500325) and INFY (1594) on c2
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("2885"), 1)
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("11536"), 1)
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("1594"), 1)

        await self.broadcaster.unregister_client("c1")

        # c1's unregistration releases its NSE subscriptions (2885 and 11536)
        unsub_sids = [sid for call in self.unsub_calls for sid in call]
        self.assertIn("2885", unsub_sids)
        self.assertIn("11536", unsub_sids)
        self.assertNotIn("BSE:500325", unsub_sids)
        self.assertNotIn("1594", unsub_sids)

        # c2's subscriptions remain active and isolated
        self.assertEqual(self.broadcaster._upstream_ref_counts, {"BSE:500325": 1, "1594": 1})
        self.assertEqual(self.broadcaster._upstream_subscribers.get("BSE:500325"), {"c2"})
        self.assertEqual(self.broadcaster._upstream_subscribers.get("1594"), {"c2"})
        self.assertEqual(self.broadcaster.active_client_count, 1)
        self._assert_invariants()

        # Unregistering c2 cleanly cleans up c2's state; only INFY (1594) sent to Paytm unsubscribe
        self.unsub_calls.clear()
        await self.broadcaster.unregister_client("c2")
        self.assertEqual(self.unsub_calls, [["1594"]])
        self.assertEqual(self.broadcaster._upstream_ref_counts, {})
        self.assertEqual(self.broadcaster.active_client_count, 0)
        self._assert_invariants()

    # ── 11 & 12. 0->1 and 1->0 transition semantics ──────────────────────────

    async def test_11_upstream_subscribe_called_only_on_zero_to_one_transition(self):
        """11. PaytmLiveBroadcast.subscribe() runs strictly on 0->1 distinct-client transition."""
        for cid in ("c1", "c2", "c3"):
            await self.broadcaster.register_client(cid)

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE"])
            await self.broadcaster.subscribe_topics("c2", ["RELIANCE.NS"])
            await self.broadcaster.subscribe_topics("c3", ["2885"])
            self.assertEqual(self.sub_calls, [["2885"]])

            # Drop all three clients -> 0
            await self.broadcaster.unregister_client("c1")
            await self.broadcaster.unregister_client("c2")
            await self.broadcaster.unregister_client("c3")
            self.assertEqual(self.broadcaster._upstream_ref_counts, {})

            # Re-add new client -> transitions 0 -> 1 again
            await self.broadcaster.register_client("c4")
            await self.broadcaster.subscribe_topics("c4", ["ticker:RELIANCE"])
            self.assertEqual(self.sub_calls, [["2885"], ["2885"]])

        self._assert_invariants()

    async def test_12_upstream_unsubscribe_called_only_on_one_to_zero_transition(self):
        """12. PaytmLiveBroadcast.unsubscribe() runs strictly on 1->0 distinct-client transition."""
        for cid in ("c1", "c2", "c3"):
            await self.broadcaster.register_client(cid)

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE"])
            await self.broadcaster.subscribe_topics("c2", ["RELIANCE.NS"])
            await self.broadcaster.subscribe_topics("c3", ["ticker:RELIANCE"])

            await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE"])
            self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 2})
            self.assertEqual(self.unsub_calls, [])

            await self.broadcaster.unsubscribe_topics("c2", ["RELIANCE.NS"])
            self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 1})
            self.assertEqual(self.unsub_calls, [])

            await self.broadcaster.unsubscribe_topics("c3", ["ticker:RELIANCE"])
            self.assertEqual(self.broadcaster._upstream_ref_counts, {})
            self.assertEqual(self.unsub_calls, [["2885"]])

        self._assert_invariants()

    # ── 13. Lock-free broker lookup ──────────────────────────────────────────

    async def test_13_broker_instrument_lookup_runs_outside_broadcaster_lock(self):
        """13. Broker and BSE instrument lookups execute while broadcaster._lock is unlocked."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")

        bse_lookup_calls: List[str] = []
        nse_lookup_calls: List[str] = []

        def _tracking_nse(_self, sym: str) -> str:
            self.lock_states_in_lookup.append(self.broadcaster._lock.locked())
            nse_lookup_calls.append(sym)
            return SYMBOL_MAP.get(sym, sym)

        def _tracking_bse(_self, sym: str) -> Optional[str]:
            self.lock_states_in_lookup.append(self.broadcaster._lock.locked())
            bse_lookup_calls.append(sym)
            clean = str(sym or "").strip().upper()
            return BSE_SYMBOL_MAP.get(clean)

        with patch.object(PaytmMoneyProvider, "_get_security_id", _tracking_nse), \
             patch.object(DhanProvider, "get_bse_security_id", _tracking_bse):
            # 1. Subscribe path: cold NSE symbol lookup
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE"])

            # 2. Defensive fallback unsubscribe path: pre-populated NSE topic without sec_id
            with self.broadcaster._lock:
                self.broadcaster._symbol_to_sec_id.pop("TCS", None)
                self.broadcaster._client_topics["c2"].add("TCS.NS")
                self.broadcaster._client_topic_sec_ids["c2"].pop("TCS.NS", None)

            await self.broadcaster.unsubscribe_topics("c2", ["TCS.NS"])

            # 3. Defensive unregister fallback resolution path: pre-populated BSE topic without sec_id
            with self.broadcaster._lock:
                self.broadcaster._symbol_to_sec_id.pop("INFY.BO", None)
                self.broadcaster._symbol_to_sec_id.pop("INFY", None)
                self.broadcaster._client_topics["c2"].add("INFY.BO")
                self.broadcaster._client_topic_sec_ids["c2"].pop("INFY.BO", None)

            nse_calls_before_bse_unregister = list(nse_lookup_calls)

            await self.broadcaster.unregister_client("c2")

        # Verify all lookups executed while broadcaster._lock was released
        self.assertGreaterEqual(len(self.lock_states_in_lookup), 3)
        self.assertFalse(
            any(self.lock_states_in_lookup),
            f"Expected lock to be released during lookup, saw: {self.lock_states_in_lookup}",
        )

        # Verify BSE resolution used the dedicated DhanProvider BSE metadata accessor
        self.assertIn("INFY.BO", bse_lookup_calls)

        # Verify BSE resolution does not introduce an NSE fallback
        new_nse_calls = nse_lookup_calls[len(nse_calls_before_bse_unregister):]
        self.assertNotIn("INFY", new_nse_calls)
        self.assertNotIn("INFY.BO", new_nse_calls)

    # ── 14. Post-partial-unsubscribe tick routing ────────────────────────────

    async def test_14_client_tick_routing_remains_functional_after_partial_alias_removal(self):
        """14. Client still receives ticks for security ID after removing numeric/other alias."""
        q1 = await self.broadcaster.register_client("c1")

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "2885", "RELIANCE.NS"])
            await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE", "2885"])

        # Dispatch tick carrying only security_id (no explicit 'symbol' key)
        self.broadcaster.on_broker_tick({
            "data": [{"security_id": "2885", "last_price": 2975.5, "volume": 500}],
        })

        tick = await asyncio.wait_for(q1.get(), timeout=1.0)
        self.assertEqual(tick["event_type"], "tick")
        self.assertEqual(tick["data"]["security_id"], "2885")
        self.assertEqual(tick["data"]["last_price"], 2975.5)
        self.assertEqual(tick["data"]["volume"], 500)

    # ── 15. MarketStreamManager compatibility ────────────────────────────────

    async def test_15_market_stream_manager_public_apis_and_get_status_compatibility(self):
        """15. Existing MarketStreamManager APIs and get_status() telemetry remain backward compatible."""
        sm = MarketStreamManager()
        orig_connected = sm.is_connected
        orig_broker = sm.active_broker_name
        orig_syms = set(sm.subscribed_symbols)
        orig_listeners = list(sm.listeners)

        received_by_listener = []
        listener_cb = lambda payload: received_by_listener.append(payload)

        try:
            q1 = await self.broadcaster.register_client("c1")
            with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
                await self.broadcaster.subscribe_topics("c1", ["1333"])

            self.assertTrue(sm.connect("paytm"))
            sm.subscribe(["HDFCBANK"])
            self.assertIn("HDFCBANK", sm.subscribed_symbols)
            sm.register_listener(listener_cb)

            sm.dispatch_tick({"data": [{"security_id": "1333", "last_price": 1620.0, "volume": 200}]})
            self.assertEqual(len(received_by_listener), 1)
            bridged_tick = await asyncio.wait_for(q1.get(), timeout=1.0)
            self.assertEqual(bridged_tick["data"]["last_price"], 1620.0)

            status = sm.get_status()
            for required_key in (
                "status",
                "connected",
                "broker",
                "subscribedSymbols",
                "subscribedCount",
                "uptime",
                "lastHeartbeat",
                "latency",
                "reconnectCount",
                "broadcasterRunning",
                "activeClients",
            ):
                self.assertIn(required_key, status)

            self.assertEqual(status["status"], "ok")
            self.assertTrue(status["connected"])
            self.assertTrue(status["broadcasterRunning"])
            self.assertEqual(status["activeClients"], 1)

            sm.unsubscribe(["HDFCBANK"])
            self.assertNotIn("HDFCBANK", sm.subscribed_symbols)
            sm.disconnect()
            self.assertFalse(sm.is_connected)
        finally:
            sm.is_connected = orig_connected
            sm.active_broker_name = orig_broker
            sm.subscribed_symbols = orig_syms
            sm.listeners = orig_listeners

    # ── 16 & 17. Concurrency & Race-Condition Stress Tests ───────────────────

    async def test_16_concurrent_async_subscribe_unsubscribe_unregister_invariants(self):
        """16. Concurrent async client churn preserves ref counts and active client subscriptions."""
        q_stay_0 = await self.broadcaster.register_client("stay_0")
        q_stay_1 = await self.broadcaster.register_client("stay_1")
        churn_ids = [f"churn_{i}" for i in range(12)]
        for cid in churn_ids:
            await self.broadcaster.register_client(cid)

        with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id()):
            await self.broadcaster.subscribe_topics("stay_0", ["RELIANCE", "RELIANCE.NS"])
            await self.broadcaster.subscribe_topics("stay_1", ["TCS", "ticker:TCS"])

            async def churn_worker(idx: int):
                cid = f"churn_{idx}"
                # Overlapping valid aliases + non-owned topics + duplicate calls
                await self.broadcaster.subscribe_topics(cid, ["RELIANCE", "RELIANCE.BO", "2885"])
                await asyncio.sleep(0)
                await self.broadcaster.subscribe_topics(cid, ["RELIANCE", "TCS.NS", "INFY"])
                await asyncio.sleep(0)
                # Try unsubscribing held and unowned topics
                await self.broadcaster.unsubscribe_topics(cid, ["RELIANCE", "HDFCBANK", "1333"])
                await asyncio.sleep(0)
                if idx % 2 == 0:
                    await self.broadcaster.unsubscribe_topics(cid, ["RELIANCE.BO", "2885", "TCS.NS", "INFY"])
                else:
                    await self.broadcaster.unregister_client(cid)
                # Repeated unregister should stay idempotent
                await self.broadcaster.unregister_client(cid)

            async def hostile_unsub_worker():
                for _ in range(15):
                    await self.broadcaster.unsubscribe_topics("stay_1", ["RELIANCE", "RELIANCE.NS", "2885"])
                    await asyncio.sleep(0)

            await asyncio.gather(
                *(churn_worker(i) for i in range(len(churn_ids))),
                hostile_unsub_worker(),
            )

            self._assert_invariants()
            # Only stay_0 holds 2885 and only stay_1 holds 11536; INFY (1594) must have dropped to 0
            self.assertEqual(self.broadcaster._upstream_subscribers.get("2885"), {"stay_0"})
            self.assertEqual(self.broadcaster._upstream_subscribers.get("11536"), {"stay_1"})
            self.assertNotIn("1594", self.broadcaster._upstream_ref_counts)
            self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 1, "11536": 1})

            # Partial unsub on stay_0 must still keep routing functional
            await self.broadcaster.unsubscribe_topics("stay_0", ["RELIANCE"])
            self.broadcaster.on_broker_tick({
                "data": [
                    {"security_id": "2885", "last_price": 2910.0},
                    {"security_id": "11536", "last_price": 3890.0},
                ]
            })

            t0 = await asyncio.wait_for(q_stay_0.get(), timeout=1.0)
            t1 = await asyncio.wait_for(q_stay_1.get(), timeout=1.0)
            self.assertEqual(t0["data"]["security_id"], "2885")
            self.assertEqual(t1["data"]["security_id"], "11536")

            # Clean up staying clients -> all upstream counts must balance out cleanly
            await self.broadcaster.unregister_client("stay_0")
            await self.broadcaster.unregister_client("stay_1")

        self.assertEqual(self.broadcaster._upstream_ref_counts, {})
        self.assertEqual(self.broadcaster._upstream_subscribers, {})

        flat_subs = [sid for batch in self.sub_calls for sid in batch]
        flat_unsubs = [sid for batch in self.unsub_calls for sid in batch]
        for sid in set(flat_subs) | set(flat_unsubs):
            self.assertEqual(
                flat_subs.count(sid),
                flat_unsubs.count(sid),
                f"Subscribe/unsubscribe transition count unbalanced for {sid}: sub={flat_subs.count(sid)}, unsub={flat_unsubs.count(sid)}",
            )

    async def test_17_concurrent_broker_thread_ticks_and_async_subscriptions_no_deadlock(self):
        """17. Broker worker thread ticks + stats run cleanly alongside async subscription changes with lookup latency."""
        q_main = await self.broadcaster.register_client("c_main")
        for i in range(6):
            await self.broadcaster.register_client(f"c_{i}")

        stop_thread = threading.Event()
        thread_errors: List[Exception] = []

        def broker_thread():
            try:
                i = 0
                while not stop_thread.is_set():
                    self.broadcaster.on_broker_tick({
                        "data": [{"security_id": "2885", "last_price": 2900.0 + (i % 10)}]
                    })
                    self.broadcaster.get_stats()
                    i += 1
                    time.sleep(0.002)
            except Exception as exc:
                thread_errors.append(exc)

        t = threading.Thread(target=broker_thread, daemon=True)
        t.start()

        try:
            with patch.object(PaytmMoneyProvider, "_get_security_id", self._mock_get_security_id(delay=0.005)):
                # Run subscription churn while lookup executes off-lock and broker thread pushes ticks
                await self.broadcaster.subscribe_topics("c_main", ["RELIANCE.NS"])
                await asyncio.gather(
                    *(self.broadcaster.subscribe_topics(f"c_{i}", ["RELIANCE", "TCS.BO"]) for i in range(6))
                )
                await asyncio.gather(
                    *(self.broadcaster.unregister_client(f"c_{i}") for i in range(6))
                )
                self._assert_invariants()
                self.assertEqual(self.broadcaster._upstream_ref_counts, {"2885": 1})
                # Deterministically wait (bounded) for at least one broker tick to reach c_main
                deadline = time.monotonic() + 2.0
                while q_main.qsize() == 0 and time.monotonic() < deadline:
                    await asyncio.sleep(0.002)
                await self.broadcaster.unregister_client("c_main")
        finally:
            stop_thread.set()
            t.join(timeout=2.0)

        self.assertFalse(t.is_alive(), "Broker tick thread failed to terminate cleanly")
        self.assertEqual(thread_errors, [])
        self.assertEqual(self.broadcaster._upstream_ref_counts, {})
        self.assertEqual(self.broadcaster._upstream_subscribers, {})
        # c_main received at least one tick while churn ran
        self.assertGreater(q_main.qsize(), 0)


if __name__ == "__main__":
    unittest.main()

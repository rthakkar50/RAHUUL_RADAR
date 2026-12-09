"""
RAHUUL RADAR — STEP 235-B: Exchange-Aware MarketBroadcaster NSE/BSE Resolution Regression Tests
=============================================================================================
Permanent automated regression test suite covering STEP 235-A MarketBroadcaster
exchange-aware symbol resolution, NSE/BSE identity separation, and Paytm upstream safety gate.

Strict Scope & Invariants:
- Modify ONLY this file.
- No modifications to market/stream_manager.py, market/dhan_provider.py, or any existing test.
- No real network connections, no instrument master downloads, no real Paytm broker connections.
- Fully isolated in-memory mocks and deterministic synthetic metadata.
- All ref_count invariants verified throughout:
  _upstream_ref_counts[sid] == len(_upstream_subscribers[sid])
"""

import os
import sys
import time
import asyncio
import threading
import unittest
from typing import Dict, List, Set, Any
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.stream_manager import MarketBroadcaster
from market.paytm_websocket import PaytmLiveBroadcast
from market.dhan_provider import DhanProvider
from market.paytm_provider import PaytmMoneyProvider


# ─────────────────────────────────────────────────────────────────────────────
# Deterministic Synthetic Fixture Maps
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
}


class BaseStep235TestCase(unittest.IsolatedAsyncioTestCase):
    """Base fixture providing isolated MarketBroadcaster with synthetic provider mappings."""

    async def asyncSetUp(self):
        # 1. Prevent accidental network downloads
        self._urlretrieve_patcher = patch(
            "urllib.request.urlretrieve",
            side_effect=RuntimeError("Network access forbidden in unit tests"),
        )
        self._urlretrieve_patcher.start()

        # 2. Reset broadcaster singleton
        MarketBroadcaster.reset_for_testing()

        # 3. Intercept PaytmLiveBroadcast upstream calls
        self._pb = PaytmLiveBroadcast.get_instance()
        self._orig_pb_sub = self._pb.subscribe
        self._orig_pb_unsub = self._pb.unsubscribe

        self.sub_calls: List[List[str]] = []
        self.unsub_calls: List[List[str]] = []

        self._pb.subscribe = lambda sids: self.sub_calls.append(list(sids))
        self._pb.unsubscribe = lambda sids: self.unsub_calls.append(list(sids))

        # 4. Save and set synthetic class-level caches on DhanProvider
        self._orig_bse_sym_to_id = dict(DhanProvider._bse_symbol_to_security_id)
        self._orig_bse_id_to_meta = dict(DhanProvider._bse_security_id_to_metadata)
        self._orig_bse_sym_to_meta = dict(DhanProvider._bse_symbol_to_metadata)

        DhanProvider._bse_symbol_to_security_id = dict(BSE_SYNTHETIC_MAP)
        DhanProvider._bse_security_id_to_metadata = {
            sec_id: {"SEM_SMST_SECURITY_ID": sec_id, "SEM_EXM_EXCH_ID": "BSE"}
            for sec_id in ("500325", "532540", "500209", "500180")
        }

        # 5. Patch PaytmMoneyProvider symbol resolution for NSE
        self._orig_paytm_get_sec_id = PaytmMoneyProvider._get_security_id

        def _mock_paytm_get_sec_id(_self, sym: str) -> str:
            clean = str(sym or "").strip().upper().replace(".NS", "").replace(".BO", "")
            return NSE_SYNTHETIC_MAP.get(clean, clean)

        self._paytm_patcher = patch.object(
            PaytmMoneyProvider, "_get_security_id", _mock_paytm_get_sec_id
        )
        self._paytm_patcher.start()

        # 6. Initialize and start MarketBroadcaster
        self.broadcaster = MarketBroadcaster.get_instance()
        self.broadcaster.start(asyncio.get_running_loop())

    async def asyncTearDown(self):
        try:
            await self.broadcaster.stop()
        finally:
            self._paytm_patcher.stop()
            self._urlretrieve_patcher.stop()

            # Restore DhanProvider class caches
            DhanProvider._bse_symbol_to_security_id = self._orig_bse_sym_to_id
            DhanProvider._bse_security_id_to_metadata = self._orig_bse_id_to_meta
            DhanProvider._bse_symbol_to_metadata = self._orig_bse_sym_to_meta

            # Restore PaytmLiveBroadcast methods
            self._pb.subscribe = self._orig_pb_sub
            self._pb.unsubscribe = self._orig_pb_unsub

            MarketBroadcaster.reset_for_testing()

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


# ─────────────────────────────────────────────────────────────────────────────
# PART A — SYMBOL RESOLUTION
# ─────────────────────────────────────────────────────────────────────────────

class TestStep235SymbolResolution(BaseStep235TestCase):
    """Part A: Verify exchange-aware symbol resolution between NSE and BSE."""

    async def test_01_plain_reliance_resolves_to_nse_2885(self):
        """1. Plain RELIANCE resolves to NSE identifier 2885."""
        res = self.broadcaster._resolve_security_id("RELIANCE")
        self.assertEqual(res, "2885")

    async def test_02_reliance_ns_resolves_to_nse_2885(self):
        """2. RELIANCE.NS resolves to NSE identifier 2885."""
        res = self.broadcaster._resolve_security_id("RELIANCE.NS")
        self.assertEqual(res, "2885")

    async def test_03_reliance_bo_resolves_to_bse_500325(self):
        """3. RELIANCE.BO resolves to exchange-qualified BSE:500325."""
        res = self.broadcaster._resolve_security_id("RELIANCE.BO")
        self.assertEqual(res, "BSE:500325")

    async def test_04_tcs_bo_resolves_to_bse_532540(self):
        """4. TCS.BO resolves to exchange-qualified BSE:532540."""
        res = self.broadcaster._resolve_security_id("TCS.BO")
        self.assertEqual(res, "BSE:532540")

    async def test_05_infy_bo_resolves_to_bse_500209(self):
        """5. INFY.BO resolves to exchange-qualified BSE:500209."""
        res = self.broadcaster._resolve_security_id("INFY.BO")
        self.assertEqual(res, "BSE:500209")

    async def test_06_hdfcbank_bo_resolves_to_bse_500180(self):
        """6. HDFCBANK.BO resolves to exchange-qualified BSE:500180."""
        res = self.broadcaster._resolve_security_id("HDFCBANK.BO")
        self.assertEqual(res, "BSE:500180")

    async def test_07_mixed_case_bo_aliases_resolve_consistently(self):
        """7. Mixed-case .BO aliases (reliance.bo, Reliance.Bo, tcs.BO) resolve consistently."""
        self.assertEqual(self.broadcaster._resolve_security_id("reliance.bo"), "BSE:500325")
        self.assertEqual(self.broadcaster._resolve_security_id("Reliance.Bo"), "BSE:500325")
        self.assertEqual(self.broadcaster._resolve_security_id("tcs.BO"), "BSE:532540")
        self.assertEqual(self.broadcaster._resolve_security_id("TCS.bo"), "BSE:532540")

    async def test_08_ticker_prefix_bo_resolves_consistently(self):
        """8. ticker: prefix on .BO symbols resolves consistently."""
        self.assertEqual(self.broadcaster._resolve_security_id("ticker:RELIANCE.BO"), "BSE:500325")
        self.assertEqual(self.broadcaster._resolve_security_id("TICKER:tcs.bo"), "BSE:532540")

    async def test_09_explicit_bse_prefixed_numeric_id_preserves_identity(self):
        """9. Explicit BSE:500325 preserves its exchange-qualified identity."""
        self.assertEqual(self.broadcaster._resolve_security_id("BSE:500325"), "BSE:500325")
        self.assertEqual(self.broadcaster._resolve_security_id("bse:500325"), "BSE:500325")
        self.assertEqual(self.broadcaster._resolve_security_id("ticker:BSE:500325"), "BSE:500325")

    async def test_10_bare_numeric_id_remains_unqualified(self):
        """10. Bare numeric 500325 remains unqualified (not automatically classified as BSE)."""
        self.assertEqual(self.broadcaster._resolve_security_id("500325"), "500325")
        self.assertEqual(self.broadcaster._resolve_security_id("2885"), "2885")

    async def test_11_unknown_bo_never_falls_back_to_nse(self):
        """11. UNKNOWN.BO never falls back to the NSE symbol mapping."""
        # Even if Paytm provider has an entry for "UNKNOWN", UNKNOWN.BO must NOT receive it
        NSE_SYNTHETIC_MAP["UNKNOWN"] = "99999"
        res = self.broadcaster._resolve_security_id("UNKNOWN.BO")
        self.assertEqual(res, "UNKNOWN.BO")
        self.assertNotEqual(res, "99999")

    async def test_12_missing_bse_metadata_fails_safely(self):
        """12. Missing BSE metadata fails safely returning clean symbol without exception."""
        res = self.broadcaster._resolve_security_id("NONEXISTENT_STOCK.BO")
        self.assertEqual(res, "NONEXISTENT_STOCK.BO")


# ─────────────────────────────────────────────────────────────────────────────
# PART B — UPSTREAM PAYTM SAFETY GATE
# ─────────────────────────────────────────────────────────────────────────────

class TestStep235UpstreamPaytmSafetyGate(BaseStep235TestCase):
    """Part B: Verify critical Paytm safety gate withholds BSE IDs and prevents cold starts."""

    async def test_13_bse_only_subscribe_does_not_call_paytm_subscribe(self):
        """1. BSE-only subscribe does not call PaytmLiveBroadcast.subscribe()."""
        await self.broadcaster.register_client("c1")
        subbed = await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO", "BSE:532540"])
        self.assertEqual(subbed, ["RELIANCE.BO", "BSE:532540"])
        self.assertEqual(self.sub_calls, [], "Paytm subscribe must NOT be called for BSE instruments")

    async def test_14_bse_only_subscribe_does_not_invoke_ensure_upstream_connected(self):
        """2. BSE-only subscribe does not invoke _ensure_upstream_connected()."""
        with patch.object(self.broadcaster, "_ensure_upstream_connected") as mock_connect:
            await self.broadcaster.register_client("c1")
            await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO"])
            mock_connect.assert_not_called()

    async def test_15_mixed_nse_bse_subscriptions_forward_only_verified_nse_ids(self):
        """3. Mixed NSE/BSE subscriptions forward only verified NSE IDs to Paytm."""
        with patch.object(self.broadcaster, "_ensure_upstream_connected") as mock_connect:
            await self.broadcaster.register_client("c1")
            subbed = await self.broadcaster.subscribe_topics(
                "c1", ["RELIANCE", "TCS.BO", "INFY.NS", "HDFCBANK.BO"]
            )
            self.assertEqual(subbed, ["RELIANCE", "TCS.BO", "INFY.NS", "HDFCBANK.BO"])

            # Exactly one subscribe call containing only NSE IDs
            self.assertEqual(len(self.sub_calls), 1)
            called_sids = set(self.sub_calls[0])
            self.assertEqual(called_sids, {"2885", "1594"})
            self.assertNotIn("BSE:532540", called_sids)
            self.assertNotIn("BSE:500180", called_sids)
            self.assertNotIn("532540", called_sids)
            self.assertNotIn("500180", called_sids)
            mock_connect.assert_called_once()

    async def test_16_bse_ids_remain_tracked_internally_as_exchange_qualified(self):
        """4. BSE IDs remain tracked internally using exchange-qualified identifiers."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO"])

        self.assertEqual(
            self.broadcaster._client_topic_sec_ids["c1"]["RELIANCE.BO"], "BSE:500325"
        )
        self.assertIn("c1", self.broadcaster._topic_subscribers["BSE:500325"])
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)
        self.assertEqual(self.broadcaster._upstream_subscribers.get("BSE:500325"), {"c1"})
        self._assert_invariants()

    async def test_17_bse_ids_never_reach_paytm_subscribe_through_direct_helper_call(self):
        """5. BSE IDs never reach PaytmLiveBroadcast.subscribe() through a direct helper call."""
        # Pure BSE call
        self.broadcaster._call_upstream_subscribe(["BSE:500325", "BSE:532540"])
        self.assertEqual(self.sub_calls, [])

        # Mixed call
        self.broadcaster._call_upstream_subscribe(["2885", "BSE:500325"])
        self.assertEqual(self.sub_calls, [["2885"]])

    async def test_18_bse_only_unsubscribe_never_calls_paytm_unsubscribe(self):
        """6. BSE-only unsubscribe never calls PaytmLiveBroadcast.unsubscribe()."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO"])
        unsubbed = await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE.BO"])
        self.assertEqual(unsubbed, ["RELIANCE.BO"])
        self.assertEqual(self.unsub_calls, [])

        # Direct helper call
        self.broadcaster._call_upstream_unsubscribe(["BSE:500325"])
        self.assertEqual(self.unsub_calls, [])

    async def test_19_mixed_unregister_releases_nse_upstream_withholds_bse(self):
        """7. Mixed unregister releases NSE upstream IDs but withholds BSE IDs."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "RELIANCE.BO"])
        self.assertEqual(self.sub_calls, [["2885"]])

        await self.broadcaster.unregister_client("c1")
        self.assertEqual(self.unsub_calls, [["2885"]])
        self._assert_invariants()

    async def test_20_unregistering_bse_only_client_does_not_initiate_paytm_connection(self):
        """8. Unregistering a BSE-only client does not initiate Paytm connection attempts."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO"])

        with patch.object(self.broadcaster, "_ensure_upstream_connected") as mock_connect:
            await self.broadcaster.unregister_client("c1")
            mock_connect.assert_not_called()
        self.assertEqual(self.unsub_calls, [])


# ─────────────────────────────────────────────────────────────────────────────
# PART C — REFERENCE COUNTING & OWNERSHIP
# ─────────────────────────────────────────────────────────────────────────────

class TestStep235ReferenceCountingAndOwnership(BaseStep235TestCase):
    """Part C: Verify STEP 226 distinct-client reference counting invariants for BSE."""

    async def test_21_duplicate_bse_aliases_same_client_count_once(self):
        """1. Duplicate BSE aliases resolving to the same BSE ID count once per client."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics(
            "c1", ["RELIANCE.BO", "reliance.bo", "ticker:RELIANCE.BO", "BSE:500325"]
        )

        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)
        self.assertEqual(self.broadcaster._upstream_subscribers.get("BSE:500325"), {"c1"})
        self._assert_invariants()

    async def test_22_two_clients_subscribing_same_bse_instrument_produce_refcount_2(self):
        """2. Two clients subscribing to the same BSE instrument produce ref_count 2."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")

        await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO"])
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)

        await self.broadcaster.subscribe_topics("c2", ["BSE:500325"])
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 2)
        self.assertEqual(self.broadcaster._upstream_subscribers.get("BSE:500325"), {"c1", "c2"})
        self._assert_invariants()

    async def test_23_unsubscribing_one_client_preserves_other_client_subscription(self):
        """3. Unsubscribing one client preserves the other client's subscription."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO"])
        await self.broadcaster.subscribe_topics("c2", ["BSE:500325"])

        await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE.BO"])
        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)
        self.assertEqual(self.broadcaster._upstream_subscribers.get("BSE:500325"), {"c2"})
        self._assert_invariants()

    async def test_24_repeated_unsubscribe_does_not_corrupt_bse_reference_counts(self):
        """4. Repeated unsubscribe does not corrupt BSE reference counts."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO"])
        await self.broadcaster.subscribe_topics("c2", ["BSE:500325"])

        await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE.BO"])
        # Repeated attempt to unsubscribe unowned topic
        await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE.BO"])
        await self.broadcaster.unsubscribe_topics("c1", ["BSE:500325"])

        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)
        self.assertEqual(self.broadcaster._upstream_subscribers.get("BSE:500325"), {"c2"})
        self._assert_invariants()

    async def test_25_repeated_unregister_is_idempotent(self):
        """5. Repeated unregister is idempotent and preserves remaining client state."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO"])
        await self.broadcaster.subscribe_topics("c2", ["BSE:500325"])

        await self.broadcaster.unregister_client("c1")
        await self.broadcaster.unregister_client("c1")

        self.assertEqual(self.broadcaster._upstream_ref_counts.get("BSE:500325"), 1)
        self.assertEqual(self.broadcaster._upstream_subscribers.get("BSE:500325"), {"c2"})
        self._assert_invariants()

    async def test_26_bse_and_nse_identities_remain_isolated_in_refcounts(self):
        """6. BSE and NSE identities remain isolated under separate keys in ref counts."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE", "RELIANCE.BO"])

        self.assertEqual(
            self.broadcaster._upstream_ref_counts,
            {"2885": 1, "BSE:500325": 1},
        )

        await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE"])
        self.assertEqual(
            self.broadcaster._upstream_ref_counts,
            {"BSE:500325": 1},
        )
        self._assert_invariants()

    async def test_27_invariant_maintained_throughout_all_operations(self):
        """7. _upstream_ref_counts[sid] == len(_upstream_subscribers[sid]) holds throughout."""
        await self.broadcaster.register_client("c1")
        await self.broadcaster.register_client("c2")
        await self.broadcaster.register_client("c3")

        # Subscribe various topics
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO", "TCS.BO"])
        self._assert_invariants()

        await self.broadcaster.subscribe_topics("c2", ["BSE:500325", "INFY"])
        self._assert_invariants()

        await self.broadcaster.subscribe_topics("c3", ["RELIANCE.BO", "INFY", "TCS"])
        self._assert_invariants()

        # Partial unsubscriptions
        await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE.BO"])
        self._assert_invariants()

        await self.broadcaster.unregister_client("c2")
        self._assert_invariants()

        await self.broadcaster.unregister_client("c3")
        self._assert_invariants()

        await self.broadcaster.unregister_client("c1")
        self._assert_invariants()
        self.assertEqual(self.broadcaster._upstream_ref_counts, {})


# ─────────────────────────────────────────────────────────────────────────────
# PART D — TICK ROUTING ISOLATION
# ─────────────────────────────────────────────────────────────────────────────

class TestStep235TickRoutingIsolation(BaseStep235TestCase):
    """Part D: Verify tick routing isolation using synthetic in-memory ticks."""

    async def test_28_bse_subscriber_does_not_receive_nse_tick_for_same_company(self):
        """1. BSE-qualified subscriptions do not accidentally deliver an NSE tick with same company symbol."""
        q1 = await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO"])

        # Send synthetic NSE tick for RELIANCE (sec_id: 2885, symbol: RELIANCE)
        self.broadcaster.on_broker_tick({
            "data": [{
                "security_id": "2885",
                "symbol": "RELIANCE",
                "last_price": 2500.0,
                "volume": 1000,
            }]
        })
        await asyncio.sleep(0.05)

        self.assertTrue(q1.empty(), "BSE subscriber c1 should NOT have received NSE tick")

    async def test_29_nse_subscriber_does_not_receive_bse_qualified_tick(self):
        """2. NSE subscribers do not receive BSE-qualified ticks."""
        q2 = await self.broadcaster.register_client("c2")
        await self.broadcaster.subscribe_topics("c2", ["RELIANCE"])

        # Send synthetic BSE tick (sec_id: BSE:500325, symbol: RELIANCE.BO)
        self.broadcaster.on_broker_tick({
            "data": [{
                "security_id": "BSE:500325",
                "symbol": "RELIANCE.BO",
                "last_price": 2505.0,
                "volume": 500,
            }]
        })
        await asyncio.sleep(0.05)

        self.assertTrue(q2.empty(), "NSE subscriber c2 should NOT have received BSE tick")

    async def test_30_internal_bse_routing_preserves_exchange_identity(self):
        """3. Internal BSE routing preserves exchange identity to both .BO and BSE: subscribers."""
        q1 = await self.broadcaster.register_client("c1")
        q2 = await self.broadcaster.register_client("c2")

        await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO"])
        await self.broadcaster.subscribe_topics("c2", ["BSE:500325"])

        # Dispatch synthetic BSE tick
        self.broadcaster.on_broker_tick({
            "data": [{
                "security_id": "BSE:500325",
                "last_price": 2505.0,
                "volume": 200,
            }]
        })
        await asyncio.sleep(0.05)

        self.assertFalse(q1.empty(), "c1 (RELIANCE.BO) should have received BSE tick")
        self.assertFalse(q2.empty(), "c2 (BSE:500325) should have received BSE tick")

        event1 = q1.get_nowait()
        event2 = q2.get_nowait()
        self.assertEqual(event1["data"]["security_id"], "BSE:500325")
        self.assertEqual(event2["data"]["security_id"], "BSE:500325")
        self.assertEqual(event1["data"]["last_price"], 2505.0)

    async def test_31_partial_alias_removal_preserves_remaining_correct_route(self):
        """4. Partial alias removal preserves the remaining correct route."""
        q1 = await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["RELIANCE.BO", "BSE:500325"])

        # Unsubscribe only RELIANCE.BO, leaving BSE:500325 active
        await self.broadcaster.unsubscribe_topics("c1", ["RELIANCE.BO"])

        self.broadcaster.on_broker_tick({
            "data": [{
                "security_id": "BSE:500325",
                "last_price": 2510.0,
                "volume": 300,
            }]
        })
        await asyncio.sleep(0.05)

        self.assertFalse(q1.empty(), "c1 should still receive tick via remaining BSE:500325 topic")
        event = q1.get_nowait()
        self.assertEqual(event["data"]["security_id"], "BSE:500325")
        self.assertEqual(event["data"]["last_price"], 2510.0)

    async def test_32_unknown_bse_symbols_never_create_nse_fallback_route(self):
        """5. Unknown BSE symbols never create an NSE fallback route."""
        q1 = await self.broadcaster.register_client("c1")
        await self.broadcaster.subscribe_topics("c1", ["UNKNOWN_CORP.BO"])

        # Dispatch tick for NSE UNKNOWN_CORP
        self.broadcaster.on_broker_tick({
            "data": [{
                "security_id": "99999",
                "symbol": "UNKNOWN_CORP",
                "last_price": 100.0,
            }]
        })
        await asyncio.sleep(0.05)

        self.assertTrue(q1.empty(), "c1 should NOT receive NSE fallback tick")


# ─────────────────────────────────────────────────────────────────────────────
# PART E — ASYNC RESOLUTION
# ─────────────────────────────────────────────────────────────────────────────

class TestStep235AsyncResolution(BaseStep235TestCase):
    """Part E: Verify non-blocking async lookup, lock state, and caching behavior."""

    async def test_33_cold_bo_lookup_executed_off_event_loop_thread(self):
        """1. Cold .BO metadata lookup is executed off the asyncio event-loop thread."""
        main_thread_id = threading.get_ident()
        lookup_thread_id = None

        orig_bse_sync = self.broadcaster._resolve_bse_security_id_sync

        def _capturing_sync(sym: str):
            nonlocal lookup_thread_id
            lookup_thread_id = threading.get_ident()
            return orig_bse_sync(sym)

        with patch.object(self.broadcaster, "_resolve_bse_security_id_sync", side_effect=_capturing_sync):
            res = await self.broadcaster._resolve_security_ids_async(["RELIANCE.BO"])

        self.assertEqual(res["RELIANCE.BO"], "BSE:500325")
        self.assertIsNotNone(lookup_thread_id)
        self.assertNotEqual(
            lookup_thread_id,
            main_thread_id,
            "Cold lookup must execute in a worker thread via asyncio.to_thread",
        )

    async def test_34_bse_only_lookup_does_not_block_other_coroutines(self):
        """2. BSE-only lookup does not block concurrent coroutines on the event loop."""
        orig_bse_sync = self.broadcaster._resolve_bse_security_id_sync

        def _delayed_sync(sym: str):
            time.sleep(0.1)
            return orig_bse_sync(sym)

        ticks = 0

        async def _ticker():
            nonlocal ticks
            for _ in range(8):
                await asyncio.sleep(0.01)
                ticks += 1

        with patch.object(self.broadcaster, "_resolve_bse_security_id_sync", side_effect=_delayed_sync):
            await asyncio.gather(
                self.broadcaster._resolve_security_ids_async(["TCS.BO"]),
                _ticker(),
            )

        self.assertGreater(ticks, 3, "Concurrent coroutine must make progress while lookup sleeps in worker thread")

    async def test_35_bse_resolution_occurs_without_holding_broadcaster_lock(self):
        """3. BSE resolution occurs without holding self._lock across await."""
        lock_held_during_lookup = None
        orig_bse_sync = self.broadcaster._resolve_bse_security_id_sync

        def _inspect_lock(sym: str):
            nonlocal lock_held_during_lookup
            lock_held_during_lookup = self.broadcaster._lock.locked()
            return orig_bse_sync(sym)

        with patch.object(self.broadcaster, "_resolve_bse_security_id_sync", side_effect=_inspect_lock):
            await self.broadcaster._resolve_security_ids_async(["INFY.BO"])

        self.assertFalse(
            lock_held_during_lookup,
            "self._lock must NOT be held during worker-thread symbol resolution",
        )

    async def test_36_missing_metadata_or_exceptions_do_not_leave_partial_subscriptions(self):
        """4. Missing metadata or lookup exceptions do not leave corrupted or partial state."""
        def _exploding_lookup(sym: str):
            raise RuntimeError("Database unavailable")

        with patch.object(DhanProvider, "get_bse_security_id", side_effect=_exploding_lookup):
            # Must handle exception gracefully and return clean symbol
            res = await self.broadcaster._resolve_security_ids_async(["EXPLODE.BO"])
            self.assertEqual(res["EXPLODE.BO"], "EXPLODE.BO")

            # Must also handle subscribe safely without corrupting broadcaster state
            await self.broadcaster.register_client("c1")
            subbed = await self.broadcaster.subscribe_topics("c1", ["EXPLODE.BO"])
            self.assertEqual(subbed, ["EXPLODE.BO"])

        self.assertFalse(self.broadcaster._lock.locked(), "Lock must be released on failure")
        self._assert_invariants()

    async def test_37_cached_bse_identifiers_use_fast_path(self):
        """5. Cached BSE identifiers use the expected fast path without worker-thread dispatch."""
        # Prime cache
        await self.broadcaster._resolve_security_ids_async(["RELIANCE.BO"])

        with patch("asyncio.to_thread") as mock_to_thread:
            res = await self.broadcaster._resolve_security_ids_async(["RELIANCE.BO", "BSE:500325"])
            self.assertEqual(res["RELIANCE.BO"], "BSE:500325")
            self.assertEqual(res["BSE:500325"], "BSE:500325")
            mock_to_thread.assert_not_called()


if __name__ == "__main__":
    unittest.main()

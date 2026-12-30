"""Tests for the dormant typed Paytm identity resolver in MarketDataManager."""

import csv
import io
import unittest
from types import SimpleNamespace

from market.market_data_manager import MarketDataManager
from market.paytm_identity import PaytmSecurityIdentity, PaytmWebSocketPreference
from strategy.uts.paytm_security_master import (
    PAYTM_SECURITY_MASTER_FIELDS,
    PaytmSecurityMasterResolutionError,
    parse_paytm_security_master_csv,
)


def _make_csv(rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output, fieldnames=PAYTM_SECURITY_MASTER_FIELDS, lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(
        {name: row.get(name, "") for name in PAYTM_SECURITY_MASTER_FIELDS}
        for row in rows
    )
    return output.getvalue().encode("utf-8")


def _equity(security_id, symbol, name):
    return {
        "security_id": security_id,
        "symbol": symbol,
        "name": name,
        "series": "EQ",
        "tick_size": "5.0000",
        "lot_size": "1",
        "instrument_type": "ES",
        "segment": "E",
        "exchange": "NSE",
    }


def _index(security_id, name):
    return {
        "security_id": security_id,
        "symbol": "",
        "name": name,
        "series": "",
        "tick_size": "",
        "lot_size": "",
        "instrument_type": "I",
        "segment": "",
        "exchange": "NSE",
    }


class MarketDataManagerTypedPaytmIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows = [
            _equity("13", "ABB", "ABB India"),
            _index("13", "NIFTY"),
            _equity("25", "ADANIENT", "Adani Enterprises"),
            _index("25", "BANKNIFTY"),
        ]
        cls.catalogue = parse_paytm_security_master_csv(_make_csv(rows))

    def resolve(self, **kwargs):
        return MarketDataManager._resolve_paytm_candidate_identity(
            self.catalogue, **kwargs
        )

    def test_same_id_equity_and_index_resolve_to_distinct_typed_identities(self):
        abb = self.resolve(
            exchange="NSE", segment="E", instrument_type="ES", symbol="ABB"
        )
        nifty = self.resolve(
            exchange="NSE", segment="", instrument_type="I", index_name="NIFTY"
        )

        self.assertEqual(abb.identity_key, ("NSE", "E", "ES", "13"))
        self.assertEqual(nifty.identity_key, ("NSE", "", "I", "13"))
        self.assertNotEqual(abb.identity_key, nifty.identity_key)
        self.assertIsInstance(abb, PaytmSecurityIdentity)
        self.assertIsInstance(nifty, PaytmSecurityIdentity)

    def test_second_same_id_pair_remains_distinct(self):
        adanient = self.resolve(
            exchange="NSE", segment="E", instrument_type="ES", symbol="ADANIENT"
        )
        banknifty = self.resolve(
            exchange="NSE", segment="", instrument_type="I", index_name="BANKNIFTY"
        )

        self.assertEqual(adanient.security_id, banknifty.security_id)
        self.assertNotEqual(adanient.identity_key, banknifty.identity_key)

    def test_unresolved_and_ambiguous_results_fail_closed(self):
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            self.resolve(
                exchange="NSE", segment="E", instrument_type="ES", symbol="MISSING"
            )

        duplicate_catalogue = parse_paytm_security_master_csv(
            _make_csv(
                [
                    _equity("100", "DUPLICATE", "Duplicate one"),
                    {
                        **_equity("101", "DUPLICATE", "Duplicate two"),
                        "series": "BE",
                    },
                ]
            )
        )
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            MarketDataManager._resolve_paytm_candidate_identity(
                duplicate_catalogue,
                exchange="NSE",
                segment="E",
                instrument_type="ES",
                symbol="DUPLICATE",
            )

    def test_index_resolution_requires_blank_segment_and_exact_index_name(self):
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            self.resolve(
                exchange="NSE", segment="E", instrument_type="I", index_name="NIFTY"
            )
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            self.resolve(exchange="NSE", segment="", instrument_type="I")

    def test_contract_resolution_requires_symbol_and_segment(self):
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            self.resolve(exchange="NSE", segment="E", instrument_type="ES")
        with self.assertRaises(PaytmSecurityMasterResolutionError):
            self.resolve(exchange="NSE", segment="", instrument_type="ES", symbol="ABB")

    def test_wrong_catalogue_type_is_rejected(self):
        with self.assertRaises(TypeError):
            MarketDataManager._resolve_paytm_candidate_identity(
                [], exchange="NSE", segment="E", instrument_type="ES", symbol="ABB"
            )

    def test_candidate_resolution_does_not_claim_source_approval(self):
        identity = self.resolve(
            exchange="NSE", segment="E", instrument_type="ES", symbol="ABB"
        )
        self.assertEqual(
            self.catalogue.approval_status, "PENDING_INDEPENDENT_REVIEW"
        )
        self.assertEqual(self.catalogue.source_authentication, "SOURCE_NOT_AUTHENTICATED")
        self.assertEqual(identity.security_id, "13")


if __name__ == "__main__":
    unittest.main()

    def _make_manager_with_ws_cache(self, ws_cache, market_provider="paytm"):
        return MarketDataManager(
            yahoo_provider=object(),
            paytm_provider=SimpleNamespace(ws_cache=ws_cache),
            config=SimpleNamespace(market_provider=market_provider),
        )

    def _make_same_id_preferences(self):
        abb = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "E", "ES", "13"),
            "NSE",
            "EQUITY",
        )
        nifty = PaytmWebSocketPreference(
            PaytmSecurityIdentity("NSE", "", "I", "13"),
            "NSE",
            "INDEX",
        )
        return abb, nifty

    def test_manager_passes_same_id_typed_preferences_without_string_conversion(self):
        class RecordingCache:
            def __init__(self):
                self.subscribed = []
                self.unsubscribed = []

            def subscribe_preferences(self, preferences):
                self.subscribed.append(list(preferences))
                return True

            def unsubscribe_preferences(self, preferences):
                self.unsubscribed.append(list(preferences))
                return True

        cache = RecordingCache()
        manager = self._make_manager_with_ws_cache(cache)
        abb, nifty = self._make_same_id_preferences()

        self.assertTrue(manager.subscribe_paytm_preferences([abb, nifty]))
        self.assertEqual(cache.subscribed, [[abb, nifty]])
        self.assertIs(cache.subscribed[0][0], abb)
        self.assertIs(cache.subscribed[0][1], nifty)
        self.assertNotEqual(abb.identity.identity_key, nifty.identity.identity_key)

        self.assertTrue(manager.unsubscribe_paytm_preferences([abb]))
        self.assertEqual(cache.unsubscribed, [[abb]])

    def test_manager_typed_cache_reads_use_exact_preference_and_no_bare_id(self):
        class RecordingCache:
            def __init__(self):
                self.calls = []

            def get_cached_ltp_for_preference(self, preference):
                self.calls.append(("ltp", preference))
                return 101.25

            def get_cached_vol_for_preference(self, preference):
                self.calls.append(("volume", preference))
                return 987

            def get_cached_tick_metadata_for_preference(self, preference):
                self.calls.append(("metadata", preference))
                return {"identity_key": preference.identity.identity_key}

        cache = RecordingCache()
        manager = self._make_manager_with_ws_cache(cache)
        abb, _ = self._make_same_id_preferences()

        self.assertEqual(manager.get_paytm_ltp_for_preference(abb), 101.25)
        self.assertEqual(manager.get_paytm_volume_for_preference(abb), 987)
        self.assertEqual(
            manager.get_paytm_tick_metadata_for_preference(abb),
            {"identity_key": abb.identity.identity_key},
        )
        self.assertEqual([kind for kind, _ in cache.calls], ["ltp", "volume", "metadata"])
        self.assertTrue(all(pref is abb for _, pref in cache.calls))

    def test_manager_does_not_fallback_to_legacy_id_only_websocket_api(self):
        class LegacyOnlyCache:
            def __init__(self):
                self.legacy_calls = []

            def subscribe(self, security_ids):
                self.legacy_calls.append(("subscribe", list(security_ids)))

            def unsubscribe(self, security_ids):
                self.legacy_calls.append(("unsubscribe", list(security_ids)))

            def get_cached_ltp(self, security_id):
                self.legacy_calls.append(("ltp", security_id))
                return 999.0

        cache = LegacyOnlyCache()
        manager = self._make_manager_with_ws_cache(cache)
        abb, _ = self._make_same_id_preferences()

        self.assertFalse(manager.subscribe_paytm_preferences([abb]))
        self.assertFalse(manager.unsubscribe_paytm_preferences([abb]))
        self.assertEqual(manager.get_paytm_ltp_for_preference(abb), 0.0)
        self.assertEqual(manager.get_paytm_volume_for_preference(abb), 0)
        self.assertIsNone(manager.get_paytm_tick_metadata_for_preference(abb))
        self.assertEqual(cache.legacy_calls, [])

    def test_manager_typed_paytm_boundary_stays_disabled_in_angel_provider_mode(self):
        class RecordingCache:
            def __init__(self):
                self.calls = 0

            def subscribe_preferences(self, preferences):
                self.calls += 1
                return True

        cache = RecordingCache()
        manager = self._make_manager_with_ws_cache(cache, market_provider="angel")
        abb, _ = self._make_same_id_preferences()

        self.assertFalse(manager.subscribe_paytm_preferences([abb]))
        self.assertEqual(cache.calls, 0)

    def test_manager_typed_boundary_rejects_non_preference_values(self):
        manager = self._make_manager_with_ws_cache(SimpleNamespace())
        with self.assertRaises(TypeError):
            manager.subscribe_paytm_preferences(["13"])
        with self.assertRaises(TypeError):
            manager.get_paytm_ltp_for_preference("13")

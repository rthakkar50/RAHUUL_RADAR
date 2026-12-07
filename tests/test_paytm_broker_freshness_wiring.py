"""
Permanent automated regression test suite for Paytm market data freshness policy
broker wiring, injection pathways, kill-switch enforcement, collision safety,
canonical schema validation, observation timestamp provenance, WebSocket identity,
and fail-closed order execution side-effect gating.

Step: PH4C-T2B2E4-P3-R4
Implementation Under Test: broker/paytm/paytm_broker.py
Related Components: config/config.py, market/paytm_provider.py,
                    market/paytm_websocket.py, core/paytm_order_engine.py
"""

import copy
import math
import os
import sys
import tempfile
import unittest
import datetime as std_datetime
from datetime import timezone, timedelta
from typing import Any, Dict, Optional
from unittest.mock import MagicMock, patch

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# Set mock credentials to satisfy BaseBroker init guards during testing
os.environ["PAYTM_API_KEY"] = "mock_api_key_test_wiring"
os.environ["PAYTM_API_SECRET"] = "mock_api_secret_test_wiring"

from config.config import AppConfig
from broker.paytm.paytm_broker import PaytmBroker, BrokerQuote
from market.paytm_provider import PaytmMoneyProvider
from market.paytm_websocket import PaytmLiveBroadcast
from core.paytm_order_engine import PaytmOrderEngine
from broker.utils.exceptions import (
    BrokerException,
    OrderPlacementError,
)


# =============================================================================
# DETERMINISTIC FROZEN CLOCK INFRASTRUCTURE
# =============================================================================
class MetaDateTime(type):
    """Metaclass ensuring isinstance(obj, FrozenDateTime) matches std_datetime.datetime."""
    def __instancecheck__(cls, instance):
        return isinstance(instance, std_datetime.datetime)

    def __getattr__(cls, name):
        return getattr(std_datetime.datetime, name)


class FrozenDateTime(metaclass=MetaDateTime):
    """
    Deterministic frozen datetime replacement for broker.paytm.paytm_broker.datetime.
    Freezes now() to a deterministic UTC anchor point (2026-11-24 12:00:00 UTC).
    """
    _frozen_utc = std_datetime.datetime(2026, 11, 24, 12, 0, 0, tzinfo=timezone.utc)

    def __new__(cls, *args, **kwargs):
        return std_datetime.datetime(*args, **kwargs)

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return cls._frozen_utc.replace(tzinfo=None)
        return cls._frozen_utc.astimezone(tz)

    @classmethod
    def fromtimestamp(cls, ts, tz=None):
        return std_datetime.datetime.fromtimestamp(ts, tz=tz)

    @classmethod
    def fromisoformat(cls, s):
        return std_datetime.datetime.fromisoformat(s)


VALID_V1_POLICY: Dict[str, Any] = {
    "version": "1.0",
    "enabled": True,
    "default_deny": True,
    "allowed_sources": ["PAYTM_WEBSOCKET"],
    "websocket": {
        "max_observation_age_seconds": 5.0,
        "max_exchange_age_seconds": 3.0,
        "require_active_socket": True,
    },
    "rest": {
        "enabled": False,
        "allow_cache": False,
    },
    "audit": {
        "log_evaluations": True,
    },
}


class BaseFreshnessWiringTestCase(unittest.TestCase):
    """Base fixture providing clean environment isolation and mock broker creation."""

    def setUp(self):
        self.original_env = dict(os.environ)
        os.environ["PAYTM_API_KEY"] = "mock_api_key_test_wiring"
        os.environ["PAYTM_API_SECRET"] = "mock_api_secret_test_wiring"
        if "PAYTM_FRESHNESS_ENABLED" in os.environ:
            del os.environ["PAYTM_FRESHNESS_ENABLED"]

        self.tmp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.original_env)
        try:
            self.tmp_dir.cleanup()
        except Exception:
            pass

    def create_mock_broker(self, policy: Optional[Dict[str, Any]] = None) -> PaytmBroker:
        """Creates a test-isolated PaytmBroker instance without external network access."""
        broker = PaytmBroker.__new__(PaytmBroker)
        broker.logger = MagicMock()
        broker._data_provider = MagicMock(spec=PaytmMoneyProvider)
        broker._ws_broadcast = MagicMock(spec=PaytmLiveBroadcast)
        broker._data_provider.ws_cache = broker._ws_broadcast
        broker._freshness_policy = copy.deepcopy(policy) if policy is not None else None
        broker.expected_client_id = "TEST_CLIENT_ID"
        return broker


# =============================================================================
# PHASE 2: POLICY RESOLUTION TESTS
# =============================================================================
class TestPolicyResolutionWiring(BaseFreshnessWiringTestCase):
    """Tests all 5 supported configuration injection paths and kill-switch enforcement."""

    class CustomGetterConfig:
        def __init__(self, pol):
            self._pol = pol

        def get_paytm_freshness_policy(self):
            return self._pol

    class CustomAttrConfig:
        def __init__(self, pol):
            self.paytm_freshness_policy = pol

    def test_kill_switch_disables_all_five_injection_paths(self):
        """PAYTM_FRESHNESS_ENABLED=false forces None across all 5 injection pathways."""
        os.environ["PAYTM_FRESHNESS_ENABLED"] = "false"
        broker = self.create_mock_broker()

        # Path A: AppConfig instance
        app_cfg = AppConfig()
        app_cfg._raw_paytm_freshness_policy = copy.deepcopy(VALID_V1_POLICY)
        self.assertIsNone(broker._resolve_freshness_policy(app_cfg))

        # Path B: Custom getter
        getter_cfg = self.CustomGetterConfig(copy.deepcopy(VALID_V1_POLICY))
        self.assertIsNone(broker._resolve_freshness_policy(getter_cfg))

        # Path C: Attribute-based object
        attr_cfg = self.CustomAttrConfig(copy.deepcopy(VALID_V1_POLICY))
        self.assertIsNone(broker._resolve_freshness_policy(attr_cfg))

        # Path D1: Direct dict (top-level)
        self.assertIsNone(broker._resolve_freshness_policy({"freshness_policy": copy.deepcopy(VALID_V1_POLICY)}))

        # Path D2: Direct dict (nested)
        self.assertIsNone(broker._resolve_freshness_policy({"paytm": {"freshness_policy": copy.deepcopy(VALID_V1_POLICY)}}))

        # Path E: Default load path
        self.assertIsNone(broker._resolve_freshness_policy(None))

    def test_kill_switch_falsy_values_parameterized(self):
        """All supported false-like values strictly disable policy resolution."""
        broker = self.create_mock_broker()
        falsy_values = ["false", "False", "0", "off", "no", "disabled"]

        for val in falsy_values:
            os.environ["PAYTM_FRESHNESS_ENABLED"] = val

            # Custom getter
            getter_cfg = self.CustomGetterConfig(copy.deepcopy(VALID_V1_POLICY))
            self.assertIsNone(broker._resolve_freshness_policy(getter_cfg), f"Failed for {val}")

            # Attribute object
            attr_cfg = self.CustomAttrConfig(copy.deepcopy(VALID_V1_POLICY))
            self.assertIsNone(broker._resolve_freshness_policy(attr_cfg), f"Failed for {val}")

            # Direct dict
            dict_cfg = {"freshness_policy": copy.deepcopy(VALID_V1_POLICY)}
            self.assertIsNone(broker._resolve_freshness_policy(dict_cfg), f"Failed for {val}")

    def test_unset_environment_preserves_intended_behavior(self):
        """When PAYTM_FRESHNESS_ENABLED is unset, valid policies resolve normally."""
        if "PAYTM_FRESHNESS_ENABLED" in os.environ:
            del os.environ["PAYTM_FRESHNESS_ENABLED"]

        broker = self.create_mock_broker()
        getter_cfg = self.CustomGetterConfig(copy.deepcopy(VALID_V1_POLICY))
        resolved = broker._resolve_freshness_policy(getter_cfg)

        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["version"], "1.0")
        self.assertTrue(resolved["enabled"])

    def test_explicit_true_does_not_activate_disabled_or_invalid_policy(self):
        """Explicit PAYTM_FRESHNESS_ENABLED=true never overrides enabled=False or invalid schema."""
        os.environ["PAYTM_FRESHNESS_ENABLED"] = "true"
        broker = self.create_mock_broker()

        # Policy with enabled=False
        disabled_pol = copy.deepcopy(VALID_V1_POLICY)
        disabled_pol["enabled"] = False
        self.assertIsNone(broker._resolve_freshness_policy({"freshness_policy": disabled_pol}))

        # Policy with invalid schema
        invalid_pol = copy.deepcopy(VALID_V1_POLICY)
        invalid_pol["version"] = "99.9"
        self.assertIsNone(broker._resolve_freshness_policy({"freshness_policy": invalid_pol}))

    def test_exceptions_and_malformed_config_fail_closed(self):
        """Exceptions in getter or malformed attribute types fail closed returning None."""
        broker = self.create_mock_broker()

        class ExplodingGetter:
            def get_paytm_freshness_policy(self):
                raise RuntimeError("Exploding getter")

        self.assertIsNone(broker._resolve_freshness_policy(ExplodingGetter()))

        # Attribute is non-dict
        non_dict_attr = self.CustomAttrConfig("not a dict")
        self.assertIsNone(broker._resolve_freshness_policy(non_dict_attr))

        # None returning getter
        none_getter = self.CustomGetterConfig(None)
        self.assertIsNone(broker._resolve_freshness_policy(none_getter))

    def test_all_injected_policies_pass_canonical_validation(self):
        """Policies from custom getters, attrs, and dicts are strictly validated via canonical rules."""
        broker = self.create_mock_broker()
        bad_pol = copy.deepcopy(VALID_V1_POLICY)
        bad_pol["websocket"]["max_observation_age_seconds"] = -1.0  # Invalid negative threshold

        # Getter returning bad policy fails closed
        self.assertIsNone(broker._resolve_freshness_policy(self.CustomGetterConfig(bad_pol)))
        # Attr returning bad policy fails closed
        self.assertIsNone(broker._resolve_freshness_policy(self.CustomAttrConfig(bad_pol)))
        # Dict returning bad policy fails closed
        self.assertIsNone(broker._resolve_freshness_policy({"freshness_policy": bad_pol}))


# =============================================================================
# PHASE 3: DICTIONARY COLLISION TESTS
# =============================================================================
class TestDictionaryCollisionWiring(BaseFreshnessWiringTestCase):
    """Verifies fail-closed collision semantics on direct dictionary injection."""

    def test_both_top_and_nested_valid_fails_closed(self):
        """Both top-level and nested valid policies defined -> collision -> fail-closed."""
        broker = self.create_mock_broker()
        data = {
            "freshness_policy": copy.deepcopy(VALID_V1_POLICY),
            "paytm": {"freshness_policy": copy.deepcopy(VALID_V1_POLICY)},
        }
        self.assertIsNone(broker._resolve_freshness_policy(data))

    def test_both_present_top_valid_nested_invalid_fails_closed(self):
        """Both defined with top valid and nested invalid -> collision -> fail-closed."""
        broker = self.create_mock_broker()
        data = {
            "freshness_policy": copy.deepcopy(VALID_V1_POLICY),
            "paytm": {"freshness_policy": {"version": "99.0", "enabled": True}},
        }
        self.assertIsNone(broker._resolve_freshness_policy(data))

    def test_both_present_top_invalid_nested_valid_fails_closed(self):
        """Both defined with top invalid and nested valid -> collision -> fail-closed."""
        broker = self.create_mock_broker()
        data = {
            "freshness_policy": {"version": "99.0", "enabled": True},
            "paytm": {"freshness_policy": copy.deepcopy(VALID_V1_POLICY)},
        }
        self.assertIsNone(broker._resolve_freshness_policy(data))

    def test_both_present_both_invalid_fails_closed(self):
        """Both defined and both invalid -> collision -> fail-closed."""
        broker = self.create_mock_broker()
        data = {
            "freshness_policy": {"invalid_top": True},
            "paytm": {"freshness_policy": {"invalid_nested": True}},
        }
        self.assertIsNone(broker._resolve_freshness_policy(data))

    def test_top_valid_nested_explicitly_null_accepts_top(self):
        """Top valid and nested explicitly None -> resolves top policy."""
        broker = self.create_mock_broker()
        data = {
            "freshness_policy": copy.deepcopy(VALID_V1_POLICY),
            "paytm": {"freshness_policy": None},
        }
        resolved = broker._resolve_freshness_policy(data)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["version"], "1.0")

    def test_nested_valid_top_explicitly_null_accepts_nested(self):
        """Nested valid and top explicitly None -> resolves nested policy."""
        broker = self.create_mock_broker()
        data = {
            "freshness_policy": None,
            "paytm": {"freshness_policy": copy.deepcopy(VALID_V1_POLICY)},
        }
        resolved = broker._resolve_freshness_policy(data)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["version"], "1.0")

    def test_only_top_level_supplied_resolves_valid(self):
        """Only top-level policy supplied -> resolves top policy."""
        broker = self.create_mock_broker()
        data = {"freshness_policy": copy.deepcopy(VALID_V1_POLICY)}
        resolved = broker._resolve_freshness_policy(data)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["version"], "1.0")

    def test_only_nested_supplied_resolves_valid(self):
        """Only nested policy supplied -> resolves nested policy."""
        broker = self.create_mock_broker()
        data = {"paytm": {"freshness_policy": copy.deepcopy(VALID_V1_POLICY)}}
        resolved = broker._resolve_freshness_policy(data)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["version"], "1.0")

    def test_malformed_paytm_container_string_with_top_valid_resolves_top(self):
        """paytm key is a string instead of dict -> does not crash, resolves valid top policy."""
        broker = self.create_mock_broker()
        data = {
            "freshness_policy": copy.deepcopy(VALID_V1_POLICY),
            "paytm": "string_instead_of_dict",
        }
        resolved = broker._resolve_freshness_policy(data)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["version"], "1.0")

    def test_malformed_paytm_container_without_top_fails_closed(self):
        """paytm key is non-dict (list/int) without top policy -> returns None."""
        broker = self.create_mock_broker()
        self.assertIsNone(broker._resolve_freshness_policy({"paytm": ["list", "val"]}))
        self.assertIsNone(broker._resolve_freshness_policy({"paytm": 12345}))


# =============================================================================
# PHASE 4: CANONICAL SCHEMA VALIDATION TESTS
# =============================================================================
class TestCanonicalSchemaValidationWiring(BaseFreshnessWiringTestCase):
    """Independently verifies rejection of malformed schemas across resolution routes."""

    def _assert_rejected_across_all_routes(self, patch_dict: Dict[str, Any]):
        """Helper asserting that a mutated policy is rejected across all resolver entry points."""
        broker = self.create_mock_broker()
        mutated = copy.deepcopy(VALID_V1_POLICY)
        for k, v in patch_dict.items():
            if isinstance(v, dict) and k in mutated and isinstance(mutated[k], dict):
                mutated[k].update(v)
            else:
                mutated[k] = v

        # 1. Direct AppConfig validator
        self.assertIsNone(AppConfig._validate_paytm_freshness_policy(mutated))
        # 2. Injected via top-level dictionary
        self.assertIsNone(broker._resolve_freshness_policy({"freshness_policy": mutated}))
        # 3. Injected via nested dictionary
        self.assertIsNone(broker._resolve_freshness_policy({"paytm": {"freshness_policy": mutated}}))

    def test_unsupported_version_rejected(self):
        self._assert_rejected_across_all_routes({"version": "2.0"})

    def test_enabled_as_string_rejected(self):
        self._assert_rejected_across_all_routes({"enabled": "true"})

    def test_default_deny_false_rejected(self):
        self._assert_rejected_across_all_routes({"default_deny": False})

    def test_unsupported_source_rejected(self):
        self._assert_rejected_across_all_routes({"allowed_sources": ["YAHOO_SECONDARY"]})

    def test_unknown_root_key_rejected(self):
        self._assert_rejected_across_all_routes({"unknown_root_key": "bad"})

    def test_unknown_websocket_key_rejected(self):
        self._assert_rejected_across_all_routes({"websocket": {"unknown_ws_key": "bad"}})

    def test_unknown_rest_key_rejected(self):
        self._assert_rejected_across_all_routes({"rest": {"unknown_rest_key": "bad"}})

    def test_unknown_audit_key_rejected(self):
        self._assert_rejected_across_all_routes({"audit": {"unknown_audit_key": "bad"}})

    def test_boolean_numeric_threshold_rejected(self):
        self._assert_rejected_across_all_routes({"websocket": {"max_observation_age_seconds": True}})

    def test_string_numeric_threshold_rejected(self):
        self._assert_rejected_across_all_routes({"websocket": {"max_observation_age_seconds": "5.0"}})

    def test_negative_threshold_rejected(self):
        self._assert_rejected_across_all_routes({"websocket": {"max_observation_age_seconds": -1.0}})

    def test_too_small_threshold_rejected(self):
        # provisional minimum is 0.5s
        self._assert_rejected_across_all_routes({"websocket": {"max_observation_age_seconds": 0.1}})

    def test_too_large_threshold_rejected(self):
        # provisional maximum is 15.0s
        self._assert_rejected_across_all_routes({"websocket": {"max_observation_age_seconds": 25.0}})

    def test_nan_threshold_rejected(self):
        self._assert_rejected_across_all_routes({"websocket": {"max_observation_age_seconds": float("nan")}})

    def test_positive_infinity_threshold_rejected(self):
        self._assert_rejected_across_all_routes({"websocket": {"max_observation_age_seconds": float("inf")}})

    def test_negative_infinity_threshold_rejected(self):
        self._assert_rejected_across_all_routes({"websocket": {"max_observation_age_seconds": float("-inf")}})

    def test_invalid_audit_boolean_rejected(self):
        self._assert_rejected_across_all_routes({"audit": {"log_evaluations": "yes"}})

    def test_rest_enabled_true_rejected(self):
        self._assert_rejected_across_all_routes({"rest": {"enabled": True, "allow_cache": False}})

    def test_rest_cache_allowed_rejected(self):
        self._assert_rejected_across_all_routes({"rest": {"enabled": False, "allow_cache": True}})

    def test_malformed_websocket_block_rejected(self):
        self._assert_rejected_across_all_routes({"websocket": "invalid_string"})

    def test_malformed_rest_block_rejected(self):
        self._assert_rejected_across_all_routes({"rest": 12345})


# =============================================================================
# PHASE 5: OBSERVATION PROVENANCE TESTS
# =============================================================================
class TestObservationProvenanceWiring(BaseFreshnessWiringTestCase):
    """Tests PaytmBroker.get_verified_quote() observation timestamp provenance and reason codes."""

    def setUp(self):
        super().setUp()
        self.broker = self.create_mock_broker(policy=VALID_V1_POLICY)
        self.mock_ws = self.broker._ws_broadcast
        self.mock_ws.is_connected.return_value = True

    def _build_quote(
        self,
        price: float = 1000.0,
        source: str = "PAYTM_WEBSOCKET",
        timestamp: Optional[str] = None,
        received_monotonic: Any = None,
        fetched_monotonic: Any = None,
    ) -> Dict[str, Any]:
        """Builds a deterministic raw quote dictionary."""
        if timestamp is None:
            timestamp = FrozenDateTime.now(timezone.utc).isoformat()
        q = {
            "price": price,
            "last_price": price,
            "source": source,
            "timestamp": timestamp,
        }
        if received_monotonic is not None:
            q["received_monotonic"] = received_monotonic
        if fetched_monotonic is not None:
            q["fetched_monotonic"] = fetched_monotonic
        return q

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_1_missing_received_monotonic(self, _mono):
        """Missing received_monotonic yields MISSING_OBSERVATION_TIMESTAMP."""
        quote_data = self._build_quote()
        self.broker._data_provider.get_quote.return_value = quote_data

        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertFalse(quote.is_live_verified)
        self.assertTrue(quote.is_stale)
        self.assertEqual(quote.reason, "MISSING_OBSERVATION_TIMESTAMP")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_2_fetched_monotonic_present_but_received_missing(self, _mono):
        """fetched_monotonic CANNOT replace missing received_monotonic (zero fallback)."""
        quote_data = self._build_quote(
            received_monotonic=None,
            fetched_monotonic=999.8,  # Fresh 0.2s fetch time
        )
        self.broker._data_provider.get_quote.return_value = quote_data

        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertFalse(quote.is_live_verified)
        self.assertTrue(quote.is_stale)
        self.assertEqual(quote.reason, "MISSING_OBSERVATION_TIMESTAMP")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_3_boolean_observation_timestamp(self, _mono):
        """Boolean observation timestamps (True/False) yield INVALID_OBSERVATION_TIMESTAMP."""
        for b_val in (True, False):
            quote_data = self._build_quote(received_monotonic=b_val)
            self.broker._data_provider.get_quote.return_value = quote_data

            quote = self.broker.get_verified_quote("RELIANCE")
            self.assertFalse(quote.is_live_verified)
            self.assertTrue(quote.is_stale)
            self.assertEqual(quote.reason, "INVALID_OBSERVATION_TIMESTAMP")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_4_string_observation_timestamp(self, _mono):
        """String observation timestamp yields INVALID_OBSERVATION_TIMESTAMP."""
        quote_data = self._build_quote(received_monotonic="999.8")
        self.broker._data_provider.get_quote.return_value = quote_data

        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "INVALID_OBSERVATION_TIMESTAMP")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_5_nan_observation_timestamp(self, _mono):
        """NaN observation timestamp yields INVALID_OBSERVATION_TIMESTAMP."""
        quote_data = self._build_quote(received_monotonic=float("nan"))
        self.broker._data_provider.get_quote.return_value = quote_data

        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "INVALID_OBSERVATION_TIMESTAMP")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_6_positive_infinity_observation_timestamp(self, _mono):
        """Positive infinity observation timestamp yields INVALID_OBSERVATION_TIMESTAMP."""
        quote_data = self._build_quote(received_monotonic=float("inf"))
        self.broker._data_provider.get_quote.return_value = quote_data

        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "INVALID_OBSERVATION_TIMESTAMP")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_7_negative_infinity_observation_timestamp(self, _mono):
        """Negative infinity observation timestamp yields INVALID_OBSERVATION_TIMESTAMP."""
        quote_data = self._build_quote(received_monotonic=float("-inf"))
        self.broker._data_provider.get_quote.return_value = quote_data

        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "INVALID_OBSERVATION_TIMESTAMP")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_8_negative_observation_timestamp(self, _mono):
        """Negative observation timestamp yields INVALID_OBSERVATION_TIMESTAMP."""
        quote_data = self._build_quote(received_monotonic=-10.0)
        self.broker._data_provider.get_quote.return_value = quote_data

        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "INVALID_OBSERVATION_TIMESTAMP")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_9_future_monotonic_timestamp(self, _mono):
        """Future monotonic timestamp (monotonic in future) yields INVALID_OBSERVATION_TIMESTAMP."""
        quote_data = self._build_quote(received_monotonic=1005.0)  # +5.0s in future
        self.broker._data_provider.get_quote.return_value = quote_data

        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "INVALID_OBSERVATION_TIMESTAMP")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_10_observation_age_above_configured_maximum(self, _mono):
        """Observation age above policy max (5.0s) yields EXCEEDS_POLICY_MAX_OBSERVATION_AGE."""
        quote_data = self._build_quote(received_monotonic=994.0)  # age = 6.0s > 5.0s
        self.broker._data_provider.get_quote.return_value = quote_data

        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertFalse(quote.is_live_verified)
        self.assertTrue(quote.is_stale)
        self.assertEqual(quote.reason, "EXCEEDS_POLICY_MAX_OBSERVATION_AGE")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_11_exchange_timestamp_above_configured_maximum(self, _mono):
        """Exchange age above policy max (3.0s) yields EXCEEDS_POLICY_MAX_EXCHANGE_AGE."""
        # Exchange timestamp is 4.0s in past
        stale_exchange_ts = (FrozenDateTime.now(timezone.utc) - timedelta(seconds=4.0)).isoformat()
        quote_data = self._build_quote(
            timestamp=stale_exchange_ts,
            received_monotonic=999.8,  # Fresh 0.2s observation age
        )
        self.broker._data_provider.get_quote.return_value = quote_data

        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertFalse(quote.is_live_verified)
        self.assertTrue(quote.is_stale)
        self.assertEqual(quote.reason, "EXCEEDS_POLICY_MAX_EXCHANGE_AGE")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_12_valid_recent_observation_timestamp(self, _mono):
        """Valid recent observation timestamp (< 5.0s) with fresh exchange ts passes verification."""
        quote_data = self._build_quote(
            price=1500.0,
            received_monotonic=999.5,  # 0.5s observation age
        )
        self.broker._data_provider.get_quote.return_value = quote_data

        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertTrue(quote.is_live_verified)
        self.assertFalse(quote.is_stale)
        self.assertIsNone(quote.reason)
        self.assertEqual(quote.price, 1500.0)

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_13_invalid_price_with_valid_timestamps(self, _mono):
        """Non-positive price precedes observation timestamp check, returning INVALID_PRICE."""
        quote_data = self._build_quote(
            price=-50.0,
            received_monotonic=999.5,
        )
        self.broker._data_provider.get_quote.return_value = quote_data

        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "INVALID_PRICE")


# =============================================================================
# PHASE 6: WEBSOCKET IDENTITY TESTS
# =============================================================================
class TestWebSocketIdentityWiring(BaseFreshnessWiringTestCase):
    """Tests WebSocket broadcaster instance identity and literal boolean connection state."""

    def setUp(self):
        super().setUp()
        self.broker = self.create_mock_broker(policy=VALID_V1_POLICY)
        self.mock_ws = self.broker._ws_broadcast
        self.valid_quote = {
            "price": 500.0,
            "last_price": 500.0,
            "source": "PAYTM_WEBSOCKET",
            "timestamp": FrozenDateTime.now(timezone.utc).isoformat(),
            "received_monotonic": 999.8,
        }
        self.broker._data_provider.get_quote.return_value = self.valid_quote

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_identical_broadcaster_instance_passes(self, _mono):
        """When broker._ws_broadcast is data_provider.ws_cache and connected=True, quote is verified."""
        self.mock_ws.is_connected.return_value = True
        quote = self.broker.get_verified_quote("INFY")
        self.assertTrue(quote.is_live_verified)
        self.assertIsNone(quote.reason)

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_different_broadcaster_instances_fail_closed(self, _mono):
        """Different broadcaster instances fail closed with WEBSOCKET_STATE_UNAVAILABLE."""
        different_ws = MagicMock(spec=PaytmLiveBroadcast)
        different_ws.is_connected.return_value = True
        self.broker._data_provider.ws_cache = different_ws

        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_live_verified)
        self.assertTrue(quote.is_stale)
        self.assertEqual(quote.reason, "WEBSOCKET_STATE_UNAVAILABLE")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_missing_broker_broadcaster_fails_closed(self, _mono):
        """Missing broker._ws_broadcast fails closed with WEBSOCKET_STATE_UNAVAILABLE."""
        self.broker._ws_broadcast = None
        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "WEBSOCKET_STATE_UNAVAILABLE")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_missing_provider_cache_reference_fails_closed(self, _mono):
        """Missing data_provider.ws_cache fails closed with WEBSOCKET_STATE_UNAVAILABLE."""
        self.broker._data_provider.ws_cache = None
        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "WEBSOCKET_STATE_UNAVAILABLE")

    def test_missing_data_provider_raises_broker_exception(self):
        """Missing data_provider raises BrokerException (cannot produce quotes)."""
        self.broker._data_provider = None
        with self.assertRaises(BrokerException):
            self.broker.get_verified_quote("INFY")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_literal_true_connection_state_passes(self, _mono):
        """Literal True is accepted as valid connection state."""
        self.mock_ws.is_connected.return_value = True
        quote = self.broker.get_verified_quote("INFY")
        self.assertTrue(quote.is_live_verified)

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_false_connection_state_returns_websocket_not_connected(self, _mono):
        """False connection state returns WEBSOCKET_NOT_CONNECTED."""
        self.mock_ws.is_connected.return_value = False
        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "WEBSOCKET_NOT_CONNECTED")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_integer_one_connection_state_returns_websocket_state_unavailable(self, _mono):
        """Integer 1 is non-boolean and returns WEBSOCKET_STATE_UNAVAILABLE."""
        self.mock_ws.is_connected.return_value = 1
        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "WEBSOCKET_STATE_UNAVAILABLE")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_string_true_connection_state_returns_websocket_state_unavailable(self, _mono):
        """String 'True' is non-boolean and returns WEBSOCKET_STATE_UNAVAILABLE."""
        self.mock_ws.is_connected.return_value = "True"
        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "WEBSOCKET_STATE_UNAVAILABLE")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_truthy_non_boolean_connection_states(self, _mono):
        """Other truthy non-boolean connection values return WEBSOCKET_STATE_UNAVAILABLE."""
        for nb in (2.0, [True], {"connected": True}):
            self.mock_ws.is_connected.return_value = nb
            quote = self.broker.get_verified_quote("INFY")
            self.assertFalse(quote.is_live_verified)
            self.assertEqual(quote.reason, "WEBSOCKET_STATE_UNAVAILABLE")

    @patch("broker.paytm.paytm_broker.time.monotonic", return_value=1000.0)
    @patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
    def test_connection_state_exception_returns_websocket_state_unavailable(self, _mono):
        """Connection state retrieval exception fails closed with WEBSOCKET_STATE_UNAVAILABLE."""
        self.mock_ws.is_connected.side_effect = ConnectionResetError("Socket error")
        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "WEBSOCKET_STATE_UNAVAILABLE")


# =============================================================================
# PHASE 7: ORDER SIDE-EFFECT REGRESSION
# =============================================================================
class TestOrderSideEffectWiring(BaseFreshnessWiringTestCase):
    """Ensures unverified quotes block every order side effect before risk or broker dispatch."""

    def setUp(self):
        super().setUp()
        self.now_utc = FrozenDateTime.now(timezone.utc)
        self.now_mono = 1000.0

    def _execute_order_and_assert_zero_side_effects(
        self,
        raw_quote: Dict[str, Any],
        match_identity: bool = True,
        ws_connected: bool = True,
        policy: Optional[Dict[str, Any]] = None,
        order_type_str: str = "MARKET",
        trigger_price: float = 0.0,
        expected_reason: Optional[str] = None,
    ):
        """Helper executing a live order (MARKET or SL-M) and asserting all 4 protected side effects are 0."""
        mock_ws = MagicMock(spec=PaytmLiveBroadcast)
        mock_ws.is_connected.return_value = ws_connected

        mock_provider = MagicMock(spec=PaytmMoneyProvider)
        mock_provider.ws_cache = mock_ws if match_identity else MagicMock(spec=PaytmLiveBroadcast)
        mock_provider.get_quote.return_value = raw_quote

        broker = self.create_mock_broker(policy=policy)
        broker._ws_broadcast = mock_ws
        broker._data_provider = mock_provider
        broker.place_order = MagicMock()

        order_engine = PaytmOrderEngine.__new__(PaytmOrderEngine)
        order_engine.logger = MagicMock()
        order_engine.broker = broker
        order_engine._safe_log_audit = MagicMock()
        order_engine._reserve_order_intent = MagicMock()
        order_engine.record_fill = MagicMock()

        mock_risk_engine = MagicMock()

        with patch("broker.paytm.paytm_broker.time.monotonic", return_value=self.now_mono):
            with patch("broker.paytm.paytm_broker.datetime", FrozenDateTime):
                with patch("core.live_risk_engine.LiveRiskEngine.get_instance", return_value=mock_risk_engine):
                    with self.assertRaises(OrderPlacementError) as cm:
                        order_engine.execute_live_order(
                            symbol="RELIANCE",
                            action="BUY",
                            quantity=10,
                            order_type_str=order_type_str,
                            price=0.0,
                            trigger_price=trigger_price,
                        )

        if expected_reason is not None:
            self.assertIn(
                f"reason={expected_reason}",
                str(cm.exception),
            )

        # Assert all 4 protected call counts are strictly zero
        self.assertEqual(mock_risk_engine.validate_order.call_count, 0, "validate_order was called!")
        self.assertEqual(order_engine._reserve_order_intent.call_count, 0, "_reserve_order_intent was called!")
        self.assertEqual(order_engine.record_fill.call_count, 0, "record_fill was called!")
        self.assertEqual(broker.place_order.call_count, 0, "broker.place_order was called!")
        return cm.exception

    # ── MARKET ORDER TESTS (EXISTING 7) ──────────────────────────────────────

    def test_unverified_missing_obs_timestamp_blocks_all_side_effects(self):
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": None, "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, policy=VALID_V1_POLICY, expected_reason="MISSING_OBSERVATION_TIMESTAMP"
        )

    def test_unverified_invalid_obs_timestamp_blocks_all_side_effects(self):
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": "invalid_ts", "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, policy=VALID_V1_POLICY, expected_reason="INVALID_OBSERVATION_TIMESTAMP"
        )

    def test_unverified_stale_obs_timestamp_blocks_all_side_effects(self):
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": self.now_mono - 10.0, "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, policy=VALID_V1_POLICY, expected_reason="EXCEEDS_POLICY_MAX_OBSERVATION_AGE"
        )

    def test_unverified_websocket_identity_mismatch_blocks_all_side_effects(self):
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": self.now_mono - 0.1, "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, match_identity=False, policy=VALID_V1_POLICY, expected_reason="WEBSOCKET_STATE_UNAVAILABLE"
        )

    def test_unverified_disconnected_websocket_blocks_all_side_effects(self):
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": self.now_mono - 0.1, "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, ws_connected=False, policy=VALID_V1_POLICY, expected_reason="WEBSOCKET_NOT_CONNECTED"
        )

    def test_unverified_missing_freshness_policy_blocks_all_side_effects(self):
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": self.now_mono - 0.1, "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, policy=None, expected_reason="FRESHNESS_POLICY_UNCONFIGURED"
        )

    def test_unverified_disabled_freshness_policy_blocks_all_side_effects(self):
        disabled_pol = copy.deepcopy(VALID_V1_POLICY)
        disabled_pol["enabled"] = False
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": self.now_mono - 0.1, "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, policy=disabled_pol, expected_reason="FRESHNESS_POLICY_DISABLED"
        )

    # ── SL-M ORDER TESTS (PH4C-T2B2E4-P3-R6: 7 PERMANENT REGRESSION TESTS) ──

    def test_sl_m_unverified_missing_obs_timestamp_blocks_all_side_effects(self):
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": None, "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, policy=VALID_V1_POLICY, order_type_str="SL-M", trigger_price=105.0,
            expected_reason="MISSING_OBSERVATION_TIMESTAMP"
        )

    def test_sl_m_unverified_invalid_obs_timestamp_blocks_all_side_effects(self):
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": "invalid_ts", "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, policy=VALID_V1_POLICY, order_type_str="SL-M", trigger_price=105.0,
            expected_reason="INVALID_OBSERVATION_TIMESTAMP"
        )

    def test_sl_m_unverified_stale_obs_timestamp_blocks_all_side_effects(self):
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": self.now_mono - 10.0, "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, policy=VALID_V1_POLICY, order_type_str="SL-M", trigger_price=105.0,
            expected_reason="EXCEEDS_POLICY_MAX_OBSERVATION_AGE"
        )

    def test_sl_m_unverified_websocket_identity_mismatch_blocks_all_side_effects(self):
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": self.now_mono - 0.1, "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, match_identity=False, policy=VALID_V1_POLICY, order_type_str="SL-M", trigger_price=105.0,
            expected_reason="WEBSOCKET_STATE_UNAVAILABLE"
        )

    def test_sl_m_unverified_disconnected_websocket_blocks_all_side_effects(self):
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": self.now_mono - 0.1, "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, ws_connected=False, policy=VALID_V1_POLICY, order_type_str="SL-M", trigger_price=105.0,
            expected_reason="WEBSOCKET_NOT_CONNECTED"
        )

    def test_sl_m_unverified_missing_freshness_policy_blocks_all_side_effects(self):
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": self.now_mono - 0.1, "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, policy=None, order_type_str="SL-M", trigger_price=105.0,
            expected_reason="FRESHNESS_POLICY_UNCONFIGURED"
        )

    def test_sl_m_unverified_disabled_freshness_policy_blocks_all_side_effects(self):
        disabled_pol = copy.deepcopy(VALID_V1_POLICY)
        disabled_pol["enabled"] = False
        quote = {
            "price": 100.0, "source": "PAYTM_WEBSOCKET", "timestamp": self.now_utc.isoformat(),
            "received_monotonic": self.now_mono - 0.1, "fetched_monotonic": self.now_mono
        }
        self._execute_order_and_assert_zero_side_effects(
            quote, policy=disabled_pol, order_type_str="SL-M", trigger_price=105.0,
            expected_reason="FRESHNESS_POLICY_DISABLED"
        )


if __name__ == "__main__":
    unittest.main()

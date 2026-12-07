"""
Permanent regression test suite for Paytm live quote freshness policy configuration
schema, validation, normalization, environment kill-switch, and fail-closed safety.

Step: PH4C-T2B2E4-P2-T1
Design Authority: PH4C-T2B2E4-P2-R0
Implementation Under Test: config/config.py
"""

import copy
import json
import math
import os
import sys
import tempfile
import unittest
from typing import Any, Dict

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config.config import (
    AppConfig,
    DEFAULT_PAYTM_FRESHNESS_POLICY,
    PROVISIONAL_MAX_THRESHOLD_SECONDS,
    PROVISIONAL_MIN_THRESHOLD_SECONDS,
    SUPPORTED_FRESHNESS_POLICY_VERSIONS,
    V1_ALLOWED_SOURCES,
    V1_TOP_LEVEL_ALLOWED_KEYS,
    V1_WEBSOCKET_ALLOWED_KEYS,
    V1_REST_ALLOWED_KEYS,
    V1_AUDIT_ALLOWED_KEYS,
)


class BaseFreshnessPolicyConfigTestCase(unittest.TestCase):
    """Base setup for Paytm freshness policy configuration tests."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.original_env = dict(os.environ)
        # Ensure PAYTM_FRESHNESS_ENABLED is clean by default
        if "PAYTM_FRESHNESS_ENABLED" in os.environ:
            del os.environ["PAYTM_FRESHNESS_ENABLED"]

        self.cfg = AppConfig()

    def tearDown(self):
        # Restore environment completely
        os.environ.clear()
        os.environ.update(self.original_env)
        try:
            self.tmp_dir.cleanup()
        except Exception:
            pass

    def create_temp_config_file(self, data: Dict[str, Any]) -> str:
        """Helper to create an isolated temporary config JSON file."""
        file_path = os.path.join(self.tmp_dir.name, f"test_config_{os.getpid()}_{id(data)}.json")
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return file_path

    @staticmethod
    def get_valid_v1_policy() -> Dict[str, Any]:
        """Returns a pristine, valid version 1.0 policy dictionary."""
        return {
            "version": "1.0",
            "enabled": True,
            "default_deny": True,
            "allowed_sources": ["PAYTM_WEBSOCKET"],
            "websocket": {
                "max_exchange_age_seconds": 3.0,
                "max_observation_age_seconds": 5.0,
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


# =============================================================================
# 1. DEFAULT AND DISABLED POLICY TESTS
# =============================================================================
class TestDefaultAndDisabledPolicy(BaseFreshnessPolicyConfigTestCase):
    """
    Verifies default, omitted, and disabled policy behavior.
    When unconfigured or disabled, the getter must return None.
    """

    def test_missing_freshness_policy_block_returns_none(self):
        """When no freshness_policy block is provided in config, returns None."""
        config_file = self.create_temp_config_file({"capital": 50000.0})
        self.cfg.load(config_file)
        self.assertIsNone(self.cfg._raw_paytm_freshness_policy)
        self.assertIsNone(self.cfg.get_paytm_freshness_policy())

    def test_explicit_enabled_false_returns_none(self):
        """When policy block has enabled=False, returns None."""
        config_file = self.create_temp_config_file({
            "freshness_policy": {"version": "1.0", "enabled": False}
        })
        self.cfg.load(config_file)
        self.assertIsNone(self.cfg.get_paytm_freshness_policy())

    def test_valid_structure_with_enabled_false_returns_none(self):
        """A complete, well-formed policy with enabled=False must return None."""
        policy = self.get_valid_v1_policy()
        policy["enabled"] = False
        config_file = self.create_temp_config_file({"freshness_policy": policy})
        self.cfg.load(config_file)
        self.assertIsNone(self.cfg.get_paytm_freshness_policy())

    def test_nested_paytm_freshness_policy_block_loaded(self):
        """Supports freshness_policy placed under the 'paytm' block."""
        policy = self.get_valid_v1_policy()
        config_file = self.create_temp_config_file({
            "paytm": {"api_key": "k", "freshness_policy": policy}
        })
        self.cfg.load(config_file)
        res = self.cfg.get_paytm_freshness_policy()
        self.assertIsNotNone(res)
        self.assertEqual(res["version"], "1.0")

    def test_missing_env_var_preserves_config_behavior(self):
        """Absence of PAYTM_FRESHNESS_ENABLED preserves config file state."""
        self.assertNotIn("PAYTM_FRESHNESS_ENABLED", os.environ)
        # With valid enabled config
        policy = self.get_valid_v1_policy()
        self.assertIsNotNone(self.cfg.get_paytm_freshness_policy(policy))
        # With disabled config
        policy["enabled"] = False
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_default_deny_remains_true_in_defaults(self):
        """The constant default policy enforces default_deny=True."""
        self.assertTrue(DEFAULT_PAYTM_FRESHNESS_POLICY["default_deny"])
        self.assertFalse(DEFAULT_PAYTM_FRESHNESS_POLICY["enabled"])

    def test_provisional_websocket_defaults_populated_when_websocket_omitted(self):
        """When websocket block is omitted, documented defaults (3.0s, 5.0s, True) are populated."""
        minimal_policy = {"version": "1.0", "enabled": True}
        res = self.cfg.get_paytm_freshness_policy(minimal_policy)
        self.assertIsNotNone(res)
        self.assertEqual(res["websocket"]["max_exchange_age_seconds"], 3.0)
        self.assertEqual(res["websocket"]["max_observation_age_seconds"], 5.0)
        self.assertIs(res["websocket"]["require_active_socket"], True)

    def test_omitted_rest_section_populated_with_safe_defaults(self):
        """When rest block is omitted, disabled defaults (enabled=False, allow_cache=False) are populated."""
        minimal_policy = {"version": "1.0", "enabled": True}
        res = self.cfg.get_paytm_freshness_policy(minimal_policy)
        self.assertIsNotNone(res)
        self.assertIs(res["rest"]["enabled"], False)
        self.assertIs(res["rest"]["allow_cache"], False)

    def test_omitted_audit_section_populated_with_safe_defaults(self):
        """When audit block is omitted, default log_evaluations=True is populated."""
        minimal_policy = {"version": "1.0", "enabled": True}
        res = self.cfg.get_paytm_freshness_policy(minimal_policy)
        self.assertIsNotNone(res)
        self.assertIs(res["audit"]["log_evaluations"], True)

    def test_empty_dict_policy_returns_none(self):
        """An empty dict policy block fails closed and returns None."""
        self.assertIsNone(self.cfg.get_paytm_freshness_policy({}))


# =============================================================================
# 2. ENABLED POLICY VALIDATION
# =============================================================================
class TestEnabledPolicyValidation(BaseFreshnessPolicyConfigTestCase):
    """
    Verifies that a valid, enabled policy returns the normalized data contract
    and rejects version or schema deviations.
    """

    def test_explicit_enabled_true_with_valid_policy_returns_normalized_dict(self):
        """Explicit enabled=True with valid policy returns normalized dictionary."""
        policy = self.get_valid_v1_policy()
        config_file = self.create_temp_config_file({"freshness_policy": policy})
        self.cfg.load(config_file)
        norm = self.cfg.get_paytm_freshness_policy()
        self.assertIsNotNone(norm)
        self.assertEqual(norm["version"], "1.0")
        self.assertIs(norm["enabled"], True)
        self.assertIs(norm["default_deny"], True)
        self.assertEqual(norm["allowed_sources"], ["PAYTM_WEBSOCKET"])
        self.assertEqual(norm["websocket"]["max_exchange_age_seconds"], 3.0)
        self.assertEqual(norm["websocket"]["max_observation_age_seconds"], 5.0)
        self.assertIs(norm["websocket"]["require_active_socket"], True)
        self.assertIs(norm["rest"]["enabled"], False)
        self.assertIs(norm["rest"]["allow_cache"], False)
        self.assertIs(norm["audit"]["log_evaluations"], True)

    def test_version_must_be_exactly_one_point_zero(self):
        """Version '1.0' is accepted, but '2.0', '1', or 'v1' are rejected."""
        policy = self.get_valid_v1_policy()
        policy["version"] = "1.0"
        self.assertIsNotNone(self.cfg.get_paytm_freshness_policy(policy))

        for bad_ver in ["2.0", "1", "v1.0", "0.9", ""]:
            policy["version"] = bad_ver
            self.assertIsNone(
                self.cfg.get_paytm_freshness_policy(policy),
                f"Version '{bad_ver}' must be rejected."
            )

    def test_non_string_version_returns_none(self):
        """Non-string version types (float 1.0, int 1, None, bool) must fail closed."""
        policy = self.get_valid_v1_policy()
        for bad_ver in [1.0, 1, None, True, False, []]:
            policy["version"] = bad_ver
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_allowed_sources_only_paytm_websocket_admitted(self):
        """Only ['PAYTM_WEBSOCKET'] is permitted in allowed_sources in v1.0."""
        policy = self.get_valid_v1_policy()
        policy["allowed_sources"] = ["PAYTM_WEBSOCKET"]
        norm = self.cfg.get_paytm_freshness_policy(policy)
        self.assertEqual(norm["allowed_sources"], ["PAYTM_WEBSOCKET"])

    def test_output_contains_exact_v1_contract_fields(self):
        """Normalized output structure contains all required contract keys."""
        policy = self.get_valid_v1_policy()
        norm = self.cfg.get_paytm_freshness_policy(policy)
        self.assertEqual(
            set(norm.keys()),
            {"version", "enabled", "default_deny", "allowed_sources", "websocket", "rest", "audit"}
        )
        self.assertEqual(
            set(norm["websocket"].keys()),
            {"max_exchange_age_seconds", "max_observation_age_seconds", "require_active_socket"}
        )
        self.assertEqual(
            set(norm["rest"].keys()),
            {"enabled", "allow_cache"}
        )
        self.assertEqual(
            set(norm["audit"].keys()),
            {"log_evaluations"}
        )


# =============================================================================
# 3. ENVIRONMENT KILL-SWITCH
# =============================================================================
class TestEnvironmentKillSwitch(BaseFreshnessPolicyConfigTestCase):
    """
    Verifies that PAYTM_FRESHNESS_ENABLED acts as a one-way master kill-switch:
    - Explicit false forces None under all conditions.
    - Explicit true cannot enable a missing or disabled policy.
    - Malformed values fail closed.
    - Master kill-switch cannot be bypassed by policy_override.
    """

    def test_env_explicit_false_values_force_none(self):
        """Any recognized false string in PAYTM_FRESHNESS_ENABLED forces policy disabled."""
        valid_policy = self.get_valid_v1_policy()
        false_values = ["0", "false", "no", "disabled", "off", "FALSE", "Off", "No", "DISABLED"]

        for val in false_values:
            os.environ["PAYTM_FRESHNESS_ENABLED"] = val
            self.assertIsNone(
                self.cfg.get_paytm_freshness_policy(valid_policy),
                f"Env value '{val}' must force None."
            )

    def test_env_explicit_true_cannot_enable_disabled_policy(self):
        """Explicit true in env must NOT enable a policy if config is disabled."""
        true_values = ["1", "true", "yes", "enabled", "on", "TRUE", "Enabled", "YES"]
        disabled_policy = self.get_valid_v1_policy()
        disabled_policy["enabled"] = False

        for val in true_values:
            os.environ["PAYTM_FRESHNESS_ENABLED"] = val
            self.assertIsNone(
                self.cfg.get_paytm_freshness_policy(disabled_policy),
                f"Env true '{val}' must not enable disabled config policy."
            )

    def test_env_explicit_true_cannot_enable_missing_policy(self):
        """Explicit true in env must NOT enable a policy if config is None."""
        true_values = ["1", "true", "yes", "enabled", "on"]
        for val in true_values:
            os.environ["PAYTM_FRESHNESS_ENABLED"] = val
            self.assertIsNone(
                self.cfg.get_paytm_freshness_policy(None),
                f"Env true '{val}' must not enable missing config policy."
            )

    def test_env_explicit_true_with_valid_enabled_config_returns_normalized_policy(self):
        """When both config and env are enabled, returns normalized policy."""
        valid_policy = self.get_valid_v1_policy()
        true_values = ["1", "true", "yes", "enabled", "on"]

        for val in true_values:
            os.environ["PAYTM_FRESHNESS_ENABLED"] = val
            norm = self.cfg.get_paytm_freshness_policy(valid_policy)
            self.assertIsNotNone(norm, f"Env true '{val}' with valid config must succeed.")
            self.assertIs(norm["enabled"], True)

    def test_env_malformed_values_fail_closed(self):
        """Malformed or unrecognized env values fail closed (return None)."""
        valid_policy = self.get_valid_v1_policy()
        malformed_values = ["maybe", "2", "True!", "disabled_later", "   ", "", "invalid"]

        for val in malformed_values:
            os.environ["PAYTM_FRESHNESS_ENABLED"] = val
            self.assertIsNone(
                self.cfg.get_paytm_freshness_policy(valid_policy),
                f"Malformed env value '{val}' must fail closed."
            )

    def test_env_kill_switch_cannot_be_bypassed_by_policy_override(self):
        """
        CRITICAL SAFETY CHECK:
        When PAYTM_FRESHNESS_ENABLED explicitly disables freshness,
        passing a valid, enabled policy_override MUST still return None.
        """
        os.environ["PAYTM_FRESHNESS_ENABLED"] = "false"
        valid_override = self.get_valid_v1_policy()

        # Direct call with override must still be blocked by kill-switch
        result = self.cfg.get_paytm_freshness_policy(policy_override=valid_override)
        self.assertIsNone(result, "Master kill-switch must block even valid policy_override.")


# =============================================================================
# 4. STRICT SOURCE VALIDATION
# =============================================================================
class TestStrictSourceValidation(BaseFreshnessPolicyConfigTestCase):
    """
    Verifies that only PAYTM_WEBSOCKET is admitted, and all secondary, cached,
    unknown, unadmitted, duplicate, or empty sources are strictly rejected.
    """

    def test_rejection_of_paytm_rest(self):
        """PAYTM_REST is unadmitted in v1.0 and must return None."""
        policy = self.get_valid_v1_policy()
        policy["allowed_sources"] = ["PAYTM_REST"]
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_rejection_of_paytm_rest_cache(self):
        """PAYTM_REST_CACHE is permanently excluded and must return None."""
        policy = self.get_valid_v1_policy()
        policy["allowed_sources"] = ["PAYTM_REST_CACHE"]
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_rejection_of_yahoo_secondary(self):
        """YAHOO_SECONDARY is permanently excluded and must return None."""
        policy = self.get_valid_v1_policy()
        policy["allowed_sources"] = ["YAHOO_SECONDARY"]
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_rejection_of_paytm_source_unknown(self):
        """PAYTM_SOURCE_UNKNOWN must return None."""
        policy = self.get_valid_v1_policy()
        policy["allowed_sources"] = ["PAYTM_SOURCE_UNKNOWN"]
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_rejection_of_unknown_and_unavailable(self):
        """UNKNOWN and UNAVAILABLE must return None."""
        policy = self.get_valid_v1_policy()
        for src in ["UNKNOWN", "UNAVAILABLE"]:
            policy["allowed_sources"] = [src]
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_rejection_of_unrecognized_custom_sources(self):
        """Any arbitrary unproven source string must return None."""
        policy = self.get_valid_v1_policy()
        for src in ["CUSTOM_FEED", "NSE_DIRECT", "BLOOMBERG", "BINANCE"]:
            policy["allowed_sources"] = [src]
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_rejection_of_duplicate_paytm_websocket_entries(self):
        """Duplicate sources in allowed_sources must return None."""
        policy = self.get_valid_v1_policy()
        policy["allowed_sources"] = ["PAYTM_WEBSOCKET", "PAYTM_WEBSOCKET"]
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_rejection_of_empty_source_list(self):
        """An empty allowed_sources list must return None."""
        policy = self.get_valid_v1_policy()
        policy["allowed_sources"] = []
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_rejection_of_non_list_source_values(self):
        """Non-list source values (string, dict, int, bool) must return None."""
        policy = self.get_valid_v1_policy()
        for bad_sources in ["PAYTM_WEBSOCKET", {"source": "PAYTM_WEBSOCKET"}, 123, True, False]:
            policy["allowed_sources"] = bad_sources
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_omitted_allowed_sources_receives_default_paytm_websocket(self):
        """When allowed_sources key is omitted, default ['PAYTM_WEBSOCKET'] is populated."""
        policy = self.get_valid_v1_policy()
        del policy["allowed_sources"]
        norm = self.cfg.get_paytm_freshness_policy(policy)
        self.assertIsNotNone(norm)
        self.assertEqual(norm["allowed_sources"], ["PAYTM_WEBSOCKET"])

    def test_no_silent_sanitization_of_illegal_sources(self):
        """
        Mixed list containing PAYTM_WEBSOCKET and an illegal source must NOT
        silently strip the illegal source; it must fail closed and return None.
        """
        policy = self.get_valid_v1_policy()
        policy["allowed_sources"] = ["PAYTM_WEBSOCKET", "YAHOO_SECONDARY"]
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

        policy["allowed_sources"] = ["PAYTM_WEBSOCKET", "PAYTM_REST"]
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))


# =============================================================================
# 5. THRESHOLD VALIDATION
# =============================================================================
class TestThresholdValidation(BaseFreshnessPolicyConfigTestCase):
    """
    Verifies that numeric thresholds strictly respect the [0.5, 15.0] bounds,
    reject non-numeric, NaN, infinity, booleans, and negative values.
    """

    def test_valid_integer_and_float_thresholds(self):
        """Valid int and float values within bounds are accepted and normalized to float."""
        policy = self.get_valid_v1_policy()
        policy["websocket"]["max_exchange_age_seconds"] = 3
        policy["websocket"]["max_observation_age_seconds"] = 5.5
        norm = self.cfg.get_paytm_freshness_policy(policy)
        self.assertIsNotNone(norm)
        self.assertEqual(norm["websocket"]["max_exchange_age_seconds"], 3.0)
        self.assertEqual(norm["websocket"]["max_observation_age_seconds"], 5.5)

    def test_minimum_boundary_acceptance(self):
        """Minimum boundary 0.5s is accepted."""
        policy = self.get_valid_v1_policy()
        policy["websocket"]["max_exchange_age_seconds"] = 0.5
        policy["websocket"]["max_observation_age_seconds"] = 0.5
        norm = self.cfg.get_paytm_freshness_policy(policy)
        self.assertIsNotNone(norm)
        self.assertEqual(norm["websocket"]["max_exchange_age_seconds"], 0.5)
        self.assertEqual(norm["websocket"]["max_observation_age_seconds"], 0.5)

    def test_maximum_boundary_acceptance(self):
        """Maximum boundary 15.0s is accepted."""
        policy = self.get_valid_v1_policy()
        policy["websocket"]["max_exchange_age_seconds"] = 15.0
        policy["websocket"]["max_observation_age_seconds"] = 15.0
        norm = self.cfg.get_paytm_freshness_policy(policy)
        self.assertIsNotNone(norm)
        self.assertEqual(norm["websocket"]["max_exchange_age_seconds"], 15.0)
        self.assertEqual(norm["websocket"]["max_observation_age_seconds"], 15.0)

    def test_below_minimum_boundary_rejected(self):
        """Values below 0.5s are strictly rejected."""
        policy = self.get_valid_v1_policy()
        for below in [0.49, 0.4, 0.1, 0.001]:
            policy["websocket"]["max_exchange_age_seconds"] = below
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

            policy["websocket"]["max_exchange_age_seconds"] = 3.0
            policy["websocket"]["max_observation_age_seconds"] = below
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_above_maximum_boundary_rejected(self):
        """Values above 15.0s are strictly rejected."""
        policy = self.get_valid_v1_policy()
        for above in [15.01, 15.5, 20.0, 900.0]:
            policy["websocket"]["max_exchange_age_seconds"] = above
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

            policy["websocket"]["max_exchange_age_seconds"] = 3.0
            policy["websocket"]["max_observation_age_seconds"] = above
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_zero_and_negative_thresholds_rejected(self):
        """Zero and negative threshold values are rejected."""
        policy = self.get_valid_v1_policy()
        for non_positive in [0, 0.0, -0.1, -1.0, -15.0]:
            policy["websocket"]["max_exchange_age_seconds"] = non_positive
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_nan_thresholds_rejected(self):
        """float('nan') thresholds are strictly rejected."""
        policy = self.get_valid_v1_policy()
        policy["websocket"]["max_exchange_age_seconds"] = float("nan")
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

        policy["websocket"]["max_exchange_age_seconds"] = 3.0
        policy["websocket"]["max_observation_age_seconds"] = float("nan")
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_infinity_thresholds_rejected(self):
        """+Infinity and -Infinity thresholds are rejected."""
        policy = self.get_valid_v1_policy()
        for inf_val in [float("inf"), float("-inf")]:
            policy["websocket"]["max_exchange_age_seconds"] = inf_val
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_boolean_thresholds_rejected(self):
        """
        Boolean True/False must NOT be accepted as numeric 1 or 0
        even though bool is a subclass of int in Python.
        """
        policy = self.get_valid_v1_policy()
        for bool_val in [True, False]:
            policy["websocket"]["max_exchange_age_seconds"] = bool_val
            self.assertIsNone(
                self.cfg.get_paytm_freshness_policy(policy),
                f"Boolean {bool_val} must be rejected as max_exchange_age."
            )

            policy["websocket"]["max_exchange_age_seconds"] = 3.0
            policy["websocket"]["max_observation_age_seconds"] = bool_val
            self.assertIsNone(
                self.cfg.get_paytm_freshness_policy(policy),
                f"Boolean {bool_val} must be rejected as max_observation_age."
            )

    def test_string_thresholds_rejected(self):
        """String formatted numbers like '3.0' must be rejected (no silent casting)."""
        policy = self.get_valid_v1_policy()
        policy["websocket"]["max_exchange_age_seconds"] = "3.0"
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

        policy["websocket"]["max_exchange_age_seconds"] = 3.0
        policy["websocket"]["max_observation_age_seconds"] = "5.0"
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_none_thresholds_rejected(self):
        """Explicit None for thresholds must be rejected."""
        policy = self.get_valid_v1_policy()
        policy["websocket"]["max_exchange_age_seconds"] = None
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))


# =============================================================================
# 6. STRICT BOOLEAN AND STRUCTURE VALIDATION
# =============================================================================
class TestStrictBooleanAndStructureValidation(BaseFreshnessPolicyConfigTestCase):
    """
    Verifies that fields requiring booleans strictly enforce bool type,
    reject integer truthiness, and reject REST admission attempts.
    """

    def test_enabled_requires_strict_boolean(self):
        """enabled requires strict bool; 'true', 1, 0, None are rejected."""
        policy = self.get_valid_v1_policy()
        for non_bool in ["true", 1, 0, "1", None, [True]]:
            policy["enabled"] = non_bool
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_default_deny_requires_strict_boolean_true(self):
        """default_deny must be strict boolean True in v1.0."""
        policy = self.get_valid_v1_policy()
        for bad_val in [False, "true", 1, 0, None]:
            policy["default_deny"] = bad_val
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_require_active_socket_requires_strict_boolean_true(self):
        """require_active_socket must be strict boolean True in v1.0."""
        policy = self.get_valid_v1_policy()
        for bad_val in [False, "true", 1, 0, None]:
            policy["websocket"]["require_active_socket"] = bad_val
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_rest_enabled_true_attempt_rejected(self):
        """Attempting to enable REST quotes in v1.0 must fail closed."""
        policy = self.get_valid_v1_policy()
        policy["rest"]["enabled"] = True
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_rest_allow_cache_true_attempt_rejected(self):
        """Attempting to allow REST cache for live execution must fail closed."""
        policy = self.get_valid_v1_policy()
        policy["rest"]["allow_cache"] = True
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_non_boolean_rest_enabled_and_cache_rejected(self):
        """Non-boolean values for rest.enabled and rest.allow_cache are rejected."""
        policy = self.get_valid_v1_policy()
        for bad_val in ["false", 0, 1, None]:
            policy["rest"]["enabled"] = bad_val
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

            policy["rest"]["enabled"] = False
            policy["rest"]["allow_cache"] = bad_val
            self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_audit_log_evaluations_strict_normalization(self):
        """audit.log_evaluations boolean values are preserved; non-bool normalizes to True."""
        policy = self.get_valid_v1_policy()
        policy["audit"]["log_evaluations"] = False
        norm = self.cfg.get_paytm_freshness_policy(policy)
        self.assertIs(norm["audit"]["log_evaluations"], False)

        policy["audit"]["log_evaluations"] = True
        norm = self.cfg.get_paytm_freshness_policy(policy)
        self.assertIs(norm["audit"]["log_evaluations"], True)

    def test_malformed_nested_sections_rejected(self):
        """Non-dict types for websocket or rest blocks must return None."""
        policy = self.get_valid_v1_policy()
        policy["websocket"] = "invalid_not_dict"
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

        policy = self.get_valid_v1_policy()
        policy["rest"] = ["not", "a", "dict"]
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))


# =============================================================================
# 7. DEFENSIVE COPY AND ISOLATION
# =============================================================================
class TestDefensiveCopyAndIsolation(BaseFreshnessPolicyConfigTestCase):
    """
    Verifies that mutating the returned policy dictionary or passing a mutable
    policy_override never mutates AppConfig's internal configuration state.
    """

    def test_mutating_returned_policy_does_not_mutate_appconfig_internal_state(self):
        """Mutating the dictionary returned by the getter does not affect subsequent calls."""
        policy = self.get_valid_v1_policy()
        config_file = self.create_temp_config_file({"freshness_policy": policy})
        self.cfg.load(config_file)

        res1 = self.cfg.get_paytm_freshness_policy()
        self.assertIsNotNone(res1)

        # Deliberately mutate returned dictionary in-place
        res1["enabled"] = False
        res1["allowed_sources"].append("YAHOO_SECONDARY")
        res1["websocket"]["max_exchange_age_seconds"] = 999.0
        res1["rest"]["enabled"] = True

        # Next call must return clean, unmutated normalized policy
        res2 = self.cfg.get_paytm_freshness_policy()
        self.assertIsNotNone(res2)
        self.assertIs(res2["enabled"], True)
        self.assertEqual(res2["allowed_sources"], ["PAYTM_WEBSOCKET"])
        self.assertEqual(res2["websocket"]["max_exchange_age_seconds"], 3.0)
        self.assertIs(res2["rest"]["enabled"], False)

    def test_policy_override_does_not_mutate_appconfig_raw_policy(self):
        """Calling get_paytm_freshness_policy with policy_override does not alter stored raw policy."""
        self.assertIsNone(self.cfg._raw_paytm_freshness_policy)
        override = self.get_valid_v1_policy()
        norm = self.cfg.get_paytm_freshness_policy(policy_override=override)
        self.assertIsNotNone(norm)
        # Stored raw policy on instance must still be None
        self.assertIsNone(self.cfg._raw_paytm_freshness_policy)

    def test_subsequent_getter_calls_return_independent_instances(self):
        """Successive calls return distinct object instances to prevent shared reference leaks."""
        policy = self.get_valid_v1_policy()
        res1 = self.cfg.get_paytm_freshness_policy(policy)
        res2 = self.cfg.get_paytm_freshness_policy(policy)
        self.assertIsNotNone(res1)
        self.assertIsNotNone(res2)
        self.assertIsNot(res1, res2)
        self.assertIsNot(res1["allowed_sources"], res2["allowed_sources"])
        self.assertIsNot(res1["websocket"], res2["websocket"])
        self.assertIsNot(res1["rest"], res2["rest"])


# =============================================================================
# 8. LEGACY CONFIGURATION COMPATIBILITY
# =============================================================================
class TestLegacyConfigurationCompatibility(BaseFreshnessPolicyConfigTestCase):
    """
    Verifies that introducing freshness_policy support preserves 100% of existing
    unrelated settings (capital, risk_pct, holding_days, paytm credentials, dhan).
    """

    def test_unrelated_legacy_configuration_preserved_with_freshness_policy(self):
        """Legacy settings load identically when a valid freshness_policy block is present."""
        legacy_data = {
            "capital": 250000.0,
            "risk_pct": 1.5,
            "holding_days": 30,
            "timeframe": "15m",
            "market_provider": "paytm",
            "paytm": {
                "api_key": "test_api_key_443",
                "api_secret_key": "test_secret_991",
                "client_id": "PM_LEGACY_01",
            },
            "dhan": {
                "client_id": "DHAN_1122",
                "access_token": "dhan_token_xyz",
            },
            "freshness_policy": self.get_valid_v1_policy(),
        }
        config_file = self.create_temp_config_file(legacy_data)
        self.cfg.load(config_file)
        self.assertTrue(self.cfg.validate())

        # Assert all legacy attributes are completely intact
        self.assertEqual(self.cfg.capital, 250000.0)
        self.assertEqual(self.cfg.risk_pct, 1.5)
        self.assertEqual(self.cfg.timeframe, "15m")
        self.assertEqual(self.cfg.market_provider, "paytm")
        self.assertEqual(self.cfg.paytm["api_key"], "test_api_key_443")
        self.assertEqual(self.cfg.paytm["client_id"], "PM_LEGACY_01")
        self.assertEqual(self.cfg.dhan_client_id, "DHAN_1122")

        # Assert freshness policy also loads correctly
        freshness = self.cfg.get_paytm_freshness_policy()
        self.assertIsNotNone(freshness)
        self.assertEqual(freshness["version"], "1.0")

    def test_unrelated_legacy_configuration_preserved_without_freshness_policy(self):
        """Legacy settings load identically when freshness_policy block is completely absent."""
        legacy_data = {
            "capital": 100000.0,
            "risk_pct": 1.0,
            "holding_days": 45,
            "market_provider": "paytm",
            "paytm": {
                "api_key": "paytm_key_original",
                "client_id": "PM_ORIG_99",
            },
        }
        config_file = self.create_temp_config_file(legacy_data)
        self.cfg.load(config_file)
        self.assertTrue(self.cfg.validate())

        self.assertEqual(self.cfg.capital, 100000.0)
        self.assertEqual(self.cfg.risk_pct, 1.0)
        self.assertEqual(self.cfg.market_provider, "paytm")
        self.assertEqual(self.cfg.paytm["api_key"], "paytm_key_original")
        self.assertIsNone(self.cfg.get_paytm_freshness_policy())


# =============================================================================
# 9. CONFIGURATION LOCATION COLLISION TESTS (Step PH4C-T2B2E4-P2-T2)
# =============================================================================
class TestConfigurationLocationCollision(BaseFreshnessPolicyConfigTestCase):
    """
    Verifies collision detection between top-level and nested paytm freshness policies.
    Both blocks non-None must fail closed and return None before policy selection.
    """

    def test_collision_top_level_only_loads_and_normalizes(self):
        """Scenario A: Only top-level freshness_policy exists; loads and normalizes correctly."""
        policy = self.get_valid_v1_policy()
        config_file = self.create_temp_config_file({"freshness_policy": policy})
        self.cfg.load(config_file)
        norm = self.cfg.get_paytm_freshness_policy()
        self.assertIsNotNone(norm)
        self.assertEqual(norm["version"], "1.0")
        self.assertIs(norm["enabled"], True)

    def test_collision_nested_only_loads_and_normalizes(self):
        """Scenario B: Only nested paytm.freshness_policy exists; loads and normalizes correctly."""
        policy = self.get_valid_v1_policy()
        config_file = self.create_temp_config_file({"paytm": {"freshness_policy": policy}})
        self.cfg.load(config_file)
        norm = self.cfg.get_paytm_freshness_policy()
        self.assertIsNotNone(norm)
        self.assertEqual(norm["version"], "1.0")
        self.assertIs(norm["enabled"], True)

    def test_collision_both_locations_identical_returns_none(self):
        """Scenario C: Both top-level and nested contain identical valid policies; fails closed."""
        policy = self.get_valid_v1_policy()
        config_file = self.create_temp_config_file({
            "freshness_policy": policy,
            "paytm": {"freshness_policy": copy.deepcopy(policy)},
        })
        self.cfg.load(config_file)
        self.assertIsNone(self.cfg._raw_paytm_freshness_policy)
        self.assertIsNone(self.cfg.get_paytm_freshness_policy())

    def test_collision_both_locations_conflicting_returns_none(self):
        """Scenario D: Both locations contain conflicting policies; fails closed."""
        policy_enabled = self.get_valid_v1_policy()
        policy_disabled = self.get_valid_v1_policy()
        policy_disabled["enabled"] = False
        config_file = self.create_temp_config_file({
            "freshness_policy": policy_enabled,
            "paytm": {"freshness_policy": policy_disabled},
        })
        self.cfg.load(config_file)
        self.assertIsNone(self.cfg._raw_paytm_freshness_policy)
        self.assertIsNone(self.cfg.get_paytm_freshness_policy())

    def test_collision_top_valid_nested_invalid_returns_none(self):
        """Scenario E: Top-level valid and nested invalid; fails closed (never prefers valid)."""
        policy_valid = self.get_valid_v1_policy()
        policy_invalid = {"invalid_schema": True}
        config_file = self.create_temp_config_file({
            "freshness_policy": policy_valid,
            "paytm": {"freshness_policy": policy_invalid},
        })
        self.cfg.load(config_file)
        self.assertIsNone(self.cfg._raw_paytm_freshness_policy)
        self.assertIsNone(self.cfg.get_paytm_freshness_policy())

    def test_collision_top_invalid_nested_valid_returns_none(self):
        """Scenario F: Top-level invalid and nested valid; fails closed (never prefers valid)."""
        policy_invalid = {"invalid_schema": True}
        policy_valid = self.get_valid_v1_policy()
        config_file = self.create_temp_config_file({
            "freshness_policy": policy_invalid,
            "paytm": {"freshness_policy": policy_valid},
        })
        self.cfg.load(config_file)
        self.assertIsNone(self.cfg._raw_paytm_freshness_policy)
        self.assertIsNone(self.cfg.get_paytm_freshness_policy())

    def test_collision_neither_location_returns_none(self):
        """Scenario G: Neither location exists; returns None."""
        config_file = self.create_temp_config_file({"capital": 100000.0})
        self.cfg.load(config_file)
        self.assertIsNone(self.cfg._raw_paytm_freshness_policy)
        self.assertIsNone(self.cfg.get_paytm_freshness_policy())

    def test_collision_null_top_level_with_valid_nested_policy_loads_nested(self):
        """Explicit null top-level with valid nested policy loads nested (only one non-None)."""
        policy_valid = self.get_valid_v1_policy()
        config_file = self.create_temp_config_file({
            "freshness_policy": None,
            "paytm": {"freshness_policy": policy_valid},
        })
        self.cfg.load(config_file)
        norm = self.cfg.get_paytm_freshness_policy()
        self.assertIsNotNone(norm)
        self.assertEqual(norm["version"], "1.0")

    def test_collision_null_nested_with_valid_top_level_policy_loads_top(self):
        """Explicit null nested with valid top-level policy loads top-level (only one non-None)."""
        policy_valid = self.get_valid_v1_policy()
        config_file = self.create_temp_config_file({
            "freshness_policy": policy_valid,
            "paytm": {"freshness_policy": None},
        })
        self.cfg.load(config_file)
        norm = self.cfg.get_paytm_freshness_policy()
        self.assertIsNotNone(norm)
        self.assertEqual(norm["version"], "1.0")

    def test_collision_warning_is_sanitized_and_redacted(self):
        """Collision warning does not leak sensitive credentials or full policy payload."""
        policy = self.get_valid_v1_policy()
        config_file = self.create_temp_config_file({
            "freshness_policy": policy,
            "paytm": {
                "api_key": "SENSITIVE_SECRET_TOKEN_4455",
                "freshness_policy": policy,
            },
        })
        with self.assertLogs("config.config", level="WARNING") as cm:
            self.cfg.load(config_file)

        output = "\n".join(cm.output)
        self.assertIn("Duplicate Paytm freshness policy detected", output)
        self.assertNotIn("SENSITIVE_SECRET_TOKEN_4455", output)
        self.assertNotIn("max_exchange_age_seconds", output)
        self.assertNotIn("PAYTM_WEBSOCKET", output)


# =============================================================================
# 10. STRICT UNKNOWN-KEY REJECTION (Step PH4C-T2B2E4-P2-T2)
# =============================================================================
class TestStrictUnknownKeyRejection(BaseFreshnessPolicyConfigTestCase):
    """
    Verifies that any unknown top-level or nested properties cause immediate
    fail-closed validation failure (None), preventing typos from silently taking defaults.
    """

    def test_unknown_key_top_level_typo_allow_sources_rejected(self):
        """Top-level typo 'allow_sources' is rejected and does not default allowed_sources."""
        policy = self.get_valid_v1_policy()
        policy["allow_sources"] = ["PAYTM_WEBSOCKET"]
        del policy["allowed_sources"]
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_unknown_key_top_level_random_property_rejected(self):
        """Arbitrary extra top-level property causes validation to return None."""
        policy = self.get_valid_v1_policy()
        policy["extra_field"] = "unexpected_value"
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_unknown_key_top_level_unexpected_custom_property_rejected(self):
        """Custom attributes at top-level reject the policy."""
        policy = self.get_valid_v1_policy()
        policy["custom_timeout"] = 30
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_unknown_key_websocket_typo_max_age_rejected(self):
        """WebSocket typo 'max_age' is rejected and does not default max_exchange_age_seconds."""
        policy = self.get_valid_v1_policy()
        policy["websocket"]["max_age"] = 3.0
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_unknown_key_websocket_custom_property_rejected(self):
        """Extra property in websocket section rejects the policy."""
        policy = self.get_valid_v1_policy()
        policy["websocket"]["heartbeat_interval"] = 1.0
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_unknown_key_rest_unexpected_property_rejected(self):
        """Extra property in rest section (e.g. timeout) rejects the policy."""
        policy = self.get_valid_v1_policy()
        policy["rest"]["timeout"] = 5.0
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_unknown_key_audit_unexpected_property_rejected(self):
        """Extra property in audit section (e.g. verbose) rejects the policy."""
        policy = self.get_valid_v1_policy()
        policy["audit"]["verbose"] = True
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_unknown_keys_never_silently_stripped_and_omitted_sections_receive_defaults(self):
        """Genuine omitted sections receive defaults, but sections with unknown keys reject."""
        minimal = {
            "version": "1.0",
            "enabled": True,
            "default_deny": True,
            "allowed_sources": ["PAYTM_WEBSOCKET"],
        }
        res = self.cfg.get_paytm_freshness_policy(minimal)
        self.assertIsNotNone(res)
        self.assertEqual(res["websocket"]["max_exchange_age_seconds"], 3.0)

        minimal_with_unknown = dict(minimal)
        minimal_with_unknown["unknown_opt"] = True
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(minimal_with_unknown))


# =============================================================================
# 11. STRICT AUDIT BOOLEAN VALIDATION (Step PH4C-T2B2E4-P2-T2)
# =============================================================================
class TestStrictAuditBooleanValidation(BaseFreshnessPolicyConfigTestCase):
    """
    Verifies that audit.log_evaluations requires a strict boolean and rejects
    all non-boolean truthy/falsy types (strings, ints, null, lists, dicts).
    """

    def test_audit_section_omitted_receives_default_true(self):
        """When audit section is completely omitted, log_evaluations defaults to True."""
        policy = self.get_valid_v1_policy()
        del policy["audit"]
        res = self.cfg.get_paytm_freshness_policy(policy)
        self.assertIsNotNone(res)
        self.assertIs(res["audit"]["log_evaluations"], True)

    def test_audit_section_present_field_omitted_receives_default_true(self):
        """When audit section is present as {} with field omitted, log_evaluations defaults to True."""
        policy = self.get_valid_v1_policy()
        policy["audit"] = {}
        res = self.cfg.get_paytm_freshness_policy(policy)
        self.assertIsNotNone(res)
        self.assertIs(res["audit"]["log_evaluations"], True)

    def test_audit_log_evaluations_explicit_true_accepted(self):
        """Explicit True is accepted and preserved."""
        policy = self.get_valid_v1_policy()
        policy["audit"]["log_evaluations"] = True
        res = self.cfg.get_paytm_freshness_policy(policy)
        self.assertIsNotNone(res)
        self.assertIs(res["audit"]["log_evaluations"], True)

    def test_audit_log_evaluations_explicit_false_accepted(self):
        """Explicit False is accepted and preserved."""
        policy = self.get_valid_v1_policy()
        policy["audit"]["log_evaluations"] = False
        res = self.cfg.get_paytm_freshness_policy(policy)
        self.assertIsNotNone(res)
        self.assertIs(res["audit"]["log_evaluations"], False)

    def test_audit_log_evaluations_string_true_rejected(self):
        """String 'true' is strictly rejected and returns None."""
        policy = self.get_valid_v1_policy()
        policy["audit"]["log_evaluations"] = "true"
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_audit_log_evaluations_string_false_rejected(self):
        """String 'false' is strictly rejected and returns None."""
        policy = self.get_valid_v1_policy()
        policy["audit"]["log_evaluations"] = "false"
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_audit_log_evaluations_integer_zero_rejected(self):
        """Integer 0 is strictly rejected and returns None."""
        policy = self.get_valid_v1_policy()
        policy["audit"]["log_evaluations"] = 0
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_audit_log_evaluations_integer_one_rejected(self):
        """Integer 1 is strictly rejected and returns None."""
        policy = self.get_valid_v1_policy()
        policy["audit"]["log_evaluations"] = 1
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_audit_log_evaluations_none_rejected(self):
        """Explicit None for log_evaluations is rejected and returns None."""
        policy = self.get_valid_v1_policy()
        policy["audit"]["log_evaluations"] = None
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_audit_log_evaluations_list_rejected(self):
        """List value for log_evaluations is rejected and returns None."""
        policy = self.get_valid_v1_policy()
        policy["audit"]["log_evaluations"] = [True]
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))

    def test_audit_log_evaluations_dict_rejected(self):
        """Dict value for log_evaluations is rejected and returns None."""
        policy = self.get_valid_v1_policy()
        policy["audit"]["log_evaluations"] = {"nested": True}
        self.assertIsNone(self.cfg.get_paytm_freshness_policy(policy))


if __name__ == "__main__":
    unittest.main()

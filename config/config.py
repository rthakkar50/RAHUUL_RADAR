"""
Configuration loading and validation module.
"""
import os
import json
import math
from typing import List, Dict, Any, Optional
from config.settings import ENVIRONMENT, LOG_LEVEL, BASE_DIR
from utils.logger import get_logger

logger = get_logger(__name__)

# ── Paytm Live Quote Freshness Policy Constants (Step PH4C-T2B2E4-P2-P1) ───
DEFAULT_PAYTM_FRESHNESS_POLICY: Dict[str, Any] = {
    "version": "1.0",
    "enabled": False,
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

SUPPORTED_FRESHNESS_POLICY_VERSIONS = frozenset({"1.0"})
V1_ALLOWED_SOURCES = frozenset({"PAYTM_WEBSOCKET"})
PROVISIONAL_MIN_THRESHOLD_SECONDS = 0.5
PROVISIONAL_MAX_THRESHOLD_SECONDS = 15.0

V1_TOP_LEVEL_ALLOWED_KEYS = frozenset({
    "version",
    "enabled",
    "default_deny",
    "allowed_sources",
    "websocket",
    "rest",
    "audit",
})
V1_WEBSOCKET_ALLOWED_KEYS = frozenset({
    "max_exchange_age_seconds",
    "max_observation_age_seconds",
    "require_active_socket",
})
V1_REST_ALLOWED_KEYS = frozenset({
    "enabled",
    "allow_cache",
})
V1_AUDIT_ALLOWED_KEYS = frozenset({
    "log_evaluations",
})


class AppConfig:
    """
    Central configuration manager.
    Follows SOLID by separating configuration loading from application logic.
    """
    
    def __init__(self):
        self.env = ENVIRONMENT
        self.log_level = LOG_LEVEL
        
        # Production defaults
        self.watchlist_symbols: List[str] = [
            "RELIANCE.NS", "HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", 
            "INFY.NS", "TCS.NS", "LT.NS", "AXISBANK.NS", "ONGC.NS", "TATASTEEL.NS"
        ]
        self.is_pro_active: bool = True  # Hardcoded to PRO mode
        self.data_provider: str = "yahoo" # 'yahoo' or 'dhan' or 'paytm'
        self.market_provider: str = "yahoo" # Used interchangeably based on user instructions
        self.dhan_client_id: str = ""
        self.dhan_access_token: str = ""
        self.paytm_client_id: Optional[str] = self._resolve_paytm_client_id()
        self.paytm: dict = {
            "api_key": "",
            "api_secret_key": "",
            "access_token": "",
            "public_access_token": "",
            "read_access_token": "",
            "client_id": self.paytm_client_id,
            "redirect_uri": "http://127.0.0.1:8000/callback"
        }
        
        # Paytm Live Quote Freshness Policy (provisional defaults, inactive by default)
        self._raw_paytm_freshness_policy: Optional[Dict[str, Any]] = None
        
        self.composite_decision_enabled: bool = False
        self.composite_activation_enabled: bool = False
        self.timeframe: str = "1d"
        self.scan_interval: int = 60
        self.max_symbols: int = 50
        self.debug_mode: bool = False
        self.export_csv: bool = False
        self.export_excel: bool = False
        self.console_colors: bool = True
        self.capital: float = 100000.0
        self.risk_pct: float = 1.0
        
        # Paper Trading Settings
        self.paper_trading_starting_capital: float = 1000000.0
        self.paper_trading_max_open_positions: int = 5
        self.paper_trading_max_exposure_pct: float = 80.0
        self.paper_trading_max_risk_per_trade_pct: float = 1.0
        
        # Quality Gate Thresholds
        self.min_confidence: float = 60.0
        self.min_overall_score: float = 50.0
        self.min_risk_reward: float = 1.5
        self.min_volume_ratio: float = 1.2
        self.min_liquidity: int = 100000
        
        # Scanner Strictness Modes
        self.swing_signal_mode: str = "Balanced"
        self.min_directional_score: float = 75.0
        self.min_directional_confidence: float = 70.0

        self._loaded = False

    def load(self, config_path: str = None, force_reload: bool = False) -> None:
        """
        Load configuration from environment, files, or secret managers.
        """
        if getattr(self, '_loaded', False) and not force_reload:
            return
            
        if config_path is None:
            config_path = os.path.join(str(BASE_DIR), "config.json")
            
        if os.path.exists(config_path):
            try:
                with open(config_path, "r") as f:
                    data = json.load(f)
                    
                # Safely map JSON properties to instance attributes
                if "watchlist_symbols" in data: self.watchlist_symbols = data["watchlist_symbols"]
                if "timeframe" in data: self.timeframe = data["timeframe"]
                if "scan_interval" in data: self.scan_interval = data["scan_interval"]
                if "max_symbols" in data: self.max_symbols = data["max_symbols"]
                if "composite_decision_enabled" in data: self.composite_decision_enabled = data["composite_decision_enabled"]
                if "composite_activation_enabled" in data: self.composite_activation_enabled = data["composite_activation_enabled"]
                if "debug_mode" in data: self.debug_mode = data["debug_mode"]
                if "log_level" in data: self.log_level = data["log_level"]
                if "export_csv" in data: self.export_csv = data["export_csv"]
                if "export_excel" in data: self.export_excel = data["export_excel"]
                if "console_colors" in data: self.console_colors = data["console_colors"]
                if "data_provider" in data: self.data_provider = data["data_provider"]
                if "market_provider" in data: self.market_provider = data["market_provider"]
                if "dhan_client_id" in data: self.dhan_client_id = data["dhan_client_id"]
                if "dhan_access_token" in data: self.dhan_access_token = data["dhan_access_token"]
                if "dhan" in data and isinstance(data["dhan"], dict):
                    if "client_id" in data["dhan"]: self.dhan_client_id = str(data["dhan"]["client_id"])
                    if "access_token" in data["dhan"]: self.dhan_access_token = str(data["dhan"]["access_token"])
                
                # Paytm Money settings
                raw_paytm = data.get("paytm")
                if isinstance(raw_paytm, dict):
                    self.paytm.update(raw_paytm)

                # Resolve Paytm trading identity with strict precedence:
                # PAYTM_CLIENT_ID env var overrides local config file.
                explicit_client_id = (
                    raw_paytm.get("client_id") if isinstance(raw_paytm, dict) else None
                ) or data.get("paytm_client_id")

                resolved_client_id = self._resolve_paytm_client_id(explicit_client_id)
                self.paytm_client_id = resolved_client_id
                self.paytm["client_id"] = resolved_client_id

                # Paytm Live Quote Freshness Policy (Step PH4C-T2B2E4-P2-P1-R2 Collision Hardening)
                top_freshness = data.get("freshness_policy")
                nested_freshness = (
                    raw_paytm.get("freshness_policy")
                    if isinstance(raw_paytm, dict)
                    else None
                )

                if top_freshness is not None and nested_freshness is not None:
                    logger.warning(
                        "Duplicate Paytm freshness policy detected: both top-level 'freshness_policy' "
                        "and nested 'paytm.freshness_policy' are defined. Disabling policy (fail-closed)."
                    )
                    self._raw_paytm_freshness_policy = None
                elif top_freshness is not None:
                    self._raw_paytm_freshness_policy = top_freshness
                elif nested_freshness is not None:
                    self._raw_paytm_freshness_policy = nested_freshness
                else:
                    self._raw_paytm_freshness_policy = None
                if "telegram_alerts_enabled" in data: self.telegram_alerts_enabled = data["telegram_alerts_enabled"]
                if "telegram_bot_token" in data: self.telegram_bot_token = data["telegram_bot_token"]
                if "telegram_chat_id" in data: self.telegram_chat_id = data["telegram_chat_id"]
                if "capital" in data: self.capital = float(data["capital"])
                if "risk_pct" in data: self.risk_pct = float(data["risk_pct"])
                
                # Paper Trading
                if "paper_trading_starting_capital" in data: self.paper_trading_starting_capital = float(data["paper_trading_starting_capital"])
                if "paper_trading_max_open_positions" in data: self.paper_trading_max_open_positions = int(data["paper_trading_max_open_positions"])
                if "paper_trading_max_exposure_pct" in data: self.paper_trading_max_exposure_pct = float(data["paper_trading_max_exposure_pct"])
                if "paper_trading_max_risk_per_trade_pct" in data: self.paper_trading_max_risk_per_trade_pct = float(data["paper_trading_max_risk_per_trade_pct"])
                
                # Quality Gate Overrides
                if "min_confidence" in data: self.min_confidence = float(data["min_confidence"])
                if "min_overall_score" in data: self.min_overall_score = float(data["min_overall_score"])
                if "min_risk_reward" in data: self.min_risk_reward = float(data["min_risk_reward"])
                if "min_volume_ratio" in data: self.min_volume_ratio = float(data["min_volume_ratio"])
                if "min_liquidity" in data: self.min_liquidity = int(data["min_liquidity"])
                
                if "swing_signal_mode" in data: self.swing_signal_mode = str(data["swing_signal_mode"])
                if "min_directional_score" in data: self.min_directional_score = float(data["min_directional_score"])
                if "min_directional_confidence" in data: self.min_directional_confidence = float(data["min_directional_confidence"])
                
                self._loaded = True
                logger.info(f"Loaded configuration from {config_path}")
            except json.JSONDecodeError as e:
                logger.error(f"Config file '{config_path}' contains invalid JSON: {e}. Using default values.")
            except Exception as e:
                logger.error(f"Failed to load config file '{config_path}': {e}. Using default values.")
        
    def validate(self) -> bool:
        """
        Validate the loaded configuration.
        Reverts invalid values to sensible defaults and logs warnings.
        """
        valid_timeframes = ["1m", "5m", "15m", "30m", "1h", "1d", "1wk", "1mo"]
        valid_log_levels = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

        # Validate watchlist
        if not isinstance(self.watchlist_symbols, list) or not all(isinstance(s, str) for s in self.watchlist_symbols):
            logger.warning("Invalid 'watchlist_symbols'. Reverting to default top 10 NSE symbols.")
            self.watchlist_symbols = ["RELIANCE.NS", "HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", "INFY.NS", "TCS.NS", "LT.NS", "AXISBANK.NS", "ONGC.NS", "TATASTEEL.NS"]

        # Validate timeframe
        if not isinstance(self.timeframe, str) or self.timeframe not in valid_timeframes:
            logger.warning(f"Invalid timeframe '{self.timeframe}'. Reverting to '1d'.")
            self.timeframe = "1d"

        # Validate scan interval
        if not isinstance(self.scan_interval, int) or self.scan_interval <= 0:
            logger.warning(f"Invalid scan_interval '{self.scan_interval}'. Reverting to 60 seconds.")
            self.scan_interval = 60

        # Validate max symbols
        if not isinstance(self.max_symbols, int) or self.max_symbols <= 0:
            logger.warning(f"Invalid max_symbols '{self.max_symbols}'. Reverting to 50.")
            self.max_symbols = 50

        # Validate booleans
        if not isinstance(self.debug_mode, bool):
            logger.warning("Invalid debug_mode. Reverting to False.")
            self.debug_mode = False
            
        if not isinstance(self.export_csv, bool):
            logger.warning("Invalid export_csv. Reverting to False.")
            self.export_csv = False
            
        if not isinstance(self.export_excel, bool):
            logger.warning("Invalid export_excel. Reverting to False.")
            self.export_excel = False
            
        if not isinstance(self.console_colors, bool):
            logger.warning("Invalid console_colors. Reverting to True.")
            self.console_colors = True

        # Validate log level
        if not isinstance(self.log_level, str) or self.log_level not in valid_log_levels:
            logger.warning(f"Invalid log_level '{self.log_level}'. Reverting to 'INFO'.")
            self.log_level = "INFO"

        # Validate Paytm client ID (optional at app startup; sanitized if invalid/placeholder)
        if self.paytm.get("client_id") is not None:
            sanitized = self._sanitize_client_id(self.paytm.get("client_id"))
            if sanitized != self.paytm.get("client_id"):
                self.paytm["client_id"] = sanitized
                self.paytm_client_id = sanitized

        # Validate Paytm freshness policy if provided (fails closed without crashing startup)
        if self._raw_paytm_freshness_policy is not None:
            self.get_paytm_freshness_policy()
            
        return True

    @staticmethod
    def _sanitize_client_id(raw_val: Any) -> Optional[str]:
        """
        Validates and sanitizes a Paytm trading client_id value.
        Returns the trimmed string if valid, or None if unconfigured/invalid/placeholder.
        Rejects:
          - None, boolean, non-string/int types
          - Empty string or whitespace-only strings
          - Default/fallback tokens: 'PRIMARY', 'DEFAULT', 'NONE', 'NULL'
          - Obvious placeholders: 'YOUR_PAYTM_CLIENT_ID', 'YOUR_CLIENT_ID', etc.
        Does not enforce undocumented format constraints or regex.
        """
        if raw_val is None or isinstance(raw_val, bool):
            return None
        val_str = str(raw_val).strip()
        if not val_str:
            return None
        upper = val_str.upper()
        if upper in (
            "PRIMARY",
            "DEFAULT",
            "NONE",
            "NULL",
            "UNCONFIGURED",
            "N/A",
            "UNDEFINED",
        ):
            return None
        if (
            upper.startswith("YOUR_")
            or upper.startswith("MOCK")
            or upper in (
                "YOUR_PAYTM_CLIENT_ID",
                "YOUR_CLIENT_ID",
                "CHANGE_ME",
                "PLACEHOLDER",
            )
        ):
            return None
        return val_str

    def _resolve_paytm_client_id(self, explicit_val: Any = None) -> Optional[str]:
        """
        Resolves the Paytm trading client_id with strict precedence:
          1. Environment variable PAYTM_CLIENT_ID (overrides any file configuration).
          2. Explicitly configured paytm.client_id from config file if environment variable is absent.
        Returns validated, trimmed client_id, or None if unconfigured/invalid.
        Never mutates os.environ.
        """
        env_raw = os.environ.get("PAYTM_CLIENT_ID")
        if env_raw is not None:
            # Environment variable is present; it overrides file configuration.
            return self._sanitize_client_id(env_raw)

        # Environment variable is absent; check explicit config value
        if explicit_val is not None:
            return self._sanitize_client_id(explicit_val)

        return None

    def get_paytm_client_id(self) -> Optional[str]:
        """
        Returns the resolved Paytm trading client_id, or None if unconfigured.
        """
        return self.paytm.get("client_id") or self.paytm_client_id

    def is_paytm_client_id_configured(self) -> bool:
        """
        Returns True if a valid, non-placeholder Paytm client_id is configured.
        """
        cid = self.get_paytm_client_id()
        return self._sanitize_client_id(cid) is not None

    def get_angel_credentials(self) -> Dict[str, str]:
        """
        Retrieve Angel One credentials from environment variables with alias fallbacks.
        Precedence:
          - API Key: ANGEL_API_KEY
          - Client Code: ANGEL_CLIENT_CODE, fallback ANGEL_CLIENT_ID
          - Password / MPIN: ANGEL_PASSWORD, fallback ANGEL_MPIN, then ANGEL_PIN
          - TOTP Secret: ANGEL_TOTP_SECRET, fallback ANGEL_TOTP_KEY
        Returns normalized dictionary with empty strings for absent credentials.
        Never logs or stores sensitive credentials in persistent configuration.
        """
        if os.environ.get("PYTHON_DOTENV_DISABLED") != "1":
            try:
                from dotenv import load_dotenv
                env_file = os.path.join(str(BASE_DIR), ".env")
                if os.path.exists(env_file):
                    load_dotenv(env_file)
            except Exception:
                pass

        api_key = (os.environ.get("ANGEL_API_KEY") or "").strip()

        client_code = (
            os.environ.get("ANGEL_CLIENT_CODE")
            or os.environ.get("ANGEL_CLIENT_ID")
            or ""
        ).strip()

        password = (
            os.environ.get("ANGEL_PASSWORD")
            or os.environ.get("ANGEL_MPIN")
            or os.environ.get("ANGEL_PIN")
            or ""
        ).strip()

        totp_secret = (
            os.environ.get("ANGEL_TOTP_SECRET")
            or os.environ.get("ANGEL_TOTP_KEY")
            or ""
        ).strip()

        return {
            "api_key": api_key,
            "client_code": client_code,
            "password": password,
            "totp_secret": totp_secret,
        }

    # ── Paytm Freshness Policy Contract (Step PH4C-T2B2E4-P2-P1) ─────────────

    def get_paytm_freshness_policy(
        self, policy_override: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Retrieves the normalized, validated Paytm live quote freshness policy.

        Contract:
          - Missing policy block -> None
          - enabled=false -> None
          - Invalid/malformed policy -> None (with sanitized warning logs)
          - Master kill switch PAYTM_FRESHNESS_ENABLED=false -> None
          - Explicitly enabled and valid policy -> normalized Dict[str, Any]
        Never exposes secrets or credentials in logs.
        """
        target_policy = (
            policy_override
            if policy_override is not None
            else self._raw_paytm_freshness_policy
        )
        env_val = os.environ.get("PAYTM_FRESHNESS_ENABLED")
        return self._validate_paytm_freshness_policy(target_policy, env_override=env_val)

    @classmethod
    def _validate_paytm_freshness_policy(
        cls,
        raw_policy: Any,
        env_override: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Validates, sanitizes, and normalizes a candidate freshness policy block.
        Strict fail-closed contract: Any schema violation, illegal source, out-of-bounds
        threshold, or malformed setting returns None.
        """
        if raw_policy is None:
            return None

        if not isinstance(raw_policy, dict):
            logger.warning("Freshness policy validation failed: Root policy block must be a JSON object / dict.")
            return None

        # 1. Unknown top-level keys check
        unknown_top = set(raw_policy.keys()) - V1_TOP_LEVEL_ALLOWED_KEYS
        if unknown_top:
            logger.warning(
                f"Freshness policy validation failed: Unknown top-level property/properties {sorted(unknown_top)}. "
                f"Allowed properties: {sorted(V1_TOP_LEVEL_ALLOWED_KEYS)}"
            )
            return None

        # 2. Version check
        version = raw_policy.get("version", "1.0")
        if not isinstance(version, str) or version not in SUPPORTED_FRESHNESS_POLICY_VERSIONS:
            logger.warning(
                f"Freshness policy validation failed: Unsupported version '{version}'. "
                f"Supported versions: {sorted(SUPPORTED_FRESHNESS_POLICY_VERSIONS)}"
            )
            return None

        # 3. Enabled check
        enabled = raw_policy.get("enabled", False)
        if isinstance(enabled, bool) is False:
            logger.warning("Freshness policy validation failed: 'enabled' must be a boolean.")
            return None
        if not enabled:
            return None

        # 4. Default deny invariant
        default_deny = raw_policy.get("default_deny", True)
        if isinstance(default_deny, bool) is False or not default_deny:
            logger.warning("Freshness policy validation failed: 'default_deny' must be True in policy version 1.0.")
            return None

        # 5. Allowed sources validation
        allowed_sources = raw_policy.get("allowed_sources")
        if allowed_sources is None:
            allowed_sources = list(DEFAULT_PAYTM_FRESHNESS_POLICY["allowed_sources"])
        if not isinstance(allowed_sources, list) or not allowed_sources:
            logger.warning("Freshness policy validation failed: 'allowed_sources' must be a non-empty list.")
            return None
        if len(allowed_sources) != len(set(allowed_sources)):
            logger.warning("Freshness policy validation failed: 'allowed_sources' contains duplicate entries.")
            return None
        for src in allowed_sources:
            if not isinstance(src, str) or src not in V1_ALLOWED_SOURCES:
                logger.warning(
                    f"Freshness policy validation failed: Illegal source '{src}' in allowed_sources. "
                    f"Only {sorted(V1_ALLOWED_SOURCES)} allowed in policy version 1.0."
                )
                return None

        # 6. WebSocket section validation
        ws_conf = raw_policy.get("websocket")
        if ws_conf is None:
            ws_conf = dict(DEFAULT_PAYTM_FRESHNESS_POLICY["websocket"])
        elif not isinstance(ws_conf, dict):
            logger.warning("Freshness policy validation failed: 'websocket' configuration block must be a dict.")
            return None
        else:
            unknown_ws = set(ws_conf.keys()) - V1_WEBSOCKET_ALLOWED_KEYS
            if unknown_ws:
                logger.warning(
                    f"Freshness policy validation failed: Unknown websocket property/properties {sorted(unknown_ws)}. "
                    f"Allowed properties: {sorted(V1_WEBSOCKET_ALLOWED_KEYS)}"
                )
                return None

        # max_exchange_age_seconds
        max_exchange_age = ws_conf.get("max_exchange_age_seconds", 3.0)
        if isinstance(max_exchange_age, bool) or not isinstance(max_exchange_age, (int, float)):
            logger.warning("Freshness policy validation failed: 'max_exchange_age_seconds' must be a numeric float/int, not bool or non-numeric.")
            return None
        if not math.isfinite(max_exchange_age) or math.isnan(max_exchange_age):
            logger.warning("Freshness policy validation failed: 'max_exchange_age_seconds' must be finite.")
            return None
        if not (PROVISIONAL_MIN_THRESHOLD_SECONDS <= max_exchange_age <= PROVISIONAL_MAX_THRESHOLD_SECONDS):
            logger.warning(
                f"Freshness policy validation failed: 'max_exchange_age_seconds' ({max_exchange_age}) "
                f"outside provisional bounds [{PROVISIONAL_MIN_THRESHOLD_SECONDS}, {PROVISIONAL_MAX_THRESHOLD_SECONDS}]."
            )
            return None

        # max_observation_age_seconds
        max_obs_age = ws_conf.get("max_observation_age_seconds", 5.0)
        if isinstance(max_obs_age, bool) or not isinstance(max_obs_age, (int, float)):
            logger.warning("Freshness policy validation failed: 'max_observation_age_seconds' must be a numeric float/int, not bool or non-numeric.")
            return None
        if not math.isfinite(max_obs_age) or math.isnan(max_obs_age):
            logger.warning("Freshness policy validation failed: 'max_observation_age_seconds' must be finite.")
            return None
        if not (PROVISIONAL_MIN_THRESHOLD_SECONDS <= max_obs_age <= PROVISIONAL_MAX_THRESHOLD_SECONDS):
            logger.warning(
                f"Freshness policy validation failed: 'max_observation_age_seconds' ({max_obs_age}) "
                f"outside provisional bounds [{PROVISIONAL_MIN_THRESHOLD_SECONDS}, {PROVISIONAL_MAX_THRESHOLD_SECONDS}]."
            )
            return None

        # require_active_socket
        req_active = ws_conf.get("require_active_socket", True)
        if isinstance(req_active, bool) is False or not req_active:
            logger.warning("Freshness policy validation failed: 'require_active_socket' must be True.")
            return None

        # 7. REST section validation
        rest_conf = raw_policy.get("rest")
        if rest_conf is None:
            rest_conf = dict(DEFAULT_PAYTM_FRESHNESS_POLICY["rest"])
        elif not isinstance(rest_conf, dict):
            logger.warning("Freshness policy validation failed: 'rest' configuration block must be a dict.")
            return None
        else:
            unknown_rest = set(rest_conf.keys()) - V1_REST_ALLOWED_KEYS
            if unknown_rest:
                logger.warning(
                    f"Freshness policy validation failed: Unknown rest property/properties {sorted(unknown_rest)}. "
                    f"Allowed properties: {sorted(V1_REST_ALLOWED_KEYS)}"
                )
                return None

        rest_enabled = rest_conf.get("enabled", False)
        if isinstance(rest_enabled, bool) is False or rest_enabled:
            logger.warning("Freshness policy validation failed: 'rest.enabled' cannot be True in policy version 1.0.")
            return None

        rest_cache = rest_conf.get("allow_cache", False)
        if isinstance(rest_cache, bool) is False or rest_cache:
            logger.warning("Freshness policy validation failed: 'rest.allow_cache' cannot be True. Cached quotes are permanently excluded.")
            return None

        # 8. Audit section validation
        audit_conf = raw_policy.get("audit")
        if audit_conf is None:
            audit_conf = dict(DEFAULT_PAYTM_FRESHNESS_POLICY["audit"])
        elif not isinstance(audit_conf, dict):
            logger.warning("Freshness policy validation failed: 'audit' configuration block must be a dict.")
            return None
        else:
            unknown_audit = set(audit_conf.keys()) - V1_AUDIT_ALLOWED_KEYS
            if unknown_audit:
                logger.warning(
                    f"Freshness policy validation failed: Unknown audit property/properties {sorted(unknown_audit)}. "
                    f"Allowed properties: {sorted(V1_AUDIT_ALLOWED_KEYS)}"
                )
                return None

        if "log_evaluations" in audit_conf:
            log_eval = audit_conf["log_evaluations"]
            if isinstance(log_eval, bool) is False:
                logger.warning("Freshness policy validation failed: 'audit.log_evaluations' must be a boolean.")
                return None
        else:
            log_eval = DEFAULT_PAYTM_FRESHNESS_POLICY["audit"]["log_evaluations"]

        # 9. Environment Variable Kill Switch
        if env_override is not None:
            clean_env = env_override.strip().lower()
            if clean_env in ("0", "false", "no", "disabled", "off"):
                logger.info("PAYTM_FRESHNESS_ENABLED environment variable forced freshness policy disabled.")
                return None
            elif clean_env in ("1", "true", "yes", "enabled", "on"):
                # Permits activation if and only if config block itself enabled it
                pass
            else:
                logger.warning(f"Malformed PAYTM_FRESHNESS_ENABLED value '{env_override}'. Failing closed (disabled).")
                return None

        # 10. Return Normalized Defensive Dictionary
        return {
            "version": version,
            "enabled": True,
            "default_deny": True,
            "allowed_sources": list(allowed_sources),
            "websocket": {
                "max_exchange_age_seconds": float(max_exchange_age),
                "max_observation_age_seconds": float(max_obs_age),
                "require_active_socket": True,
            },
            "rest": {
                "enabled": False,
                "allow_cache": False,
            },
            "audit": {
                "log_evaluations": bool(log_eval),
            },
        }

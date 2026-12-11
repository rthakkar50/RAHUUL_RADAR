import os
import json
import logging
import time
import math
import requests
from typing import List, Optional, Dict, Any
from datetime import datetime, timezone
from dataclasses import dataclass
from ..base.base_broker import BaseBroker
from ..models.order import Order, Position, Funds, OrderType, OrderStatus
from market.paytm_provider import PaytmMoneyProvider
from market.paytm_websocket import PaytmLiveBroadcast
from ..utils.exceptions import (
    BrokerException,
    BrokerAuthError,
    TokenExpiredError,
    OrderPlacementError,
    NetworkTimeoutError,
    InsufficientFundsError,
    MarketClosedError,
    InvalidSymbolError,
    ExchangeError
)

logger = logging.getLogger("PaytmBroker")


class _PaytmPosition(Position):
    """Position subclass preserving None-safe total_pnl when market price is unavailable."""

    @property
    def total_pnl(self) -> Optional[float]:
        if self.realized_pnl is None or self.unrealized_pnl is None:
            return None
        return self.realized_pnl + self.unrealized_pnl


@dataclass(frozen=True)
class BrokerQuote:
    """
    Immutable broker-level quote contract representing market data provenance,
    observation timestamps, staleness calculations, and verification gate status.
    """
    price: float
    source: str
    timestamp: Optional[datetime]
    is_stale: bool
    staleness_seconds: Optional[float]
    is_live_verified: bool
    reason: Optional[str] = None

class PaytmBroker(BaseBroker):
    """
    Official Primary Broker Implementation for RAHUUL RADAR targeting Paytm Money Open APIs.
    Strict production stability implementation: No fake order success IDs, no simulated mode fallbacks on auth error.
    """
    
    BASE_URL_ACCOUNTS = "https://developer.paytmmoney.com/accounts/v1"
    BASE_URL_ORDERS = "https://developer.paytmmoney.com/orders/v1"
    BASE_URL_HOLDINGS = "https://developer.paytmmoney.com/holdings/v1"
    BASE_URL_POSITIONS = "https://developer.paytmmoney.com/positions/v1"
    BASE_URL_DATA = "https://developer.paytmmoney.com/data/v1"
    supports_live_holdings: bool = True
    supports_live_funds: bool = True

    def __init__(self, config: Optional[Any] = None):
        self.logger = logging.getLogger(self.__class__.__name__)
        self.is_connected = False
        
        # Access Token Management
        self.api_key = os.environ.get("PAYTM_API_KEY", None)
        self.api_secret = os.environ.get("PAYTM_API_SECRET", None)
        self.access_token = os.environ.get("PAYTM_ACCESS_TOKEN", None)
        self.public_access_token = os.environ.get("PAYTM_PUBLIC_ACCESS_TOKEN", None)
        self.read_access_token = os.environ.get("PAYTM_READ_ACCESS_TOKEN", None)
        self.request_token = os.environ.get("PAYTM_REQUEST_TOKEN", None)
        self.token_expiry = None
        
        self._load_credentials_from_config()

        if not self.api_key or not self.api_secret:
            raise ValueError("PaytmBroker initialization error: Missing required credentials (PAYTM_API_KEY and PAYTM_API_SECRET). Never silently use placeholder credentials.")
        
        # Bridge to verified Live WebSocket Feed and Historical Data engine
        self._data_provider = PaytmMoneyProvider()
        self._ws_broadcast = PaytmLiveBroadcast.get_instance()
        self._headers: Dict[str, str] = {}
        self._freshness_policy: Optional[Dict[str, Any]] = self._resolve_freshness_policy(config)

        # Expected Paytm Trading Client ID resolved strictly from AppConfig contract
        self.expected_client_id: Optional[str] = self._resolve_expected_client_id(config)

    def _load_credentials_from_config(self):
        try:
            config_path = os.path.join(os.getcwd(), "config.json")
            if os.path.exists(config_path):
                with open(config_path, "r") as f:
                    config_data = json.load(f)
                    if not isinstance(config_data, dict):
                        return
                    paytm_block = config_data.get("paytm")
                    if not isinstance(paytm_block, dict):
                        paytm_block = {}
                    if not self.api_key:
                        self.api_key = paytm_block.get("api_key") or config_data.get("paytm_api_key") or ""
                    if not self.api_secret:
                        self.api_secret = (
                            paytm_block.get("api_secret_key")
                            or paytm_block.get("api_secret")
                            or config_data.get("paytm_api_secret")
                            or ""
                        )
                    if not self.access_token:
                        self.access_token = paytm_block.get("access_token") or config_data.get("paytm_access_token") or ""
                    if not self.public_access_token:
                        self.public_access_token = paytm_block.get("public_access_token") or config_data.get("paytm_public_access_token") or ""
                    if not self.read_access_token:
                        self.read_access_token = paytm_block.get("read_access_token") or config_data.get("paytm_read_access_token") or ""
                    if not getattr(self, "request_token", None):
                        self.request_token = paytm_block.get("request_token") or config_data.get("paytm_request_token") or ""
                    if getattr(self, "token_expiry", None) is None:
                        self.token_expiry = paytm_block.get("token_expiry") if "token_expiry" in paytm_block else config_data.get("paytm_token_expiry")
        except Exception as e:
            self.logger.warning(f"Failed to load Paytm credentials from config.json: {e}")

    @classmethod
    def _sanitize_expected_client_id(cls, raw_val: Any) -> Optional[str]:
        """
        Sanitizes and validates an expected Paytm trading client ID.
        Rejects None, booleans, empty/whitespace strings, internal default labels
        ('PRIMARY', 'DEFAULT', etc.), and placeholders ('YOUR_*', 'MOCK*', etc.).
        Never substitutes 'PRIMARY' for client ID.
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

    def _resolve_expected_client_id(self, config: Optional[Any] = None) -> Optional[str]:
        """
        Resolves expected Paytm trading client ID strictly through the AppConfig contract.
        Never infers identity from JWT, API keys, user_id, or get_profile().
        Never substitutes PRIMARY for client ID.
        """
        if config is not None:
            if hasattr(config, "get_paytm_client_id") and callable(config.get_paytm_client_id):
                return self._sanitize_expected_client_id(config.get_paytm_client_id())
            if hasattr(config, "paytm_client_id"):
                return self._sanitize_expected_client_id(config.paytm_client_id)
            if isinstance(config, dict):
                val = (
                    config.get("client_id")
                    or config.get("paytm_client_id")
                    or (config.get("paytm") or {}).get("client_id")
                )
                return self._sanitize_expected_client_id(val)

        try:
            from config.config import AppConfig
            app_cfg = AppConfig()
            app_cfg.load()
            return self._sanitize_expected_client_id(app_cfg.get_paytm_client_id())
        except Exception as e:
            self.logger.warning(f"Unable to resolve expected Paytm client ID from AppConfig: {e}")
            return None

    def _resolve_freshness_policy(self, config: Optional[Any] = None) -> Optional[Dict[str, Any]]:
        """
        Resolves Paytm market data freshness policy strictly through the AppConfig contract.
        If config is passed directly, checks for get_paytm_freshness_policy(), paytm_freshness_policy attribute,
        or validates candidate policy dict via AppConfig._validate_paytm_freshness_policy.
        Otherwise loads AppConfig and returns get_paytm_freshness_policy().
        Fails closed (returns None) on any error, missing config, collision, or invalid schema.
        Respects PAYTM_FRESHNESS_ENABLED kill-switch across all resolution paths.
        """
        env_val = os.environ.get("PAYTM_FRESHNESS_ENABLED")

        if config is not None:
            if hasattr(config, "get_paytm_freshness_policy") and callable(config.get_paytm_freshness_policy):
                try:
                    raw_pol = config.get_paytm_freshness_policy()
                    if raw_pol is None:
                        return None
                    from config.config import AppConfig
                    return AppConfig._validate_paytm_freshness_policy(raw_pol, env_override=env_val)
                except Exception as e:
                    self.logger.warning(f"Error calling get_paytm_freshness_policy on injected config: {e}")
                    return None
            if hasattr(config, "paytm_freshness_policy"):
                val = getattr(config, "paytm_freshness_policy")
                if isinstance(val, dict):
                    try:
                        from config.config import AppConfig
                        return AppConfig._validate_paytm_freshness_policy(val, env_override=env_val)
                    except Exception as e:
                        self.logger.warning(f"Error validating paytm_freshness_policy attribute: {e}")
                        return None
                return None
            if isinstance(config, dict):
                top_freshness = config.get("freshness_policy")
                nested_freshness = (
                    config["paytm"].get("freshness_policy")
                    if isinstance(config.get("paytm"), dict)
                    else None
                )
                if top_freshness is not None and nested_freshness is not None:
                    self.logger.warning(
                        "Duplicate Paytm freshness policy detected in injected dictionary: both top-level 'freshness_policy' "
                        "and nested 'paytm.freshness_policy' are defined. Disabling policy (fail-closed)."
                    )
                    return None
                target_policy = top_freshness if top_freshness is not None else nested_freshness
                if target_policy is not None:
                    try:
                        from config.config import AppConfig
                        return AppConfig._validate_paytm_freshness_policy(target_policy, env_override=env_val)
                    except Exception as e:
                        self.logger.warning(f"Error validating injected freshness policy dict: {e}")
                        return None
                return None

        try:
            from config.config import AppConfig
            app_cfg = AppConfig()
            app_cfg.load()
            return app_cfg.get_paytm_freshness_policy()
        except Exception as e:
            self.logger.warning(f"Unable to resolve Paytm freshness policy from AppConfig: {e}")
            return None

    def _update_headers(self):
        token = self.access_token or self.read_access_token
        if not token:
            self._headers = {}
            return
        self._headers = {
            "x-jwt-token": token,
            "Content-Type": "application/json"
        }

    # Explicit, verified normalized status token allowlists
    # Every token is substantiated by authoritative Paytm Money Open API documentation
    # or existing repository fixtures. Unsubstantiated aliases are excluded and map to UNKNOWN.
    _STATUS_TRIGGER_PENDING = frozenset({
        "TRIGGER_PENDING",
        "TRIGGERED_PENDING",
        "TRIG_PENDING",
    })

    _STATUS_PARTIALLY_FILLED = frozenset({
        "PARTIALLY_FILLED",
        "PARTIAL_FILLED",
        "PART_FILLED",
        "PARTIALLY_EXECUTED",
        "PARTIAL_EXECUTED",
        "PART_EXECUTED",
    })

    _STATUS_COMPLETE = frozenset({
        "COMPLETE",
        "COMPLETED",
        "EXECUTED",
    })

    _STATUS_CANCELLED = frozenset({
        "CANCELLED",
        "CANCELED",
        "ORDER_CANCELLED",
        "USER_CANCELLED",
        "SYSTEM_CANCELLED",
    })

    _STATUS_REJECTED = frozenset({
        "REJECTED",
        "REJECT",
        "FAILED",
        "RMS_REJECTED",
        "ORDER_REJECTED",
    })

    _STATUS_OPEN = frozenset({
        "OPEN",
        "ORDER_OPEN",
    })

    _STATUS_PENDING = frozenset({
        "PENDING",
        "SUBMITTED",
        "ORDER_PENDING",
    })

    # Verified Paytm Money Open API response fields for production extraction
    _FIELD_FILLED_QTY = ("traded_qty",)
    _FIELD_PENDING_QTY = ("remaining_quantity",)
    _FIELD_AVG_PRICE = ("avg_traded_price",)

    @staticmethod
    def _safe_parse_int(val: Any) -> Optional[int]:
        """
        Strict integer extraction:
        - Rejects booleans, None, NaN, and infinity.
        - Rejects fractional values rather than truncating (e.g. 25.9 -> None).
        - Rejects negative values (e.g. -5 -> None).
        - Preserves valid integer values (e.g. 25, "25", 25.0, "25.0" -> 25).
        - Preserves numeric zero (0, "0", 0.0, "0.0" -> 0).
        """
        if val is None or isinstance(val, bool):
            return None
        try:
            if isinstance(val, int):
                if val < 0:
                    return None
                return val
            if isinstance(val, float):
                if math.isnan(val) or math.isinf(val):
                    return None
                if not val.is_integer():
                    return None
                int_val = int(val)
                if int_val < 0:
                    return None
                return int_val
            val_str = str(val).strip()
            if not val_str:
                return None
            parsed_float = float(val_str)
            if math.isnan(parsed_float) or math.isinf(parsed_float):
                return None
            if not parsed_float.is_integer():
                return None
            int_val = int(parsed_float)
            if int_val < 0:
                return None
            return int_val
        except (ValueError, TypeError, OverflowError):
            return None

    @staticmethod
    def _safe_parse_float(val: Any) -> Optional[float]:
        """
        Strict positive/zero float extraction:
        - Rejects booleans, None, NaN, and infinity.
        - Rejects negative prices.
        - Preserves valid numeric floats and zero (0.0).
        """
        if val is None or isinstance(val, bool):
            return None
        try:
            if isinstance(val, (int, float)):
                if math.isnan(val) or math.isinf(val):
                    return None
                f_val = float(val)
                if f_val < 0:
                    return None
                return f_val
            val_str = str(val).strip()
            if not val_str:
                return None
            parsed_float = float(val_str)
            if math.isnan(parsed_float) or math.isinf(parsed_float):
                return None
            if parsed_float < 0:
                return None
            return parsed_float
        except (ValueError, TypeError, OverflowError):
            return None

    @classmethod
    def _extract_optional_int(cls, item: Dict[str, Any], keys: tuple) -> Optional[int]:
        """
        Extract optional int from item following explicit alias precedence.
        If an earlier alias is missing, None, or unparseable, falls through to the next alias.
        The first valid alias in precedence order is returned.
        """
        if not isinstance(item, dict):
            return None
        for k in keys:
            if k in item and item[k] is not None:
                parsed = cls._safe_parse_int(item[k])
                if parsed is not None:
                    return parsed
        return None

    @classmethod
    def _extract_optional_float(cls, item: Dict[str, Any], keys: tuple) -> Optional[float]:
        """
        Extract optional float from item following explicit alias precedence.
        If an earlier alias is missing, None, or unparseable, falls through to the next alias.
        The first valid alias in precedence order is returned.
        """
        if not isinstance(item, dict):
            return None
        for k in keys:
            if k in item and item[k] is not None:
                parsed = cls._safe_parse_float(item[k])
                if parsed is not None:
                    return parsed
        return None

    @classmethod
    def _parse_order_type(cls, raw_ot: Any) -> Optional[OrderType]:
        """
        Parses explicit order type from verified Paytm order response field.
        Rejects booleans, None, empty strings, and unrecognized order types.
        Never fabricates OrderType.MARKET for missing or invalid order types.
        """
        if raw_ot is None or isinstance(raw_ot, bool):
            return None
        if isinstance(raw_ot, OrderType):
            return raw_ot
        st = str(raw_ot).strip().upper().replace(" ", "_").replace("-", "_")
        ot_map = {
            "MARKET": OrderType.MARKET,
            "LIMIT": OrderType.LIMIT,
            "LMT": OrderType.LIMIT,
            "SL": OrderType.STOP_LOSS,
            "STOP_LOSS": OrderType.STOP_LOSS,
            "SLM": OrderType.STOP_LOSS_MARKET,
            "SL_M": OrderType.STOP_LOSS_MARKET,
            "STOP_LOSS_MARKET": OrderType.STOP_LOSS_MARKET,
        }
        return ot_map.get(st)

    @staticmethod
    def _parse_txn_type(raw_val: Any) -> Optional[str]:
        """
        Parses and strictly normalizes transaction side from broker response.
        - Accepts: 'BUY'/'Buy' -> 'BUY', 'SELL'/'Sell' -> 'SELL' (case-insensitive after trim).
        - Rejects: None, empty/whitespace strings, booleans, non-strings, shorthand ('B', 'S'),
          and unrecognized values -> returns None.
        - Never defaults to 'BUY' or 'SELL'.
        """
        if raw_val is None or isinstance(raw_val, bool):
            return None
        if not isinstance(raw_val, str):
            return None
        trimmed = raw_val.strip().upper()
        if trimmed == "BUY":
            return "BUY"
        if trimmed == "SELL":
            return "SELL"
        return None

    def _parse_order_status(self, raw_status: Any) -> OrderStatus:
        if raw_status is None:
            return OrderStatus.UNKNOWN
        if isinstance(raw_status, OrderStatus):
            return raw_status
        if not isinstance(raw_status, str):
            raw_status = str(raw_status)
        st_raw = raw_status.strip()
        if not st_raw:
            return OrderStatus.UNKNOWN

        # Normalize casing and separators safely (spaces, hyphens, slashes -> underscores)
        st_norm = st_raw.upper().replace(" ", "_").replace("-", "_").replace("/", "_")
        while "__" in st_norm:
            st_norm = st_norm.replace("__", "_")

        # Explicit allowlist token matching in strict precedence order
        # 1. Explicit PARTIALLY_FILLED tokens
        if st_norm in self._STATUS_PARTIALLY_FILLED:
            return OrderStatus.PARTIALLY_FILLED

        # 2. Explicit TRIGGER_PENDING tokens
        if st_norm in self._STATUS_TRIGGER_PENDING:
            return OrderStatus.TRIGGER_PENDING

        # 3. Explicit COMPLETE / EXECUTED tokens (Strict equality only, no broad prefix matching)
        if st_norm in self._STATUS_COMPLETE:
            return OrderStatus.COMPLETE

        # 4. Explicit CANCELLED tokens (A cancellation request or in-progress is NEVER CANCELLED)
        if st_norm in self._STATUS_CANCELLED:
            return OrderStatus.CANCELLED

        # 5. Explicit REJECTED / FAILED tokens
        if st_norm in self._STATUS_REJECTED:
            return OrderStatus.REJECTED

        # 6. Explicit OPEN tokens
        if st_norm in self._STATUS_OPEN:
            return OrderStatus.OPEN

        # 7. Explicit generic PENDING / SUBMITTED tokens
        if st_norm in self._STATUS_PENDING:
            return OrderStatus.PENDING

        # 8. All other tokens (including transition states like EXECUTING, CANCEL_REQUESTED,
        #    MODIFY_PENDING, CANCEL_PENDING, etc.) safely map to UNKNOWN
        return OrderStatus.UNKNOWN

    def _raise_parsed_order_error(self, err_msg: str, status_code: int = 400):
        err_lower = err_msg.lower()
        if "insufficient" in err_lower or "margin" in err_lower or "balance" in err_lower or "fund" in err_lower:
            raise InsufficientFundsError(f"Paytm Order Rejected [Insufficient Funds]: {err_msg}")
        elif "market closed" in err_lower or "outside market" in err_lower or "offline" in err_lower or "hours" in err_lower or "closed" in err_lower:
            raise MarketClosedError(f"Paytm Order Rejected [Market Closed]: {err_msg}")
        elif "invalid symbol" in err_lower or "security_id" in err_lower or "instrument" in err_lower or "invalid security" in err_lower:
            raise InvalidSymbolError(f"Paytm Order Rejected [Invalid Symbol]: {err_msg}")
        elif "exchange" in err_lower or "segment" in err_lower or "rms" in err_lower:
            raise ExchangeError(f"Paytm Order Rejected [Exchange Error]: {err_msg}")
        else:
            raise OrderPlacementError(f"Paytm Order Rejected (HTTP {status_code}): {err_msg}")

    # -------------------------------------------------------------------------
    # 1 & 2. Authentication & Access Token Management
    # -------------------------------------------------------------------------
    def connect(self) -> bool:
        self._update_headers()
        if not self.access_token and not self.read_access_token:
            self.is_connected = False
            raise BrokerAuthError("Paytm Money connection failed: Missing valid access token. Re-authentication required.")
        
        try:
            profile = self.get_profile()
            if profile and profile.get("status") != "error":
                self.is_connected = True
                self.logger.info("Successfully connected to Paytm Money Institutional Open API.")
                return True
            else:
                self.is_connected = False
                raise BrokerAuthError("Paytm Money profile returned error status. Re-authentication required.")
        except (TokenExpiredError, BrokerAuthError) as e:
            self.is_connected = False
            self.logger.error(f"Paytm Money token invalid or expired: {e}")
            raise e
        except Exception as e:
            self.is_connected = False
            self.logger.error(f"Paytm Money connection failed: {e}")
            raise BrokerAuthError(f"Paytm Money connection failed: {e}")

    def disconnect(self):
        self.is_connected = False
        if self._ws_broadcast:
            self._ws_broadcast.disconnect()
        self.logger.info("Disconnected from Paytm Money API session.")

    def login(self, credentials: dict) -> bool:
        """
        Exchanges request_token for Paytm Money access tokens.
        Never defaults to fake/simulated tokens.
        """
        request_token = credentials.get("request_token")
        if not request_token:
            raise BrokerAuthError("Paytm Money login requires a valid OAuth request_token.")
        
        url = "https://developer.paytmmoney.com/accounts/v2/gettoken"
        payload = {
            "api_key": self.api_key,
            "api_secret_key": self.api_secret,
            "request_token": request_token,
        }

        try:
            res = requests.post(url, json=payload, timeout=5)
            if res.status_code == 200:
                data = res.json()
                token_data = data.get("data", data)
                self.access_token = token_data.get("access_token")
                self.public_access_token = token_data.get("public_access_token")
                self.read_access_token = token_data.get("read_access_token")
                if not self.access_token:
                    self.is_connected = False
                    raise BrokerAuthError("Paytm Money token exchange returned empty access token.")
            else:
                self.is_connected = False
                raise BrokerAuthError(f"Paytm Money token exchange failed with HTTP {res.status_code}.")
        except requests.exceptions.Timeout:
            self.is_connected = False
            raise NetworkTimeoutError("Paytm Money token exchange request timed out.")
        except (BrokerAuthError, NetworkTimeoutError):
            raise
        except Exception as e:
            self.is_connected = False
            raise BrokerAuthError(f"Paytm Money token exchange failed ({type(e).__name__}).")

        return self.connect()

    def logout(self) -> bool:
        self.disconnect()
        self.access_token = None
        self.public_access_token = None
        self.read_access_token = None
        return True

    def refresh_token(self) -> bool:
        """
        Validates current token session. If token is expired, raises TokenExpiredError to force re-authentication.
        """
        if not self.access_token and not self.read_access_token:
            self.is_connected = False
            raise TokenExpiredError("Paytm access token is missing. Please re-authenticate.")
        
        try:
            self.get_profile()
            return True
        except TokenExpiredError as e:
            self.is_connected = False
            raise e
        except Exception as e:
            self.is_connected = False
            raise TokenExpiredError(f"Paytm token validation failed: {e}")

    def auto_refresh_token(self, max_retries: int = 3) -> bool:
        """
        Sprint M6: Automatic Paytm access token refresh before expiry.
        Retries up to max_retries times. Never exposes raw tokens in logs or output.
        """
        for attempt in range(1, max_retries + 1):
            try:
                res = self.refresh_token()
                if res:
                    if self._ws_broadcast and self._ws_broadcast.is_connected:
                        self._ws_broadcast.reconnect()
                    self.logger.info(f"Automatic Paytm token refresh succeeded on attempt {attempt}/{max_retries}.")
                    return True
            except Exception as e:
                self.logger.warning(f"Auto token refresh attempt {attempt}/{max_retries} failed: {e}")
                if attempt < max_retries:
                    time.sleep(1 * attempt)
        self.logger.error(f"Automatic Paytm token refresh failed after {max_retries} retries.")
        return False

    # -------------------------------------------------------------------------
    # 3 & 4. WebSocket Live Feed & Historical Data
    # -------------------------------------------------------------------------
    def get_historical_data(self, symbol: str, timeframe: str, start_date: str, end_date: str):
        return self._data_provider.fetch_historical_data(symbol, start_date, end_date, interval="1d")

    def subscribe_live_feed(self, symbols: List[str]):
        if not self.is_connected:
            raise BrokerAuthError("Cannot subscribe WebSocket feed: Paytm broker is disconnected.")
        for symbol in symbols:
            self._ws_broadcast.subscribe(symbol)

    # -------------------------------------------------------------------------
    # 5, 6 & 7. Profile, Funds & Margin
    # -------------------------------------------------------------------------
    def get_profile(self) -> dict:
        url = f"{self.BASE_URL_ACCOUNTS}/user/details"
        self._update_headers()
        if not self._headers.get("x-jwt-token"):
            raise TokenExpiredError("Paytm session token missing. Re-authentication required.")

        try:
            res = requests.get(url, headers=self._headers, timeout=5)
            if res.status_code == 401:
                self.is_connected = False
                raise TokenExpiredError("Paytm session token expired (HTTP 401). Trading stopped.")
            elif res.status_code == 200:
                return res.json()
            else:
                raise BrokerAuthError(f"Failed to fetch Paytm profile: HTTP {res.status_code} - {res.text}")
        except requests.exceptions.Timeout:
            raise NetworkTimeoutError("Paytm profile request timed out.")

    @staticmethod
    def _parse_optional_finite_float(raw_val: Any, field_name: str = "value") -> Optional[float]:
        if raw_val is None:
            return None
        if isinstance(raw_val, bool):
            raise BrokerException(f"Malformed Paytm funds field '{field_name}': boolean not allowed.")
        try:
            val = float(raw_val)
        except (TypeError, ValueError) as e:
            raise BrokerException(f"Malformed Paytm funds field '{field_name}': non-numeric value.") from e
        if not math.isfinite(val):
            return None
        return val

    @staticmethod
    def _extract_broker_timestamp(*sources: Any) -> tuple[Optional[str], Optional[str]]:
        for src in sources:
            if not isinstance(src, dict):
                continue
            for key in ("timestamp", "as_of", "updated_at", "last_updated", "server_time", "ts"):
                val = src.get(key)
                if val is not None and not isinstance(val, bool) and str(val).strip():
                    return str(val).strip(), key
        return None, None

    def get_funds(self) -> Funds:
        if not self.is_connected:
            raise BrokerAuthError("Cannot fetch funds: Not connected to Paytm Money.")

        url = f"{self.BASE_URL_ACCOUNTS}/funds/summary"
        try:
            res = requests.get(url, headers=self._headers, timeout=5)
            retrieved_at = datetime.now(timezone.utc).isoformat()
            if res.status_code == 401:
                self.is_connected = False
                raise TokenExpiredError("Paytm session token expired (HTTP 401).")
            elif res.status_code == 200:
                body = res.json() if res.content else {}
                if not isinstance(body, dict):
                    raise BrokerException("Paytm funds response must be a JSON object.")
                data = body.get("data")
                if not isinstance(data, dict):
                    raise BrokerException("Paytm funds response missing required 'data' object.")

                nested_summary = data.get("funds_summary")
                if isinstance(nested_summary, dict):
                    funds_src = nested_summary
                    field_prefix = "data.funds_summary."
                else:
                    funds_src = data
                    field_prefix = "data."

                avail = self._parse_optional_finite_float(funds_src.get("available_balance"), "available_balance")
                used = self._parse_optional_finite_float(funds_src.get("used_margin"), "used_margin")
                total_capital = self._parse_optional_finite_float(funds_src.get("total_capital"), "total_capital")
                collateral = self._parse_optional_finite_float(funds_src.get("collateral"), "collateral")

                sdk_field_names = (
                    "adhoc_limit",
                    "funds_added",
                    "opening_balance",
                    "trade_balance",
                    "utilised_amount",
                    "withdrawal_balance",
                    "collaterals",
                )
                funds_summary_parsed: Dict[str, Optional[float]] = {
                    fname: self._parse_optional_finite_float(funds_src.get(fname), fname)
                    for fname in sdk_field_names
                }

                broker_ts, broker_ts_key = self._extract_broker_timestamp(funds_src, data, body)

                if avail is not None and used is not None and total_capital is not None:
                    availability = "COMPLETE"
                elif isinstance(nested_summary, dict) and all(v is not None for v in funds_summary_parsed.values()):
                    availability = "COMPLETE"
                elif any(v is not None for v in (avail, used, total_capital, collateral)) or any(
                    v is not None for v in funds_summary_parsed.values()
                ):
                    availability = "PARTIAL"
                else:
                    availability = "UNAVAILABLE"

                funds_obj = Funds(
                    available_margin=avail,
                    used_margin=used,
                    available_cash=avail,
                    collateral=collateral,
                )
                setattr(funds_obj, "total_capital", total_capital)
                setattr(funds_obj, "funds_summary", funds_summary_parsed)
                for fname, fval in funds_summary_parsed.items():
                    setattr(funds_obj, fname, fval)
                setattr(funds_obj, "retrieved_at", retrieved_at)
                setattr(funds_obj, "broker_timestamp", broker_ts)
                setattr(funds_obj, "data_availability", availability)
                setattr(
                    funds_obj,
                    "account_id",
                    f"PAYTM:{self.expected_client_id}" if self.expected_client_id else None,
                )
                provenance: Dict[str, Any] = {
                    "source": "paytm_funds_summary_api",
                    "available_cash_field": f"{field_prefix}available_balance" if avail is not None else None,
                    "used_margin_field": f"{field_prefix}used_margin" if used is not None else None,
                    "total_capital_field": f"{field_prefix}total_capital" if total_capital is not None else None,
                    "collateral_field": f"{field_prefix}collateral" if collateral is not None else None,
                    "broker_timestamp_field": broker_ts_key,
                    "retrieved_at_source": "local_retrieval_clock",
                }
                for fname, fval in funds_summary_parsed.items():
                    if fval is not None:
                        provenance[f"{fname}_field"] = f"{field_prefix}{fname}"
                setattr(funds_obj, "provenance", provenance)
                return funds_obj
            else:
                raise BrokerException(f"Failed to fetch Paytm funds: HTTP {res.status_code} - {res.text}")
        except requests.exceptions.Timeout:
            raise NetworkTimeoutError("Paytm funds request timed out.")

    def get_margin(self, symbol: str) -> float:
        ltp = self.get_ltp(symbol)
        if ltp <= 0:
            raise InvalidSymbolError(f"Cannot calculate margin for invalid symbol or zero LTP: {symbol}")
        return ltp * 0.20  # Standard 5x intraday margin

    # -------------------------------------------------------------------------
    # 8, 9 & 10. Portfolio: Holdings, Positions, Order Book & Trade Book
    # -------------------------------------------------------------------------
    def get_holdings(self) -> List[Position]:
        if not self.is_connected:
            raise BrokerAuthError("Cannot fetch holdings: Not connected to Paytm Money.")

        url = f"{self.BASE_URL_HOLDINGS}/get-user-holdings-data"
        headers_snapshot = dict(self._headers)
        try:
            res = requests.get(url, headers=headers_snapshot, timeout=5)
            if res.status_code == 401:
                self.is_connected = False
                raise TokenExpiredError("Paytm session token expired (HTTP 401).")
            if res.status_code != 200:
                raise BrokerException(f"Failed to fetch Paytm holdings: HTTP {res.status_code} - {res.text}")

            try:
                body = res.json() if res.content else None
            except Exception as e:
                raise BrokerException(f"Invalid JSON from Paytm holdings: {e}") from e

            if not isinstance(body, dict) or "data" not in body or body["data"] is None:
                raise BrokerException("Paytm holdings response missing required 'data' field.")

            raw_data = body["data"]
            if isinstance(raw_data, dict):
                if "results" not in raw_data or not isinstance(raw_data["results"], list):
                    raise BrokerException("Paytm holdings 'data.results' must be a list.")
                data = raw_data["results"]
                top_broker_ts, top_broker_ts_key = self._extract_broker_timestamp(raw_data, body)
            elif isinstance(raw_data, list):
                data = raw_data
                top_broker_ts, top_broker_ts_key = self._extract_broker_timestamp(body)
            else:
                raise BrokerException("Paytm holdings 'data' must be a dict with 'results' or a list.")

            retrieved_at = datetime.now(timezone.utc).isoformat()
            account_id = f"PAYTM:{self.expected_client_id}" if self.expected_client_id else None

            positions: List[Position] = []
            for item in data:
                if not isinstance(item, dict):
                    raise BrokerException(f"Malformed Paytm holding entry: expected dict, got {type(item).__name__}.")
                symbol = str(
                    item.get("symbol")
                    or item.get("nse_symbol")
                    or item.get("bse_symbol")
                    or item.get("security_id")
                    or ""
                ).strip()
                if not symbol:
                    raise BrokerException("Malformed Paytm holding entry: missing symbol.")

                raw_qty = item.get("quantity") if "quantity" in item else item.get("qty")
                if raw_qty is None or isinstance(raw_qty, bool):
                    raise BrokerException(f"Malformed Paytm holding entry for '{symbol}': invalid quantity.")
                try:
                    qty = int(raw_qty)
                except (TypeError, ValueError) as e:
                    raise BrokerException(f"Malformed Paytm holding entry for '{symbol}': invalid quantity.") from e

                if "cost_price" in item:
                    avg_field = "cost_price"
                    avg_p = self._parse_optional_finite_float(item.get("cost_price"), "cost_price")
                elif "avg_price" in item:
                    avg_field = "avg_price"
                    avg_p = self._parse_optional_finite_float(item.get("avg_price"), "avg_price")
                else:
                    avg_field = None
                    avg_p = None

                if "last_traded_price" in item:
                    ltp_field = "last_traded_price"
                    curr_p = self._parse_optional_finite_float(item.get("last_traded_price"), "last_traded_price")
                elif "current_price" in item:
                    ltp_field = "current_price"
                    curr_p = self._parse_optional_finite_float(item.get("current_price"), "current_price")
                elif "ltp" in item:
                    ltp_field = "ltp"
                    curr_p = self._parse_optional_finite_float(item.get("ltp"), "ltp")
                else:
                    ltp_field = None
                    curr_p = None

                price_available = curr_p is not None
                unreal: Optional[float] = (
                    (curr_p - avg_p) * qty if (price_available and avg_p is not None) else None
                )
                item_broker_ts, item_broker_ts_key = self._extract_broker_timestamp(item)
                broker_ts = item_broker_ts if item_broker_ts is not None else top_broker_ts
                broker_ts_key = item_broker_ts_key if item_broker_ts_key is not None else top_broker_ts_key

                pos_obj = _PaytmPosition(
                    symbol=symbol,
                    qty=qty,
                    avg_price=avg_p,
                    ltp=curr_p,
                    realized_pnl=0.0,
                    unrealized_pnl=unreal,
                )
                setattr(pos_obj, "price_available", price_available)
                setattr(pos_obj, "data_availability", "AVAILABLE" if price_available else "PRICE_UNAVAILABLE")
                setattr(pos_obj, "retrieved_at", retrieved_at)
                setattr(pos_obj, "broker_timestamp", broker_ts)
                setattr(pos_obj, "account_id", account_id)
                setattr(pos_obj, "cost_price", avg_p)
                setattr(pos_obj, "last_traded_price", curr_p)
                if item.get("isin") is not None:
                    setattr(pos_obj, "isin", str(item.get("isin")).strip())
                if item.get("security_id") is not None:
                    setattr(pos_obj, "security_id", str(item.get("security_id")).strip())
                setattr(
                    pos_obj,
                    "provenance",
                    {
                        "source": "paytm_holdings_api",
                        "avg_price_field": avg_field if avg_p is not None else None,
                        "ltp_field": ltp_field if price_available else None,
                        "broker_timestamp_field": broker_ts_key,
                        "retrieved_at_source": "local_retrieval_clock",
                    },
                )
                raw_exch = item.get("exchange")
                if raw_exch is not None and str(raw_exch).strip():
                    setattr(pos_obj, "exchange", str(raw_exch).strip().upper())
                positions.append(pos_obj)
            return positions
        except requests.exceptions.Timeout:
            raise NetworkTimeoutError("Paytm holdings request timed out.")
        except requests.exceptions.RequestException as e:
            raise BrokerException(f"Paytm holdings network error: {e}") from e

    def get_holdings_value(self) -> Dict[str, Any]:
        if not self.is_connected:
            raise BrokerAuthError("Cannot fetch holdings value: Not connected to Paytm Money.")

        url = f"{self.BASE_URL_HOLDINGS}/get-holdings-value"
        headers_snapshot = dict(self._headers)
        try:
            res = requests.get(url, headers=headers_snapshot, timeout=5)
            retrieved_at = datetime.now(timezone.utc).isoformat()
            if res.status_code == 401:
                self.is_connected = False
                raise TokenExpiredError("Paytm session token expired (HTTP 401).")
            if res.status_code != 200:
                raise BrokerException(f"Failed to fetch Paytm holdings value: HTTP {res.status_code} - {res.text}")

            try:
                body = res.json() if res.content else None
            except Exception as e:
                raise BrokerException(f"Invalid JSON from Paytm holdings value: {e}") from e

            if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
                raise BrokerException("Paytm holdings value response missing required 'data' object.")

            data = body["data"]
            raw_results = data.get("results")
            if not isinstance(raw_results, list):
                raise BrokerException("Paytm holdings value 'data.results' must be a list.")

            parsed_results: List[Dict[str, Any]] = []
            for item in raw_results:
                if not isinstance(item, dict):
                    raise BrokerException("Malformed Paytm holdings value entry: expected dict.")
                parsed_results.append({
                    "cv": self._parse_optional_finite_float(item.get("cv"), "cv"),
                    "iv": self._parse_optional_finite_float(item.get("iv"), "iv"),
                    "timestamp": item.get("timestamp"),
                })

            broker_ts, broker_ts_key = self._extract_broker_timestamp(
                *(parsed_results[:1] + [data, body])
            )
            account_id = f"PAYTM:{self.expected_client_id}" if self.expected_client_id else None
            return {
                "account_id": account_id,
                "results": parsed_results,
                "retrieved_at": retrieved_at,
                "broker_timestamp": broker_ts,
                "data_availability": "AVAILABLE" if parsed_results else "EMPTY",
                "provenance": {
                    "source": "paytm_holdings_value_api",
                    "results_path": "data.results",
                    "broker_timestamp_field": broker_ts_key,
                    "retrieved_at_source": "local_retrieval_clock",
                },
            }
        except requests.exceptions.Timeout:
            raise NetworkTimeoutError("Paytm holdings value request timed out.")
        except requests.exceptions.RequestException as e:
            raise BrokerException(f"Paytm holdings value network error: {e}") from e

    def get_positions(self) -> List[Position]:
        if not self.is_connected:
            raise BrokerAuthError("Cannot fetch positions: Not connected to Paytm Money.")

        url = f"{self.BASE_URL_ORDERS}/position"
        try:
            res = requests.get(url, headers=self._headers, timeout=5)
            retrieved_at = datetime.now(timezone.utc).isoformat()
            if res.status_code == 401:
                self.is_connected = False
                raise TokenExpiredError("Paytm session token expired (HTTP 401).")
            elif res.status_code == 200:
                try:
                    body = res.json() if res.content else None
                except Exception as e:
                    raise BrokerException(f"Invalid JSON from Paytm positions: {e}") from e

                if not isinstance(body, dict) or "data" not in body or body["data"] is None:
                    raise BrokerException("Paytm positions response missing required 'data' field.")

                data = body["data"]
                if not isinstance(data, list):
                    raise BrokerException("Paytm positions 'data' must be a list.")

                top_broker_ts, top_broker_ts_key = self._extract_broker_timestamp(body)
                account_id = f"PAYTM:{self.expected_client_id}" if self.expected_client_id else None

                positions: List[Position] = []
                for item in data:
                    if not isinstance(item, dict):
                        raise BrokerException(f"Malformed Paytm position entry: expected dict, got {type(item).__name__}.")
                    symbol = str(item.get("symbol") or item.get("security_id") or "").strip()
                    if not symbol:
                        raise BrokerException("Malformed Paytm position entry: missing symbol.")

                    raw_qty = item.get("net_qty")
                    if raw_qty is None or isinstance(raw_qty, bool):
                        raise BrokerException(f"Malformed Paytm position entry for '{symbol}': invalid net_qty.")
                    try:
                        qty = int(raw_qty)
                    except (TypeError, ValueError) as e:
                        raise BrokerException(f"Malformed Paytm position entry for '{symbol}': invalid net_qty.") from e

                    if "buy_price" in item:
                        buy_field = "buy_price"
                        buy_p = self._parse_optional_finite_float(item.get("buy_price"), "buy_price")
                    elif "buy_avg" in item:
                        buy_field = "buy_avg"
                        buy_p = self._parse_optional_finite_float(item.get("buy_avg"), "buy_avg")
                    else:
                        buy_field = None
                        buy_p = None

                    if "last_traded_price" in item:
                        ltp_field = "last_traded_price"
                        ltp = self._parse_optional_finite_float(item.get("last_traded_price"), "last_traded_price")
                    elif "ltp" in item:
                        ltp_field = "ltp"
                        ltp = self._parse_optional_finite_float(item.get("ltp"), "ltp")
                    else:
                        ltp_field = None
                        ltp = None
                    price_available = ltp is not None

                    if "realised_profit" in item:
                        real_field = "realised_profit"
                        real = self._parse_optional_finite_float(item.get("realised_profit"), "realised_profit")
                    elif "realized_pnl" in item:
                        real_field = "realized_pnl"
                        real = self._parse_optional_finite_float(item.get("realized_pnl"), "realized_pnl")
                    else:
                        real_field = None
                        real = None

                    raw_unreal = item.get("unrealized_pnl") if "unrealized_pnl" in item else item.get("mtm")
                    unreal = self._parse_optional_finite_float(raw_unreal, "unrealized_pnl")
                    unreal_source: Optional[str] = (
                        "unrealized_pnl" if ("unrealized_pnl" in item and unreal is not None)
                        else ("mtm" if ("mtm" in item and unreal is not None) else None)
                    )
                    if raw_unreal is None and ltp is not None and buy_p is not None:
                        unreal = (ltp - buy_p) * qty
                        unreal_source = "computed_from_ltp_and_buy_price"

                    net_val = self._parse_optional_finite_float(item.get("net_val"), "net_val")

                    if not price_available:
                        availability = "PRICE_UNAVAILABLE"
                    elif real is not None and unreal is not None:
                        availability = "AVAILABLE"
                    else:
                        availability = "PARTIAL"

                    item_broker_ts, item_broker_ts_key = self._extract_broker_timestamp(item)
                    broker_ts = item_broker_ts if item_broker_ts is not None else top_broker_ts
                    broker_ts_key = item_broker_ts_key if item_broker_ts_key is not None else top_broker_ts_key

                    pos_obj = _PaytmPosition(
                        symbol=symbol,
                        qty=qty,
                        avg_price=buy_p,
                        ltp=ltp,
                        realized_pnl=real,
                        unrealized_pnl=unreal,
                    )
                    setattr(pos_obj, "price_available", price_available)
                    setattr(pos_obj, "data_availability", availability)
                    setattr(pos_obj, "retrieved_at", retrieved_at)
                    setattr(pos_obj, "broker_timestamp", broker_ts)
                    setattr(pos_obj, "account_id", account_id)
                    setattr(pos_obj, "net_val", net_val)
                    setattr(pos_obj, "last_traded_price", ltp)
                    setattr(pos_obj, "realised_profit", real)
                    if item.get("client_id") is not None:
                        setattr(pos_obj, "broker_client_id", str(item.get("client_id")).strip())
                    setattr(
                        pos_obj,
                        "provenance",
                        {
                            "source": "paytm_positions_api",
                            "avg_price_field": buy_field if buy_p is not None else None,
                            "ltp_field": ltp_field if price_available else None,
                            "realized_pnl_field": real_field if real is not None else None,
                            "unrealized_pnl_field": unreal_source,
                            "net_val_field": "net_val" if net_val is not None else None,
                            "broker_timestamp_field": broker_ts_key,
                            "retrieved_at_source": "local_retrieval_clock",
                        },
                    )
                    raw_prod = item.get("product")
                    if raw_prod is not None and str(raw_prod).strip():
                        setattr(pos_obj, "product", str(raw_prod).strip().upper())
                    raw_exch = item.get("exchange")
                    if raw_exch is not None and str(raw_exch).strip():
                        setattr(pos_obj, "exchange", str(raw_exch).strip().upper())
                    positions.append(pos_obj)
                return positions
            else:
                raise BrokerException(f"Failed to fetch Paytm positions: HTTP {res.status_code} - {res.text}")
        except requests.exceptions.Timeout:
            raise NetworkTimeoutError("Paytm positions request timed out.")
        except requests.exceptions.RequestException as e:
            raise BrokerException(f"Paytm positions network error: {e}") from e

    def get_orders(self) -> List[Order]:
        if not self.is_connected:
            raise BrokerAuthError("Cannot fetch orders: Not connected to Paytm Money.")
        
        url = f"{self.BASE_URL_ORDERS}/user/orders"
        try:
            res = requests.get(url, headers=self._headers, timeout=5)
            if res.status_code == 401:
                self.is_connected = False
                raise TokenExpiredError("Paytm session token expired (HTTP 401).")
            elif res.status_code == 200:
                body = res.json() if res.content else {}
                data = (body or {}).get("data", [])
                orders = []
                for item in data:
                    if not isinstance(item, dict):
                        self.logger.warning(
                            f"Skipping malformed order record: entry is not a dict ({type(item).__name__})."
                        )
                        continue

                    order_no = str(item.get("order_no", "")).strip()
                    symbol = str(item.get("symbol", "")).strip()
                    raw_qty = item.get("quantity")

                    # Mandatory total order quantity validation:
                    # Do not fabricate a zero-valued order when total quantity is missing or malformed.
                    # Preserve legitimate numeric zero if explicitly supplied.
                    total_qty = self._safe_parse_int(raw_qty)
                    if total_qty is None:
                        self.logger.warning(
                            f"Skipping malformed order record (order_no='{order_no}', symbol='{symbol}'): "
                            f"mandatory total quantity is missing or invalid (received {raw_qty!r})."
                        )
                        continue

                    # Defensive status extraction in strict accordance with Order Book contract:
                    # 1. Primary lifecycle status: item.display_status
                    # 2. Secondary fallback: item.order_status (ONLY for explicit recognized lifecycle tokens)
                    # 3. Never blindly parse item.status as a lifecycle status.
                    # 4. If no trustworthy lifecycle status is recognized, preserve available raw_st and set status to UNKNOWN.
                    raw_display = item.get("display_status")
                    raw_order_status = item.get("order_status")
                    raw_status_fallback = item.get("status")

                    st = OrderStatus.UNKNOWN
                    raw_st = None

                    if raw_display is not None and str(raw_display).strip():
                        parsed_st = self._parse_order_status(raw_display)
                        if parsed_st != OrderStatus.UNKNOWN:
                            st = parsed_st
                            raw_st = str(raw_display).strip()
                        else:
                            if raw_order_status is not None and str(raw_order_status).strip():
                                parsed_os = self._parse_order_status(raw_order_status)
                                if parsed_os != OrderStatus.UNKNOWN:
                                    st = parsed_os
                                    raw_st = str(raw_order_status).strip()
                                else:
                                    raw_st = str(raw_display).strip()
                            else:
                                raw_st = str(raw_display).strip()
                    elif raw_order_status is not None and str(raw_order_status).strip():
                        parsed_os = self._parse_order_status(raw_order_status)
                        if parsed_os != OrderStatus.UNKNOWN:
                            st = parsed_os
                            raw_st = str(raw_order_status).strip()
                        else:
                            raw_st = str(raw_order_status).strip()
                    elif raw_status_fallback is not None and str(raw_status_fallback).strip():
                        raw_st = str(raw_status_fallback).strip()
                        st = OrderStatus.UNKNOWN

                    # Mandatory order type validation:
                    # Do not fabricate OrderType.MARKET when order_type is missing, ambiguous, or invalid.
                    raw_ot = item.get("order_type")
                    order_type_enum = self._parse_order_type(raw_ot)
                    if order_type_enum is None:
                        self.logger.warning(
                            f"Skipping malformed order record (order_no='{order_no}', symbol='{symbol}'): "
                            f"mandatory order_type is missing, ambiguous, or invalid (received {raw_ot!r})."
                        )
                        continue

                    # Production extraction using ONLY verified Paytm Money Open API response fields
                    filled_qty = self._extract_optional_int(item, self._FIELD_FILLED_QTY)
                    pending_qty = self._extract_optional_int(item, self._FIELD_PENDING_QTY)
                    avg_price = self._extract_optional_float(item, self._FIELD_AVG_PRICE)
                    action_val = self._parse_txn_type(item.get("txn_type"))

                    order_price = self._safe_parse_float(item.get("price"))
                    if order_price is None:
                        order_price = 0.0

                    trig_price = self._safe_parse_float(item.get("trigger_price"))
                    if trig_price is None:
                        trig_price = 0.0

                    orders.append(Order(
                        order_id=order_no,
                        symbol=symbol,
                        qty=total_qty,
                        order_type=order_type_enum,
                        price=order_price,
                        trigger_price=trig_price,
                        status=st,
                        timestamp=datetime.now(),
                        filled_qty=filled_qty,
                        pending_qty=pending_qty,
                        average_price=avg_price,
                        raw_status=raw_st,
                        action=action_val
                    ))
                return orders
            else:
                raise BrokerException(f"Failed to fetch Paytm order book: HTTP {res.status_code} - {res.text}")
        except requests.exceptions.Timeout:
            raise NetworkTimeoutError("Paytm order book request timed out.")

    def get_trade_book(self) -> List[Dict[str, Any]]:
        if not self.is_connected:
            raise BrokerAuthError("Cannot fetch trade book: Not connected to Paytm Money.")
        
        url = f"{self.BASE_URL_ORDERS}/user/trades"
        try:
            res = requests.get(url, headers=self._headers, timeout=5)
            if res.status_code == 401:
                self.is_connected = False
                raise TokenExpiredError("Paytm session token expired (HTTP 401).")
            elif res.status_code == 200:
                body = res.json() if res.content else {}
                return (body or {}).get("data", [])
            else:
                return []
        except Exception as e:
            self.logger.warning(f"Error fetching Paytm trade book: {e}")
            return []

    def get_api_order_book(self) -> List[Dict[str, Any]]:
        """
        Retrieves order book filtered by API key from official Paytm Money endpoint:
        GET https://developer.paytmmoney.com/orders/v1/order-book

        Preserves raw broker fields including client_id and PML order_no.
        Fails closed before making an HTTP request if expected_client_id is missing or invalid.
        Does not filter out mismatched client IDs so downstream reconciliation can detect discrepancies.
        """
        # Strict fail-closed verification of expected client identity before issuing HTTP request
        if not self.expected_client_id:
            raise BrokerAuthError(
                "Paytm API order book retrieval blocked: Missing expected client_id configuration. "
                "Explicit client_id mapping required for execution reconciliation."
            )

        sanitized_id = self._sanitize_expected_client_id(self.expected_client_id)
        if not sanitized_id:
            raise BrokerAuthError(
                f"Paytm API order book retrieval blocked: Configured expected client_id "
                f"'{self.expected_client_id}' is a placeholder or default token."
            )

        if not self.is_connected:
            raise BrokerAuthError("Cannot fetch API order book: Not connected to Paytm Money.")

        self._update_headers()
        # Local snapshot of request headers to prevent mid-request concurrency mutation
        headers_snapshot = dict(self._headers)
        if not headers_snapshot.get("x-jwt-token"):
            raise TokenExpiredError("Paytm session token missing. Re-authentication required.")

        url = f"{self.BASE_URL_ORDERS}/order-book"
        try:
            res = requests.get(url, headers=headers_snapshot, timeout=5)
            if res.status_code == 401:
                self.is_connected = False
                raise TokenExpiredError("Paytm session token expired (HTTP 401).")
            elif res.status_code == 200:
                try:
                    body = res.json() if res.content else {}
                except Exception as e:
                    raise BrokerException(f"Failed to parse Paytm API order-book JSON response: {e}")

                if not isinstance(body, dict):
                    raise BrokerException(
                        f"Malformed Paytm API order-book response: expected dict envelope, got {type(body).__name__}."
                    )

                if body.get("status") in ("error", "failure", "failed"):
                    err_msg = body.get("message") or body.get("error") or str(body)
                    raise BrokerException(f"Paytm API order book returned error status: {err_msg}")

                if "data" not in body:
                    raise BrokerException(
                        f"Malformed Paytm API order-book response: missing 'data' field in envelope: {body}."
                    )

                raw_data = body.get("data")
                if raw_data is None:
                    return []

                if not isinstance(raw_data, list):
                    raise BrokerException(
                        f"Malformed Paytm API order-book response: 'data' is not a list ({type(raw_data).__name__})."
                    )

                orders: List[Dict[str, Any]] = []
                for item in raw_data:
                    if not isinstance(item, dict):
                        self.logger.warning(
                            f"Skipping malformed order record in API order book: entry is not a dict ({type(item).__name__})."
                        )
                        continue

                    raw_order_no = item.get("order_no")
                    if raw_order_no is None or not str(raw_order_no).strip():
                        self.logger.warning(
                            f"Skipping malformed order record in API order book: missing or empty order_no ({item})."
                        )
                        continue

                    # Preserve all raw fields deterministically without silent filtering
                    orders.append(dict(item))

                return orders
            else:
                raise BrokerException(f"Failed to fetch Paytm API order book: HTTP {res.status_code} - {res.text}")
        except requests.exceptions.Timeout:
            raise NetworkTimeoutError("Paytm API order book request timed out.")
        except (TokenExpiredError, BrokerException):
            raise
        except requests.exceptions.RequestException as e:
            raise BrokerException(f"Paytm API order book network error: {e}")
        except Exception as e:
            raise BrokerException(f"Unexpected error fetching Paytm API order book: {e}")

    def get_api_trade_details(
        self,
        order_no: str,
        segment: str,
        leg_no: str,
    ) -> List[Dict[str, Any]]:
        """
        Retrieves raw trade execution details for a single order from Paytm Money:
        GET https://developer.paytmmoney.com/orders/v1/trade-details

        Mandatory parameters (all explicit, no defaults or aliases):
          - order_no: PML order number
          - segment: 'E' (Equity Cash) or 'D' (Equity Derivative)
          - leg_no: explicit leg identifier string

        Fail-closed read-only adapter: never initiates login, never mutates orders,
        and never fabricates or modifies raw provider fields.
        """
        if not isinstance(order_no, str) or not order_no.strip():
            raise ValueError("Paytm trade details blocked: 'order_no' must be a non-empty string.")
        order_no_clean = order_no.strip()

        if not isinstance(segment, str) or not segment.strip():
            raise ValueError("Paytm trade details blocked: 'segment' must be a non-empty string ('E' or 'D').")
        segment_clean = segment.strip().upper()
        if segment_clean not in ("E", "D"):
            raise ValueError(
                f"Paytm trade details blocked: unsupported segment {segment!r}. Must be 'E' or 'D'."
            )

        if not isinstance(leg_no, str) or not leg_no.strip():
            raise ValueError("Paytm trade details blocked: 'leg_no' must be an explicit non-empty string.")
        leg_no_clean = leg_no.strip()

        if not self.is_connected:
            raise BrokerAuthError("Cannot fetch trade details: Not connected to Paytm Money.")

        self._update_headers()
        headers_snapshot = dict(self._headers)
        if not headers_snapshot.get("x-jwt-token"):
            raise TokenExpiredError("Paytm session token missing. Re-authentication required.")

        url = f"{self.BASE_URL_ORDERS}/trade-details"
        params = {
            "order_no": order_no_clean,
            "segment": segment_clean,
            "leg_no": leg_no_clean,
        }
        try:
            res = requests.get(url, headers=headers_snapshot, params=params, timeout=5)
            if res.status_code == 401:
                self.is_connected = False
                raise TokenExpiredError("Paytm session token expired (HTTP 401).")
            if res.status_code != 200:
                raise BrokerException(
                    f"Failed to fetch Paytm trade details for order_no='{order_no_clean}': HTTP {res.status_code}."
                )

            try:
                body = res.json()
            except Exception as e:
                raise BrokerException(f"Failed to parse Paytm trade details JSON response: {e}")

            if not isinstance(body, dict):
                raise BrokerException(
                    f"Malformed Paytm trade details response: expected dict envelope, got {type(body).__name__}."
                )

            if body.get("status") in ("error", "failure", "failed"):
                err_msg = body.get("message") or body.get("error") or "error status"
                raise BrokerException(f"Paytm trade details returned error status: {err_msg}")

            if "data" not in body:
                raise BrokerException("Malformed Paytm trade details response: missing 'data' field in envelope.")

            raw_data = body.get("data")
            if raw_data is None:
                return []

            if not isinstance(raw_data, list):
                raise BrokerException(
                    f"Malformed Paytm trade details response: 'data' must be a list, got {type(raw_data).__name__}."
                )

            records: List[Dict[str, Any]] = []
            for idx, item in enumerate(raw_data):
                if not isinstance(item, dict):
                    raise BrokerException(
                        f"Malformed Paytm trade details record at index {idx}: expected dict, got {type(item).__name__}."
                    )
                records.append(dict(item))
            return records
        except requests.exceptions.Timeout:
            raise NetworkTimeoutError("Paytm trade details request timed out.")
        except (TokenExpiredError, BrokerAuthError, BrokerException):
            raise
        except requests.exceptions.RequestException as e:
            raise BrokerException(f"Paytm trade details network error: {e}")
        except Exception as e:
            raise BrokerException(f"Unexpected error fetching Paytm trade details: {e}")

    # -------------------------------------------------------------------------
    # 11, 12, 13 & 14. Order Placement, Modification, Cancellation & Square Off
    # -------------------------------------------------------------------------
    def place_order(self, symbol: str, qty: int, order_type: OrderType, price: float = 0.0, trigger_price: float = 0.0, action: str = "BUY", product: str = "I", exchange: str = "NSE") -> str:
        if not self.is_connected:
            raise BrokerAuthError("Order placement blocked: Paytm Money is not connected or token expired. Live trading stopped.")

        if not isinstance(exchange, str):
            raise OrderPlacementError(f"Invalid exchange type '{type(exchange).__name__}'. Must be 'NSE' or 'BSE'.")
        norm_exchange = exchange.strip().upper()
        if norm_exchange not in ("NSE", "BSE"):
            raise OrderPlacementError(f"Invalid exchange '{exchange}'. Must be 'NSE' or 'BSE'.")

        raw_sym = str(symbol or "").strip()
        if raw_sym.isdigit():
            security_id = raw_sym
        else:
            security_id = str(self._data_provider._get_security_id(raw_sym) or "").strip()
        if not security_id or not security_id.isdigit():
            raise InvalidSymbolError(f"Unable to resolve numeric Paytm security_id for symbol: {symbol}")

        norm_action = str(action or "").strip().upper()
        if norm_action not in ("BUY", "SELL"):
            raise OrderPlacementError(f"Invalid order action '{action}'. Must be 'BUY' or 'SELL'.")

        raw_product = str(product or "").strip().upper()
        if raw_product in ("I", "INTRADAY"):
            norm_product = "I"
        elif raw_product in ("C", "DELIVERY"):
            norm_product = "C"
        else:
            raise OrderPlacementError(f"Invalid product type '{product}'. Must be 'I'/'INTRADAY' or 'C'/'DELIVERY'.")

        if isinstance(order_type, OrderType):
            ot_map = {
                OrderType.MARKET: "MARKET",
                OrderType.LIMIT: "LIMIT",
                OrderType.STOP_LOSS: "SL",
                OrderType.STOP_LOSS_MARKET: "SL-M",
            }
            norm_order_type = ot_map.get(order_type)
        else:
            raw_ot = str(order_type or "").strip().upper()
            ot_str_map = {
                "MARKET": "MARKET",
                "LIMIT": "LIMIT",
                "SL": "SL",
                "STOP_LOSS": "SL",
                "SL-M": "SL-M",
                "SL_M": "SL-M",
                "STOP_LOSS_MARKET": "SL-M",
            }
            norm_order_type = ot_str_map.get(raw_ot)

        if not norm_order_type:
            raise OrderPlacementError(f"Invalid order_type '{order_type}'. Must be MARKET, LIMIT, SL, or SL-M.")

        if norm_order_type == "MARKET":
            norm_price = 0.0
            norm_trigger_price = 0.0
        elif norm_order_type == "LIMIT":
            norm_price = float(price or 0.0)
            norm_trigger_price = 0.0
        elif norm_order_type == "SL":
            norm_price = float(price or 0.0)
            norm_trigger_price = float(trigger_price or 0.0)
        else:  # SL-M
            norm_price = 0.0
            norm_trigger_price = float(trigger_price or 0.0)

        url = f"{self.BASE_URL_ORDERS}/place"
        payload = {
            "txn_type": norm_action,
            "exchange": norm_exchange,
            "segment": "EQUITY",
            "product": norm_product,
            "security_id": security_id,
            "quantity": qty,
            "order_type": norm_order_type,
            "price": norm_price,
            "trigger_price": norm_trigger_price
        }

        try:
            res = requests.post(url, json=payload, headers=self._headers, timeout=5)
            if res.status_code == 401:
                self.is_connected = False
                raise TokenExpiredError("Paytm access token expired during order placement. Order aborted. Live trading stopped.")
            
            res_json = res.json() if res.headers.get("content-type", "").startswith("application/json") else {}
            if res.status_code == 200 and res_json.get("status") == "success":
                order_no = res_json.get("data", {}).get("order_no")
                if not order_no:
                    raise OrderPlacementError("Paytm response missing valid order_no.")
                return str(order_no)
            else:
                err_msg = res_json.get("message") or res_json.get("error") or res.text
                self.logger.error(f"Paytm live order placement rejected (HTTP {res.status_code}): {err_msg}")
                self._raise_parsed_order_error(err_msg, res.status_code)

        except requests.exceptions.Timeout:
            self.logger.error("Paytm order placement timed out after 5 seconds.")
            raise NetworkTimeoutError("Paytm order placement request timed out.")
        except (BrokerException, TokenExpiredError, OrderPlacementError):
            raise
        except Exception as e:
            self.logger.error(f"Paytm order placement exception: {e}")
            raise OrderPlacementError(f"Paytm order placement failed: {e}")

    def modify_order(self, order_id: str, new_qty: int, new_price: float = 0.0) -> bool:
        if not self.is_connected:
            raise BrokerAuthError("Modify order blocked: Paytm Money is disconnected.")

        url = f"{self.BASE_URL_ORDERS}/modify"
        payload = {"order_no": order_id, "quantity": new_qty, "price": new_price}
        
        try:
            res = requests.post(url, json=payload, headers=self._headers, timeout=5)
            if res.status_code == 401:
                self.is_connected = False
                raise TokenExpiredError("Paytm token expired during order modification.")
            elif res.status_code == 200:
                return True
            else:
                err_msg = res.text
                self._raise_parsed_order_error(f"Modify Order Failed: {err_msg}", res.status_code)
        except requests.exceptions.Timeout:
            raise NetworkTimeoutError("Paytm modify order request timed out.")
        except (BrokerException, TokenExpiredError, OrderPlacementError):
            raise
        except Exception as e:
            raise OrderPlacementError(f"Paytm modify order failed: {e}")

    def cancel_order(self, order_id: str) -> bool:
        if not self.is_connected:
            raise BrokerAuthError("Cancel order blocked: Paytm Money is disconnected.")

        url = f"{self.BASE_URL_ORDERS}/cancel"
        payload = {"order_no": order_id}
        
        try:
            res = requests.post(url, json=payload, headers=self._headers, timeout=5)
            if res.status_code == 401:
                self.is_connected = False
                raise TokenExpiredError("Paytm token expired during order cancellation.")
            elif res.status_code == 200:
                return True
            else:
                err_msg = res.text
                self._raise_parsed_order_error(f"Cancel Order Failed: {err_msg}", res.status_code)
        except requests.exceptions.Timeout:
            raise NetworkTimeoutError("Paytm cancel order request timed out.")
        except (BrokerException, TokenExpiredError, OrderPlacementError):
            raise
        except Exception as e:
            raise OrderPlacementError(f"Paytm cancel order failed: {e}")

    def square_off(
        self,
        symbol: str,
        exchange: Optional[str] = None,
        product: Optional[str] = None,
    ) -> bool:
        if not self.is_connected:
            raise BrokerAuthError("Square off blocked: Paytm Money is disconnected.")

        raw_sym = str(symbol or "").strip().upper()
        if not raw_sym:
            self.logger.error("Square off rejected: empty symbol.")
            return False

        req_exchange = "NSE" if raw_sym.endswith(".NS") else ("BSE" if raw_sym.endswith(".BO") else None)
        clean_req_sym = raw_sym.replace(".NS", "").replace(".BO", "")
        if not clean_req_sym:
            self.logger.error(f"Square off rejected: invalid symbol {symbol!r}.")
            return False

        explicit_exchange: Optional[str] = None
        if exchange is not None:
            if not isinstance(exchange, str) or not exchange.strip():
                self.logger.error(f"Square off rejected for {symbol}: invalid exchange filter {exchange!r}.")
                return False
            explicit_exchange = exchange.strip().upper()
            if explicit_exchange not in ("NSE", "BSE"):
                self.logger.error(f"Square off rejected for {symbol}: unsupported exchange {exchange!r}.")
                return False
            if req_exchange and req_exchange != explicit_exchange:
                self.logger.error(
                    f"Square off rejected for {symbol}: symbol suffix '{req_exchange}' conflicts with exchange '{explicit_exchange}'."
                )
                return False
        filter_exchange = explicit_exchange or req_exchange

        filter_product: Optional[str] = None
        if product is not None:
            if not isinstance(product, str) or not product.strip():
                self.logger.error(f"Square off rejected for {symbol}: invalid product filter {product!r}.")
                return False
            raw_filter_prod = product.strip().upper()
            if raw_filter_prod in ("I", "INTRADAY"):
                filter_product = "I"
            elif raw_filter_prod in ("C", "DELIVERY"):
                filter_product = "C"
            else:
                self.logger.error(f"Square off rejected for {symbol}: unsupported product filter {product!r}.")
                return False

        self.logger.info(f"Executing guarded protective square off for symbol: {symbol}")
        positions = self.get_positions() or []

        matches = []
        for p in positions:
            p_raw = str(getattr(p, "symbol", "") or "").strip().upper()
            p_clean = p_raw.replace(".NS", "").replace(".BO", "")
            if p_clean != clean_req_sym:
                continue
            p_exch = str(getattr(p, "exchange", "") or "").strip().upper()
            if filter_exchange and p_exch != filter_exchange:
                continue
            p_raw_prod = str(getattr(p, "product", "") or "").strip().upper()
            p_prod = "I" if p_raw_prod in ("I", "INTRADAY") else ("C" if p_raw_prod in ("C", "DELIVERY") else "")
            if filter_product and p_prod != filter_product:
                continue
            matches.append(p)

        if not matches:
            self.logger.warning(f"Square off aborted: no open position found for {symbol}.")
            return False

        if len(matches) > 1:
            self.logger.error(
                f"Square off rejected for {symbol}: ambiguous match ({len(matches)} positions found; "
                "specify unique exchange and product)."
            )
            return False

        pos = matches[0]
        raw_qty = getattr(pos, "qty", 0)
        if raw_qty is None or isinstance(raw_qty, bool):
            self.logger.error(f"Square off rejected for {symbol}: invalid position qty {raw_qty!r}.")
            return False
        try:
            pos_qty = int(raw_qty)
        except (ValueError, TypeError):
            self.logger.error(f"Square off rejected for {symbol}: non-integer position qty {raw_qty!r}.")
            return False

        if pos_qty <= 0:
            if pos_qty < 0:
                self.logger.error(
                    f"Square off rejected for {symbol}: short position (qty={pos_qty}) is unsupported by protective SELL exit."
                )
            else:
                self.logger.warning(f"Square off aborted: zero open quantity for {symbol}.")
            return False

        raw_prod = str(getattr(pos, "product", "") or "").strip().upper()
        if raw_prod in ("I", "INTRADAY"):
            norm_product = "I"
        elif raw_prod in ("C", "DELIVERY"):
            norm_product = "C"
        else:
            self.logger.error(f"Square off rejected for {symbol}: missing or unsupported product metadata ({raw_prod!r}).")
            return False

        pos_exch = str(getattr(pos, "exchange", "") or "").strip().upper()
        if pos_exch not in ("NSE", "BSE"):
            self.logger.error(f"Square off rejected for {symbol}: missing or unsupported exchange metadata ({pos_exch!r}).")
            return False
        if filter_exchange and pos_exch != filter_exchange:
            self.logger.error(
                f"Square off rejected for {symbol}: requested exchange '{filter_exchange}' does not match position exchange '{pos_exch}'."
            )
            return False

        try:
            from core.paytm_order_engine import PaytmOrderEngine
            order_engine = PaytmOrderEngine(broker=self)
            res = order_engine.execute_protective_exit(
                symbol=clean_req_sym,
                quantity=pos_qty,
                order_type_str="MARKET",
                price=0.0,
                product=norm_product,
                exchange=pos_exch,
            )
            return bool(isinstance(res, dict) and res.get("success") is True and res.get("status") == "SUBMITTED")
        except Exception as e:
            self.logger.error(f"Guarded square_off failed for {symbol}: {e}")
            return False

    # -------------------------------------------------------------------------
    # 15. Market LTP & Symbol Search
    # -------------------------------------------------------------------------
    def get_verified_quote(self, symbol: str) -> BrokerQuote:
        """
        Obtains, normalizes, and verifies market quote provenance for a given symbol.
        Preserves original provider metadata, source classification, timestamps, and
        staleness metrics without manufacturing timestamps or synthesizing live verification.
        """
        clean_sym = str(symbol or "").strip().upper().replace(".NS", "").replace(".BO", "")
        if not clean_sym:
            raise InvalidSymbolError(f"Cannot fetch quote: symbol is empty or invalid ('{symbol}').")

        if self._data_provider is None:
            raise BrokerException("Data provider is unavailable or unconfigured for PaytmBroker.")

        raw_quote: Any = None
        if hasattr(self._data_provider, "get_quote") and callable(self._data_provider.get_quote):
            try:
                raw_quote = self._data_provider.get_quote(clean_sym)
            except (BrokerException, TokenExpiredError, NetworkTimeoutError, InvalidSymbolError):
                raise
            except Exception as e:
                raise BrokerException(f"Failed to fetch quote for {clean_sym} from data provider: {e}") from e
        elif hasattr(self._data_provider, "get_last_price") and callable(self._data_provider.get_last_price):
            try:
                price = self._data_provider.get_last_price(clean_sym)
                raw_quote = {"symbol": clean_sym, "last_price": price, "provider": "UNKNOWN"}
            except (BrokerException, TokenExpiredError, NetworkTimeoutError, InvalidSymbolError):
                raise
            except Exception as e:
                raise BrokerException(f"Failed to fetch LTP for {clean_sym} from data provider: {e}") from e
        else:
            raise BrokerException("Data provider does not support quote or price retrieval.")

        if raw_quote is None:
            return BrokerQuote(
                price=0.0,
                source="UNAVAILABLE",
                timestamp=None,
                is_stale=True,
                staleness_seconds=None,
                is_live_verified=False,
                reason="RAW_QUOTE_NONE",
            )

        # 1. Price extraction & numerical validation
        if isinstance(raw_quote, dict):
            raw_price = raw_quote.get("last_price")
            if raw_price is None:
                raw_price = raw_quote.get("price")
            if raw_price is None:
                raw_price = raw_quote.get("ltp")
        else:
            raw_price = getattr(raw_quote, "last_price", getattr(raw_quote, "price", getattr(raw_quote, "ltp", None)))

        price_val = 0.0
        is_price_valid = False
        try:
            if raw_price is not None:
                parsed_price = float(raw_price)
                if parsed_price > 0.0 and math.isfinite(parsed_price):
                    price_val = parsed_price
                    is_price_valid = True
        except (ValueError, TypeError):
            is_price_valid = False

        # 2. Source extraction & provenance classification
        if isinstance(raw_quote, dict):
            explicit_source = raw_quote.get("source")
            provider_str = str(raw_quote.get("provider") or "").strip()
            fallback_used = bool(raw_quote.get("fallback_used", False))
        else:
            explicit_source = getattr(raw_quote, "source", None)
            provider_str = str(getattr(raw_quote, "provider", "") or "").strip()
            fallback_used = bool(getattr(raw_quote, "fallback_used", False))

        proven_sources = {
            "PAYTM_WEBSOCKET",
            "PAYTM_REST",
            "PAYTM_REST_CACHE",
            "YAHOO_SECONDARY",
            "PAYTM_SOURCE_UNKNOWN",
            "UNKNOWN",
            "UNAVAILABLE",
        }

        if explicit_source and str(explicit_source).upper() in proven_sources:
            source = str(explicit_source).upper()
        elif fallback_used or "Yahoo" in provider_str:
            source = "YAHOO_SECONDARY"
        elif "Paytm" in provider_str or (isinstance(self._data_provider, PaytmMoneyProvider) and not fallback_used):
            # PaytmMoneyProvider.get_quote does not distinguish whether get_last_price
            # hit ws_cache, _rest_cache, or the live REST endpoint.
            source = "PAYTM_SOURCE_UNKNOWN"
        elif provider_str:
            source = "UNKNOWN"
        else:
            source = "UNKNOWN"

        # 3. Timestamp extraction & normalization
        if isinstance(raw_quote, dict):
            raw_ts = raw_quote.get("timestamp")
            if raw_ts is None:
                raw_ts = raw_quote.get("last_trade_time")
            if raw_ts is None:
                raw_ts = raw_quote.get("last_trade_datetime")
        else:
            raw_ts = getattr(raw_quote, "timestamp", getattr(raw_quote, "last_trade_time", getattr(raw_quote, "last_trade_datetime", None)))

        quote_dt: Optional[datetime] = None
        if raw_ts is not None and raw_ts != "":
            if isinstance(raw_ts, bool):
                quote_dt = None
            elif isinstance(raw_ts, datetime):
                quote_dt = raw_ts
            elif isinstance(raw_ts, (int, float)):
                try:
                    ts_float = float(raw_ts)
                    if ts_float > 0.0 and math.isfinite(ts_float):
                        if ts_float >= 1e12:
                            quote_dt = datetime.fromtimestamp(ts_float / 1000.0, tz=timezone.utc)
                        else:
                            quote_dt = datetime.fromtimestamp(ts_float, tz=timezone.utc)
                except (ValueError, TypeError, OverflowError, OSError):
                    quote_dt = None
            elif isinstance(raw_ts, str):
                try:
                    quote_dt = datetime.fromisoformat(raw_ts)
                except (ValueError, TypeError):
                    try:
                        ts_float = float(raw_ts)
                        if ts_float > 0.0 and math.isfinite(ts_float):
                            if ts_float >= 1e12:
                                quote_dt = datetime.fromtimestamp(ts_float / 1000.0, tz=timezone.utc)
                            else:
                                quote_dt = datetime.fromtimestamp(ts_float, tz=timezone.utc)
                    except (ValueError, TypeError, OverflowError, OSError):
                        quote_dt = None

        # 4. Staleness calculation & future timestamp detection
        staleness_seconds: Optional[float] = None
        is_future = False
        is_tz_ambiguous = False

        if quote_dt is not None:
            if quote_dt.tzinfo is None:
                is_tz_ambiguous = True
                staleness_seconds = None
            else:
                now_ref = datetime.now(timezone.utc)
                future_delta_seconds = (quote_dt - now_ref).total_seconds()
                if future_delta_seconds > 0.0:
                    is_future = True
                    staleness_seconds = None
                else:
                    staleness_seconds = max(0.0, (now_ref - quote_dt).total_seconds())

        raw_is_stale = None
        if isinstance(raw_quote, dict):
            raw_is_stale = raw_quote.get("is_stale")
        else:
            raw_is_stale = getattr(raw_quote, "is_stale", None)

        policy = getattr(self, "_freshness_policy", None)

        if quote_dt is None or is_future or is_tz_ambiguous:
            is_stale = True
        elif raw_is_stale is True:
            is_stale = True
        elif staleness_seconds is not None and staleness_seconds > 900.0 and policy is None:
            is_stale = True
        elif raw_is_stale is not None:
            is_stale = bool(raw_is_stale)
        else:
            is_stale = False

        # 5. Live verification policy evaluation
        is_live_verified = False
        reason: Optional[str] = None

        if not is_price_valid:
            is_live_verified = False
            reason = "INVALID_PRICE"
        elif is_future:
            is_live_verified = False
            reason = "FUTURE_TIMESTAMP"
        elif source == "YAHOO_SECONDARY":
            is_live_verified = False
            reason = "UNVERIFIED_SOURCE_YAHOO"
        elif source in ("UNKNOWN", "PAYTM_SOURCE_UNKNOWN", "UNAVAILABLE"):
            is_live_verified = False
            reason = f"UNVERIFIED_SOURCE_{source}"
        elif quote_dt is None:
            is_live_verified = False
            reason = "MISSING_TIMESTAMP"
        elif is_tz_ambiguous:
            is_live_verified = False
            reason = "TIMEZONE_AMBIGUOUS_TIMESTAMP"
        elif is_stale:
            is_live_verified = False
            reason = "STALE_QUOTE"
        else:
            # Timestamp is present, valid, tz-aware, not in future; price is valid; not marked stale.
            if policy is None or not isinstance(policy, dict):
                is_live_verified = False
                reason = "FRESHNESS_POLICY_UNCONFIGURED"
            elif policy.get("enabled") is not True:
                is_live_verified = False
                reason = "FRESHNESS_POLICY_DISABLED"
            elif policy.get("version") != "1.0":
                is_live_verified = False
                reason = "UNSUPPORTED_POLICY_VERSION"
            elif policy.get("default_deny") is not True:
                is_live_verified = False
                reason = "POLICY_DEFAULT_DENY_REQUIRED"
            else:
                allowed_sources = policy.get("allowed_sources")
                if not allowed_sources or source not in allowed_sources:
                    is_live_verified = False
                    reason = f"SOURCE_NOT_ALLOWED_BY_POLICY:{source}"
                elif source == "PAYTM_WEBSOCKET":
                    ws_conf = policy.get("websocket")
                    if not isinstance(ws_conf, dict):
                        is_live_verified = False
                        reason = "FRESHNESS_POLICY_UNCONFIGURED"
                    else:
                        # 5.1 Active WebSocket connection & identity check
                        broker_ws = getattr(self, "_ws_broadcast", None)
                        data_prov = getattr(self, "_data_provider", None)
                        provider_ws = getattr(data_prov, "ws_cache", None) if data_prov is not None else None

                        if broker_ws is None or provider_ws is None or broker_ws is not provider_ws:
                            is_live_verified = False
                            is_stale = True
                            reason = "WEBSOCKET_STATE_UNAVAILABLE"
                        else:
                            ws_connected = None
                            if hasattr(broker_ws, "is_connected") and callable(broker_ws.is_connected):
                                try:
                                    res = broker_ws.is_connected()
                                    if isinstance(res, bool):
                                        ws_connected = res
                                except Exception:
                                    ws_connected = None
                            elif hasattr(broker_ws, "_connected"):
                                res = getattr(broker_ws, "_connected")
                                if isinstance(res, bool):
                                    ws_connected = res

                            if ws_connected is None:
                                is_live_verified = False
                                is_stale = True
                                reason = "WEBSOCKET_STATE_UNAVAILABLE"
                            elif not ws_connected:
                                is_live_verified = False
                                is_stale = True
                                reason = "WEBSOCKET_NOT_CONNECTED"
                            else:
                                # 5.2 Per-instrument observation freshness check
                                if isinstance(raw_quote, dict):
                                    raw_obs = raw_quote.get("received_monotonic")
                                else:
                                    raw_obs = getattr(raw_quote, "received_monotonic", None)

                                if raw_obs is None:
                                    is_live_verified = False
                                    is_stale = True
                                    reason = "MISSING_OBSERVATION_TIMESTAMP"
                                elif isinstance(raw_obs, bool) or not isinstance(raw_obs, (int, float)) or not math.isfinite(raw_obs) or raw_obs < 0.0:
                                    is_live_verified = False
                                    is_stale = True
                                    reason = "INVALID_OBSERVATION_TIMESTAMP"
                                else:
                                    obs_age = time.monotonic() - float(raw_obs)
                                    if obs_age < 0.0:
                                        is_live_verified = False
                                        is_stale = True
                                        reason = "INVALID_OBSERVATION_TIMESTAMP"
                                    else:
                                        max_obs_age = ws_conf.get("max_observation_age_seconds", 5.0)
                                        if obs_age > float(max_obs_age):
                                            is_live_verified = False
                                            is_stale = True
                                            reason = "EXCEEDS_POLICY_MAX_OBSERVATION_AGE"
                                        else:
                                            # 5.3 Exchange timestamp freshness check
                                            max_exchange_age = ws_conf.get("max_exchange_age_seconds", 3.0)
                                            if staleness_seconds is not None and staleness_seconds > float(max_exchange_age):
                                                is_live_verified = False
                                                is_stale = True
                                                reason = "EXCEEDS_POLICY_MAX_EXCHANGE_AGE"
                                            else:
                                                # All policy checks passed!
                                                is_live_verified = True
                                                is_stale = False
                                                reason = None
                else:
                    is_live_verified = False
                    reason = f"SOURCE_NOT_ALLOWED_BY_POLICY:{source}"

        # 6. Audit logging when policy is configured
        if isinstance(policy, dict):
            audit_conf = policy.get("audit")
            if isinstance(audit_conf, dict) and audit_conf.get("log_evaluations", True):
                self.logger.debug(
                    "Freshness evaluation: symbol=%s, verified=%s, reason=%s, source=%s, price=%s",
                    clean_sym, is_live_verified, reason, source, price_val
                )

        return BrokerQuote(
            price=price_val,
            source=source,
            timestamp=quote_dt,
            is_stale=is_stale,
            staleness_seconds=staleness_seconds,
            is_live_verified=is_live_verified,
            reason=reason,
        )

    def get_ltp(self, symbol: str) -> float:
        clean_sym = str(symbol or "").strip().upper().replace(".NS", "").replace(".BO", "")
        if not clean_sym:
            raise InvalidSymbolError(f"Cannot fetch LTP: symbol is empty or invalid ('{symbol}').")

        quote = self.get_verified_quote(clean_sym)
        if not quote.is_live_verified:
            raise BrokerException(
                f"Live quote verification failed for {clean_sym}: {quote.reason or 'unverified quote'} "
                f"(source={quote.source}, price={quote.price})"
            )

        if quote.price <= 0.0 or not math.isfinite(quote.price):
            raise BrokerException(f"Invalid non-positive LTP ({quote.price}) received for symbol {clean_sym}")

        return float(quote.price)

    def search_symbol(self, query: str) -> list:
        return ["RELIANCE", "TCS", "INFY", "HDFCBANK", "ICICIBANK", "SBIN", "TITAN"]


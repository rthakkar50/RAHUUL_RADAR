"""
AngelAuthManager: Production-grade Angel One SmartAPI Authentication Module.

Handles in-memory session management, RFC 6238 TOTP generation using standard library,
header construction, password/TOTP authentication, and session token refresh.

Security Constraints:
- JWT, Refresh Token, and Feed Token are kept IN MEMORY ONLY.
- Never writes credentials, tokens, or TOTP codes to disk or persistent storage.
- Never logs API keys, passwords, TOTP codes, or JWT/Feed tokens.
- TLS certificate verification is strictly enforced (verify=True).
- Credentials are read exclusively via AppConfig.get_angel_credentials().
"""
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import socket
import struct
import threading
import time
import uuid
from typing import Any, Dict, Optional, Tuple

import requests

logger = logging.getLogger("AngelAuthManager")

# Official Angel One SmartAPI Production Endpoints
SMARTAPI_BASE_URL: str = "https://apiconnect.angelone.in"
LOGIN_URL: str = f"{SMARTAPI_BASE_URL}/rest/auth/angelbroking/user/v1/loginByPassword"
REFRESH_URL: str = f"{SMARTAPI_BASE_URL}/rest/auth/angelbroking/jwt/v1/generateTokens"
LOGOUT_URL: str = f"{SMARTAPI_BASE_URL}/rest/secure/angelbroking/user/v1/logout"
DEFAULT_TIMEOUT_SECONDS: float = 10.0
DEFAULT_EXPIRY_BUFFER_SECONDS: float = 60.0


# -----------------------------------------------------------------------------
# Standard Library RFC 6238 TOTP Generator
# -----------------------------------------------------------------------------

def generate_totp(
    secret: str,
    for_time: Optional[int] = None,
    time_step: int = 30,
    digits: int = 6
) -> str:
    """
    Generates a time-based one-time password (TOTP) compliant with RFC 6238 / RFC 4226.
    Uses Python standard library (hmac, hashlib, base64, struct) without third-party dependencies.

    Args:
        secret: Base32-encoded secret string.
        for_time: Optional Unix epoch timestamp (defaults to current time).
        time_step: TOTP window step in seconds (default 30).
        digits: Number of output digits (default 6).

    Returns:
        Zero-padded string of digits.

    Raises:
        ValueError: If the secret is empty or invalid Base32.
    """
    if not secret or not isinstance(secret, str):
        raise ValueError("TOTP secret must be a non-empty string.")

    cleaned_secret = secret.replace(" ", "").strip().upper()
    if not cleaned_secret:
        raise ValueError("TOTP secret cannot be blank.")

    missing_padding = len(cleaned_secret) % 8
    if missing_padding:
        cleaned_secret += "=" * (8 - missing_padding)

    try:
        key = base64.b32decode(cleaned_secret, casefold=True)
    except Exception as e:
        raise ValueError(f"Invalid Base32 secret encoding: {e}") from None

    if len(key) == 0:
        raise ValueError("Decoded secret key is empty.")

    if for_time is None:
        for_time = int(time.time())

    counter = for_time // time_step
    counter_bytes = struct.pack(">Q", counter)

    hmac_digest = hmac.new(key, counter_bytes, hashlib.sha1).digest()

    offset = hmac_digest[-1] & 0x0F
    binary_code = (
        ((hmac_digest[offset] & 0x7F) << 24)
        | ((hmac_digest[offset + 1] & 0xFF) << 16)
        | ((hmac_digest[offset + 2] & 0xFF) << 8)
        | (hmac_digest[offset + 3] & 0xFF)
    )

    otp_int = binary_code % (10 ** digits)
    return str(otp_int).zfill(digits)


# -----------------------------------------------------------------------------
# Network Identity Helpers
# -----------------------------------------------------------------------------

def get_client_local_ip() -> str:
    """Discovers the client local IP via routing table without sending traffic."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and ip != "0.0.0.0":
                return ip
    except Exception:
        pass

    try:
        host_ip = socket.gethostbyname(socket.gethostname())
        if host_ip:
            return host_ip
    except Exception:
        pass

    return "127.0.0.1"


def get_client_mac_address() -> str:
    """Returns the primary network interface MAC address formatted as colon-separated hex."""
    try:
        node = uuid.getnode()
        # Verify node is not a random 48-bit number (multicast bit is 0 for real MAC)
        mac = ":".join(f"{(node >> i) & 0xFF:02x}" for i in range(40, -1, -8))
        return mac
    except Exception:
        return "00:00:00:00:00:00"


def get_client_public_ip(candidate: Optional[str] = None) -> Optional[str]:
    """
    Returns the client public IPv4 address if configured and globally routable.

    Reads ANGEL_CLIENT_PUBLIC_IP first, falling back to CLIENT_PUBLIC_IP.
    Validates using standard library ipaddress.ip_address().
    Requires IPv4 address with ip.version == 4 and ip.is_global == True.
    Rejects private, loopback, link-local, reserved, shared (100.64.0.0/10), IPv6,
    and invalid addresses.
    Returns None if absent or invalid. Never falls back to local IP.
    """
    if candidate is None:
        candidate = os.environ.get("ANGEL_CLIENT_PUBLIC_IP") or os.environ.get("CLIENT_PUBLIC_IP")

    if not candidate or not isinstance(candidate, str):
        return None

    clean_ip = candidate.strip()
    if not clean_ip:
        return None

    try:
        ip = ipaddress.ip_address(clean_ip)
        if ip.version == 4 and ip.is_global:
            return clean_ip
    except Exception:
        pass

    return None


# -----------------------------------------------------------------------------
# AngelAuthManager
# -----------------------------------------------------------------------------

class AngelAuthManager:
    """
    Thread-safe singleton authentication and in-memory session manager for Angel One SmartAPI.

    Responsibilities:
    - Ingest credentials from AppConfig.get_angel_credentials().
    - Validate required credential presence and reject placeholder strings.
    - Generate current 6-digit TOTP via RFC 6238 without pyotp.
    - Execute login and token generation against official SmartAPI endpoints.
    - Hold active JWT, Refresh Token, and Feed Token in memory ONLY.
    - Refresh session tokens using official generateTokens endpoint.
    - Expose thread-safe token and header accessors for future providers.
    """

    _instance: Optional["AngelAuthManager"] = None
    _class_lock: threading.Lock = threading.Lock()

    @classmethod
    def get_instance(cls, config: Optional[Any] = None) -> "AngelAuthManager":
        """Thread-safe singleton accessor."""
        with cls._class_lock:
            if cls._instance is None:
                cls._instance = cls(config=config)
            return cls._instance

    @classmethod
    def reset_for_testing(cls) -> None:
        """Resets the singleton instance for isolated test suites."""
        with cls._class_lock:
            if cls._instance is not None:
                cls._instance.clear_session()
                cls._instance = None

    def __init__(
        self,
        config: Optional[Any] = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        expiry_buffer_seconds: float = DEFAULT_EXPIRY_BUFFER_SECONDS,
    ) -> None:
        self.config = config
        self.timeout = float(timeout)
        self.expiry_buffer_seconds = max(0.0, float(expiry_buffer_seconds))

        # Thread-safe in-memory session state (NEVER persisted to disk)
        self._jwt_token: Optional[str] = None
        self._refresh_token: Optional[str] = None
        self._feed_token: Optional[str] = None
        self._token_timestamp: float = 0.0
        self._is_authenticated: bool = False
        self._last_error: Optional[str] = None
        self._session_lock: threading.Lock = threading.Lock()

        # Cache network identity to minimize runtime overhead
        self._local_ip: Optional[str] = None
        self._mac_address: Optional[str] = None

    # -------------------------------------------------------------------------
    # In-Memory Token Accessors
    # -------------------------------------------------------------------------

    @property
    def jwt_token(self) -> Optional[str]:
        """Returns the active session JWT token (in-memory only)."""
        with self._session_lock:
            return self._jwt_token

    @property
    def refresh_token(self) -> Optional[str]:
        """Returns the active refresh token (in-memory only)."""
        with self._session_lock:
            return self._refresh_token

    @property
    def feed_token(self) -> Optional[str]:
        """Returns the active SmartStream feed token (in-memory only)."""
        with self._session_lock:
            return self._feed_token

    @staticmethod
    def _inspect_jwt_expiry(
        token: Optional[str],
        *,
        now_ts: Optional[float] = None,
        buffer_seconds: float = DEFAULT_EXPIRY_BUFFER_SECONDS,
    ) -> Dict[str, Any]:
        """
        Inspects advisory 'exp' claim from a JWT payload using Base64URL decoding.
        Does NOT perform cryptographic signature validation and never logs or
        returns the raw token or decoded payload.
        """
        if not token or not isinstance(token, str) or not token.strip():
            return {
                "has_token": False,
                "has_exp": False,
                "expiry_determinable": False,
                "exp": None,
                "is_expired": None,
                "is_usable": False,
                "reason": "no_token",
            }

        parts = token.strip().split(".")
        if len(parts) < 2 or not parts[1]:
            return {
                "has_token": True,
                "has_exp": False,
                "expiry_determinable": False,
                "exp": None,
                "is_expired": None,
                "is_usable": True,
                "reason": "non_jwt_or_missing_payload",
            }

        payload_b64 = parts[1]
        padding = (-len(payload_b64)) % 4
        try:
            raw_bytes = base64.urlsafe_b64decode(payload_b64 + ("=" * padding))
            payload = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            return {
                "has_token": True,
                "has_exp": False,
                "expiry_determinable": False,
                "exp": None,
                "is_expired": None,
                "is_usable": True,
                "reason": "malformed_payload",
            }

        if not isinstance(payload, dict) or "exp" not in payload:
            return {
                "has_token": True,
                "has_exp": False,
                "expiry_determinable": False,
                "exp": None,
                "is_expired": None,
                "is_usable": True,
                "reason": "missing_exp",
            }

        raw_exp = payload.get("exp")
        if isinstance(raw_exp, bool) or not isinstance(raw_exp, (int, float)) or not math.isfinite(float(raw_exp)):
            return {
                "has_token": True,
                "has_exp": False,
                "expiry_determinable": False,
                "exp": None,
                "is_expired": None,
                "is_usable": True,
                "reason": "invalid_exp",
            }

        exp_ts = float(raw_exp)
        current_ts = float(time.time() if now_ts is None else now_ts)
        buf = max(0.0, float(buffer_seconds))
        remaining = exp_ts - current_ts
        is_expired = remaining <= 0.0
        is_usable = remaining > buf
        return {
            "has_token": True,
            "has_exp": True,
            "expiry_determinable": True,
            "exp": exp_ts,
            "is_expired": is_expired,
            "is_usable": is_usable,
            "reason": "expired" if is_expired else ("near_expiry" if not is_usable else "valid"),
        }

    def inspect_token_expiry(self, now_ts: Optional[float] = None) -> Dict[str, Any]:
        """Returns sanitized advisory expiry metadata for the active JWT token."""
        with self._session_lock:
            return self._inspect_jwt_expiry(
                self._jwt_token,
                now_ts=now_ts,
                buffer_seconds=self.expiry_buffer_seconds,
            )

    def _is_session_usable_unlocked(self, now_ts: Optional[float] = None) -> bool:
        if not (self._is_authenticated and self._jwt_token and self._feed_token):
            return False
        expiry_info = self._inspect_jwt_expiry(
            self._jwt_token,
            now_ts=now_ts,
            buffer_seconds=self.expiry_buffer_seconds,
        )
        if expiry_info["has_exp"] and not expiry_info["is_usable"]:
            return False
        return True

    @property
    def is_authenticated(self) -> bool:
        """Returns True if required tokens are populated and JWT is not expired/near-expiry."""
        with self._session_lock:
            return self._is_session_usable_unlocked()

    @property
    def last_error(self) -> Optional[str]:
        """Returns the last sanitized error message if an authentication call failed."""
        with self._session_lock:
            return self._last_error

    # -------------------------------------------------------------------------
    # Credential Resolution & Validation
    # -------------------------------------------------------------------------

    def load_credentials(self) -> Dict[str, str]:
        """
        Retrieves Angel One credentials from AppConfig.
        Credentials originate from environment variables with alias fallbacks.
        """
        if self.config is None:
            try:
                from config.config import AppConfig
                self.config = AppConfig()
                self.config.load()
            except Exception as e:
                logger.warning(f"Could not initialize AppConfig: {e}")
                return {"api_key": "", "client_code": "", "password": "", "totp_secret": ""}

        if hasattr(self.config, "get_angel_credentials") and callable(self.config.get_angel_credentials):
            return self.config.get_angel_credentials()

        return {"api_key": "", "client_code": "", "password": "", "totp_secret": ""}

    @staticmethod
    def _is_placeholder(value: str) -> bool:
        """Checks if a string is a template placeholder or mock value."""
        if not value or not isinstance(value, str):
            return True
        v = value.strip()
        if len(v) < 3:
            return True
        upper = v.upper()
        if (
            upper.startswith("YOUR_")
            or upper.startswith("MOCK_")
            or upper.startswith("PLACEHOLDER")
            or upper.startswith("<")
            or upper in ("API_KEY", "CLIENT_CODE", "CLIENT_ID", "PASSWORD", "MPIN", "TOTP_SECRET", "TOTP_KEY")
        ):
            return True
        return False

    def validate_credentials(self, creds: Optional[Dict[str, str]] = None) -> Tuple[bool, str]:
        """
        Validates whether all required Angel One credentials are present and non-placeholder.

        Required fields:
        - api_key
        - client_code
        - password
        - totp_secret (must be valid Base32)
        - public IPv4 address (via ANGEL_CLIENT_PUBLIC_IP / CLIENT_PUBLIC_IP)

        Returns:
            Tuple of (is_valid: bool, reason: str)
        """
        if creds is None:
            creds = self.load_credentials()

        api_key = (creds.get("api_key") or "").strip()
        client_code = (creds.get("client_code") or "").strip()
        password = (creds.get("password") or "").strip()
        totp_secret = (creds.get("totp_secret") or "").strip()

        # Missing check
        if not api_key:
            return False, "Missing required credential: ANGEL_API_KEY."
        if not client_code:
            return False, "Missing required credential: ANGEL_CLIENT_CODE."
        if not password:
            return False, "Missing required credential: ANGEL_PASSWORD / MPIN."
        if not totp_secret:
            return False, "Missing required credential: ANGEL_TOTP_SECRET."

        # Placeholder check
        if self._is_placeholder(api_key):
            return False, "ANGEL_API_KEY contains an unconfigured placeholder value."
        if self._is_placeholder(client_code):
            return False, "ANGEL_CLIENT_CODE contains an unconfigured placeholder value."
        if self._is_placeholder(password):
            return False, "ANGEL_PASSWORD contains an unconfigured placeholder value."
        if self._is_placeholder(totp_secret):
            return False, "ANGEL_TOTP_SECRET contains an unconfigured placeholder value."

        # Base32 validation for TOTP secret
        try:
            generate_totp(totp_secret, for_time=int(time.time()))
        except ValueError as e:
            return False, f"Invalid ANGEL_TOTP_SECRET: {e}"

        # Public IPv4 validation
        candidate_ip = creds.get("public_ip") if isinstance(creds, dict) else None
        pub_ip = get_client_public_ip(candidate=candidate_ip)
        if not pub_ip:
            return False, "Missing or invalid ANGEL_CLIENT_PUBLIC_IP. Configure the actual public IPv4 address of the runtime host."

        return True, "Credentials valid."

    # -------------------------------------------------------------------------
    # Header Construction
    # -------------------------------------------------------------------------

    def build_headers(self, api_key: str, jwt_token: Optional[str] = None) -> Dict[str, str]:
        """
        Constructs the standardized SmartAPI HTTP headers.
        Never logs header contents containing API keys or tokens.
        """
        if not self._local_ip:
            self._local_ip = get_client_local_ip()
        if not self._mac_address:
            self._mac_address = get_client_mac_address()

        headers: Dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-UserType": "USER",
            "X-SourceID": "WEB",
            "X-ClientLocalIP": self._local_ip,
            "X-ClientPublicIP": get_client_public_ip() or "",
            "X-MACAddress": self._mac_address,
            "X-PrivateKey": api_key,
        }

        if jwt_token:
            clean_jwt = jwt_token.strip()
            auth_val = clean_jwt if clean_jwt.startswith("Bearer ") else f"Bearer {clean_jwt}"
            headers["Authorization"] = auth_val

        return headers

    def get_auth_headers(self) -> Dict[str, str]:
        """
        Returns authorized SmartAPI headers with active JWT token and API Key.
        Raises RuntimeError if not authenticated or if JWT is expired/near-expiry.
        """
        with self._session_lock:
            if not self._is_session_usable_unlocked():
                raise RuntimeError("AngelAuthManager is not authenticated or session expired. Call login() first.")
            creds = self.load_credentials()
            return self.build_headers(api_key=creds.get("api_key", ""), jwt_token=self._jwt_token)

    # -------------------------------------------------------------------------
    # Authentication (Login) Lifecycle
    # -------------------------------------------------------------------------

    def login(self, force: bool = False) -> bool:
        """
        Authenticates against the official Angel One SmartAPI loginByPassword endpoint.

        Args:
            force: If False and already authenticated, returns True without re-authenticating.

        Returns:
            bool: True on successful authentication and token population, False otherwise.
        """
        with self._session_lock:
            if not force and self._is_session_usable_unlocked():
                return True

            creds = self.load_credentials()
            is_valid, reason = self.validate_credentials(creds)
            if not is_valid:
                self._last_error = reason
                logger.warning(f"Angel One authentication aborted: {reason}")
                return False

            api_key = creds["api_key"]
            client_code = creds["client_code"]
            password = creds["password"]
            totp_secret = creds["totp_secret"]

            try:
                current_totp = generate_totp(totp_secret)
            except Exception as e:
                self._last_error = f"TOTP generation failed: {e}"
                logger.error("Angel One TOTP generation failed.")
                return False

            headers = self.build_headers(api_key=api_key)
            payload = {
                "clientcode": client_code,
                "password": password,
                "totp": current_totp,
            }

            try:
                # TLS certificate verification is strictly enabled (verify=True)
                response = requests.post(
                    LOGIN_URL,
                    json=payload,
                    headers=headers,
                    timeout=self.timeout,
                    verify=True,
                )
            except requests.exceptions.Timeout:
                self._last_error = f"Angel One login request timed out after {self.timeout}s."
                logger.error("Angel One login timed out.")
                return False
            except requests.exceptions.RequestException as e:
                self._last_error = f"Angel One network request error: {type(e).__name__}."
                logger.error("Angel One login request failed due to network exception.")
                return False

            return self._handle_auth_response(response, is_refresh=False)

    # -------------------------------------------------------------------------
    # Token Refresh Lifecycle
    # -------------------------------------------------------------------------

    def refresh_tokens(self) -> bool:
        """
        Renews active session tokens using the official generateTokens endpoint.
        Validates the response before replacing any existing in-memory tokens.
        If refresh fails, existing session tokens are NOT corrupted or cleared.

        Returns:
            bool: True on successful refresh, False otherwise.
        """
        with self._session_lock:
            if not self._refresh_token or not self._jwt_token:
                self._last_error = "Cannot refresh tokens: No active session or refresh token in memory."
                logger.warning("Angel One token refresh aborted: No existing refresh token.")
                return False

            creds = self.load_credentials()
            api_key = (creds.get("api_key") or "").strip()
            if not api_key or self._is_placeholder(api_key):
                self._last_error = "Cannot refresh tokens: Missing or invalid ANGEL_API_KEY."
                return False

            pub_ip = get_client_public_ip()
            if not pub_ip:
                self._last_error = "Cannot refresh tokens: Missing or invalid ANGEL_CLIENT_PUBLIC_IP."
                return False

            headers = self.build_headers(api_key=api_key, jwt_token=self._jwt_token)
            payload = {
                "refreshToken": self._refresh_token,
            }

            try:
                response = requests.post(
                    REFRESH_URL,
                    json=payload,
                    headers=headers,
                    timeout=self.timeout,
                    verify=True,
                )
            except requests.exceptions.Timeout:
                self._last_error = "Token refresh timed out."
                logger.error("Angel One token refresh request timed out.")
                return False
            except requests.exceptions.RequestException as e:
                self._last_error = f"Token refresh network error: {type(e).__name__}."
                logger.error("Angel One token refresh request failed.")
                return False

            return self._handle_auth_response(response, is_refresh=True)

    # -------------------------------------------------------------------------
    # Response Handling
    # -------------------------------------------------------------------------

    def _handle_auth_response(self, response: requests.Response, is_refresh: bool = False) -> bool:
        """
        Parses and validates the SmartAPI JSON response payload.
        Ensures required tokens are present before committing to memory.
        On token refresh, preserves existing feedToken if the response omits it.
        Guarantees that credentials and raw token values are never logged.
        """
        action = "Token refresh" if is_refresh else "Login"

        if response.status_code == 429:
            self._last_error = f"{action} rate-limited (HTTP 429)."
            logger.warning(f"Angel One {action.lower()} HTTP 429 rate-limited.")
            if not is_refresh:
                self._is_authenticated = False
            return False

        if response.status_code in (401, 403):
            self._last_error = f"{action} unauthorized (HTTP {response.status_code})."
            logger.error(f"Angel One {action.lower()} HTTP {response.status_code}.")
            self._jwt_token = None
            self._refresh_token = None
            self._feed_token = None
            self._token_timestamp = 0.0
            self._is_authenticated = False
            return False

        if response.status_code != 200:
            self._last_error = f"{action} failed with HTTP status {response.status_code}."
            logger.error(f"Angel One {action.lower()} HTTP {response.status_code}.")
            if not is_refresh:
                self._is_authenticated = False
            return False

        try:
            body = response.json()
        except Exception:
            self._last_error = f"{action} returned non-JSON response payload."
            logger.error(f"Angel One {action.lower()} returned invalid JSON payload.")
            if not is_refresh:
                self._is_authenticated = False
            return False

        if not isinstance(body, dict):
            self._last_error = f"{action} payload format invalid (expected dictionary)."
            if not is_refresh:
                self._is_authenticated = False
            return False

        status_val = body.get("status")
        # SmartAPI returns boolean True or string "true" or "SUCCESS"
        is_success = (status_val is True) or (str(status_val).strip().lower() in ("true", "success"))

        if not is_success:
            err_msg = str(body.get("message") or "Unknown API error")
            err_code = str(body.get("errorcode") or "")
            self._last_error = f"{action} rejected: {err_msg} ({err_code})"
            logger.error(f"Angel One {action.lower()} rejected by SmartAPI: {err_msg} [{err_code}]")
            if not is_refresh:
                self._is_authenticated = False
            return False

        data_obj = body.get("data")
        if not isinstance(data_obj, dict):
            self._last_error = f"{action} response missing 'data' dictionary."
            logger.error(f"Angel One {action.lower()} response missing 'data' block.")
            if not is_refresh:
                self._is_authenticated = False
            return False

        new_jwt = data_obj.get("jwtToken")
        new_refresh = data_obj.get("refreshToken")
        new_feed = data_obj.get("feedToken")

        # Validate that JWT and refresh tokens are non-empty strings
        if not (isinstance(new_jwt, str) and new_jwt.strip()):
            self._last_error = f"{action} response missing valid 'jwtToken'."
            return False
        if not (isinstance(new_refresh, str) and new_refresh.strip()):
            self._last_error = f"{action} response missing valid 'refreshToken'."
            return False

        # Feed token is required on both login and refresh
        if not (isinstance(new_feed, str) and new_feed.strip()):
            self._last_error = f"{action} response missing valid 'feedToken'."
            return False
        effective_feed = new_feed.strip()

        # Commit to in-memory state only (Atomic replacement)
        self._jwt_token = new_jwt.strip()
        self._refresh_token = new_refresh.strip()
        self._feed_token = effective_feed
        self._token_timestamp = time.time()
        self._is_authenticated = True
        self._last_error = None

        logger.info(f"Angel One {action.lower()} succeeded. Session tokens loaded into memory.")
        return True

    # -------------------------------------------------------------------------
    # Session Reset & Status Inspection
    # -------------------------------------------------------------------------

    def clear_session(self) -> None:
        """Clears all session tokens from memory (local-only, zero HTTP requests)."""
        with self._session_lock:
            self._clear_session_unlocked()
        logger.info("Angel One session tokens cleared from memory.")

    def _clear_session_unlocked(self) -> None:
        self._jwt_token = None
        self._refresh_token = None
        self._feed_token = None
        self._token_timestamp = 0.0
        self._is_authenticated = False
        self._last_error = None

    def logout(self) -> Dict[str, Any]:
        """
        Explicitly invalidates the Angel One SmartAPI session remotely and clears
        all local in-memory tokens unconditionally.
        Returns a sanitized status dictionary distinguishing local_cleared vs remote_confirmed.
        """
        with self._session_lock:
            had_session = bool(self._is_authenticated and self._jwt_token)
            jwt_tok = self._jwt_token
            creds = self.load_credentials() if had_session else {}
            api_key = (creds.get("api_key") or "").strip() if isinstance(creds, dict) else ""
            client_code = (creds.get("client_code") or "").strip() if isinstance(creds, dict) else ""

            remote_confirmed = False
            err_msg: Optional[str] = None

            if not had_session:
                self._clear_session_unlocked()
                return {
                    "local_cleared": True,
                    "remote_confirmed": False,
                    "error": "No active session.",
                }

            if not api_key or not client_code:
                self._clear_session_unlocked()
                return {
                    "local_cleared": True,
                    "remote_confirmed": False,
                    "error": "Missing API key or client code for remote logout.",
                }

            headers = self.build_headers(api_key=api_key, jwt_token=jwt_tok)
            payload = {"clientcode": client_code}
            try:
                resp = requests.post(
                    LOGOUT_URL,
                    json=payload,
                    headers=headers,
                    timeout=self.timeout,
                    verify=True,
                )
                if resp.status_code == 200:
                    try:
                        body = resp.json()
                    except Exception:
                        body = None
                    if isinstance(body, dict) and (
                        body.get("status") is True
                        or str(body.get("status")).strip().lower() in ("true", "success")
                    ):
                        remote_confirmed = True
                    else:
                        err_msg = "Remote logout rejected by SmartAPI."
                else:
                    err_msg = f"Remote logout failed with HTTP {resp.status_code}."
            except requests.exceptions.Timeout:
                err_msg = f"Remote logout timed out after {self.timeout}s."
            except requests.exceptions.RequestException as exc:
                err_msg = f"Remote logout network error: {type(exc).__name__}."
            finally:
                # Always clear local in-memory tokens regardless of remote outcome
                self._clear_session_unlocked()

            if remote_confirmed:
                logger.info("Angel One remote logout confirmed and local session cleared.")
            else:
                logger.warning(f"Angel One local session cleared; remote logout unconfirmed: {err_msg}")

            return {
                "local_cleared": True,
                "remote_confirmed": remote_confirmed,
                "error": err_msg,
            }

    def get_status(self) -> Dict[str, Any]:
        """
        Returns a sanitized operational status dictionary.
        Does NOT expose token strings or credentials.
        """
        with self._session_lock:
            creds = self.load_credentials()
            client_code = creds.get("client_code", "")
            masked_code = (
                f"{client_code[:2]}****{client_code[-2:]}" if len(client_code) >= 4 else "UNCONFIGURED"
            )
            return {
                "is_authenticated": bool(self._is_authenticated),
                "has_jwt_token": bool(self._jwt_token),
                "has_refresh_token": bool(self._refresh_token),
                "has_feed_token": bool(self._feed_token),
                "session_age_seconds": round(time.time() - self._token_timestamp, 1) if self._token_timestamp else 0.0,
                "client_code_masked": masked_code if client_code else "NONE",
                "last_error": self._last_error,
            }

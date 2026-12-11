"""
AngelOneProvider: Production-grade Angel One SmartAPI Market Data Provider.

Implements the MarketDataProvider interface for real-time and historical
market data retrieval from Angel One SmartAPI endpoints.
Reuses AngelAuthManager for session lifecycle and security.

Strict Architectural Constraints:
- Inherits from MarketDataProvider.
- Uses AngelAuthManager.get_instance() exclusively (zero duplicate authentication).
- Thread-safe in-memory caching for instrument master and market quotes.
- Strict TLS verification enabled.
- Zero secret logging.
"""
import calendar
import copy
import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

import requests

from market.angel_auth_manager import AngelAuthManager
from market.data_provider import MarketDataProvider, MarketStatus, OHLCV

logger = logging.getLogger("AngelOneProvider")

# Official Angel One SmartAPI Production Endpoints
SMARTAPI_BASE_URL: str = "https://apiconnect.angelone.in"
QUOTE_URL: str = f"{SMARTAPI_BASE_URL}/rest/secure/angelbroking/market/v1/quote/"
CANDLE_URL: str = f"{SMARTAPI_BASE_URL}/rest/secure/angelbroking/historical/v1/getCandleData"
INSTRUMENT_MASTER_URL: str = "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"

DEFAULT_HTTP_TIMEOUT: float = 10.0
HISTORICAL_MIN_INTERVAL_SECONDS: float = 1.0
HISTORICAL_RATE_LIMIT_COOLDOWN_SECONDS: float = 2.0
HISTORICAL_OHLCV_CACHE_TTL_SECONDS: float = 30.0
HISTORICAL_DAILY_WEEKLY_CACHE_TTL_SECONDS: float = 300.0
HISTORICAL_OHLCV_CACHE_MAX_ENTRIES: int = 512
IST_TZ = timezone(timedelta(hours=5, minutes=30))

# Timeframe mapping from project internal representations to SmartAPI intervals
INTERVAL_MAP: Dict[str, str] = {
    "1m": "ONE_MINUTE",
    "1min": "ONE_MINUTE",
    "3m": "THREE_MINUTE",
    "3min": "THREE_MINUTE",
    "5m": "FIVE_MINUTE",
    "5min": "FIVE_MINUTE",
    "10m": "TEN_MINUTE",
    "10min": "TEN_MINUTE",
    "15m": "FIFTEEN_MINUTE",
    "15min": "FIFTEEN_MINUTE",
    "30m": "THIRTY_MINUTE",
    "30min": "THIRTY_MINUTE",
    "1h": "ONE_HOUR",
    "60m": "ONE_HOUR",
    "60min": "ONE_HOUR",
    "1d": "ONE_DAY",
    "day": "ONE_DAY",
    "daily": "ONE_DAY",
    "d": "ONE_DAY",
    "1w": "ONE_DAY",  # Aggregated from daily
    "1wk": "ONE_DAY",
    "weekly": "ONE_DAY",
    "1mo": "ONE_DAY",  # Aggregated from daily
    "monthly": "ONE_DAY",
}

# Official SmartAPI maximum historical query limits in calendar days
INTERVAL_MAX_DAYS: Dict[str, int] = {
    "ONE_MINUTE": 30,
    "THREE_MINUTE": 60,
    "FIVE_MINUTE": 100,
    "TEN_MINUTE": 100,
    "FIFTEEN_MINUTE": 200,
    "THIRTY_MINUTE": 200,
    "ONE_HOUR": 400,
    "ONE_DAY": 2000,
}

# Standard Index symbol translation mapping
INDEX_SYMBOL_MAP: Dict[str, Dict[str, str]] = {
    "^NSEI": {"exch_seg": "NSE", "symbol": "Nifty 50", "name": "NIFTY", "token": "99926000"},
    "NIFTY": {"exch_seg": "NSE", "symbol": "Nifty 50", "name": "NIFTY", "token": "99926000"},
    "NIFTY 50": {"exch_seg": "NSE", "symbol": "Nifty 50", "name": "NIFTY", "token": "99926000"},
    "^NSEBANK": {"exch_seg": "NSE", "symbol": "Nifty Bank", "name": "BANKNIFTY", "token": "99926009"},
    "BANKNIFTY": {"exch_seg": "NSE", "symbol": "Nifty Bank", "name": "BANKNIFTY", "token": "99926009"},
    "NIFTY BANK": {"exch_seg": "NSE", "symbol": "Nifty Bank", "name": "BANKNIFTY", "token": "99926009"},
    "FINNIFTY": {"exch_seg": "NSE", "symbol": "Nifty Fin Services", "name": "FINNIFTY", "token": "99926037"},
    "MIDCPNIFTY": {"exch_seg": "NSE", "symbol": "NIFTY MID SELECT", "name": "MIDCPNIFTY", "token": "99926074"},
    "^BSESN": {"exch_seg": "BSE", "symbol": "SENSEX", "name": "SENSEX", "token": "99919000"},
    "SENSEX": {"exch_seg": "BSE", "symbol": "SENSEX", "name": "SENSEX", "token": "99919000"},
}


class AngelOneProvider(MarketDataProvider):
    """
    Angel One SmartAPI Market Data Provider.
    Implements full MarketDataProvider interface for real-time quotes, batch LTP,
    and historical OHLCV candle data with automatic window chunking.
    """

    _WS_EXCHANGE_TO_SEG: Dict[Any, str] = {
        1: "NSE",
        "NSE_CM": "NSE",
        "NSE": "NSE",
        2: "NFO",
        "NSE_FO": "NFO",
        "NFO": "NFO",
        3: "BSE",
        "BSE_CM": "BSE",
        "BSE": "BSE",
        4: "BFO",
        "BSE_FO": "BFO",
        "BFO": "BFO",
        5: "MCX",
        "MCX_FO": "MCX",
        "MCX": "MCX",
        13: "CDS",
        "CDE_FO": "CDS",
        "CDS": "CDS",
    }

    # Process-wide thread-safe serialized gate for SmartAPI historical candle endpoint
    _historical_rate_lock = threading.RLock()
    _last_historical_request_monotonic: Optional[float] = None
    _historical_cooldown_until_monotonic: Optional[float] = None

    # Process-wide thread-safe short-TTL in-memory OHLCV cache
    _ohlcv_cache_lock = threading.Lock()
    _ohlcv_cache: Dict[Tuple[Any, ...], Tuple[float, List[Any]]] = {}

    @staticmethod
    def _resolve_ohlcv_cache_ttl(interval: str) -> float:
        """Returns 300s TTL for daily/weekly/monthly intervals and 30s for intraday."""
        norm = str(interval or "1d").strip().lower()
        if norm in ("1d", "day", "daily", "d", "1w", "1wk", "weekly", "1mo", "monthly"):
            return HISTORICAL_DAILY_WEEKLY_CACHE_TTL_SECONDS
        return HISTORICAL_OHLCV_CACHE_TTL_SECONDS

    @staticmethod
    def _build_ohlcv_cache_key(
        symbol: str,
        exch_seg: str,
        token: str,
        interval: str,
        period: str,
        from_dt: datetime,
        to_dt: datetime,
        *,
        is_explicit_range: bool = False,
    ) -> Tuple[str, str, str, str, str, str, str, str]:
        """
        Builds a normalized cache key.
        Relative period requests use session-date (YYYY-MM-DD) identity so minute
        rollovers do not cause cache misses; explicit date ranges retain minute precision.
        """
        norm_sym = str(symbol or "").strip().upper()
        norm_exch = str(exch_seg or "").strip().upper()
        norm_tok = str(token or "").strip()
        norm_int = str(interval or "1d").strip().lower()
        norm_per = str(period or "3mo").strip().lower()
        if is_explicit_range:
            return (
                norm_sym,
                norm_exch,
                norm_tok,
                norm_int,
                "explicit",
                "explicit",
                from_dt.strftime("%Y-%m-%d %H:%M"),
                to_dt.strftime("%Y-%m-%d %H:%M"),
            )
        return (
            norm_sym,
            norm_exch,
            norm_tok,
            norm_int,
            norm_per,
            "period",
            from_dt.strftime("%Y-%m-%d"),
            to_dt.strftime("%Y-%m-%d"),
        )

    @classmethod
    def reset_historical_rate_limiter_for_testing(cls) -> None:
        """Resets shared historical rate-limiter state for deterministic unit tests."""
        with cls._historical_rate_lock:
            cls._last_historical_request_monotonic = None
            cls._historical_cooldown_until_monotonic = None

    @classmethod
    def reset_ohlcv_cache_for_testing(cls) -> None:
        """Clears shared historical OHLCV cache for deterministic unit tests."""
        with cls._ohlcv_cache_lock:
            cls._ohlcv_cache.clear()

    @staticmethod
    def _clone_ohlcv_items(items: List[Any]) -> List[Any]:
        """Returns safe copies of cached OHLCV/DataFrame items to prevent caller mutation."""
        cloned: List[Any] = []
        for item in items:
            copy_fn = getattr(item, "copy", None)
            if callable(copy_fn):
                try:
                    cloned.append(copy_fn(deep=True))
                    continue
                except TypeError:
                    cloned.append(copy_fn())
                    continue
            cloned.append(copy.copy(item))
        return cloned

    def _get_cached_ohlcv(
        self,
        cache_key: Tuple[Any, ...],
    ) -> Optional[List[Any]]:
        """Returns a safe copy of a fresh cached OHLCV result, or None on miss/expiry."""
        now = time.monotonic()
        cached_copy: Optional[List[Any]] = None
        with self._ohlcv_cache_lock:
            entry = self._ohlcv_cache.get(cache_key)
            if entry is not None:
                expires_at, cached_items = entry
                if now < expires_at:
                    cached_copy = self._clone_ohlcv_items(cached_items)
                else:
                    del self._ohlcv_cache[cache_key]

        with self._stats_lock:
            if cached_copy is not None:
                self.stats["cache_hits"] += 1
            else:
                self.stats["cache_misses"] += 1
        return cached_copy

    def _store_cached_ohlcv(
        self,
        cache_key: Tuple[Any, ...],
        items: List[Any],
        ttl_seconds: Optional[float] = None,
    ) -> None:
        """Stores a validated, non-empty historical OHLCV result with bounded capacity."""
        if not items:
            return
        ttl = HISTORICAL_OHLCV_CACHE_TTL_SECONDS if ttl_seconds is None else max(0.0, float(ttl_seconds))
        now = time.monotonic()
        expires_at = now + ttl
        snapshot = self._clone_ohlcv_items(items)
        with self._ohlcv_cache_lock:
            if len(self._ohlcv_cache) >= HISTORICAL_OHLCV_CACHE_MAX_ENTRIES and cache_key not in self._ohlcv_cache:
                expired_keys = [
                    k for k, (exp_ts, _) in self._ohlcv_cache.items()
                    if now >= exp_ts
                ]
                for k in expired_keys:
                    del self._ohlcv_cache[k]
                while len(self._ohlcv_cache) >= HISTORICAL_OHLCV_CACHE_MAX_ENTRIES:
                    oldest_key = next(iter(self._ohlcv_cache))
                    del self._ohlcv_cache[oldest_key]
            self._ohlcv_cache[cache_key] = (expires_at, snapshot)

    @classmethod
    def _wait_for_historical_gate_locked(cls) -> None:
        """
        Blocks while holding _historical_rate_lock until both minimum pacing
        interval and any active cooldown window have elapsed.
        Re-checks monotonic time after sleeping so newly activated cooldowns
        cannot be bypassed.
        """
        while True:
            now = time.monotonic()
            earliest_allowed = now
            if cls._last_historical_request_monotonic is not None:
                earliest_allowed = max(
                    earliest_allowed,
                    cls._last_historical_request_monotonic + HISTORICAL_MIN_INTERVAL_SECONDS,
                )
            if cls._historical_cooldown_until_monotonic is not None:
                earliest_allowed = max(earliest_allowed, cls._historical_cooldown_until_monotonic)

            wait_seconds = earliest_allowed - now
            if wait_seconds <= 0.0:
                return
            time.sleep(wait_seconds)

    @classmethod
    def _record_historical_rate_limit_cooldown_locked(cls) -> None:
        """Sets a shared cooldown window after a historical rate-limit rejection."""
        cooldown_until = time.monotonic() + HISTORICAL_RATE_LIMIT_COOLDOWN_SECONDS
        if cls._historical_cooldown_until_monotonic is None:
            cls._historical_cooldown_until_monotonic = cooldown_until
        else:
            cls._historical_cooldown_until_monotonic = max(
                cls._historical_cooldown_until_monotonic,
                cooldown_until,
            )

    @staticmethod
    def _is_http_403_rate_limit(response: Any) -> bool:
        """Detects HTTP 403 responses caused by SmartAPI access-rate throttling."""
        fragments: List[str] = []
        raw_text = getattr(response, "text", None)
        if isinstance(raw_text, str) and raw_text.strip():
            fragments.append(raw_text)
        try:
            body = response.json()
            if isinstance(body, dict):
                for key in ("message", "errorcode", "error", "detail"):
                    val = body.get(key)
                    if isinstance(val, str) and val.strip():
                        fragments.append(val)
        except Exception:
            pass
        combined = " ".join(fragments).lower()
        return (
            "exceeding access rate" in combined
            or "too many requests" in combined
            or "ab1021" in combined
        )

    @staticmethod
    def _is_api_rate_limit_rejection(err_code: str, err_msg: str) -> bool:
        """Detects SmartAPI JSON-level rate-limit rejections such as AB1021."""
        code_upper = str(err_code or "").strip().upper()
        msg_upper = str(err_msg or "").strip().upper()
        if code_upper == "AB1021":
            return True
        if "TOO MANY REQUESTS" in msg_upper or "EXCEEDING ACCESS RATE" in msg_upper:
            return True
        if code_upper in ("AB1004", "AB1000") and "RATE" in msg_upper:
            return True
        return False

    def __init__(
        self,
        auth_manager: Optional[AngelAuthManager] = None,
        timeout: float = DEFAULT_HTTP_TIMEOUT,
        max_quote_age_seconds: Optional[float] = None,
        ws_client: Optional[Any] = None,
        ws_cache_ttl_seconds: float = 15.0,
    ) -> None:
        """
        Initializes the provider without eager network login.
        Session creation is deferred until connect() or first authenticated request.
        """
        self.auth_manager = auth_manager or AngelAuthManager.get_instance()
        self.timeout = float(timeout)
        self.max_quote_age_seconds = (
            max(0.0, float(max_quote_age_seconds))
            if max_quote_age_seconds is not None
            else None
        )
        self.logger = logging.getLogger(self.__class__.__name__)
        self._is_connected = False

        # In-memory Instrument Master Caching
        self._instrument_lock = threading.Lock()
        self._instruments_loaded = False
        self._instrument_load_ts = 0.0
        self._instrument_ttl = 86400.0  # 24 hours
        self._nse_equities: Dict[str, Dict[str, Any]] = {}
        self._bse_equities: Dict[str, Dict[str, Any]] = {}
        self._indices: Dict[str, Dict[str, Any]] = {}
        self._derivatives: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._token_to_instrument: Dict[Tuple[str, str], Dict[str, Any]] = {}

        # Quote & LTP Caching (REST in-memory only, TTL 15 seconds)
        self._cache_lock = threading.Lock()
        self._cache_ltp: Dict[str, Tuple[float, float]] = {}  # {symbol: (ts, ltp)}
        self._cache_quotes: Dict[str, Tuple[float, Dict[str, Any]]] = {}  # {symbol: (ts, quote_dict)}
        self._cache_ttl = 15.0
        self._last_latency_ms = 0.0

        # Separate WebSocket Tick Cache (monotonic receive age; never mixed with REST cache)
        self._ws_cache_lock = threading.Lock()
        self._ws_cache_ttl = max(0.0, float(ws_cache_ttl_seconds))
        self._ws_ltp_cache: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._ws_quote_cache: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._ws_client: Optional[Any] = None
        if ws_client is not None:
            self.attach_ws_client(ws_client)

        # Operational statistics
        self._stats_lock = threading.Lock()
        self.stats = {
            "total_requests": 0,
            "success": 0,
            "failure": 0,
            "rate_limit_hits": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "last_error": None,
        }

        self.logger.info("Initialized AngelOneProvider (Lazy Connection Mode).")

    # -------------------------------------------------------------------------
    # Connection Lifecycle
    # -------------------------------------------------------------------------

    def connect(self) -> bool:
        """
        Establishes connection to Angel One SmartAPI.
        Reuses active session from AngelAuthManager or executes login.
        """
        self.logger.info("Connecting AngelOneProvider via AngelAuthManager...")
        if self.auth_manager.is_authenticated:
            self._is_connected = True
            self.logger.info("Reusing existing authenticated Angel One session.")
            return True

        success = self.auth_manager.login()
        self._is_connected = bool(success)
        if success:
            self.logger.info("AngelOneProvider connected successfully.")
        else:
            err = self.auth_manager.last_error or "Authentication failed."
            self.logger.warning(f"AngelOneProvider connection failed: {err}")
            self.stats["last_error"] = err
        return self._is_connected

    def disconnect(self) -> bool:
        """Closes the connection state without destroying global session."""
        self._is_connected = False
        self.logger.info("AngelOneProvider disconnected.")
        return True

    def is_connected(self) -> bool:
        """Returns True if provider is connected and authenticated."""
        return bool(self._is_connected and self.auth_manager and self.auth_manager.is_authenticated)

    # -------------------------------------------------------------------------
    # Instrument Master Engine
    # -------------------------------------------------------------------------

    def load_instruments(
        self,
        force: bool = False,
        raw_data: Optional[List[Dict[str, Any]]] = None
    ) -> bool:
        """
        Loads and indexes the Angel One OpenAPIScripMaster.
        Prevents duplicate downloads and handles memory caching safely.

        Args:
            force: Force refresh even if cache is still within TTL.
            raw_data: Optional pre-fetched scrip list for testing or offline loading.

        Returns:
            bool: True if loaded successfully, False otherwise.
        """
        with self._instrument_lock:
            now = time.time()
            if not force and self._instruments_loaded and (now - self._instrument_load_ts < self._instrument_ttl):
                return True

            if raw_data is not None:
                if not isinstance(raw_data, list):
                    self.logger.error("Scrip master data format invalid (expected list).")
                    return False
                records = raw_data
            else:
                self.logger.info(f"Downloading Angel One Scrip Master from {INSTRUMENT_MASTER_URL}...")
                try:
                    resp = requests.get(INSTRUMENT_MASTER_URL, timeout=30.0, verify=True)
                    if resp.status_code != 200:
                        self.logger.error(f"Failed to download scrip master: HTTP {resp.status_code}.")
                        return False
                    records = resp.json()
                except Exception as e:
                    self.logger.error(f"Error downloading scrip master: {e}")
                    return False

            if not isinstance(records, list):
                self.logger.error("Parsed scrip master payload is not a list.")
                return False

            self._parse_scrip_records(records)
            self._instruments_loaded = True
            self._instrument_load_ts = time.time()
            self.logger.info(
                f"Loaded {len(self._token_to_instrument)} instruments "
                f"(NSE: {len(self._nse_equities)}, BSE: {len(self._bse_equities)})."
            )
            return True

    def _parse_scrip_records(self, records: List[Dict[str, Any]]) -> None:
        """Indexes scrip master records into segment and symbol dictionaries."""
        self._nse_equities.clear()
        self._bse_equities.clear()
        self._indices.clear()
        self._derivatives.clear()
        self._token_to_instrument.clear()

        # Seed static index definitions
        for idx_key, idx_meta in INDEX_SYMBOL_MAP.items():
            self._indices[idx_key.upper()] = idx_meta

        for item in records:
            if not isinstance(item, dict):
                continue

            token = str(item.get("token") or "").strip()
            symbol = str(item.get("symbol") or "").strip().upper()
            name = str(item.get("name") or "").strip().upper()
            exch_seg = str(item.get("exch_seg") or "").strip().upper()
            inst_type = str(item.get("instrumenttype") or "").strip().upper()
            expiry = str(item.get("expiry") or "").strip()

            if not token or not symbol or not exch_seg:
                continue

            clean_record = {
                "token": token,
                "symbol": symbol,
                "name": name,
                "expiry": expiry,
                "strike": str(item.get("strike", "-1.000000")),
                "lotsize": str(item.get("lotsize", "1")),
                "instrumenttype": inst_type,
                "exch_seg": exch_seg,
                "tick_size": str(item.get("tick_size", "5.000000")),
            }

            self._token_to_instrument[(exch_seg, token)] = clean_record

            if exch_seg == "NSE":
                if inst_type in ("AMXIDX", "INDEX") or "INDEX" in symbol:
                    self._indices[symbol] = clean_record
                    if name:
                        self._indices[name] = clean_record
                elif not expiry:
                    # Cash equity
                    if symbol.endswith("-EQ"):
                        base_sym = symbol[:-3]
                        self._nse_equities[base_sym] = clean_record
                        self._nse_equities[symbol] = clean_record
                    else:
                        if name and name not in self._nse_equities:
                            self._nse_equities[name] = clean_record
                        self._nse_equities[symbol] = clean_record
                else:
                    self._derivatives[(exch_seg, symbol)] = clean_record

            elif exch_seg == "BSE":
                if inst_type in ("AMXIDX", "INDEX") or "INDEX" in symbol:
                    self._indices[symbol] = clean_record
                    if name:
                        self._indices[name] = clean_record
                elif not expiry:
                    self._bse_equities[symbol] = clean_record
                    if name and name not in self._bse_equities:
                        self._bse_equities[name] = clean_record
                    # Index scrip code token for numeric BSE lookups
                    if token not in self._bse_equities:
                        self._bse_equities[token] = clean_record
                else:
                    self._derivatives[(exch_seg, symbol)] = clean_record

            elif exch_seg in ("NFO", "BFO", "MCX", "CDS"):
                self._derivatives[(exch_seg, symbol)] = clean_record

    def resolve_instrument(self, symbol: str) -> Optional[Dict[str, Any]]:
        """
        Resolves a symbol string (e.g. RELIANCE.NS, RELIANCE.BO, ^NSEI)
        to an Angel One instrument metadata record.
        Ambiguous or invalid symbols fail safely by returning None.
        """
        if not symbol or not isinstance(symbol, str):
            return None

        clean = symbol.strip().upper()
        if not clean:
            return None

        # Ensure scrip master is loaded
        if not self._instruments_loaded:
            self.load_instruments()

        # 1. Direct Index resolution
        if clean in self._indices:
            return self._indices[clean]
        if clean in INDEX_SYMBOL_MAP:
            return INDEX_SYMBOL_MAP[clean]

        # 2. BSE resolution (.BO or BSE: prefix)
        if clean.endswith(".BO") or clean.startswith("BSE:"):
            base = clean.replace(".BO", "").replace("BSE:", "").strip()
            if base in self._bse_equities:
                return self._bse_equities[base]
            # Check if base is a numeric token
            if ( "BSE", base) in self._token_to_instrument:
                return self._token_to_instrument[("BSE", base)]
            return None

        # 3. NSE resolution (.NS or NSE: prefix or plain symbol)
        if clean.endswith(".NS") or clean.startswith("NSE:"):
            base = clean.replace(".NS", "").replace("NSE:", "").strip()
            if base in self._nse_equities:
                return self._nse_equities[base]
            if f"{base}-EQ" in self._nse_equities:
                return self._nse_equities[f"{base}-EQ"]
            if ("NSE", base) in self._token_to_instrument:
                return self._token_to_instrument[("NSE", base)]
            return None

        # 4. Plain symbol without suffix - default to NSE, check BSE
        if clean in self._nse_equities:
            return self._nse_equities[clean]
        if f"{clean}-EQ" in self._nse_equities:
            return self._nse_equities[f"{clean}-EQ"]
        if clean in self._bse_equities:
            return self._bse_equities[clean]

        # 5. Check derivatives dictionary (segment, symbol)
        for (seg, d_sym), rec in self._derivatives.items():
            if d_sym == clean:
                return rec

        return None

    # -------------------------------------------------------------------------
    # HTTP Request Dispatcher & Error Handler
    # -------------------------------------------------------------------------

    def _send_request(
        self,
        url: str,
        payload: Dict[str, Any],
        is_retry: bool = False
    ) -> Tuple[bool, Optional[Dict[str, Any]], str]:
        """
        Executes an authenticated POST request against Angel One SmartAPI.
        Handles session expiration, rate limiting, and network exceptions.
        Guarantees that credentials and tokens are never logged.
        """
        with self._stats_lock:
            self.stats["total_requests"] += 1

        if not self.auth_manager.is_authenticated:
            if not self.connect():
                err = self.auth_manager.last_error or "Not authenticated"
                return False, None, f"AUTH_ERROR: {err}"

        try:
            headers = self.auth_manager.get_auth_headers()
        except RuntimeError as e:
            return False, None, f"AUTH_ERROR: {e}"

        is_historical_url = (url == CANDLE_URL)
        response = None
        net_err_result: Optional[Tuple[bool, Optional[Dict[str, Any]], str]] = None

        if is_historical_url:
            with self._historical_rate_lock:
                self._wait_for_historical_gate_locked()
                start_t = time.time()
                try:
                    response = requests.post(
                        url,
                        json=payload,
                        headers=headers,
                        timeout=self.timeout,
                        verify=True,
                    )
                    self._last_latency_ms = round((time.time() - start_t) * 1000.0, 2)
                except requests.exceptions.Timeout:
                    net_err_result = (False, None, "TIMEOUT")
                except requests.exceptions.RequestException as e:
                    net_err_result = (False, None, f"NETWORK_ERROR_{type(e).__name__}")
                finally:
                    self.__class__._last_historical_request_monotonic = time.monotonic()

                if response is not None:
                    if response.status_code == 429 or (
                        response.status_code == 403 and self._is_http_403_rate_limit(response)
                    ):
                        self._record_historical_rate_limit_cooldown_locked()
                    elif response.status_code == 200:
                        try:
                            peek_body = response.json()
                            if isinstance(peek_body, dict):
                                s_val = peek_body.get("status")
                                ok_val = (s_val is True) or (str(s_val).strip().lower() in ("true", "success"))
                                if not ok_val and self._is_api_rate_limit_rejection(
                                    str(peek_body.get("errorcode") or ""),
                                    str(peek_body.get("message") or ""),
                                ):
                                    self._record_historical_rate_limit_cooldown_locked()
                        except Exception:
                            pass
        else:
            start_t = time.time()
            try:
                response = requests.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=self.timeout,
                    verify=True,
                )
                self._last_latency_ms = round((time.time() - start_t) * 1000.0, 2)
            except requests.exceptions.Timeout:
                net_err_result = (False, None, "TIMEOUT")
            except requests.exceptions.RequestException as e:
                net_err_result = (False, None, f"NETWORK_ERROR_{type(e).__name__}")

        if net_err_result is not None:
            err_tag = net_err_result[2]
            with self._stats_lock:
                self.stats["failure"] += 1
                if err_tag == "TIMEOUT":
                    self.stats["last_error"] = f"Request timed out after {self.timeout}s."
                else:
                    self.stats["last_error"] = f"Network request error: {err_tag}."
            if err_tag == "TIMEOUT":
                self.logger.warning(f"Angel One request timed out: {url}")
            else:
                self.logger.error(f"Angel One network error: {err_tag}")
            return net_err_result

        # Handle HTTP 401 / Token Expired
        if response.status_code == 401 and not is_retry:
            self.logger.warning("Angel One session token expired. Attempting token refresh...")
            if self.auth_manager.refresh_tokens():
                return self._send_request(url, payload, is_retry=True)
            return False, None, "AUTH_ERROR_TOKEN_EXPIRED"

        # Handle HTTP 429 / Rate Limit (no automatic retry)
        if response.status_code == 429:
            with self._stats_lock:
                self.stats["rate_limit_hits"] += 1
                self.stats["failure"] += 1
                self.stats["last_error"] = "RATE_LIMIT_EXCEEDED: HTTP 429 Too Many Requests."
            self.logger.warning(f"Angel One HTTP 429 Too Many Requests on {url}.")
            return False, None, "RATE_LIMIT_EXCEEDED"

        # Handle HTTP 403 rate-limit throttling separately from non-rate-limit HTTP 403
        if response.status_code == 403 and self._is_http_403_rate_limit(response):
            with self._stats_lock:
                self.stats["rate_limit_hits"] += 1
                self.stats["failure"] += 1
                self.stats["last_error"] = "RATE_LIMIT_EXCEEDED: HTTP 403 exceeding access rate."
            self.logger.warning(f"Angel One HTTP 403 access rate exceeded on {url}.")
            return False, None, "RATE_LIMIT_EXCEEDED"

        if response.status_code != 200:
            with self._stats_lock:
                self.stats["failure"] += 1
                self.stats["last_error"] = f"HTTP_{response.status_code}"
            self.logger.error(f"Angel One API error HTTP {response.status_code}.")
            return False, None, f"HTTP_{response.status_code}"

        try:
            body = response.json()
        except Exception:
            with self._stats_lock:
                self.stats["failure"] += 1
            return False, None, "INVALID_JSON_RESPONSE"

        if not isinstance(body, dict):
            with self._stats_lock:
                self.stats["failure"] += 1
            return False, None, "MALFORMED_RESPONSE_ENVELOPE"

        status_val = body.get("status")
        is_success = (status_val is True) or (str(status_val).strip().lower() in ("true", "success"))

        if not is_success:
            err_code = str(body.get("errorcode") or "")
            err_msg = str(body.get("message") or "Unknown API error")

            # Check for SmartAPI token expiration error codes
            if err_code in ("AG8001", "AB8050") and not is_retry:
                self.logger.warning(f"SmartAPI token error {err_code}. Attempting refresh...")
                if self.auth_manager.refresh_tokens():
                    return self._send_request(url, payload, is_retry=True)
                return False, None, f"AUTH_ERROR_{err_code}"

            if self._is_api_rate_limit_rejection(err_code, err_msg):
                with self._stats_lock:
                    self.stats["rate_limit_hits"] += 1
                    self.stats["failure"] += 1
                    self.stats["last_error"] = f"RATE_LIMIT_EXCEEDED: {err_msg} [{err_code}]"
                self.logger.warning(f"Angel One rate-limit rejection: {err_msg} [{err_code}]")
                return False, None, "RATE_LIMIT_EXCEEDED"

            with self._stats_lock:
                self.stats["failure"] += 1
                self.stats["last_error"] = f"API_ERROR_{err_code}: {err_msg}"
            self.logger.warning(f"Angel One API rejected request: {err_msg} [{err_code}]")
            return False, None, f"API_ERROR_{err_code}"

        with self._stats_lock:
            self.stats["success"] += 1
        return True, body, "SUCCESS"

    # -------------------------------------------------------------------------
    # Live Quotes and LTP (Batch & Single)
    # -------------------------------------------------------------------------

    @staticmethod
    def _parse_finite_positive_float(val: Any) -> Optional[float]:
        """Parses a finite positive float, rejecting bool, None, NaN, Inf, and <= 0."""
        if val is None or isinstance(val, bool):
            return None
        try:
            num = float(val)
        except (ValueError, TypeError):
            return None
        if not math.isfinite(num) or num <= 0.0:
            return None
        return num

    @staticmethod
    def _parse_finite_nonneg_int(val: Any) -> Optional[int]:
        """Parses a finite non-negative int, rejecting bool, None, NaN, Inf, and < 0."""
        if val is None or isinstance(val, bool):
            return None
        try:
            num = float(val)
        except (ValueError, TypeError):
            return None
        if not math.isfinite(num) or num < 0.0:
            return None
        return int(num)

    def _is_quote_payload_stale(self, item: Dict[str, Any], now_ts: Optional[float] = None) -> bool:
        """Checks optional broker exchange feed timestamp against max_quote_age_seconds."""
        if self.max_quote_age_seconds is None or not isinstance(item, dict):
            return False
        raw_ts = item.get("exchFeedTime") or item.get("exchTradeTime") or item.get("timestamp")
        if raw_ts is None:
            return False
        dt = self._parse_candle_timestamp(raw_ts)
        if dt is None:
            return False
        ref_dt = datetime.fromtimestamp(time.time() if now_ts is None else now_ts, tz=IST_TZ).replace(tzinfo=None)
        age = (ref_dt - dt).total_seconds()
        return age > self.max_quote_age_seconds

    # -------------------------------------------------------------------------
    # Optional WebSocket Tick Cache Integration (Stage 2)
    # -------------------------------------------------------------------------

    def attach_ws_client(self, ws_client: Any) -> bool:
        """Attaches an externally-owned WebSocket client callback without connecting it."""
        self.detach_ws_client()
        if ws_client is None or not hasattr(ws_client, "add_callback"):
            return False
        self._ws_client = ws_client
        ws_client.add_callback(self._on_ws_tick)
        return True

    def detach_ws_client(self) -> None:
        """Detaches callback from the WebSocket client without disconnecting the socket."""
        client = self._ws_client
        self._ws_client = None
        if client is not None and hasattr(client, "remove_callback"):
            try:
                client.remove_callback(self._on_ws_tick)
            except Exception:
                pass
        with self._ws_cache_lock:
            self._ws_ltp_cache.clear()
            self._ws_quote_cache.clear()

    def _on_ws_tick(self, event: Any) -> None:
        """Thread-safe ingestion of normalized SmartStream tick events."""
        if not isinstance(event, dict):
            return
        provider = event.get("provider")
        if provider is not None and provider != "angel":
            return
        mode = event.get("subscription_mode")
        if mode not in (1, 2, 3):
            return

        raw_exch = event.get("exchange_type")
        exch_seg = self._WS_EXCHANGE_TO_SEG.get(raw_exch)
        if exch_seg is None:
            exch_seg = self._WS_EXCHANGE_TO_SEG.get(event.get("exchange_name"))
        if exch_seg is None:
            return

        raw_token = event.get("symbol_token")
        if not isinstance(raw_token, str) or not raw_token.strip():
            return
        token = raw_token.strip()

        ltp = self._parse_finite_positive_float(event.get("ltp"))
        if ltp is None:
            return

        recv_mono = time.monotonic()
        exch_ts = event.get("exchange_timestamp")
        key = (exch_seg, token)

        ltp_entry = {
            "ltp": ltp,
            "mode": mode,
            "exchange": exch_seg,
            "token": token,
            "exchange_timestamp": exch_ts,
            "received_monotonic": recv_mono,
        }

        quote_entry: Optional[Dict[str, Any]] = None
        if mode in (2, 3):
            open_p = self._parse_finite_positive_float(event.get("open"))
            high_p = self._parse_finite_positive_float(event.get("high"))
            low_p = self._parse_finite_positive_float(event.get("low"))
            close_src = event.get("closed_price") if "closed_price" in event else event.get("close")
            close_p = self._parse_finite_positive_float(close_src)
            vol = self._parse_finite_nonneg_int(event.get("volume"))
            if (
                open_p is not None
                and high_p is not None
                and low_p is not None
                and close_p is not None
                and vol is not None
            ):
                quote_entry = {
                    "last_price": ltp,
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "close": close_p,
                    "volume": vol,
                    "mode": mode,
                    "exchange": exch_seg,
                    "token": token,
                    "exchange_timestamp": exch_ts,
                    "received_monotonic": recv_mono,
                }

        with self._ws_cache_lock:
            self._ws_ltp_cache[key] = ltp_entry
            if quote_entry is not None:
                self._ws_quote_cache[key] = quote_entry

    def _get_fresh_ws_ltp(self, exch_seg: str, token: str) -> Optional[float]:
        with self._ws_cache_lock:
            entry = self._ws_ltp_cache.get((exch_seg, token))
            if not entry:
                return None
            if (time.monotonic() - entry["received_monotonic"]) >= self._ws_cache_ttl:
                return None
            return entry["ltp"]

    def _get_fresh_ws_quote(self, clean_sym: str, exch_seg: str, token: str) -> Optional[Dict[str, Any]]:
        with self._ws_cache_lock:
            entry = self._ws_quote_cache.get((exch_seg, token))
            if not entry:
                return None
            if (time.monotonic() - entry["received_monotonic"]) >= self._ws_cache_ttl:
                return None
            return {
                "symbol": clean_sym,
                "last_price": entry["last_price"],
                "open": entry["open"],
                "high": entry["high"],
                "low": entry["low"],
                "close": entry["close"],
                "volume": entry["volume"],
                "provider": "AngelOne",
                "source": "websocket",
                "exchange": exch_seg,
                "token": token,
                "exchange_timestamp": entry.get("exchange_timestamp"),
                "depth": {},
                "is_valid": True,
            }

    def get_last_price(self, symbol: str) -> float:
        """
        Retrieves the last traded price (LTP) for a symbol.
        Checks fresh WebSocket cache first when available; otherwise uses Angel One REST.
        Never returns 0.0 as a valid successful price.
        """
        clean_sym = str(symbol or "").strip()

        # Check separate fresh WebSocket LTP cache if instrument is already known
        inst_ws = self.resolve_instrument(clean_sym) if self._ws_ltp_cache else None
        if inst_ws:
            ws_ltp = self._get_fresh_ws_ltp(inst_ws["exch_seg"], inst_ws["token"])
            if ws_ltp is not None and ws_ltp > 0.0:
                return ws_ltp

        now = time.time()

        # Check in-memory LTP cache
        with self._cache_lock:
            if clean_sym in self._cache_ltp:
                ts, cached_ltp = self._cache_ltp[clean_sym]
                if (now - ts < self._cache_ttl) and cached_ltp > 0.0:
                    self.stats["cache_hits"] += 1
                    return cached_ltp

        self.stats["cache_misses"] += 1
        inst = self.resolve_instrument(clean_sym)
        if not inst:
            self.logger.warning(f"Cannot get LTP: Unresolved symbol '{clean_sym}'.")
            return 0.0

        exch_seg = inst["exch_seg"]
        token = inst["token"]

        payload = {
            "mode": "LTP",
            "exchangeTokens": {
                exch_seg: [token]
            }
        }

        success, body, err = self._send_request(QUOTE_URL, payload)
        if not success or not body:
            self.logger.debug(f"Failed to fetch LTP for {clean_sym}: {err}")
            return 0.0

        data_obj = body.get("data")
        if not isinstance(data_obj, dict):
            return 0.0

        fetched = data_obj.get("fetched")
        if not isinstance(fetched, list) or not fetched:
            return 0.0

        first = fetched[0]
        if not isinstance(first, dict) or self._is_quote_payload_stale(first, now_ts=now):
            return 0.0
        raw_ltp = self._parse_finite_positive_float(first.get("ltp"))

        if raw_ltp is None:
            self.logger.warning(f"Invalid or non-positive LTP returned for {clean_sym}.")
            return 0.0

        with self._cache_lock:
            self._cache_ltp[clean_sym] = (now, raw_ltp)

        return raw_ltp

    def get_quote(self, symbol: str) -> Dict[str, Any]:
        """
        Retrieves full market quote (LTP, OHLC, volume, depth) for a symbol.
        Checks fresh complete WebSocket Quote/Snap Quote cache first; otherwise uses REST.
        """
        clean_sym = str(symbol or "").strip()

        inst_ws = self.resolve_instrument(clean_sym) if self._ws_quote_cache else None
        if inst_ws:
            ws_quote = self._get_fresh_ws_quote(clean_sym, inst_ws["exch_seg"], inst_ws["token"])
            if ws_quote is not None:
                return ws_quote

        now = time.time()

        with self._cache_lock:
            if clean_sym in self._cache_quotes:
                ts, cached_q = self._cache_quotes[clean_sym]
                if now - ts < self._cache_ttl:
                    return cached_q

        inst = self.resolve_instrument(clean_sym)
        if not inst:
            self.logger.warning(f"Cannot get quote: Unresolved symbol '{clean_sym}'.")
            return {"symbol": clean_sym, "last_price": 0.0, "is_valid": False}

        exch_seg = inst["exch_seg"]
        token = inst["token"]

        payload = {
            "mode": "FULL",
            "exchangeTokens": {
                exch_seg: [token]
            }
        }

        success, body, err = self._send_request(QUOTE_URL, payload)
        if not success or not body:
            return {"symbol": clean_sym, "last_price": 0.0, "error": err, "is_valid": False}

        data_obj = body.get("data", {})
        fetched = data_obj.get("fetched", [])
        if not fetched or not isinstance(fetched, list):
            return {"symbol": clean_sym, "last_price": 0.0, "error": "EMPTY_FETCHED", "is_valid": False}

        first = fetched[0]
        if not isinstance(first, dict) or self._is_quote_payload_stale(first, now_ts=now):
            return {"symbol": clean_sym, "last_price": 0.0, "error": "STALE_OR_INVALID_QUOTE", "is_valid": False}

        ltp = self._parse_finite_positive_float(first.get("ltp"))
        if ltp is None:
            return {"symbol": clean_sym, "last_price": 0.0, "error": "INVALID_LTP", "is_valid": False}

        open_p = self._parse_finite_positive_float(first.get("open")) or 0.0
        high_p = self._parse_finite_positive_float(first.get("high")) or 0.0
        low_p = self._parse_finite_positive_float(first.get("low")) or 0.0
        close_p = self._parse_finite_positive_float(first.get("close")) or 0.0
        raw_vol = first.get("tradeVolume") if "tradeVolume" in first else first.get("volume")
        vol = self._parse_finite_nonneg_int(raw_vol) if raw_vol is not None else 0
        if vol is None:
            return {"symbol": clean_sym, "last_price": 0.0, "error": "INVALID_VOLUME", "is_valid": False}

        quote = {
            "symbol": clean_sym,
            "last_price": ltp,
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "volume": vol,
            "provider": "AngelOne",
            "exchange": exch_seg,
            "token": token,
            "depth": first.get("depth", {}),
            "is_valid": ltp > 0.0,
        }

        if ltp > 0.0:
            with self._cache_lock:
                self._cache_quotes[clean_sym] = (now, quote)
                self._cache_ltp[clean_sym] = (now, ltp)

        return quote

    def get_volume(self, symbol: str) -> int:
        """Retrieves traded volume for a symbol."""
        q = self.get_quote(symbol)
        return int(q.get("volume") or 0)

    def get_quotes_batch(
        self,
        symbols: List[str],
        mode: str = "LTP"
    ) -> Dict[str, Dict[str, Any]]:
        """
        Fetches quotes in bulk for multiple symbols using a single /quote/ call.
        Groups symbols by exchange segment to construct the official payload structure.
        """
        if not symbols:
            return {}

        exchange_tokens: Dict[str, List[str]] = {}
        token_to_sym: Dict[Tuple[str, str], str] = {}

        for sym in symbols:
            inst = self.resolve_instrument(sym)
            if inst:
                seg = inst["exch_seg"]
                tok = inst["token"]
                exchange_tokens.setdefault(seg, []).append(tok)
                token_to_sym[(seg, tok)] = sym

        if not exchange_tokens:
            return {}

        payload = {
            "mode": mode.upper(),
            "exchangeTokens": exchange_tokens,
        }

        success, body, err = self._send_request(QUOTE_URL, payload)
        if not success or not body:
            return {}

        results: Dict[str, Dict[str, Any]] = {}
        fetched = body.get("data", {}).get("fetched", [])
        now = time.time()

        for item in fetched:
            seg = item.get("exchange")
            tok = str(item.get("symbolToken") or "")
            orig_sym = token_to_sym.get((seg, tok))
            if not orig_sym:
                continue

            if not isinstance(item, dict) or self._is_quote_payload_stale(item, now_ts=now):
                continue
            ltp = self._parse_finite_positive_float(item.get("ltp"))
            if ltp is None:
                continue
            raw_vol = item.get("tradeVolume") if "tradeVolume" in item else item.get("volume")
            vol = self._parse_finite_nonneg_int(raw_vol) if raw_vol is not None else 0
            if vol is None:
                continue

            quote_res = {
                "symbol": orig_sym,
                "last_price": ltp,
                "volume": vol,
                "exchange": seg,
                "token": tok,
                "provider": "AngelOne",
                "is_valid": ltp > 0.0,
            }
            results[orig_sym] = quote_res

            if ltp > 0.0:
                with self._cache_lock:
                    self._cache_ltp[orig_sym] = (now, ltp)
                    self._cache_quotes[orig_sym] = (now, quote_res)

        return results

    # -------------------------------------------------------------------------
    # Historical Candles Engine (getCandleData)
    # -------------------------------------------------------------------------

    def _map_interval(self, interval: str) -> str:
        """Translates project interval string to official SmartAPI interval."""
        norm = str(interval or "1d").strip().lower()
        if norm in INTERVAL_MAP:
            return INTERVAL_MAP[norm]
        upper_norm = norm.upper()
        if upper_norm in INTERVAL_MAX_DAYS:
            return upper_norm
        return "ONE_DAY"

    def _period_to_dates(self, period: str) -> Tuple[datetime, datetime]:
        """Calculates naive IST from_date and to_date based on period string."""
        now_ist = datetime.now(IST_TZ).replace(tzinfo=None)
        norm_p = str(period or "3mo").strip().lower()

        lookback_days = 90
        if norm_p.endswith("d") and norm_p[:-1].isdigit():
            lookback_days = max(1, int(norm_p[:-1]))
        elif norm_p == "1mo":
            lookback_days = 30
        elif norm_p == "2mo":
            lookback_days = 60
        elif norm_p == "3mo":
            lookback_days = 90
        elif norm_p == "6mo":
            lookback_days = 180
        elif norm_p == "1y":
            lookback_days = 365
        elif norm_p == "2y":
            lookback_days = 730
        elif norm_p == "5y":
            lookback_days = 1825
        elif norm_p == "max":
            lookback_days = 2000

        from_date = now_ist - timedelta(days=lookback_days)
        return from_date, now_ist

    @staticmethod
    def _parse_candle_timestamp(raw_ts: Any) -> Optional[datetime]:
        """Parses SmartAPI candle timestamp string into naive IST datetime."""
        if isinstance(raw_ts, datetime):
            if raw_ts.tzinfo is not None:
                return raw_ts.astimezone(IST_TZ).replace(tzinfo=None)
            return raw_ts
        if not isinstance(raw_ts, str):
            return None
        s = raw_ts.strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                return dt.astimezone(IST_TZ).replace(tzinfo=None)
            return dt
        except ValueError:
            pass
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                return datetime.strptime(s, fmt)
            except ValueError:
                continue
        return None

    def get_ohlcv(
        self,
        symbol: str,
        interval: str = "1d",
        period: str = "3mo"
    ) -> List[OHLCV]:
        """
        Retrieves historical or real-time OHLCV candlestick data for a symbol.
        Automatically chunks requests if date window exceeds official endpoint limits.
        """
        return self._get_ohlcv_impl(symbol, interval=interval, period=period, bypass_cache_read=False)

    def _get_ohlcv_impl(
        self,
        symbol: str,
        interval: str = "1d",
        period: str = "3mo",
        *,
        bypass_cache_read: bool = False,
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
    ) -> List[OHLCV]:
        clean_sym = str(symbol or "").strip()
        inst = self.resolve_instrument(clean_sym)
        if not inst:
            self.logger.warning(f"Cannot get OHLCV: Unresolved symbol '{clean_sym}'.")
            return []

        exch_seg = inst["exch_seg"]
        token = inst["token"]
        norm_interval = str(interval or "1d").strip().lower()
        aggregate_kind: Optional[str] = None
        if norm_interval in ("1w", "1wk", "weekly"):
            aggregate_kind = "weekly"
        elif norm_interval in ("1mo", "monthly"):
            aggregate_kind = "monthly"
        smart_interval = self._map_interval(interval)
        is_explicit_range = (from_date is not None and to_date is not None)
        if is_explicit_range:
            from_dt, to_dt = from_date, to_date
        else:
            from_dt, to_dt = self._period_to_dates(period)
        norm_period = str(period or "3mo").strip().lower()
        cache_ttl = self._resolve_ohlcv_cache_ttl(norm_interval)
        cache_key = self._build_ohlcv_cache_key(
            clean_sym,
            exch_seg,
            token,
            norm_interval,
            norm_period,
            from_dt,
            to_dt,
            is_explicit_range=is_explicit_range,
        )
        if not bypass_cache_read:
            cached_result = self._get_cached_ohlcv(cache_key)
            if cached_result is not None:
                return cached_result

        max_window_days = INTERVAL_MAX_DAYS.get(smart_interval, 30)
        total_requested_days = (to_dt - from_dt).days

        all_candles: List[OHLCV] = []
        seen_timestamps = set()
        all_chunks_succeeded = True

        # Controlled date-window chunking
        current_start = from_dt
        while current_start < to_dt:
            current_end = min(to_dt, current_start + timedelta(days=max_window_days))

            payload = {
                "exchange": exch_seg,
                "symboltoken": token,
                "interval": smart_interval,
                "fromdate": current_start.strftime("%Y-%m-%d %H:%M"),
                "todate": current_end.strftime("%Y-%m-%d %H:%M"),
            }

            success, body, err = self._send_request(CANDLE_URL, payload)
            if success and body:
                raw_candles = body.get("data", [])
                if isinstance(raw_candles, list):
                    for bar in raw_candles:
                        if not isinstance(bar, (list, tuple)) or len(bar) < 5:
                            continue
                        dt = self._parse_candle_timestamp(bar[0])
                        if dt is None:
                            continue
                        o = self._parse_finite_positive_float(bar[1])
                        h = self._parse_finite_positive_float(bar[2])
                        l = self._parse_finite_positive_float(bar[3])
                        c = self._parse_finite_positive_float(bar[4])
                        if len(bar) >= 6 and bar[5] is not None:
                            v = self._parse_finite_nonneg_int(bar[5])
                        else:
                            v = 0
                        if o is None or h is None or l is None or c is None or v is None:
                            continue

                        # Candle OHLC consistency verification
                        if h < max(o, c, l) or l > min(o, c, h):
                            continue

                        if dt not in seen_timestamps:
                            seen_timestamps.add(dt)
                            all_candles.append(
                                OHLCV(timestamp=dt, open=o, high=h, low=l, close=c, volume=v)
                            )
            else:
                all_chunks_succeeded = False
                self.logger.debug(
                    f"Candle chunk fetch failed for {clean_sym} "
                    f"({current_start.date()} to {current_end.date()}): {err}"
                )

            if current_end >= to_dt:
                break
            current_start = current_end + timedelta(minutes=1)

        all_candles.sort(key=lambda candle: candle.timestamp)
        result = self._aggregate_ohlcv(all_candles, aggregate_kind) if aggregate_kind is not None else all_candles
        if all_chunks_succeeded and result:
            self._store_cached_ohlcv(cache_key, result, ttl_seconds=cache_ttl)
        return result

    @staticmethod
    def _aggregate_ohlcv(candles: List[OHLCV], period_kind: str) -> List[OHLCV]:
        """Aggregates sorted valid daily OHLCV bars into calendar weekly or monthly bars."""
        if not candles:
            return []
        buckets: Dict[Tuple[int, int], List[OHLCV]] = {}
        for bar in candles:
            if period_kind == "weekly":
                iso = bar.timestamp.isocalendar()
                key = (iso.year, iso.week)
            else:
                key = (bar.timestamp.year, bar.timestamp.month)
            buckets.setdefault(key, []).append(bar)

        aggregated: List[OHLCV] = []
        for _, group in buckets.items():
            aggregated.append(
                OHLCV(
                    timestamp=group[0].timestamp,
                    open=group[0].open,
                    high=max(b.high for b in group),
                    low=min(b.low for b in group),
                    close=group[-1].close,
                    volume=sum(b.volume for b in group),
                )
            )
        return aggregated

    def get_historical(
        self,
        symbol: str,
        interval: str = "1d",
        period: str = "1mo"
    ) -> Any:
        """Retrieves daily/weekly historical OHLCV data."""
        return self.get_ohlcv(symbol, interval=interval, period=period)

    def get_intraday(
        self,
        symbol: str,
        interval: str = "15m",
        period: str = "5d"
    ) -> Any:
        """Retrieves intraday OHLCV candlestick data."""
        return self.get_ohlcv(symbol, interval=interval, period=period)

    # -------------------------------------------------------------------------
    # Pre-Caching & Bulk Pre-Fetch
    # -------------------------------------------------------------------------

    def pre_cache(
        self,
        symbols: List[str],
        interval: str = "1d",
        period: str = "3mo"
    ) -> Dict[str, Any]:
        """
        Pre-caches historical OHLCV candles for multiple symbols honoring interval/period.
        Returns explicit success/failure counts without claiming success for unperformed work.
        """
        if not symbols:
            return {"mode": "historical", "interval": interval, "period": period, "total": 0, "succeeded": 0, "failed": 0}
        succeeded = 0
        failed = 0
        for sym in symbols:
            try:
                candles = self._get_ohlcv_impl(sym, interval=interval, period=period, bypass_cache_read=True)
                if candles:
                    succeeded += 1
                else:
                    failed += 1
            except Exception as e:
                self.logger.debug(f"Angel pre_cache failed for {sym}: {e}")
                failed += 1
        return {
            "mode": "historical",
            "interval": interval,
            "period": period,
            "total": len(symbols),
            "succeeded": succeeded,
            "failed": failed,
        }

    # -------------------------------------------------------------------------
    # Provider Status & Health
    # -------------------------------------------------------------------------

    def get_market_status(self) -> MarketStatus:
        """Determines market status based on Indian standard trading hours."""
        now_ist = datetime.now(IST_TZ)
        weekday = now_ist.weekday()  # 0=Monday, 6=Sunday

        if weekday >= 5:
            return MarketStatus(is_open=False, status_message="MARKET CLOSED (Weekend)")

        # Market trading window: 09:15 to 15:30 IST
        market_open = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
        market_close = now_ist.replace(hour=15, minute=30, second=0, microsecond=0)
        pre_market = now_ist.replace(hour=9, minute=0, second=0, microsecond=0)

        if market_open <= now_ist <= market_close:
            return MarketStatus(is_open=True, status_message="MARKET OPEN (Normal Trading Session)")
        if pre_market <= now_ist < market_open:
            return MarketStatus(is_open=False, status_message="PRE-MARKET SESSION")
        return MarketStatus(is_open=False, status_message="MARKET CLOSED")

    def get_option_chain(self, symbol: str, expiry: str = None) -> Dict[str, Any]:
        """Option chain retrieval stub for Angel One derivative tokens."""
        return {}

    def health(self) -> Dict[str, Any]:
        """Returns health diagnostics dictionary."""
        return {
            "status": "HEALTHY" if self.is_connected() else "DISCONNECTED",
            "provider": "AngelOne",
            "is_authenticated": bool(self.auth_manager and self.auth_manager.is_authenticated),
            "instruments_loaded": bool(self._instruments_loaded),
            "total_instruments": len(self._token_to_instrument),
            "last_latency_ms": self._last_latency_ms,
            "stats": dict(self.stats),
        }

    def latency(self) -> float:
        """Returns last measured API latency in milliseconds."""
        return self._last_latency_ms

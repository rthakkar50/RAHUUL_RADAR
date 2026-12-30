"""
RAHUUL RADAR — Sprint M4.7: Paytm Live Broadcast WebSocket Watchdog
=====================================================================
Production-grade WebSocket reliability for Paytm Money live market data.

Features:
1. Heartbeat monitoring (Ping/Pong tracking with latency logging).
2. Stale connection detection (configurable timeout, default 15s).
3. Automatic reconnect with exponential backoff (1s to 60s max).
4. Duplicate session prevention (singleton + thread lock protection).
5. Automatic subscription restoration after reconnect.
6. Reconnect reason & latency logging (millisecond accuracy).
7. Zero memory leaks / orphan thread prevention (clean thread teardown).
"""

import json
import logging
import math
import struct
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Any

from market.paytm_identity import PaytmWebSocketPreference, PreferenceKey
from market.paytm_quote_packets import (
    decode_equity_quote_packet,
    decode_index_quote_full_packet,
)
try:
    import websocket
except ImportError:
    websocket = None

logger = logging.getLogger("PaytmWebSocket")


class PaytmLiveBroadcast:
    """
    Production-grade WebSocket Provider for Paytm Money.
    Guarantees automatic recovery, heartbeat monitoring, and sub-second subscription restoration.
    """

    WSS_URL = "wss://developer-ws.paytmmoney.com/broadcast/user/v1/data"

    _instance = None
    _singleton_lock = threading.Lock()

    @classmethod
    def get_instance(cls) -> "PaytmLiveBroadcast":
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = PaytmLiveBroadcast()
            return cls._instance

    def __init__(self, stale_timeout: float = 15.0):
        self._lock = threading.Lock()
        self._connecting_lock = threading.Lock()

        self.public_access_token: str = ""
        self.stale_timeout: float = stale_timeout  # Configurable timeout (sec)

        self.ws: Optional[websocket.WebSocketApp] = None
        self.ws_thread: Optional[threading.Thread] = None
        self.monitor_thread: Optional[threading.Thread] = None

        self._connected: bool = False
        self._should_reconnect: bool = False
        self._is_connecting: bool = False
        self._consecutive_auth_failures: int = 0
        self._backoff_seconds: int = 1
        self._reconnect_wakeup = threading.Event()

        self.tick_cache: Dict[str, float] = {}
        self.vol_cache: Dict[str, int] = {}
        self.tick_metadata_cache: Dict[str, Dict[str, Any]] = {}
        self.callbacks: List[Callable[[Dict[str, Any]], None]] = []
        self.subscribed_instruments: set = set()
        # Separate typed registry: never collapse equal security IDs with
        # different exchange/segment/instrument identities.
        self.typed_subscribed_preferences: Dict[PreferenceKey, PaytmWebSocketPreference] = {}
        # Separate typed market observations; never collapse equal security IDs.
        self.typed_tick_cache: Dict[PreferenceKey, float] = {}
        self.typed_vol_cache: Dict[PreferenceKey, int] = {}
        self.typed_tick_metadata_cache: Dict[PreferenceKey, Dict[str, Any]] = {}
        self.typed_tick_quarantine_count: int = 0

        # Heartbeat & Reconnect Metrics
        self.last_msg_time: float = 0.0
        self.last_ping_time: float = 0.0
        self.last_pong_time: float = 0.0
        self.last_ping_latency_ms: float = 0.0

        self.disconnect_timestamp: float = 0.0
        self.last_disconnect_reason: str = "Initial Connection"
        self.reconnect_count: int = 0
        self.cache_hits: int = 0
        self.cache_misses: int = 0

        # Stage-13L Sanitized In-Memory Observability Metrics
        self.last_open_timestamp: Optional[str] = None
        self.subscription_request_count: int = 0
        self.last_subscription_timestamp: Optional[str] = None
        self.frames_received_total: int = 0
        self.market_ticks_received_total: int = 0
        self.last_market_tick_timestamp: Optional[str] = None
        self._last_market_tick_mono: Optional[float] = None
        self.last_pong_timestamp: Optional[str] = None
        self.last_tick_source: Optional[str] = None

    # ── Configuration ────────────────────────────────────────────────────────

    def set_token(self, public_access_token: str):
        with self._lock:
            self.public_access_token = str(public_access_token or "").strip()

    def update_token_and_resume(self, public_access_token: Optional[str]) -> bool:
        """
        Thread-safely installs a verified public_access_token, resets auth-failure
        backoff state, and resumes or refreshes the WebSocket connection without
        spawning duplicate threads or dropping existing subscriptions.
        """
        clean_token = str(public_access_token or "").strip()
        if not clean_token:
            logger.warning("PaytmLiveBroadcast: Missing public_access_token; skipping WebSocket resume.")
            return False

        socket_to_close = None
        should_start = False

        with self._connecting_lock:
            with self._lock:
                token_changed = clean_token != self.public_access_token
                self.public_access_token = clean_token
                self._consecutive_auth_failures = 0
                self._backoff_seconds = 1
                self._should_reconnect = True

                thread_alive = bool(self.ws_thread and self.ws_thread.is_alive())
                if self._connected:
                    if not token_changed:
                        logger.info("PaytmLiveBroadcast: Token unchanged on active session; keeping existing socket.")
                        return True
                    socket_to_close = self.ws
                elif thread_alive:
                    self._reconnect_wakeup.set()
                else:
                    self._is_connecting = False
                    should_start = True

            if should_start:
                self._start_session_locked()

        if socket_to_close is not None:
            try:
                socket_to_close.close()
            except Exception as close_err:
                logger.debug(f"PaytmLiveBroadcast close-for-reauth error: {close_err}")

        logger.info("PaytmLiveBroadcast: Updated public_access_token and synchronized reconnect state.")
        return True

    def add_callback(self, callback: Callable[[Dict[str, Any]], None]):
        with self._lock:
            if callback not in self.callbacks:
                self.callbacks.append(callback)

    def remove_callback(self, callback: Callable[[Dict[str, Any]], None]):
        with self._lock:
            if callback in self.callbacks:
                self.callbacks.remove(callback)

    # ── Connection Management ────────────────────────────────────────────────

    def _start_session_locked(self):
        """Starts WebSocket and watchdog threads; caller must hold self._connecting_lock."""
        with self._lock:
            if not self.public_access_token:
                logger.error("Cannot connect PaytmLiveBroadcast: No public_access_token provided.")
                return
            self._should_reconnect = True
            self._is_connecting = True
            self._reconnect_wakeup.clear()

        # Task 7: Stop previous threads if running to prevent leaks
        self._teardown_threads()

        self.ws_thread = threading.Thread(
            target=self._ws_run_loop,
            name="PaytmWSLoop",
            daemon=True,
        )
        self.ws_thread.start()

        # Task 1 & 2: Start background heartbeat & stale connection watchdog
        self._start_heartbeat_monitor()

    def connect(self):
        """
        Connect to Paytm Money WebSocket.
        Task 4: Prevents duplicate sessions using `_connecting_lock`.
        """
        with self._connecting_lock:
            with self._lock:
                thread_alive = bool(self.ws_thread and self.ws_thread.is_alive())
                if self._connected or (self._is_connecting and thread_alive):
                    logger.debug("WebSocket connect ignored: Session already active or connecting.")
                    return

            self._start_session_locked()

    def disconnect(self):
        """Clean shutdown of WebSocket session and monitoring threads."""
        logger.info("Disconnecting Paytm Money Live Broadcast WebSocket...")
        with self._lock:
            self._should_reconnect = False
            self._connected = False
            self._is_connecting = False
            self.typed_tick_metadata_cache.clear()
            self.typed_tick_cache.clear()
            self.typed_vol_cache.clear()
            self.tick_metadata_cache.clear()
            self.tick_cache.clear()
            self.vol_cache.clear()
            if self.ws:
                try:
                    self.ws.close()
                except Exception:
                    pass
                self.ws = None

        self._teardown_threads()
        logger.info("WebSocket disconnected cleanly.")

    def is_connected(self) -> bool:
        return self._connected

    # ── Main Run Loop & Reconnect (Tasks 3, 6, 7) ────────────────────────────

    def _ws_run_loop(self):
        MAX_AUTH_FAILURES = 5

        while True:
            with self._lock:
                if not self._should_reconnect:
                    break
                token = str(self.public_access_token or "").strip()
                if not token:
                    logger.error("PaytmLiveBroadcast: Missing public_access_token; stopping reconnect loop.")
                    self._should_reconnect = False
                    self._is_connecting = False
                    break

            try:
                url = f"{self.WSS_URL}?x_jwt_token={token}"
                logger.info(f"Connecting to Paytm WebSocket (Attempt #{self.reconnect_count + 1})...")

                self.ws = websocket.WebSocketApp(
                    url,
                    on_open=self._on_open,
                    on_message=self._on_message,
                    on_error=self._on_error,
                    on_close=self._on_close,
                    on_pong=self._on_pong,
                )

                self.last_msg_time = time.time()
                # Task 1: Heartbeat ping every 10s (< stale_timeout 15s) with 5s timeout
                self.ws.run_forever(ping_interval=10, ping_timeout=5)

            except Exception as e:
                logger.error(f"WebSocket execution error: {e}")

            # Connection dropped or run_forever exited
            with self._lock:
                self._connected = False
                self._is_connecting = False
                self.typed_tick_metadata_cache.clear()
                self.typed_tick_cache.clear()
                self.typed_vol_cache.clear()
                self.tick_metadata_cache.clear()
                self.tick_cache.clear()
                self.vol_cache.clear()

                if not self._should_reconnect:
                    break

                self.reconnect_count += 1
                self.disconnect_timestamp = time.time()

                # Check auth failure loop
                if self._backoff_seconds >= 16 and not self._connected:
                    self._consecutive_auth_failures += 1
                    if self._consecutive_auth_failures >= MAX_AUTH_FAILURES:
                        logger.critical(
                            f"🔴 WebSocket: {MAX_AUTH_FAILURES} consecutive auth failures (401). "
                            "Stopping reconnect loop. Please refresh Paytm token."
                        )
                        self._should_reconnect = False
                        break

                wait_s = self._backoff_seconds
                self._backoff_seconds = min(self._backoff_seconds * 2, 60)

            # Task 3: Exponential backoff (1s -> 2s -> 4s ... 60s cap)
            # Task 6: Log reconnect reason & backoff duration
            logger.warning(
                f"⚠️ WebSocket disconnected (Reason: {self.last_disconnect_reason}). "
                f"Reconnecting in {wait_s}s (Attempt #{self.reconnect_count})..."
            )
            self._reconnect_wakeup.wait(timeout=wait_s)
            self._reconnect_wakeup.clear()

    # ── Task 1 & 2: Heartbeat & Stale Watchdog ────────────────────────────────

    def _check_stale_once(self, now: Optional[float] = None) -> bool:
        """Checks whether an actively subscribed socket has exceeded stale_timeout."""
        with self._lock:
            if not self._connected or self.last_msg_time == 0.0:
                return False
            if not self.subscribed_instruments:
                return False
            last_ts = self.last_msg_time

        current = time.time() if now is None else now
        elapsed = current - last_ts
        if elapsed > self.stale_timeout:
            reason = (
                f"Stale connection detected: No market ticks for {elapsed:.1f}s "
                f"(timeout threshold: {self.stale_timeout:.1f}s)"
            )
            logger.error(f"🔴 {reason}. Forcing socket reconnect...")
            self.last_disconnect_reason = reason
            if self.ws:
                try:
                    self.ws.close()
                except Exception as close_err:
                    logger.debug(f"Socket force-close error: {close_err}")
            return True
        return False

    def _start_heartbeat_monitor(self):
        if self.monitor_thread and self.monitor_thread.is_alive():
            return

        def watchdog_loop():
            logger.info(f"Started WebSocket Watchdog (stale_timeout={self.stale_timeout}s).")
            while self._should_reconnect:
                time.sleep(3)
                self._check_stale_once()

        self.monitor_thread = threading.Thread(
            target=watchdog_loop,
            name="PaytmWSWatchdog",
            daemon=True,
        )
        self.monitor_thread.start()

    # ── WebSocket Callbacks ──────────────────────────────────────────────────

    def _on_open(self, ws):
        now = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._connected = True
            self._is_connecting = False
            self._backoff_seconds = 1
            self._consecutive_auth_failures = 0
            self.last_msg_time = now
            self.last_open_timestamp = now_iso

        # Task 6: Log reconnect latency
        if self.disconnect_timestamp > 0:
            reconnect_latency_ms = (now - self.disconnect_timestamp) * 1000.0
            logger.info(
                f"🟢 WebSocket reconnected successfully! Latency: {reconnect_latency_ms:.1f}ms "
                f"(Reason was: {self.last_disconnect_reason})"
            )
        else:
            logger.info("🟢 Paytm Money Live Broadcast connected successfully.")

        # Task 5: Restore subscriptions automatically
        with self._lock:
            subs = list(self.subscribed_instruments)
            typed_subs = list(self.typed_subscribed_preferences.values())
        if subs:
            logger.info(f"🔄 Automatically restoring subscriptions for {len(subs)} instruments: {subs[:10]}...")
            self._send_subscription(subs, "SUBSCRIBE")
        if typed_subs:
            logger.info(
                "🔄 Automatically restoring %s typed Paytm preference identities.",
                len(typed_subs),
            )
            self._send_typed_subscription(typed_subs, "ADD")

    def _on_pong(self, ws, message):
        now = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self.last_pong_time = now
            self.last_msg_time = now
            self.last_pong_timestamp = now_iso
        if self.last_ping_time > 0:
            self.last_ping_latency_ms = (now - self.last_ping_time) * 1000.0
            logger.debug(f"WebSocket Pong received. Latency: {self.last_ping_latency_ms:.1f}ms")

    # Official Paytm Money / NSE 1980-01-01T00:00:00Z epoch offset (pyPMClient epochConverterUtil)
    PAYTM_EPOCH_OFFSET: int = 315532800

    # Official packet byte sizes: 1 byte mode + payload bytes
    PACKET_SIZES: Dict[int, int] = {
        61: 23,   # Equity LTP: 1 + 22
        64: 23,   # Index LTP: 1 + 22
        62: 67,   # Equity QUOTE: 1 + 66
        63: 175,  # Equity FULL: 1 + 174
        65: 43,   # Index QUOTE: 1 + 42
        66: 39,   # Index FULL: 1 + 38
    }

    @classmethod
    def _extract_exchange_timestamp(cls, item: Dict[str, Any]) -> Optional[Any]:
        """
        Extracts and validates an authentic exchange timestamp from a raw tick item.
        Returns the genuine timestamp value if verified, or None if missing/malformed.
        Never invents or substitutes local observation times.
        """
        if not isinstance(item, dict):
            return None

        # Priority of authentic exchange timestamp fields
        raw = (
            item.get("last_trade_time")
            if item.get("last_trade_time") is not None
            else item.get("last_update_time")
            if item.get("last_update_time") is not None
            else item.get("exchange_timestamp")
            if item.get("exchange_timestamp") is not None
            else item.get("timestamp")
        )

        if raw is None or raw == "" or isinstance(raw, bool):
            return None

        # 1. Numeric timestamp (seconds or milliseconds)
        if isinstance(raw, (int, float)):
            if not math.isfinite(raw) or raw <= 0:
                return None
            # Disallow uninitialized Paytm offset epoch (raw_ts == 0 -> 315532800)
            if raw == cls.PAYTM_EPOCH_OFFSET:
                return None
            return raw

        # 2. String representation (ISO 8601 or numeric string)
        if isinstance(raw, str):
            clean = raw.strip()
            if not clean:
                return None
            # Check numeric string
            try:
                val_float = float(clean)
                if math.isfinite(val_float) and val_float > 0:
                    if val_float == cls.PAYTM_EPOCH_OFFSET:
                        return None
                    return int(val_float) if val_float.is_integer() else val_float
            except (ValueError, TypeError, OverflowError):
                pass

            # Check ISO 8601 string
            try:
                iso_clean = clean.replace("Z", "+00:00")
                datetime.fromisoformat(iso_clean)
                return clean
            except (ValueError, TypeError):
                return None

        return None

    @classmethod
    def _to_datetime_utc(cls, ts: Any) -> Optional[datetime]:
        """Converts valid timestamp representation to UTC datetime for ordering comparisons."""
        if ts is None or isinstance(ts, bool):
            return None
        if isinstance(ts, datetime):
            return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)
        if isinstance(ts, (int, float)):
            try:
                val = float(ts)
                if math.isfinite(val) and val > 0:
                    if val >= 1e12:
                        val /= 1000.0
                    return datetime.fromtimestamp(val, tz=timezone.utc)
            except (ValueError, TypeError, OverflowError, OSError):
                return None
        if isinstance(ts, str):
            clean = ts.strip()
            if not clean:
                return None
            try:
                val = float(clean)
                if math.isfinite(val) and val > 0:
                    if val >= 1e12:
                        val /= 1000.0
                    return datetime.fromtimestamp(val, tz=timezone.utc)
            except (ValueError, TypeError, OverflowError):
                pass
            try:
                dt = datetime.fromisoformat(clean.replace("Z", "+00:00"))
                return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
            except (ValueError, TypeError):
                return None
        return None

    @classmethod
    def _is_timestamp_older(cls, ts1: Any, ts2: Any) -> bool:
        """Returns True if ts1 is strictly older than ts2."""
        if isinstance(ts1, (int, float)) and isinstance(ts2, (int, float)):
            return ts1 < ts2
        dt1 = cls._to_datetime_utc(ts1)
        dt2 = cls._to_datetime_utc(ts2)
        if dt1 is not None and dt2 is not None:
            return dt1 < dt2
        return False

    @classmethod
    def parse_binary_packets(cls, raw_data: Any) -> List[Dict[str, Any]]:
        """
        Parses official Paytm Money binary WebSocket broadcast frames.
        Decodes LTP modes 61/64, Equity Quote/Full modes 62/63, and
        Index Quote/Full modes 65/66. Quote/Full observations are marked
        typed-only and must not update the legacy bare-ID cache.
        Returns only validated, complete packet observations.
        """
        if not raw_data:
            return []

        try:
            buf = memoryview(raw_data) if isinstance(raw_data, (bytes, bytearray, memoryview)) else memoryview(bytes(raw_data))
        except Exception:
            return []

        total_len = len(buf)
        offset = 0
        ticks: List[Dict[str, Any]] = []

        while offset < total_len:
            mode_byte = buf[offset]
            if mode_byte not in cls.PACKET_SIZES:
                logger.debug(f"Stopping binary parse: unrecognized packet mode {mode_byte} at offset {offset}/{total_len}")
                break

            pkt_len = cls.PACKET_SIZES[mode_byte]
            if offset + pkt_len > total_len:
                logger.debug(f"Stopping binary parse: truncated packet mode {mode_byte} (need {pkt_len}, remaining {total_len - offset})")
                break

            if mode_byte in (61, 64):
                try:
                    p_mode, ltp, raw_ts, sec_id, tradable, m_val, chg_abs, chg_pct = struct.unpack_from("<BfIIBBff", buf, offset)
                    if math.isfinite(ltp) and ltp > 0.0 and sec_id > 0 and tradable in (0, 1):
                        chg_a = round(float(chg_abs), 2) if math.isfinite(chg_abs) else 0.0
                        chg_p = round(float(chg_pct), 2) if math.isfinite(chg_pct) else 0.0
                        time_field = "last_trade_time" if p_mode == 61 else "last_update_time"
                        tick = {
                            "security_id": str(sec_id),
                            "last_price": round(float(ltp), 2),
                            # Keep the binary packet class for strict typed routing.
                            "_paytm_packet_kind": "EQUITY" if p_mode == 61 else "INDEX",
                            time_field: int(raw_ts + cls.PAYTM_EPOCH_OFFSET),
                            "tradable": int(tradable),
                            "mode": int(m_val),
                            "change_absolute": chg_a,
                            "change_percent": chg_p,
                        }
                        ticks.append(tick)
                except Exception as unpack_err:
                    logger.debug(f"Failed unpacking binary LTP packet at offset {offset}: {unpack_err}")

            elif mode_byte in (62, 63):
                try:
                    tick = decode_equity_quote_packet(buf[offset : offset + pkt_len])
                    raw_trade_time = tick.pop("raw_trade_time", None)
                    if raw_trade_time is not None:
                        tick["last_trade_time"] = int(raw_trade_time + cls.PAYTM_EPOCH_OFFSET)
                    tick["_paytm_packet_kind"] = "EQUITY"
                    tick["_paytm_mode_type"] = "QUOTE" if mode_byte == 62 else "FULL"
                    # These frames are consumed only by the typed cache path;
                    # do not change legacy bare-security-ID cache semantics.
                    tick["_paytm_typed_only"] = True
                    ticks.append(tick)
                except Exception as unpack_err:
                    logger.debug(f"Failed unpacking binary Equity Quote/Full packet at offset {offset}: {unpack_err}")

            elif mode_byte in (65, 66):
                try:
                    tick = decode_index_quote_full_packet(buf[offset : offset + pkt_len])
                    raw_update_time = tick.pop("raw_update_time", None)
                    if raw_update_time is not None:
                        tick["last_update_time"] = int(raw_update_time + cls.PAYTM_EPOCH_OFFSET)
                    tick["_paytm_packet_kind"] = "INDEX"
                    tick["_paytm_mode_type"] = "QUOTE" if mode_byte == 65 else "FULL"
                    tick["_paytm_typed_only"] = True
                    ticks.append(tick)
                except Exception as unpack_err:
                    logger.debug(f"Failed unpacking binary Index Quote/Full packet at offset {offset}: {unpack_err}")

            offset += pkt_len

        return ticks

    def _resolve_typed_preference_for_tick(
        self, item: Dict[str, Any], *, packet_kind_verified: bool = False
    ) -> Optional[PaytmWebSocketPreference]:
        """Resolve a tick only when packet kind selects one active typed preference.

        The binary parser adds packet-kind and mode markers only for decoded
        binary classes. They are not accepted from arbitrary JSON input. Caller
        holds self._lock. Missing or ambiguous matches fail closed.
        """
        security_id = str(item.get("security_id") or "").strip()
        if not security_id:
            return None

        candidates = [
            preference
            for preference in self.typed_subscribed_preferences.values()
            if preference.identity.security_id == security_id
        ]
        if not candidates:
            return None

        if not packet_kind_verified:
            self.typed_tick_quarantine_count += 1
            return None

        packet_kind = item.get("_paytm_packet_kind")
        if not isinstance(packet_kind, str):
            self.typed_tick_quarantine_count += 1
            return None
        packet_kind = packet_kind.strip().upper()
        if packet_kind not in {"EQUITY", "INDEX"}:
            self.typed_tick_quarantine_count += 1
            return None

        mode_type = item.get("_paytm_mode_type", "LTP")
        if not isinstance(mode_type, str):
            self.typed_tick_quarantine_count += 1
            return None
        mode_type = mode_type.strip().upper()
        if mode_type not in {"LTP", "QUOTE", "FULL"}:
            self.typed_tick_quarantine_count += 1
            return None

        matches = [
            preference
            for preference in candidates
            if preference.scrip_type == packet_kind
            and preference.mode_type == mode_type
        ]
        if len(matches) != 1:
            self.typed_tick_quarantine_count += 1
            return None
        return matches[0]

    def _on_message(self, ws, message):
        self.last_msg_time = time.time()
        with self._lock:
            self.frames_received_total += 1
        try:
            data: Optional[Dict[str, Any]] = None
            items: List[Dict[str, Any]] = []
            packet_kind_verified = False

            # 1. Text message
            if isinstance(message, str):
                try:
                    parsed = json.loads(message)
                    if isinstance(parsed, dict):
                        data = parsed
                        items = parsed.get("data", [])
                    elif isinstance(parsed, list):
                        data = {"data": parsed}
                        items = parsed
                except json.JSONDecodeError:
                    return

            # 2. Binary message: bytes / bytearray / memoryview
            elif isinstance(message, (bytes, bytearray, memoryview)):
                raw_bytes = bytes(message)
                stripped = raw_bytes.lstrip(b" \t\r\n")

                # Explicitly recognizable UTF-8 JSON object or array
                if stripped.startswith(b"{") or stripped.startswith(b"["):
                    try:
                        text = raw_bytes.decode("utf-8")
                        parsed = json.loads(text)
                        if isinstance(parsed, dict):
                            data = parsed
                            items = parsed.get("data", [])
                        elif isinstance(parsed, list):
                            data = {"data": parsed}
                            items = parsed
                    except Exception:
                        return
                else:
                    # Official Paytm binary market broadcast frame
                    decoded_ticks = self.parse_binary_packets(raw_bytes)
                    if not decoded_ticks:
                        return
                    items = decoded_ticks
                    data = {"data": decoded_ticks}
                    packet_kind_verified = True

            if not data or not isinstance(data, dict):
                return

            if isinstance(items, list):
                recv_utc = datetime.now(timezone.utc).isoformat()
                recv_mono = time.monotonic()

                with self._lock:
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        sec_id = item.get("security_id")
                        if sec_id is None:
                            continue
                        sec_str = str(sec_id).strip()
                        if not sec_str:
                            continue

                        # Resolve typed identity only from the binary packet kind.
                        # Text/JSON messages cannot claim this internal marker.
                        typed_preference = self._resolve_typed_preference_for_tick(
                            item, packet_kind_verified=packet_kind_verified
                        )
                        typed_key = (
                            typed_preference.preference_key
                            if typed_preference is not None
                            else None
                        )

                        # Extract and validate price (must be positive finite number)
                        ltp = item.get("last_price", item.get("lastPrice", item.get("ltp")))
                        valid_price: Optional[float] = None
                        if ltp is not None and not isinstance(ltp, bool):
                            try:
                                p_float = float(ltp)
                                if math.isfinite(p_float) and p_float > 0.0:
                                    valid_price = round(p_float, 2)
                            except (ValueError, TypeError, OverflowError):
                                valid_price = None

                        # Equity Quote/Full observations are typed-only: keep
                        # their volume out of the legacy bare-ID compatibility cache.
                        typed_only = item.get("_paytm_typed_only") is True and packet_kind_verified
                        parsed_volume: Optional[int] = None
                        vol = item.get("volume", item.get("traded_volume"))
                        if vol is not None and not isinstance(vol, bool):
                            try:
                                v_int = int(vol)
                                if v_int >= 0:
                                    parsed_volume = v_int
                                    if not typed_only:
                                        self.vol_cache[sec_str] = v_int
                            except (ValueError, TypeError, OverflowError):
                                pass

                        # Invalid price ticks must never overwrite a previously valid price
                        if valid_price is None:
                            continue

                        # Extract authentic exchange timestamp (or None)
                        exchange_ts = self._extract_exchange_timestamp(item)

                        # Typed cache ordering is scoped to the full preference key.
                        # It is deliberately independent of the compatibility ID cache.
                        if typed_preference is not None and typed_key is not None:
                            typed_existing = self.typed_tick_metadata_cache.get(typed_key)
                            typed_drop = False
                            if typed_existing is not None:
                                typed_existing_ts = typed_existing.get("exchange_timestamp")
                                if (
                                    typed_existing_ts is not None
                                    and exchange_ts is not None
                                    and self._is_timestamp_older(exchange_ts, typed_existing_ts)
                                ):
                                    typed_drop = True
                                elif (
                                    typed_existing_ts is not None
                                    and exchange_ts is not None
                                    and exchange_ts == typed_existing_ts
                                    and valid_price == typed_existing.get("price")
                                ):
                                    # Quote/Full carries cumulative volume. A volume
                                    # change is meaningful even when price/time are flat.
                                    previous_volume = typed_existing.get("volume")
                                    if (
                                        typed_preference.mode_type == "LTP"
                                        or parsed_volume is None
                                        or parsed_volume == previous_volume
                                    ):
                                        typed_drop = True

                            if not typed_drop:
                                if parsed_volume is not None:
                                    self.typed_vol_cache[typed_key] = parsed_volume
                                typed_meta = {
                                    "security_id": sec_str,
                                    "identity_key": typed_preference.identity.identity_key,
                                    "preference_key": typed_key,
                                    "exchange_type": typed_preference.exchange_type,
                                    "scrip_type": typed_preference.scrip_type,
                                    "price": valid_price,
                                    "source": "PAYTM_WEBSOCKET_TYPED",
                                    "exchange_timestamp": exchange_ts,
                                    "received_at_utc": recv_utc,
                                    "received_monotonic": recv_mono,
                                }
                                if typed_key in self.typed_vol_cache:
                                    typed_meta["volume"] = self.typed_vol_cache[typed_key]
                                self.typed_tick_cache[typed_key] = valid_price
                                self.typed_tick_metadata_cache[typed_key] = typed_meta

                        # Dormant typed-only Quote/Full packets must not alter
                        # legacy bare-ID LTP/volume/metadata caches.
                        if typed_only:
                            continue

                        # Out-of-order & duplicate tick detection
                        existing_meta = self.tick_metadata_cache.get(sec_str)
                        if existing_meta is not None:
                            existing_ts = existing_meta.get("exchange_timestamp")
                            # Detect out-of-order tick
                            if (
                                existing_ts is not None
                                and exchange_ts is not None
                                and self._is_timestamp_older(exchange_ts, existing_ts)
                            ):
                                logger.debug(
                                    f"Dropping out-of-order tick for {sec_str}: "
                                    f"incoming={exchange_ts} < cached={existing_ts}"
                                )
                                continue

                            # Detect duplicate tick (same timestamp and same price)
                            if (
                                existing_ts is not None
                                and exchange_ts is not None
                                and exchange_ts == existing_ts
                                and valid_price == existing_meta.get("price")
                            ):
                                continue

                        # Update legacy tick cache (float)
                        self.tick_cache[sec_str] = valid_price

                        # Update observation metadata cache
                        meta_record = {
                            "security_id": sec_str,
                            "price": valid_price,
                            "source": "PAYTM_WEBSOCKET",
                            "exchange_timestamp": exchange_ts,
                            "received_at_utc": recv_utc,
                            "received_monotonic": recv_mono,
                        }
                        if sec_str in self.vol_cache:
                            meta_record["volume"] = self.vol_cache[sec_str]

                        self.tick_metadata_cache[sec_str] = meta_record
                        self.market_ticks_received_total += 1
                        self.last_market_tick_timestamp = recv_utc
                        self._last_market_tick_mono = recv_mono
                        self.last_tick_source = "PAYTM_WEBSOCKET"

                    callbacks_snapshot = list(self.callbacks)

            for cb in callbacks_snapshot:
                try:
                    cb(data)
                except Exception as e:
                    logger.error(f"Error in WebSocket callback: {e}")

        except Exception as e:
            logger.error(f"Error processing WebSocket message: {e}")

    @staticmethod
    def _sanitize_reason(reason: Any) -> str:
        text = str(reason or "").strip()
        if not text:
            return "Unknown"
        import re
        text = re.sub(r"x_jwt_token=[^&\s'\"]+", "x_jwt_token=<REDACTED>", text)
        text = re.sub(r"Bearer\s+[A-Za-z0-9\-_\.]+", "Bearer <REDACTED>", text, flags=re.IGNORECASE)
        return text[:240]

    def _on_error(self, ws, error):
        with self._lock:
            self._connected = False
            self._is_connecting = False
            self.typed_tick_metadata_cache.clear()
            self.typed_tick_cache.clear()
            self.typed_vol_cache.clear()
            self.tick_metadata_cache.clear()
            self.tick_cache.clear()
            self.vol_cache.clear()
            self.last_disconnect_reason = f"Socket Error: {self._sanitize_reason(error)}"
        logger.error(f"WebSocket Error: {self.last_disconnect_reason}")

    def _on_close(self, ws, close_status_code, close_msg):
        with self._lock:
            self._connected = False
            self._is_connecting = False
            self.typed_tick_metadata_cache.clear()
            self.typed_tick_cache.clear()
            self.typed_vol_cache.clear()
            self.tick_metadata_cache.clear()
            self.tick_cache.clear()
            self.vol_cache.clear()
            self.last_disconnect_reason = self._sanitize_reason(
                f"Socket Closed (code={close_status_code}, msg={close_msg})"
            )
        logger.warning(f"WebSocket Closed: code={close_status_code}, msg={close_msg}")

    # ── Task 5: Subscription Management ──────────────────────────────────────

    # Verified NSE Index Security IDs (Paytm Money OpenAPI / pyPMClient / dhanhq index scrips)
    # 13: NIFTY 50 / ^NSEI, 25: BANKNIFTY / ^NSEBANK, 27: FINNIFTY, 442: MIDCPNIFTY
    NSE_INDEX_SECURITY_IDS = {"13", "25", "27", "442"}

    @classmethod
    def _format_preference(cls, sid: Any, action_type: str = "ADD") -> Optional[Dict[str, str]]:
        """
        Formats a security ID into the official Paytm Money structured preference dictionary:
        {
            "actionType": "ADD" or "REMOVE",
            "modeType": "LTP",
            "scripType": "INDEX" or "EQUITY",
            "exchangeType": "NSE",
            "scripId": str(sid),
        }
        Returns None for empty, whitespace, BSE-qualified, or invalid identifiers.
        """
        if sid is None:
            return None
        clean = str(sid).strip()
        if not clean or any(c.isspace() for c in clean):
            return None
        if clean.upper().startswith("BSE:"):
            return None
        scrip_type = "INDEX" if clean in cls.NSE_INDEX_SECURITY_IDS else "EQUITY"
        return {
            "actionType": action_type,
            "modeType": "LTP",
            "scripType": scrip_type,
            "exchangeType": "NSE",
            "scripId": clean,
        }

    def subscribe_preferences(
        self, preferences: List[PaytmWebSocketPreference]
    ) -> bool:
        """Register explicit typed preferences without using ID-only routing.

        Each preference must already contain a caller-verified exchange and
        WebSocket scripType. This method performs no Security Master mapping.
        Descriptors are retained while disconnected and replayed on reconnect.
        The legacy ID-only caches are not populated or consulted by this API.
        """
        if preferences is None:
            raise TypeError("preferences must be a list of PaytmWebSocketPreference values")
        try:
            requested = list(preferences)
        except TypeError as exc:
            raise TypeError("preferences must be iterable") from exc
        if any(not isinstance(item, PaytmWebSocketPreference) for item in requested):
            raise TypeError("every preference must be a PaytmWebSocketPreference")

        unique: Dict[PreferenceKey, PaytmWebSocketPreference] = {}
        for preference in requested:
            unique.setdefault(preference.preference_key, preference)

        with self._lock:
            new_preferences = [
                preference
                for key, preference in unique.items()
                if key not in self.typed_subscribed_preferences
            ]
            self.typed_subscribed_preferences.update(
                (preference.preference_key, preference)
                for preference in new_preferences
            )
            connected = self._connected

        if connected and new_preferences:
            return self._send_typed_subscription(new_preferences, "ADD")
        return True

    def unsubscribe_preferences(
        self, preferences: List[PaytmWebSocketPreference]
    ) -> bool:
        """Remove only the exact typed preference identities supplied."""
        if preferences is None:
            raise TypeError("preferences must be a list of PaytmWebSocketPreference values")
        try:
            requested = list(preferences)
        except TypeError as exc:
            raise TypeError("preferences must be iterable") from exc
        if any(not isinstance(item, PaytmWebSocketPreference) for item in requested):
            raise TypeError("every preference must be a PaytmWebSocketPreference")

        keys = {preference.preference_key for preference in requested}
        with self._lock:
            removed = [
                self.typed_subscribed_preferences.pop(key)
                for key in keys
                if key in self.typed_subscribed_preferences
            ]
            connected = self._connected

        if connected and removed:
            return self._send_typed_subscription(removed, "REMOVE")
        return True

    def _send_typed_subscription(
        self,
        preferences: List[PaytmWebSocketPreference],
        action_type: str,
    ) -> bool:
        """Send explicit typed preferences, deduplicating only full identity keys."""
        if not self.ws or not self._connected:
            return False

        payload_by_key: Dict[PreferenceKey, Dict[str, str]] = {}
        for preference in preferences:
            if not isinstance(preference, PaytmWebSocketPreference):
                raise TypeError("every preference must be a PaytmWebSocketPreference")
            payload_by_key.setdefault(
                preference.preference_key,
                preference.to_payload(action_type=action_type),
            )
        if not payload_by_key:
            return True

        try:
            self.ws.send(json.dumps(list(payload_by_key.values())))
            with self._lock:
                self.subscription_request_count += 1
                self.last_subscription_timestamp = datetime.now(timezone.utc).isoformat()
            logger.debug(
                "Sent typed Paytm %s for %s identities.",
                action_type,
                len(payload_by_key),
            )
            return True
        except Exception as exc:
            logger.error("Failed to send typed Paytm %s command: %s", action_type, exc)
            return False

    def subscribe(self, security_ids: List[str]):
        """Subscribe to a list of security IDs"""
        with self._lock:
            new_ids: List[str] = []
            for sid in security_ids:
                if sid is None:
                    continue
                clean = str(sid).strip()
                if not clean or any(c.isspace() for c in clean):
                    continue
                if clean.upper().startswith("BSE:"):
                    continue
                if clean not in self.subscribed_instruments and clean not in new_ids:
                    new_ids.append(clean)
                    self.subscribed_instruments.add(clean)

            if not new_ids:
                return

        if self._connected:
            self._send_subscription(new_ids, "SUBSCRIBE")

    def unsubscribe(self, security_ids: List[str]):
        """Unsubscribe from a list of security IDs"""
        with self._lock:
            remove_ids: List[str] = []
            for sid in security_ids:
                if sid is None:
                    continue
                clean = str(sid).strip()
                if not clean:
                    continue
                if clean in self.subscribed_instruments and clean not in remove_ids:
                    remove_ids.append(clean)
                    self.subscribed_instruments.discard(clean)

            if not remove_ids:
                return

        if self._connected:
            self._send_subscription(remove_ids, "UNSUBSCRIBE")

    def _send_subscription(self, security_ids: List[str], action: str):
        """Send subscription payload. Action = 'SUBSCRIBE'/'ADD' or 'UNSUBSCRIBE'/'REMOVE'"""
        if not self.ws or not self._connected:
            return

        action_type = "REMOVE" if str(action).strip().upper() in ("UNSUBSCRIBE", "REMOVE") else "ADD"

        prefs: List[Dict[str, str]] = []
        seen_scrip_ids: set = set()
        for sid in security_ids:
            pref = self._format_preference(sid, action_type=action_type)
            if pref and pref["scripId"] not in seen_scrip_ids:
                seen_scrip_ids.add(pref["scripId"])
                prefs.append(pref)

        if not prefs:
            return

        try:
            self.ws.send(json.dumps(prefs))
            with self._lock:
                self.subscription_request_count += 1
                self.last_subscription_timestamp = datetime.now(timezone.utc).isoformat()
            logger.debug(f"Sent {action_type} for {len(prefs)} instruments.")
        except Exception as e:
            logger.error(f"Failed to send {action_type} command: {e}")

    def get_diagnostics(self) -> Dict[str, Any]:
        """Returns sanitized in-memory WebSocket connection and tick observability metrics."""
        with self._lock:
            age_sec: Optional[float] = None
            if self._last_market_tick_mono is not None:
                age_sec = round(max(0.0, time.monotonic() - self._last_market_tick_mono), 2)
            return {
                "websocket_connected": bool(self._connected),
                "last_open_timestamp": self.last_open_timestamp,
                "active_subscription_count": len(self.subscribed_instruments),
                "subscription_request_count": self.subscription_request_count,
                "last_subscription_timestamp": self.last_subscription_timestamp,
                "frames_received_total": self.frames_received_total,
                "market_ticks_received_total": self.market_ticks_received_total,
                "last_market_tick_timestamp": self.last_market_tick_timestamp,
                "last_market_tick_age_seconds": age_sec,
                "last_pong_timestamp": self.last_pong_timestamp,
                "last_disconnect_reason": self._sanitize_reason(self.last_disconnect_reason),
                "last_tick_source": self.last_tick_source,
            }

    # ── Cache Accessors ──────────────────────────────────────────────────────

    def get_cached_ltp(self, security_id: str) -> float:
        with self._lock:
            val = self.tick_cache.get(str(security_id), 0.0)
            if val > 0:
                self.cache_hits += 1
            else:
                self.cache_misses += 1
            return val

    def get_cached_vol(self, security_id: str) -> int:
        with self._lock:
            return self.vol_cache.get(str(security_id), 0)

    def get_cached_tick_metadata(self, security_id: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves observation metadata for a cached tick.
        Returns a defensive copy of the metadata dictionary, or None if no tick metadata exists.
        Thread-safe and guaranteed consistent with tick_cache.
        """
        if security_id is None:
            return None
        sec_str = str(security_id).strip()
        with self._lock:
            meta = self.tick_metadata_cache.get(sec_str)
            if meta is None:
                return None
            return dict(meta)

    def get_cached_ltp_for_preference(
        self, preference: PaytmWebSocketPreference
    ) -> float:
        """Return LTP for an exact typed preference; never fall back to bare ID."""
        if not isinstance(preference, PaytmWebSocketPreference):
            raise TypeError("preference must be a PaytmWebSocketPreference")
        with self._lock:
            return self.typed_tick_cache.get(preference.preference_key, 0.0)

    def get_cached_vol_for_preference(
        self, preference: PaytmWebSocketPreference
    ) -> int:
        """Return volume for an exact typed preference; never fall back to bare ID."""
        if not isinstance(preference, PaytmWebSocketPreference):
            raise TypeError("preference must be a PaytmWebSocketPreference")
        with self._lock:
            return self.typed_vol_cache.get(preference.preference_key, 0)

    def get_cached_tick_metadata_for_preference(
        self, preference: PaytmWebSocketPreference
    ) -> Optional[Dict[str, Any]]:
        """Return a defensive copy of typed tick metadata for an exact preference."""
        if not isinstance(preference, PaytmWebSocketPreference):
            raise TypeError("preference must be a PaytmWebSocketPreference")
        with self._lock:
            meta = self.typed_tick_metadata_cache.get(preference.preference_key)
            return dict(meta) if meta is not None else None

    def clear_caches(self):
        """
        Safely invalidates WebSocket tick, volume, and tick metadata caches.
        Guarantees thread-safe purging of all pre-disconnect market observations.
        """
        with self._lock:
            self.typed_tick_metadata_cache.clear()
            self.typed_tick_cache.clear()
            self.typed_vol_cache.clear()
            self.tick_metadata_cache.clear()
            self.tick_cache.clear()
            self.vol_cache.clear()

    # ── Task 7: Memory & Thread Teardown Helpers ──────────────────────────────

    def _teardown_threads(self):
        """Join old threads safely to prevent leaks."""
        if self.ws_thread and self.ws_thread.is_alive() and threading.current_thread() != self.ws_thread:
            try:
                self.ws_thread.join(timeout=1.0)
            except Exception:
                pass
        if self.monitor_thread and self.monitor_thread.is_alive() and threading.current_thread() != self.monitor_thread:
            try:
                self.monitor_thread.join(timeout=1.0)
            except Exception:
                pass

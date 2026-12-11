"""
AngelLiveBroadcast: Isolated Angel One SmartStream WebSocket 2.0 Adapter (Stage 1).

Implements an async-native WebSocket client for Angel One SmartStream v2:
- Endpoint: wss://smartapisocket.angelone.in/smart-stream (TLS verified)
- Pure little-endian binary parser for LTP (51B), Quote (123B), Snap Quote (379B)
- Corrected Best-Five buy/sell flag mapping (flag 0 = buy, flag 1 = sell)
- Reference-counted subscription ownership with 1000 token-mode unit quota
- 10s application-level "ping" heartbeat (within 30s server/proxy requirement)
- Bounded exponential reconnect (1s..60s, max 5 attempts) & single-refresh auth guard
- Zero side effects at import or construction; zero secret logging
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import secrets
import string
import struct
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, Union

import websockets

logger = logging.getLogger("AngelLiveBroadcast")

SMARTSTREAM_WSS_URL = "wss://smartapisocket.angelone.in/smart-stream"

# Verified SmartStream v2 Subscription Modes (Stage 1)
MODE_LTP = 1
MODE_QUOTE = 2
MODE_SNAP_QUOTE = 3
SUPPORTED_MODES = frozenset({MODE_LTP, MODE_QUOTE, MODE_SNAP_QUOTE})
MODE_NAME_MAP: Dict[int, str] = {
    MODE_LTP: "LTP",
    MODE_QUOTE: "QUOTE",
    MODE_SNAP_QUOTE: "SNAP_QUOTE",
}

# Verified SmartStream v2 Exchange Types & Price Divisors
EXCHANGE_NSE_CM = 1
EXCHANGE_NSE_FO = 2
EXCHANGE_BSE_CM = 3
EXCHANGE_BSE_FO = 4
EXCHANGE_MCX_FO = 5
EXCHANGE_NCX_FO = 7
EXCHANGE_CDE_FO = 13

EXCHANGE_TYPE_MAP: Dict[int, str] = {
    EXCHANGE_NSE_CM: "NSE_CM",
    EXCHANGE_NSE_FO: "NSE_FO",
    EXCHANGE_BSE_CM: "BSE_CM",
    EXCHANGE_BSE_FO: "BSE_FO",
    EXCHANGE_MCX_FO: "MCX_FO",
    EXCHANGE_NCX_FO: "NCX_FO",
    EXCHANGE_CDE_FO: "CDE_FO",
}

EXCHANGE_PRICE_DIVISOR: Dict[int, float] = {
    EXCHANGE_NSE_CM: 100.0,
    EXCHANGE_NSE_FO: 100.0,
    EXCHANGE_BSE_CM: 100.0,
    EXCHANGE_BSE_FO: 100.0,
    EXCHANGE_MCX_FO: 100.0,
    EXCHANGE_NCX_FO: 100.0,
    EXCHANGE_CDE_FO: 10_000_000.0,
}

# Verified Minimum Binary Packet Lengths
LTP_MIN_BYTES = 51
QUOTE_MIN_BYTES = 123
SNAP_QUOTE_MIN_BYTES = 379

# Protocol Limits & Reliability Constants
ACTION_SUBSCRIBE = 1
ACTION_UNSUBSCRIBE = 0
MAX_SUBSCRIPTION_UNITS = 1000

HEARTBEAT_MESSAGE = "ping"
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 10.0
DEFAULT_HEARTBEAT_TIMEOUT_SECONDS = 10.0
DEFAULT_OPEN_TIMEOUT_SECONDS = 10.0
DEFAULT_CLOSE_TIMEOUT_SECONDS = 5.0
DEFAULT_MAX_MESSAGE_BYTES = 1_048_576  # 1 MiB

INITIAL_BACKOFF_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 60.0
MAX_RECONNECT_ATTEMPTS = 5

_SENSITIVE_HEADER_KEYS = frozenset({"authorization", "x-api-key", "x-feed-token", "x-client-code"})
_CORRELATION_ALPHABET = string.ascii_lowercase + string.digits


def _generate_correlation_id(length: int = 10) -> str:
    return "".join(secrets.choice(_CORRELATION_ALPHABET) for _ in range(length))


def is_heartbeat_control_frame(frame: Any) -> bool:
    """Returns True for documented SmartStream heartbeat/pong control payloads."""
    if frame is None:
        return False
    if isinstance(frame, (bytes, bytearray)):
        raw = bytes(frame)
        return raw in (b"\x00", b"pong", b"PONG")
    if isinstance(frame, str):
        return frame.strip().lower() == "pong"
    return False


def _ms_to_utc_datetime(epoch_ms: int) -> Optional[datetime]:
    if epoch_ms <= 0:
        return None
    try:
        return datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _parse_best_five_entries(raw_slice: bytes, divisor: float) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Parses 200-byte best-five depth block (10 x 20-byte little-endian records).
    Corrects the SDK's outer buy/sell key swap: flag == 0 -> buy, flag == 1 -> sell.
    """
    buy_entries: List[Dict[str, Any]] = []
    sell_entries: List[Dict[str, Any]] = []
    for offset in range(0, len(raw_slice), 20):
        pkt = raw_slice[offset : offset + 20]
        if len(pkt) < 20:
            break
        flag, qty, raw_price, orders = struct.unpack("<HqqH", pkt)
        entry = {
            "flag": flag,
            "quantity": qty,
            "raw_price": raw_price,
            "price": raw_price / divisor,
            "no_of_orders": orders,
        }
        if flag == 0:
            buy_entries.append(entry)
        elif flag == 1:
            sell_entries.append(entry)
        else:
            raise ValueError(f"Invalid best-five buy/sell flag: {flag}")
    return buy_entries, sell_entries


def parse_smartstream_packet(
    raw_data: Any,
    *,
    received_at: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """
    Pure little-endian SmartStream v2 binary packet parser.
    Returns None for documented heartbeat control frames (b'\\x00', 'pong').
    Raises ValueError on truncated, unsupported, or malformed packets.
    """
    if is_heartbeat_control_frame(raw_data):
        return None

    if not isinstance(raw_data, (bytes, bytearray, memoryview)):
        raise ValueError(f"Expected binary SmartStream packet, got {type(raw_data).__name__}.")

    buf = bytes(raw_data)
    if len(buf) < LTP_MIN_BYTES:
        raise ValueError(f"Truncated SmartStream packet: {len(buf)} < {LTP_MIN_BYTES} bytes.")

    mode, exchange_type = struct.unpack_from("<BB", buf, 0)
    if mode not in SUPPORTED_MODES:
        raise ValueError(f"Unsupported subscription mode: {mode}")
    if exchange_type not in EXCHANGE_PRICE_DIVISOR:
        raise ValueError(f"Unsupported exchange_type: {exchange_type}")

    divisor = EXCHANGE_PRICE_DIVISOR[exchange_type]
    token = buf[2:27].decode("utf-8", errors="ignore").rstrip("\x00").strip()
    if not token:
        raise ValueError("Empty instrument token in SmartStream packet.")

    seq_num, exch_ts_ms, raw_ltp = struct.unpack_from("<qqq", buf, 27)
    ltp = raw_ltp / divisor
    if not math.isfinite(ltp) or ltp <= 0.0:
        raise ValueError(f"Invalid LTP value in SmartStream packet: {raw_ltp}")

    exch_dt = _ms_to_utc_datetime(exch_ts_ms)
    recv_dt = received_at or datetime.now(timezone.utc)

    event: Dict[str, Any] = {
        "provider": "angel",
        "subscription_mode": mode,
        "subscription_mode_name": MODE_NAME_MAP[mode],
        "exchange_type": exchange_type,
        "exchange_name": EXCHANGE_TYPE_MAP[exchange_type],
        "symbol_token": token,
        "sequence_number": seq_num,
        "exchange_timestamp_ms": exch_ts_ms,
        "exchange_timestamp": exch_dt,
        "received_at": recv_dt,
        "raw_last_traded_price": raw_ltp,
        "ltp": ltp,
    }

    if mode in (MODE_QUOTE, MODE_SNAP_QUOTE):
        if len(buf) < QUOTE_MIN_BYTES:
            raise ValueError(f"Truncated QUOTE packet: {len(buf)} < {QUOTE_MIN_BYTES} bytes.")
        (
            last_qty,
            raw_avg_price,
            day_vol,
            tot_buy_qty,
            tot_sell_qty,
            raw_open,
            raw_high,
            raw_low,
            raw_close,
        ) = struct.unpack_from("<qqqddqqqq", buf, 51)

        if not (math.isfinite(tot_buy_qty) and math.isfinite(tot_sell_qty)):
            raise ValueError("Non-finite buy/sell quantity in QUOTE packet.")
        if day_vol < 0 or last_qty < 0 or tot_buy_qty < 0 or tot_sell_qty < 0:
            raise ValueError("Negative quantity/volume in QUOTE packet.")

        event.update(
            {
                "last_traded_quantity": last_qty,
                "raw_average_traded_price": raw_avg_price,
                "average_traded_price": raw_avg_price / divisor,
                "volume": day_vol,
                "total_buy_quantity": tot_buy_qty,
                "total_sell_quantity": tot_sell_qty,
                "raw_open": raw_open,
                "raw_high": raw_high,
                "raw_low": raw_low,
                "raw_closed_price": raw_close,
                "open": raw_open / divisor,
                "high": raw_high / divisor,
                "low": raw_low / divisor,
                "closed_price": raw_close / divisor,
            }
        )

    if mode == MODE_SNAP_QUOTE:
        if len(buf) < SNAP_QUOTE_MIN_BYTES:
            raise ValueError(f"Truncated SNAP_QUOTE packet: {len(buf)} < {SNAP_QUOTE_MIN_BYTES} bytes.")
        last_trade_ts_ms, oi, oi_change_pct = struct.unpack_from("<qqq", buf, 123)
        best_buy, best_sell = _parse_best_five_entries(buf[147:347], divisor)
        raw_uc, raw_lc, raw_52h, raw_52l = struct.unpack_from("<qqqq", buf, 347)

        event.update(
            {
                "last_traded_timestamp_ms": last_trade_ts_ms,
                "last_traded_timestamp": _ms_to_utc_datetime(last_trade_ts_ms),
                "open_interest": oi,
                "open_interest_change_percentage": oi_change_pct,
                "best_5_buy_data": best_buy,
                "best_5_sell_data": best_sell,
                "raw_upper_circuit_limit": raw_uc,
                "raw_lower_circuit_limit": raw_lc,
                "raw_52_week_high_price": raw_52h,
                "raw_52_week_low_price": raw_52l,
                "upper_circuit_limit": raw_uc / divisor,
                "lower_circuit_limit": raw_lc / divisor,
                "52_week_high_price": raw_52h / divisor,
                "52_week_low_price": raw_52l / divisor,
            }
        )

    return event


def _build_connect_kwargs(
    connector: Callable[..., Any],
    headers: Dict[str, str],
    *,
    open_timeout: float,
    close_timeout: float,
    max_size: int,
) -> Dict[str, Any]:
    """Selects additional_headers vs extra_headers cleanly from connector signature."""
    kwargs: Dict[str, Any] = {
        "open_timeout": open_timeout,
        "close_timeout": close_timeout,
        "max_size": max_size,
        "ping_interval": None,  # Application-level "ping" heartbeat only
    }
    try:
        params = inspect.signature(connector).parameters
        if "additional_headers" in params:
            kwargs["additional_headers"] = headers
        elif "extra_headers" in params:
            kwargs["extra_headers"] = headers
        else:
            kwargs["additional_headers"] = headers
    except (TypeError, ValueError):
        kwargs["additional_headers"] = headers
    return kwargs


def _extract_http_status(exc: Exception) -> Optional[int]:
    for attr in ("status_code", "status"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    resp = getattr(exc, "response", None)
    if resp is not None:
        val = getattr(resp, "status_code", None)
        if isinstance(val, int):
            return val
    return None


def _sanitize_error_message(exc: Exception, headers: Optional[Dict[str, str]] = None) -> str:
    msg = f"{type(exc).__name__}"
    raw = str(exc)
    if headers:
        for k, v in headers.items():
            if k.lower() in _SENSITIVE_HEADER_KEYS and v:
                raw = raw.replace(v, "[REDACTED]")
                if v.startswith("Bearer "):
                    raw = raw.replace(v[7:], "[REDACTED]")
    if raw:
        return f"{msg}: {raw[:200]}"
    return msg


class AngelLiveBroadcast:
    """
    Isolated async-native Angel One SmartStream WebSocket 2.0 adapter.
    Does not auto-connect, load .env, or import MarketBroadcaster.
    """

    def __init__(
        self,
        *,
        headers_provider: Optional[Callable[[], Dict[str, str]]] = None,
        refresh_callback: Optional[Callable[[], Any]] = None,
        connector: Optional[Callable[..., Any]] = None,
        ws_url: str = SMARTSTREAM_WSS_URL,
        heartbeat_interval: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        heartbeat_timeout: float = DEFAULT_HEARTBEAT_TIMEOUT_SECONDS,
        open_timeout: float = DEFAULT_OPEN_TIMEOUT_SECONDS,
        close_timeout: float = DEFAULT_CLOSE_TIMEOUT_SECONDS,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
        initial_backoff: float = INITIAL_BACKOFF_SECONDS,
        max_backoff: float = MAX_BACKOFF_SECONDS,
        max_reconnect_attempts: int = MAX_RECONNECT_ATTEMPTS,
    ) -> None:
        if not str(ws_url).startswith("wss://"):
            raise ValueError("SmartStream WebSocket URL must use TLS (wss://).")

        self._headers_provider = headers_provider
        self._refresh_callback = refresh_callback
        self._connector = connector or websockets.connect
        self.ws_url = ws_url

        self.heartbeat_interval = float(heartbeat_interval)
        self.heartbeat_timeout = float(heartbeat_timeout)
        self.open_timeout = float(open_timeout)
        self.close_timeout = float(close_timeout)
        self.max_message_bytes = int(max_message_bytes)
        self.initial_backoff = float(initial_backoff)
        self.max_backoff = float(max_backoff)
        self.max_reconnect_attempts = int(max_reconnect_attempts)

        self._ws: Any = None
        self._connected = False
        self._auth_failed = False
        self._should_run = False
        self._connect_lock: Optional[asyncio.Lock] = None
        self._send_lock: Optional[asyncio.Lock] = None

        self._receive_task: Optional[asyncio.Task] = None
        self._heartbeat_task: Optional[asyncio.Task] = None
        self._reconnect_task: Optional[asyncio.Task] = None
        self._callback_tasks: Set[asyncio.Task] = set()

        self._callbacks: List[Callable[[Dict[str, Any]], Any]] = []
        # Ownership map: (exchange_type, token, mode) -> set of owner_ids
        self._subscriptions: Dict[Tuple[int, str, int], Set[str]] = {}

        # Separate health & freshness timestamps
        self.last_heartbeat_sent_at: float = 0.0
        self.last_heartbeat_at: float = 0.0
        self.last_tick_at: float = 0.0
        self.reconnect_attempts: int = 0
        self.malformed_packet_count: int = 0
        self.last_error: Optional[str] = None

    def _ensure_locks(self) -> Tuple[asyncio.Lock, asyncio.Lock]:
        if self._connect_lock is None:
            self._connect_lock = asyncio.Lock()
        if self._send_lock is None:
            self._send_lock = asyncio.Lock()
        return self._connect_lock, self._send_lock

    def add_callback(self, callback: Callable[[Dict[str, Any]], Any]) -> None:
        if callback not in self._callbacks:
            self._callbacks.append(callback)

    def remove_callback(self, callback: Callable[[Dict[str, Any]], Any]) -> None:
        if callback in self._callbacks:
            self._callbacks.remove(callback)

    def is_connected(self) -> bool:
        return bool(self._connected and self._ws is not None and not self._auth_failed)

    def _resolve_headers(self) -> Dict[str, str]:
        if self._headers_provider is None:
            raise RuntimeError("No headers_provider configured for AngelLiveBroadcast.")
        headers = self._headers_provider()
        if not isinstance(headers, dict):
            raise RuntimeError("headers_provider must return a dictionary.")
        required = ("Authorization", "x-api-key", "x-client-code", "x-feed-token")
        missing = [k for k in required if not str(headers.get(k) or "").strip()]
        if missing:
            raise RuntimeError(f"Missing required SmartStream handshake headers: {missing}")
        return {str(k): str(v) for k, v in headers.items()}

    async def _attempt_single_refresh(self) -> bool:
        if self._refresh_callback is None:
            return False
        res = self._refresh_callback()
        if inspect.isawaitable(res):
            res = await res
        return bool(res)

    async def _open_socket_once(self) -> Any:
        headers = self._resolve_headers()
        kwargs = _build_connect_kwargs(
            self._connector,
            headers,
            open_timeout=self.open_timeout,
            close_timeout=self.close_timeout,
            max_size=self.max_message_bytes,
        )
        try:
            return await asyncio.wait_for(self._connector(self.ws_url, **kwargs), timeout=self.open_timeout)
        except Exception as exc:
            status = _extract_http_status(exc)
            if status in (401, 403):
                # Attempt at most one token refresh for this rejected token generation
                refreshed = await self._attempt_single_refresh()
                if not refreshed:
                    self._auth_failed = True
                    self.last_error = f"Handshake HTTP {status}; token refresh failed."
                    raise PermissionError(self.last_error) from None
                new_headers = self._resolve_headers()
                new_kwargs = _build_connect_kwargs(
                    self._connector,
                    new_headers,
                    open_timeout=self.open_timeout,
                    close_timeout=self.close_timeout,
                    max_size=self.max_message_bytes,
                )
                try:
                    return await asyncio.wait_for(
                        self._connector(self.ws_url, **new_kwargs),
                        timeout=self.open_timeout,
                    )
                except Exception as exc2:
                    status2 = _extract_http_status(exc2)
                    if status2 in (401, 403):
                        self._auth_failed = True
                        self.last_error = f"Handshake HTTP {status2} after token refresh."
                        raise PermissionError(self.last_error) from None
                    self.last_error = _sanitize_error_message(exc2, new_headers)
                    raise
            self.last_error = _sanitize_error_message(exc, headers)
            raise

    async def connect(self) -> bool:
        """Connects to SmartStream v2 (single active socket, concurrent-safe)."""
        connect_lock, _ = self._ensure_locks()
        async with connect_lock:
            if self.is_connected():
                return True
            self._auth_failed = False
            self._should_run = True
            try:
                ws = await self._open_socket_once()
            except PermissionError:
                self._should_run = False
                self._connected = False
                self._ws = None
                return False
            except Exception as exc:
                self._connected = False
                self._ws = None
                if not self.last_error:
                    self.last_error = _sanitize_error_message(exc)
                return False

            self._ws = ws
            self._connected = True
            self.reconnect_attempts = 0
            now = time.monotonic()
            self.last_heartbeat_sent_at = now
            self.last_heartbeat_at = now
            self.last_error = None
            self._start_background_tasks()
            await self._restore_subscriptions()
            return True

    def _start_background_tasks(self) -> None:
        if self._receive_task is None or self._receive_task.done():
            self._receive_task = asyncio.create_task(self._receive_loop(), name="angel_ws_receive")
        if self._heartbeat_task is None or self._heartbeat_task.done():
            self._heartbeat_task = asyncio.create_task(self._heartbeat_loop(), name="angel_ws_heartbeat")

    async def disconnect(self) -> None:
        """Cleanly stops receiver, heartbeat, reconnect, and callback tasks."""
        self._should_run = False
        self._connected = False

        tasks_to_cancel: List[asyncio.Task] = []
        current = asyncio.current_task()
        for t in (self._heartbeat_task, self._receive_task, self._reconnect_task, *self._callback_tasks):
            if t is not None and t is not current and not t.done():
                t.cancel()
                tasks_to_cancel.append(t)

        ws = self._ws
        self._ws = None
        if ws is not None:
            try:
                await asyncio.wait_for(ws.close(), timeout=self.close_timeout)
            except Exception:
                pass

        if tasks_to_cancel:
            await asyncio.gather(*tasks_to_cancel, return_exceptions=True)

        self._heartbeat_task = None
        self._receive_task = None
        self._reconnect_task = None
        self._callback_tasks.clear()

    async def _send_json(self, payload: Dict[str, Any]) -> None:
        _, send_lock = self._ensure_locks()
        async with send_lock:
            if not self.is_connected():
                raise RuntimeError("AngelLiveBroadcast is not connected.")
            await self._ws.send(json.dumps(payload))

    @staticmethod
    def _validate_sub_args(
        exchange_type: int,
        tokens: Iterable[str],
        mode: int,
    ) -> List[str]:
        if mode not in SUPPORTED_MODES:
            raise ValueError(f"Unsupported subscription mode: {mode}")
        if exchange_type not in EXCHANGE_TYPE_MAP:
            raise ValueError(f"Unsupported exchange_type: {exchange_type}")
        cleaned: List[str] = []
        seen: Set[str] = set()
        for tok in tokens:
            if not isinstance(tok, str):
                raise ValueError(f"Instrument token must be a string, got {type(tok).__name__}.")
            t = tok.strip()
            if not t:
                raise ValueError("Instrument token cannot be empty.")
            if t not in seen:
                seen.add(t)
                cleaned.append(t)
        if not cleaned:
            raise ValueError("Token list cannot be empty.")
        return cleaned

    @staticmethod
    def build_subscription_payload(
        action: int,
        mode: int,
        tokens_by_exchange: Dict[int, List[str]],
        correlation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        return {
            "correlationID": correlation_id or _generate_correlation_id(10),
            "action": action,
            "params": {
                "mode": mode,
                "tokenList": [
                    {"exchangeType": exch, "tokens": list(toks)}
                    for exch, toks in sorted(tokens_by_exchange.items())
                    if toks
                ],
            },
        }

    async def subscribe(
        self,
        owner_id: str,
        exchange_type: int,
        tokens: List[str],
        mode: int = MODE_LTP,
    ) -> List[str]:
        """
        Subscribes an owner to (exchange_type, token, mode) units with reference counting.
        Returns newly upstream-subscribed tokens. Enforces 1000-unit quota before sending.
        """
        if not owner_id or not isinstance(owner_id, str):
            raise ValueError("owner_id must be a non-empty string.")
        cleaned = self._validate_sub_args(exchange_type, tokens, mode)

        new_keys: List[Tuple[int, str, int]] = []
        for tok in cleaned:
            key = (exchange_type, tok, mode)
            if key not in self._subscriptions:
                new_keys.append(key)

        if len(self._subscriptions) + len(new_keys) > MAX_SUBSCRIPTION_UNITS:
            raise ValueError(
                f"SmartStream quota exceeded: {len(self._subscriptions) + len(new_keys)} > {MAX_SUBSCRIPTION_UNITS}"
            )

        newly_added: List[str] = []
        for tok in cleaned:
            key = (exchange_type, tok, mode)
            owners = self._subscriptions.setdefault(key, set())
            if not owners:
                newly_added.append(tok)
            owners.add(owner_id)

        if newly_added and self.is_connected():
            payload = self.build_subscription_payload(
                ACTION_SUBSCRIBE,
                mode,
                {exchange_type: newly_added},
            )
            await self._send_json(payload)
        return newly_added

    async def unsubscribe(
        self,
        owner_id: str,
        exchange_type: int,
        tokens: List[str],
        mode: int = MODE_LTP,
    ) -> List[str]:
        """
        Releases owner reference for (exchange_type, token, mode).
        Sends upstream unsubscribe only when final owner releases the key.
        """
        if not owner_id or not isinstance(owner_id, str):
            raise ValueError("owner_id must be a non-empty string.")
        cleaned = self._validate_sub_args(exchange_type, tokens, mode)

        fully_released: List[str] = []
        for tok in cleaned:
            key = (exchange_type, tok, mode)
            owners = self._subscriptions.get(key)
            if not owners:
                continue
            owners.discard(owner_id)
            if not owners:
                self._subscriptions.pop(key, None)
                fully_released.append(tok)

        if fully_released and self.is_connected():
            payload = self.build_subscription_payload(
                ACTION_UNSUBSCRIBE,
                mode,
                {exchange_type: fully_released},
            )
            await self._send_json(payload)
        return fully_released

    async def _restore_subscriptions(self) -> None:
        if not self._subscriptions or not self.is_connected():
            return
        grouped: Dict[int, Dict[int, List[str]]] = {}
        for exch, tok, mode in sorted(self._subscriptions.keys()):
            grouped.setdefault(mode, {}).setdefault(exch, []).append(tok)
        for mode, exch_map in grouped.items():
            payload = self.build_subscription_payload(ACTION_SUBSCRIBE, mode, exch_map)
            await self._send_json(payload)

    def _dispatch_event(self, event: Dict[str, Any]) -> None:
        for cb in list(self._callbacks):
            try:
                res = cb(event)
                if inspect.isawaitable(res):
                    task = asyncio.create_task(res)
                    self._callback_tasks.add(task)
                    task.add_done_callback(self._callback_tasks.discard)
            except Exception as exc:
                logger.warning(f"AngelLiveBroadcast callback error: {type(exc).__name__}")

    async def _receive_loop(self) -> None:
        try:
            while self._should_run and self._ws is not None:
                try:
                    frame = await self._ws.recv()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if self._should_run:
                        self.last_error = _sanitize_error_message(exc)
                        self._trigger_reconnect()
                    break

                if is_heartbeat_control_frame(frame):
                    self.last_heartbeat_at = time.monotonic()
                    continue

                if isinstance(frame, str):
                    # Ignore non-pong JSON/text control messages safely
                    continue

                try:
                    event = parse_smartstream_packet(frame)
                except ValueError as exc:
                    self.malformed_packet_count += 1
                    logger.debug(f"Ignored malformed SmartStream packet: {exc}")
                    continue

                if event is not None:
                    self.last_tick_at = time.monotonic()
                    self._dispatch_event(event)
        except asyncio.CancelledError:
            pass

    async def _heartbeat_loop(self) -> None:
        try:
            while self._should_run and self._ws is not None:
                await asyncio.sleep(self.heartbeat_interval)
                if not self._should_run or self._ws is None:
                    break
                now = time.monotonic()
                if (now - self.last_heartbeat_at) > (self.heartbeat_interval + self.heartbeat_timeout):
                    self.last_error = "SmartStream heartbeat pong timeout."
                    self._trigger_reconnect()
                    break
                try:
                    await self._ws.send(HEARTBEAT_MESSAGE)
                    self.last_heartbeat_sent_at = time.monotonic()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if self._should_run:
                        self.last_error = _sanitize_error_message(exc)
                        self._trigger_reconnect()
                    break
        except asyncio.CancelledError:
            pass

    def _trigger_reconnect(self) -> None:
        self._connected = False
        if not self._should_run or self._auth_failed:
            return
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.create_task(self._reconnect_loop(), name="angel_ws_reconnect")

    async def _reconnect_loop(self) -> None:
        backoff = self.initial_backoff
        try:
            old_ws = self._ws
            self._ws = None
            if old_ws is not None:
                try:
                    await asyncio.wait_for(old_ws.close(), timeout=self.close_timeout)
                except Exception:
                    pass

            for t in (self._heartbeat_task, self._receive_task):
                if t is not None and t is not asyncio.current_task() and not t.done():
                    t.cancel()

            while self._should_run and not self._auth_failed and self.reconnect_attempts < self.max_reconnect_attempts:
                self.reconnect_attempts += 1
                await asyncio.sleep(backoff)
                if not self._should_run:
                    return
                try:
                    ws = await self._open_socket_once()
                except PermissionError:
                    self._should_run = False
                    return
                except Exception:
                    backoff = min(backoff * 2.0, self.max_backoff)
                    continue

                self._ws = ws
                self._connected = True
                self.reconnect_attempts = 0
                now = time.monotonic()
                self.last_heartbeat_sent_at = now
                self.last_heartbeat_at = now
                self.last_error = None
                self._start_background_tasks()
                await self._restore_subscriptions()
                return

            if self.reconnect_attempts >= self.max_reconnect_attempts:
                self._should_run = False
                self.last_error = f"Max reconnect attempts ({self.max_reconnect_attempts}) exhausted."
        except asyncio.CancelledError:
            pass

    def get_status(self) -> Dict[str, Any]:
        return {
            "provider": "angel",
            "ws_url": self.ws_url,
            "connected": self.is_connected(),
            "auth_failed": self._auth_failed,
            "subscription_units": len(self._subscriptions),
            "max_subscription_units": MAX_SUBSCRIPTION_UNITS,
            "reconnect_attempts": self.reconnect_attempts,
            "malformed_packet_count": self.malformed_packet_count,
            "last_heartbeat_sent_at": self.last_heartbeat_sent_at,
            "last_heartbeat_at": self.last_heartbeat_at,
            "last_tick_at": self.last_tick_at,
            "last_error": self.last_error,
        }

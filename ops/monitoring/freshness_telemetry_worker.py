"""
ops/monitoring/freshness_telemetry_worker.py
=============================================
RAHUUL RADAR — Phase 4 Freshness Telemetry Worker (Task P4-R2A)
---------------------------------------------------------------
Standalone, non-trading, in-process freshness telemetry collector.

Core Invariants:
1. Reuses existing, injected MarketBroadcaster and PaytmLiveBroadcast instances.
2. Never creates or opens an additional WebSocket connection.
3. Never calls PaytmLiveBroadcast.connect(), start(), or reconnect().
4. Never creates an additional authentication or broker session.
5. Strictly non-trading: Zero access to orders, executions, or risk limits.
6. Manages subscriptions strictly through MarketBroadcaster reference counting:
   - register_client("TELEMETRY_WORKER")
   - subscribe_topics("TELEMETRY_WORKER", basket_symbols)
   - unregister_client("TELEMETRY_WORKER")
   Never directly calls pb.subscribe() or pb.unsubscribe().
7. Isolated storage: Parameterized writes to a dedicated SQLite WAL database,
   completely separate from data/radar.db.
8. Non-blocking ingest: Bounded queue (maxsize=10,000) with observable overflow counter.
   Callbacks and samplers execute zero disk I/O and zero blocking operations.
"""

import os
import time
import math
import queue
import sqlite3
import logging
import threading
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any, Tuple

logger = logging.getLogger("FreshnessTelemetryWorker")

# Provisional engineering limits (for telemetry evaluation only; not modified)
PROVISIONAL_MAX_OBS_AGE_SECONDS: float = 5.0
PROVISIONAL_MAX_EXCH_AGE_SECONDS: float = 3.0

# Official 20-symbol basket specification (10 liquid + 10 mid-cap)
DEFAULT_20_BASKET: List[Dict[str, str]] = [
    # 10 Liquid Instruments (NIFTY 50 Core)
    {"symbol": "RELIANCE", "security_id": "2885", "tier": "LIQUID"},
    {"symbol": "TCS", "security_id": "11536", "tier": "LIQUID"},
    {"symbol": "HDFCBANK", "security_id": "1333", "tier": "LIQUID"},
    {"symbol": "INFY", "security_id": "1594", "tier": "LIQUID"},
    {"symbol": "ICICIBANK", "security_id": "4963", "tier": "LIQUID"},
    {"symbol": "SBIN", "security_id": "3045", "tier": "LIQUID"},
    {"symbol": "BHARTIARTL", "security_id": "10604", "tier": "LIQUID"},
    {"symbol": "ITC", "security_id": "1660", "tier": "LIQUID"},
    {"symbol": "KOTAKBANK", "security_id": "1922", "tier": "LIQUID"},
    {"symbol": "LT", "security_id": "11483", "tier": "LIQUID"},
    # 10 Mid-Cap Instruments
    {"symbol": "PERSISTENT", "security_id": "18365", "tier": "MIDCAP"},
    {"symbol": "COFORGE", "security_id": "11543", "tier": "MIDCAP"},
    {"symbol": "POLYCAB", "security_id": "9590", "tier": "MIDCAP"},
    {"symbol": "ASTRAL", "security_id": "14418", "tier": "MIDCAP"},
    {"symbol": "DIXON", "security_id": "21690", "tier": "MIDCAP"},
    {"symbol": "TRENT", "security_id": "1964", "tier": "MIDCAP"},
    {"symbol": "ESCORTS", "security_id": "958", "tier": "MIDCAP"},
    {"symbol": "BATAINDIA", "security_id": "371", "tier": "MIDCAP"},
    {"symbol": "VOLTAS", "security_id": "3718", "tier": "MIDCAP"},
    {"symbol": "DALBHARAT", "security_id": "8075", "tier": "MIDCAP"},
]

CLIENT_ID_TELEMETRY: str = "TELEMETRY_WORKER"


class FreshnessTelemetryWorker:
    """
    In-process telemetry worker capturing dual-stream market data freshness metrics:
    - Stream A: Raw incoming packet frame ingress observations via add_callback().
    - Stream B: Periodic 1.0-Hz independent cache evaluations via get_cached_tick_metadata().
    """

    def __init__(
        self,
        broadcaster: Any,
        ws_broadcast: Any,
        basket: Optional[List[Dict[str, str]]] = None,
        db_path: str = "/var/log/rahuul_radar/staging_freshness_telemetry.db",
        sampling_interval_sec: float = 1.0,
        queue_maxsize: int = 10000,
    ):
        """
        Constructor accepts existing injected instances.
        Strictly zero disk I/O, zero database connections, and zero thread execution on init.
        """
        if broadcaster is None:
            raise ValueError("FreshnessTelemetryWorker requires a valid MarketBroadcaster instance.")
        if ws_broadcast is None:
            raise ValueError("FreshnessTelemetryWorker requires a valid PaytmLiveBroadcast instance.")

        # Storage safety verification: Strictly disallow targeting production database
        abs_db_path = os.path.abspath(db_path)
        norm_db_path = abs_db_path.replace("\\", "/").lower()
        if norm_db_path.endswith("/radar.db") or "/data/radar.db" in norm_db_path:
            raise ValueError(f"Security error: Telemetry database path cannot target production radar.db: '{db_path}'")

        self.broadcaster = broadcaster
        self.ws_broadcast = ws_broadcast
        self.db_path = abs_db_path
        self.sampling_interval_sec = float(sampling_interval_sec)
        self.queue_maxsize = int(queue_maxsize)

        # Normalize and index configured basket
        raw_basket = basket if basket is not None else DEFAULT_20_BASKET
        self._basket: List[Dict[str, str]] = []
        self._basket_symbols: List[str] = []
        self._sec_to_info: Dict[str, Dict[str, str]] = {}
        self._sym_to_info: Dict[str, Dict[str, str]] = {}

        for item in raw_basket:
            sym = str(item.get("symbol") or "").strip().upper()
            sid = str(item.get("security_id") or "").strip()
            tier = str(item.get("tier") or "UNKNOWN").strip().upper()
            if sym and sid:
                entry = {"symbol": sym, "security_id": sid, "tier": tier}
                self._basket.append(entry)
                self._basket_symbols.append(sym)
                self._sec_to_info[sid] = entry
                self._sym_to_info[sym] = entry

        # Thread-safe in-memory bounded queue
        self._queue: queue.Queue = queue.Queue(maxsize=self.queue_maxsize)
        self._lock = threading.RLock()
        self._stop_event = threading.Event()

        # Operational state and health tracking
        self._state: str = "STOPPED"
        self._callback_registered: bool = False
        self._client_registered: bool = False
        self._client_queue: Optional[Any] = None

        self._queue_overflow_drops: int = 0
        self._writer_error_count: int = 0
        self._records_written_count: int = 0

        self._last_sample_time: Optional[str] = None
        self._last_sample_mono: float = 0.0
        self._last_writer_success_time: Optional[str] = None

        # Monotonic inter-tick tracking per security ID (Stream A)
        self._last_stream_a_mono: Dict[str, float] = {}

        # Reconnect generation tracking (Stream B)
        self._last_reconnect_seen: int = 0
        self._reconnect_time_mono: float = 0.0

        # Background threads
        self._sampler_thread: Optional[threading.Thread] = None
        self._writer_thread: Optional[threading.Thread] = None

    # ── State and Health Properties ───────────────────────────────────────────

    @property
    def state(self) -> str:
        """Returns current lifecycle state: STOPPED, STARTING, HEALTHY, DEGRADED, FAILED."""
        with self._lock:
            if self._state == "STOPPED":
                return "STOPPED"
            if self._state == "STARTING":
                return "STARTING"
            if self._state == "FAILED":
                return "FAILED"
            # If marked running, evaluate thread health dynamically
            sampler_dead = self._sampler_thread is not None and not self._sampler_thread.is_alive()
            writer_dead = self._writer_thread is not None and not self._writer_thread.is_alive()
            if sampler_dead or writer_dead:
                return "FAILED"
            if self._writer_error_count > 0 or self._queue_overflow_drops > 0:
                return "DEGRADED"
            return "HEALTHY"

    def get_health_status(self) -> Dict[str, Any]:
        """Returns comprehensive telemetry component health diagnostics."""
        with self._lock:
            current_state = self.state
            sampler_alive = self._sampler_thread.is_alive() if self._sampler_thread is not None else False
            writer_alive = self._writer_thread.is_alive() if self._writer_thread is not None else False

            return {
                "status": current_state,
                "is_running": (current_state in ("HEALTHY", "DEGRADED")),
                "sampler_alive": sampler_alive,
                "writer_alive": writer_alive,
                "queue_depth": self._queue.qsize(),
                "queue_maxsize": self.queue_maxsize,
                "queue_overflow_drops": self._queue_overflow_drops,
                "writer_error_count": self._writer_error_count,
                "records_written": self._records_written_count,
                "last_sample_time": self._last_sample_time,
                "last_writer_success_time": self._last_writer_success_time,
                "symbols_configured": len(self._basket),
                "db_path": self.db_path,
                "callback_registered": self._callback_registered,
                "client_registered": self._client_registered,
            }

    # ── Lifecycle Management ──────────────────────────────────────────────────

    async def start(self) -> bool:
        """
        Asynchronously starts the telemetry worker:
        1. Registers client with MarketBroadcaster under CLIENT_ID_TELEMETRY.
        2. Subscribes configured 20 basket symbols via MarketBroadcaster ref-counting.
        3. Registers raw tick callback with PaytmLiveBroadcast.
        4. Starts dedicated background SQLite writer thread.
        5. Starts dedicated background 1.0-Hz sampler thread.
        Idempotent; safe against duplicate start calls.
        """
        with self._lock:
            if self._state in ("HEALTHY", "DEGRADED"):
                logger.debug("FreshnessTelemetryWorker.start() ignored: already running.")
                return True
            self._state = "STARTING"
            self._stop_event.clear()

        logger.info(f"Starting FreshnessTelemetryWorker for {len(self._basket)} basket symbols...")

        try:
            # 1. Register reference-counted client with MarketBroadcaster
            if hasattr(self.broadcaster, "register_client") and callable(self.broadcaster.register_client):
                self._client_queue = await self.broadcaster.register_client(CLIENT_ID_TELEMETRY)
                self._client_registered = True
                logger.info(f"Registered telemetry client '{CLIENT_ID_TELEMETRY}' with MarketBroadcaster.")

            # 2. Subscribe topics through MarketBroadcaster reference counting
            if hasattr(self.broadcaster, "subscribe_topics") and callable(self.broadcaster.subscribe_topics):
                subscribed = await self.broadcaster.subscribe_topics(CLIENT_ID_TELEMETRY, self._basket_symbols)
                logger.info(f"Subscribed telemetry topics ({len(subscribed)} symbols): {subscribed[:5]}...")

            # 3. Register raw packet callback with PaytmLiveBroadcast
            if hasattr(self.ws_broadcast, "add_callback") and callable(self.ws_broadcast.add_callback):
                self.ws_broadcast.add_callback(self._on_raw_packet_callback)
                self._callback_registered = True
                logger.info("Registered raw packet callback with PaytmLiveBroadcast.")

            # 4. Launch dedicated background SQLite writer thread
            self._writer_thread = threading.Thread(
                target=self._writer_run_loop,
                name="FreshnessTelemetryWriter",
                daemon=True,
            )
            self._writer_thread.start()

            # 5. Launch dedicated background 1.0-Hz periodic sampler thread
            self._sampler_thread = threading.Thread(
                target=self._sampler_run_loop,
                name="FreshnessTelemetrySampler",
                daemon=True,
            )
            self._sampler_thread.start()

            with self._lock:
                self._state = "HEALTHY"
            logger.info("FreshnessTelemetryWorker started successfully.")
            return True

        except Exception as e:
            logger.error(f"Failed to start FreshnessTelemetryWorker cleanly: {e}", exc_info=True)
            with self._lock:
                self._state = "FAILED"
            # Attempt atomic partial rollback
            await self._rollback_partial_start()
            return False

    async def _rollback_partial_start(self) -> None:
        """Rollback helper if startup fails midway."""
        self._stop_event.set()
        if self._callback_registered:
            try:
                self.ws_broadcast.remove_callback(self._on_raw_packet_callback)
            except Exception as cb_err:
                logger.debug(f"Error removing callback during rollback: {cb_err}")
            self._callback_registered = False

        if self._client_registered:
            try:
                await self.broadcaster.unregister_client(CLIENT_ID_TELEMETRY)
            except Exception as reg_err:
                logger.debug(f"Error unregistering client during rollback: {reg_err}")
            self._client_registered = False

    async def stop(self) -> None:
        """
        Gracefully and idempotently stops the telemetry worker:
        1. Signals background threads to terminate.
        2. Removes raw packet callback from PaytmLiveBroadcast.
        3. Releases subscriptions through MarketBroadcaster.unregister_client().
        4. Drains remaining queue items and commits SQLite transactions.
        5. Joins worker threads with bounded timeouts.
        Never touches WebSocket connection or other UI clients.
        """
        with self._lock:
            if self._state == "STOPPED":
                return
            logger.info("Stopping FreshnessTelemetryWorker...")
            self._stop_event.set()

        # 1. Unregister callback from PaytmLiveBroadcast
        if self._callback_registered and hasattr(self.ws_broadcast, "remove_callback"):
            try:
                self.ws_broadcast.remove_callback(self._on_raw_packet_callback)
                logger.info("Unregistered raw packet callback from PaytmLiveBroadcast.")
            except Exception as e:
                logger.warning(f"Error removing callback from PaytmLiveBroadcast: {e}")
            self._callback_registered = False

        # 2. Unregister client from MarketBroadcaster (drops reference counts cleanly)
        if self._client_registered and hasattr(self.broadcaster, "unregister_client"):
            try:
                await self.broadcaster.unregister_client(CLIENT_ID_TELEMETRY)
                logger.info(f"Unregistered client '{CLIENT_ID_TELEMETRY}' from MarketBroadcaster.")
            except Exception as e:
                logger.warning(f"Error unregistering client from MarketBroadcaster: {e}")
            self._client_registered = False

        # 3. Join sampler thread (bounded timeout)
        if self._sampler_thread and self._sampler_thread.is_alive():
            try:
                self._sampler_thread.join(timeout=2.0)
            except Exception as e:
                logger.debug(f"Error joining sampler thread: {e}")

        # 4. Join writer thread (bounded timeout; allows writer to drain queue)
        if self._writer_thread and self._writer_thread.is_alive():
            try:
                self._writer_thread.join(timeout=5.0)
            except Exception as e:
                logger.debug(f"Error joining writer thread: {e}")

        with self._lock:
            self._state = "STOPPED"
        logger.info(f"FreshnessTelemetryWorker stopped cleanly. Total records: {self._records_written_count}")

    # ── Stream A: Raw Ingress Packet Callback ─────────────────────────────────

    def _on_raw_packet_callback(self, data: Dict[str, Any]) -> None:
        """
        Non-blocking hook invoked by PaytmLiveBroadcast._on_message().
        Contract:
        - Treats payload strictly as RAW INGRESS PACKET OBSERVATION (not accepted ticks).
        - Zero disk I/O, zero network calls, zero locks.
        - Non-blocking queue enqueue via put_nowait().
        - Records callback_observed_utc and callback_observed_monotonic.
        - Preserves genuine exchange_timestamp if present in packet.
        - Catches all exceptions to guarantee zero blast radius into market data feed.
        """
        if self._stop_event.is_set():
            return

        obs_utc = datetime.now(timezone.utc).isoformat()
        obs_mono = time.monotonic()

        try:
            if not isinstance(data, dict):
                return
            items = data.get("data")
            if not isinstance(items, list):
                return

            for item in items:
                if not isinstance(item, dict):
                    continue

                sec_id = str(item.get("security_id") or "").strip()
                if not sec_id or sec_id not in self._sec_to_info:
                    continue

                info = self._sec_to_info[sec_id]
                sym = info["symbol"]
                tier = info["tier"]

                # Extract validated packet price
                raw_ltp = item.get("last_price", item.get("lastPrice", item.get("ltp")))
                packet_price: Optional[float] = None
                if raw_ltp is not None and not isinstance(raw_ltp, bool):
                    try:
                        p_float = float(raw_ltp)
                        if math.isfinite(p_float) and p_float > 0.0:
                            packet_price = round(p_float, 2)
                    except (ValueError, TypeError, OverflowError):
                        packet_price = None

                # Extract genuine exchange timestamp (disallow uninitialized epoch offset 315532800)
                raw_exch_ts = (
                    item.get("last_trade_time")
                    if item.get("last_trade_time") is not None
                    else item.get("last_update_time")
                    if item.get("last_update_time") is not None
                    else item.get("exchange_timestamp")
                    if item.get("exchange_timestamp") is not None
                    else item.get("timestamp")
                )
                clean_exch_ts: Optional[str] = None
                if raw_exch_ts is not None and raw_exch_ts != "" and not isinstance(raw_exch_ts, bool):
                    try:
                        ts_num = float(raw_exch_ts)
                        if math.isfinite(ts_num) and ts_num > 0 and ts_num != 315532800:
                            clean_exch_ts = str(int(ts_num) if ts_num.is_integer() else ts_num)
                    except (ValueError, TypeError):
                        clean_exch_ts = str(raw_exch_ts).strip()

                # Calculate inter-tick arrival interval
                last_mono = self._last_stream_a_mono.get(sec_id)
                inter_tick_sec: Optional[float] = None
                if last_mono is not None:
                    inter_tick_sec = max(0.0, obs_mono - last_mono)
                self._last_stream_a_mono[sec_id] = obs_mono

                recon_gen = getattr(self.ws_broadcast, "reconnect_count", 0)

                record = {
                    "table": "raw_packet_events",
                    "callback_observed_utc": obs_utc,
                    "callback_observed_mono": obs_mono,
                    "enqueue_mono": time.monotonic(),
                    "symbol": sym,
                    "security_id": sec_id,
                    "basket_tier": tier,
                    "packet_price": packet_price,
                    "exchange_timestamp": clean_exch_ts,
                    "inter_tick_interval_sec": inter_tick_sec,
                    "reconnect_generation": int(recon_gen),
                    "is_missing_exchange_ts": 1 if clean_exch_ts is None else 0,
                }

                # Non-blocking enqueue
                try:
                    self._queue.put_nowait(record)
                except queue.Full:
                    with self._lock:
                        self._queue_overflow_drops += 1

        except Exception as e:
            # Strictly swallow and log; never interrupt upstream broadcast
            logger.error(f"Error in telemetry _on_raw_packet_callback: {e}")

    # ── Stream B: 1.0-Hz Periodic Cache Sampler ───────────────────────────────

    def _sampler_run_loop(self) -> None:
        """
        Background daemon thread executing 1.0-Hz independent cache evaluations.
        Interruptible via self._stop_event.
        """
        logger.info("FreshnessTelemetrySampler thread loop started.")
        while not self._stop_event.is_set():
            try:
                self._sample_cache_once()
            except Exception as e:
                logger.error(f"Error in telemetry sampler loop: {e}")

            # Interruptible wait for next interval
            if self._stop_event.wait(self.sampling_interval_sec):
                break
        logger.info("FreshnessTelemetrySampler thread loop terminated.")

    def _sample_cache_once(self) -> None:
        """
        Evaluates each of the 20 basket symbols once per sampling interval.
        Reads atomic snapshot via pb.get_cached_tick_metadata().
        Calculates delta_obs and delta_exch without altering production state.
        """
        now_dt = datetime.now(timezone.utc)
        now_utc = now_dt.isoformat()
        sample_mono = time.monotonic()

        ws_connected = 1 if (hasattr(self.ws_broadcast, "is_connected") and self.ws_broadcast.is_connected()) else 0
        reconnect_gen = int(getattr(self.ws_broadcast, "reconnect_count", 0))

        # Track reconnect transitions
        if reconnect_gen > self._last_reconnect_seen:
            self._last_reconnect_seen = reconnect_gen
            self._reconnect_time_mono = sample_mono

        for item in self._basket:
            sec_id = item["security_id"]
            sym = item["symbol"]
            tier = item["tier"]

            meta: Optional[Dict[str, Any]] = None
            if hasattr(self.ws_broadcast, "get_cached_tick_metadata") and callable(self.ws_broadcast.get_cached_tick_metadata):
                try:
                    meta = self.ws_broadcast.get_cached_tick_metadata(sec_id)
                except Exception as meta_err:
                    logger.debug(f"Error reading cache metadata for {sec_id}: {meta_err}")
                    meta = None

            if meta is None or not isinstance(meta, dict):
                # Symbol is completely missing from cache
                record = {
                    "table": "cache_samples",
                    "sample_time_utc": now_utc,
                    "sample_monotonic": sample_mono,
                    "enqueue_mono": time.monotonic(),
                    "symbol": sym,
                    "security_id": sec_id,
                    "basket_tier": tier,
                    "cached_price": None,
                    "cached_exchange_ts": None,
                    "delta_obs_seconds": None,
                    "delta_exch_seconds": None,
                    "ws_connected": ws_connected,
                    "reconnect_generation": reconnect_gen,
                    "is_pre_reconnect": 0,
                    "is_stale_provisional": 1,  # Missing metadata is fail-closed stale
                    "is_missing_metadata": 1,
                }
            else:
                price_val = meta.get("price")
                raw_recv_mono = meta.get("received_monotonic")
                raw_exch_ts = meta.get("exchange_timestamp")

                # Delta observation calculation
                delta_obs: Optional[float] = None
                is_pre_reconnect: int = 0
                if raw_recv_mono is not None and isinstance(raw_recv_mono, (int, float)) and raw_recv_mono > 0:
                    delta_obs = max(0.0, sample_mono - float(raw_recv_mono))
                    if self._reconnect_time_mono > 0 and float(raw_recv_mono) < self._reconnect_time_mono:
                        is_pre_reconnect = 1

                # Delta exchange timestamp calculation
                delta_exch: Optional[float] = None
                clean_exch_str: Optional[str] = None
                if raw_exch_ts is not None and raw_exch_ts != "" and not isinstance(raw_exch_ts, bool):
                    clean_exch_str = str(raw_exch_ts).strip()
                    dt_exch = self._to_utc_datetime(raw_exch_ts)
                    if dt_exch is not None:
                        delta_exch = max(0.0, (now_dt - dt_exch).total_seconds())

                # Provisional freshness determination
                is_stale = 0
                if ws_connected == 0:
                    is_stale = 1
                elif delta_obs is None or delta_obs > PROVISIONAL_MAX_OBS_AGE_SECONDS:
                    is_stale = 1
                elif delta_exch is not None and delta_exch > PROVISIONAL_MAX_EXCH_AGE_SECONDS:
                    is_stale = 1

                record = {
                    "table": "cache_samples",
                    "sample_time_utc": now_utc,
                    "sample_monotonic": sample_mono,
                    "enqueue_mono": time.monotonic(),
                    "symbol": sym,
                    "security_id": sec_id,
                    "basket_tier": tier,
                    "cached_price": float(price_val) if price_val is not None else None,
                    "cached_exchange_ts": clean_exch_str,
                    "delta_obs_seconds": delta_obs,
                    "delta_exch_seconds": delta_exch,
                    "ws_connected": ws_connected,
                    "reconnect_generation": reconnect_gen,
                    "is_pre_reconnect": is_pre_reconnect,
                    "is_stale_provisional": is_stale,
                    "is_missing_metadata": 0,
                }

            # Non-blocking enqueue
            try:
                self._queue.put_nowait(record)
            except queue.Full:
                with self._lock:
                    self._queue_overflow_drops += 1

        with self._lock:
            self._last_sample_time = now_utc
            self._last_sample_mono = sample_mono

    @staticmethod
    def _to_utc_datetime(ts_val: Any) -> Optional[datetime]:
        """Converts raw numeric or ISO exchange timestamp to timezone-aware UTC datetime."""
        if ts_val is None or isinstance(ts_val, bool):
            return None
        if isinstance(ts_val, datetime):
            return ts_val if ts_val.tzinfo is not None else ts_val.replace(tzinfo=timezone.utc)
        if isinstance(ts_val, (int, float)):
            try:
                v = float(ts_val)
                if not math.isfinite(v) or v <= 0 or v == 315532800:
                    return None
                if v >= 1e12:
                    v /= 1000.0
                return datetime.fromtimestamp(v, tz=timezone.utc)
            except (ValueError, TypeError, OverflowError, OSError):
                return None
        if isinstance(ts_val, str):
            clean = ts_val.strip()
            if not clean:
                return None
            try:
                v = float(clean)
                if math.isfinite(v) and v > 0 and v != 315532800:
                    if v >= 1e12:
                        v /= 1000.0
                    return datetime.fromtimestamp(v, tz=timezone.utc)
            except (ValueError, TypeError, OverflowError):
                pass
            try:
                dt = datetime.fromisoformat(clean.replace("Z", "+00:00"))
                return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
            except (ValueError, TypeError):
                return None
        return None

    # ── Dedicated Database Writer Thread ──────────────────────────────────────

    def _init_sqlite_db(self, conn: sqlite3.Connection) -> None:
        """Initializes SQLite schema and WAL mode."""
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS raw_packet_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                callback_observed_utc TEXT NOT NULL,
                callback_observed_mono REAL NOT NULL,
                symbol TEXT NOT NULL,
                security_id TEXT NOT NULL,
                basket_tier TEXT NOT NULL,
                packet_price REAL,
                exchange_timestamp TEXT,
                inter_tick_interval_sec REAL,
                reconnect_generation INTEGER NOT NULL,
                queue_delay_ms REAL,
                queue_depth INTEGER NOT NULL,
                queue_overflow_drops INTEGER NOT NULL,
                is_missing_exchange_ts INTEGER NOT NULL
            );
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS cache_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sample_time_utc TEXT NOT NULL,
                sample_monotonic REAL NOT NULL,
                symbol TEXT NOT NULL,
                security_id TEXT NOT NULL,
                basket_tier TEXT NOT NULL,
                cached_price REAL,
                cached_exchange_ts TEXT,
                delta_obs_seconds REAL,
                delta_exch_seconds REAL,
                ws_connected INTEGER NOT NULL,
                reconnect_generation INTEGER NOT NULL,
                is_pre_reconnect INTEGER NOT NULL,
                is_stale_provisional INTEGER NOT NULL,
                is_missing_metadata INTEGER NOT NULL,
                queue_delay_ms REAL,
                queue_depth INTEGER NOT NULL,
                queue_overflow_drops INTEGER NOT NULL
            );
        """)
        conn.commit()

    def _writer_run_loop(self) -> None:
        """
        Background daemon thread owning the dedicated SQLite database connection.
        Consumes from bounded queue in batches (up to 100 records or 0.5s timeout).
        Executes parameterized bulk inserts in explicit transactions.
        Drains all remaining records upon receiving stop signal.
        """
        logger.info(f"FreshnessTelemetryWriter thread started targeting '{self.db_path}'.")
        conn: Optional[sqlite3.Connection] = None

        try:
            db_dir = os.path.dirname(self.db_path)
            if db_dir:
                os.makedirs(db_dir, exist_ok=True)
            conn = sqlite3.connect(self.db_path, timeout=10.0)
            self._init_sqlite_db(conn)
        except Exception as e:
            logger.critical(f"FreshnessTelemetryWriter failed to open/initialize SQLite database: {e}", exc_info=True)
            with self._lock:
                self._writer_error_count += 1
                self._state = "FAILED"
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass
            return

        batch: List[Dict[str, Any]] = []

        while not self._stop_event.is_set():
            try:
                # Wait up to 0.5s for incoming item
                item = self._queue.get(timeout=0.5)
                batch.append(item)
                # Pull any additional available items up to batch size 100
                while len(batch) < 100:
                    try:
                        batch.append(self._queue.get_nowait())
                    except queue.Empty:
                        break

                if batch:
                    self._flush_batch(conn, batch)
                    batch.clear()

            except queue.Empty:
                # Timeout elapsed with no items; continue
                continue
            except Exception as e:
                logger.error(f"Error in telemetry writer batch processing: {e}")
                with self._lock:
                    self._writer_error_count += 1

        # Drain remaining records upon stop
        logger.info("FreshnessTelemetryWriter draining remaining queue records...")
        drain_batch: List[Dict[str, Any]] = []
        while not self._queue.empty():
            try:
                drain_batch.append(self._queue.get_nowait())
                if len(drain_batch) >= 100:
                    self._flush_batch(conn, drain_batch)
                    drain_batch.clear()
            except queue.Empty:
                break

        if drain_batch:
            self._flush_batch(conn, drain_batch)
            drain_batch.clear()

        try:
            conn.close()
            logger.info("FreshnessTelemetryWriter closed SQLite database cleanly.")
        except Exception as close_err:
            logger.debug(f"Error closing SQLite database: {close_err}")

    def _flush_batch(self, conn: sqlite3.Connection, batch: List[Dict[str, Any]]) -> None:
        """Flushes a batch of records into SQLite using parameterized transactions."""
        if not batch or conn is None:
            return

        now_mono = time.monotonic()
        raw_events: List[Tuple] = []
        samples: List[Tuple] = []

        with self._lock:
            current_drops = self._queue_overflow_drops
            current_depth = self._queue.qsize()

        for rec in batch:
            q_delay_ms = max(0.0, (now_mono - rec.get("enqueue_mono", now_mono)) * 1000.0)
            tbl = rec.get("table")

            if tbl == "raw_packet_events":
                raw_events.append((
                    rec["callback_observed_utc"],
                    rec["callback_observed_mono"],
                    rec["symbol"],
                    rec["security_id"],
                    rec["basket_tier"],
                    rec["packet_price"],
                    rec["exchange_timestamp"],
                    rec["inter_tick_interval_sec"],
                    rec["reconnect_generation"],
                    q_delay_ms,
                    current_depth,
                    current_drops,
                    rec["is_missing_exchange_ts"],
                ))
            elif tbl == "cache_samples":
                samples.append((
                    rec["sample_time_utc"],
                    rec["sample_monotonic"],
                    rec["symbol"],
                    rec["security_id"],
                    rec["basket_tier"],
                    rec["cached_price"],
                    rec["cached_exchange_ts"],
                    rec["delta_obs_seconds"],
                    rec["delta_exch_seconds"],
                    rec["ws_connected"],
                    rec["reconnect_generation"],
                    rec["is_pre_reconnect"],
                    rec["is_stale_provisional"],
                    rec["is_missing_metadata"],
                    q_delay_ms,
                    current_depth,
                    current_drops,
                ))

        try:
            if raw_events:
                conn.executemany("""
                    INSERT INTO raw_packet_events (
                        callback_observed_utc, callback_observed_mono, symbol, security_id,
                        basket_tier, packet_price, exchange_timestamp, inter_tick_interval_sec,
                        reconnect_generation, queue_delay_ms, queue_depth, queue_overflow_drops,
                        is_missing_exchange_ts
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """, raw_events)

            if samples:
                conn.executemany("""
                    INSERT INTO cache_samples (
                        sample_time_utc, sample_monotonic, symbol, security_id,
                        basket_tier, cached_price, cached_exchange_ts, delta_obs_seconds,
                        delta_exch_seconds, ws_connected, reconnect_generation, is_pre_reconnect,
                        is_stale_provisional, is_missing_metadata, queue_delay_ms, queue_depth,
                        queue_overflow_drops
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """, samples)

            conn.commit()

            with self._lock:
                self._records_written_count += len(raw_events) + len(samples)
                self._last_writer_success_time = datetime.now(timezone.utc).isoformat()

        except Exception as flush_err:
            logger.error(f"Failed to flush telemetry batch to SQLite: {flush_err}")
            with self._lock:
                self._writer_error_count += 1
            try:
                conn.rollback()
            except Exception:
                pass

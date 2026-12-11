import os
import json
import math
import time
import logging
import threading
import asyncio
import datetime
from typing import Dict, Set, Callable, List, Optional, Any, Tuple

logger = logging.getLogger("MarketStreamManager")

DEFAULT_INGRESS_QUEUE_SIZE = 1000
DEFAULT_CLIENT_QUEUE_SIZE = 100


class MarketBroadcaster:
    """
    Production-grade Asyncio Market Data Broadcaster and Thread-Safe Tick Bridge.

    Architecture:
    1. PaytmLiveBroadcast worker thread invokes on_broker_tick().
    2. loop.call_soon_threadsafe() schedules enqueueing on the asyncio event loop.
       CRITICAL: asyncio.Queue.put_nowait() is NEVER called directly from the broker thread.
    3. Bounded ingress queue drops oldest ticks if queue capacity is exceeded,
       ensuring the broker thread is never blocked.
    4. Async worker task decodes tick events into standardized LiveEventModel structures
       and dispatches them to matching subscribed client queues.
    5. Each mobile client has an isolated bounded queue. Slow clients drop ticks
       independently without impacting other clients or the server.
    6. Upstream subscription reference counting ensures PaytmLiveBroadcast.subscribe()
       is called exactly once per instrument (deduplication) and unsubscribed when all
       clients detach.
    """

    _instance: Optional["MarketBroadcaster"] = None
    _lock = threading.Lock()
    _instrument_lookup_lock = threading.Lock()

    @classmethod
    def get_instance(cls) -> "MarketBroadcaster":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset_for_testing(cls) -> None:
        """Resets singleton state for isolated unit tests."""
        with cls._lock:
            if cls._instance:
                cls._instance._cleanup_tasks_sync()
                if cls._instance._is_callback_registered:
                    try:
                        from market.paytm_websocket import PaytmLiveBroadcast
                        PaytmLiveBroadcast.get_instance().remove_callback(cls._instance.on_broker_tick)
                    except Exception:
                        pass
                if getattr(cls._instance, "_is_dhan_callback_registered", False):
                    try:
                        from market.dhan_websocket import DhanLiveBroadcast
                        DhanLiveBroadcast.get_instance().remove_callback(cls._instance.on_broker_tick)
                        DhanLiveBroadcast.get_instance().disconnect()
                    except Exception:
                        pass
            cls._instance = None

    _ANGEL_PREFIX_TO_TYPE: Dict[str, int] = {
        "NSE": 1,
        "NSE_CM": 1,
        "NFO": 2,
        "NSE_FO": 2,
        "BSE": 3,
        "BSE_CM": 3,
        "BFO": 4,
        "BSE_FO": 4,
        "MCX": 5,
        "MCX_FO": 5,
        "NCX": 7,
        "NCX_FO": 7,
        "CDS": 13,
        "CDE_FO": 13,
    }
    _ANGEL_TYPE_TO_CANON_PREFIX: Dict[int, str] = {
        1: "NSE_CM",
        2: "NSE_FO",
        3: "BSE_CM",
        4: "BSE_FO",
        5: "MCX_FO",
        7: "NCX_FO",
        13: "CDE_FO",
    }
    _ANGEL_TYPE_TO_SHORT_PREFIX: Dict[int, str] = {
        1: "NSE",
        2: "NFO",
        3: "BSE",
        4: "BFO",
        5: "MCX",
        7: "NCX",
        13: "CDS",
    }

    def __init__(
        self,
        ingress_queue_size: int = DEFAULT_INGRESS_QUEUE_SIZE,
        market_provider: Optional[str] = None,
        angel_ws: Optional[Any] = None,
        angel_symbol_resolver: Optional[Callable[[str], Any]] = None,
    ):
        self._ingress_queue_size = ingress_queue_size
        self._explicit_market_provider: Optional[str] = (
            market_provider.strip().lower() if isinstance(market_provider, str) and market_provider.strip() else None
        )
        self._angel_ws: Optional[Any] = angel_ws
        self._angel_symbol_resolver: Optional[Callable[[str], Any]] = angel_symbol_resolver
        self._is_angel_callback_registered: bool = False
        self._angel_connect_task: Optional[asyncio.Task] = None
        self._last_angel_error: Optional[str] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._worker_task: Optional[asyncio.Task] = None
        self._running: bool = False

        self._ingress_queue: Optional[asyncio.Queue] = None
        self._clients: Dict[str, asyncio.Queue] = {}
        self._client_topics: Dict[str, Set[str]] = {}
        self._client_topic_sec_ids: Dict[str, Dict[str, str]] = {}
        self._topic_subscribers: Dict[str, Set[str]] = {}
        self._upstream_subscribers: Dict[str, Set[str]] = {}
        self._upstream_ref_counts: Dict[str, int] = {}
        self._sec_id_to_symbols: Dict[str, Set[str]] = {}
        self._symbol_to_sec_id: Dict[str, str] = {}

        self._is_callback_registered: bool = False
        self._is_dhan_callback_registered: bool = False
        self._ingress_dropped_count: int = 0
        self._client_dropped_count: int = 0
        self._ticks_dispatched: int = 0

        self._broker_connect_in_flight: bool = False
        self._last_broker_connect_failure_ts: float = 0.0
        self._broker_retry_cooldown_seconds: float = 30.0
        self._broker_connect_thread: Optional[threading.Thread] = None
        self._missing_creds_logged: bool = False

        self._dhan_connect_in_flight: bool = False
        self._last_dhan_connect_failure_ts: float = 0.0
        self._dhan_retry_cooldown_seconds: float = 30.0
        self._dhan_connect_thread: Optional[threading.Thread] = None
        self._missing_dhan_creds_logged: bool = False

    # ── Lifecycle & Bridge Startup ───────────────────────────────────────────

    def start(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        """
        Starts the broadcast worker on the provided or currently running event loop.
        Registers the thread-safe tick bridge with PaytmLiveBroadcast singleton.
        """
        with self._lock:
            target_loop = loop
            if target_loop is None:
                try:
                    target_loop = asyncio.get_running_loop()
                except RuntimeError:
                    pass

            if target_loop is None or target_loop.is_closed():
                logger.warning("MarketBroadcaster.start() called without an active asyncio event loop.")
                return

            if self._running and self._loop == target_loop and self._worker_task and not self._worker_task.done():
                return

            if self._running:
                self._cleanup_tasks_sync()

            self._loop = target_loop
            self._ingress_queue = asyncio.Queue(maxsize=self._ingress_queue_size)
            self._running = True
            self._worker_task = target_loop.create_task(self._broadcast_worker())

            if self._is_angel_mode():
                angel_ws = self._get_or_create_angel_ws()
                if angel_ws is not None and not self._is_angel_callback_registered:
                    try:
                        angel_ws.add_callback(self.on_broker_tick)
                        self._is_angel_callback_registered = True
                        logger.info("MarketBroadcaster registered callback with AngelLiveBroadcast.")
                    except Exception as e:
                        self._last_angel_error = str(e)
                        logger.warning(f"Could not register callback with AngelLiveBroadcast: {e}")
            else:
                # Register callback with PaytmLiveBroadcast (idempotent, single connection)
                if not self._is_callback_registered:
                    try:
                        from market.paytm_websocket import PaytmLiveBroadcast
                        pb = PaytmLiveBroadcast.get_instance()
                        pb.add_callback(self.on_broker_tick)
                        self._is_callback_registered = True
                        logger.info("MarketBroadcaster registered callback with PaytmLiveBroadcast.")
                    except Exception as e:
                        logger.warning(f"Could not register callback with PaytmLiveBroadcast: {e}")

                # Register callback with DhanLiveBroadcast (idempotent, single connection)
                if not self._is_dhan_callback_registered:
                    try:
                        from market.dhan_websocket import DhanLiveBroadcast
                        db = DhanLiveBroadcast.get_instance()
                        db.add_callback(self.on_broker_tick)
                        self._is_dhan_callback_registered = True
                        logger.info("MarketBroadcaster registered callback with DhanLiveBroadcast.")
                    except Exception as e:
                        logger.warning(f"Could not register callback with DhanLiveBroadcast: {e}")

        if self._is_angel_mode():
            self._ensure_angel_upstream_connected()
        else:
            self._ensure_upstream_connected()

    async def stop(self) -> None:
        """
        Cleanly terminates the broadcast worker, unregisters callbacks, and flushes queues.
        """
        with self._lock:
            self._running = False
            worker_task = self._worker_task
            self._worker_task = None
            angel_connect_task = self._angel_connect_task
            self._angel_connect_task = None
            angel_ws = self._angel_ws if self._is_angel_callback_registered else None
            if angel_ws is not None:
                try:
                    angel_ws.remove_callback(self.on_broker_tick)
                    self._is_angel_callback_registered = False
                    logger.info("MarketBroadcaster unregistered callback from AngelLiveBroadcast.")
                except Exception as e:
                    logger.warning(f"Could not remove callback from AngelLiveBroadcast: {e}")
            if self._is_callback_registered:
                try:
                    from market.paytm_websocket import PaytmLiveBroadcast
                    pb = PaytmLiveBroadcast.get_instance()
                    pb.remove_callback(self.on_broker_tick)
                    self._is_callback_registered = False
                    logger.info("MarketBroadcaster unregistered callback from PaytmLiveBroadcast.")
                except Exception as e:
                    logger.warning(f"Could not remove callback from PaytmLiveBroadcast: {e}")

            if self._is_dhan_callback_registered:
                try:
                    from market.dhan_websocket import DhanLiveBroadcast
                    db = DhanLiveBroadcast.get_instance()
                    db.remove_callback(self.on_broker_tick)
                    db.disconnect()
                    self._is_dhan_callback_registered = False
                    logger.info("MarketBroadcaster unregistered callback from DhanLiveBroadcast.")
                except Exception as e:
                    logger.warning(f"Could not remove callback from DhanLiveBroadcast: {e}")

        if angel_connect_task and not angel_connect_task.done():
            angel_connect_task.cancel()
            try:
                await angel_connect_task
            except asyncio.CancelledError:
                pass

        if angel_ws is not None:
            try:
                await angel_ws.disconnect()
            except Exception as e:
                logger.warning(f"Error disconnecting AngelLiveBroadcast: {e}")

        if worker_task and not worker_task.done():
            worker_task.cancel()
            try:
                await worker_task
            except asyncio.CancelledError:
                pass

        with self._lock:
            self._ingress_queue = None
            self._loop = None
        logger.info("MarketBroadcaster stopped cleanly.")

    def _cleanup_tasks_sync(self) -> None:
        self._running = False
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            self._worker_task = None
        self._ingress_queue = None

    def _is_angel_mode(self) -> bool:
        if self._explicit_market_provider is not None:
            return self._explicit_market_provider == "angel"
        return os.environ.get("MARKET_PROVIDER", "paytm").strip().lower() == "angel"

    def _get_or_create_angel_ws(self) -> Optional[Any]:
        if self._angel_ws is not None:
            return self._angel_ws
        try:
            from market.angel_websocket import AngelLiveBroadcast
            from market.angel_auth_manager import AngelAuthManager

            def _headers_provider() -> Dict[str, str]:
                auth_mgr = AngelAuthManager.get_instance()
                hdrs = auth_mgr.get_auth_headers()
                creds = auth_mgr.load_credentials()
                return {
                    "Authorization": hdrs.get("Authorization", ""),
                    "x-api-key": hdrs.get("X-PrivateKey", ""),
                    "x-client-code": str(creds.get("client_code") or ""),
                    "x-feed-token": str(auth_mgr.feed_token or ""),
                }

            def _refresh_cb() -> bool:
                return AngelAuthManager.get_instance().refresh_tokens()

            self._angel_ws = AngelLiveBroadcast(
                headers_provider=_headers_provider,
                refresh_callback=_refresh_cb,
            )
            return self._angel_ws
        except Exception as e:
            self._last_angel_error = str(e)
            logger.warning(f"MarketBroadcaster: Could not construct AngelLiveBroadcast: {e}")
            return None

    def _ensure_angel_upstream_connected(self) -> bool:
        with self._lock:
            if not self._running or not self._is_angel_mode():
                return False
            loop = self._loop
            if loop is None or loop.is_closed():
                return False
            if self._angel_connect_task is not None and not self._angel_connect_task.done():
                return False
            angel_ws = self._get_or_create_angel_ws()
            if angel_ws is None or angel_ws.is_connected():
                return False
            self._angel_connect_task = loop.create_task(self._connect_angel_ws_async(angel_ws))
            return True

    async def _connect_angel_ws_async(self, angel_ws: Any) -> None:
        try:
            ok = await angel_ws.connect()
            if not ok:
                self._last_angel_error = getattr(angel_ws, "last_error", "AngelLiveBroadcast connection failed.")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._last_angel_error = str(e)
            logger.warning(f"MarketBroadcaster: AngelLiveBroadcast connect error: {e}")

    @classmethod
    def _angel_sec_id_to_exchange_token(cls, sec_id: str) -> Tuple[int, str]:
        s = str(sec_id or "").strip().upper()
        if not s:
            raise ValueError("Empty Angel security identifier.")
        if ":" in s:
            prefix, tok = s.split(":", 1)
            prefix = prefix.strip()
            tok = tok.strip()
            exch_type = cls._ANGEL_PREFIX_TO_TYPE.get(prefix)
            if exch_type is None:
                raise ValueError(f"Unsupported Angel exchange segment: {prefix}")
            if not tok or not tok.isdigit():
                raise ValueError(f"Invalid Angel token for {prefix}: {tok!r}")
            return exch_type, tok
        if s.isdigit():
            return 1, s
        raise ValueError(f"Ambiguous or invalid Angel security identifier: {s!r}")

    def _resolve_angel_security_id(self, clean: str) -> str:
        """
        Resolves Angel symbols/tokens strictly without touching PaytmMoneyProvider or Dhan.
        Fails closed (returns '') for unknown or unsupported exchange segments.
        """
        if not clean:
            return ""
        if clean in ("*", "GLOBAL", "MARKET", "SYSTEM"):
            return clean
        if clean.isdigit():
            return clean
        if ":" in clean:
            prefix, tok = clean.split(":", 1)
            prefix = prefix.strip().upper()
            tok = tok.strip()
            exch_type = self._ANGEL_PREFIX_TO_TYPE.get(prefix)
            if exch_type is None or not tok or not tok.isdigit():
                self._last_angel_error = f"Unsupported or invalid Angel identifier: {clean}"
                return ""
            canon_prefix = self._ANGEL_TYPE_TO_CANON_PREFIX[exch_type]
            return tok if exch_type == 1 else f"{canon_prefix}:{tok}"

        if self._angel_symbol_resolver is not None:
            try:
                resolved = self._angel_symbol_resolver(clean)
            except Exception as e:
                self._last_angel_error = f"Angel resolver error for '{clean}': {e}"
                return ""
            if isinstance(resolved, dict):
                exch_seg = str(resolved.get("exch_seg") or "").strip().upper()
                tok = str(resolved.get("token") or "").strip()
                exch_type = self._ANGEL_PREFIX_TO_TYPE.get(exch_seg)
                if exch_type is None or not tok or not tok.isdigit():
                    self._last_angel_error = f"Unsupported Angel resolved metadata for '{clean}'"
                    return ""
                canon_prefix = self._ANGEL_TYPE_TO_CANON_PREFIX[exch_type]
                canon_id = tok if exch_type == 1 else f"{canon_prefix}:{tok}"
                with self._lock:
                    self._symbol_to_sec_id[clean] = canon_id
                    self._sec_id_to_symbols.setdefault(canon_id, set()).add(clean)
                return canon_id
            if isinstance(resolved, str) and resolved.strip():
                r_clean = resolved.strip().upper()
                try:
                    exch_type, tok = self._angel_sec_id_to_exchange_token(r_clean)
                except ValueError as e:
                    self._last_angel_error = str(e)
                    return ""
                canon_prefix = self._ANGEL_TYPE_TO_CANON_PREFIX[exch_type]
                canon_id = tok if exch_type == 1 else f"{canon_prefix}:{tok}"
                with self._lock:
                    self._symbol_to_sec_id[clean] = canon_id
                    self._sec_id_to_symbols.setdefault(canon_id, set()).add(clean)
                return canon_id

        self._last_angel_error = f"Unresolved Angel symbol '{clean}' (no Paytm fallback)."
        return ""

    async def _call_angel_upstream_subscribe(self, sec_ids: List[str]) -> None:
        angel_ws = self._get_or_create_angel_ws()
        if angel_ws is None:
            return
        by_exch: Dict[int, List[str]] = {}
        for sid in sec_ids:
            try:
                exch, tok = self._angel_sec_id_to_exchange_token(sid)
            except ValueError as e:
                self._last_angel_error = str(e)
                logger.warning(f"MarketBroadcaster: Rejected invalid Angel subscription '{sid}': {e}")
                continue
            by_exch.setdefault(exch, []).append(tok)
        for exch, toks in by_exch.items():
            try:
                await angel_ws.subscribe("market_broadcaster", exch, toks, mode=1)
            except Exception as e:
                self._last_angel_error = str(e)
                logger.warning(f"MarketBroadcaster: Angel subscribe failed ({exch}): {e}")

    async def _call_angel_upstream_unsubscribe(self, sec_ids: List[str]) -> None:
        angel_ws = self._angel_ws
        if angel_ws is None:
            return
        by_exch: Dict[int, List[str]] = {}
        for sid in sec_ids:
            try:
                exch, tok = self._angel_sec_id_to_exchange_token(sid)
            except ValueError as e:
                self._last_angel_error = str(e)
                continue
            by_exch.setdefault(exch, []).append(tok)
        for exch, toks in by_exch.items():
            try:
                await angel_ws.unsubscribe("market_broadcaster", exch, toks, mode=1)
            except Exception as e:
                self._last_angel_error = str(e)
                logger.warning(f"MarketBroadcaster: Angel unsubscribe failed ({exch}): {e}")

    # ── Cold-Start Paytm Broker Connection (Single-Flight) ───────────────────

    @staticmethod
    def _is_valid_credential_value(value: Optional[str]) -> bool:
        if value is None:
            return False
        s = str(value).strip()
        if not s:
            return False
        upper = s.upper()
        if (
            upper.startswith("MOCK")
            or upper.startswith("YOUR_PAYTM_")
            or upper.startswith("YOUR_DHAN_")
            or upper in ("YOUR_API_KEY", "YOUR_CLIENT_ID", "YOUR_ACCESS_TOKEN")
        ):
            return False
        return True

    def _has_valid_broker_credentials(self, pb: Optional[Any] = None) -> bool:
        """
        Inspects PaytmAuthManager (and active env/broadcast token state) to determine
        whether live broker authentication can proceed without inventing a separate auth path.
        """
        try:
            from market.paytm_auth_manager import PaytmAuthManager
            auth_mgr = PaytmAuthManager.get_instance()
        except Exception as e:
            logger.debug(f"MarketBroadcaster: Failed accessing PaytmAuthManager: {e}")
            return False

        pb_pub_token = getattr(pb, "public_access_token", None) if pb is not None else None
        pub_token = (
            getattr(auth_mgr, "public_access_token", None)
            or os.environ.get("PAYTM_PUBLIC_ACCESS_TOKEN")
            or pb_pub_token
        )

        try:
            is_auth = bool(auth_mgr.is_authenticated())
        except Exception:
            is_auth = False

        if is_auth and self._is_valid_credential_value(pub_token):
            return True

        api_key = getattr(auth_mgr, "api_key", None) or os.environ.get("PAYTM_API_KEY")
        api_secret = getattr(auth_mgr, "api_secret", None) or os.environ.get("PAYTM_API_SECRET")
        request_token = getattr(auth_mgr, "request_token", None) or os.environ.get("PAYTM_REQUEST_TOKEN")

        return (
            self._is_valid_credential_value(api_key)
            and self._is_valid_credential_value(api_secret)
            and self._is_valid_credential_value(request_token)
        )

    def _ensure_upstream_connected(self) -> bool:
        """
        Triggers non-blocking single-flight cold-start of PaytmLiveBroadcast via
        PaytmMoneyProvider.connect() when disconnected and valid credentials exist.
        """
        now = time.monotonic()
        with self._lock:
            if not self._running or self._broker_connect_in_flight:
                return False
            if (
                self._last_broker_connect_failure_ts > 0.0
                and (now - self._last_broker_connect_failure_ts) < self._broker_retry_cooldown_seconds
            ):
                return False

        try:
            from market.paytm_websocket import PaytmLiveBroadcast
            pb = PaytmLiveBroadcast.get_instance()
            if pb.is_connected() or bool(getattr(pb, "_is_connecting", False)):
                return False
        except Exception as e:
            logger.debug(f"MarketBroadcaster: Could not inspect PaytmLiveBroadcast state: {e}")
            return False

        if not self._has_valid_broker_credentials(pb):
            with self._lock:
                if not self._missing_creds_logged:
                    logger.warning(
                        "MarketBroadcaster: Paytm broker credentials unavailable or expired; "
                        "skipping live PaytmLiveBroadcast cold-start."
                    )
                    self._missing_creds_logged = True
            return False

        with self._lock:
            if not self._running or self._broker_connect_in_flight:
                return False
            self._broker_connect_in_flight = True
            self._missing_creds_logged = False

        worker = threading.Thread(
            target=self._broker_connect_worker,
            name="PaytmColdStartConnect",
            daemon=True,
        )
        with self._lock:
            self._broker_connect_thread = worker

        try:
            worker.start()
            return True
        except Exception as e:
            with self._lock:
                self._broker_connect_in_flight = False
                self._last_broker_connect_failure_ts = time.monotonic()
                self._broker_connect_thread = None
            logger.warning(f"MarketBroadcaster: Failed launching cold-start thread: {e}")
            return False

    def _broker_connect_worker(self) -> None:
        """Background daemon worker calling PaytmMoneyProvider.connect() outside event loop."""
        try:
            from market.paytm_websocket import PaytmLiveBroadcast
            pb = PaytmLiveBroadcast.get_instance()
            if pb.is_connected() or bool(getattr(pb, "_is_connecting", False)):
                with self._lock:
                    self._last_broker_connect_failure_ts = 0.0
                return

            from market.paytm_provider import PaytmMoneyProvider
            provider = PaytmMoneyProvider()
            connected = bool(provider.connect())
            if not connected:
                with self._lock:
                    self._last_broker_connect_failure_ts = time.monotonic()
                logger.warning("MarketBroadcaster: PaytmMoneyProvider.connect() returned False during cold-start.")
                return

            with self._lock:
                self._last_broker_connect_failure_ts = 0.0
                active_upstream = list(self._upstream_ref_counts.keys())

            # If upstream transitioned straight to connected before pb._on_open ran
            # (or missed any active instrument in subscribed_instruments), replay idempotently.
            if active_upstream and pb.is_connected():
                pb_subs = getattr(pb, "subscribed_instruments", None)
                if isinstance(pb_subs, set):
                    missing_sids = [sid for sid in active_upstream if sid not in pb_subs]
                    if missing_sids:
                        self._call_upstream_subscribe(missing_sids)
        except Exception as e:
            with self._lock:
                self._last_broker_connect_failure_ts = time.monotonic()
            logger.warning(f"MarketBroadcaster: Broker cold-start worker failed safely: {e}")
        finally:
            with self._lock:
                self._broker_connect_in_flight = False

    # ── Lazy Dhan Broker Connection (Single-Flight) ──────────────────────────

    def _has_valid_dhan_credentials(self, db: Optional[Any] = None) -> bool:
        """
        Inspects DhanLiveBroadcast instance, environment variables, and config.json
        to determine whether live Dhan authentication can proceed.
        """
        if db is not None:
            cid = getattr(db, "client_id", None)
            tok = getattr(db, "access_token", None)
            if self._is_valid_credential_value(cid) and self._is_valid_credential_value(tok):
                return True

        env_cid = os.environ.get("DHAN_CLIENT_ID")
        env_tok = os.environ.get("DHAN_ACCESS_TOKEN")
        if self._is_valid_credential_value(env_cid) and self._is_valid_credential_value(env_tok):
            return True

        try:
            import json
            cfg_path = os.path.join(os.getcwd(), "config.json")
            if os.path.exists(cfg_path):
                with open(cfg_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    if isinstance(cfg, dict):
                        dhan_block = cfg.get("dhan", {})
                        if isinstance(dhan_block, dict):
                            cid = dhan_block.get("client_id") or cfg.get("dhan_client_id")
                            tok = dhan_block.get("access_token") or cfg.get("dhan_access_token")
                            if self._is_valid_credential_value(cid) and self._is_valid_credential_value(tok):
                                return True
        except Exception:
            pass

        return False

    def _ensure_dhan_upstream_connected(self) -> bool:
        """
        Triggers non-blocking single-flight lazy connect of DhanLiveBroadcast
        when disconnected and valid credentials exist.
        """
        now = time.monotonic()
        with self._lock:
            if not self._running or self._dhan_connect_in_flight:
                return False
            if (
                self._last_dhan_connect_failure_ts > 0.0
                and (now - self._last_dhan_connect_failure_ts) < self._dhan_retry_cooldown_seconds
            ):
                return False

        try:
            from market.dhan_websocket import DhanLiveBroadcast
            db = DhanLiveBroadcast.get_instance()
            if db.is_connected() or bool(getattr(db, "_is_connecting", False)):
                return False
        except Exception as e:
            logger.debug(f"MarketBroadcaster: Could not inspect DhanLiveBroadcast state: {e}")
            return False

        if not self._has_valid_dhan_credentials(db):
            with self._lock:
                if not self._missing_dhan_creds_logged:
                    logger.warning(
                        "MarketBroadcaster: Dhan credentials unavailable; "
                        "skipping live DhanLiveBroadcast connect."
                    )
                    self._missing_dhan_creds_logged = True
            return False

        with self._lock:
            if not self._running or self._dhan_connect_in_flight:
                return False
            self._dhan_connect_in_flight = True
            self._missing_dhan_creds_logged = False

        worker = threading.Thread(
            target=self._dhan_connect_worker,
            name="DhanLazyConnect",
            daemon=True,
        )
        with self._lock:
            self._dhan_connect_thread = worker

        try:
            worker.start()
            return True
        except Exception as e:
            with self._lock:
                self._dhan_connect_in_flight = False
                self._last_dhan_connect_failure_ts = time.monotonic()
                self._dhan_connect_thread = None
            logger.warning(f"MarketBroadcaster: Failed launching Dhan connect thread: {e}")
            return False

    def _dhan_connect_worker(self) -> None:
        """Background daemon worker calling DhanLiveBroadcast.connect() outside event loop."""
        try:
            from market.dhan_websocket import DhanLiveBroadcast
            db = DhanLiveBroadcast.get_instance()
            if db.is_connected() or bool(getattr(db, "_is_connecting", False)):
                with self._lock:
                    self._last_dhan_connect_failure_ts = 0.0
                return

            connected = bool(db.connect())
            if not connected:
                with self._lock:
                    self._last_dhan_connect_failure_ts = time.monotonic()
                logger.warning("MarketBroadcaster: DhanLiveBroadcast.connect() returned False.")
                return

            with self._lock:
                self._last_dhan_connect_failure_ts = 0.0
                active_upstream = list(self._upstream_ref_counts.keys())

            bse_active = [sid for sid in active_upstream if self._is_bse_identifier(sid)]
            if bse_active and db.is_connected():
                db_subs = getattr(db, "subscribed_instruments", None)
                if isinstance(db_subs, set):
                    missing = [
                        sid for sid in bse_active
                        if (sid[4:] if sid.startswith("BSE:") else sid) not in db_subs
                    ]
                    if missing:
                        self._call_dhan_upstream_subscribe(missing)
                else:
                    self._call_dhan_upstream_subscribe(bse_active)
        except Exception as e:
            with self._lock:
                self._last_dhan_connect_failure_ts = time.monotonic()
            logger.warning(f"MarketBroadcaster: Dhan connect worker failed safely: {e}")
        finally:
            with self._lock:
                self._dhan_connect_in_flight = False

    # ── Thread-Safe Tick Ingress Bridge ──────────────────────────────────────

    def on_broker_tick(self, tick_data: Dict[str, Any]) -> None:
        """
        Thread-safe entry point called by the PaytmLiveBroadcast worker thread.
        CRITICAL: Never executes asyncio queue operations directly.
        Dispatches safely onto the owning event loop via loop.call_soon_threadsafe.
        """
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        try:
            loop.call_soon_threadsafe(self._enqueue_tick_on_loop, tick_data)
        except RuntimeError:
            # Event loop was closed concurrently
            pass

    def _enqueue_tick_on_loop(self, tick_data: Dict[str, Any]) -> None:
        """
        Runs on the asyncio event loop.
        Safely enqueues the tick into the bounded ingress queue, dropping the oldest
        tick if the buffer is full to prevent memory leaks and slow-consumer lag.
        """
        with self._lock:
            ingress_q = self._ingress_queue
            running = self._running
        if ingress_q is None or not running:
            return

        dropped = 0
        if ingress_q.full():
            try:
                ingress_q.get_nowait()
                dropped += 1
            except asyncio.QueueEmpty:
                pass

        try:
            ingress_q.put_nowait(tick_data)
        except asyncio.QueueFull:
            dropped += 1

        if dropped:
            with self._lock:
                self._ingress_dropped_count += dropped

    # ── Async Dispatcher Worker ──────────────────────────────────────────────

    async def _broadcast_worker(self) -> None:
        """
        Async worker continuously reading from ingress queue and fanning out to clients.
        """
        logger.info("MarketBroadcaster worker loop started.")
        while self.is_running:
            try:
                with self._lock:
                    ingress_q = self._ingress_queue
                if ingress_q is None:
                    break
                tick_data = await ingress_q.get()
                ingress_q.task_done()
                await self._dispatch_to_clients(tick_data)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in MarketBroadcaster worker loop: {e}", exc_info=True)
        logger.info("MarketBroadcaster worker loop terminated.")

    async def _dispatch_to_clients(self, tick_data: Dict[str, Any]) -> None:
        """
        Dispatches market ticks or system events to registered client queues.
        """
        with self._lock:
            if not self._clients:
                return
            is_broker_status = tick_data.get("event_type") == "broker_status"
            clients_snapshot = list(self._clients.items()) if is_broker_status else None

        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

        # Handle System / Broker Status Broadcasts
        if is_broker_status:
            event = {
                "topic": "system",
                "event_type": "broker_status",
                "data": tick_data.get("data", {}),
                "timestamp": tick_data.get("timestamp", now_iso),
            }
            for cid, q in clients_snapshot or ():
                self._push_to_client_queue(cid, q, event)
            with self._lock:
                self._ticks_dispatched += 1
            return

        # Handle Angel One Normalized Market Ticks
        if isinstance(tick_data, dict) and tick_data.get("provider") == "angel":
            token = str(tick_data.get("symbol_token") or "").strip()
            raw_ltp = tick_data.get("ltp")
            if not token or isinstance(raw_ltp, bool) or not isinstance(raw_ltp, (int, float)):
                return
            ltp_val = float(raw_ltp)
            if not math.isfinite(ltp_val) or ltp_val <= 0.0:
                return
            exch_type = tick_data.get("exchange_type", 1)
            canon_prefix = self._ANGEL_TYPE_TO_CANON_PREFIX.get(exch_type)
            if canon_prefix is None:
                return
            short_prefix = self._ANGEL_TYPE_TO_SHORT_PREFIX[exch_type]
            sec_id = token if exch_type == 1 else f"{canon_prefix}:{token}"
            with self._lock:
                if not self._clients:
                    return
                mapped_symbols = set(self._sec_id_to_symbols.get(sec_id, ()))
                matching_topics: Set[str] = {
                    f"{canon_prefix}:{token}",
                    f"{short_prefix}:{token}",
                    f"ticker:{canon_prefix}:{token}",
                    f"ticker:{short_prefix}:{token}",
                    "*",
                    "global",
                    "market",
                    "GLOBAL",
                    "MARKET",
                }
                if exch_type == 1:
                    matching_topics.add(token)
                    matching_topics.add(f"ticker:{token}")
                for sym in sorted(mapped_symbols):
                    matching_topics.add(sym)
                    matching_topics.add(f"ticker:{sym}")
                target_clients: Set[str] = set()
                for topic in matching_topics:
                    subs = self._topic_subscribers.get(topic)
                    if subs:
                        target_clients.update(subs)
                if not target_clients:
                    return
                client_queues = [
                    (cid, self._clients[cid])
                    for cid in target_clients
                    if cid in self._clients
                ]
            exch_ts = tick_data.get("exchange_timestamp")
            recv_ts = tick_data.get("received_at")
            exch_ts_val = exch_ts.isoformat() if hasattr(exch_ts, "isoformat") else exch_ts
            recv_ts_val = recv_ts.isoformat() if hasattr(recv_ts, "isoformat") else (recv_ts or now_iso)
            event = {
                "topic": sorted(mapped_symbols)[0] if mapped_symbols else sec_id,
                "event_type": "tick",
                "provider": "angel",
                "security_id": sec_id,
                "symbol_token": token,
                "exchange_type": exch_type,
                "subscription_mode": tick_data.get("subscription_mode", 1),
                "sequence_number": tick_data.get("sequence_number"),
                "ltp": ltp_val,
                "volume": tick_data.get("volume"),
                "exchange_timestamp": exch_ts_val,
                "received_at": recv_ts_val,
                "timestamp": recv_ts_val,
            }
            for cid, q in client_queues:
                self._push_to_client_queue(cid, q, event)
            with self._lock:
                self._ticks_dispatched += 1
            return

        # Handle Market Ticks from PaytmLiveBroadcast
        items = tick_data.get("data", [])
        if not isinstance(items, list):
            items = [tick_data] if isinstance(tick_data, dict) and "security_id" in tick_data else []

        for item in items:
            if not isinstance(item, dict):
                continue

            sec_id = str(item.get("security_id") or "").strip()
            ltp = item.get("last_price", item.get("lastPrice", item.get("ltp")))
            vol = item.get("volume", item.get("traded_volume"))

            if not sec_id and not item.get("symbol"):
                continue

            raw_sym = str(item.get("symbol") or "").strip().upper()
            if raw_sym.endswith(".NS"):
                raw_sym = raw_sym[:-3].strip()

            with self._lock:
                if not self._clients:
                    return

                mapped_symbols = sorted(self._sec_id_to_symbols.get(sec_id, ())) if sec_id else []

                # Compute all matching subscriber topics
                matching_topics: Set[str] = set()
                if sec_id:
                    matching_topics.add(sec_id)
                    matching_topics.add(f"ticker:{sec_id}")
                    for sym in mapped_symbols:
                        matching_topics.add(sym)
                        matching_topics.add(f"ticker:{sym}")

                if raw_sym:
                    matching_topics.add(raw_sym)
                    matching_topics.add(f"ticker:{raw_sym}")

                # Global topics
                matching_topics.add("*")
                matching_topics.add("global")
                matching_topics.add("market")
                matching_topics.add("GLOBAL")
                matching_topics.add("MARKET")

                # Collect target client IDs and snapshot their queues atomically under self._lock
                target_clients: Set[str] = set()
                for topic in matching_topics:
                    subscribers = self._topic_subscribers.get(topic)
                    if subscribers:
                        target_clients.update(subscribers)

                if not target_clients:
                    continue

                client_queues = [
                    (cid, self._clients[cid])
                    for cid in target_clients
                    if cid in self._clients
                ]

            if not client_queues:
                continue

            # Determine primary symbol label
            primary_topic = raw_sym or (mapped_symbols[0] if mapped_symbols else sec_id)

            extra_data = {
                k: v for k, v in item.items()
                if k not in ("security_id", "last_price", "lastPrice", "ltp", "volume", "traded_volume")
            }

            event = {
                "topic": primary_topic,
                "event_type": "tick",
                "data": {
                    "symbol": primary_topic,
                    "security_id": sec_id,
                    "last_price": float(ltp) if ltp is not None else 0.0,
                    "volume": int(vol) if vol is not None else 0,
                    **extra_data,
                },
                "timestamp": now_iso,
            }

            for cid, q in client_queues:
                self._push_to_client_queue(cid, q, event)
            with self._lock:
                self._ticks_dispatched += 1

    def _push_to_client_queue(self, client_id: str, queue: asyncio.Queue, event: Dict[str, Any]) -> None:
        """
        Enqueues an event for an individual client. Drops the oldest frame if this specific
        client's queue is full, preventing slow consumers from impacting others.
        """
        dropped = 0
        if queue.full():
            try:
                queue.get_nowait()
                dropped += 1
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            dropped += 1

        if dropped:
            with self._lock:
                self._client_dropped_count += dropped

    # ── Client Management & Upstream Deduplication ───────────────────────────

    async def register_client(self, client_id: str, queue_size: int = DEFAULT_CLIENT_QUEUE_SIZE) -> asyncio.Queue:
        """
        Registers a new client and allocates an independent bounded queue.
        """
        with self._lock:
            if client_id in self._clients:
                return self._clients[client_id]
            q: asyncio.Queue = asyncio.Queue(maxsize=queue_size)
            self._clients[client_id] = q
            self._client_topics[client_id] = set()
            self._client_topic_sec_ids[client_id] = {}
            logger.info(f"MarketBroadcaster: registered client '{client_id}' (active: {len(self._clients)})")
            return q

    async def unregister_client(self, client_id: str) -> None:
        """
        Unregisters a client, releases all of its active subscriptions exactly once,
        and decrements upstream ref counts only for securities that drop to zero distinct clients.
        """
        upstream_to_unsub: List[str] = []
        needs_resolution: List[str] = []

        with self._lock:
            if client_id not in self._clients:
                return
            topics_to_unsub = list(self._client_topics.get(client_id, set()))
            client_sec_map = self._client_topic_sec_ids.get(client_id, {})
            needs_resolution = [
                t for t in topics_to_unsub
                if t not in client_sec_map and t not in ("*", "GLOBAL", "MARKET", "SYSTEM")
            ]
            if not needs_resolution:
                if topics_to_unsub:
                    _, upstream_to_unsub = self._remove_client_topics_locked(
                        client_id,
                        topics_to_unsub,
                        resolved_sec_ids={},
                    )
                self._clients.pop(client_id, None)
                self._client_topics.pop(client_id, None)
                self._client_topic_sec_ids.pop(client_id, None)

        if needs_resolution:
            try:
                resolved_map = await self._resolve_security_ids_async(needs_resolution)
            except Exception as e:
                logger.warning(
                    f"MarketBroadcaster: Async resolution error during unregister_client('{client_id}'): {e}"
                )
                resolved_map = {t: self._normalize_clean_symbol(t) for t in needs_resolution}

            with self._lock:
                if client_id not in self._clients:
                    return
                topics_to_unsub = list(self._client_topics.get(client_id, set()))
                if topics_to_unsub:
                    _, upstream_to_unsub = self._remove_client_topics_locked(
                        client_id,
                        topics_to_unsub,
                        resolved_sec_ids=resolved_map,
                    )
                self._clients.pop(client_id, None)
                self._client_topics.pop(client_id, None)
                self._client_topic_sec_ids.pop(client_id, None)

        if upstream_to_unsub:
            if self._is_angel_mode():
                await self._call_angel_upstream_unsubscribe(upstream_to_unsub)
            else:
                self._call_upstream_unsubscribe(upstream_to_unsub)

        with self._lock:
            active_count = len(self._clients)
        logger.info(f"MarketBroadcaster: unregistered client '{client_id}' (active: {active_count})")

    async def subscribe_topics(self, client_id: str, topics: List[str]) -> List[str]:
        """
        Subscribes a client to a list of topics/symbols.
        Enforces upstream deduplication: counts distinct clients per resolved security ID
        and calls PaytmLiveBroadcast.subscribe() ONLY when an instrument transitions from 0 to 1 active client.
        """
        with self._lock:
            if client_id not in self._clients:
                return []

        normalized_topics: List[str] = []
        seen_in_call: Set[str] = set()
        for raw_topic in topics:
            topic = str(raw_topic or "").strip().upper()
            if not topic or topic in seen_in_call:
                continue
            seen_in_call.add(topic)
            normalized_topics.append(topic)

        if not normalized_topics:
            return []

        # Resolve canonical security IDs off the event loop and outside self._lock
        resolved_sec_ids: Dict[str, str] = await self._resolve_security_ids_async(normalized_topics)

        upstream_to_sub: List[str] = []
        subscribed: List[str] = []

        with self._lock:
            if client_id not in self._clients:
                return []

            client_subs = self._client_topics.setdefault(client_id, set())
            client_sec_map = self._client_topic_sec_ids.setdefault(client_id, {})

            for topic in normalized_topics:
                sec_id = resolved_sec_ids.get(topic, "")
                if self._is_angel_mode() and not sec_id:
                    continue
                client_subs.add(topic)
                if topic not in self._topic_subscribers:
                    self._topic_subscribers[topic] = set()
                self._topic_subscribers[topic].add(client_id)
                subscribed.append(topic)

                if sec_id and sec_id not in ("*", "GLOBAL", "MARKET", "SYSTEM"):
                    client_sec_map[topic] = sec_id

                    if sec_id not in self._topic_subscribers:
                        self._topic_subscribers[sec_id] = set()
                    self._topic_subscribers[sec_id].add(client_id)

                    if sec_id not in self._upstream_subscribers:
                        self._upstream_subscribers[sec_id] = set()
                    if client_id not in self._upstream_subscribers[sec_id]:
                        self._upstream_subscribers[sec_id].add(client_id)
                        current_refs = len(self._upstream_subscribers[sec_id])
                        self._upstream_ref_counts[sec_id] = current_refs
                        if current_refs == 1:
                            upstream_to_sub.append(sec_id)

        if upstream_to_sub:
            if self._is_angel_mode():
                await self._call_angel_upstream_subscribe(upstream_to_sub)
                self._ensure_angel_upstream_connected()
            else:
                nse_upstream_to_sub = [
                    sid for sid in upstream_to_sub
                    if not self._is_bse_identifier(sid)
                ]
                bse_upstream_to_sub = [
                    sid for sid in upstream_to_sub
                    if self._is_bse_identifier(sid)
                ]

                if nse_upstream_to_sub:
                    self._call_upstream_subscribe(nse_upstream_to_sub)
                    self._ensure_upstream_connected()

                if bse_upstream_to_sub:
                    self._call_dhan_upstream_subscribe(bse_upstream_to_sub)
                    self._ensure_dhan_upstream_connected()

        return subscribed

    def _remove_client_topics_locked(
        self,
        client_id: str,
        topics: List[str],
        resolved_sec_ids: Dict[str, str],
    ) -> Tuple[List[str], List[str]]:
        """
        Atomically removes owned topics for client_id under self._lock.
        Maintains invariant: _upstream_ref_counts[sec_id] == len(_upstream_subscribers[sec_id]).
        Must be called while holding self._lock.
        """
        unsubscribed: List[str] = []
        upstream_to_unsub: List[str] = []

        client_subs = self._client_topics.get(client_id)
        if not client_subs:
            return unsubscribed, upstream_to_unsub

        client_sec_map = self._client_topic_sec_ids.setdefault(client_id, {})
        seen_in_call: Set[str] = set()

        for raw_topic in topics:
            topic = str(raw_topic or "").strip().upper()
            if not topic or topic in seen_in_call:
                continue
            seen_in_call.add(topic)

            # Enforce ownership: a client cannot unsubscribe or decrement topics it does not hold
            if topic not in client_subs:
                continue

            client_subs.discard(topic)
            unsubscribed.append(topic)

            sec_id = client_sec_map.pop(topic, None)
            if sec_id is None:
                sec_id = resolved_sec_ids.get(topic, "")

            if sec_id and sec_id not in ("*", "GLOBAL", "MARKET", "SYSTEM"):
                still_held_by_client = any(
                    rem_sec_id == sec_id
                    for rem_sec_id in client_sec_map.values()
                )
                if topic != sec_id or not still_held_by_client:
                    if topic in self._topic_subscribers:
                        self._topic_subscribers[topic].discard(client_id)
                        if not self._topic_subscribers[topic]:
                            self._topic_subscribers.pop(topic, None)

                if not still_held_by_client:
                    if sec_id in self._topic_subscribers:
                        self._topic_subscribers[sec_id].discard(client_id)
                        if not self._topic_subscribers[sec_id]:
                            self._topic_subscribers.pop(sec_id, None)

                    upstream_clients = self._upstream_subscribers.get(sec_id)
                    if upstream_clients is not None and client_id in upstream_clients:
                        upstream_clients.discard(client_id)
                        new_refs = len(upstream_clients)
                        if new_refs == 0:
                            self._upstream_subscribers.pop(sec_id, None)
                            self._upstream_ref_counts.pop(sec_id, None)
                            upstream_to_unsub.append(sec_id)
                        else:
                            self._upstream_ref_counts[sec_id] = new_refs
            else:
                if topic in self._topic_subscribers:
                    self._topic_subscribers[topic].discard(client_id)
                    if not self._topic_subscribers[topic]:
                        self._topic_subscribers.pop(topic, None)

        return unsubscribed, upstream_to_unsub

    async def unsubscribe_topics(self, client_id: str, topics: List[str], check_client: bool = True) -> List[str]:
        """
        Unsubscribes a client from owned topics using canonical resolution.
        Releases upstream subscriptions ONLY when active distinct client count transitions from 1 to 0.
        """
        normalized_topics: List[str] = []
        seen_in_call: Set[str] = set()
        for raw_topic in topics:
            topic = str(raw_topic or "").strip().upper()
            if not topic or topic in seen_in_call:
                continue
            seen_in_call.add(topic)
            normalized_topics.append(topic)

        if not normalized_topics:
            return []

        needs_resolution: List[str] = []
        upstream_to_unsub: List[str] = []
        unsubscribed: List[str] = []

        with self._lock:
            if check_client and client_id not in self._clients:
                return []
            client_subs = self._client_topics.get(client_id, set())
            client_sec_map = self._client_topic_sec_ids.get(client_id, {})
            owned = [t for t in normalized_topics if t in client_subs]
            if not owned:
                return []
            needs_resolution = [
                t for t in owned
                if t not in client_sec_map and t not in ("*", "GLOBAL", "MARKET", "SYSTEM")
            ]
            if not needs_resolution:
                unsubscribed, upstream_to_unsub = self._remove_client_topics_locked(
                    client_id,
                    owned,
                    resolved_sec_ids={},
                )

        if needs_resolution:
            resolved_map = await self._resolve_security_ids_async(needs_resolution)
            with self._lock:
                if check_client and client_id not in self._clients:
                    return []
                unsubscribed, upstream_to_unsub = self._remove_client_topics_locked(
                    client_id,
                    normalized_topics,
                    resolved_sec_ids=resolved_map,
                )

        if upstream_to_unsub:
            if self._is_angel_mode():
                await self._call_angel_upstream_unsubscribe(upstream_to_unsub)
            else:
                self._call_upstream_unsubscribe(upstream_to_unsub)

        return unsubscribed

    # ── Security ID Resolution & Upstream Delegation ─────────────────────────

    @staticmethod
    def _is_bse_identifier(identifier: str) -> bool:
        """
        Determines whether a topic or security ID represents an exchange-qualified BSE instrument.
        """
        if not identifier:
            return False
        clean = str(identifier).strip().upper()
        return clean.startswith("BSE:") or clean.endswith(".BO")

    @staticmethod
    def _normalize_clean_symbol(symbol: str) -> str:
        clean = str(symbol or "").strip().upper()
        if not clean:
            return ""
        if clean.startswith("TICKER:"):
            clean = clean[7:].strip()
        if clean.endswith(".NS"):
            clean = clean[:-3].strip()
        return clean

    def _resolve_bse_security_id_sync(self, symbol: str) -> Optional[str]:
        """
        Resolves a BSE symbol or identifier to its Dhan BSE security ID.
        Uses DhanProvider's dedicated BSE metadata mappings.
        """
        if not symbol:
            return None
        clean = str(symbol).strip().upper()
        if not clean:
            return None

        lookup_sym = clean
        if lookup_sym.startswith("BSE:"):
            lookup_sym = lookup_sym[4:].strip()

        try:
            from market.dhan_provider import DhanProvider
            if not DhanProvider._bse_symbol_to_security_id and not DhanProvider._bse_security_id_to_metadata:
                provider = DhanProvider("internal", "internal")
                provider._load_instruments()
            else:
                provider = DhanProvider("internal", "internal")
            sec_id = provider.get_bse_security_id(lookup_sym)
            return str(sec_id).strip() if sec_id else None
        except Exception as e:
            logger.debug(f"MarketBroadcaster: BSE resolution error for '{clean}': {e}")
            return None

    async def _resolve_security_ids_async(self, topics: List[str]) -> Dict[str, str]:
        """
        Resolves canonical security IDs without blocking the asyncio event loop.
        Fast-paths numeric IDs, control topics, canonical BSE IDs, and cached mappings under self._lock,
        and offloads cold symbol lookups via asyncio.to_thread() with no locks held.
        """
        resolved: Dict[str, str] = {}
        misses: Dict[str, List[str]] = {}

        with self._lock:
            cache_snapshot = dict(self._symbol_to_sec_id)

        for topic in topics:
            clean = self._normalize_clean_symbol(topic)
            if not clean:
                resolved[topic] = ""
            elif clean.isdigit() or clean in ("*", "GLOBAL", "MARKET", "SYSTEM"):
                resolved[topic] = clean
            elif clean.startswith("BSE:") and clean[4:].isdigit():
                resolved[topic] = clean
            elif clean in cache_snapshot:
                resolved[topic] = cache_snapshot[clean]
            else:
                misses.setdefault(clean, []).append(topic)

        if misses:
            miss_results = await asyncio.to_thread(
                self._resolve_clean_symbols_batch,
                list(misses.keys()),
            )
            for clean, orig_topics in misses.items():
                sec_id = miss_results.get(clean, clean)
                for orig in orig_topics:
                    resolved[orig] = sec_id

        return resolved

    def _resolve_clean_symbols_batch(self, clean_symbols: List[str]) -> Dict[str, str]:
        results: Dict[str, str] = {}
        for clean in clean_symbols:
            results[clean] = self._resolve_security_id(clean)
        return results

    def _resolve_security_id(self, symbol: str) -> str:
        clean = self._normalize_clean_symbol(symbol)
        if not clean:
            return ""
        if self._is_angel_mode():
            return self._resolve_angel_security_id(clean)
        if clean.isdigit() or clean in ("*", "GLOBAL", "MARKET", "SYSTEM"):
            return clean
        if clean.startswith("BSE:") and clean[4:].isdigit():
            return clean

        with self._lock:
            cached = self._symbol_to_sec_id.get(clean)
        if cached:
            return cached

        with self._instrument_lookup_lock:
            with self._lock:
                cached = self._symbol_to_sec_id.get(clean)
            if cached:
                return cached

            # Route BSE instrument queries through dedicated Dhan BSE metadata
            if clean.endswith(".BO") or clean.startswith("BSE:"):
                bse_id = self._resolve_bse_security_id_sync(clean)
                if bse_id:
                    canonical_bse = f"BSE:{bse_id}"
                    with self._lock:
                        self._symbol_to_sec_id[clean] = canonical_bse
                        if canonical_bse not in self._sec_id_to_symbols:
                            self._sec_id_to_symbols[canonical_bse] = set()
                        self._sec_id_to_symbols[canonical_bse].add(clean)
                    return canonical_bse
                # Safe failure: never fall back to NSE for .BO or BSE: queries
                return clean

            # Otherwise resolve through PaytmMoneyProvider (NSE)
            try:
                from market.paytm_provider import PaytmMoneyProvider
                provider = PaytmMoneyProvider()
                resolved = provider._get_security_id(clean)
                if resolved:
                    res_str = str(resolved).strip()
                    if res_str:
                        with self._lock:
                            self._symbol_to_sec_id[clean] = res_str
                            if res_str not in self._sec_id_to_symbols:
                                self._sec_id_to_symbols[res_str] = set()
                            self._sec_id_to_symbols[res_str].add(clean)
                        return res_str
            except Exception as e:
                logger.debug(f"MarketBroadcaster: symbol resolution error for '{clean}': {e}")

        return clean

    def _call_upstream_subscribe(self, sec_ids: List[str]) -> None:
        # Route NSE instruments to PaytmLiveBroadcast
        nse_sec_ids = [sid for sid in sec_ids if not self._is_bse_identifier(sid)]
        bse_sec_ids = [sid for sid in sec_ids if self._is_bse_identifier(sid)]

        if nse_sec_ids:
            try:
                from market.paytm_websocket import PaytmLiveBroadcast
                pb = PaytmLiveBroadcast.get_instance()
                pb.subscribe(nse_sec_ids)
                logger.info(f"MarketBroadcaster: Subscribed upstream for {nse_sec_ids}")
            except Exception as e:
                logger.warning(f"MarketBroadcaster: Upstream subscribe failed for {nse_sec_ids}: {e}")

        if bse_sec_ids:
            self._call_dhan_upstream_subscribe(bse_sec_ids)

    def _call_upstream_unsubscribe(self, sec_ids: List[str]) -> None:
        # Route NSE instruments to PaytmLiveBroadcast
        nse_sec_ids = [sid for sid in sec_ids if not self._is_bse_identifier(sid)]
        bse_sec_ids = [sid for sid in sec_ids if self._is_bse_identifier(sid)]

        if nse_sec_ids:
            try:
                from market.paytm_websocket import PaytmLiveBroadcast
                pb = PaytmLiveBroadcast.get_instance()
                pb.unsubscribe(nse_sec_ids)
                logger.info(f"MarketBroadcaster: Unsubscribed upstream from {nse_sec_ids}")
            except Exception as e:
                logger.warning(f"MarketBroadcaster: Upstream unsubscribe failed for {nse_sec_ids}: {e}")

        if bse_sec_ids:
            self._call_dhan_upstream_unsubscribe(bse_sec_ids)

    def _call_dhan_upstream_subscribe(self, sec_ids: List[str]) -> None:
        bse_sec_ids = [sid for sid in sec_ids if self._is_bse_identifier(sid)]
        if not bse_sec_ids:
            return
        self._register_dhan_callback_if_needed()
        try:
            from market.dhan_websocket import DhanLiveBroadcast
            db = DhanLiveBroadcast.get_instance()
            db.subscribe(bse_sec_ids)
            logger.info(f"MarketBroadcaster: Subscribed Dhan upstream for {bse_sec_ids}")
        except Exception as e:
            logger.warning(f"MarketBroadcaster: Dhan upstream subscribe failed for {bse_sec_ids}: {e}")

    def _call_dhan_upstream_unsubscribe(self, sec_ids: List[str]) -> None:
        bse_sec_ids = [sid for sid in sec_ids if self._is_bse_identifier(sid)]
        if not bse_sec_ids:
            return
        try:
            from market.dhan_websocket import DhanLiveBroadcast
            db = DhanLiveBroadcast.get_instance()
            db.unsubscribe(bse_sec_ids)
            logger.info(f"MarketBroadcaster: Unsubscribed Dhan upstream from {bse_sec_ids}")
        except Exception as e:
            logger.warning(f"MarketBroadcaster: Dhan upstream unsubscribe failed for {bse_sec_ids}: {e}")

    def _register_dhan_callback_if_needed(self) -> None:
        with self._lock:
            if self._is_dhan_callback_registered:
                return
            self._is_dhan_callback_registered = True
        try:
            from market.dhan_websocket import DhanLiveBroadcast
            db = DhanLiveBroadcast.get_instance()
            db.add_callback(self.on_broker_tick)
            logger.info("MarketBroadcaster registered callback with DhanLiveBroadcast.")
        except Exception as e:
            with self._lock:
                self._is_dhan_callback_registered = False
            logger.warning(f"Could not register callback with DhanLiveBroadcast: {e}")

    # ── Alert Event Publishing ───────────────────────────────────────────────

    WS_ALLOWED_ALERT_EVENTS = frozenset({"trade_alert", "scanner_signal", "risk_alert"})

    def _build_alert_payload(
        self,
        event: Optional[Dict[str, Any]] = None,
        *,
        event_type: Optional[str] = None,
        symbol: Optional[str] = None,
        signal: Optional[str] = None,
        price: Optional[float] = None,
        confidence: Optional[float] = None,
        risk_reward: Optional[float] = None,
        timestamp: Optional[str] = None,
        freshness: Optional[str] = None,
        **extra: Any,
    ) -> Optional[Dict[str, Any]]:
        """
        Validates and normalizes an alert event dictionary for WebSocket fanout
        compatible with TelegramService.WS_ALLOWED_EVENTS and format_ws_alert().
        Returns None if invalid or not JSON-serializable.
        """
        if event is not None and not isinstance(event, dict):
            logger.warning("MarketBroadcaster.publish_alert_event: ignoring non-dict event payload")
            return None

        payload: Dict[str, Any] = dict(event) if event is not None else {}
        if extra:
            payload.update(extra)

        optional_overrides = {
            "event_type": event_type,
            "symbol": symbol,
            "signal": signal,
            "price": price,
            "confidence": confidence,
            "risk_reward": risk_reward,
            "timestamp": timestamp,
            "freshness": freshness,
        }
        for key, value in optional_overrides.items():
            if value is not None:
                payload[key] = value

        raw_type = payload.get("event_type")
        if not isinstance(raw_type, str) or raw_type.strip() not in self.WS_ALLOWED_ALERT_EVENTS:
            logger.warning(f"MarketBroadcaster.publish_alert_event: unsupported event_type={raw_type!r}")
            return None
        payload["event_type"] = raw_type.strip()

        raw_symbol = payload.get("symbol")
        if not isinstance(raw_symbol, str) or not raw_symbol.strip():
            logger.warning("MarketBroadcaster.publish_alert_event: missing or empty symbol")
            return None
        payload["symbol"] = raw_symbol.strip()

        raw_ts = payload.get("timestamp")
        if raw_ts is None or (isinstance(raw_ts, str) and not raw_ts.strip()):
            payload["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()

        try:
            json.dumps(payload, allow_nan=False)
        except (TypeError, ValueError) as e:
            logger.warning(f"MarketBroadcaster.publish_alert_event: non-JSON-serializable payload: {e}")
            return None

        return payload

    def _dispatch_alert_on_loop(self, payload: Dict[str, Any]) -> int:
        """
        Runs on the owning asyncio event loop.
        Fans out a validated alert event dict to all connected client queues.
        """
        with self._lock:
            if not self._clients:
                return 0
            clients_snapshot = list(self._clients.items())

        dispatched = 0
        for cid, q in clients_snapshot:
            self._push_to_client_queue(cid, q, payload)
            dispatched += 1
        return dispatched

    def publish_alert_event(
        self,
        event: Optional[Dict[str, Any]] = None,
        *,
        event_type: Optional[str] = None,
        symbol: Optional[str] = None,
        signal: Optional[str] = None,
        price: Optional[float] = None,
        confidence: Optional[float] = None,
        risk_reward: Optional[float] = None,
        timestamp: Optional[str] = None,
        freshness: Optional[str] = None,
        **extra: Any,
    ) -> int:
        """
        Thread-safe and event-loop-safe alert event publisher for WebSocket clients.
        Validates the event against WS_ALLOWED_ALERT_EVENTS and JSON-serializability,
        then enqueues it for every connected client without blocking callers.
        Returns the number of targeted client queues (0 on validation failure or no clients).
        """
        payload = self._build_alert_payload(
            event,
            event_type=event_type,
            symbol=symbol,
            signal=signal,
            price=price,
            confidence=confidence,
            risk_reward=risk_reward,
            timestamp=timestamp,
            freshness=freshness,
            **extra,
        )
        if payload is None:
            return 0

        loop = self._loop
        if loop is None or loop.is_closed():
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None

        if loop is None or loop.is_closed():
            return 0

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is loop:
            return self._dispatch_alert_on_loop(payload)

        with self._lock:
            client_count = len(self._clients)
        if client_count == 0:
            return 0

        try:
            loop.call_soon_threadsafe(self._dispatch_alert_on_loop, payload)
            return client_count
        except RuntimeError:
            return 0

    # ── Status & Telemetry ───────────────────────────────────────────────────

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "active_clients": len(self._clients),
                "subscribed_topics": list(self._topic_subscribers.keys()),
                "upstream_instruments": list(self._upstream_ref_counts.keys()),
                "ingress_queue_size": self._ingress_queue.qsize() if self._ingress_queue else 0,
                "ingress_dropped": self._ingress_dropped_count,
                "client_dropped": self._client_dropped_count,
                "ticks_dispatched": self._ticks_dispatched,
                "callback_registered": self._is_callback_registered,
                "dhan_callback_registered": self._is_dhan_callback_registered,
            }

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def active_client_count(self) -> int:
        with self._lock:
            return len(self._clients)


class MarketStreamManager:
    """Enterprise real-time market data WebSocket stream manager."""
    
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(MarketStreamManager, cls).__new__(cls)
                cls._instance._init()
            return cls._instance

    def _init(self):
        self.is_connected = False
        self.active_broker_name = "paytm"
        self.subscribed_symbols: Set[str] = set()
        self.start_time = time.time()
        self.last_heartbeat = time.time()
        self.reconnect_count = 0
        self.listeners: List[Callable[[Dict], None]] = []

    def connect(self, broker_name: str = "paytm") -> bool:
        self.active_broker_name = broker_name
        self.is_connected = True
        self.last_heartbeat = time.time()
        logger.info(f"MarketStreamManager connected under broker: {broker_name}")
        return True

    def disconnect(self):
        self.is_connected = False
        logger.info("MarketStreamManager disconnected.")

    def subscribe(self, symbols: List[str]):
        for sym in symbols:
            self.subscribed_symbols.add(sym)
        logger.info(f"Subscribed {len(symbols)} symbols to stream.")

    def unsubscribe(self, symbols: List[str]):
        for sym in symbols:
            self.subscribed_symbols.discard(sym)
        logger.info(f"Unsubscribed {len(symbols)} symbols from stream.")

    def register_listener(self, callback: Callable[[Dict], None]):
        if callback not in self.listeners:
            self.listeners.append(callback)

    def dispatch_tick(self, tick_data: Dict):
        self.last_heartbeat = time.time()
        for cb in self.listeners:
            try:
                cb(tick_data)
            except Exception as e:
                logger.error(f"Error in tick listener callback: {e}")
        # Also bridge into broadcaster if active
        broadcaster = MarketBroadcaster.get_instance()
        if broadcaster.is_running:
            broadcaster.on_broker_tick(tick_data)

    def get_status(self) -> Dict:
        uptime = round(time.time() - self.start_time, 2)
        latency = 12.5 if self.is_connected else 0.0
        broadcaster = MarketBroadcaster.get_instance()
        return {
            "status": "ok",
            "connected": self.is_connected,
            "broker": self.active_broker_name,
            "subscribedSymbols": list(self.subscribed_symbols),
            "subscribedCount": len(self.subscribed_symbols),
            "uptime": uptime,
            "lastHeartbeat": round(self.last_heartbeat, 2),
            "latency": latency,
            "reconnectCount": self.reconnect_count,
            "broadcasterRunning": broadcaster.is_running,
            "activeClients": broadcaster.active_client_count
        }

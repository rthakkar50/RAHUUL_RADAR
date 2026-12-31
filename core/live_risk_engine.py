"""
RAHUUL RADAR — Sprint M6: Paytm Live Trading Risk Engine
=========================================================
Production-grade risk management that validates every live order BEFORE execution.
No scanner modifications. No AI engine modifications. No Order Engine logic changes.
"""

import os
import re
import json
import logging
import sqlite3
import uuid
import math
import threading
import warnings
from datetime import datetime, date, timezone
from zoneinfo import ZoneInfo
from typing import Dict, List, Optional, Tuple, Any, Union
from enum import Enum
from decimal import Decimal
from dataclasses import dataclass, field, asdict
from contextlib import contextmanager


logger = logging.getLogger("RiskEngine")
IST_TZ = ZoneInfo("Asia/Kolkata")


def _current_ist_date_str(now_dt: Optional[datetime] = None) -> str:
    """Returns the active YYYY-MM-DD calendar date in Asia/Kolkata."""
    if now_dt is None:
        return datetime.now(IST_TZ).date().isoformat()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    return now_dt.astimezone(IST_TZ).date().isoformat()


def _publish_risk_alert(
    signal: str,
    event_id: str,
    *,
    symbol: str = "PORTFOLIO",
    timestamp: Optional[str] = None,
    engine: str = "LiveRiskEngine",
) -> int:
    """
    Non-blocking, fail-safe WebSocket risk_alert publisher via MarketBroadcaster.
    Must only be called AFTER risk state updates/persistence and OUTSIDE risk locks.
    Never raises or alters risk decisions.
    """
    if not signal or not event_id:
        return 0
    try:
        from market.stream_manager import MarketBroadcaster
        broadcaster = MarketBroadcaster.get_instance()
        ts = timestamp or datetime.now(IST_TZ).isoformat()
        return broadcaster.publish_alert_event(
            event_type="risk_alert",
            symbol=symbol,
            signal=signal,
            timestamp=ts,
            event_id=event_id,
            engine=engine,
        )
    except Exception as pub_err:
        logger.warning(f"Risk alert WebSocket publish failed ({signal}): {type(pub_err).__name__}")
        return 0


# ─────────────────────────────────────────────────────────────────────────────
# Enums & Result Types
# ─────────────────────────────────────────────────────────────────────────────

class DuplicateOrderLockError(Exception):
    """Raised when an order deduplication lock cannot be acquired because the key is already pending."""
    pass


class DuplicatePendingOrderError(DuplicateOrderLockError):
    """Raised when an order intent cannot be reserved due to an existing active pending order or confirmed position."""
    pass


class InsufficientPositionError(Exception):
    """Raised when a SELL order intent exceeds available confirmed position quantity."""
    pass


# ─────────────────────────────────────────────────────────────────────────────
# Durable Pending Order Lifecycle Constants
# ─────────────────────────────────────────────────────────────────────────────

ACTIVE_PENDING_STATES = frozenset({
    "PREPARED",
    "SUBMITTING",
    "SUBMITTED",
    "OPEN",
    "TRIGGER_PENDING",
    "PARTIALLY_FILLED",
    "CANCEL_PENDING",
    "UNKNOWN",
})

TERMINAL_PENDING_STATES = frozenset({
    "COMPLETE",
    "FILLED",
    "CANCELLED",
    "REJECTED",
    "EXPIRED",
})


class OrderDispatchBlockedError(Exception):
    """Raised when live order dispatch to the broker is blocked by the dispatch gate or active Kill Switch."""
    pass


@dataclass
class ActiveOrderLock:
    """Represents an active in-flight order execution lock with ownership validation."""
    key: str
    owner_token: str
    thread: Optional[threading.Thread] = None
    thread_id: int = 0
    created_at: float = field(default_factory=lambda: datetime.now().timestamp())
    is_executing: bool = True
    explicit_protect: bool = False


@dataclass
class FillRecordResult:
    """Represents the outcome of an execution fill recording attempt."""
    success: bool
    status: str              # "RECORDED", "DUPLICATE", "DISCREPANCY", "REJECTED", "NOT_FOUND"
    fill_id: Optional[str] = None
    delta_qty: int = 0
    effective_fill_price: float = 0.0
    cumulative_filled_qty: int = 0
    cumulative_avg_price: float = 0.0
    discrepancy_reason: Optional[str] = None
    order_intent_id: Optional[str] = None
    order_no: Optional[str] = None

    def __bool__(self) -> bool:
        return self.success

    def __getitem__(self, item: str) -> Any:
        return getattr(self, item)

    def get(self, item: str, default: Any = None) -> Any:
        return getattr(self, item, default)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PositionApplicationResult:
    """Represents the outcome of applying an immutable fill to open positions."""
    success: bool
    status: str              # "APPLIED", "ALREADY_APPLIED", "DISCREPANCY", "NOT_FOUND", "REJECTED"
    fill_id: Optional[str] = None
    order_intent_id: Optional[str] = None
    order_no: Optional[str] = None
    account_id: str = "PRIMARY"
    symbol: Optional[str] = None
    action: Optional[str] = None
    applied_qty: int = 0
    effective_fill_price: float = 0.0
    realized_pnl: float = 0.0
    post_qty: int = 0
    post_entry_price: float = 0.0
    position_closed: bool = False
    metadata_status: str = "SYNCHRONIZED"   # "INHERITED", "METADATA_UNAVAILABLE", "SYNCHRONIZED"
    pnl_attribution_status: str = "EXECUTION_DATE_UNVERIFIED"
    discrepancy_reason: Optional[str] = None

    def __bool__(self) -> bool:
        return self.success

    def __getitem__(self, item: str) -> Any:
        return getattr(self, item)

    def get(self, item: str, default: Any = None) -> Any:
        return getattr(self, item, default)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class RiskDecision(str, Enum):
    APPROVED  = "APPROVED"
    REJECTED  = "REJECTED"
    REDUCED   = "REDUCED"   # Approved but at a lower quantity


class SizingMethod(str, Enum):
    FIXED_QUANTITY = "FIXED_QUANTITY"
    FIXED_CAPITAL  = "FIXED_CAPITAL"
    RISK_PCT       = "RISK_PCT"
    ATR_BASED      = "ATR_BASED"
    MAX_EXPOSURE   = "MAX_EXPOSURE"


@dataclass
class OrderRiskRequest:
    symbol: str
    action: str                   # BUY | SELL
    quantity: int
    price: float
    stop_loss: float = 0.0
    atr: float = 0.0
    sector: str = "GENERAL"
    product: str = "I"            # I=Intraday, C=Delivery
    order_type: str = "MARKET"
    sizing_method: str = SizingMethod.FIXED_QUANTITY
    account_id: Optional[str] = None


CERTIFIED_EQUITY_SOURCES = frozenset({"CERTIFIED_BROKER_EQUITY", "SYNTHETIC_TEST_EQUITY"})


@dataclass(frozen=True)
class VerifiedEquitySnapshot:
    """Strict internal contract for verified account equity snapshots."""
    account_id: str
    equity_value: float
    source: str
    retrieved_at: str
    broker_timestamp: Optional[str]
    provenance: Dict[str, Any]
    data_availability: str
    validation_status: str = "VERIFIED"
    max_staleness_seconds: float = 60.0


def _parse_iso_dt(ts_str: Any) -> Optional[datetime]:
    if not isinstance(ts_str, str) or not ts_str.strip():
        return None
    try:
        dt = datetime.fromisoformat(ts_str.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def validate_verified_equity_snapshot(
    snapshot: Any,
    expected_account_id: str,
    *,
    now_dt: Optional[datetime] = None,
) -> Tuple[bool, str]:
    """Validates a VerifiedEquitySnapshot fail-closed; rejects stale, non-finite, unverified, or mismatched data."""
    if not isinstance(snapshot, VerifiedEquitySnapshot):
        return False, "Invalid equity snapshot type."
    try:
        snap_acc = DailyRiskTracker.validate_canonical_account_id(snapshot.account_id)
        exp_acc = DailyRiskTracker.validate_canonical_account_id(expected_account_id)
    except ValueError as e:
        return False, f"Invalid equity snapshot account identity: {e}"
    if snap_acc != exp_acc:
        return False, f"Equity snapshot account mismatch: {snap_acc} != {exp_acc}."

    ev = snapshot.equity_value
    if ev is None or isinstance(ev, bool) or not isinstance(ev, (int, float)) or not math.isfinite(float(ev)) or float(ev) <= 0.0:
        return False, f"Invalid equity_value ({ev!r}): must be finite and greater than zero."

    src = str(snapshot.source or "").strip()
    if src not in CERTIFIED_EQUITY_SOURCES:
        return False, f"Unsupported or uncertified equity source ({snapshot.source!r})."

    if not isinstance(snapshot.provenance, dict) or not snapshot.provenance:
        return False, "Missing equity snapshot provenance."

    if str(snapshot.data_availability or "").strip().upper() != "AVAILABLE":
        return False, f"Equity snapshot unavailable (data_availability={snapshot.data_availability!r})."

    if str(snapshot.validation_status or "").strip().upper() != "VERIFIED":
        return False, f"Equity snapshot not verified (validation_status={snapshot.validation_status!r})."

    max_stale = snapshot.max_staleness_seconds
    if isinstance(max_stale, bool) or not isinstance(max_stale, (int, float)) or not math.isfinite(float(max_stale)) or float(max_stale) <= 0.0:
        return False, "Invalid max_staleness_seconds."

    ret_dt = _parse_iso_dt(snapshot.retrieved_at)
    if ret_dt is None:
        return False, "Missing or invalid retrieved_at timestamp."

    ref_now = now_dt or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    age_sec = (ref_now - ret_dt).total_seconds()
    if age_sec > float(max_stale) or age_sec < -5.0:
        return False, f"Stale or future-skewed equity snapshot (age={age_sec:.1f}s > {max_stale}s)."

    if snapshot.broker_timestamp is not None:
        brk_dt = _parse_iso_dt(snapshot.broker_timestamp)
        if brk_dt is None:
            return False, "Invalid broker_timestamp format."
        brk_age = (ref_now - brk_dt).total_seconds()
        if brk_age > float(max_stale) or brk_age < -5.0:
            return False, f"Stale broker_timestamp on equity snapshot (age={brk_age:.1f}s > {max_stale}s)."

    return True, ""


@dataclass
class RiskCheckResult:
    decision: str                 # RiskDecision value
    approved_quantity: int
    reasons: List[str]            = field(default_factory=list)
    warnings: List[str]           = field(default_factory=list)
    position_size_data: Dict      = field(default_factory=dict)
    risk_report: Dict             = field(default_factory=dict)

    @property
    def is_approved(self) -> bool:
        return self.decision in (RiskDecision.APPROVED, RiskDecision.REDUCED)


# ─────────────────────────────────────────────────────────────────────────────
# Risk Configuration (loaded from config.json)
# ─────────────────────────────────────────────────────────────────────────────

class RiskConfig:
    """Loads and validates risk configuration from config.json."""

    DEFAULTS = {
        # Daily protection
        "daily_loss_limit":          5000.0,   # ₹ absolute
        "daily_profit_target":       15000.0,
        "max_consecutive_losses":    3,
        "max_open_trades":           5,
        "max_orders_per_day":        20,

        # Exposure
        "total_exposure_limit_pct":  80.0,     # % of capital
        "sector_exposure_limit_pct": 30.0,     # % of capital per sector
        "intraday_margin_pct":       20.0,     # 5x leverage
        "delivery_margin_pct":       100.0,    # 1x, full cash

        # Position sizing
        "capital":                   1000000.0,
        "risk_pct":                  1.0,       # % of capital per trade
        "max_position_size_pct":     10.0,      # cap per single trade

        # Kill switch
        "kill_switch_active":        False,
        "auto_trading_enabled":      True,
    }

    def __init__(self, config_path: str = "config.json"):
        self._data: Dict = {}
        try:
            if os.path.exists(config_path):
                with open(config_path, "r") as f:
                    raw = json.load(f)
                    self._data = raw.get("risk_engine", raw)  # support nested "risk_engine" block
        except Exception as e:
            logger.warning(f"RiskConfig could not read {config_path}: {e}")

    def get(self, key: str, default=None):
        val = self._data.get(key, self.DEFAULTS.get(key, default))
        try:
            return type(self.DEFAULTS[key])(val) if key in self.DEFAULTS else val
        except Exception:
            return self.DEFAULTS.get(key, default)

    @property
    def capital(self) -> float:        return self.get("capital")
    @property
    def risk_pct(self) -> float:       return self.get("risk_pct")
    @property
    def daily_loss_limit(self) -> float:    return self.get("daily_loss_limit")
    @property
    def daily_profit_target(self) -> float: return self.get("daily_profit_target")
    @property
    def max_consecutive_losses(self) -> int:return self.get("max_consecutive_losses")
    @property
    def max_open_trades(self) -> int:       return self.get("max_open_trades")
    @property
    def max_orders_per_day(self) -> int:    return self.get("max_orders_per_day")
    @property
    def total_exposure_limit_pct(self) -> float: return self.get("total_exposure_limit_pct")
    @property
    def sector_exposure_limit_pct(self) -> float:return self.get("sector_exposure_limit_pct")
    @property
    def kill_switch_active(self) -> bool:   return bool(self.get("kill_switch_active"))
    @property
    def auto_trading_enabled(self) -> bool: return bool(self.get("auto_trading_enabled"))


# ─────────────────────────────────────────────────────────────────────────────
# Daily State Tracker (in-memory + SQLite persistence)
# ─────────────────────────────────────────────────────────────────────────────

class DailyRiskTracker:
    """
    Thread-safe daily state for P&L, order counts, consecutive losses,
    open positions, and sector exposure tracking.
    """
    _instance = None
    _lock = threading.Lock()

    @staticmethod
    def _normalize_db_path(db_path: str) -> str:
        if db_path is None or not isinstance(db_path, (str, os.PathLike)):
            raise ValueError("db_path must be a non-empty path string.")
        raw = str(db_path).strip()
        if not raw:
            raise ValueError("db_path must be a non-empty path string.")
        if raw == ":memory:" or raw.startswith("file:"):
            return raw
        return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))

    @classmethod
    def get_instance(cls, db_path: str = "data/risk_state.db") -> "DailyRiskTracker":
        requested_path = cls._normalize_db_path(db_path)
        with cls._lock:
            if cls._instance is None:
                cls._instance = DailyRiskTracker(db_path)
                return cls._instance
            existing_path = cls._normalize_db_path(cls._instance.db_path)
            if existing_path != requested_path:
                raise ValueError(
                    f"DailyRiskTracker singleton already initialized for db_path "
                    f"'{cls._instance.db_path}' (resolved '{existing_path}'), "
                    f"cannot reuse for different db_path '{db_path}' (resolved '{requested_path}'). "
                    f"Construct an explicit DailyRiskTracker(db_path=...) instance instead."
                )
        return cls._instance

    def __init__(self, db_path: str = "data/risk_state.db"):
        self._lock = threading.Lock()
        self._dispatch_gate = threading.Lock()
        self.db_path = db_path
        self._today = self._get_current_ist_date()

        # In-memory state for the current session
        self.daily_realized_pnl: float = 0.0
        self.orders_today: int = 0
        self.consecutive_losses: int = 0
        self.open_positions: Dict[str, Dict] = {}      # legacy unassigned symbol -> {qty, entry, sl, sector}
        self._account_daily_states: Dict[str, Dict[str, Any]] = {}
        self._account_open_positions: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self.pending_order_keys: set = set()           # dedup set: "SYMBOL-ACTION-QTY-PRICE"
        self._active_locks: Dict[str, ActiveOrderLock] = {}  # key -> ActiveOrderLock
        self.executed_order_ids: set = set()
        self.kill_switch: bool = False
        self.auto_trading: bool = True
        self._kill_switch_episode: int = 0
        self._daily_loss_halted: bool = False
        self._daily_loss_episode: int = 0
        self._consec_loss_halted: bool = False
        self._consec_loss_episode: int = 0
        self._persistence_fault_unresolved: bool = False
        self._kill_switch_fault_path: Optional[str] = (
            None if self.db_path == ":memory:" else f"{self.db_path}.kill_switch_fault.json"
        )

        self._init_db()
        self._load_today_from_db()

    def _get_connection(self, timeout: float = 10.0) -> sqlite3.Connection:
        """Helper to create a configured SQLite connection with busy_timeout."""
        conn = sqlite3.connect(self.db_path, timeout=timeout)
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_db(self):
        os.makedirs(os.path.dirname(self.db_path) if os.path.dirname(self.db_path) else ".", exist_ok=True)
        conn = self._get_connection(timeout=10.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            c = conn.cursor()
            c.execute("""
                CREATE TABLE IF NOT EXISTS daily_state (
                    trade_date TEXT PRIMARY KEY,
                    realized_pnl REAL DEFAULT 0.0,
                    orders_count INTEGER DEFAULT 0,
                    consecutive_losses INTEGER DEFAULT 0,
                    kill_switch INTEGER DEFAULT 0,
                    auto_trading INTEGER DEFAULT 1,
                    kill_switch_episode INTEGER DEFAULT 0,
                    daily_loss_halted INTEGER DEFAULT 0,
                    daily_loss_episode INTEGER DEFAULT 0,
                    consec_loss_halted INTEGER DEFAULT 0,
                    consec_loss_episode INTEGER DEFAULT 0
                )
            """)
            c.execute("PRAGMA table_info(daily_state)")
            existing_daily_cols = {row[1] for row in c.fetchall()}
            for col_name in (
                "kill_switch_episode",
                "daily_loss_halted",
                "daily_loss_episode",
                "consec_loss_halted",
                "consec_loss_episode",
            ):
                if col_name not in existing_daily_cols:
                    c.execute(f"ALTER TABLE daily_state ADD COLUMN {col_name} INTEGER DEFAULT 0")
            c.execute("""
                CREATE TABLE IF NOT EXISTS account_daily_state (
                    account_id TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    realized_pnl REAL DEFAULT 0.0,
                    orders_count INTEGER DEFAULT 0,
                    consecutive_losses INTEGER DEFAULT 0,
                    kill_switch INTEGER DEFAULT 0,
                    auto_trading INTEGER DEFAULT 1,
                    kill_switch_episode INTEGER DEFAULT 0,
                    daily_loss_halted INTEGER DEFAULT 0,
                    daily_loss_episode INTEGER DEFAULT 0,
                    consec_loss_halted INTEGER DEFAULT 0,
                    consec_loss_episode INTEGER DEFAULT 0,
                    PRIMARY KEY (account_id, trade_date)
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS account_open_positions (
                    account_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    trade_date TEXT,
                    qty INTEGER,
                    entry_price REAL,
                    stop_loss REAL,
                    sector TEXT DEFAULT 'GENERAL',
                    product TEXT DEFAULT 'I',
                    PRIMARY KEY (account_id, symbol)
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS account_drawdown_config (
                    account_id TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL,
                    max_drawdown_pct REAL DEFAULT NULL,
                    config_status TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    updated_by TEXT NOT NULL,
                    audit_reason TEXT NOT NULL
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS account_drawdown_state (
                    account_id TEXT PRIMARY KEY,
                    high_water_mark REAL DEFAULT NULL,
                    current_equity REAL DEFAULT NULL,
                    current_drawdown_pct REAL DEFAULT NULL,
                    latest_snapshot_timestamp TEXT DEFAULT NULL,
                    equity_source TEXT DEFAULT NULL,
                    provenance TEXT DEFAULT NULL,
                    drawdown_status TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS account_drawdown_audit (
                    audit_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    details_json TEXT,
                    provenance_json TEXT,
                    actor TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            c.execute("""
                CREATE INDEX IF NOT EXISTS idx_drawdown_audit_account
                ON account_drawdown_audit (account_id, created_at);
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS open_positions (
                    symbol TEXT PRIMARY KEY,
                    trade_date TEXT,
                    qty INTEGER,
                    entry_price REAL,
                    stop_loss REAL,
                    sector TEXT DEFAULT 'GENERAL',
                    product TEXT DEFAULT 'I'
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS order_events (
                    event_id TEXT PRIMARY KEY,
                    trade_date TEXT,
                    timestamp TEXT,
                    symbol TEXT,
                    action TEXT,
                    quantity INTEGER,
                    price REAL,
                    result TEXT,
                    pnl REAL DEFAULT 0.0
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS pending_orders (
                    order_intent_id TEXT PRIMARY KEY,
                    order_no TEXT UNIQUE,
                    account_id TEXT NOT NULL DEFAULT 'PRIMARY',
                    symbol TEXT NOT NULL,
                    exchange TEXT NOT NULL DEFAULT 'NSE',
                    product TEXT NOT NULL DEFAULT 'I',
                    action TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    requested_qty INTEGER NOT NULL,
                    filled_qty INTEGER NOT NULL DEFAULT 0,
                    remaining_qty INTEGER NOT NULL,
                    requested_price REAL NOT NULL,
                    avg_fill_price REAL DEFAULT NULL,
                    trigger_price REAL DEFAULT 0.0,
                    status TEXT NOT NULL,
                    reconciliation_state TEXT NOT NULL DEFAULT 'SYNCHRONIZED',
                    error_message TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    stop_loss REAL DEFAULT NULL,
                    sector TEXT DEFAULT NULL
                )
            """)
            c.execute("PRAGMA table_info(pending_orders)")
            po_cols = {row[1] for row in c.fetchall()}
            if "stop_loss" not in po_cols:
                c.execute("ALTER TABLE pending_orders ADD COLUMN stop_loss REAL DEFAULT NULL")
            if "sector" not in po_cols:
                c.execute("ALTER TABLE pending_orders ADD COLUMN sector TEXT DEFAULT NULL")
            c.execute("""
                CREATE INDEX IF NOT EXISTS idx_pending_orders_order_no 
                ON pending_orders (order_no);
            """)
            c.execute("""
                CREATE INDEX IF NOT EXISTS idx_pending_orders_symbol_status 
                ON pending_orders (symbol, status);
            """)
            c.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_active_buy_symbol'")
            idx_row = c.fetchone()
            if idx_row and idx_row[0] and "account_id" not in idx_row[0]:
                c.execute("DROP INDEX IF EXISTS idx_active_buy_symbol")
            c.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_active_buy_symbol 
                ON pending_orders (account_id, symbol) 
                WHERE action = 'BUY' 
                  AND status IN ('PREPARED', 'SUBMITTING', 'SUBMITTED', 'OPEN', 'TRIGGER_PENDING', 'PARTIALLY_FILLED', 'CANCEL_PENDING', 'UNKNOWN');
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS order_fills (
                    fill_id TEXT PRIMARY KEY,
                    order_intent_id TEXT NOT NULL,
                    order_no TEXT NOT NULL,
                    account_id TEXT NOT NULL DEFAULT 'PRIMARY',
                    symbol TEXT NOT NULL,
                    action TEXT NOT NULL,
                    exchange TEXT NOT NULL DEFAULT 'NSE',
                    product TEXT NOT NULL DEFAULT 'I',
                    previous_cumulative_qty INTEGER NOT NULL,
                    cumulative_filled_qty INTEGER NOT NULL,
                    delta_qty INTEGER NOT NULL,
                    previous_cumulative_avg_price REAL NOT NULL,
                    cumulative_avg_price REAL NOT NULL,
                    previous_cumulative_value REAL NOT NULL,
                    cumulative_value REAL NOT NULL,
                    delta_value REAL NOT NULL,
                    effective_fill_price REAL NOT NULL,
                    observed_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    broker_client_id TEXT DEFAULT NULL,
                    identity_verified INTEGER NOT NULL DEFAULT 0,
                    identity_evidence_source TEXT DEFAULT NULL,
                    UNIQUE (order_no, cumulative_filled_qty)
                )
            """)
            # Additive, idempotent migration for databases created before durable
            # broker identity evidence was introduced. Existing rows intentionally
            # remain unverified (NULL / 0 / NULL).
            c.execute("PRAGMA table_info(order_fills)")
            fill_cols = {row[1] for row in c.fetchall()}
            if "broker_client_id" not in fill_cols:
                c.execute("ALTER TABLE order_fills ADD COLUMN broker_client_id TEXT DEFAULT NULL")
            if "identity_verified" not in fill_cols:
                c.execute("ALTER TABLE order_fills ADD COLUMN identity_verified INTEGER NOT NULL DEFAULT 0")
            if "identity_evidence_source" not in fill_cols:
                c.execute("ALTER TABLE order_fills ADD COLUMN identity_evidence_source TEXT DEFAULT NULL")
            c.execute("""
                CREATE INDEX IF NOT EXISTS idx_order_fills_order_no 
                ON order_fills (order_no);
            """)
            c.execute("""
                CREATE INDEX IF NOT EXISTS idx_order_fills_order_intent_id 
                ON order_fills (order_intent_id);
            """)
            c.execute("""
                CREATE INDEX IF NOT EXISTS idx_order_fills_symbol 
                ON order_fills (symbol);
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS position_fill_applications (
                    application_id TEXT PRIMARY KEY,
                    fill_id TEXT NOT NULL UNIQUE,
                    order_intent_id TEXT NOT NULL,
                    order_no TEXT NOT NULL,
                    account_id TEXT NOT NULL DEFAULT 'PRIMARY',
                    symbol TEXT NOT NULL,
                    action TEXT NOT NULL,
                    applied_qty INTEGER NOT NULL,
                    effective_fill_price REAL NOT NULL,
                    realized_pnl REAL NOT NULL DEFAULT 0.0,
                    post_qty INTEGER NOT NULL,
                    post_entry_price REAL NOT NULL,
                    accounting_status TEXT NOT NULL,
                    metadata_status TEXT NOT NULL,
                    pnl_attribution_status TEXT NOT NULL DEFAULT 'EXECUTION_DATE_UNVERIFIED',
                    observed_at TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                )
            """)
            c.execute("""
                CREATE INDEX IF NOT EXISTS idx_pfa_symbol 
                ON position_fill_applications (symbol);
            """)
            c.execute("""
                CREATE INDEX IF NOT EXISTS idx_pfa_order_no 
                ON position_fill_applications (order_no);
            """)
            c.execute("""
                CREATE INDEX IF NOT EXISTS idx_pfa_order_intent_id 
                ON position_fill_applications (order_intent_id);
            """)
            conn.commit()
        finally:
            conn.close()

    def _load_today_from_db(self) -> bool:
        """Loads all persisted risk state atomically; a failed read leaves trading fail-closed."""
        try:
            loaded_daily_state = {
                "daily_realized_pnl": 0.0,
                "orders_today": 0,
                "consecutive_losses": 0,
                "kill_switch": False,
                "auto_trading": True,
                "_kill_switch_episode": 0,
                "_daily_loss_halted": False,
                "_daily_loss_episode": 0,
                "_consec_loss_halted": False,
                "_consec_loss_episode": 0,
            }
            loaded_open_positions: Dict[str, Dict[str, Any]] = {}
            loaded_account_daily_states: Dict[str, Dict[str, Any]] = {}
            loaded_account_open_positions: Dict[str, Dict[str, Dict[str, Any]]] = {}

            conn = self._get_connection(timeout=5.0)
            try:
                conn.row_factory = sqlite3.Row
                # Keep all four SELECTs on one SQLite read snapshot.
                conn.execute("BEGIN")
                c = conn.cursor()

                c.execute("SELECT * FROM daily_state WHERE trade_date = ?", (self._today,))
                row = c.fetchone()
                if row:
                    row_keys = set(row.keys())
                    loaded_daily_state.update({
                        "daily_realized_pnl": float(row["realized_pnl"] or 0.0),
                        "orders_today": int(row["orders_count"] or 0),
                        "consecutive_losses": int(row["consecutive_losses"] or 0),
                        "kill_switch": bool(row["kill_switch"]),
                        "auto_trading": bool(row["auto_trading"]),
                    })
                    if "kill_switch_episode" in row_keys:
                        loaded_daily_state["_kill_switch_episode"] = int(row["kill_switch_episode"] or 0)
                    if "daily_loss_halted" in row_keys:
                        loaded_daily_state["_daily_loss_halted"] = bool(row["daily_loss_halted"] or 0)
                    if "daily_loss_episode" in row_keys:
                        loaded_daily_state["_daily_loss_episode"] = int(row["daily_loss_episode"] or 0)
                    if "consec_loss_halted" in row_keys:
                        loaded_daily_state["_consec_loss_halted"] = bool(row["consec_loss_halted"] or 0)
                    if "consec_loss_episode" in row_keys:
                        loaded_daily_state["_consec_loss_episode"] = int(row["consec_loss_episode"] or 0)

                c.execute("SELECT * FROM open_positions")
                for r in c.fetchall():
                    loaded_open_positions[r["symbol"]] = {
                        "qty": int(r["qty"]),
                        "entry_price": float(r["entry_price"]),
                        "stop_loss": float(r["stop_loss"]) if r["stop_loss"] is not None else 0.0,
                        "sector": r["sector"] or "GENERAL",
                        "product": r["product"] or "I",
                        "trade_date": r["trade_date"],
                    }

                c.execute("SELECT * FROM account_daily_state WHERE trade_date = ?", (self._today,))
                for r in c.fetchall():
                    acc_id = str(r["account_id"] or "").strip()
                    if not acc_id or acc_id.upper() == "PRIMARY":
                        continue
                    loaded_account_daily_states[acc_id] = {
                        "trade_date": self._today,
                        "daily_realized_pnl": float(r["realized_pnl"] or 0.0),
                        "orders_today": int(r["orders_count"] or 0),
                        "consecutive_losses": int(r["consecutive_losses"] or 0),
                        "kill_switch": bool(r["kill_switch"]),
                        "auto_trading": bool(r["auto_trading"]),
                        "kill_switch_episode": int(r["kill_switch_episode"] or 0),
                        "daily_loss_halted": bool(r["daily_loss_halted"] or 0),
                        "daily_loss_episode": int(r["daily_loss_episode"] or 0),
                        "consec_loss_halted": bool(r["consec_loss_halted"] or 0),
                        "consec_loss_episode": int(r["consec_loss_episode"] or 0),
                    }

                c.execute("SELECT * FROM account_open_positions")
                for r in c.fetchall():
                    acc_id = str(r["account_id"] or "").strip()
                    if not acc_id or acc_id.upper() == "PRIMARY":
                        continue
                    loaded_account_open_positions.setdefault(acc_id, {})[r["symbol"]] = {
                        "qty": int(r["qty"]),
                        "entry_price": float(r["entry_price"]),
                        "stop_loss": float(r["stop_loss"]) if r["stop_loss"] is not None else 0.0,
                        "sector": r["sector"] or "GENERAL",
                        "product": r["product"] or "I",
                        "trade_date": r["trade_date"],
                    }
                conn.commit()
            finally:
                conn.close()

            # Publish the new snapshot only after every required query and row conversion succeeds.
            self.daily_realized_pnl = loaded_daily_state["daily_realized_pnl"]
            self.orders_today = loaded_daily_state["orders_today"]
            self.consecutive_losses = loaded_daily_state["consecutive_losses"]
            self.kill_switch = loaded_daily_state["kill_switch"]
            self.auto_trading = loaded_daily_state["auto_trading"]
            self._kill_switch_episode = loaded_daily_state["_kill_switch_episode"]
            self._daily_loss_halted = loaded_daily_state["_daily_loss_halted"]
            self._daily_loss_episode = loaded_daily_state["_daily_loss_episode"]
            self._consec_loss_halted = loaded_daily_state["_consec_loss_halted"]
            self._consec_loss_episode = loaded_daily_state["_consec_loss_episode"]
            self.open_positions.clear()
            self.open_positions.update(loaded_open_positions)
            self._account_daily_states.clear()
            self._account_daily_states.update(loaded_account_daily_states)
            self._account_open_positions.clear()
            self._account_open_positions.update(loaded_account_open_positions)
            return True
        except Exception as e:
            self._persistence_fault_unresolved = True
            self.kill_switch = True
            self.auto_trading = False
            logger.critical(
                f"CRITICAL: DailyRiskTracker could not load the complete persisted risk state "
                f"({type(e).__name__}); forcing fail-closed trading state."
            )
            self._write_kill_switch_fault_marker(
                trade_date=self._today,
                reason="risk_state_db_load_failed",
            )
            return False
        finally:
            self._apply_kill_switch_fault_marker_on_startup()

    def _write_kill_switch_fault_marker(self, *, trade_date: str, reason: str) -> bool:
        """Atomically persists an independent kill-switch persistence fault marker outside SQLite."""
        if not self._kill_switch_fault_path:
            logger.critical(
                "CRITICAL: Kill-switch persistence failed on in-memory DB; durable restart recovery unavailable."
            )
            return False
        tmp_path = f"{self._kill_switch_fault_path}.{uuid.uuid4().hex}.tmp"
        payload = {
            "kill_switch": True,
            "auto_trading": False,
            "trade_date": trade_date,
            "reason": reason,
            "recorded_at": datetime.now(IST_TZ).isoformat(),
        }
        try:
            parent = os.path.dirname(self._kill_switch_fault_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self._kill_switch_fault_path)
            return True
        except Exception as marker_err:
            logger.critical(
                f"CRITICAL: Failed to write independent kill-switch fault marker ({type(marker_err).__name__}); "
                "restart durability cannot be guaranteed."
            )
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
            return False

    def _read_kill_switch_fault_marker(self) -> Optional[Dict[str, Any]]:
        """Reads the independent kill-switch fault marker if present; fails closed on corrupt markers."""
        if not self._kill_switch_fault_path or not os.path.exists(self._kill_switch_fault_path):
            return None
        try:
            with open(self._kill_switch_fault_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
            return {"kill_switch": True, "reason": "non_dict_fault_marker"}
        except Exception as read_err:
            logger.critical(f"Kill-switch fault marker present but unreadable ({type(read_err).__name__}); failing closed.")
            return {"kill_switch": True, "reason": "unreadable_fault_marker"}

    def _clear_kill_switch_fault_marker(self) -> bool:
        """Removes the independent fault marker only after primary DB persistence succeeds."""
        if not self._kill_switch_fault_path or not os.path.exists(self._kill_switch_fault_path):
            return True
        try:
            os.remove(self._kill_switch_fault_path)
            return True
        except Exception as rm_err:
            logger.error(f"Failed to remove kill-switch fault marker ({type(rm_err).__name__}).")
            return False

    def _apply_kill_switch_fault_marker_on_startup(self) -> None:
        """Forces fail-closed kill-switch state if an unresolved persistence fault marker exists on disk."""
        marker = self._read_kill_switch_fault_marker()
        if marker is not None:
            self._persistence_fault_unresolved = True
            self.kill_switch = True
            self.auto_trading = False
            logger.critical(
                "🔴 Unresolved kill-switch persistence fault marker detected on startup; "
                "forcing fail-closed kill_switch=True until authorized reconciliation."
            )

    def has_unresolved_persistence_fault(self) -> bool:
        with self._lock:
            return bool(self._persistence_fault_unresolved)

    @staticmethod
    def validate_canonical_account_id(raw_account_id: Any) -> str:
        """Validates a canonical non-PRIMARY account identity (e.g. PAYTM:<client_id>)."""
        if not isinstance(raw_account_id, str):
            raise ValueError("Invalid account_id: canonical string identity required.")
        acc = raw_account_id.strip()
        if (
            not acc
            or not re.fullmatch(r"[A-Za-z0-9._:-]+", acc)
            or acc.upper() in ("PRIMARY", "UNKNOWN", "NONE", "NULL")
        ):
            raise ValueError(f"Invalid account_id {raw_account_id!r}: PRIMARY or empty identity disallowed.")
        return acc

    def has_unresolved_legacy_state(self) -> Tuple[bool, str]:
        """Returns (True, reason) if unassigned legacy PRIMARY positions or pending orders exist."""
        with self._lock:
            legacy_pos = {s: p for s, p in self.open_positions.items() if int(p.get("qty", 0)) > 0}
            if legacy_pos:
                syms = ", ".join(sorted(legacy_pos.keys()))
                return True, f"Unassigned legacy PRIMARY open position(s) require reconciliation: {syms}."
        conn = self._get_connection(timeout=5.0)
        c = conn.cursor()
        try:
            active_placeholders = ",".join(f"'{s}'" for s in ACTIVE_PENDING_STATES)
            c.execute(f"""
                SELECT COUNT(*) FROM pending_orders
                WHERE account_id = 'PRIMARY' AND status IN ({active_placeholders})
            """)
            cnt = int((c.fetchone() or [0])[0] or 0)
            if cnt > 0:
                return True, f"{cnt} unassigned legacy PRIMARY pending order(s) require reconciliation."
            return False, ""
        finally:
            conn.close()

    def _get_or_init_account_daily_locked(self, account_id: str) -> Dict[str, Any]:
        acc = self.validate_canonical_account_id(account_id)
        if acc not in self._account_daily_states:
            self._account_daily_states[acc] = {
                "trade_date": self._get_current_ist_date(),
                "daily_realized_pnl": 0.0,
                "orders_today": 0,
                "consecutive_losses": 0,
                "kill_switch": self.kill_switch,
                "auto_trading": self.auto_trading,
                "kill_switch_episode": 0,
                "daily_loss_halted": False,
                "daily_loss_episode": 0,
                "consec_loss_halted": False,
                "consec_loss_episode": 0,
            }
        return self._account_daily_states[acc]

    def _persist_account_daily_state(self, account_id: str) -> bool:
        acc = self.validate_canonical_account_id(account_id)
        st = self._account_daily_states.get(acc)
        if not st:
            return False
        try:
            conn = self._get_connection(timeout=5.0)
            c = conn.cursor()
            c.execute("""
                INSERT OR REPLACE INTO account_daily_state (
                    account_id, trade_date, realized_pnl, orders_count, consecutive_losses,
                    kill_switch, auto_trading, kill_switch_episode,
                    daily_loss_halted, daily_loss_episode, consec_loss_halted, consec_loss_episode
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                acc,
                st["trade_date"],
                st["daily_realized_pnl"],
                st["orders_today"],
                st["consecutive_losses"],
                int(st["kill_switch"]),
                int(st["auto_trading"]),
                int(st["kill_switch_episode"]),
                int(st["daily_loss_halted"]),
                int(st["daily_loss_episode"]),
                int(st["consec_loss_halted"]),
                int(st["consec_loss_episode"]),
            ))
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            logger.error(f"Failed to persist account daily risk state for {acc}: {e}")
            return False

    def _ensure_account_trading_date_locked(self, account_id: str) -> bool:
        acc = self.validate_canonical_account_id(account_id)
        st = self._get_or_init_account_daily_locked(acc)
        current_date = self._get_current_ist_date()
        if st["trade_date"] == current_date:
            return False

        conn = self._get_connection(timeout=10.0)
        conn.isolation_level = None
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        try:
            c.execute("BEGIN IMMEDIATE")
            c.execute(
                "SELECT * FROM account_daily_state WHERE account_id = ? AND trade_date = ?",
                (acc, current_date),
            )
            row = c.fetchone()
            if row is not None:
                new_state = {
                    "trade_date": current_date,
                    "daily_realized_pnl": float(row["realized_pnl"] or 0.0),
                    "orders_today": int(row["orders_count"] or 0),
                    "consecutive_losses": int(row["consecutive_losses"] or 0),
                    "kill_switch": bool(row["kill_switch"]) or self.kill_switch,
                    "auto_trading": bool(row["auto_trading"]) and self.auto_trading,
                    "kill_switch_episode": int(row["kill_switch_episode"] or 0),
                    "daily_loss_halted": bool(row["daily_loss_halted"] or 0),
                    "daily_loss_episode": int(row["daily_loss_episode"] or 0),
                    "consec_loss_halted": bool(row["consec_loss_halted"] or 0),
                    "consec_loss_episode": int(row["consec_loss_episode"] or 0),
                }
            else:
                new_state = {
                    "trade_date": current_date,
                    "daily_realized_pnl": 0.0,
                    "orders_today": 0,
                    "consecutive_losses": 0,
                    "kill_switch": self.kill_switch,
                    "auto_trading": self.auto_trading,
                    "kill_switch_episode": 0,
                    "daily_loss_halted": False,
                    "daily_loss_episode": 0,
                    "consec_loss_halted": False,
                    "consec_loss_episode": 0,
                }
                c.execute("""
                    INSERT INTO account_daily_state (
                        account_id, trade_date, realized_pnl, orders_count, consecutive_losses,
                        kill_switch, auto_trading, kill_switch_episode,
                        daily_loss_halted, daily_loss_episode, consec_loss_halted, consec_loss_episode
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    acc, current_date, 0.0, 0, 0,
                    int(new_state["kill_switch"]), int(new_state["auto_trading"]),
                    0, 0, 0, 0, 0,
                ))
            c.execute("COMMIT")
            self._account_daily_states[acc] = new_state
            return True
        except Exception:
            try:
                c.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def _append_drawdown_audit_locked(
        self,
        cursor: sqlite3.Cursor,
        *,
        account_id: str,
        event_type: str,
        actor: str,
        details: Optional[Dict[str, Any]] = None,
        provenance: Optional[Dict[str, Any]] = None,
    ) -> None:
        audit_id = f"DDA-{uuid.uuid4().hex[:12].upper()}"
        now_iso = datetime.now(IST_TZ).isoformat()
        cursor.execute(
            """
            INSERT INTO account_drawdown_audit (
                audit_id, account_id, event_type, details_json, provenance_json, actor, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                audit_id,
                account_id,
                event_type,
                json.dumps(details) if details is not None else None,
                json.dumps(provenance) if provenance is not None else None,
                actor,
                now_iso,
            ),
        )

    def configure_account_drawdown(
        self,
        account_id: str,
        *,
        enabled: bool,
        max_drawdown_pct: Optional[float] = None,
        updated_by: str,
        reason: str,
    ) -> Dict[str, Any]:
        """Explicitly configures per-account Multi-Day Drawdown protection (no global or silent defaults)."""
        acc = self.validate_canonical_account_id(account_id)
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean.")
        if not isinstance(updated_by, str) or not updated_by.strip():
            raise ValueError("updated_by authorization actor is required.")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason is required for drawdown configuration audit.")
        actor = updated_by.strip()
        reason_clean = reason.strip()

        validated_pct: Optional[float] = None
        if enabled:
            if (
                max_drawdown_pct is None
                or isinstance(max_drawdown_pct, bool)
                or not isinstance(max_drawdown_pct, (int, float))
                or not math.isfinite(float(max_drawdown_pct))
            ):
                raise ValueError("Enabled drawdown protection requires a finite numeric max_drawdown_pct.")
            pct_f = float(max_drawdown_pct)
            if pct_f <= 0.0 or pct_f > 100.0:
                raise ValueError(f"max_drawdown_pct ({pct_f}) must be strictly > 0.0 and <= 100.0.")
            validated_pct = pct_f
            cfg_status = "ENABLED"
        else:
            cfg_status = "DISABLED"

        now_iso = datetime.now(IST_TZ).isoformat()
        with self._lock:
            conn = self._get_connection(timeout=10.0)
            conn.isolation_level = None
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            try:
                c.execute("BEGIN IMMEDIATE")
                c.execute("SELECT * FROM account_drawdown_config WHERE account_id = ?", (acc,))
                existing = c.fetchone()
                c.execute(
                    """
                    INSERT OR REPLACE INTO account_drawdown_config (
                        account_id, enabled, max_drawdown_pct, config_status, updated_at, updated_by, audit_reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (acc, int(enabled), validated_pct, cfg_status, now_iso, actor, reason_clean),
                )
                event_type = "CONFIG_UPDATED" if existing else "CONFIG_CREATED"
                self._append_drawdown_audit_locked(
                    c,
                    account_id=acc,
                    event_type=event_type,
                    actor=actor,
                    details={
                        "enabled": enabled,
                        "max_drawdown_pct": validated_pct,
                        "config_status": cfg_status,
                        "reason": reason_clean,
                    },
                )
                if not enabled:
                    self._append_drawdown_audit_locked(
                        c,
                        account_id=acc,
                        event_type="PROTECTION_DISABLED",
                        actor=actor,
                        details={"reason": reason_clean},
                    )
                c.execute("COMMIT")
                return {
                    "account_id": acc,
                    "enabled": enabled,
                    "max_drawdown_pct": validated_pct,
                    "config_status": cfg_status,
                    "updated_at": now_iso,
                    "updated_by": actor,
                    "audit_reason": reason_clean,
                }
            except Exception:
                try:
                    c.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    def get_account_drawdown_config(self, account_id: str) -> Optional[Dict[str, Any]]:
        acc = self.validate_canonical_account_id(account_id)
        with self._lock:
            conn = self._get_connection(timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                c = conn.cursor()
                c.execute("SELECT * FROM account_drawdown_config WHERE account_id = ?", (acc,))
                row = c.fetchone()
                if row is None:
                    return None
                return {
                    "account_id": row["account_id"],
                    "enabled": bool(row["enabled"]),
                    "max_drawdown_pct": float(row["max_drawdown_pct"]) if row["max_drawdown_pct"] is not None else None,
                    "config_status": row["config_status"],
                    "updated_at": row["updated_at"],
                    "updated_by": row["updated_by"],
                    "audit_reason": row["audit_reason"],
                }
            finally:
                conn.close()

    def initialize_account_drawdown_baseline(
        self,
        account_id: str,
        baseline_equity: float,
        *,
        authorized_by: str,
        reason: str,
        source: str = "CERTIFIED_BROKER_EQUITY",
        provenance: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Explicitly initializes per-account High-Water Mark from an approved baseline."""
        acc = self.validate_canonical_account_id(account_id)
        if not isinstance(authorized_by, str) or not authorized_by.strip():
            raise ValueError("authorized_by is required for baseline initialization.")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason is required for baseline initialization.")
        if (
            baseline_equity is None
            or isinstance(baseline_equity, bool)
            or not isinstance(baseline_equity, (int, float))
            or not math.isfinite(float(baseline_equity))
            or float(baseline_equity) <= 0.0
        ):
            raise ValueError("baseline_equity must be finite and greater than zero.")
        src = str(source or "").strip()
        if src not in CERTIFIED_EQUITY_SOURCES:
            raise ValueError(f"Unsupported baseline equity source: {source!r}.")
        prov = provenance if (isinstance(provenance, dict) and provenance) else {"method": "explicit_baseline"}

        eq_val = float(baseline_equity)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            conn = self._get_connection(timeout=10.0)
            conn.isolation_level = None
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            try:
                c.execute("BEGIN IMMEDIATE")
                c.execute(
                    """
                    INSERT OR REPLACE INTO account_drawdown_state (
                        account_id, high_water_mark, current_equity, current_drawdown_pct,
                        latest_snapshot_timestamp, equity_source, provenance, drawdown_status, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (acc, eq_val, eq_val, 0.0, now_iso, src, json.dumps(prov), "NORMAL", now_iso),
                )
                self._append_drawdown_audit_locked(
                    c,
                    account_id=acc,
                    event_type="BASELINE_INITIALIZED",
                    actor=authorized_by.strip(),
                    details={"baseline_equity": eq_val, "reason": reason.strip()},
                    provenance=prov,
                )
                c.execute("COMMIT")
                return {
                    "account_id": acc,
                    "high_water_mark": eq_val,
                    "current_equity": eq_val,
                    "current_drawdown_pct": 0.0,
                    "drawdown_status": "NORMAL",
                    "latest_snapshot_timestamp": now_iso,
                }
            except Exception:
                try:
                    c.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    def record_verified_equity_snapshot(
        self,
        snapshot: VerifiedEquitySnapshot,
        *,
        now_dt: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Atomically validates and persists a verified equity snapshot, updating HWM and drawdown."""
        ok, err = validate_verified_equity_snapshot(snapshot, snapshot.account_id if isinstance(snapshot, VerifiedEquitySnapshot) else "", now_dt=now_dt)
        if not ok:
            raise ValueError(f"Invalid verified equity snapshot: {err}")

        acc = self.validate_canonical_account_id(snapshot.account_id)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            conn = self._get_connection(timeout=10.0)
            conn.isolation_level = None
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            try:
                c.execute("BEGIN IMMEDIATE")
                c.execute("SELECT * FROM account_drawdown_config WHERE account_id = ?", (acc,))
                cfg = c.fetchone()
                if cfg is None or not bool(cfg["enabled"]):
                    raise ValueError(f"Drawdown protection is not enabled for account {acc}.")

                c.execute("SELECT * FROM account_drawdown_state WHERE account_id = ?", (acc,))
                st = c.fetchone()
                if st is None or st["high_water_mark"] is None or float(st["high_water_mark"]) <= 0.0:
                    raise ValueError(f"Drawdown baseline HWM not initialized for account {acc}.")

                prev_hwm = float(st["high_water_mark"])
                prev_status = str(st["drawdown_status"] or "NORMAL")
                eq_val = float(snapshot.equity_value)
                new_hwm = max(prev_hwm, eq_val)
                dd_pct = ((new_hwm - eq_val) / new_hwm) * 100.0
                max_dd_pct = float(cfg["max_drawdown_pct"])

                breached_now = dd_pct >= max_dd_pct
                new_status = "BREACHED" if (prev_status == "BREACHED" or breached_now) else "NORMAL"

                c.execute(
                    """
                    UPDATE account_drawdown_state
                    SET high_water_mark = ?,
                        current_equity = ?,
                        current_drawdown_pct = ?,
                        latest_snapshot_timestamp = ?,
                        equity_source = ?,
                        provenance = ?,
                        drawdown_status = ?,
                        updated_at = ?
                    WHERE account_id = ?
                    """,
                    (
                        new_hwm,
                        eq_val,
                        dd_pct,
                        snapshot.retrieved_at,
                        snapshot.source,
                        json.dumps(snapshot.provenance),
                        new_status,
                        now_iso,
                        acc,
                    ),
                )

                if new_hwm > prev_hwm:
                    self._append_drawdown_audit_locked(
                        c,
                        account_id=acc,
                        event_type="HWM_INCREASED",
                        actor="SYSTEM_EQUITY_SYNC",
                        details={"previous_hwm": prev_hwm, "new_hwm": new_hwm},
                        provenance=snapshot.provenance,
                    )

                self._append_drawdown_audit_locked(
                    c,
                    account_id=acc,
                    event_type="DRAWDOWN_UPDATED",
                    actor="SYSTEM_EQUITY_SYNC",
                    details={
                        "high_water_mark": new_hwm,
                        "current_equity": eq_val,
                        "current_drawdown_pct": dd_pct,
                        "drawdown_status": new_status,
                    },
                    provenance=snapshot.provenance,
                )

                if breached_now and prev_status != "BREACHED":
                    self._append_drawdown_audit_locked(
                        c,
                        account_id=acc,
                        event_type="DRAWDOWN_BREACHED",
                        actor="SYSTEM_RISK_GATE",
                        details={
                            "high_water_mark": new_hwm,
                            "current_equity": eq_val,
                            "current_drawdown_pct": dd_pct,
                            "max_drawdown_pct": max_dd_pct,
                        },
                        provenance=snapshot.provenance,
                    )

                c.execute("COMMIT")
                return {
                    "account_id": acc,
                    "high_water_mark": new_hwm,
                    "current_equity": eq_val,
                    "current_drawdown_pct": dd_pct,
                    "drawdown_status": new_status,
                    "latest_snapshot_timestamp": snapshot.retrieved_at,
                }
            except Exception:
                try:
                    c.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    def get_account_drawdown_state(self, account_id: str) -> Optional[Dict[str, Any]]:
        acc = self.validate_canonical_account_id(account_id)
        with self._lock:
            conn = self._get_connection(timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                c = conn.cursor()
                c.execute("SELECT * FROM account_drawdown_state WHERE account_id = ?", (acc,))
                row = c.fetchone()
                if row is None:
                    return None
                return {
                    "account_id": row["account_id"],
                    "high_water_mark": float(row["high_water_mark"]) if row["high_water_mark"] is not None else None,
                    "current_equity": float(row["current_equity"]) if row["current_equity"] is not None else None,
                    "current_drawdown_pct": float(row["current_drawdown_pct"]) if row["current_drawdown_pct"] is not None else None,
                    "latest_snapshot_timestamp": row["latest_snapshot_timestamp"],
                    "equity_source": row["equity_source"],
                    "provenance": json.loads(row["provenance"]) if row["provenance"] else None,
                    "drawdown_status": row["drawdown_status"],
                    "updated_at": row["updated_at"],
                }
            finally:
                conn.close()

    def get_account_drawdown_audit(self, account_id: str) -> List[Dict[str, Any]]:
        acc = self.validate_canonical_account_id(account_id)
        with self._lock:
            conn = self._get_connection(timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                c = conn.cursor()
                c.execute(
                    "SELECT * FROM account_drawdown_audit WHERE account_id = ? ORDER BY rowid ASC",
                    (acc,),
                )
                return [dict(r) for r in c.fetchall()]
            finally:
                conn.close()

    def reset_account_drawdown_breach(
        self,
        account_id: str,
        *,
        authorized_by: str,
        reason: str,
        new_baseline_equity: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Explicit admin-authorized recovery from a breached drawdown state."""
        acc = self.validate_canonical_account_id(account_id)
        if not isinstance(authorized_by, str) or not authorized_by.strip():
            raise ValueError("authorized_by is required for drawdown reset.")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason is required for drawdown reset.")
        if new_baseline_equity is not None:
            if (
                isinstance(new_baseline_equity, bool)
                or not isinstance(new_baseline_equity, (int, float))
                or not math.isfinite(float(new_baseline_equity))
                or float(new_baseline_equity) <= 0.0
            ):
                raise ValueError("new_baseline_equity must be finite and greater than zero.")

        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            conn = self._get_connection(timeout=10.0)
            conn.isolation_level = None
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            try:
                c.execute("BEGIN IMMEDIATE")
                c.execute("SELECT * FROM account_drawdown_state WHERE account_id = ?", (acc,))
                st = c.fetchone()
                if st is None:
                    raise ValueError(f"No drawdown state exists for account {acc}.")

                hwm = float(new_baseline_equity) if new_baseline_equity is not None else float(st["high_water_mark"])
                curr_eq = float(new_baseline_equity) if new_baseline_equity is not None else st["current_equity"]
                dd_pct = 0.0 if new_baseline_equity is not None else st["current_drawdown_pct"]
                c.execute(
                    """
                    UPDATE account_drawdown_state
                    SET high_water_mark = ?, current_equity = ?, current_drawdown_pct = ?,
                        drawdown_status = 'NORMAL', updated_at = ?
                    WHERE account_id = ?
                    """,
                    (hwm, curr_eq, dd_pct, now_iso, acc),
                )
                self._append_drawdown_audit_locked(
                    c,
                    account_id=acc,
                    event_type="AUTHORIZED_RESET",
                    actor=authorized_by.strip(),
                    details={"reason": reason.strip(), "new_baseline_equity": new_baseline_equity},
                )
                c.execute("COMMIT")
                return {
                    "account_id": acc,
                    "high_water_mark": hwm,
                    "drawdown_status": "NORMAL",
                }
            except Exception:
                try:
                    c.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    def evaluate_account_drawdown_for_entry(
        self,
        account_id: str,
        *,
        max_staleness_seconds: float = 60.0,
        now_dt: Optional[datetime] = None,
    ) -> Tuple[bool, Optional[str], str]:
        """Fail-closed per-account Multi-Day Drawdown gate for new exposure-increasing entries."""
        acc = self.validate_canonical_account_id(account_id)
        with self._lock:
            conn = self._get_connection(timeout=10.0)
            conn.isolation_level = None
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            try:
                c.execute("BEGIN IMMEDIATE")
                c.execute("SELECT * FROM account_drawdown_config WHERE account_id = ?", (acc,))
                cfg = c.fetchone()
                if cfg is None:
                    self._append_drawdown_audit_locked(
                        c,
                        account_id=acc,
                        event_type="ENTRY_REJECTED_UNCONFIGURED",
                        actor="SYSTEM_RISK_GATE",
                        details={"reason": "No drawdown configuration exists for account."},
                    )
                    c.execute("COMMIT")
                    return False, "DRAWDOWN_NOT_CONFIGURED", f"Drawdown protection is not configured for {acc}."

                if not bool(cfg["enabled"]):
                    c.execute("COMMIT")
                    return True, None, f"Drawdown protection is explicitly DISABLED for {acc}."

                max_dd_pct = cfg["max_drawdown_pct"]
                if max_dd_pct is None or not math.isfinite(float(max_dd_pct)) or float(max_dd_pct) <= 0.0:
                    self._append_drawdown_audit_locked(
                        c,
                        account_id=acc,
                        event_type="ENTRY_REJECTED_UNCONFIGURED",
                        actor="SYSTEM_RISK_GATE",
                        details={"reason": "Enabled drawdown config has invalid max_drawdown_pct."},
                    )
                    c.execute("COMMIT")
                    return False, "DRAWDOWN_NOT_CONFIGURED", f"Drawdown threshold is invalid for {acc}."

                c.execute("SELECT * FROM account_drawdown_state WHERE account_id = ?", (acc,))
                st = c.fetchone()
                if st is None or st["high_water_mark"] is None or float(st["high_water_mark"]) <= 0.0:
                    self._append_drawdown_audit_locked(
                        c,
                        account_id=acc,
                        event_type="ENTRY_REJECTED_UNINITIALIZED",
                        actor="SYSTEM_RISK_GATE",
                        details={"reason": "High-water mark baseline not initialized."},
                    )
                    c.execute("COMMIT")
                    return False, "DRAWDOWN_BASELINE_NOT_INITIALIZED", f"Drawdown HWM baseline is not initialized for {acc}."

                if str(st["drawdown_status"] or "").upper() == "BREACHED":
                    c.execute("COMMIT")
                    return (
                        False,
                        "DRAWDOWN_LIMIT_BREACHED",
                        f"Multi-day drawdown limit breached for {acc} ({float(st['current_drawdown_pct'] or 0.0):.2f}% >= {float(max_dd_pct):.2f}%).",
                    )

                curr_eq = st["current_equity"]
                snap_ts = st["latest_snapshot_timestamp"]
                snap_dt = _parse_iso_dt(snap_ts)
                ref_now = now_dt or datetime.now(timezone.utc)
                if ref_now.tzinfo is None:
                    ref_now = ref_now.replace(tzinfo=timezone.utc)

                if (
                    curr_eq is None
                    or not math.isfinite(float(curr_eq))
                    or float(curr_eq) <= 0.0
                    or snap_dt is None
                    or (ref_now - snap_dt).total_seconds() > max_staleness_seconds
                    or (ref_now - snap_dt).total_seconds() < -5.0
                ):
                    self._append_drawdown_audit_locked(
                        c,
                        account_id=acc,
                        event_type="ENTRY_REJECTED_EQUITY_UNAVAILABLE",
                        actor="SYSTEM_RISK_GATE",
                        details={"current_equity": curr_eq, "latest_snapshot_timestamp": snap_ts},
                    )
                    c.execute("COMMIT")
                    return False, "DRAWDOWN_EQUITY_UNAVAILABLE", f"Authoritative equity snapshot is unavailable or stale for {acc}."

                hwm = float(st["high_water_mark"])
                dd_pct = ((hwm - float(curr_eq)) / hwm) * 100.0
                if dd_pct >= float(max_dd_pct):
                    now_iso = datetime.now(timezone.utc).isoformat()
                    c.execute(
                        "UPDATE account_drawdown_state SET current_drawdown_pct = ?, drawdown_status = 'BREACHED', updated_at = ? WHERE account_id = ?",
                        (dd_pct, now_iso, acc),
                    )
                    self._append_drawdown_audit_locked(
                        c,
                        account_id=acc,
                        event_type="DRAWDOWN_BREACHED",
                        actor="SYSTEM_RISK_GATE",
                        details={"high_water_mark": hwm, "current_equity": float(curr_eq), "current_drawdown_pct": dd_pct, "max_drawdown_pct": float(max_dd_pct)},
                    )
                    c.execute("COMMIT")
                    return (
                        False,
                        "DRAWDOWN_LIMIT_BREACHED",
                        f"Multi-day drawdown limit breached for {acc} ({dd_pct:.2f}% >= {float(max_dd_pct):.2f}%).",
                    )

                c.execute("COMMIT")
                return True, None, ""
            except Exception:
                try:
                    c.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    def _persist_daily_state(self) -> bool:
        try:
            conn = self._get_connection(timeout=5.0)
            c = conn.cursor()
            c.execute("""
                INSERT OR REPLACE INTO daily_state
                (
                    trade_date,
                    realized_pnl,
                    orders_count,
                    consecutive_losses,
                    kill_switch,
                    auto_trading,
                    kill_switch_episode,
                    daily_loss_halted,
                    daily_loss_episode,
                    consec_loss_halted,
                    consec_loss_episode
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                self._today,
                self.daily_realized_pnl,
                self.orders_today,
                self.consecutive_losses,
                int(self.kill_switch),
                int(self.auto_trading),
                int(self._kill_switch_episode),
                int(self._daily_loss_halted),
                int(self._daily_loss_episode),
                int(self._consec_loss_halted),
                int(self._consec_loss_episode),
            ))
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            logger.error(f"Failed to persist daily risk state: {e}")
            return False

    @staticmethod
    def _get_current_ist_date() -> str:
        """Returns the current Asia/Kolkata calendar date string (YYYY-MM-DD)."""
        return _current_ist_date_str()

    def _ensure_current_trading_date_locked(self) -> bool:
        """
        Checks whether the Asia/Kolkata calendar date has changed while holding self._lock.
        If changed, atomically initializes/loads the new day's daily_state row in SQLite
        while preserving historical daily_state rows, open_positions, pending_orders,
        order_fills, position_fill_applications, kill_switch, and auto_trading.
        Updates in-memory state strictly AFTER SQLite COMMIT succeeds.
        Returns True if a rollover occurred, False otherwise.
        """
        current_date = self._get_current_ist_date()
        if current_date == self._today:
            return False

        conn = self._get_connection(timeout=10.0)
        conn.isolation_level = None
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        try:
            c.execute("BEGIN IMMEDIATE")
            c.execute("SELECT * FROM daily_state WHERE trade_date = ?", (current_date,))
            row = c.fetchone()
            if row is not None:
                row_keys = set(row.keys())
                new_pnl = float(row["realized_pnl"] or 0.0)
                new_orders = int(row["orders_count"] or 0)
                new_consec = int(row["consecutive_losses"] or 0)
                new_kill_switch = bool(row["kill_switch"]) or self.kill_switch
                new_auto_trading = bool(row["auto_trading"]) and self.auto_trading
                new_ks_ep = int(row["kill_switch_episode"] or 0) if "kill_switch_episode" in row_keys else 0
                new_dl_halted = bool(row["daily_loss_halted"] or 0) if "daily_loss_halted" in row_keys else False
                new_dl_ep = int(row["daily_loss_episode"] or 0) if "daily_loss_episode" in row_keys else 0
                new_cl_halted = bool(row["consec_loss_halted"] or 0) if "consec_loss_halted" in row_keys else False
                new_cl_ep = int(row["consec_loss_episode"] or 0) if "consec_loss_episode" in row_keys else 0
                if new_kill_switch != bool(row["kill_switch"]) or new_auto_trading != bool(row["auto_trading"]):
                    c.execute("""
                        UPDATE daily_state
                        SET kill_switch = ?, auto_trading = ?
                        WHERE trade_date = ?
                    """, (int(new_kill_switch), int(new_auto_trading), current_date))
            else:
                new_pnl = 0.0
                new_orders = 0
                new_consec = 0
                new_kill_switch = self.kill_switch
                new_auto_trading = self.auto_trading
                new_ks_ep = 0
                new_dl_halted = False
                new_dl_ep = 0
                new_cl_halted = False
                new_cl_ep = 0
                c.execute("""
                    INSERT INTO daily_state
                    (
                        trade_date,
                        realized_pnl,
                        orders_count,
                        consecutive_losses,
                        kill_switch,
                        auto_trading,
                        kill_switch_episode,
                        daily_loss_halted,
                        daily_loss_episode,
                        consec_loss_halted,
                        consec_loss_episode
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    current_date,
                    new_pnl,
                    new_orders,
                    new_consec,
                    int(new_kill_switch),
                    int(new_auto_trading),
                    new_ks_ep,
                    int(new_dl_halted),
                    new_dl_ep,
                    int(new_cl_halted),
                    new_cl_ep,
                ))
            c.execute("COMMIT")

            # Strictly update in-memory state only after COMMIT succeeds
            self._today = current_date
            self.daily_realized_pnl = new_pnl
            self.orders_today = new_orders
            self.consecutive_losses = new_consec
            self.kill_switch = new_kill_switch
            self.auto_trading = new_auto_trading
            self._kill_switch_episode = new_ks_ep
            self._daily_loss_halted = new_dl_halted
            self._daily_loss_episode = new_dl_ep
            self._consec_loss_halted = new_cl_halted
            self._consec_loss_episode = new_cl_ep
            return True
        except Exception:
            try:
                c.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    # ── Public API ────────────────────────────────────────────────────────────

    def register_order_attempt(self, symbol: str, action: str, qty: int, price: float):
        with self._lock:
            self._ensure_current_trading_date_locked()
            self.orders_today += 1
            self._persist_daily_state()

    def register_order_executed(self, symbol: str, action: str, qty: int,
                                 price: float, sl: float = 0.0,
                                 sector: str = "GENERAL", product: str = "I"):
        """
        DEPRECATED legacy compatibility method for isolated fixture/unit-test setup.
        This method is NOT a broker order submission or fill-reconciliation API.
        Verified broker fills must use reserve_order_intent() -> record_fill() -> apply_fill_to_position().

        Limitation: Because this legacy signature has no unique broker fill_id or
        order_intent_id, repeated partial SELL calls cannot be deduplicated idempotently.
        """
        warnings.warn(
            "DailyRiskTracker.register_order_executed() is deprecated and retained only for "
            "isolated legacy fixture/compatibility tests. Verified broker fills must use "
            "reserve_order_intent() -> record_fill() -> apply_fill_to_position().",
            DeprecationWarning,
            stacklevel=2,
        )
        logger.warning(
            "Deprecated legacy method DailyRiskTracker.register_order_executed() invoked; "
            "verified broker fills must use the modern execution/reconciliation lifecycle."
        )

        if not symbol or not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("Invalid symbol for register_order_executed().")
        sym_clean = symbol.strip().upper()

        act_clean = str(action or "").strip().upper()
        if act_clean not in ("BUY", "SELL"):
            raise ValueError(f"Invalid action '{action}' for register_order_executed(). Must be 'BUY' or 'SELL'.")

        if qty is None or isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
            raise ValueError(f"Invalid quantity {qty!r} for register_order_executed(). Must be a positive integer.")

        if price is None or isinstance(price, bool):
            raise ValueError(f"Invalid price {price!r} for register_order_executed().")
        try:
            price_f = float(price)
        except (ValueError, TypeError):
            raise ValueError(f"Invalid price {price!r} for register_order_executed().")
        if math.isnan(price_f) or math.isinf(price_f) or price_f <= 0.0:
            raise ValueError(f"Invalid price {price!r} for register_order_executed(). Must be finite and > 0.")

        if sl is None or isinstance(sl, bool):
            raise ValueError(f"Invalid stop_loss {sl!r} for register_order_executed().")
        try:
            sl_f = float(sl)
        except (ValueError, TypeError):
            raise ValueError(f"Invalid stop_loss {sl!r} for register_order_executed().")
        if math.isnan(sl_f) or math.isinf(sl_f) or sl_f < 0.0:
            raise ValueError(f"Invalid stop_loss {sl!r} for register_order_executed(). Must be finite and >= 0.")

        if not isinstance(product, str) or not product.strip():
            raise ValueError(f"Missing or invalid product metadata {product!r} for register_order_executed().")
        prod_clean = product.strip().upper()
        if prod_clean not in ("I", "C"):
            raise ValueError(f"Unsupported product '{prod_clean}' for register_order_executed(). Must be 'I' or 'C'.")

        sector_clean = sector.strip().upper() if isinstance(sector, str) and sector.strip() else "GENERAL"

        with self._lock:
            self._ensure_current_trading_date_locked()
            eid = f"EVT-{uuid.uuid4().hex[:10].upper()}"
            conn = self._get_connection(timeout=10.0)
            conn.isolation_level = None
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            try:
                c.execute("BEGIN IMMEDIATE")
                active_placeholders = ",".join(f"'{s}'" for s in ACTIVE_PENDING_STATES)

                if act_clean == "BUY":
                    c.execute("SELECT qty, product FROM open_positions WHERE symbol = ?", (sym_clean,))
                    existing_db = c.fetchone()
                    if existing_db is not None or sym_clean in self.open_positions:
                        c.execute("ROLLBACK")
                        raise DuplicatePendingOrderError(
                            f"Cannot register BUY for {sym_clean}: open position already exists."
                        )

                    c.execute(f"""
                        SELECT order_intent_id, order_no, status
                        FROM pending_orders
                        WHERE symbol = ? AND status IN ({active_placeholders})
                        LIMIT 1
                    """, (sym_clean,))
                    active_pending = c.fetchone()
                    if active_pending is not None:
                        c.execute("ROLLBACK")
                        raise DuplicatePendingOrderError(
                            f"Cannot register BUY for {sym_clean}: active pending order "
                            f"({active_pending['order_no'] or active_pending['order_intent_id']}) exists."
                        )

                    c.execute("""
                        INSERT INTO open_positions
                        (symbol, trade_date, qty, entry_price, stop_loss, sector, product)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (sym_clean, self._today, qty, price_f, sl_f, sector_clean, prod_clean))

                    c.execute("""
                        INSERT OR REPLACE INTO daily_state
                        (trade_date, realized_pnl, orders_count, consecutive_losses, kill_switch, auto_trading)
                        VALUES (?, ?, ?, ?, ?, ?)
                    """, (
                        self._today,
                        self.daily_realized_pnl,
                        self.orders_today,
                        self.consecutive_losses,
                        int(self.kill_switch),
                        int(self.auto_trading),
                    ))
                    c.execute("COMMIT")

                    self.open_positions[sym_clean] = {
                        "qty": qty,
                        "entry_price": price_f,
                        "stop_loss": sl_f,
                        "sector": sector_clean,
                        "product": prod_clean,
                        "trade_date": self._today,
                    }

                else:  # SELL
                    c.execute("SELECT * FROM open_positions WHERE symbol = ?", (sym_clean,))
                    existing_db = c.fetchone()
                    if existing_db is None:
                        c.execute("ROLLBACK")
                        raise InsufficientPositionError(
                            f"Cannot register SELL for {sym_clean}: no confirmed open position exists."
                        )

                    held_qty = int(existing_db["qty"] or 0)
                    if held_qty <= 0:
                        c.execute("ROLLBACK")
                        raise InsufficientPositionError(
                            f"Cannot register SELL for {sym_clean}: held quantity ({held_qty}) is non-positive."
                        )

                    raw_pos_prod = existing_db["product"]
                    if not isinstance(raw_pos_prod, str) or not raw_pos_prod.strip():
                        c.execute("ROLLBACK")
                        raise ValueError(
                            f"Cannot register SELL for {sym_clean}: existing position is missing product metadata."
                        )
                    pos_prod = raw_pos_prod.strip().upper()
                    if prod_clean != pos_prod:
                        c.execute("ROLLBACK")
                        raise ValueError(
                            f"Cannot register SELL for {sym_clean}: product mismatch "
                            f"(SELL '{prod_clean}' != position '{pos_prod}')."
                        )

                    c.execute(f"""
                        SELECT COALESCE(SUM(remaining_qty), 0) AS reserved_qty
                        FROM pending_orders
                        WHERE symbol = ? AND action = 'SELL' AND status IN ({active_placeholders})
                    """, (sym_clean,))
                    res_row = c.fetchone()
                    reserved_sell_qty = int(res_row["reserved_qty"]) if res_row else 0
                    available_qty = held_qty - reserved_sell_qty
                    if qty > available_qty:
                        c.execute("ROLLBACK")
                        raise InsufficientPositionError(
                            f"Cannot register SELL for {sym_clean}: requested qty {qty} exceeds "
                            f"available qty {max(0, available_qty)} ({held_qty} held - {reserved_sell_qty} reserved)."
                        )

                    entry_price = float(existing_db["entry_price"])
                    d_pnl = Decimal(str(qty)) * (Decimal(str(price_f)) - Decimal(str(entry_price)))
                    pnl = float(d_pnl)
                    new_qty = held_qty - qty
                    new_daily_pnl = self.daily_realized_pnl + pnl
                    new_consecutive_losses = (self.consecutive_losses + 1) if pnl < 0 else 0

                    if new_qty == 0:
                        c.execute("DELETE FROM open_positions WHERE symbol = ?", (sym_clean,))
                    else:
                        c.execute("UPDATE open_positions SET qty = ? WHERE symbol = ?", (new_qty, sym_clean))

                    c.execute("""
                        INSERT INTO order_events (event_id, trade_date, timestamp, symbol, action, quantity, price, result, pnl)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        eid,
                        self._today,
                        datetime.now().isoformat(),
                        sym_clean,
                        act_clean,
                        qty,
                        price_f,
                        "WIN" if pnl >= 0 else "LOSS",
                        round(pnl, 2),
                    ))
                    c.execute("""
                        INSERT OR REPLACE INTO daily_state
                        (trade_date, realized_pnl, orders_count, consecutive_losses, kill_switch, auto_trading)
                        VALUES (?, ?, ?, ?, ?, ?)
                    """, (
                        self._today,
                        new_daily_pnl,
                        self.orders_today,
                        new_consecutive_losses,
                        int(self.kill_switch),
                        int(self.auto_trading),
                    ))
                    c.execute("COMMIT")

                    self.daily_realized_pnl = new_daily_pnl
                    self.consecutive_losses = new_consecutive_losses
                    if new_qty == 0:
                        self.open_positions.pop(sym_clean, None)
                    elif sym_clean in self.open_positions:
                        self.open_positions[sym_clean]["qty"] = new_qty
                    else:
                        self.open_positions[sym_clean] = {
                            "qty": new_qty,
                            "entry_price": entry_price,
                            "stop_loss": float(existing_db["stop_loss"]) if existing_db["stop_loss"] is not None else 0.0,
                            "sector": existing_db["sector"] or "GENERAL",
                            "product": pos_prod,
                            "trade_date": existing_db["trade_date"],
                        }
            except Exception:
                try:
                    c.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    @staticmethod
    def resolve_broker_context_account_id() -> Optional[str]:
        """Returns canonical PAYTM:<expected_client_id> if an authenticated broker is active, else None."""
        try:
            from broker.broker_manager import BrokerManager
            broker = BrokerManager().get_broker()
            if broker is not None and getattr(broker, "is_connected", False) is True:
                raw_exp = getattr(broker, "expected_client_id", None)
                if isinstance(raw_exp, str) and raw_exp.strip():
                    return DailyRiskTracker.validate_canonical_account_id(f"PAYTM:{raw_exp.strip()}")
        except Exception:
            pass
        return None

    def make_dedup_key(self, symbol: str, action: str, qty: int, price: float, account_id: Optional[str] = None) -> str:
        rounded_price = round(price, 1)
        base = f"{symbol.upper()}-{action.upper()}-{qty}-{rounded_price}"
        resolved_acc = account_id if (account_id is not None and str(account_id).strip()) else self.resolve_broker_context_account_id()
        if resolved_acc is not None and str(resolved_acc).strip():
            return f"{str(resolved_acc).strip()}|{base}"
        return base

    def is_duplicate(self, symbol: str, action: str, qty: int, price: float, account_id: Optional[str] = None) -> bool:
        with self._lock:
            key = self.make_dedup_key(symbol, action, qty, price, account_id=account_id)
            return key in self.pending_order_keys

    def lock_order(self, symbol: str, action: str, qty: int, price: float, account_id: Optional[str] = None) -> str:
        """
        Atomically checks and acquires an execution deduplication lock for the order.
        Guarantees intra-process thread safety via self._lock.
        Raises DuplicateOrderLockError if a lock for the same dedup key is already pending.
        Returns an ownership-bound lock token of format '{key}::{owner_token}'.
        Note: For multi-worker deployments, a distributed lock (e.g. Redis) would be required.
        """
        key = self.make_dedup_key(symbol, action, qty, price, account_id=account_id)
        with self._lock:
            if key in self.pending_order_keys:
                raise DuplicateOrderLockError(
                    f"Duplicate order lock rejected: Order '{key}' is already pending execution."
                )
            owner_token = uuid.uuid4().hex
            lock_token = f"{key}::{owner_token}"
            current_t = threading.current_thread()
            self._active_locks[key] = ActiveOrderLock(
                key=key,
                owner_token=owner_token,
                thread=current_t,
                thread_id=threading.get_ident(),
                created_at=datetime.now().timestamp(),
                is_executing=True,
            )
            self.pending_order_keys.add(key)
            return lock_token

    def release_order_lock(self, lock_identifier: str) -> bool:
        """
        Safely releases the pending deduplication lock for the given lock token or key.
        Requires the owner token returned by lock_order() to prevent accidental release
        of another request's active lock.
        Handles None, empty strings, and non-existent keys gracefully without error.
        Returns True if the lock was released, False otherwise.
        """
        if not lock_identifier or not isinstance(lock_identifier, str):
            return False

        with self._lock:
            if "::" in lock_identifier:
                key, token = lock_identifier.rsplit("::", 1)
            else:
                key, token = lock_identifier, None

            lock_info = self._active_locks.get(key)
            if not lock_info:
                # Key is not in active locks; ensure cleaned from pending_order_keys
                self.pending_order_keys.discard(key)
                return False

            # Lock ownership validation:
            # If an owner_token is registered on the active lock, caller must provide matching token.
            # A failed duplicate acquisition or foreign caller with only the bare key cannot release.
            if lock_info.owner_token:
                if token != lock_info.owner_token:
                    logger.warning(
                        f"Lock release rejected for '{key}': owner token mismatch "
                        f"(provided: {token!r}, active: {lock_info.owner_token!r})."
                    )
                    return False

            self._active_locks.pop(key, None)
            self.pending_order_keys.discard(key)
            return True

    def _is_lock_protected(self, lock_info: 'ActiveOrderLock') -> bool:
        """
        Shared predicate: returns True when an ActiveOrderLock must NOT be cleared.

        A lock is protected when any of:
          1. is_executing is True AND the owner thread is alive (or thread ref is None).
          2. explicit_protect is True.

        IMPORTANT: Callers MUST already hold self._lock. This method does NOT
        acquire it to avoid nested acquisition on the non-reentrant threading.Lock.
        """
        if getattr(lock_info, "explicit_protect", False):
            return True
        if lock_info.is_executing:
            is_live_thread = lock_info.thread is None or lock_info.thread.is_alive()
            if is_live_thread:
                return True
        return False

    def clear_pending_locks(self) -> int:
        """
        Safely clears non-executing or orphan pending order locks within self._lock.
        Active execution locks currently held by running threads are protected
        from cancellation regardless of which thread calls this method.
        Returns the number of cancelled locks.
        """
        with self._lock:
            keys_to_clear = []

            for key in list(self.pending_order_keys):
                lock_info = self._active_locks.get(key)
                if lock_info is not None and self._is_lock_protected(lock_info):
                    continue

                keys_to_clear.append(key)

            for key in keys_to_clear:
                self._active_locks.pop(key, None)
                self.pending_order_keys.discard(key)

            return len(keys_to_clear)

    def _cancel_pending_for_kill_switch(self) -> int:
        """
        Cancels pending order locks during Kill Switch activation inside self._lock.
        Active execution locks are protected using the same invariant as
        clear_pending_locks() to prevent duplicate order execution races,
        regardless of which thread calls this method.
        Returns the number of cancelled locks.
        """
        with self._lock:
            keys_to_clear = []
            for key in list(self.pending_order_keys):
                lock_info = self._active_locks.get(key)
                if lock_info is not None and self._is_lock_protected(lock_info):
                    continue
                keys_to_clear.append(key)
            for key in keys_to_clear:
                self._active_locks.pop(key, None)
                self.pending_order_keys.discard(key)
            return len(keys_to_clear)

    def protect_lock(self, key_or_token: str, protect: bool = True):
        """Helper to explicitly mark a lock as protected/executing (e.g. for test simulation)."""
        key = key_or_token.rsplit("::", 1)[0] if "::" in key_or_token else key_or_token
        with self._lock:
            if key in self._active_locks:
                self._active_locks[key].explicit_protect = protect

    @contextmanager
    def order_dispatch_guard(self, lock_token: str):
        """
        Dedicated synchronization gate that serializes live broker order dispatch
        with Kill Switch state transitions.

        Lock Order:
          1. self._dispatch_gate (outer, held across protected yield section)
          2. self._lock (inner, short-lived for state inspection only, released before yield)

        Guarantees:
          - Rejects dispatch if lock_token is missing, invalid, or released.
          - Rejects dispatch if Kill Switch is active.
          - Rejects dispatch if lock owner token does not match.
          - Rejects dispatch if lock is marked non-executing / idle or owner thread is dead.
          - Releases self._lock BEFORE yielding to caller.
          - Holds self._dispatch_gate across the entire caller yield block.
          - Releases self._dispatch_gate reliably on normal completion and all exceptions.
        """
        self._dispatch_gate.acquire()
        try:
            with self._lock:
                if not lock_token or not isinstance(lock_token, str) or "::" not in lock_token:
                    raise OrderDispatchBlockedError(
                        f"Order dispatch blocked: Invalid or malformed lock token ({lock_token!r})."
                    )

                key, token = lock_token.rsplit("::", 1)

                if self.kill_switch:
                    raise OrderDispatchBlockedError(
                        "🔴 Order dispatch blocked: Kill Switch is ACTIVE."
                    )

                lock_info = self._active_locks.get(key)
                if not lock_info or key not in self.pending_order_keys:
                    raise OrderDispatchBlockedError(
                        f"Order dispatch blocked: Deduplication lock '{key}' not found or already released."
                    )

                if lock_info.owner_token != token:
                    raise OrderDispatchBlockedError(
                        f"Order dispatch blocked: Owner token mismatch for lock '{key}'."
                    )

                if not lock_info.is_executing:
                    raise OrderDispatchBlockedError(
                        f"Order dispatch blocked: Lock '{key}' is marked non-executing / idle."
                    )

                if lock_info.thread is not None and not lock_info.thread.is_alive():
                    raise OrderDispatchBlockedError(
                        f"Order dispatch blocked: Owner thread for lock '{key}' has terminated."
                    )

            # self._lock is now released before yielding
            # self._dispatch_gate remains held across the yield section
            yield
        finally:
            self._dispatch_gate.release()

    @contextmanager
    def protective_exit_dispatch_guard(self, lock_token: str, symbol: str, quantity: int, account_id: Optional[str] = None):
        """
        Dedicated dispatch guard for verified risk-reducing protective SELL exits.
        Serializes with Kill Switch transitions via self._dispatch_gate while
        allowing confirmed long-position reductions even when kill_switch is ACTIVE.
        Never disables kill_switch or re-enables auto_trading.
        """
        self._dispatch_gate.acquire()
        try:
            sym_clean = str(symbol or "").strip().upper()
            if not sym_clean or not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
                raise OrderDispatchBlockedError(
                    f"Protective exit dispatch blocked: invalid symbol ({symbol!r}) or quantity ({quantity!r})."
                )

            with self._lock:
                if not lock_token or not isinstance(lock_token, str) or "::" not in lock_token:
                    raise OrderDispatchBlockedError(
                        f"Protective exit dispatch blocked: Invalid or malformed lock token ({lock_token!r})."
                    )

                key, token = lock_token.rsplit("::", 1)
                lock_info = self._active_locks.get(key)
                if not lock_info or key not in self.pending_order_keys:
                    raise OrderDispatchBlockedError(
                        f"Protective exit dispatch blocked: Deduplication lock '{key}' not found or already released."
                    )

                if lock_info.owner_token != token:
                    raise OrderDispatchBlockedError(
                        f"Protective exit dispatch blocked: Owner token mismatch for lock '{key}'."
                    )

                if not lock_info.is_executing:
                    raise OrderDispatchBlockedError(
                        f"Protective exit dispatch blocked: Lock '{key}' is marked non-executing / idle."
                    )

                if lock_info.thread is not None and not lock_info.thread.is_alive():
                    raise OrderDispatchBlockedError(
                        f"Protective exit dispatch blocked: Owner thread for lock '{key}' has terminated."
                    )

                resolved_acc = account_id
                if resolved_acc is None and "|" in key:
                    resolved_acc = key.split("|", 1)[0]
                if resolved_acc is None:
                    resolved_acc = self.resolve_broker_context_account_id()
                if resolved_acc is not None and str(resolved_acc).strip() and str(resolved_acc).strip().upper() != "PRIMARY":
                    acc_positions = self._account_open_positions.get(str(resolved_acc).strip(), {})
                    confirmed_pos = acc_positions.get(sym_clean)
                else:
                    confirmed_pos = self.open_positions.get(sym_clean)
                confirmed_qty = int(confirmed_pos.get("qty", 0)) if confirmed_pos else 0
                if confirmed_qty <= 0 or quantity > confirmed_qty:
                    raise OrderDispatchBlockedError(
                        f"Protective exit dispatch blocked: requested qty {quantity} exceeds confirmed long qty {confirmed_qty} for {sym_clean}."
                    )

            yield
        finally:
            self._dispatch_gate.release()

    def activate_kill_switch(self):
        should_publish = False
        trading_day = None
        episode_num = 0
        with self._dispatch_gate:
            with self._lock:
                self._ensure_current_trading_date_locked()
                was_active = bool(self.kill_switch)
                prev_ep = self._kill_switch_episode
                self.kill_switch = True
                self.auto_trading = False
                if not was_active:
                    self._kill_switch_episode += 1
                persisted_ok = self._persist_daily_state()
                logger.critical("🔴 KILL SWITCH ACTIVATED — All trading halted.")
                if not was_active:
                    if persisted_ok:
                        should_publish = True
                        trading_day = self._today
                        episode_num = self._kill_switch_episode
                    else:
                        self._kill_switch_episode = prev_ep
                if not persisted_ok:
                    self._persistence_fault_unresolved = True
                    self._write_kill_switch_fault_marker(
                        trade_date=self._today,
                        reason="kill_switch_persist_failed",
                    )
        if should_publish and trading_day:
            _publish_risk_alert(
                signal="KILL_SWITCH_ACTIVE",
                symbol="PORTFOLIO",
                event_id=f"risk:KILL_SWITCH_ACTIVE:PORTFOLIO:{trading_day}:ep{episode_num}",
                timestamp=datetime.now(IST_TZ).isoformat(),
            )

    def claim_daily_loss_episode(self, breached: bool, trading_day: Optional[str] = None, account_id: Optional[str] = None) -> Optional[str]:
        """Tracks daily-loss halt episodes under lock and persists state; returns deterministic event_id once per episode."""
        with self._lock:
            if account_id is not None:
                acc = self.validate_canonical_account_id(account_id)
                self._ensure_account_trading_date_locked(acc)
                st = self._get_or_init_account_daily_locked(acc)
                if not breached:
                    if st["daily_loss_halted"]:
                        st["daily_loss_halted"] = False
                        self._persist_account_daily_state(acc)
                    return None
                if st["daily_loss_halted"]:
                    return None
                prev_ep = st["daily_loss_episode"]
                st["daily_loss_halted"] = True
                st["daily_loss_episode"] += 1
                if not self._persist_account_daily_state(acc):
                    st["daily_loss_halted"] = False
                    st["daily_loss_episode"] = prev_ep
                    return None
                day_str = trading_day or st["trade_date"]
                return f"risk:DAILY_LOSS_LIMIT:{acc}:{day_str}:ep{st['daily_loss_episode']}"

            self._ensure_current_trading_date_locked()
            if not breached:
                if self._daily_loss_halted:
                    self._daily_loss_halted = False
                    self._persist_daily_state()
                return None
            if self._daily_loss_halted:
                return None
            prev_ep = self._daily_loss_episode
            self._daily_loss_halted = True
            self._daily_loss_episode += 1
            if not self._persist_daily_state():
                self._daily_loss_halted = False
                self._daily_loss_episode = prev_ep
                return None
            day_str = trading_day or self._today
            return f"risk:DAILY_LOSS_LIMIT:PORTFOLIO:{day_str}:ep{self._daily_loss_episode}"

    def claim_consecutive_loss_episode(self, breached: bool, trading_day: Optional[str] = None, account_id: Optional[str] = None) -> Optional[str]:
        """Tracks consecutive-loss halt episodes under lock and persists state; returns deterministic event_id once per episode."""
        with self._lock:
            if account_id is not None:
                acc = self.validate_canonical_account_id(account_id)
                self._ensure_account_trading_date_locked(acc)
                st = self._get_or_init_account_daily_locked(acc)
                if not breached:
                    if st["consec_loss_halted"]:
                        st["consec_loss_halted"] = False
                        self._persist_account_daily_state(acc)
                    return None
                if st["consec_loss_halted"]:
                    return None
                prev_ep = st["consec_loss_episode"]
                st["consec_loss_halted"] = True
                st["consec_loss_episode"] += 1
                if not self._persist_account_daily_state(acc):
                    st["consec_loss_halted"] = False
                    st["consec_loss_episode"] = prev_ep
                    return None
                day_str = trading_day or st["trade_date"]
                return f"risk:MAX_CONSECUTIVE_LOSSES:{acc}:{day_str}:ep{st['consec_loss_episode']}"

            self._ensure_current_trading_date_locked()
            if not breached:
                if self._consec_loss_halted:
                    self._consec_loss_halted = False
                    self._persist_daily_state()
                return None
            if self._consec_loss_halted:
                return None
            prev_ep = self._consec_loss_episode
            self._consec_loss_halted = True
            self._consec_loss_episode += 1
            if not self._persist_daily_state():
                self._consec_loss_halted = False
                self._consec_loss_episode = prev_ep
                return None
            day_str = trading_day or self._today
            return f"risk:MAX_CONSECUTIVE_LOSSES:PORTFOLIO:{day_str}:ep{self._consec_loss_episode}"

    def deactivate_kill_switch(self):
        with self._dispatch_gate:
            with self._lock:
                if self._persistence_fault_unresolved or self._read_kill_switch_fault_marker() is not None:
                    self.kill_switch = True
                    self.auto_trading = False
                    self._persistence_fault_unresolved = True
                    raise RuntimeError(
                        "Cannot deactivate kill switch while a persistence fault is unresolved; "
                        "reconcile the persisted risk state first."
                    )

                self._ensure_current_trading_date_locked()
                self.kill_switch = False
                self.auto_trading = True
                if not self._persist_daily_state():
                    self.kill_switch = True
                    self.auto_trading = False
                    self._persistence_fault_unresolved = True
                    self._write_kill_switch_fault_marker(
                        trade_date=self._today,
                        reason="kill_switch_deactivate_persist_failed",
                    )
                    raise RuntimeError("Cannot deactivate kill switch: primary daily_state persistence failed.")

                if not self._clear_kill_switch_fault_marker():
                    self.kill_switch = True
                    self.auto_trading = False
                    self._persistence_fault_unresolved = True
                    self._persist_daily_state()
                    self._write_kill_switch_fault_marker(
                        trade_date=self._today,
                        reason="kill_switch_fault_marker_clear_failed",
                    )
                    raise RuntimeError("Cannot deactivate kill switch: persistence fault marker could not be cleared.")

                self._persistence_fault_unresolved = False
                logger.info("🟢 Kill switch deactivated. Auto trading re-enabled.")

    def reconcile_kill_switch_persistence_fault(self) -> bool:
        """
        Reloads the complete persisted risk snapshot, persists a protective kill-switch
        state, and clears the independent fault marker only after every step succeeds.
        """
        with self._dispatch_gate:
            with self._lock:
                self._persistence_fault_unresolved = True
                self.kill_switch = True
                self.auto_trading = False
                try:
                    self._ensure_current_trading_date_locked()
                except Exception as e:
                    logger.critical(
                        f"Cannot reconcile risk state after trading-date check failed ({type(e).__name__})."
                    )
                    self._write_kill_switch_fault_marker(
                        trade_date=self._today,
                        reason="risk_state_reconcile_date_check_failed",
                    )
                    return False

                if not self._load_today_from_db():
                    self.kill_switch = True
                    self.auto_trading = False
                    self._persistence_fault_unresolved = True
                    return False

                # The reload may contain a previously persisted non-halted state. Reassert
                # and persist the global protection before allowing the marker to be removed.
                self.kill_switch = True
                self.auto_trading = False
                if not self._persist_daily_state():
                    self._persistence_fault_unresolved = True
                    self._write_kill_switch_fault_marker(
                        trade_date=self._today,
                        reason="risk_state_reconcile_persist_failed",
                    )
                    return False

                if not self._clear_kill_switch_fault_marker():
                    self._persistence_fault_unresolved = True
                    self.kill_switch = True
                    self.auto_trading = False
                    logger.critical("Risk-state reconciliation persisted, but the independent fault marker remains.")
                    return False

                self._persistence_fault_unresolved = False
                logger.info("Reconciled kill-switch persistence fault; full risk state reloaded and kill switch remains active.")
                return True

    def disable_auto_trading(self):
        with self._lock:
            self._ensure_current_trading_date_locked()
            self.auto_trading = False
            self._persist_daily_state()

    def enable_auto_trading(self):
        with self._lock:
            self._ensure_current_trading_date_locked()
            if self._persistence_fault_unresolved or self.kill_switch:
                self.auto_trading = False
                raise RuntimeError("Cannot enable auto trading while kill switch or persistence fault is active.")
            self.auto_trading = True
            self._persist_daily_state()

    @property
    def open_trade_count(self) -> int:
        return len(self.open_positions)

    @property
    def total_open_exposure(self) -> float:
        return sum(
            p.get("entry_price", 0.0) * p.get("qty", 0)
            for p in self.open_positions.values()
        )

    def sector_exposure(self, sector: str, account_id: Optional[str] = None) -> float:
        if not sector:
            return 0.0
        sec_upper = str(sector).strip().upper()
        positions = (
            self._account_open_positions.get(account_id, {})
            if account_id is not None
            else self.open_positions
        )
        return sum(
            p.get("entry_price", 0.0) * p.get("qty", 0)
            for p in positions.values()
            if (p.get("sector") or "").strip().upper() == sec_upper
        )

    def get_account_open_positions(self, account_id: str) -> Dict[str, Dict[str, Any]]:
        acc = self.validate_canonical_account_id(account_id)
        with self._lock:
            return dict(self._account_open_positions.get(acc, {}))

    def get_snapshot(self, account_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            if account_id is not None:
                acc = self.validate_canonical_account_id(account_id)
                self._ensure_account_trading_date_locked(acc)
                st = self._get_or_init_account_daily_locked(acc)
                acc_pos = dict(self._account_open_positions.get(acc, {}))
                acc_exposure = sum(
                    p.get("entry_price", 0.0) * p.get("qty", 0)
                    for p in acc_pos.values()
                )
                return {
                    "account_id": acc,
                    "trade_date": st["trade_date"],
                    "daily_realized_pnl": round(st["daily_realized_pnl"], 2),
                    "orders_today": st["orders_today"],
                    "consecutive_losses": st["consecutive_losses"],
                    "open_trade_count": len(acc_pos),
                    "total_open_exposure": round(acc_exposure, 2),
                    "kill_switch": self.kill_switch or st["kill_switch"],
                    "auto_trading": self.auto_trading and st["auto_trading"],
                    "open_positions": acc_pos,
                }
            self._ensure_current_trading_date_locked()
            return {
                "trade_date":           self._today,
                "daily_realized_pnl":   round(self.daily_realized_pnl, 2),
                "orders_today":         self.orders_today,
                "consecutive_losses":   self.consecutive_losses,
                "open_trade_count":     self.open_trade_count,
                "total_open_exposure":  round(self.total_open_exposure, 2),
                "kill_switch":          self.kill_switch,
                "auto_trading":         self.auto_trading,
                "open_positions":       dict(self.open_positions),
            }

    # ── Durable Pending Order API ────────────────────────────────────────────

    def reserve_order_intent(
        self,
        symbol: str,
        action: str,
        quantity: int,
        price: float,
        order_type: str = "MARKET",
        product: str = "I",
        trigger_price: float = 0.0,
        exchange: str = "NSE",
        account_id: str = "PRIMARY",
        order_intent_id: Optional[str] = None,
        stop_loss: Optional[float] = None,
        sector: Optional[str] = None,
    ) -> str:
        """
        Atomically checks risk limits and reserves a durable order intent before broker dispatch.
        Guarantees process-safe and thread-safe reservation using SQLite BEGIN IMMEDIATE and
        partial unique index constraints.

        Raises DuplicatePendingOrderError or InsufficientPositionError if reservation fails.
        Returns the confirmed order_intent_id.
        """
        if not symbol or not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("Invalid symbol for order intent reservation.")

        sym_clean = symbol.strip().upper()
        act_clean = str(action or "").strip().upper()
        if act_clean not in ("BUY", "SELL"):
            raise ValueError(f"Invalid order action '{action}'. Must be 'BUY' or 'SELL'.")

        if quantity is None or not isinstance(quantity, int) or quantity <= 0:
            raise ValueError(f"Invalid quantity {quantity}. Must be an integer greater than zero.")

        ot_clean = str(order_type or "MARKET").strip().upper()
        prod_clean = str(product or "I").strip().upper()
        exch_clean = str(exchange or "NSE").strip().upper()
        acc_clean = str(account_id or "PRIMARY").strip()

        req_price = 0.0 if ot_clean == "MARKET" else float(price or 0.0)
        trig_price = float(trigger_price or 0.0)

        # Validate optional risk metadata (stop_loss, sector)
        validated_sl: Optional[float] = None
        if stop_loss is not None:
            if isinstance(stop_loss, bool):
                raise ValueError(f"Invalid stop_loss {stop_loss!r}: boolean values are not permitted.")
            try:
                sl_val = float(stop_loss)
            except (ValueError, TypeError):
                raise ValueError(f"Invalid stop_loss {stop_loss!r}: must be a numeric value.")
            if math.isnan(sl_val) or math.isinf(sl_val) or sl_val < 0:
                raise ValueError(f"Invalid stop_loss {stop_loss!r}: must be finite and non-negative.")
            validated_sl = float(round(sl_val, 4))

        validated_sector: Optional[str] = None
        if sector is not None:
            if not isinstance(sector, str) or not sector.strip():
                raise ValueError(f"Invalid sector {sector!r}: must be a non-empty string.")
            validated_sector = str(sector).strip().upper()

        if not order_intent_id:
            intent_id = f"INT-{uuid.uuid4().hex[:12].upper()}"
        else:
            intent_id = str(order_intent_id).strip()

        now_iso = datetime.now().isoformat()

        conn = self._get_connection(timeout=10.0)
        conn.isolation_level = None  # Autocommit mode to allow explicit transaction control
        c = conn.cursor()

        try:
            c.execute("BEGIN IMMEDIATE")

            is_canonical_acc = acc_clean.upper() != "PRIMARY"

            if act_clean == "BUY":
                # 1. Check confirmed open position in SQLite and in-memory cache
                if is_canonical_acc:
                    c.execute(
                        "SELECT qty FROM account_open_positions WHERE account_id = ? AND symbol = ?",
                        (acc_clean, sym_clean),
                    )
                    pos_row = c.fetchone()
                    db_pos_qty = int(pos_row[0]) if (pos_row and pos_row[0]) else 0
                    with self._lock:
                        mem_pos = self._account_open_positions.get(acc_clean, {}).get(sym_clean)
                        mem_pos_qty = int(mem_pos.get("qty", 0)) if mem_pos else 0
                else:
                    c.execute("SELECT qty FROM open_positions WHERE symbol = ?", (sym_clean,))
                    pos_row = c.fetchone()
                    db_pos_qty = int(pos_row[0]) if (pos_row and pos_row[0]) else 0
                    with self._lock:
                        mem_pos = self.open_positions.get(sym_clean)
                        mem_pos_qty = int(mem_pos.get("qty", 0)) if mem_pos else 0

                if db_pos_qty > 0 or mem_pos_qty > 0:
                    c.execute("ROLLBACK")
                    qty_held = max(db_pos_qty, mem_pos_qty)
                    raise DuplicatePendingOrderError(
                        f"Cannot reserve BUY intent for {sym_clean}: Confirmed open position already exists ({qty_held} shares)."
                    )

                # 2. Check existing active pending BUY orders in pending_orders
                active_placeholders = ",".join(f"'{s}'" for s in ACTIVE_PENDING_STATES)
                c.execute(f"""
                    SELECT order_intent_id, order_no, status, remaining_qty 
                    FROM pending_orders
                    WHERE account_id = ? AND symbol = ? AND action = 'BUY'
                      AND status IN ({active_placeholders})
                """, (acc_clean, sym_clean))
                active_buy = c.fetchone()
                if active_buy:
                    c.execute("ROLLBACK")
                    existing_id = active_buy[1] or active_buy[0]
                    existing_st = active_buy[2]
                    raise DuplicatePendingOrderError(
                        f"Cannot reserve BUY intent for {sym_clean}: Active pending BUY order already exists "
                        f"(id={existing_id}, status={existing_st})."
                    )

            elif act_clean == "SELL":
                # 1. Check confirmed position quantity
                if is_canonical_acc:
                    c.execute(
                        "SELECT qty FROM account_open_positions WHERE account_id = ? AND symbol = ?",
                        (acc_clean, sym_clean),
                    )
                    pos_row = c.fetchone()
                    db_pos_qty = int(pos_row[0]) if (pos_row and pos_row[0]) else 0
                    with self._lock:
                        mem_pos = self._account_open_positions.get(acc_clean, {}).get(sym_clean)
                        mem_pos_qty = int(mem_pos.get("qty", 0)) if mem_pos else 0
                else:
                    c.execute("SELECT qty FROM open_positions WHERE symbol = ?", (sym_clean,))
                    pos_row = c.fetchone()
                    db_pos_qty = int(pos_row[0]) if (pos_row and pos_row[0]) else 0
                    with self._lock:
                        mem_pos = self.open_positions.get(sym_clean)
                        mem_pos_qty = int(mem_pos.get("qty", 0)) if mem_pos else 0

                confirmed_qty = max(db_pos_qty, mem_pos_qty)

                if confirmed_qty <= 0:
                    # Check if there is an unfilled active BUY
                    active_placeholders = ",".join(f"'{s}'" for s in ACTIVE_PENDING_STATES)
                    c.execute(f"""
                        SELECT order_intent_id, order_no, status 
                        FROM pending_orders
                        WHERE account_id = ? AND symbol = ? AND action = 'BUY'
                          AND status IN ({active_placeholders})
                    """, (acc_clean, sym_clean))
                    pending_buy = c.fetchone()
                    c.execute("ROLLBACK")
                    if pending_buy:
                        p_id = pending_buy[1] or pending_buy[0]
                        raise InsufficientPositionError(
                            f"Cannot reserve SELL intent for {sym_clean}: BUY order ({p_id}) is still pending execution. "
                            f"Cancel the pending BUY order instead."
                        )
                    else:
                        raise InsufficientPositionError(
                            f"Cannot reserve SELL intent for {sym_clean}: No confirmed position exists to sell."
                        )

                # 2. Check remaining quantities reserved in active pending SELL orders
                active_placeholders = ",".join(f"'{s}'" for s in ACTIVE_PENDING_STATES)
                c.execute(f"""
                    SELECT COALESCE(SUM(remaining_qty), 0)
                    FROM pending_orders
                    WHERE account_id = ? AND symbol = ? AND action = 'SELL'
                      AND status IN ({active_placeholders})
                """, (acc_clean, sym_clean))
                reserved_row = c.fetchone()
                reserved_sell_qty = int(reserved_row[0]) if reserved_row else 0

                available_qty = confirmed_qty - reserved_sell_qty
                if quantity > available_qty:
                    c.execute("ROLLBACK")
                    raise InsufficientPositionError(
                        f"Cannot reserve SELL intent for {sym_clean}: Requested quantity {quantity} exceeds available quantity "
                        f"{available_qty} ({confirmed_qty} confirmed held - {reserved_sell_qty} already reserved in pending sells)."
                    )

            # Insert reservation row in PREPARED state
            c.execute("""
                INSERT INTO pending_orders (
                    order_intent_id, order_no, account_id, symbol, exchange, product,
                    action, order_type, requested_qty, filled_qty, remaining_qty,
                    requested_price, avg_fill_price, trigger_price, status,
                    reconciliation_state, error_message, created_at, updated_at,
                    stop_loss, sector
                ) VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, NULL, ?, 'PREPARED', 'SYNCHRONIZED', NULL, ?, ?, ?, ?)
            """, (
                intent_id, acc_clean, sym_clean, exch_clean, prod_clean,
                act_clean, ot_clean, quantity, quantity, req_price,
                trig_price, now_iso, now_iso, validated_sl, validated_sector
            ))

            c.execute("COMMIT")
            return intent_id

        except sqlite3.IntegrityError as ie:
            try:
                c.execute("ROLLBACK")
            except Exception:
                pass
            raise DuplicatePendingOrderError(
                f"Database constraint prevented reservation for {sym_clean} ({act_clean}): {ie}"
            ) from ie
        except Exception:
            try:
                c.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def confirm_order_submitted(self, order_intent_id: str, order_no: str) -> bool:
        """
        Updates a PREPARED or SUBMITTING intent to SUBMITTED after broker returns an order_no.
        Associates the broker order_no with the client order_intent_id atomically.
        """
        if not order_intent_id or not order_no:
            return False

        now_iso = datetime.now().isoformat()
        conn = self._get_connection(timeout=10.0)
        conn.isolation_level = None
        c = conn.cursor()
        try:
            c.execute("BEGIN IMMEDIATE")
            c.execute("""
                UPDATE pending_orders
                SET order_no = ?, status = 'SUBMITTED', updated_at = ?
                WHERE order_intent_id = ?
            """, (str(order_no).strip(), now_iso, str(order_intent_id).strip()))
            rows = c.rowcount
            c.execute("COMMIT")
            return rows > 0
        except Exception as e:
            try:
                c.execute("ROLLBACK")
            except Exception:
                pass
            logger.error(f"Failed to confirm order submission for intent {order_intent_id}: {e}")
            return False
        finally:
            conn.close()

    def get_pending_order(self, identifier: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves a pending order record by either order_intent_id or broker order_no.
        Returns a dictionary or None if not found.
        """
        if not identifier or not isinstance(identifier, str):
            return None
        clean_id = identifier.strip()
        conn = self._get_connection(timeout=5.0)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        try:
            c.execute("""
                SELECT * FROM pending_orders
                WHERE order_intent_id = ? OR order_no = ?
            """, (clean_id, clean_id))
            row = c.fetchone()
            return dict(row) if row else None
        except Exception as e:
            logger.error(f"Error fetching pending order '{identifier}': {e}")
            return None
        finally:
            conn.close()

    def get_active_pending_orders(
        self,
        symbol: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Returns all orders currently in an active lifecycle state.
        Optionally filters by symbol and/or account_id.
        """
        conn = self._get_connection(timeout=5.0)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        active_placeholders = ",".join(f"'{s}'" for s in ACTIVE_PENDING_STATES)
        try:
            clauses = [f"status IN ({active_placeholders})"]
            params: List[Any] = []
            if symbol and isinstance(symbol, str) and symbol.strip():
                clauses.append("symbol = ?")
                params.append(symbol.strip().upper())
            if account_id and isinstance(account_id, str) and account_id.strip():
                clauses.append("account_id = ?")
                params.append(account_id.strip())
            where_sql = " AND ".join(clauses)
            c.execute(f"""
                SELECT * FROM pending_orders
                WHERE {where_sql}
                ORDER BY created_at ASC
            """, tuple(params))
            rows = c.fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"Error querying active pending orders: {e}")
            return []
        finally:
            conn.close()

    def get_active_pending_order_for_symbol(
        self,
        symbol: str,
        action: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Returns the first active pending order for the symbol (and optional action/account_id), or None.
        """
        if not symbol or not isinstance(symbol, str) or not symbol.strip():
            return None
        sym_clean = symbol.strip().upper()
        conn = self._get_connection(timeout=5.0)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        active_placeholders = ",".join(f"'{s}'" for s in ACTIVE_PENDING_STATES)
        try:
            clauses = ["symbol = ?", f"status IN ({active_placeholders})"]
            params: List[Any] = [sym_clean]
            if action and isinstance(action, str) and action.strip():
                clauses.append("action = ?")
                params.append(action.strip().upper())
            if account_id and isinstance(account_id, str) and account_id.strip():
                clauses.append("account_id = ?")
                params.append(account_id.strip())
            where_sql = " AND ".join(clauses)
            c.execute(f"""
                SELECT * FROM pending_orders
                WHERE {where_sql}
                ORDER BY created_at ASC
                LIMIT 1
            """, tuple(params))
            row = c.fetchone()
            return dict(row) if row else None
        except Exception as e:
            logger.error(f"Error querying active pending order for symbol '{symbol}': {e}")
            return None
        finally:
            conn.close()

    def update_pending_order_status(
        self,
        identifier: str,
        status: str,
        filled_qty: Optional[int] = None,
        remaining_qty: Optional[int] = None,
        avg_fill_price: Optional[float] = None,
        error_message: Optional[str] = None,
        reconciliation_state: Optional[str] = None,
    ) -> bool:
        """
        Atomically updates the lifecycle status and execution telemetry of a pending order.
        Never deletes rows, preserving permanent audit evidence.
        """
        if not identifier or not status:
            return False

        clean_id = str(identifier).strip()
        st_clean = str(status).strip().upper()
        now_iso = datetime.now().isoformat()

        updates = ["status = ?", "updated_at = ?"]
        params: List[Any] = [st_clean, now_iso]

        if filled_qty is not None:
            updates.append("filled_qty = ?")
            params.append(int(filled_qty))
        if remaining_qty is not None:
            updates.append("remaining_qty = ?")
            params.append(int(remaining_qty))
        if avg_fill_price is not None:
            updates.append("avg_fill_price = ?")
            params.append(float(avg_fill_price))
        if error_message is not None:
            updates.append("error_message = ?")
            params.append(str(error_message))
        if reconciliation_state is not None:
            updates.append("reconciliation_state = ?")
            params.append(str(reconciliation_state))

        params.extend([clean_id, clean_id])
        sql = f"""
            UPDATE pending_orders
            SET {', '.join(updates)}
            WHERE order_intent_id = ? OR order_no = ?
        """

        conn = self._get_connection(timeout=10.0)
        conn.isolation_level = None
        c = conn.cursor()
        try:
            c.execute("BEGIN IMMEDIATE")
            c.execute(sql, params)
            rows = c.rowcount
            c.execute("COMMIT")
            return rows > 0
        except Exception as e:
            try:
                c.execute("ROLLBACK")
            except Exception:
                pass
            logger.error(f"Failed to update pending order '{identifier}' status to '{status}': {e}")
            return False
        finally:
            conn.close()

    def record_fill(
        self,
        order_identifier: str,
        cumulative_filled_qty: Optional[Union[int, Dict[str, Any]]] = None,
        cumulative_avg_price: Optional[float] = None,
        observed_at: Optional[str] = None,
        order_no: Optional[str] = None,
        snapshot: Optional[Dict[str, Any]] = None,
        raw_status: Optional[str] = None,
        broker_client_id: Optional[str] = None,
        identity_verified: bool = False,
        identity_evidence_source: Optional[str] = None,
    ) -> FillRecordResult:
        """
        Atomically records cumulative-snapshot execution evidence into the immutable order_fills table
        and updates cumulative pending order telemetry.

        Guarantees:
          - Does NOT create or modify open positions or P&L (Step 1D-R3B3.3 boundary).
          - Uses pending_orders as the authoritative source of symbol, action, exchange, etc.
          - Calculates incremental fill quantity (delta_qty) and effective fill price via Decimal arithmetic.
          - Idempotent against duplicate snapshots (no-op).
          - Safely flags reconciliation discrepancies without mutating valid data on out-of-order,
            overselling, impossible value, or NaN/Inf execution prices.
          - Atomically persists optional broker identity evidence with each new fill row.
          - Legacy callers remain unverified by default; this method does not verify broker sessions.
          - Atomic execution in a single SQLite BEGIN IMMEDIATE transaction.
        """
        # Validate identity metadata before opening a database connection or beginning
        # any transaction. False is deliberately strict: integers such as 0/1 are not
        # accepted as booleans.
        if type(identity_verified) is not bool:
            return FillRecordResult(
                success=False,
                status="REJECTED",
                discrepancy_reason="identity_verified must be a bool value.",
                order_intent_id=str(order_identifier).strip() if order_identifier else None,
            )

        allowed_identity_source = "PAYTM_API_ORDER_BOOK"
        validated_broker_client_id = None
        validated_identity_source = None

        if broker_client_id is not None:
            if not isinstance(broker_client_id, str) or not broker_client_id.strip():
                return FillRecordResult(
                    success=False,
                    status="REJECTED",
                    discrepancy_reason="broker_client_id must be a non-empty string when supplied.",
                    order_intent_id=str(order_identifier).strip() if order_identifier else None,
                )
            # Preserve the broker-supplied value exactly; validation does not translate
            # it into the local PRIMARY account label or normalize its identity.
            validated_broker_client_id = broker_client_id

        if identity_evidence_source is not None:
            if not isinstance(identity_evidence_source, str) or not identity_evidence_source.strip():
                return FillRecordResult(
                    success=False,
                    status="REJECTED",
                    discrepancy_reason="identity_evidence_source must be a non-empty string when supplied.",
                    order_intent_id=str(order_identifier).strip() if order_identifier else None,
                )
            if identity_evidence_source != allowed_identity_source:
                return FillRecordResult(
                    success=False,
                    status="REJECTED",
                    discrepancy_reason=(
                        f"Unsupported identity_evidence_source '{identity_evidence_source}'. "
                        f"Only '{allowed_identity_source}' is supported."
                    ),
                    order_intent_id=str(order_identifier).strip() if order_identifier else None,
                )
            validated_identity_source = identity_evidence_source

        if identity_verified:
            if validated_broker_client_id is None:
                return FillRecordResult(
                    success=False,
                    status="REJECTED",
                    discrepancy_reason="Verified identity requires a non-empty broker_client_id.",
                    order_intent_id=str(order_identifier).strip() if order_identifier else None,
                )
            if validated_identity_source != allowed_identity_source:
                return FillRecordResult(
                    success=False,
                    status="REJECTED",
                    discrepancy_reason=(
                        "Verified identity requires identity_evidence_source="
                        "'PAYTM_API_ORDER_BOOK'."
                    ),
                    order_intent_id=str(order_identifier).strip() if order_identifier else None,
                )
        elif validated_identity_source is not None and validated_broker_client_id is None:
            return FillRecordResult(
                success=False,
                status="REJECTED",
                discrepancy_reason="identity_evidence_source cannot be stored without broker_client_id.",
                order_intent_id=str(order_identifier).strip() if order_identifier else None,
            )

        identity_verified_db = 1 if identity_verified else 0

        if not order_identifier or not str(order_identifier).strip():
            return FillRecordResult(
                success=False,
                status="REJECTED",
                discrepancy_reason="Missing order identifier.",
            )

        clean_id = str(order_identifier).strip()

        # Handle snapshot passed as second positional argument
        if isinstance(cumulative_filled_qty, dict):
            if snapshot is None:
                snapshot = cumulative_filled_qty
            cumulative_filled_qty = None

        if snapshot and isinstance(snapshot, dict):
            if cumulative_filled_qty is None:
                for k in ("filled_qty", "traded_qty", "cumulative_filled_qty", "filled_quantity", "cum_qty"):
                    if k in snapshot and snapshot[k] is not None:
                        cumulative_filled_qty = snapshot[k]
                        break
            if cumulative_avg_price is None:
                for k in ("avg_traded_price", "avg_fill_price", "avg_price", "cumulative_avg_price", "average_price", "cum_avg_price"):
                    if k in snapshot and snapshot[k] is not None:
                        cumulative_avg_price = snapshot[k]
                        break
            if not order_no:
                for k in ("order_no", "order_id", "broker_order_id"):
                    if k in snapshot and snapshot[k]:
                        order_no = str(snapshot[k]).strip()
                        break
            if not observed_at:
                for k in ("observed_at", "timestamp", "order_time", "updated_at"):
                    if k in snapshot and snapshot[k]:
                        observed_at = str(snapshot[k]).strip()
                        break
            if not raw_status:
                for k in ("status", "display_status", "order_status"):
                    if k in snapshot and snapshot[k]:
                        raw_status = str(snapshot[k]).strip()
                        break

        if cumulative_filled_qty is None or cumulative_avg_price is None:
            return FillRecordResult(
                success=False,
                status="REJECTED",
                discrepancy_reason="Missing cumulative filled quantity or average traded price.",
                order_intent_id=clean_id,
            )

        try:
            new_cum_qty = int(cumulative_filled_qty)
            new_cum_price = float(cumulative_avg_price)
        except (ValueError, TypeError) as ex:
            return FillRecordResult(
                success=False,
                status="REJECTED",
                discrepancy_reason=f"Non-numeric cumulative fill parameters: {ex}",
                order_intent_id=clean_id,
            )

        if new_cum_qty < 0 or math.isnan(new_cum_price) or math.isinf(new_cum_price) or new_cum_price < 0:
            return FillRecordResult(
                success=False,
                status="REJECTED",
                discrepancy_reason="Invalid price or quantity (negative, NaN, or Inf).",
                order_intent_id=clean_id,
            )

        now_iso = datetime.now().isoformat()
        observed_iso = str(observed_at).strip() if observed_at else now_iso

        conn = self._get_connection(timeout=10.0)
        conn.isolation_level = None  # Explicit transaction control
        c = conn.cursor()

        try:
            c.execute("BEGIN IMMEDIATE")

            # 1. Locate the correct pending order
            c.execute("""
                SELECT order_intent_id, order_no, account_id, symbol, exchange, product,
                       action, order_type, requested_qty, filled_qty, remaining_qty,
                       requested_price, avg_fill_price, status, reconciliation_state
                FROM pending_orders
                WHERE order_intent_id = ? OR order_no = ?
            """, (clean_id, clean_id))
            row = c.fetchone()

            if not row:
                c.execute("ROLLBACK")
                return FillRecordResult(
                    success=False,
                    status="NOT_FOUND",
                    discrepancy_reason=f"Pending order not found for identifier '{clean_id}'.",
                )

            db_intent_id = row[0]
            db_order_no = row[1]
            db_acc_id = row[2] or "PRIMARY"
            db_symbol = row[3]
            db_exchange = row[4] or "NSE"
            db_product = row[5] or "I"
            db_action = row[6]
            db_order_type = row[7]
            db_req_qty = int(row[8])
            db_filled_qty = int(row[9] or 0)
            db_rem_qty = int(row[10] if row[10] is not None else (db_req_qty - db_filled_qty))
            db_req_price = float(row[11] or 0.0)
            db_avg_price = float(row[12] or 0.0) if row[12] is not None else 0.0
            db_status = row[13]
            db_recon_state = row[14]

            # 2. Verify broker order identity
            effective_order_no = (order_no or db_order_no or "").strip()
            if db_order_no and order_no and str(order_no).strip() != db_order_no:
                c.execute("ROLLBACK")
                return FillRecordResult(
                    success=False,
                    status="DISCREPANCY",
                    discrepancy_reason=f"Broker order_no mismatch: expected '{db_order_no}', got '{order_no}'.",
                    order_intent_id=db_intent_id,
                    order_no=str(order_no).strip(),
                )

            if not effective_order_no:
                effective_order_no = db_intent_id

            # 3. Check overfill discrepancy: cumulative qty > requested qty
            if new_cum_qty > db_req_qty:
                c.execute("""
                    UPDATE pending_orders
                    SET reconciliation_state = 'DISCREPANCY',
                        error_message = ?,
                        updated_at = ?
                    WHERE order_intent_id = ?
                """, (f"Discrepancy: Snapshot cumulative quantity ({new_cum_qty}) exceeds requested quantity ({db_req_qty})",
                      now_iso, db_intent_id))
                c.execute("COMMIT")
                return FillRecordResult(
                    success=False,
                    status="DISCREPANCY",
                    discrepancy_reason=f"Cumulative filled quantity {new_cum_qty} exceeds requested quantity {db_req_qty}.",
                    cumulative_filled_qty=db_filled_qty,
                    cumulative_avg_price=db_avg_price,
                    order_intent_id=db_intent_id,
                    order_no=effective_order_no,
                )

            # 4. Check lower cumulative quantity discrepancy
            if new_cum_qty < db_filled_qty:
                c.execute("""
                    UPDATE pending_orders
                    SET reconciliation_state = 'DISCREPANCY',
                        error_message = ?,
                        updated_at = ?
                    WHERE order_intent_id = ?
                """, (f"Discrepancy: Snapshot cumulative quantity ({new_cum_qty}) is less than recorded filled quantity ({db_filled_qty})",
                      now_iso, db_intent_id))
                c.execute("COMMIT")
                return FillRecordResult(
                    success=False,
                    status="DISCREPANCY",
                    discrepancy_reason=f"Cumulative filled quantity {new_cum_qty} is less than recorded filled quantity {db_filled_qty}.",
                    cumulative_filled_qty=db_filled_qty,
                    cumulative_avg_price=db_avg_price,
                    order_intent_id=db_intent_id,
                    order_no=effective_order_no,
                )

            # 5. Check duplicate snapshot or price change with same quantity
            if new_cum_qty == db_filled_qty:
                if abs(new_cum_price - db_avg_price) < 1e-5:
                    c.execute("ROLLBACK")
                    return FillRecordResult(
                        success=True,
                        status="DUPLICATE",
                        delta_qty=0,
                        effective_fill_price=db_avg_price,
                        cumulative_filled_qty=db_filled_qty,
                        cumulative_avg_price=db_avg_price,
                        order_intent_id=db_intent_id,
                        order_no=effective_order_no,
                    )
                else:
                    # Same quantity but changed average price: flag discrepancy
                    c.execute("""
                        UPDATE pending_orders
                        SET reconciliation_state = 'DISCREPANCY',
                            error_message = ?,
                            updated_at = ?
                        WHERE order_intent_id = ?
                    """, (f"Discrepancy: Snapshot average price ({new_cum_price}) changed from recorded ({db_avg_price}) without quantity change",
                          now_iso, db_intent_id))
                    c.execute("COMMIT")
                    return FillRecordResult(
                        success=False,
                        status="DISCREPANCY",
                        discrepancy_reason=f"Average traded price changed from {db_avg_price} to {new_cum_price} for same quantity {new_cum_qty}.",
                        cumulative_filled_qty=db_filled_qty,
                        cumulative_avg_price=db_avg_price,
                        order_intent_id=db_intent_id,
                        order_no=effective_order_no,
                    )

            # 6. Positive Delta Fill Calculation
            d_new_qty = Decimal(str(new_cum_qty))
            d_new_price = Decimal(str(new_cum_price))
            d_prev_qty = Decimal(str(db_filled_qty))
            d_prev_price = Decimal(str(db_avg_price))

            d_prev_val = d_prev_qty * d_prev_price
            d_new_val = d_new_qty * d_new_price
            d_delta_qty = d_new_qty - d_prev_qty
            d_delta_val = d_new_val - d_prev_val

            if d_delta_val <= Decimal("0"):
                c.execute("""
                    UPDATE pending_orders
                    SET reconciliation_state = 'DISCREPANCY',
                        error_message = ?,
                        updated_at = ?
                    WHERE order_intent_id = ?
                """, (f"Discrepancy: Non-positive incremental fill value ({d_delta_val}) for positive delta quantity ({d_delta_qty})",
                      now_iso, db_intent_id))
                c.execute("COMMIT")
                return FillRecordResult(
                    success=False,
                    status="DISCREPANCY",
                    discrepancy_reason=f"Calculated incremental fill value {d_delta_val} is non-positive for positive quantity delta {d_delta_qty}.",
                    cumulative_filled_qty=db_filled_qty,
                    cumulative_avg_price=db_avg_price,
                    order_intent_id=db_intent_id,
                    order_no=effective_order_no,
                )

            d_eff_price = d_delta_val / d_delta_qty
            eff_price = float(round(d_eff_price, 4))

            if eff_price <= 0 or math.isnan(eff_price) or math.isinf(eff_price):
                c.execute("ROLLBACK")
                return FillRecordResult(
                    success=False,
                    status="REJECTED",
                    discrepancy_reason="Calculated effective fill price is invalid or non-positive.",
                    order_intent_id=db_intent_id,
                    order_no=effective_order_no,
                )

            # 7. Deterministic Fill Identity & Idempotency check
            fill_id = f"FILL-{effective_order_no}-{new_cum_qty}"
            c.execute("SELECT fill_id FROM order_fills WHERE fill_id = ?", (fill_id,))
            existing_fill = c.fetchone()
            if existing_fill:
                c.execute("ROLLBACK")
                return FillRecordResult(
                    success=True,
                    status="DUPLICATE",
                    fill_id=fill_id,
                    delta_qty=0,
                    effective_fill_price=eff_price,
                    cumulative_filled_qty=db_filled_qty,
                    cumulative_avg_price=db_avg_price,
                    order_intent_id=db_intent_id,
                    order_no=effective_order_no,
                )

            # 8. Insert Immutable Fill Evidence
            c.execute("""
                INSERT INTO order_fills (
                    fill_id, order_intent_id, order_no, account_id, symbol, action,
                    exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                    delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                    previous_cumulative_value, cumulative_value, delta_value,
                    effective_fill_price, observed_at, created_at,
                    broker_client_id, identity_verified, identity_evidence_source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                fill_id,
                db_intent_id,
                effective_order_no,
                db_acc_id,
                db_symbol,
                db_action,
                db_exchange,
                db_product,
                db_filled_qty,
                new_cum_qty,
                int(d_delta_qty),
                float(round(d_prev_price, 4)),
                float(round(d_new_price, 4)),
                float(round(d_prev_val, 4)),
                float(round(d_new_val, 4)),
                float(round(d_delta_val, 4)),
                eff_price,
                observed_iso,
                now_iso,
                validated_broker_client_id,
                identity_verified_db,
                validated_identity_source,
            ))

            # 9. Update Pending Order Telemetry Atomically
            new_remaining_qty = max(0, db_req_qty - new_cum_qty)
            if db_status in TERMINAL_PENDING_STATES and db_status != "FILLED":
                next_status = db_status
            elif new_remaining_qty == 0:
                next_status = "FILLED"
            else:
                next_status = "PARTIALLY_FILLED"

            c.execute("""
                UPDATE pending_orders
                SET order_no = COALESCE(order_no, ?),
                    filled_qty = ?,
                    remaining_qty = ?,
                    avg_fill_price = ?,
                    status = ?,
                    reconciliation_state = 'SYNCHRONIZED',
                    updated_at = ?
                WHERE order_intent_id = ?
            """, (
                effective_order_no,
                new_cum_qty,
                new_remaining_qty,
                float(round(d_new_price, 4)),
                next_status,
                now_iso,
                db_intent_id,
            ))

            c.execute("COMMIT")

            return FillRecordResult(
                success=True,
                status="RECORDED",
                fill_id=fill_id,
                delta_qty=int(d_delta_qty),
                effective_fill_price=eff_price,
                cumulative_filled_qty=new_cum_qty,
                cumulative_avg_price=float(round(d_new_price, 4)),
                order_intent_id=db_intent_id,
                order_no=effective_order_no,
            )

        except sqlite3.IntegrityError as ie:
            try:
                c.execute("ROLLBACK")
            except Exception:
                pass
            return FillRecordResult(
                success=False,
                status="DISCREPANCY",
                discrepancy_reason=f"Database constraint violation recording fill: {ie}",
                order_intent_id=clean_id,
            )
        except Exception as e:
            try:
                c.execute("ROLLBACK")
            except Exception:
                pass
            logger.error(f"Unexpected error in record_fill for '{clean_id}': {e}")
            raise
        finally:
            conn.close()

    def get_order_fills(self, identifier: str) -> List[Dict[str, Any]]:
        """
        Retrieves all recorded immutable fill records for an order_no or order_intent_id,
        ordered chronologically by cumulative_filled_qty ASC.
        """
        if not identifier or not isinstance(identifier, str):
            return []
        clean_id = identifier.strip()
        conn = self._get_connection(timeout=5.0)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        try:
            c.execute("""
                SELECT * FROM order_fills
                WHERE order_intent_id = ? OR order_no = ?
                ORDER BY cumulative_filled_qty ASC
            """, (clean_id, clean_id))
            rows = c.fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"Error querying order fills for '{identifier}': {e}")
            return []
        finally:
            conn.close()

    def apply_fill_to_position(self, fill_id: str) -> PositionApplicationResult:
        """
        Atomically applies an immutable fill execution record (from order_fills)
        to open_positions within a single SQLite BEGIN IMMEDIATE transaction.

        Guarantees:
          - Idempotent: duplicate application of an already-applied fill returns ALREADY_APPLIED.
          - BUY: creates open_positions record if absent, or accumulates quantity and updates
            weighted-average entry price if already held. Inherits risk metadata (stop_loss,
            sector, product) from pending_orders.
          - SELL: validates existing position, reduces quantity for partial exit with preserved
            entry price and metadata, deletes record on complete closure (qty == 0), and
            computes gross realized P&L = delta_qty * (effective_fill_price - entry_price).
          - Discrepancy protection: rejects overselling, SELL without existing position, or
            incompatible product types without mutating open positions.
          - Crash-safe: updates in-memory open_positions cache inside self._lock ONLY AFTER
            successful database transaction commit.
          - Realized P&L Safety: marked with pnl_attribution_status = 'EXECUTION_DATE_UNVERIFIED'
            and does NOT distort daily_state.realized_pnl (preserving daily loss limits).
        """
        if not fill_id or not str(fill_id).strip():
            return PositionApplicationResult(
                success=False,
                status="REJECTED",
                discrepancy_reason="Missing fill identifier.",
            )

        clean_fill_id = str(fill_id).strip()
        with self._lock:
            conn = self._get_connection(timeout=10.0)
            conn.isolation_level = None
            conn.row_factory = sqlite3.Row
            c = conn.cursor()

            try:
                c.execute("BEGIN IMMEDIATE")

                # 1. Idempotency Check in position_fill_applications
                c.execute("SELECT * FROM position_fill_applications WHERE fill_id = ?", (clean_fill_id,))
                existing_app = c.fetchone()
                if existing_app:
                    c.execute("ROLLBACK")
                    return PositionApplicationResult(
                        success=True,
                        status="ALREADY_APPLIED",
                        fill_id=existing_app["fill_id"],
                        order_intent_id=existing_app["order_intent_id"],
                        order_no=existing_app["order_no"],
                        account_id=existing_app["account_id"],
                        symbol=existing_app["symbol"],
                        action=existing_app["action"],
                        applied_qty=int(existing_app["applied_qty"]),
                        effective_fill_price=float(existing_app["effective_fill_price"]),
                        realized_pnl=float(existing_app["realized_pnl"]),
                        post_qty=int(existing_app["post_qty"]),
                        post_entry_price=float(existing_app["post_entry_price"]),
                        position_closed=(int(existing_app["post_qty"]) == 0),
                        metadata_status=existing_app["metadata_status"],
                        pnl_attribution_status=existing_app["pnl_attribution_status"],
                    )

                # 2. Fetch Fill Record from order_fills
                c.execute("SELECT * FROM order_fills WHERE fill_id = ?", (clean_fill_id,))
                fill_row = c.fetchone()
                if not fill_row:
                    c.execute("ROLLBACK")
                    return PositionApplicationResult(
                        success=False,
                        status="NOT_FOUND",
                        fill_id=clean_fill_id,
                        discrepancy_reason=f"Fill record '{clean_fill_id}' not found in order_fills.",
                    )

                fill_order_intent_id = fill_row["order_intent_id"]
                fill_order_no = fill_row["order_no"]
                fill_account_id = fill_row["account_id"] or "PRIMARY"
                fill_symbol = str(fill_row["symbol"]).strip().upper()
                fill_action = str(fill_row["action"]).strip().upper()
                fill_delta_qty = int(fill_row["delta_qty"])
                fill_eff_price = float(fill_row["effective_fill_price"])
                fill_observed_at = fill_row["observed_at"]
                fill_product = fill_row["product"] or "I"

                # 3. Numeric Validation
                if fill_delta_qty <= 0 or fill_eff_price <= 0 or math.isnan(fill_eff_price) or math.isinf(fill_eff_price):
                    c.execute("ROLLBACK")
                    return PositionApplicationResult(
                        success=False,
                        status="REJECTED",
                        fill_id=clean_fill_id,
                        order_intent_id=fill_order_intent_id,
                        order_no=fill_order_no,
                        account_id=fill_account_id,
                        symbol=fill_symbol,
                        action=fill_action,
                        discrepancy_reason=f"Invalid fill delta_qty ({fill_delta_qty}) or effective_fill_price ({fill_eff_price}).",
                    )

                # 4. Fetch Risk Metadata from pending_orders
                c.execute("""
                    SELECT stop_loss, sector, product, created_at 
                    FROM pending_orders 
                    WHERE order_intent_id = ? OR order_no = ?
                """, (fill_order_intent_id, fill_order_no))
                po_row = c.fetchone()
                if po_row:
                    po_stop_loss = po_row["stop_loss"]
                    po_sector = po_row["sector"]
                    po_product = po_row["product"] or fill_product
                    po_created_at = po_row["created_at"]
                    metadata_status = "INHERITED"
                else:
                    po_stop_loss = None
                    po_sector = "GENERAL"
                    po_product = fill_product
                    po_created_at = fill_observed_at
                    metadata_status = "METADATA_UNAVAILABLE"

                # 5. Fetch Existing Position from account_open_positions (or legacy open_positions for PRIMARY)
                is_canonical_fill = bool(fill_account_id and str(fill_account_id).strip().upper() != "PRIMARY")
                if is_canonical_fill:
                    c.execute(
                        "SELECT * FROM account_open_positions WHERE account_id = ? AND symbol = ?",
                        (fill_account_id, fill_symbol),
                    )
                else:
                    c.execute("SELECT * FROM open_positions WHERE symbol = ?", (fill_symbol,))
                existing_pos = c.fetchone()

                # 6. Apply BUY or SELL Accounting
                if fill_action == "BUY":
                    if existing_pos is None:
                        new_qty = fill_delta_qty
                        new_entry_price = fill_eff_price
                        new_stop_loss = float(po_stop_loss) if po_stop_loss is not None else 0.0
                        new_sector = po_sector or "GENERAL"
                        new_product = po_product or "I"
                        trade_date = po_created_at[:10] if (po_created_at and len(po_created_at) >= 10) else self._today
                        realized_pnl = 0.0
                        position_closed = False

                        if is_canonical_fill:
                            c.execute("""
                                INSERT INTO account_open_positions (account_id, symbol, trade_date, qty, entry_price, stop_loss, sector, product)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """, (fill_account_id, fill_symbol, trade_date, new_qty, new_entry_price, new_stop_loss, new_sector, new_product))
                        else:
                            c.execute("""
                                INSERT INTO open_positions (symbol, trade_date, qty, entry_price, stop_loss, sector, product)
                                VALUES (?, ?, ?, ?, ?, ?, ?)
                            """, (fill_symbol, trade_date, new_qty, new_entry_price, new_stop_loss, new_sector, new_product))
                    else:
                        prev_qty = int(existing_pos["qty"])
                        prev_entry = float(existing_pos["entry_price"])
                        prev_sl = float(existing_pos["stop_loss"]) if existing_pos["stop_loss"] is not None else 0.0
                        prev_sec = existing_pos["sector"] or "GENERAL"
                        prev_prod = existing_pos["product"] or "I"
                        prev_trade_date = existing_pos["trade_date"]

                        if po_product != prev_prod:
                            c.execute("ROLLBACK")
                            return PositionApplicationResult(
                                success=False,
                                status="DISCREPANCY",
                                fill_id=clean_fill_id,
                                order_intent_id=fill_order_intent_id,
                                order_no=fill_order_no,
                                account_id=fill_account_id,
                                symbol=fill_symbol,
                                action=fill_action,
                                discrepancy_reason=f"Product type mismatch: incoming '{po_product}' does not match existing '{prev_prod}' for {fill_symbol}.",
                            )

                        d_prev_qty = Decimal(str(prev_qty))
                        d_prev_entry = Decimal(str(prev_entry))
                        d_fill_qty = Decimal(str(fill_delta_qty))
                        d_fill_price = Decimal(str(fill_eff_price))
                        d_tot_qty = d_prev_qty + d_fill_qty
                        d_tot_val = (d_prev_qty * d_prev_entry) + (d_fill_qty * d_fill_price)
                        d_avg_price = d_tot_val / d_tot_qty

                        new_qty = int(d_tot_qty)
                        new_entry_price = float(round(d_avg_price, 4))
                        # Phase C: Preserve existing position risk metadata on accumulation
                        new_stop_loss = prev_sl
                        new_sector = prev_sec
                        new_product = prev_prod
                        trade_date = prev_trade_date
                        realized_pnl = 0.0
                        position_closed = False

                        if is_canonical_fill:
                            c.execute("""
                                UPDATE account_open_positions
                                SET qty = ?, entry_price = ?, stop_loss = ?, sector = ?, product = ?
                                WHERE account_id = ? AND symbol = ?
                            """, (new_qty, new_entry_price, new_stop_loss, new_sector, new_product, fill_account_id, fill_symbol))
                        else:
                            c.execute("""
                                UPDATE open_positions
                                SET qty = ?, entry_price = ?, stop_loss = ?, sector = ?, product = ?
                                WHERE symbol = ?
                            """, (new_qty, new_entry_price, new_stop_loss, new_sector, new_product, fill_symbol))

                elif fill_action == "SELL":
                    if existing_pos is None:
                        c.execute("ROLLBACK")
                        return PositionApplicationResult(
                            success=False,
                            status="DISCREPANCY",
                            fill_id=clean_fill_id,
                            order_intent_id=fill_order_intent_id,
                            order_no=fill_order_no,
                            account_id=fill_account_id,
                            symbol=fill_symbol,
                            action=fill_action,
                            discrepancy_reason=f"SELL fill received for {fill_symbol} but no open position exists.",
                        )

                    prev_qty = int(existing_pos["qty"])
                    prev_entry = float(existing_pos["entry_price"])
                    prev_sl = float(existing_pos["stop_loss"]) if existing_pos["stop_loss"] is not None else 0.0
                    prev_sec = existing_pos["sector"] or "GENERAL"
                    raw_prev_prod = existing_pos["product"]
                    prev_prod = raw_prev_prod.strip().upper() if isinstance(raw_prev_prod, str) and raw_prev_prod.strip() else None
                    prev_trade_date = existing_pos["trade_date"]

                    raw_fill_prod = fill_row["product"]
                    fill_prod_clean = raw_fill_prod.strip().upper() if isinstance(raw_fill_prod, str) and raw_fill_prod.strip() else None
                    raw_po_prod = po_row["product"] if po_row else None
                    po_prod_clean = raw_po_prod.strip().upper() if isinstance(raw_po_prod, str) and raw_po_prod.strip() else None

                    if po_row is not None and po_prod_clean is None:
                        c.execute("ROLLBACK")
                        return PositionApplicationResult(
                            success=False,
                            status="DISCREPANCY",
                            fill_id=clean_fill_id,
                            order_intent_id=fill_order_intent_id,
                            order_no=fill_order_no,
                            account_id=fill_account_id,
                            symbol=fill_symbol,
                            action=fill_action,
                            discrepancy_reason=f"Missing pending-order product metadata for SELL fill '{clean_fill_id}' ({fill_symbol}).",
                        )

                    incoming_sell_prod = po_prod_clean if po_row is not None else fill_prod_clean
                    if incoming_sell_prod is None:
                        c.execute("ROLLBACK")
                        return PositionApplicationResult(
                            success=False,
                            status="DISCREPANCY",
                            fill_id=clean_fill_id,
                            order_intent_id=fill_order_intent_id,
                            order_no=fill_order_no,
                            account_id=fill_account_id,
                            symbol=fill_symbol,
                            action=fill_action,
                            discrepancy_reason=f"Missing SELL fill product metadata for '{clean_fill_id}' ({fill_symbol}).",
                        )

                    if prev_prod is None:
                        c.execute("ROLLBACK")
                        return PositionApplicationResult(
                            success=False,
                            status="DISCREPANCY",
                            fill_id=clean_fill_id,
                            order_intent_id=fill_order_intent_id,
                            order_no=fill_order_no,
                            account_id=fill_account_id,
                            symbol=fill_symbol,
                            action=fill_action,
                            discrepancy_reason=f"Missing existing position product metadata for {fill_symbol}; cannot verify SELL product '{incoming_sell_prod}'.",
                        )

                    if incoming_sell_prod != prev_prod:
                        c.execute("ROLLBACK")
                        return PositionApplicationResult(
                            success=False,
                            status="DISCREPANCY",
                            fill_id=clean_fill_id,
                            order_intent_id=fill_order_intent_id,
                            order_no=fill_order_no,
                            account_id=fill_account_id,
                            symbol=fill_symbol,
                            action=fill_action,
                            discrepancy_reason=f"Product type mismatch: incoming '{incoming_sell_prod}' does not match existing '{prev_prod}' for {fill_symbol}.",
                        )

                    if fill_delta_qty > prev_qty:
                        c.execute("ROLLBACK")
                        return PositionApplicationResult(
                            success=False,
                            status="DISCREPANCY",
                            fill_id=clean_fill_id,
                            order_intent_id=fill_order_intent_id,
                            order_no=fill_order_no,
                            account_id=fill_account_id,
                            symbol=fill_symbol,
                            action=fill_action,
                            discrepancy_reason=f"SELL fill delta_qty ({fill_delta_qty}) exceeds open position qty ({prev_qty}) for {fill_symbol}.",
                        )

                    d_prev_entry = Decimal(str(prev_entry))
                    d_fill_price = Decimal(str(fill_eff_price))
                    d_delta_qty = Decimal(str(fill_delta_qty))
                    d_realized_pnl = d_delta_qty * (d_fill_price - d_prev_entry)
                    realized_pnl = float(round(d_realized_pnl, 4))
                    new_qty = prev_qty - fill_delta_qty

                    if new_qty == 0:
                        if is_canonical_fill:
                            c.execute(
                                "DELETE FROM account_open_positions WHERE account_id = ? AND symbol = ?",
                                (fill_account_id, fill_symbol),
                            )
                        else:
                            c.execute("DELETE FROM open_positions WHERE symbol = ?", (fill_symbol,))
                        new_entry_price = 0.0
                        new_stop_loss = 0.0
                        new_sector = prev_sec
                        new_product = prev_prod
                        trade_date = prev_trade_date
                        position_closed = True
                    else:
                        if is_canonical_fill:
                            c.execute(
                                "UPDATE account_open_positions SET qty = ? WHERE account_id = ? AND symbol = ?",
                                (new_qty, fill_account_id, fill_symbol),
                            )
                        else:
                            c.execute("UPDATE open_positions SET qty = ? WHERE symbol = ?", (new_qty, fill_symbol))
                        new_entry_price = prev_entry
                        new_stop_loss = prev_sl
                        new_sector = prev_sec
                        new_product = prev_prod
                        trade_date = prev_trade_date
                        position_closed = False
                else:
                    c.execute("ROLLBACK")
                    return PositionApplicationResult(
                        success=False,
                        status="REJECTED",
                        fill_id=clean_fill_id,
                        order_intent_id=fill_order_intent_id,
                        order_no=fill_order_no,
                        account_id=fill_account_id,
                        symbol=fill_symbol,
                        action=fill_action,
                        discrepancy_reason=f"Unsupported action '{fill_action}' for position accounting.",
                    )

                # 7. Record Immutable Application in position_fill_applications
                app_id = f"APP-{clean_fill_id}"
                now_iso = datetime.now().isoformat()
                pnl_attr_status = "EXECUTION_DATE_UNVERIFIED"

                c.execute("""
                    INSERT INTO position_fill_applications (
                        application_id, fill_id, order_intent_id, order_no, account_id,
                        symbol, action, applied_qty, effective_fill_price, realized_pnl,
                        post_qty, post_entry_price, accounting_status, metadata_status,
                        pnl_attribution_status, observed_at, applied_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'APPLIED', ?, ?, ?, ?)
                """, (
                    app_id, clean_fill_id, fill_order_intent_id, fill_order_no, fill_account_id,
                    fill_symbol, fill_action, fill_delta_qty, fill_eff_price, realized_pnl,
                    new_qty, new_entry_price, metadata_status, pnl_attr_status, fill_observed_at, now_iso
                ))

                if is_canonical_fill and fill_action == "SELL" and realized_pnl != 0.0:
                    active_day = self._today
                    c.execute("""
                        INSERT INTO account_daily_state (
                            account_id, trade_date, realized_pnl, orders_count, consecutive_losses,
                            kill_switch, auto_trading, kill_switch_episode,
                            daily_loss_halted, daily_loss_episode, consec_loss_halted, consec_loss_episode
                        ) VALUES (?, ?, ?, 0, 0, ?, ?, 0, 0, 0, 0, 0)
                        ON CONFLICT(account_id, trade_date) DO UPDATE SET
                            realized_pnl = realized_pnl + excluded.realized_pnl
                    """, (fill_account_id, active_day, realized_pnl, int(self.kill_switch), int(self.auto_trading)))

                c.execute("COMMIT")

                # 8. In-Memory Open Positions Cache Update (strictly after COMMIT while holding self._lock)
                if is_canonical_fill:
                    if fill_action == "SELL" and realized_pnl != 0.0:
                        st = self._get_or_init_account_daily_locked(fill_account_id)
                        st["daily_realized_pnl"] = float(st.get("daily_realized_pnl", 0.0)) + realized_pnl
                    acc_map = self._account_open_positions.setdefault(fill_account_id, {})
                    if fill_action == "BUY":
                        acc_map[fill_symbol] = {
                            "qty": new_qty,
                            "entry_price": new_entry_price,
                            "stop_loss": new_stop_loss,
                            "sector": new_sector,
                            "product": new_product,
                            "trade_date": trade_date,
                        }
                    elif fill_action == "SELL":
                        if position_closed:
                            acc_map.pop(fill_symbol, None)
                        elif fill_symbol in acc_map:
                            acc_map[fill_symbol]["qty"] = new_qty
                        else:
                            acc_map[fill_symbol] = {
                                "qty": new_qty,
                                "entry_price": new_entry_price,
                                "stop_loss": new_stop_loss,
                                "sector": new_sector,
                                "product": new_product,
                                "trade_date": trade_date,
                            }
                elif fill_action == "BUY":
                    self.open_positions[fill_symbol] = {
                        "qty": new_qty,
                        "entry_price": new_entry_price,
                        "stop_loss": new_stop_loss,
                        "sector": new_sector,
                        "product": new_product,
                        "trade_date": trade_date,
                    }
                elif fill_action == "SELL":
                    if position_closed:
                        self.open_positions.pop(fill_symbol, None)
                    else:
                        if fill_symbol in self.open_positions:
                            self.open_positions[fill_symbol]["qty"] = new_qty
                        else:
                            self.open_positions[fill_symbol] = {
                                "qty": new_qty,
                                "entry_price": new_entry_price,
                                "stop_loss": new_stop_loss,
                                "sector": new_sector,
                                "product": new_product,
                                "trade_date": trade_date,
                            }

                return PositionApplicationResult(
                    success=True,
                    status="APPLIED",
                    fill_id=clean_fill_id,
                    order_intent_id=fill_order_intent_id,
                    order_no=fill_order_no,
                    account_id=fill_account_id,
                    symbol=fill_symbol,
                    action=fill_action,
                    applied_qty=fill_delta_qty,
                    effective_fill_price=fill_eff_price,
                    realized_pnl=realized_pnl,
                    post_qty=new_qty,
                    post_entry_price=new_entry_price,
                    position_closed=position_closed,
                    metadata_status=metadata_status,
                    pnl_attribution_status=pnl_attr_status,
                )

            except sqlite3.IntegrityError as ie:
                try:
                    c.execute("ROLLBACK")
                except Exception:
                    pass
                return PositionApplicationResult(
                    success=False,
                    status="DISCREPANCY",
                    fill_id=clean_fill_id,
                    discrepancy_reason=f"Database constraint violation applying fill: {ie}",
                )
            except Exception as e:
                try:
                    c.execute("ROLLBACK")
                except Exception:
                    pass
                logger.error(f"Unexpected error in apply_fill_to_position for '{clean_fill_id}': {e}")
                raise
            finally:
                conn.close()

    def get_position_fill_applications(
        self,
        identifier: Optional[str] = None,
        symbol: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Retrieves position fill application audit records filtered by identifier (fill_id,
        order_intent_id, order_no) or symbol, ordered chronologically by applied_at ASC.
        """
        conn = self._get_connection(timeout=5.0)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        try:
            if identifier and symbol:
                clean_id = str(identifier).strip()
                clean_sym = str(symbol).strip().upper()
                c.execute("""
                    SELECT * FROM position_fill_applications
                    WHERE (fill_id = ? OR order_intent_id = ? OR order_no = ?) AND symbol = ?
                    ORDER BY applied_at ASC
                """, (clean_id, clean_id, clean_id, clean_sym))
            elif identifier:
                clean_id = str(identifier).strip()
                c.execute("""
                    SELECT * FROM position_fill_applications
                    WHERE fill_id = ? OR order_intent_id = ? OR order_no = ?
                    ORDER BY applied_at ASC
                """, (clean_id, clean_id, clean_id))
            elif symbol:
                clean_sym = str(symbol).strip().upper()
                c.execute("""
                    SELECT * FROM position_fill_applications
                    WHERE symbol = ?
                    ORDER BY applied_at ASC
                """, (clean_sym,))
            else:
                c.execute("""
                    SELECT * FROM position_fill_applications
                    ORDER BY applied_at ASC
                """)
            return [dict(r) for r in c.fetchall()]
        except Exception as e:
            logger.error(f"Error querying position fill applications: {e}")
            return []
        finally:
            conn.close()

    def get_unattributed_realized_losses(self, account_id: Optional[str] = None) -> Tuple[int, float]:
        """
        Inspects position_fill_applications for any negative realized_pnl whose
        execution-date attribution status is unverified. Positive unattributed P&L
        never offsets unresolved negative losses, and old records are never ignored.
        Raises on database/query failure so callers fail closed.
        """
        conn = self._get_connection(timeout=5.0)
        try:
            c = conn.cursor()
            if account_id is not None and str(account_id).strip():
                c.execute("""
                    SELECT COUNT(*), COALESCE(SUM(realized_pnl), 0.0)
                    FROM position_fill_applications
                    WHERE account_id = ?
                      AND realized_pnl < 0
                      AND (
                        pnl_attribution_status IS NULL
                        OR UPPER(TRIM(pnl_attribution_status)) NOT IN (
                            'VERIFIED', 'EXECUTION_DATE_VERIFIED', 'VERIFIED_TODAY', 'ATTRIBUTED'
                        )
                      )
                """, (str(account_id).strip(),))
            else:
                c.execute("""
                    SELECT COUNT(*), COALESCE(SUM(realized_pnl), 0.0)
                    FROM position_fill_applications
                    WHERE realized_pnl < 0
                      AND (
                        pnl_attribution_status IS NULL
                        OR UPPER(TRIM(pnl_attribution_status)) NOT IN (
                            'VERIFIED', 'EXECUTION_DATE_VERIFIED', 'VERIFIED_TODAY', 'ATTRIBUTED'
                        )
                      )
                """)
            row = c.fetchone()
            cnt = int(row[0]) if row and row[0] is not None else 0
            total_loss = float(row[1]) if row and row[1] is not None else 0.0
            if math.isnan(total_loss) or math.isinf(total_loss):
                raise ValueError(f"Non-finite unattributed realized loss sum: {total_loss!r}")
            return cnt, total_loss
        finally:
            conn.close()


# ─────────────────────────────────────────────────────────────────────────────
# Position Sizing Methods
# ─────────────────────────────────────────────────────────────────────────────

class PositionSizer:
    """Computes recommended order quantity using one of five methods."""

    def __init__(self, config: RiskConfig):
        self.config = config

    def compute(
        self,
        request: OrderRiskRequest,
        available_margin: float,
    ) -> Dict[str, Any]:
        m = request.sizing_method

        if m == SizingMethod.FIXED_QUANTITY:
            return self._fixed_quantity(request)
        elif m == SizingMethod.FIXED_CAPITAL:
            return self._fixed_capital(request, available_margin)
        elif m == SizingMethod.RISK_PCT:
            return self._risk_pct(request)
        elif m == SizingMethod.ATR_BASED:
            return self._atr_based(request)
        elif m == SizingMethod.MAX_EXPOSURE:
            return self._max_exposure(request, available_margin)
        else:
            return self._fixed_quantity(request)

    def _fixed_quantity(self, req: OrderRiskRequest) -> Dict:
        qty = req.quantity
        trade_val = qty * req.price
        margin = trade_val * (self.config.get("intraday_margin_pct") / 100.0
                              if req.product == "I"
                              else self.config.get("delivery_margin_pct") / 100.0)
        return {"method": "FIXED_QUANTITY", "quantity": qty,
                "trade_value": round(trade_val, 2), "margin_required": round(margin, 2)}

    def _fixed_capital(self, req: OrderRiskRequest, available: float) -> Dict:
        capital_to_deploy = min(self.config.capital * 0.10, available)  # max 10% per trade
        qty = max(1, int(capital_to_deploy / max(req.price, 1)))
        trade_val = qty * req.price
        margin_pct = (self.config.get("intraday_margin_pct") / 100.0
                      if req.product == "I"
                      else self.config.get("delivery_margin_pct") / 100.0)
        margin = trade_val * margin_pct
        return {"method": "FIXED_CAPITAL", "quantity": qty,
                "trade_value": round(trade_val, 2), "margin_required": round(margin, 2)}

    def _risk_pct(self, req: OrderRiskRequest) -> Dict:
        risk_amount = self.config.capital * (self.config.risk_pct / 100.0)
        risk_per_share = abs(req.price - req.stop_loss) if req.stop_loss > 0 else req.price * 0.02
        qty = max(1, int(risk_amount / max(risk_per_share, 0.01)))
        trade_val = qty * req.price
        margin_pct = (self.config.get("intraday_margin_pct") / 100.0
                      if req.product == "I"
                      else self.config.get("delivery_margin_pct") / 100.0)
        margin = trade_val * margin_pct
        return {"method": "RISK_PCT", "quantity": qty,
                "risk_per_share": round(risk_per_share, 2),
                "risk_amount": round(risk_amount, 2),
                "trade_value": round(trade_val, 2), "margin_required": round(margin, 2)}

    def _atr_based(self, req: OrderRiskRequest) -> Dict:
        atr = req.atr if req.atr > 0 else req.price * 0.015
        risk_amount = self.config.capital * (self.config.risk_pct / 100.0)
        qty = max(1, int(risk_amount / (atr * 2)))  # 2× ATR as risk distance
        trade_val = qty * req.price
        margin_pct = (self.config.get("intraday_margin_pct") / 100.0
                      if req.product == "I"
                      else self.config.get("delivery_margin_pct") / 100.0)
        margin = trade_val * margin_pct
        return {"method": "ATR_BASED", "quantity": qty, "atr": round(atr, 2),
                "trade_value": round(trade_val, 2), "margin_required": round(margin, 2)}

    def _max_exposure(self, req: OrderRiskRequest, available: float) -> Dict:
        max_pos_pct = self.config.get("max_position_size_pct") / 100.0
        cap_limit = self.config.capital * max_pos_pct
        margin_pct = (self.config.get("intraday_margin_pct") / 100.0
                      if req.product == "I"
                      else self.config.get("delivery_margin_pct") / 100.0)
        max_by_margin = available / max(margin_pct, 0.01) if margin_pct > 0 else 0
        capital_budget = min(cap_limit, max_by_margin)
        qty = max(1, int(capital_budget / max(req.price, 1)))
        trade_val = qty * req.price
        margin = trade_val * margin_pct
        return {"method": "MAX_EXPOSURE", "quantity": qty,
                "trade_value": round(trade_val, 2), "margin_required": round(margin, 2)}


# ─────────────────────────────────────────────────────────────────────────────
# Main Risk Engine — validates every order before execution
# ─────────────────────────────────────────────────────────────────────────────

class LiveRiskEngine:
    """
    Sprint M6: Production Risk Engine.
    Call `validate_order()` before every live Paytm order placement.
    """

    _instance = None

    @classmethod
    def get_instance(cls) -> "LiveRiskEngine":
        if cls._instance is None:
            cls._instance = LiveRiskEngine()
        return cls._instance

    def __init__(self, config_path: str = "config.json"):
        self.config = RiskConfig(config_path)
        self.tracker = DailyRiskTracker.get_instance()
        self.sizer = PositionSizer(self.config)
        self.logger = logging.getLogger(self.__class__.__name__)

    # ── Main Validation Gate ─────────────────────────────────────────────────

    def _resolve_order_account_id(self, raw_account_id: Optional[str]) -> str:
        """
        Resolves and validates the canonical account identity for live risk checks.
        Never falls back to PRIMARY. Rejects mismatched caller-supplied identities
        when an authenticated Paytm broker instance is active.
        """
        broker_acc: Optional[str] = None
        try:
            from broker.broker_manager import BrokerManager
            broker = BrokerManager().get_broker()
            if broker is not None and getattr(broker, "is_connected", False) is True:
                raw_exp = getattr(broker, "expected_client_id", None)
                if isinstance(raw_exp, str) and raw_exp.strip():
                    exp_clean = DailyRiskTracker.validate_canonical_account_id(f"PAYTM:{raw_exp.strip()}")
                    broker_acc = exp_clean
        except Exception:
            broker_acc = None

        if raw_account_id is not None:
            acc = DailyRiskTracker.validate_canonical_account_id(raw_account_id)
            if broker_acc is not None and acc != broker_acc:
                raise ValueError(
                    f"Account identity mismatch: request account_id '{acc}' does not match "
                    f"authenticated broker identity '{broker_acc}'."
                )
            return acc

        if broker_acc is not None:
            return broker_acc

        raise ValueError(
            "Missing or invalid account_id: canonical authenticated account identity required (PRIMARY fallback disallowed)."
        )

    def validate_order(self, request: OrderRiskRequest) -> RiskCheckResult:
        """
        Full pre-trade risk check. Returns RiskCheckResult.
        If decision is REJECTED, the Order Engine MUST NOT place the order.
        """
        reasons: List[str] = []
        warnings: List[str] = []

        try:
            account_id = self._resolve_order_account_id(getattr(request, "account_id", None))
        except ValueError as acc_err:
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[str(acc_err)],
            )

        # Guard: Invalid order price or quantity
        if (
            request.quantity is None
            or request.price is None
            or not math.isfinite(float(request.quantity))
            or not math.isfinite(float(request.price))
            or request.quantity <= 0
            or request.price <= 0
        ):
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=["Invalid order parameters: quantity and price must be finite and greater than zero."],
            )

        snap = self.tracker.get_snapshot(account_id=account_id)
        account_positions = snap["open_positions"]

        # Task 5: Kill Switch — hard stop
        if snap["kill_switch"] or self.tracker.has_unresolved_persistence_fault():
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=["🔴 KILL SWITCH ACTIVE — All live trading halted."],
            )

        if not snap["auto_trading"] and request.action.upper() == "BUY":
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=["Auto trading is disabled. Only manual orders allowed after explicit re-enable."],
            )

        # Task 4: Duplicate order protection (account-scoped)
        if self.tracker.is_duplicate(request.symbol, request.action, request.quantity, request.price, account_id=account_id):
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[f"Duplicate order detected: {request.symbol} {request.action} {request.quantity}@{request.price}. "
                          "Previous order still pending."],
            )

        # Already have an open BUY position for the same symbol in this account?
        if request.action.upper() == "BUY" and request.symbol in account_positions:
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[f"Repeated BUY blocked: Already have an open long position in {request.symbol}."],
            )

        # Task 4B: Durable pending-order state protection (account-scoped)
        try:
            if request.action.upper() == "BUY":
                active_buy = self.tracker.get_active_pending_order_for_symbol(
                    request.symbol, action="BUY", account_id=account_id
                )
                if active_buy:
                    act_id = active_buy.get("order_no") or active_buy.get("order_intent_id")
                    act_status = active_buy.get("status")
                    return RiskCheckResult(
                        decision=RiskDecision.REJECTED,
                        approved_quantity=0,
                        reasons=[f"Repeated BUY blocked: Active pending order ({act_id}, status={act_status}) already resting for {request.symbol}."],
                    )
            elif request.action.upper() == "SELL":
                confirmed_pos = account_positions.get(request.symbol)
                confirmed_qty = int(confirmed_pos.get("qty", 0)) if confirmed_pos else 0
                if confirmed_qty <= 0:
                    active_buy = self.tracker.get_active_pending_order_for_symbol(
                        request.symbol, action="BUY", account_id=account_id
                    )
                    if active_buy:
                        b_id = active_buy.get("order_no") or active_buy.get("order_intent_id")
                        return RiskCheckResult(
                            decision=RiskDecision.REJECTED,
                            approved_quantity=0,
                            reasons=[f"SELL blocked: BUY order ({b_id}) is still pending execution. Cancel the pending BUY order instead."],
                        )
                    else:
                        return RiskCheckResult(
                            decision=RiskDecision.REJECTED,
                            approved_quantity=0,
                            reasons=[f"SELL blocked: No confirmed position exists for {request.symbol}."],
                        )
                else:
                    active_sells = [
                        o for o in self.tracker.get_active_pending_orders(request.symbol, account_id=account_id)
                        if o.get("action", "").upper() == "SELL"
                    ]
                    reserved_sell_qty = sum(int(o.get("remaining_qty", 0)) for o in active_sells)
                    available_to_sell = confirmed_qty - reserved_sell_qty
                    if request.quantity > available_to_sell:
                        return RiskCheckResult(
                            decision=RiskDecision.REJECTED,
                            approved_quantity=0,
                            reasons=[f"Overselling blocked: Requested {request.quantity}, but only {available_to_sell} available ({confirmed_qty} held - {reserved_sell_qty} pending sell)."],
                        )
        except Exception as e:
            self.logger.error(f"Durable pending order validation check failed closed for {request.symbol}: {e}")
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[f"Pending order safety check failed closed: {e}"],
            )

        action_upper = str(request.action or "").strip().upper()
        is_exit_or_reduction = False
        if action_upper == "SELL":
            confirmed_pos = account_positions.get(request.symbol)
            confirmed_qty = int(confirmed_pos.get("qty", 0)) if confirmed_pos else 0
            if confirmed_qty > 0:
                is_exit_or_reduction = True

        # Legacy unassigned PRIMARY state check (blocks new entries until reconciled; permits verified exits)
        if not is_exit_or_reduction:
            has_legacy, legacy_reason = self.tracker.has_unresolved_legacy_state()
            if has_legacy:
                return RiskCheckResult(
                    decision=RiskDecision.REJECTED,
                    approved_quantity=0,
                    reasons=[legacy_reason],
                )

            # Stage 14: Account-wise Multi-Day Drawdown gate (fail-closed for new entries)
            dd_ok, dd_code, dd_msg = self.tracker.evaluate_account_drawdown_for_entry(account_id)
            if not dd_ok:
                return RiskCheckResult(
                    decision=RiskDecision.REJECTED,
                    approved_quantity=0,
                    reasons=[f"{dd_code}: {dd_msg}"],
                )
            if dd_msg:
                warnings.append(dd_msg)

        # Mandatory Entry Stop Loss for new exposure-increasing orders
        if not is_exit_or_reduction:
            sl = request.stop_loss
            if (
                sl is None
                or isinstance(sl, bool)
                or not isinstance(sl, (int, float))
                or not math.isfinite(float(sl))
                or float(sl) <= 0.0
            ):
                return RiskCheckResult(
                    decision=RiskDecision.REJECTED,
                    approved_quantity=0,
                    reasons=["Mandatory entry Stop Loss missing or invalid: stop_loss must be finite and greater than zero."],
                )
            sl_val = float(sl)
            price_val = float(request.price)
            if action_upper == "BUY" and sl_val >= price_val:
                return RiskCheckResult(
                    decision=RiskDecision.REJECTED,
                    approved_quantity=0,
                    reasons=[f"Invalid BUY Stop Loss ({sl_val}): must be strictly below entry price ({price_val})."],
                )
            if action_upper == "SELL" and sl_val <= price_val:
                return RiskCheckResult(
                    decision=RiskDecision.REJECTED,
                    approved_quantity=0,
                    reasons=[f"Invalid SELL Stop Loss ({sl_val}): must be strictly above entry price ({price_val})."],
                )

        # Task 2: Daily loss limit (account-scoped)
        if snap["daily_realized_pnl"] <= -self.config.daily_loss_limit:
            result = RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[f"Daily Loss Limit hit (₹{abs(snap['daily_realized_pnl']):,.0f} / ₹{self.config.daily_loss_limit:,.0f}). "
                          "Trading halted for the day."],
            )
            episode_id = self.tracker.claim_daily_loss_episode(True, trading_day=snap.get("trade_date"), account_id=account_id)
            if episode_id:
                _publish_risk_alert(
                    signal="DAILY_LOSS_LIMIT",
                    symbol="PORTFOLIO",
                    event_id=episode_id,
                    timestamp=datetime.now(IST_TZ).isoformat(),
                )
            return result
        self.tracker.claim_daily_loss_episode(False, trading_day=snap.get("trade_date"), account_id=account_id)

        # Master Task 14: Fail-closed guard for unattributed negative realized P&L on new entries
        if not is_exit_or_reduction:
            try:
                unattr_count, unattr_loss = self.tracker.get_unattributed_realized_losses(account_id=account_id)
            except Exception as unattr_err:
                self.logger.error(f"Unattributed realized P&L check failed closed for {request.symbol}: {unattr_err}")
                return RiskCheckResult(
                    decision=RiskDecision.REJECTED,
                    approved_quantity=0,
                    reasons=[f"Unattributed realized P&L safety check failed closed: {unattr_err}"],
                )
            if unattr_count > 0:
                return RiskCheckResult(
                    decision=RiskDecision.REJECTED,
                    approved_quantity=0,
                    reasons=[
                        f"Unresolved realized P&L attribution blocked new entry: "
                        f"{unattr_count} unverified negative fill application(s) totaling "
                        f"₹{abs(unattr_loss):,.2f} require execution-date verification."
                    ],
                )

        # Task 2: Daily profit target reached — warn but don't block
        if snap["daily_realized_pnl"] >= self.config.daily_profit_target:
            warnings.append(f"Daily Profit Target reached (₹{snap['daily_realized_pnl']:,.0f}). Consider stopping for the day.")

        # Task 2: Max consecutive losses
        if snap["consecutive_losses"] >= self.config.max_consecutive_losses:
            result = RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[f"Max Consecutive Losses reached ({snap['consecutive_losses']}). "
                          "Please review strategy before continuing."],
            )
            episode_id = self.tracker.claim_consecutive_loss_episode(True, trading_day=snap.get("trade_date"), account_id=account_id)
            if episode_id:
                _publish_risk_alert(
                    signal="MAX_CONSECUTIVE_LOSSES",
                    symbol="PORTFOLIO",
                    event_id=episode_id,
                    timestamp=datetime.now(IST_TZ).isoformat(),
                )
            return result
        self.tracker.claim_consecutive_loss_episode(False, trading_day=snap.get("trade_date"), account_id=account_id)

        # Task 2: Max open trades
        if request.action.upper() == "BUY" and snap["open_trade_count"] >= self.config.max_open_trades:
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[f"Max Open Trades limit reached ({snap['open_trade_count']} / {self.config.max_open_trades})."],
            )

        # Task 2: Max orders per day
        if snap["orders_today"] >= self.config.max_orders_per_day:
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[f"Max Orders Per Day limit reached ({snap['orders_today']} / {self.config.max_orders_per_day})."],
            )

        # Task 1: Position sizing — compute approved qty
        # Require verified live broker margin for new exposure-increasing entries
        if not is_exit_or_reduction:
            available_margin, margin_err = self._get_available_margin_checked()
            if margin_err is not None or available_margin is None:
                return RiskCheckResult(
                    decision=RiskDecision.REJECTED,
                    approved_quantity=0,
                    reasons=[margin_err or "Broker funds unavailable: cannot validate entry margin."],
                )
        else:
            available_margin = 0.0

        size_data = self.sizer.compute(request, available_margin)
        computed_qty = size_data.get("quantity", request.quantity)
        margin_req = size_data.get("margin_required", 0.0)
        trade_val = size_data.get("trade_value", request.price * request.quantity)

        # Task 3: Available margin check (skip for exposure-reducing exits)
        if not is_exit_or_reduction and margin_req > available_margin:
            reduced_qty = max(0, int(available_margin / max(request.price * (
                self.config.get("intraday_margin_pct") / 100.0
                if request.product == "I"
                else self.config.get("delivery_margin_pct") / 100.0
            ), 1)))
            if reduced_qty < 1:
                return RiskCheckResult(
                    decision=RiskDecision.REJECTED,
                    approved_quantity=0,
                    reasons=[f"Insufficient Margin: Required ₹{margin_req:,.0f}, Available ₹{available_margin:,.0f}."],
                    position_size_data=size_data,
                )
            warnings.append(
                f"Margin reduced from {computed_qty} to {reduced_qty} shares "
                f"due to margin constraint (Available ₹{available_margin:,.0f})."
            )
            computed_qty = reduced_qty
            trade_val = computed_qty * request.price
            margin_req = trade_val * (self.config.get("intraday_margin_pct") / 100.0
                                      if request.product == "I"
                                      else self.config.get("delivery_margin_pct") / 100.0)

        # Task 3: Total portfolio exposure check
        new_total_exposure = snap["total_open_exposure"] + trade_val
        exposure_limit = self.config.capital * (self.config.total_exposure_limit_pct / 100.0)
        if new_total_exposure > exposure_limit:
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[f"Total Exposure Limit breached: ₹{new_total_exposure:,.0f} > ₹{exposure_limit:,.0f} "
                          f"({self.config.total_exposure_limit_pct:.0f}% of capital)."],
                position_size_data=size_data,
            )

        # Task 3: Sector exposure check (account-scoped)
        sector_exp = self.tracker.sector_exposure(request.sector, account_id=account_id) + trade_val
        sector_limit = self.config.capital * (self.config.sector_exposure_limit_pct / 100.0)
        if sector_exp > sector_limit:
            reasons.append(
                f"Sector '{request.sector}' Exposure Limit breached: "
                f"₹{sector_exp:,.0f} > ₹{sector_limit:,.0f}."
            )

        if reasons:
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=reasons,
                warnings=warnings,
                position_size_data=size_data,
            )

        # Decision
        final_qty = min(computed_qty, request.quantity)
        decision = (RiskDecision.REDUCED if final_qty < request.quantity
                    else RiskDecision.APPROVED)

        if final_qty < request.quantity:
            warnings.append(
                f"Quantity reduced from {request.quantity} to {final_qty} "
                f"based on {request.sizing_method} sizing."
            )

        risk_report = self._build_risk_report(snap, available_margin, margin_req, trade_val, final_qty, request)

        self.logger.info(
            f"RiskEngine [{decision}] {request.symbol} {request.action} "
            f"qty={final_qty} margin=₹{margin_req:,.0f}"
        )
        return RiskCheckResult(
            decision=decision,
            approved_quantity=final_qty,
            reasons=reasons,
            warnings=warnings,
            position_size_data=size_data,
            risk_report=risk_report,
        )

    # ── Task 5: Kill Switch Controls ─────────────────────────────────────────

    @contextmanager
    def order_dispatch_guard(self, lock_token: str):
        """Context manager delegating to tracker.order_dispatch_guard."""
        with self.tracker.order_dispatch_guard(lock_token):
            yield

    @contextmanager
    def protective_exit_dispatch_guard(self, lock_token: str, symbol: str, quantity: int, account_id: Optional[str] = None):
        """Context manager delegating to tracker.protective_exit_dispatch_guard."""
        with self.tracker.protective_exit_dispatch_guard(lock_token, symbol, quantity, account_id=account_id):
            yield

    def authorize_protective_exit(self, request: OrderRiskRequest) -> RiskCheckResult:
        """
        Dedicated authorization path for risk-reducing protective exits.
        Permits SELL orders reducing a confirmed long position even when Kill Switch
        is active or auto_trading is disabled, without weakening entry gates or
        re-enabling auto_trading.
        """
        if (
            request.quantity is None
            or isinstance(request.quantity, bool)
            or not isinstance(request.quantity, int)
            or request.price is None
            or isinstance(request.price, bool)
            or not math.isfinite(float(request.quantity))
            or not math.isfinite(float(request.price))
            or request.quantity <= 0
            or request.price <= 0
        ):
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=["Invalid protective exit parameters: quantity and price must be finite and greater than zero."],
            )

        action_upper = str(request.action or "").strip().upper()
        sym_clean = str(request.symbol or "").strip().upper()
        if action_upper != "SELL":
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[
                    f"Protective exit rejected: action '{action_upper}' is not a supported risk-reducing exit "
                    "(short-position BUY cover is not supported by DailyRiskTracker)."
                ],
            )

        try:
            account_id = self._resolve_order_account_id(getattr(request, "account_id", None))
        except ValueError as acc_err:
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[str(acc_err)],
            )

        if self.tracker.is_duplicate(sym_clean, action_upper, request.quantity, request.price, account_id=account_id):
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[f"Duplicate protective exit detected: {sym_clean} SELL {request.quantity}@{request.price}."],
            )

        try:
            acc_positions = self.tracker.get_account_open_positions(account_id)
            confirmed_pos = acc_positions.get(sym_clean)
            confirmed_qty = int(confirmed_pos.get("qty", 0)) if confirmed_pos else 0
            if confirmed_qty <= 0:
                return RiskCheckResult(
                    decision=RiskDecision.REJECTED,
                    approved_quantity=0,
                    reasons=[f"Protective exit rejected: No confirmed long position exists for {sym_clean}."],
                )

            active_sells = [
                o for o in self.tracker.get_active_pending_orders(sym_clean, account_id=account_id)
                if str(o.get("action", "")).upper() == "SELL"
            ]
            reserved_sell_qty = sum(int(o.get("remaining_qty", 0)) for o in active_sells)
            available_to_sell = confirmed_qty - reserved_sell_qty
            if available_to_sell <= 0 or request.quantity > available_to_sell:
                return RiskCheckResult(
                    decision=RiskDecision.REJECTED,
                    approved_quantity=0,
                    reasons=[
                        f"Protective exit overselling blocked: Requested {request.quantity}, "
                        f"available {max(0, available_to_sell)} ({confirmed_qty} held - {reserved_sell_qty} pending sell)."
                    ],
                )
        except Exception as e:
            self.logger.error(f"Protective exit authorization failed closed for {sym_clean}: {e}")
            return RiskCheckResult(
                decision=RiskDecision.REJECTED,
                approved_quantity=0,
                reasons=[f"Protective exit safety check failed closed: {e}"],
            )

        return RiskCheckResult(
            decision=RiskDecision.APPROVED,
            approved_quantity=request.quantity,
            warnings=(
                ["Protective exit authorized while Kill Switch is active."]
                if self.tracker.kill_switch
                else []
            ),
            risk_report={
                "symbol": sym_clean,
                "action": "SELL",
                "approved_quantity": request.quantity,
                "confirmed_qty": confirmed_qty,
                "available_to_sell": available_to_sell,
                "kill_switch": self.tracker.kill_switch,
            },
        )

    def activate_kill_switch(self):
        """Emergency: stop all trading immediately."""
        self.tracker.activate_kill_switch()

    def deactivate_kill_switch(self):
        self.tracker.deactivate_kill_switch()

    def reconcile_kill_switch_persistence_fault(self) -> bool:
        return self.tracker.reconcile_kill_switch_persistence_fault()

    def disable_auto_trading(self):
        self.tracker.disable_auto_trading()

    def enable_auto_trading(self):
        self.tracker.enable_auto_trading()

    def cancel_all_pending(self) -> Dict[str, Any]:
        """
        Cancels pending order locks (clears dedup set) inside tracker mutex.
        Active in-flight execution locks are protected regardless of caller thread
        to prevent duplicate live order execution races.
        """
        count = self.tracker._cancel_pending_for_kill_switch()
        self.logger.warning(f"Cancelled {count} pending order locks via Kill Switch.")
        return {"cancelled_locks": count}

    # ── Task 6: Risk Report ──────────────────────────────────────────────────

    def get_risk_report(self) -> Dict[str, Any]:
        """Full risk dashboard snapshot for Task 6."""
        snap = self.tracker.get_snapshot()
        available_margin = self._get_available_margin()
        capital = self.config.capital

        daily_loss_used = abs(min(0.0, snap["daily_realized_pnl"]))
        daily_loss_remaining = max(0.0, self.config.daily_loss_limit - daily_loss_used)
        risk_used_pct = round((daily_loss_used / max(self.config.daily_loss_limit, 1)) * 100, 1)
        risk_remaining_pct = round(100.0 - risk_used_pct, 1)
        exposure_pct = round((snap["total_open_exposure"] / max(capital, 1)) * 100, 1)
        buying_power = max(0.0, available_margin)

        return {
            # Task 6 required fields
            "risk_used":           round(daily_loss_used, 2),
            "risk_remaining":      round(daily_loss_remaining, 2),
            "risk_used_pct":       risk_used_pct,
            "risk_remaining_pct":  risk_remaining_pct,
            "available_margin":    round(available_margin, 2),
            "buying_power":        round(buying_power, 2),
            "daily_loss":          round(snap["daily_realized_pnl"], 2),
            "daily_profit":        round(max(0.0, snap["daily_realized_pnl"]), 2),
            # Supplementary
            "daily_profit_target": self.config.daily_profit_target,
            "daily_loss_limit":    self.config.daily_loss_limit,
            "capital":             capital,
            "total_exposure":      round(snap["total_open_exposure"], 2),
            "exposure_pct":        exposure_pct,
            "open_trades":         snap["open_trade_count"],
            "max_open_trades":     self.config.max_open_trades,
            "orders_today":        snap["orders_today"],
            "max_orders_per_day":  self.config.max_orders_per_day,
            "consecutive_losses":  snap["consecutive_losses"],
            "max_consecutive_losses": self.config.max_consecutive_losses,
            "kill_switch":         snap["kill_switch"],
            "auto_trading":        snap["auto_trading"],
        }

    # ── Durable Pending Order API Delegates ──────────────────────────────────

    def reserve_order_intent(self, *args, **kwargs) -> str:
        return self.tracker.reserve_order_intent(*args, **kwargs)

    def confirm_order_submitted(self, *args, **kwargs) -> bool:
        return self.tracker.confirm_order_submitted(*args, **kwargs)

    def get_pending_order(self, *args, **kwargs) -> Optional[Dict[str, Any]]:
        return self.tracker.get_pending_order(*args, **kwargs)

    def get_active_pending_orders(self, *args, **kwargs) -> List[Dict[str, Any]]:
        return self.tracker.get_active_pending_orders(*args, **kwargs)

    def get_active_pending_order_for_symbol(self, *args, **kwargs) -> Optional[Dict[str, Any]]:
        return self.tracker.get_active_pending_order_for_symbol(*args, **kwargs)

    def update_pending_order_status(self, *args, **kwargs) -> bool:
        return self.tracker.update_pending_order_status(*args, **kwargs)

    def record_fill(self, *args, **kwargs) -> FillRecordResult:
        return self.tracker.record_fill(*args, **kwargs)

    def get_order_fills(self, *args, **kwargs) -> List[Dict[str, Any]]:
        return self.tracker.get_order_fills(*args, **kwargs)

    def apply_fill_to_position(self, *args, **kwargs) -> PositionApplicationResult:
        return self.tracker.apply_fill_to_position(*args, **kwargs)

    def get_position_fill_applications(self, *args, **kwargs) -> List[Dict[str, Any]]:
        return self.tracker.get_position_fill_applications(*args, **kwargs)

    # ── Internal Helpers ─────────────────────────────────────────────────────

    def _get_available_margin_checked(self) -> Tuple[Optional[float], Optional[str]]:
        """Query live Paytm broker funds; fail closed when unavailable or invalid."""
        try:
            from broker.paytm.paytm_broker import PaytmBroker
            broker = PaytmBroker()
        except Exception as e:
            return None, f"Broker funds unavailable: broker initialization failed ({e})."

        if not getattr(broker, "is_connected", False):
            return None, "Broker funds unavailable: Paytm broker is disconnected."

        try:
            funds = broker.get_funds()
        except Exception as e:
            return None, f"Broker funds unavailable: get_funds() failed ({e})."

        if funds is None:
            return None, "Broker funds unavailable: get_funds() returned None."

        raw_margin = (
            funds.get("available_margin")
            if isinstance(funds, dict)
            else getattr(funds, "available_margin", None)
        )
        if raw_margin is None or isinstance(raw_margin, bool):
            return None, "Broker funds unavailable: available_margin is missing."

        try:
            margin = float(raw_margin)
        except Exception:
            return None, f"Broker funds unavailable: non-numeric available_margin ({raw_margin!r})."

        if not math.isfinite(margin) or margin <= 0.0:
            return None, f"Broker funds unavailable: invalid available_margin ({raw_margin!r})."

        return margin, None

    def _get_available_margin(self) -> float:
        """Query live Paytm broker funds for reporting; returns 0.0 when unavailable."""
        margin, _ = self._get_available_margin_checked()
        return margin if margin is not None else 0.0

    def _build_risk_report(
        self,
        snap: Dict,
        available_margin: float,
        margin_req: float,
        trade_val: float,
        qty: int,
        request: OrderRiskRequest,
    ) -> Dict:
        return {
            "symbol":             request.symbol,
            "action":             request.action,
            "approved_quantity":  qty,
            "margin_required":    round(margin_req, 2),
            "available_margin":   round(available_margin, 2),
            "trade_value":        round(trade_val, 2),
            "daily_pnl":          round(snap["daily_realized_pnl"], 2),
            "orders_today":       snap["orders_today"],
            "open_trades":        snap["open_trade_count"],
            "total_exposure":     round(snap["total_open_exposure"], 2),
            "consecutive_losses": snap["consecutive_losses"],
        }

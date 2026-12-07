"""
Execution Reconciliation Service
=================================
Dedicated, dependency-injected execution reconciliation engine for RAHUUL_RADAR.

Safely reconciles actual broker order books into:
  1. pending_orders
  2. order_fills (immutable fill evidence via record_fill())
  3. position_fill_applications (idempotent ledger via apply_fill_to_position())
  4. open_positions (actual position state)

Guarantees:
  - Exact order matching: only matches broker orders by exact order_no.
  - Zero heuristic matching: never guesses or auto-associates unmatched orders.
  - Non-regressive fills: rejects stale snapshots that would reduce cumulative filled quantity.
  - Restart-safe recovery: identifies unapplied fills via LEFT JOIN and applies them.
  - Idempotent: repeated snapshots or application cycles cause zero duplicate evidence or positions.
  - Partial fill preservation: captures fills even on CANCELLED or EXPIRED broker orders.
  - UNKNOWN protection: preserves UNKNOWN orders against duplicate dispatch or premature release.
  - Dedicated API order book: uses broker.get_api_order_book() for client_id evidence.
  - Durable identity gate: validates client_id before recording fill evidence.
  - Legacy fill protection: quarantines unverified fills during restart recovery (UNVERIFIED_LEGACY_FILL).
  - Session consistency: aborts on broker instance, client ID, or session token mutation.
  - Isolated: no daemon threads, no live broker execution, no modification of paper_trading.db or daily_state.
"""

import sqlite3
import logging
import math
import time
from datetime import datetime
from decimal import Decimal
from typing import List, Dict, Optional, Any, Tuple, Union, Set
from dataclasses import dataclass, field, asdict

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    FillRecordResult,
    PositionApplicationResult,
    ACTIVE_PENDING_STATES,
    TERMINAL_PENDING_STATES,
)
from broker.models.order import OrderStatus, Order


logger = logging.getLogger("ExecutionReconciliationService")


def _safe_parse_int(val: Any) -> Optional[int]:
    """Strict integer parsing: rejects bools, negatives, NaNs, and fractional values."""
    if val is None or isinstance(val, bool):
        return None
    try:
        if isinstance(val, int):
            return val if val >= 0 else None
        if isinstance(val, float):
            if math.isnan(val) or math.isinf(val) or val < 0:
                return None
            if not val.is_integer():
                return None
            return int(val)
        s = str(val).strip()
        f = float(s)
        if math.isnan(f) or math.isinf(f) or f < 0 or not f.is_integer():
            return None
        return int(f)
    except (ValueError, TypeError):
        return None


def _safe_parse_float(val: Any) -> Optional[float]:
    """Strict float parsing: rejects bools, negatives, NaNs, and infinities."""
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f) or f < 0:
            return None
        return f
    except (ValueError, TypeError):
        return None


def normalize_broker_status(status_val: Any) -> str:
    """Normalizes broker status enum or string into standard lifecycle status."""
    if isinstance(status_val, OrderStatus):
        status_str = status_val.name
    elif status_val is None:
        return "UNKNOWN"
    else:
        status_str = str(status_val).strip().upper()

    if status_str in ("COMPLETE", "COMPLETED", "FILLED"):
        return "FILLED"
    if status_str in ("CANCELLED", "CANCELED", "ORDER_CANCELLED"):
        return "CANCELLED"
    if status_str in ("REJECTED", "RMS_REJECTED", "ORDER_REJECTED", "FAILED"):
        return "REJECTED"
    if status_str in ("EXPIRED",):
        return "EXPIRED"
    if status_str in ("PARTIALLY_FILLED",):
        return "PARTIALLY_FILLED"
    if status_str in ("OPEN", "ORDER_OPEN"):
        return "OPEN"
    if status_str in ("PENDING", "ORDER_PENDING", "SUBMITTED"):
        return "PENDING"
    if status_str in ("TRIGGER_PENDING",):
        return "TRIGGER_PENDING"
    return status_str


@dataclass
class OrderReconciliationResult:
    """Outcome of reconciling a single broker order."""
    order_no: str
    order_intent_id: Optional[str] = None
    symbol: str = ""
    status: str = "UNKNOWN"
    reconciliation_state: str = "PENDING"
    new_fill_recorded: bool = False
    fill_id: Optional[str] = None
    delta_qty: int = 0
    cumulative_filled_qty: int = 0
    applied_to_position: bool = False
    discrepancy_reason: Optional[str] = None
    error_message: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ReconciliationCycleResult:
    """Aggregate summary of an execution reconciliation cycle."""
    success: bool
    reconciled_orders_count: int = 0
    new_fills_count: int = 0
    applied_fills_count: int = 0
    recovered_fills_count: int = 0
    unmatched_broker_orders: List[Dict[str, Any]] = field(default_factory=list)
    discrepancies: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    orders: Dict[str, OrderReconciliationResult] = field(default_factory=dict)
    quarantined_fills: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["orders"] = {k: v.to_dict() if hasattr(v, "to_dict") else v for k, v in self.orders.items()}
        return d


class ExecutionReconciliationService:
    """
    Dedicated, dependency-injected execution reconciliation service.
    
    Orchestrates:
      1. Pre-flight identity verification (broker connection, expected client ID).
      2. Session consistency snapshotting.
      3. Restart recovery: identifies and applies unapplied fills with durable identity evidence.
      4. Broker telemetry normalization: matches orders strictly by exact order_no.
      5. Order-level client identity verification (Paytm client_id vs expected_client_id).
      6. Evidence recording: calls record_fill() with broker client identity metadata.
      7. Position application: calls apply_fill_to_position() to update open_positions.
      8. State synchronization: updates pending order reconciliation state to SYNCHRONIZED.
    """

    PLACEHOLDER_CLIENT_IDS = {
        "YOUR_PAYTM_CLIENT_ID",
        "YOUR_CLIENT_ID",
        "PAYTM_CLIENT_ID",
        "DEFAULT_CLIENT_ID",
        "CLIENT_ID",
        "CHANGE_ME",
        "PRIMARY",
        "NULL",
        "NONE",
    }

    def __init__(
        self,
        broker: Optional[Any] = None,
        order_engine: Optional[Any] = None,
        risk_engine: Optional[Any] = None,
        tracker: Optional[DailyRiskTracker] = None,
        db_path: Optional[str] = None,
        logger: Optional[logging.Logger] = None,
        config: Optional[Any] = None,
        expected_client_id: Optional[str] = None,
        enforce_identity: Optional[bool] = None,
    ):
        if tracker is not None:
            self.tracker = tracker
        elif risk_engine is not None:
            self.tracker = getattr(risk_engine, "tracker", risk_engine)
        else:
            self.tracker = DailyRiskTracker.get_instance(db_path=db_path or "data/risk_state.db")

        self.db_path = getattr(self.tracker, "db_path", db_path or "data/risk_state.db")
        self.broker = broker or getattr(order_engine, "broker", None)
        self.order_engine = order_engine
        self.logger = logger or logging.getLogger("ExecutionReconciliationService")
        self.config = config
        self._explicit_expected_client_id = expected_client_id
        self._enforce_identity_flag = enforce_identity
        self.quarantined_fills: List[Dict[str, Any]] = []

    def _get_db_connection(self) -> sqlite3.Connection:
        """Returns an isolated SQLite connection using the tracker's connection factory if available."""
        if hasattr(self.tracker, "_get_connection"):
            return self.tracker._get_connection(timeout=10.0)
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _sanitize_client_id(self, raw_val: Any) -> Optional[str]:
        """Validates and sanitizes a Paytm trading client_id value."""
        if raw_val is None:
            return None
        s = str(raw_val).strip()
        if not s or s.upper() in self.PLACEHOLDER_CLIENT_IDS:
            return None
        return s

    def _resolve_configured_client_id(self) -> Optional[str]:
        """Resolves expected Paytm trading client ID strictly through configuration hierarchy."""
        if self._explicit_expected_client_id is not None:
            return self._sanitize_client_id(self._explicit_expected_client_id)
        if self.config is not None:
            if hasattr(self.config, "get_paytm_client_id"):
                cid = self._sanitize_client_id(self.config.get_paytm_client_id())
                if cid:
                    return cid
            if hasattr(self.config, "paytm_client_id"):
                cid = self._sanitize_client_id(self.config.paytm_client_id)
                if cid:
                    return cid
            if hasattr(self.config, "paytm") and isinstance(self.config.paytm, dict):
                cid = self._sanitize_client_id(self.config.paytm.get("client_id"))
                if cid:
                    return cid
        if self.broker is not None and hasattr(self.broker, "expected_client_id"):
            cid = self._sanitize_client_id(getattr(self.broker, "expected_client_id", None))
            if cid:
                return cid
        try:
            from config.config import AppConfig
            app_cfg = AppConfig()
            cid = self._sanitize_client_id(app_cfg.get_paytm_client_id())
            if cid:
                return cid
        except Exception:
            pass
        return None

    @property
    def expected_client_id(self) -> Optional[str]:
        return self._resolve_configured_client_id()

    def _is_identity_enforced(self) -> bool:
        """
        Determines whether strict Paytm API order-book identity verification is enforced.
        Enforced when:
          1. Explicit flag self._enforce_identity_flag is True.
          2. A broker is injected (self.broker is not None).
          3. Expected client ID is configured via AppConfig, config, or explicit argument.
        If self.broker is None and no expected_client_id is configured,
        operates in headless unit-test mode for backward compatibility with PH1T test harness.
        """
        if self._enforce_identity_flag is not None:
            return self._enforce_identity_flag
        if self.broker is not None:
            return True
        if self._resolve_configured_client_id() is not None:
            return True
        return False

    def _get_session_token(self) -> Optional[str]:
        """Extracts current session token from broker if available."""
        if self.broker is None:
            return None
        token = getattr(self.broker, "access_token", None) or getattr(self.broker, "read_access_token", None)
        if not token and hasattr(self.broker, "_headers") and isinstance(self.broker._headers, dict):
            token = self.broker._headers.get("x-jwt-token")
        return str(token).strip() if token else None

    def _verify_preflight_identity(self) -> Tuple[bool, Optional[str]]:
        """
        Phase 1: Pre-flight identity verification before processing broker orders.
        Returns (True, None) if passed, or (False, error_message) if failed.
        """
        # 1. Resolve expected client ID from configuration
        expected_id = self._resolve_configured_client_id()
        if not expected_id:
            return False, "Pre-flight check failed: Missing or invalid expected Paytm client_id in configuration."

        # 2. Reject missing, empty, whitespace, or placeholder values (handled by _sanitize_client_id)

        # 3. Verify broker is connected
        if self.broker is None or not getattr(self.broker, "is_connected", False):
            return False, "Pre-flight check failed: Broker is not connected (broker.is_connected is False or broker missing)."

        # 4. Verify broker has expected_client_id property
        if not hasattr(self.broker, "expected_client_id"):
            return False, "Pre-flight check failed: Broker lacks required 'expected_client_id' property."

        # 5. Verify broker.expected_client_id equals configured client ID
        broker_cid = self._sanitize_client_id(getattr(self.broker, "expected_client_id", None))
        if not broker_cid or broker_cid != expected_id:
            return False, f"Pre-flight check failed: Broker expected_client_id '{broker_cid}' does not match configured '{expected_id}'."

        # 6. Verify local supported account mapping: PRIMARY -> configured PAYTM_CLIENT_ID
        # The string PRIMARY is only a local database label. Never compare PRIMARY directly with a broker client_id.
        return True, None

    def _verify_session_consistency(
        self,
        broker_ref: Any,
        expected_client_id_snap: Optional[str],
        session_token_snap: Optional[str],
    ) -> Tuple[bool, Optional[str]]:
        """
        Phase 6: Verifies broker instance, expected client ID, and session token
        have not mutated relative to cycle-start snapshots.
        """
        if self.broker is not broker_ref:
            return False, "Broker session mutation detected: Broker instance changed during reconciliation cycle."

        current_expected_id = self._resolve_configured_client_id()
        if current_expected_id != expected_client_id_snap:
            return False, f"Broker session mutation detected: Expected client_id changed from '{expected_client_id_snap}' to '{current_expected_id}'."

        current_token = self._get_session_token()
        if session_token_snap is not None and current_token != session_token_snap:
            return False, "Broker session mutation detected: Session access token changed during reconciliation cycle."

        return True, None

    def get_unapplied_fills(self) -> List[Dict[str, Any]]:
        """
        Queries order_fills LEFT JOIN position_fill_applications
        to discover fills that were recorded in order_fills but never applied to open_positions.
        Includes PH4A identity evidence columns: broker_client_id, identity_verified, identity_evidence_source.
        """
        conn = self._get_db_connection()
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        try:
            c.execute("""
                SELECT of.fill_id, of.order_intent_id, of.order_no, of.account_id,
                       of.symbol, of.exchange, of.product, of.action, of.delta_qty,
                       of.effective_fill_price, of.observed_at, of.created_at,
                       of.broker_client_id, of.identity_verified, of.identity_evidence_source
                FROM order_fills of
                LEFT JOIN position_fill_applications pfa ON of.fill_id = pfa.fill_id
                WHERE pfa.fill_id IS NULL
                ORDER BY of.created_at ASC, of.fill_id ASC
            """)
            rows = c.fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            self.logger.error(f"Error querying unapplied fills: {e}")
            return []
        finally:
            conn.close()

    def is_order_fully_applied(self, order_identifier: str) -> bool:
        """
        Verifies whether all recorded fills for a pending order have been
        successfully committed in position_fill_applications.
        In identity-enforced mode, requires all fills to have verified identity evidence
        and zero unverified/quarantined fills.
        """
        if not order_identifier:
            return False
        fills = self.tracker.get_order_fills(order_identifier)
        if not fills:
            return True

        if self._is_identity_enforced():
            expected_id = self._resolve_configured_client_id()
            for f in fills:
                if f.get("identity_verified") != 1:
                    return False
                if not f.get("broker_client_id") or f.get("broker_client_id") != expected_id:
                    return False
                if f.get("identity_evidence_source") != "PAYTM_API_ORDER_BOOK":
                    return False

        apps = self.tracker.get_position_fill_applications(identifier=order_identifier)
        applied_fill_ids = {
            a["fill_id"] for a in apps
            if a.get("accounting_status") == "APPLIED" or a.get("status") in ("APPLIED", "ALREADY_APPLIED")
        }
        return all(f["fill_id"] in applied_fill_ids for f in fills)

    def recover_unapplied_fills(self) -> List[PositionApplicationResult]:
        """
        Applies any unapplied fills discovered in the execution evidence ledger
        to open_positions.
        When identity is enforced (Phase 5), strictly validates durable identity evidence:
          - Every unapplied fill must have identity_verified == 1
          - broker_client_id must match configured expected client ID
          - identity_evidence_source must be 'PAYTM_API_ORDER_BOOK'
          - account_id must be 'PRIMARY'
          - Order-level quarantine: if ANY unapplied fill for an order fails, ALL
            unapplied fills for that order are quarantined with UNVERIFIED_LEGACY_FILL.
        """
        unapplied = self.get_unapplied_fills()
        results: List[PositionApplicationResult] = []

        if not unapplied:
            return results

        if not self._is_identity_enforced():
            # Legacy unconfigured recovery mode for backward compatibility with PH1T test harness
            for fill in unapplied:
                fill_id = fill["fill_id"]
                app_res = self.tracker.apply_fill_to_position(fill_id)
                results.append(app_res)

                order_intent_id = fill.get("order_intent_id")
                if app_res.status in ("APPLIED", "ALREADY_APPLIED"):
                    self.logger.info(f"Recovered unapplied fill '{fill_id}' -> {app_res.status}")
                    if order_intent_id and self.is_order_fully_applied(order_intent_id):
                        po = self.tracker.get_pending_order(order_intent_id)
                        if po and po.get("reconciliation_state") != "SYNCHRONIZED":
                            self.tracker.update_pending_order_status(
                                identifier=order_intent_id,
                                status=po["status"],
                                reconciliation_state="SYNCHRONIZED",
                            )
                elif app_res.status == "DISCREPANCY":
                    self.logger.warning(f"Recovery discrepancy on fill '{fill_id}': {app_res.discrepancy_reason}")
                    if order_intent_id:
                        po = self.tracker.get_pending_order(order_intent_id)
                        self.tracker.update_pending_order_status(
                            identifier=order_intent_id,
                            status=po["status"] if po else "UNKNOWN",
                            error_message=f"Discrepancy: {app_res.discrepancy_reason}",
                            reconciliation_state="DISCREPANCY",
                        )
                else:
                    self.logger.error(f"Failed to recover fill '{fill_id}': {app_res.status} ({app_res.discrepancy_reason})")

            return results

        # Strict Phase 5 Recovery
        expected_client_id = self._resolve_configured_client_id()
        if not expected_client_id:
            self.logger.error("Phase 5 recovery blocked: Missing configured client ID.")
            return results

        # 1. Group unapplied fills by order (order_intent_id or order_no)
        order_groups: Dict[str, List[Dict[str, Any]]] = {}
        for fill in unapplied:
            intent_key = str(fill.get("order_intent_id") or fill.get("order_no") or "").strip()
            order_groups.setdefault(intent_key, []).append(fill)

        # 2. Evaluate each order group atomically
        for intent_id, fills in order_groups.items():
            order_unverified = False
            rejection_reasons: List[str] = []

            for f in fills:
                fill_id = f["fill_id"]
                fill_order_no = str(f.get("order_no") or "").strip()
                fill_acc_id = str(f.get("account_id") or "PRIMARY").strip().upper()
                id_verified = f.get("identity_verified")
                broker_cid = f.get("broker_client_id")
                ev_source = f.get("identity_evidence_source")

                # Check 1: identity_verified is exactly integer 1
                if id_verified != 1:
                    order_unverified = True
                    rejection_reasons.append(f"Fill '{fill_id}' identity_verified is {id_verified} (expected 1)")
                    break

                # Check 2: broker_client_id is non-empty string
                if not broker_cid or not isinstance(broker_cid, str) or not broker_cid.strip():
                    order_unverified = True
                    rejection_reasons.append(f"Fill '{fill_id}' broker_client_id is missing or empty")
                    break

                # Check 3: broker_client_id exactly matches currently configured PAYTM_CLIENT_ID
                if broker_cid.strip() != expected_client_id:
                    order_unverified = True
                    rejection_reasons.append(f"Fill '{fill_id}' broker_client_id '{broker_cid}' != configured '{expected_client_id}'")
                    break

                # Check 4: identity_evidence_source is exactly PAYTM_API_ORDER_BOOK
                if ev_source != "PAYTM_API_ORDER_BOOK":
                    order_unverified = True
                    rejection_reasons.append(f"Fill '{fill_id}' evidence source '{ev_source}' != 'PAYTM_API_ORDER_BOOK'")
                    break

                # Check 5: Local account_id maps to PRIMARY
                if fill_acc_id != "PRIMARY":
                    order_unverified = True
                    rejection_reasons.append(f"Fill '{fill_id}' account_id '{fill_acc_id}' != 'PRIMARY'")
                    break

                # Check 6, 7, 8: Corresponding pending order exists, order_no and account_id match
                po = self.tracker.get_pending_order(intent_id)
                if not po:
                    order_unverified = True
                    rejection_reasons.append(f"Fill '{fill_id}' corresponding pending order '{intent_id}' not found")
                    break

                po_order_no = str(po.get("order_no") or "").strip()
                po_acc_id = str(po.get("account_id") or "PRIMARY").strip().upper()
                if fill_order_no and po_order_no and fill_order_no != po_order_no:
                    order_unverified = True
                    rejection_reasons.append(f"Fill '{fill_id}' order_no '{fill_order_no}' != pending '{po_order_no}'")
                    break

                if po_acc_id != "PRIMARY" or po_acc_id != fill_acc_id:
                    order_unverified = True
                    rejection_reasons.append(f"Fill '{fill_id}' account_id '{fill_acc_id}' != pending '{po_acc_id}'")
                    break

            if order_unverified:
                # ORDER-LEVEL GROUP PROTECTION:
                # If an order has multiple unapplied fill rows and any one fails,
                # quarantine all unapplied fills belonging to that order.
                quarantine_msg = f"UNVERIFIED_LEGACY_FILL: Order '{intent_id}' quarantined: {'; '.join(rejection_reasons)}"
                self.logger.warning(quarantine_msg)

                for f in fills:
                    self.quarantined_fills.append(dict(f, quarantine_reason=quarantine_msg))
                    results.append(PositionApplicationResult(
                        success=False,
                        status="DISCREPANCY",
                        fill_id=f["fill_id"],
                        discrepancy_reason=quarantine_msg,
                    ))

                po = self.tracker.get_pending_order(intent_id)
                self.tracker.update_pending_order_status(
                    identifier=intent_id,
                    status=po["status"] if po else "UNKNOWN",
                    reconciliation_state="DISCREPANCY",
                    error_message=quarantine_msg,
                )
                continue

            # Verified historical fills: apply each sequentially
            for f in fills:
                fill_id = f["fill_id"]
                app_res = self.tracker.apply_fill_to_position(fill_id)
                results.append(app_res)
                if app_res.status in ("APPLIED", "ALREADY_APPLIED"):
                    self.logger.info(f"Recovered verified fill '{fill_id}' -> {app_res.status}")
                else:
                    self.logger.error(f"Failed to recover fill '{fill_id}': {app_res.status} ({app_res.discrepancy_reason})")

            # Check if order is fully applied
            if self.is_order_fully_applied(intent_id):
                po = self.tracker.get_pending_order(intent_id)
                if po and po.get("reconciliation_state") != "SYNCHRONIZED":
                    self.tracker.update_pending_order_status(
                        identifier=intent_id,
                        status=po["status"],
                        reconciliation_state="SYNCHRONIZED",
                    )

        return results

    def _extract_broker_order(self, bo: Any) -> Dict[str, Any]:
        """Extracts and normalizes order telemetry from Order dataclass or dictionary."""
        if isinstance(bo, dict):
            order_no = str(bo.get("order_id") or bo.get("order_no") or bo.get("broker_order_id") or "").strip()
            symbol = str(bo.get("symbol") or "").strip().upper()
            action = str(bo.get("action") or bo.get("txn_type") or "").strip().upper()
            raw_status = str(bo.get("raw_status") or bo.get("display_status") or bo.get("status") or "").strip().upper()
            status_val = bo.get("status")
            qty = _safe_parse_int(bo.get("quantity") or bo.get("qty") or bo.get("total_qty"))
            filled_qty = _safe_parse_int(
                bo.get("filled_qty") or bo.get("traded_qty") or bo.get("cumulative_filled_qty") or
                bo.get("filled_quantity") or bo.get("cum_qty")
            )
            pending_qty = _safe_parse_int(
                bo.get("pending_qty") or bo.get("remaining_quantity") or bo.get("unfilled_qty") or
                bo.get("pending_quantity")
            )
            avg_price = _safe_parse_float(
                bo.get("avg_traded_price") or bo.get("avg_fill_price") or bo.get("avg_price") or
                bo.get("average_price") or bo.get("cumulative_avg_price") or bo.get("cum_avg_price") or
                bo.get("price")
            )
            product = bo.get("product")
            raw_exchange = bo.get("exchange")
            account_id = bo.get("account_id")
            raw_client_id = bo.get("client_id") or bo.get("clientId") or bo.get("client_code")
            client_id = str(raw_client_id).strip() if raw_client_id is not None and str(raw_client_id).strip() else None
            timestamp = bo.get("timestamp") or bo.get("order_time") or bo.get("observed_at")
        else:
            order_no = str(getattr(bo, "order_id", None) or getattr(bo, "order_no", None) or "").strip()
            symbol = str(getattr(bo, "symbol", "")).strip().upper()
            action = str(getattr(bo, "action", None) or getattr(bo, "txn_type", None) or "").strip().upper()
            raw_status = str(getattr(bo, "raw_status", None) or "").strip().upper()
            status_val = getattr(bo, "status", None)
            qty = _safe_parse_int(getattr(bo, "qty", None))
            filled_qty = _safe_parse_int(getattr(bo, "filled_qty", None))
            pending_qty = _safe_parse_int(getattr(bo, "pending_qty", None))
            avg_price = _safe_parse_float(getattr(bo, "average_price", None))
            if avg_price is None:
                avg_price = _safe_parse_float(getattr(bo, "price", None))
            product = getattr(bo, "product", None)
            raw_exchange = getattr(bo, "exchange", None)
            account_id = getattr(bo, "account_id", None)
            raw_client_id = getattr(bo, "client_id", None) or getattr(bo, "clientId", None)
            client_id = str(raw_client_id).strip() if raw_client_id is not None and str(raw_client_id).strip() else None
            ts = getattr(bo, "timestamp", None)
            timestamp = ts.isoformat() if hasattr(ts, "isoformat") else str(ts) if ts else None

        # Normalize action
        if action in ("B", "BUY"):
            norm_action = "BUY"
        elif action in ("S", "SELL"):
            norm_action = "SELL"
        else:
            norm_action = action

        # Normalize status
        norm_status = normalize_broker_status(status_val or raw_status)

        # Normalize exchange (preserve exact token for strict validation; never infer from symbol)
        norm_exchange = (
            raw_exchange.strip().upper()
            if isinstance(raw_exchange, str) and raw_exchange.strip()
            else None
        )

        return {
            "order_no": order_no,
            "symbol": symbol,
            "action": norm_action,
            "status": norm_status,
            "raw_status": raw_status,
            "qty": qty,
            "filled_qty": filled_qty,
            "pending_qty": pending_qty,
            "avg_price": avg_price,
            "product": product,
            "exchange": norm_exchange,
            "account_id": account_id,
            "client_id": client_id,
            "timestamp": timestamp,
        }

    def reconcile_broker_orders(
        self,
        broker_orders: List[Any],
        session_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Reconciles a list of broker orders against local pending orders.
        Does NOT auto-associate unmatched orders.
        Strictly enforces Phase 3 and Phase 4 identity verification when active.
        """
        reconciled_orders: Dict[str, OrderReconciliationResult] = {}
        unmatched_broker_orders: List[Dict[str, Any]] = []
        discrepancies: List[Dict[str, Any]] = []
        new_fills_count = 0
        applied_fills_count = 0

        is_identity_active = self._is_identity_enforced()
        expected_client_id = self._resolve_configured_client_id() if is_identity_active else None

        for bo in broker_orders:
            # Check session consistency before processing each order
            if is_identity_active and session_snapshot is not None:
                sess_ok, sess_err = self._verify_session_consistency(
                    broker_ref=session_snapshot.get("broker_ref"),
                    expected_client_id_snap=session_snapshot.get("expected_client_id"),
                    session_token_snap=session_snapshot.get("session_token"),
                )
                if not sess_ok:
                    self.logger.error(sess_err)
                    discrepancies.append({"order_no": "SESSION_MUTATION", "reason": sess_err})
                    break  # Abort remaining order processing immediately!

            extracted = self._extract_broker_order(bo)
            order_no = extracted["order_no"]

            if not order_no:
                self.logger.warning("Skipping broker order snapshot with empty order_no.")
                continue

            # Exact order_no matching
            po = self.tracker.get_pending_order(order_no)
            if po is None:
                # Strictly isolate unmatched broker orders
                unmatched_broker_orders.append({
                    "order_no": order_no,
                    "symbol": extracted["symbol"],
                    "action": extracted["action"],
                    "status": extracted["status"],
                    "filled_qty": extracted["filled_qty"],
                    "client_id": extracted.get("client_id"),
                    "reason": f"No local pending order found matching exact order_no '{order_no}'.",
                })
                continue

            order_intent_id = po["order_intent_id"]
            local_sym = str(po.get("symbol") or "").strip().upper()
            local_act = str(po.get("action") or "").strip().upper()
            broker_sym = extracted["symbol"]
            broker_act = extracted["action"]
            norm_status = extracted["status"]

            # Context Verification
            context_mismatch = False
            if broker_sym and local_sym and broker_sym != local_sym:
                disc_reason = f"Symbol mismatch: broker reported '{broker_sym}', local is '{local_sym}' for order_no '{order_no}'."
                self.logger.error(disc_reason)
                discrepancies.append({"order_no": order_no, "reason": disc_reason})
                self.tracker.update_pending_order_status(
                    identifier=order_intent_id,
                    status=po["status"],
                    reconciliation_state="DISCREPANCY",
                    error_message=disc_reason,
                )
                context_mismatch = True

            if broker_act and local_act and broker_act != local_act:
                disc_reason = f"Action mismatch: broker reported '{broker_act}', local is '{local_act}' for order_no '{order_no}'."
                self.logger.error(disc_reason)
                discrepancies.append({"order_no": order_no, "reason": disc_reason})
                self.tracker.update_pending_order_status(
                    identifier=order_intent_id,
                    status=po["status"],
                    reconciliation_state="DISCREPANCY",
                    error_message=disc_reason,
                )
                context_mismatch = True

            # Product Verification
            broker_prod = extracted.get("product")
            local_prod = po.get("product")
            if broker_prod and local_prod:
                b_p = str(broker_prod).strip().upper()
                l_p = str(local_prod).strip().upper()
                if b_p != l_p:
                    disc_reason = f"Product mismatch: broker reported '{broker_prod}', local is '{local_prod}' for order_no '{order_no}'."
                    self.logger.error(disc_reason)
                    discrepancies.append({"order_no": order_no, "reason": disc_reason})
                    self.tracker.update_pending_order_status(
                        identifier=order_intent_id,
                        status=po["status"],
                        reconciliation_state="DISCREPANCY",
                        error_message=disc_reason,
                    )
                    context_mismatch = True

            # Exchange Verification (strict NSE/BSE identity against pending_orders.exchange)
            broker_exch = extracted.get("exchange")
            raw_local_exch = po.get("exchange")
            local_exch = (
                raw_local_exch.strip().upper()
                if isinstance(raw_local_exch, str) and raw_local_exch.strip()
                else None
            )
            if broker_exch is not None and broker_exch not in ("NSE", "BSE"):
                disc_reason = f"EXCHANGE_IDENTITY_MISMATCH: Unsupported broker exchange '{broker_exch}' for order_no '{order_no}'."
                self.logger.error(disc_reason)
                discrepancies.append({"order_no": order_no, "reason": disc_reason, "error_code": "EXCHANGE_IDENTITY_MISMATCH"})
                self.tracker.update_pending_order_status(
                    identifier=order_intent_id,
                    status=po["status"],
                    reconciliation_state="DISCREPANCY",
                    error_message=disc_reason,
                )
                context_mismatch = True
            elif local_exch is not None and local_exch not in ("NSE", "BSE"):
                disc_reason = f"EXCHANGE_IDENTITY_MISMATCH: Unsupported local exchange '{local_exch}' for order_no '{order_no}'."
                self.logger.error(disc_reason)
                discrepancies.append({"order_no": order_no, "reason": disc_reason, "error_code": "EXCHANGE_IDENTITY_MISMATCH"})
                self.tracker.update_pending_order_status(
                    identifier=order_intent_id,
                    status=po["status"],
                    reconciliation_state="DISCREPANCY",
                    error_message=disc_reason,
                )
                context_mismatch = True
            elif broker_exch and local_exch and broker_exch != local_exch:
                disc_reason = f"EXCHANGE_IDENTITY_MISMATCH: Broker exchange '{broker_exch}' does not match local '{local_exch}' for order_no '{order_no}'."
                self.logger.error(disc_reason)
                discrepancies.append({"order_no": order_no, "reason": disc_reason, "error_code": "EXCHANGE_IDENTITY_MISMATCH"})
                self.tracker.update_pending_order_status(
                    identifier=order_intent_id,
                    status=po["status"],
                    reconciliation_state="DISCREPANCY",
                    error_message=disc_reason,
                )
                context_mismatch = True
            elif is_identity_active and not local_exch:
                disc_reason = f"EXCHANGE_IDENTITY_UNAVAILABLE: Local pending order '{order_no}' is missing expected exchange metadata."
                self.logger.error(disc_reason)
                discrepancies.append({"order_no": order_no, "reason": disc_reason, "error_code": "EXCHANGE_IDENTITY_UNAVAILABLE"})
                self.tracker.update_pending_order_status(
                    identifier=order_intent_id,
                    status=po["status"],
                    reconciliation_state="DISCREPANCY",
                    error_message=disc_reason,
                )
                context_mismatch = True
            elif is_identity_active and local_exch and not broker_exch:
                disc_reason = f"EXCHANGE_IDENTITY_UNAVAILABLE: Broker order '{order_no}' is missing required exchange evidence (expected '{local_exch}')."
                self.logger.error(disc_reason)
                discrepancies.append({"order_no": order_no, "reason": disc_reason, "error_code": "EXCHANGE_IDENTITY_UNAVAILABLE"})
                self.tracker.update_pending_order_status(
                    identifier=order_intent_id,
                    status=po["status"],
                    reconciliation_state="DISCREPANCY",
                    error_message=disc_reason,
                )
                context_mismatch = True

            # Account & Client Identity Verification
            broker_client_id = extracted.get("client_id")
            if is_identity_active:
                # Phase 3: Strict exact order and client ID matching
                local_acc = str(po.get("account_id") or "PRIMARY").strip().upper()
                if local_acc != "PRIMARY":
                    disc_reason = f"ACCOUNT_IDENTITY_MISMATCH: Local pending order account_id '{local_acc}' is not PRIMARY for order_no '{order_no}'."
                    self.logger.error(disc_reason)
                    discrepancies.append({"order_no": order_no, "reason": disc_reason, "error_code": "ACCOUNT_IDENTITY_MISMATCH"})
                    self.tracker.update_pending_order_status(
                        identifier=order_intent_id,
                        status=po["status"],
                        reconciliation_state="DISCREPANCY",
                        error_message=disc_reason,
                    )
                    context_mismatch = True

                elif not broker_client_id:
                    disc_reason = f"ACCOUNT_IDENTITY_UNAVAILABLE: Broker order '{order_no}' is missing required client_id evidence."
                    self.logger.error(disc_reason)
                    discrepancies.append({"order_no": order_no, "reason": disc_reason, "error_code": "ACCOUNT_IDENTITY_UNAVAILABLE"})
                    self.tracker.update_pending_order_status(
                        identifier=order_intent_id,
                        status=po["status"],
                        reconciliation_state="DISCREPANCY",
                        error_message=disc_reason,
                    )
                    context_mismatch = True

                elif broker_client_id != expected_client_id:
                    disc_reason = f"ACCOUNT_IDENTITY_MISMATCH: Broker client_id '{broker_client_id}' does not match expected configured '{expected_client_id}' for order_no '{order_no}'."
                    self.logger.error(disc_reason)
                    discrepancies.append({"order_no": order_no, "reason": disc_reason, "error_code": "ACCOUNT_IDENTITY_MISMATCH"})
                    self.tracker.update_pending_order_status(
                        identifier=order_intent_id,
                        status=po["status"],
                        reconciliation_state="DISCREPANCY",
                        error_message=disc_reason,
                    )
                    context_mismatch = True

            else:
                # Legacy account_id context verification (H1 hotfix compatibility)
                broker_acc = extracted.get("account_id")
                local_acc = po.get("account_id")
                if broker_acc is not None:
                    b_acc_clean = str(broker_acc).strip().upper()
                    l_acc_clean = str(local_acc or "").strip().upper()
                    if not b_acc_clean or not l_acc_clean or b_acc_clean != l_acc_clean:
                        disc_reason = f"Account ID mismatch: broker reported '{broker_acc}', local is '{local_acc}' for order_no '{order_no}'."
                        self.logger.error(disc_reason)
                        discrepancies.append({"order_no": order_no, "reason": disc_reason})
                        self.tracker.update_pending_order_status(
                            identifier=order_intent_id,
                            status=po["status"],
                            reconciliation_state="DISCREPANCY",
                            error_message=disc_reason,
                        )
                        context_mismatch = True

            if context_mismatch:
                reconciled_orders[order_no] = OrderReconciliationResult(
                    order_no=order_no,
                    order_intent_id=order_intent_id,
                    symbol=local_sym,
                    status=po["status"],
                    reconciliation_state="DISCREPANCY",
                    discrepancy_reason="Context verification failed.",
                )
                continue

            # Telemetry comparison
            db_filled_qty = int(po.get("filled_qty") or 0)
            db_avg_price = float(po.get("avg_fill_price") or 0.0)
            db_req_qty = int(po.get("requested_qty") or 0)
            db_status = str(po.get("status") or "").upper()

            bo_filled_qty = extracted["filled_qty"]
            bo_avg_price = extracted["avg_price"]
            bo_pending_qty = extracted["pending_qty"]

            order_res = OrderReconciliationResult(
                order_no=order_no,
                order_intent_id=order_intent_id,
                symbol=local_sym,
                status=db_status,
                reconciliation_state=po.get("reconciliation_state") or "PENDING",
            )

            # Telemetry Reconciliation
            if bo_filled_qty is not None and bo_filled_qty > db_filled_qty:
                # Positive delta fill received
                eff_price = bo_avg_price if bo_avg_price is not None else db_avg_price
                if is_identity_active:
                    fill_res = self.tracker.record_fill(
                        order_identifier=order_intent_id,
                        cumulative_filled_qty=bo_filled_qty,
                        cumulative_avg_price=eff_price,
                        order_no=order_no,
                        observed_at=extracted["timestamp"],
                        raw_status=extracted["raw_status"],
                        broker_client_id=broker_client_id,
                        identity_verified=True,
                        identity_evidence_source="PAYTM_API_ORDER_BOOK",
                    )
                else:
                    fill_res = self.tracker.record_fill(
                        order_identifier=order_intent_id,
                        cumulative_filled_qty=bo_filled_qty,
                        cumulative_avg_price=eff_price,
                        order_no=order_no,
                        observed_at=extracted["timestamp"],
                        raw_status=extracted["raw_status"],
                    )

                if fill_res.success and fill_res.status == "RECORDED" and fill_res.fill_id:
                    new_fills_count += 1
                    order_res.new_fill_recorded = True
                    order_res.fill_id = fill_res.fill_id
                    order_res.delta_qty = fill_res.delta_qty
                    order_res.cumulative_filled_qty = fill_res.cumulative_filled_qty

                    # Apply fill immediately to open_positions
                    app_res = self.tracker.apply_fill_to_position(fill_res.fill_id)
                    if app_res.status in ("APPLIED", "ALREADY_APPLIED"):
                        applied_fills_count += 1
                        order_res.applied_to_position = True

                        # Handle terminal non-filled broker status (e.g. CANCELLED, EXPIRED, REJECTED with partial fill)
                        if norm_status in ("CANCELLED", "EXPIRED", "REJECTED"):
                            self.tracker.update_pending_order_status(
                                identifier=order_intent_id,
                                status=norm_status,
                                remaining_qty=bo_pending_qty,
                                reconciliation_state="SYNCHRONIZED" if self.is_order_fully_applied(order_intent_id) else "PENDING",
                            )
                            order_res.status = norm_status
                            order_res.reconciliation_state = "SYNCHRONIZED" if self.is_order_fully_applied(order_intent_id) else "PENDING"
                        else:
                            updated_po = self.tracker.get_pending_order(order_intent_id)
                            current_st = updated_po["status"] if updated_po else norm_status
                            order_res.status = current_st
                            if self.is_order_fully_applied(order_intent_id):
                                self.tracker.update_pending_order_status(
                                    identifier=order_intent_id,
                                    status=current_st,
                                    reconciliation_state="SYNCHRONIZED",
                                )
                                order_res.reconciliation_state = "SYNCHRONIZED"
                    else:
                        disc_reason = f"Position application failed for fill '{fill_res.fill_id}': {app_res.discrepancy_reason}"
                        self.logger.error(disc_reason)
                        discrepancies.append({"order_no": order_no, "reason": disc_reason})
                        order_res.reconciliation_state = "DISCREPANCY"
                        order_res.discrepancy_reason = disc_reason
                        self.tracker.update_pending_order_status(
                            identifier=order_intent_id,
                            status=db_status,
                            reconciliation_state="DISCREPANCY",
                            error_message=disc_reason,
                        )
                elif fill_res.status == "DISCREPANCY":
                    disc_reason = f"Fill record discrepancy: {fill_res.discrepancy_reason}"
                    self.logger.warning(disc_reason)
                    discrepancies.append({"order_no": order_no, "reason": disc_reason})
                    order_res.reconciliation_state = "DISCREPANCY"
                    order_res.discrepancy_reason = disc_reason

            elif bo_filled_qty is not None and bo_filled_qty < db_filled_qty:
                # Stale snapshot: attempt record_fill to trigger standard discrepancy handling
                fill_res = self.tracker.record_fill(
                    order_identifier=order_intent_id,
                    cumulative_filled_qty=bo_filled_qty,
                    cumulative_avg_price=bo_avg_price or db_avg_price,
                    order_no=order_no,
                    observed_at=extracted["timestamp"],
                    raw_status=extracted["raw_status"],
                )
                disc_reason = f"Stale snapshot: broker reported {bo_filled_qty} fills, local has {db_filled_qty} fills."
                discrepancies.append({"order_no": order_no, "reason": disc_reason})
                order_res.reconciliation_state = "DISCREPANCY"
                order_res.discrepancy_reason = disc_reason

            else:
                # Zero quantity change (DUPLICATE or no fill)
                order_res.cumulative_filled_qty = db_filled_qty

                # Price discrepancy check for same quantity
                if bo_avg_price is not None and abs(bo_avg_price - db_avg_price) > 1e-5 and db_filled_qty > 0:
                    fill_res = self.tracker.record_fill(
                        order_identifier=order_intent_id,
                        cumulative_filled_qty=bo_filled_qty or db_filled_qty,
                        cumulative_avg_price=bo_avg_price,
                        order_no=order_no,
                    )
                    disc_reason = f"Average price changed from {db_avg_price} to {bo_avg_price} without quantity change."
                    discrepancies.append({"order_no": order_no, "reason": disc_reason})
                    order_res.reconciliation_state = "DISCREPANCY"
                    order_res.discrepancy_reason = disc_reason
                else:
                    # Status synchronization for non-fill state transitions
                    if norm_status == "FILLED" and db_filled_qty < db_req_qty:
                        disc_reason = (
                            f"Broker reported status '{norm_status}' for order_no '{order_no}', "
                            f"but verified filled quantity ({db_filled_qty}) is less than requested quantity ({db_req_qty}) "
                            f"(snapshot filled_qty={bo_filled_qty})."
                        )
                        self.logger.warning(disc_reason)
                        discrepancies.append({"order_no": order_no, "reason": disc_reason})
                        self.tracker.update_pending_order_status(
                            identifier=order_intent_id,
                            status=db_status,
                            reconciliation_state="DISCREPANCY",
                            error_message=disc_reason,
                        )
                        order_res.status = db_status
                        order_res.reconciliation_state = "DISCREPANCY"
                        order_res.discrepancy_reason = disc_reason
                    elif norm_status in TERMINAL_PENDING_STATES:
                        if db_status != norm_status:
                            self.tracker.update_pending_order_status(
                                identifier=order_intent_id,
                                status=norm_status,
                                remaining_qty=bo_pending_qty if bo_pending_qty is not None else max(0, db_req_qty - db_filled_qty),
                                reconciliation_state="SYNCHRONIZED" if self.is_order_fully_applied(order_intent_id) else "PENDING",
                            )
                            order_res.status = norm_status
                            order_res.reconciliation_state = "SYNCHRONIZED" if self.is_order_fully_applied(order_intent_id) else "PENDING"
                        else:
                            if self.is_order_fully_applied(order_intent_id) and po.get("reconciliation_state") != "SYNCHRONIZED":
                                self.tracker.update_pending_order_status(
                                    identifier=order_intent_id,
                                    status=db_status,
                                    reconciliation_state="SYNCHRONIZED",
                                )
                                order_res.reconciliation_state = "SYNCHRONIZED"
                    else:
                        if norm_status != db_status and norm_status in ("OPEN", "PENDING", "TRIGGER_PENDING"):
                            self.tracker.update_pending_order_status(
                                identifier=order_intent_id,
                                status=norm_status,
                                remaining_qty=bo_pending_qty if bo_pending_qty is not None else max(0, db_req_qty - db_filled_qty),
                                reconciliation_state="SYNCHRONIZED" if self.is_order_fully_applied(order_intent_id) else "PENDING",
                            )
                            order_res.status = norm_status
                            order_res.reconciliation_state = "SYNCHRONIZED" if self.is_order_fully_applied(order_intent_id) else "PENDING"
                        elif self.is_order_fully_applied(order_intent_id) and po.get("reconciliation_state") != "SYNCHRONIZED":
                            self.tracker.update_pending_order_status(
                                identifier=order_intent_id,
                                status=db_status,
                                reconciliation_state="SYNCHRONIZED",
                            )
                            order_res.reconciliation_state = "SYNCHRONIZED"

            reconciled_orders[order_no] = order_res

        return {
            "reconciled_orders": reconciled_orders,
            "unmatched_broker_orders": unmatched_broker_orders,
            "discrepancies": discrepancies,
            "new_fills_count": new_fills_count,
            "applied_fills_count": applied_fills_count,
        }

    def _fetch_broker_orders(self) -> List[Any]:
        """
        Phase 2: Fetches active orders from broker using dedicated API-key-filtered Order Book
        GET /orders/v1/order-book (broker.get_api_order_book()).
        Preserves raw broker fields and fails closed on errors.
        Does NOT use get_orders() or get_order_book() when identity verification is enforced.
        """
        if self.broker is not None:
            if hasattr(self.broker, "get_api_order_book"):
                try:
                    return self.broker.get_api_order_book()
                except Exception as e:
                    self.logger.error(f"Error fetching Paytm API order book from broker: {e}")
                    raise
            elif not self._is_identity_enforced() and hasattr(self.broker, "get_orders"):
                try:
                    return self.broker.get_orders()
                except Exception as e:
                    self.logger.error(f"Error fetching orders from broker: {e}")
                    raise
        if self.order_engine is not None and hasattr(self.order_engine, "get_order_book") and not self._is_identity_enforced():
            try:
                return self.order_engine.get_order_book()
            except Exception as e:
                self.logger.error(f"Error fetching order book from order engine: {e}")
                raise
        self.logger.warning("No broker or order engine available to fetch live orders.")
        return []

    def run_reconciliation_cycle(
        self,
        broker_orders: Optional[List[Any]] = None,
    ) -> ReconciliationCycleResult:
        """
        Executes a single execution reconciliation cycle.
        
        Sequence:
          0. Phase 1: Pre-flight identity verification (if identity enforced).
          1. Phase 6: Snapshot session state.
          2. Phase 5: Recover unapplied fills with durable identity evidence.
          3. Phase 6: Session consistency check after recovery.
          4. Phase 2: Acquire broker order snapshot via GET /orders/v1/order-book.
          5. Phase 3 & 4: Reconcile broker orders with exact order_no and client ID.
          6. Phase 7: Aggregate and return ReconciliationCycleResult.
        """
        errors: List[str] = []
        recovered_count = 0
        self.quarantined_fills.clear()

        # Step 0: Pre-flight Identity Check
        if self._is_identity_enforced():
            pf_ok, pf_err = self._verify_preflight_identity()
            if not pf_ok:
                self.logger.error(pf_err)
                return ReconciliationCycleResult(
                    success=False,
                    errors=[pf_err],
                    unmatched_broker_orders=[],
                    discrepancies=[],
                    orders={},
                    quarantined_fills=[],
                )

        # Step 1: Snapshot broker session state for consistency checks
        broker_ref = self.broker
        expected_client_id_snap = self._resolve_configured_client_id()
        session_token_snap = self._get_session_token()
        session_snapshot = {
            "broker_ref": broker_ref,
            "expected_client_id": expected_client_id_snap,
            "session_token": session_token_snap,
        }

        # Step 2: Recover unapplied fills (crash-recovery)
        try:
            recovery_results = self.recover_unapplied_fills()
            recovered_count = sum(1 for r in recovery_results if r.status in ("APPLIED", "ALREADY_APPLIED"))
        except Exception as e:
            err_msg = f"Crash recovery of unapplied fills failed: {e}"
            self.logger.error(err_msg)
            errors.append(err_msg)

        # Step 3: Session consistency check post-recovery
        if self._is_identity_enforced():
            sess_ok, sess_err = self._verify_session_consistency(
                broker_ref=broker_ref,
                expected_client_id_snap=expected_client_id_snap,
                session_token_snap=session_token_snap,
            )
            if not sess_ok:
                self.logger.error(sess_err)
                return ReconciliationCycleResult(
                    success=False,
                    recovered_fills_count=recovered_count,
                    errors=errors + [sess_err],
                    quarantined_fills=self.quarantined_fills,
                )

        # Step 4: Acquire broker order snapshot
        orders_to_process = broker_orders
        if orders_to_process is None:
            try:
                orders_to_process = self._fetch_broker_orders()
            except Exception as e:
                err_msg = f"Broker order fetch failed: {e}"
                self.logger.error(err_msg)
                errors.append(err_msg)
                return ReconciliationCycleResult(
                    success=False,
                    recovered_fills_count=recovered_count,
                    errors=errors,
                    quarantined_fills=self.quarantined_fills,
                )

        # Step 5: Reconcile broker orders
        reconciled_res = {
            "reconciled_orders": {},
            "unmatched_broker_orders": [],
            "discrepancies": [],
            "new_fills_count": 0,
            "applied_fills_count": 0,
        }
        try:
            reconciled_res = self.reconcile_broker_orders(
                orders_to_process,
                session_snapshot=session_snapshot if self._is_identity_enforced() else None,
            )
        except Exception as e:
            err_msg = f"Reconcile broker orders cycle failed: {e}"
            self.logger.error(err_msg)
            errors.append(err_msg)

        all_discrepancies = reconciled_res.get("discrepancies", [])
        is_success = (len(errors) == 0 and len(all_discrepancies) == 0 and len(self.quarantined_fills) == 0)

        return ReconciliationCycleResult(
            success=is_success,
            reconciled_orders_count=len(reconciled_res.get("reconciled_orders", {})),
            new_fills_count=reconciled_res.get("new_fills_count", 0),
            applied_fills_count=reconciled_res.get("applied_fills_count", 0),
            recovered_fills_count=recovered_count,
            unmatched_broker_orders=reconciled_res.get("unmatched_broker_orders", []),
            discrepancies=all_discrepancies,
            errors=errors,
            orders=reconciled_res.get("reconciled_orders", {}),
            quarantined_fills=self.quarantined_fills,
        )

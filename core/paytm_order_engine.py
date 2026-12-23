import os
import re
import time
import math
import uuid
import json
import inspect
import sqlite3
import logging
from datetime import datetime
from typing import Dict, List, Optional, Any, Tuple

from broker.paytm.paytm_broker import PaytmBroker
from broker.broker_manager import BrokerManager
from broker.models.order import Order, OrderType, OrderStatus, Funds
from broker.utils.exceptions import (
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

try:
    from core.live_risk_engine import OrderDispatchBlockedError
except ImportError:
    class OrderDispatchBlockedError(Exception):
        pass

logger = logging.getLogger("PaytmOrderEngine")

class PaytmOrderEngine:
    """
    Sprint M5 Production Live Paytm Order Engine.
    Handles preview generation, order execution (Market Buy/Sell, Limit Buy/Sell, SL, SL-M),
    live Paytm order status tracking, and audit logging. No fake order IDs or simulated fallbacks.
    """

    def __init__(self, db_path: str = "data/order_audit_log.db", broker: Optional[Any] = None):
        self.logger = logging.getLogger(self.__class__.__name__)
        self.db_path = db_path
        if broker is not None:
            self.broker = broker
        else:
            self.broker = BrokerManager().get_broker()
        self._init_audit_db()

    def _resolve_authenticated_account_id(self) -> str:
        """
        Fail-closed resolver for the canonical Paytm account identity: PAYTM:<expected_client_id>.
        Never falls back to PRIMARY or unauthenticated/mismatched client IDs.
        """
        if self.broker is None:
            raise BrokerAuthError("Cannot resolve account identity: broker instance is unavailable.")
        if getattr(self.broker, "is_connected", False) is not True:
            raise BrokerAuthError("Cannot resolve account identity: Paytm broker is not authenticated.")

        raw_expected = getattr(self.broker, "expected_client_id", None)
        if not isinstance(raw_expected, str):
            raise BrokerAuthError(
                "Cannot resolve account identity: authenticated broker missing valid expected_client_id."
            )
        client_id = raw_expected.strip()
        if (
            not client_id
            or not re.fullmatch(r"[A-Za-z0-9._-]+", client_id)
            or client_id.upper() in ("PRIMARY", "UNKNOWN", "NONE", "NULL")
        ):
            raise BrokerAuthError("Cannot resolve account identity: invalid expected_client_id.")

        raw_live_id = getattr(self.broker, "client_id", None)
        if isinstance(raw_live_id, str) and raw_live_id.strip() and raw_live_id.strip() != client_id:
            raise BrokerAuthError(
                "Cannot resolve account identity: authenticated broker client_id does not match expected_client_id."
            )

        return f"PAYTM:{client_id}"

    def _init_audit_db(self):
        os.makedirs(os.path.dirname(self.db_path) if os.path.dirname(self.db_path) else ".", exist_ok=True)
        try:
            conn = sqlite3.connect(self.db_path)
            c = conn.cursor()
            c.execute('''
                CREATE TABLE IF NOT EXISTS audit_logs (
                    audit_id TEXT PRIMARY KEY,
                    timestamp TEXT,
                    symbol TEXT,
                    action TEXT,
                    order_type TEXT,
                    quantity INTEGER,
                    price REAL,
                    trigger_price REAL,
                    request_json TEXT,
                    response_json TEXT,
                    http_status INTEGER,
                    latency_ms REAL,
                    status TEXT,
                    order_id TEXT,
                    error_message TEXT
                )
            ''')
            conn.commit()
            conn.close()
        except Exception as e:
            self.logger.error(f"Failed to initialize order audit log DB: {e}")

    def log_audit(
        self,
        symbol: str,
        action: str,
        order_type: str,
        quantity: int,
        price: float,
        trigger_price: float,
        request_data: dict,
        response_data: dict,
        http_status: int,
        latency_ms: float,
        status: str,
        order_id: Optional[str] = None,
        error_message: Optional[str] = None
    ) -> str:
        audit_id = f"AUDIT-{uuid.uuid4().hex[:12].upper()}"
        ts = datetime.now().isoformat()
        try:
            conn = sqlite3.connect(self.db_path)
            c = conn.cursor()
            c.execute('''
                INSERT INTO audit_logs (
                    audit_id, timestamp, symbol, action, order_type, quantity, price, trigger_price,
                    request_json, response_json, http_status, latency_ms, status, order_id, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                audit_id, ts, symbol, action.upper(), order_type.upper(), quantity, price, trigger_price,
                json.dumps(request_data), json.dumps(response_data), http_status, round(latency_ms, 2),
                status.upper(), order_id or "", error_message or ""
            ))
            conn.commit()
            conn.close()
        except Exception as e:
            self.logger.error(f"Failed to write order audit log: {e}")
        return audit_id

    def _safe_log_audit(
        self,
        symbol: str,
        action: str,
        order_type: str,
        quantity: int,
        price: float,
        trigger_price: float,
        request_data: dict,
        response_data: dict,
        http_status: int,
        latency_ms: float,
        status: str,
        order_id: Optional[str] = None,
        error_message: Optional[str] = None
    ) -> Optional[str]:
        """
        Defensive audit logger: logs order failures without ever allowing logging
        exceptions to unblock or mask live order execution failures.
        """
        try:
            return self.log_audit(
                symbol=symbol,
                action=action,
                order_type=order_type,
                quantity=quantity,
                price=price,
                trigger_price=trigger_price,
                request_data=request_data,
                response_data=response_data,
                http_status=http_status,
                latency_ms=latency_ms,
                status=status,
                order_id=order_id,
                error_message=error_message
            )
        except Exception as log_err:
            self.logger.error(f"Audit log recording failed (order remains blocked): {log_err}")
            return None

    def get_audit_logs(self, limit: int = 50) -> List[Dict[str, Any]]:
        logs = []
        try:
            conn = sqlite3.connect(self.db_path)
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute("SELECT * FROM audit_logs ORDER BY timestamp DESC LIMIT ?", (limit,))
            for r in c.fetchall():
                logs.append({
                    "audit_id": r["audit_id"],
                    "timestamp": r["timestamp"],
                    "symbol": r["symbol"],
                    "action": r["action"],
                    "order_type": r["order_type"],
                    "quantity": r["quantity"],
                    "price": r["price"],
                    "trigger_price": r["trigger_price"],
                    "request": json.loads(r["request_json"] or "{}"),
                    "response": json.loads(r["response_json"] or "{}"),
                    "http_status": r["http_status"],
                    "latency_ms": r["latency_ms"],
                    "status": r["status"],
                    "order_id": r["order_id"],
                    "error_message": r["error_message"]
                })
            conn.close()
        except Exception as e:
            self.logger.error(f"Failed to fetch audit logs: {e}")
        return logs

    def _get_verified_market_price(self, symbol: str) -> float:
        """
        Retrieves and validates verified live market price through the broker-level quote contract.
        Fails closed if the broker is unavailable, get_verified_quote is unsupported, or the quote
        does not satisfy strict live verification criteria. Never fabricates a fallback price.
        """
        if self.broker is None:
            raise BrokerException("Broker is unavailable or unconfigured in BrokerManager.")

        if not hasattr(self.broker, "get_verified_quote") or not callable(self.broker.get_verified_quote):
            raise BrokerException(
                f"Broker {type(self.broker).__name__} does not implement get_verified_quote(). "
                "Market pricing cannot be verified."
            )

        try:
            quote = self.broker.get_verified_quote(symbol)
        except (BrokerException, TokenExpiredError, NetworkTimeoutError, InvalidSymbolError):
            raise
        except Exception as e:
            raise BrokerException(f"Failed to retrieve verified quote for {symbol}: {e}") from e

        if quote is None:
            raise BrokerException(f"Verified quote retrieval for {symbol} returned None.")

        # Validate required BrokerQuote attributes
        price = getattr(quote, "price", None)
        if price is None or isinstance(price, bool):
            raise BrokerException(f"Market quote price for {symbol} is missing or non-numeric: {price!r}")
        try:
            price_val = float(price)
        except (ValueError, TypeError) as e:
            raise BrokerException(f"Market quote price for {symbol} is non-numeric: {price!r}") from e

        if not math.isfinite(price_val) or price_val <= 0.0:
            raise BrokerException(f"Market quote price for {symbol} is non-positive or non-finite: {price_val}")

        is_live_verified = getattr(quote, "is_live_verified", False)
        if is_live_verified is not True:
            source = getattr(quote, "source", "UNKNOWN")
            reason = getattr(quote, "reason", "UNVERIFIED")
            raise BrokerException(
                f"Market quote for {symbol} failed live verification: source={source}, reason={reason}"
            )

        source = str(getattr(quote, "source", "") or "").upper()
        if not source or source in ("UNKNOWN", "UNAVAILABLE", "PAYTM_SOURCE_UNKNOWN", "YAHOO_SECONDARY"):
            raise BrokerException(
                f"Market quote for {symbol} has ineligible or unknown source: {source}"
            )

        timestamp = getattr(quote, "timestamp", None)
        if timestamp is None:
            raise BrokerException(f"Market quote for {symbol} is missing timestamp.")

        is_stale = getattr(quote, "is_stale", True)
        if is_stale is not False:
            raise BrokerException(f"Market quote for {symbol} is marked stale.")

        return price_val

    def generate_order_preview(
        self,
        symbol: str,
        action: str,
        quantity: int,
        order_type_str: str,
        price: float = 0.0,
        trigger_price: float = 0.0,
        product: str = "I"
    ) -> Dict[str, Any]:
        """
        Task 2: Order Preview before execution.
        Computes estimated margin, brokerage, statutory taxes, and total cost.
        Never fabricates a 100.0 fallback price.
        """
        symbol_clean = symbol.upper().replace(".NS", "")
        action_clean = action.upper()
        if action_clean not in ("BUY", "SELL"):
            raise ValueError(f"Invalid action: {action}. Must be BUY or SELL.")

        if quantity <= 0:
            raise ValueError("Quantity must be greater than zero.")

        order_type_clean = order_type_str.upper()

        # Resolve price safely according to order type without synthetic fallbacks
        if order_type_clean == "LIMIT":
            if price <= 0.0 or not math.isfinite(price):
                raise ValueError(f"LIMIT order preview requires a valid positive price. Received: {price}")
            ref_price = float(price)

        elif order_type_clean in ("SL", "STOP_LOSS"):
            if price <= 0.0 or not math.isfinite(price):
                raise ValueError(f"SL order preview requires a valid positive limit price. Received: {price}")
            if trigger_price <= 0.0 or not math.isfinite(trigger_price):
                raise ValueError(f"SL order preview requires a valid positive trigger price. Received: {trigger_price}")
            ref_price = float(price)

        elif order_type_clean in ("SL-M", "SL_M", "STOP_LOSS_MARKET"):
            if trigger_price <= 0.0 or not math.isfinite(trigger_price):
                raise ValueError(f"SL-M order preview requires a valid positive trigger price. Received: {trigger_price}")
            try:
                ref_price = self._get_verified_market_price(symbol_clean)
            except Exception as e:
                raise ValueError(f"Cannot generate order preview for SL-M order: verified market price unavailable ({e})") from e

        else:  # MARKET
            if price > 0.0 and math.isfinite(price):
                ref_price = float(price)
            else:
                try:
                    ref_price = self._get_verified_market_price(symbol_clean)
                except Exception as e:
                    raise ValueError(f"Cannot generate order preview for MARKET order: verified market price unavailable ({e})") from e

        if ref_price <= 0.0 or not math.isfinite(ref_price):
            raise ValueError(f"Cannot generate order preview: resolved price is non-positive or invalid ({ref_price}).")

        trade_value = ref_price * quantity
        # Paytm Intraday Margin (5x leverage = 20% margin) vs Delivery (100%)
        margin_pct = 0.20 if product.upper() in ("I", "INTRADAY") else 1.0
        estimated_margin = trade_value * margin_pct

        # Paytm Brokerage: ₹20 per executed order or 0.05% (whichever is lower)
        brokerage = min(20.0, trade_value * 0.0005)
        stt_charges = (trade_value * 0.00025) if action_clean == "SELL" else 0.0
        transaction_charges = trade_value * 0.0000345
        gst = (brokerage + transaction_charges) * 0.18
        sebi_charges = trade_value * 0.000001
        total_taxes = round(brokerage + stt_charges + transaction_charges + gst + sebi_charges, 2)
        total_cost = round(estimated_margin + total_taxes, 2)

        return {
            "symbol": symbol_clean,
            "exchange": "NSE",
            "action": action_clean,
            "order_type": order_type_str.upper(),
            "product": "INTRADAY" if product.upper() in ("I", "INTRADAY") else "DELIVERY",
            "quantity": quantity,
            "price": round(ref_price, 2),
            "trigger_price": round(trigger_price, 2),
            "trade_value": round(trade_value, 2),
            "estimated_margin": round(estimated_margin, 2),
            "brokerage": round(brokerage, 2),
            "taxes_and_charges": total_taxes,
            "total_cost": total_cost,
            "timestamp": datetime.now().isoformat()
        }

    def execute_live_order(
        self,
        symbol: str,
        action: str,
        quantity: int,
        order_type_str: str,
        price: float = 0.0,
        trigger_price: float = 0.0,
        product: str = "I",
        stop_loss: float = 0.0,
        atr: float = 0.0,
        sector: str = "GENERAL",
        sizing_method: str = "FIXED_QUANTITY",
        exchange: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Execute Live Order with Paytm API.
        Risk Engine validation is mandatory before any order reaches the broker.
        No simulated trading, no fake order IDs. Surface actual Paytm errors.
        Guarantees dedup_lock release in finally block on any broker exception.
        """
        start_time = time.time()
        raw_sym = str(symbol or "").strip().upper()
        if not raw_sym:
            raise OrderPlacementError(f"Invalid symbol for live order: {symbol!r}")
        suffix_exchange = "NSE" if raw_sym.endswith(".NS") else ("BSE" if raw_sym.endswith(".BO") else None)
        symbol_clean = raw_sym.replace(".NS", "").replace(".BO", "")
        if not symbol_clean:
            raise OrderPlacementError(f"Invalid symbol for live order: {symbol!r}")

        if exchange is not None:
            if not isinstance(exchange, str) or not exchange.strip():
                raise OrderPlacementError(f"Invalid exchange: {exchange!r}. Must be 'NSE' or 'BSE'.")
            explicit_exchange = exchange.strip().upper()
            if explicit_exchange not in ("NSE", "BSE"):
                raise OrderPlacementError(f"Unsupported exchange: {exchange!r}. Must be 'NSE' or 'BSE'.")
            if suffix_exchange is not None and explicit_exchange != suffix_exchange:
                raise OrderPlacementError(
                    f"Conflicting exchange identity: symbol '{raw_sym}' implies '{suffix_exchange}' "
                    f"but explicit exchange is '{explicit_exchange}'."
                )
            resolved_exchange = explicit_exchange
        else:
            resolved_exchange = suffix_exchange or "NSE"

        action_clean = action.upper()
        order_type_clean = order_type_str.upper()
        dedup_lock = None
        risk_engine_ref = None

        if self.broker is None:
            raise BrokerAuthError("PaytmBroker is unavailable or unconfigured in BrokerManager. Missing required credentials.")

        # ── Pre-trade price verification & reference price resolution ──────
        try:
            if order_type_clean == "LIMIT":
                if price <= 0.0 or not math.isfinite(price):
                    raise OrderPlacementError(f"LIMIT order requires a valid positive price. Received: {price}")
                risk_price = float(price)

            elif order_type_clean in ("SL", "STOP_LOSS"):
                if price <= 0.0 or not math.isfinite(price):
                    raise OrderPlacementError(f"SL order requires a valid positive limit price. Received: {price}")
                if trigger_price <= 0.0 or not math.isfinite(trigger_price):
                    raise OrderPlacementError(f"SL order requires a valid positive trigger price. Received: {trigger_price}")
                risk_price = float(price)

            elif order_type_clean in ("SL-M", "SL_M", "STOP_LOSS_MARKET"):
                if trigger_price <= 0.0 or not math.isfinite(trigger_price):
                    raise OrderPlacementError(f"SL-M order requires a valid positive trigger price. Received: {trigger_price}")
                risk_price = self._get_verified_market_price(symbol_clean)

            else:  # MARKET
                if price > 0.0 and math.isfinite(price):
                    risk_price = float(price)
                else:
                    risk_price = self._get_verified_market_price(symbol_clean)

            if risk_price <= 0.0 or not math.isfinite(risk_price):
                raise OrderPlacementError(f"Invalid non-positive risk reference price ({risk_price}) for {symbol_clean}")

        except Exception as price_err:
            err_msg = f"Pre-trade price verification failed: {price_err}"
            self.logger.error(f"Live order blocked: {err_msg}")
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity,
                              "price": price, "error": err_msg},
                response_data={"error": str(price_err)},
                http_status=400, latency_ms=(time.time() - start_time) * 1000.0,
                status="PRICE_VERIFICATION_FAILED", error_message=err_msg
            )
            raise OrderPlacementError(err_msg) from price_err

        # ── MANDATORY: Fail-Closed Risk Engine Gate (Step 1 Remediation) ──────
        # 1. Initialize Risk Engine
        try:
            from core.live_risk_engine import (
                LiveRiskEngine,
                OrderRiskRequest,
                RiskDecision,
                OrderDispatchBlockedError,
            )
            risk_engine = LiveRiskEngine.get_instance()
            if risk_engine is None or not hasattr(risk_engine, "validate_order"):
                raise RuntimeError("LiveRiskEngine instance is invalid or uninitialized.")
            risk_engine_ref = risk_engine
        except Exception as init_err:
            err_msg = f"Risk Engine initialization failed: {init_err}"
            self.logger.error(f"Live order blocked: {err_msg}")
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity,
                              "price": price, "error": err_msg},
                response_data={"error": str(init_err)},
                http_status=500, latency_ms=(time.time() - start_time) * 1000.0,
                status="RISK_GATE_ERROR", error_message=err_msg
            )
            raise RuntimeError(f"RISK_GATE_ERROR: {err_msg}") from init_err

        # 2. Construct OrderRiskRequest and validate
        try:
            risk_request = OrderRiskRequest(
                symbol=symbol_clean,
                action=action_clean,
                quantity=quantity,
                price=risk_price,
                stop_loss=stop_loss,
                atr=atr,
                sector=sector,
                product=product,
                order_type=order_type_clean,
                sizing_method=sizing_method,
            )
            risk_result = risk_engine.validate_order(risk_request)
        except Exception as val_err:
            err_msg = f"Risk validation execution failed: {val_err}"
            self.logger.error(f"Live order blocked: {err_msg}")
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity,
                              "price": price, "error": err_msg},
                response_data={"error": str(val_err)},
                http_status=500, latency_ms=(time.time() - start_time) * 1000.0,
                status="RISK_GATE_ERROR", error_message=err_msg
            )
            raise RuntimeError(f"RISK_GATE_ERROR: {err_msg}") from val_err

        # 3. Validate risk_result structure
        if risk_result is None or not hasattr(risk_result, "is_approved"):
            err_msg = "Risk validation returned null or malformed result."
            self.logger.error(f"Live order blocked: {err_msg}")
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity, "price": price},
                response_data={"error": err_msg},
                http_status=500, latency_ms=(time.time() - start_time) * 1000.0,
                status="RISK_GATE_ERROR", error_message=err_msg
            )
            raise RuntimeError(f"RISK_GATE_ERROR: {err_msg}")

        # 4. Check approval flag and reasons
        if risk_result.is_approved is not True:
            if risk_result.is_approved is False:
                reasons_list = getattr(risk_result, "reasons", [])
                if isinstance(reasons_list, (list, tuple)):
                    reasons_str = "; ".join(str(r) for r in reasons_list)
                else:
                    reasons_str = str(reasons_list)
                if not reasons_str:
                    reasons_str = "Risk validation rejected the order without explicit reasons."
                self.logger.error(f"Risk Engine REJECTED order {symbol_clean} {action_clean}: {reasons_str}")
                self._safe_log_audit(
                    symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                    quantity=quantity, price=price, trigger_price=trigger_price,
                    request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity,
                                  "price": price, "risk_reasons": reasons_list},
                    response_data={"risk_decision": getattr(risk_result, "decision", "REJECTED"), "reasons": reasons_list},
                    http_status=400, latency_ms=(time.time() - start_time) * 1000.0,
                    status="RISK_REJECTED", error_message=reasons_str
                )
                raise ValueError(f"RISK_REJECTED: {reasons_str}")
            else:
                err_msg = f"Non-boolean approval status: {type(risk_result.is_approved).__name__} ({risk_result.is_approved!r})"
                self.logger.error(f"Live order blocked: {err_msg}")
                self._safe_log_audit(
                    symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                    quantity=quantity, price=price, trigger_price=trigger_price,
                    request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity, "price": price},
                    response_data={"error": err_msg},
                    http_status=500, latency_ms=(time.time() - start_time) * 1000.0,
                    status="RISK_GATE_ERROR", error_message=err_msg
                )
                raise RuntimeError(f"RISK_GATE_ERROR: {err_msg}")

        # 5. Validate approved quantity
        approved_qty = getattr(risk_result, "approved_quantity", None)
        if approved_qty is None or isinstance(approved_qty, bool) or not isinstance(approved_qty, int) or approved_qty <= 0:
            err_msg = f"Invalid approved quantity: {approved_qty!r} (must be a positive integer)."
            self.logger.error(f"Live order blocked: {err_msg}")
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity, "price": price},
                response_data={"error": err_msg, "approved_quantity": str(approved_qty)},
                http_status=400, latency_ms=(time.time() - start_time) * 1000.0,
                status="RISK_GATE_ERROR", error_message=err_msg
            )
            raise ValueError(f"RISK_GATE_ERROR: {err_msg}")

        if approved_qty > quantity:
            err_msg = f"Approved quantity ({approved_qty}) exceeds requested quantity ({quantity})."
            self.logger.error(f"Live order blocked: {err_msg}")
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity, "price": price},
                response_data={"error": err_msg, "approved_quantity": approved_qty, "requested_quantity": quantity},
                http_status=400, latency_ms=(time.time() - start_time) * 1000.0,
                status="RISK_GATE_ERROR", error_message=err_msg
            )
            raise ValueError(f"RISK_GATE_ERROR: {err_msg}")

        # Use validated approved quantity for the broker request
        quantity = approved_qty

        # Resolve risk tracker instance for locks and durable reservations
        target_tracker = None
        if risk_engine and hasattr(risk_engine, "tracker") and risk_engine.tracker:
            target_tracker = risk_engine.tracker
        else:
            try:
                from core.live_risk_engine import DailyRiskTracker
                target_tracker = DailyRiskTracker.get_instance()
            except Exception:
                target_tracker = None

        if target_tracker is None:
            raise RuntimeError("Risk Engine tracker is missing or None.")

        # 5B. Resolve canonical authenticated account identity (fail-closed, no PRIMARY fallback)
        try:
            resolved_account_id = self._resolve_authenticated_account_id()
        except BrokerAuthError as id_err:
            err_msg = str(id_err)
            self.logger.error(f"Live order blocked: {err_msg}")
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity, "price": price},
                response_data={"error": err_msg},
                http_status=401, latency_ms=(time.time() - start_time) * 1000.0,
                status="ACCOUNT_IDENTITY_ERROR", error_message=err_msg,
            )
            raise

        # 6. Acquire transient in-flight duplicate-prevention lock
        try:
            dedup_lock = target_tracker.lock_order(symbol_clean, action_clean, quantity, price)
            if not dedup_lock or not isinstance(dedup_lock, str) or not dedup_lock.strip():
                raise RuntimeError(f"Invalid or empty lock identifier returned: {dedup_lock!r}")
        except Exception as lock_err:
            dedup_lock = None
            err_msg = f"Duplicate prevention lock acquisition failed: {lock_err}"
            self.logger.error(f"Live order blocked: {err_msg}")
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity, "price": price},
                response_data={"error": str(lock_err)},
                http_status=500, latency_ms=(time.time() - start_time) * 1000.0,
                status="RISK_LOCK_ERROR", error_message=err_msg
            )
            raise RuntimeError(f"RISK_LOCK_ERROR: {err_msg}") from lock_err

        # 6B. Pre-dispatch durable reservation (Step 1D-R3B2)
        order_intent_id = None
        try:
            order_intent_id = target_tracker.reserve_order_intent(
                symbol=symbol_clean,
                action=action_clean,
                quantity=quantity,
                price=price,
                order_type=order_type_clean,
                product=product,
                trigger_price=trigger_price,
                exchange=resolved_exchange,
                account_id=resolved_account_id,
                stop_loss=stop_loss,
                sector=sector,
            )
        except Exception as res_err:
            err_msg = f"Durable order intent reservation failed: {res_err}"
            self.logger.error(f"Live order blocked: {err_msg}")
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity, "price": price},
                response_data={"error": str(res_err)},
                http_status=400, latency_ms=(time.time() - start_time) * 1000.0,
                status="RISK_GATE_ERROR", error_message=err_msg
            )
            raise RuntimeError(f"RISK_GATE_ERROR: {err_msg}") from res_err
        # ─────────────────────────────────────────────────────────────────────

        req_payload = {
            "symbol": symbol_clean,
            "action": action_clean,
            "quantity": quantity,
            "order_type": order_type_clean,
            "price": price,
            "trigger_price": trigger_price,
            "product": product,
            "exchange": resolved_exchange,
            "account_id": resolved_account_id,
        }

        # Map string to OrderType Enum
        if order_type_clean == "LIMIT":
            ot_enum = OrderType.LIMIT
        elif order_type_clean in ("SL", "STOP_LOSS"):
            ot_enum = OrderType.STOP_LOSS
        elif order_type_clean in ("SL-M", "SL_M", "STOP_LOSS_MARKET"):
            ot_enum = OrderType.STOP_LOSS_MARKET
        else:
            ot_enum = OrderType.MARKET

        order_no = None

        # Persist SUBMITTING state immediately before broker dispatch
        try:
            target_tracker.update_pending_order_status(order_intent_id, "SUBMITTING")
        except Exception as sub_err:
            self.logger.warning(f"Failed to update intent {order_intent_id} to SUBMITTING: {sub_err}")

        try:
            if self.broker is None:
                raise BrokerAuthError("PaytmBroker is unavailable or unconfigured in BrokerManager. Missing required credentials.")

            if not self.broker.is_connected:
                self.broker.connect()

            if risk_engine_ref is None or not callable(getattr(risk_engine_ref, "order_dispatch_guard", None)):
                raise OrderDispatchBlockedError("Order dispatch guard is missing or unavailable on Risk Engine.")

            place_kwargs = {
                "symbol": symbol_clean,
                "qty": quantity,
                "order_type": ot_enum,
                "price": price,
                "trigger_price": trigger_price,
                "action": action_clean,
                "product": product,
            }
            try:
                place_sig = inspect.signature(self.broker.place_order)
                if "exchange" in place_sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in place_sig.parameters.values()
                ):
                    place_kwargs["exchange"] = resolved_exchange
            except (ValueError, TypeError):
                place_kwargs["exchange"] = resolved_exchange

            with risk_engine_ref.order_dispatch_guard(dedup_lock):
                order_no = self.broker.place_order(**place_kwargs)
            latency_ms = (time.time() - start_time) * 1000.0

            # Associate broker order_no with durable intent (Phase C)
            confirmed_in_db = True
            if order_intent_id and order_no:
                try:
                    confirm_ok = target_tracker.confirm_order_submitted(order_intent_id, order_no)
                    if not confirm_ok:
                        confirmed_in_db = False
                        self.logger.critical(
                            f"Broker accepted order ({order_no}) for intent {order_intent_id}, "
                            f"but confirm_order_submitted failed! Marking UNKNOWN for reconciliation."
                        )
                        target_tracker.update_pending_order_status(
                            order_intent_id,
                            "UNKNOWN",
                            reconciliation_state="PENDING_RECONCILIATION",
                            error_message=f"Broker order_no={order_no} accepted but confirmation persistence failed"
                        )
                except Exception as conf_err:
                    confirmed_in_db = False
                    self.logger.critical(
                        f"Exception confirming order submission ({order_no}) for intent {order_intent_id}: {conf_err}. "
                        f"Attempting to mark UNKNOWN."
                    )
                    try:
                        target_tracker.update_pending_order_status(
                            order_intent_id,
                            "UNKNOWN",
                            reconciliation_state="PENDING_RECONCILIATION",
                            error_message=f"Broker order_no={order_no} accepted but confirmation raised: {conf_err}"
                        )
                    except Exception as mark_err:
                        self.logger.error(f"Failed to mark order {order_intent_id} UNKNOWN: {mark_err}")

            # NOTE: Premature position registration REMOVED (Phase E).
            # register_order_executed() is NOT called here.
            # Actual positions are created only upon confirmed exchange fill reconciliation.

            res_payload = {
                "status": "success" if confirmed_in_db else "unknown",
                "order_no": order_no,
                "order_intent_id": order_intent_id,
                "exchange": resolved_exchange,
                "confirmed_in_db": bool(confirmed_in_db),
            }
            audit_id = self.log_audit(
                symbol=symbol_clean,
                action=action_clean,
                order_type=order_type_clean,
                quantity=quantity,
                price=price,
                trigger_price=trigger_price,
                request_data=req_payload,
                response_data=res_payload,
                http_status=200 if confirmed_in_db else 500,
                latency_ms=latency_ms,
                status="SUCCESS" if confirmed_in_db else "UNKNOWN",
                order_id=order_no
            )

            # Telegram event: emit ORDER_SUBMITTED on confirmed association;
            # emit ORDER_SUBMISSION_UNKNOWN if broker accepted but local confirmation failed.
            if confirmed_in_db:
                try:
                    self._dispatch_telegram_order_event("ORDER_SUBMITTED", {
                        "symbol": symbol_clean,
                        "action": action_clean,
                        "quantity": quantity,
                        "price": price,
                        "order_id": order_no,
                        "order_intent_id": order_intent_id
                    })
                except Exception as tg_err:
                    self.logger.warning(f"Telegram order submission event dispatch failed: {tg_err}")
            else:
                try:
                    self._dispatch_telegram_order_event("ORDER_SUBMISSION_UNKNOWN", {
                        "symbol": symbol_clean,
                        "action": action_clean,
                        "quantity": quantity,
                        "price": price,
                        "order_id": order_no,
                        "order_intent_id": order_intent_id,
                        "reason": f"Broker order accepted ({order_no}) but local confirmation persistence failed. Awaiting order-book reconciliation."
                    })
                except Exception as tg_err:
                    self.logger.warning(f"Telegram ambiguous submission event dispatch failed: {tg_err}")

            return {
                "success": bool(confirmed_in_db),
                "order_id": order_no,
                "order_intent_id": order_intent_id,
                "status": "SUBMITTED" if confirmed_in_db else "UNKNOWN",
                "reconciliation_state": "SUBMITTED" if confirmed_in_db else "PENDING_RECONCILIATION",
                "symbol": symbol_clean,
                "action": action_clean,
                "quantity": quantity,
                "price": price,
                "exchange": resolved_exchange,
                "audit_id": audit_id,
                "latency_ms": round(latency_ms, 2),
                "timestamp": datetime.now().isoformat()
            }

        except OrderDispatchBlockedError as dispatch_err:
            latency_ms = (time.time() - start_time) * 1000.0
            err_msg = f"Order dispatch blocked by risk gate: {dispatch_err}"
            self.logger.warning(f"Live order dispatch rejected: {err_msg}")
            if order_intent_id and target_tracker:
                try:
                    target_tracker.update_pending_order_status(
                        order_intent_id, "REJECTED",
                        error_message=f"Dispatch blocked by risk gate: {dispatch_err}"
                    )
                except Exception as st_err:
                    self.logger.error(f"Failed to update intent {order_intent_id} status: {st_err}")
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data=req_payload, response_data={"error": str(dispatch_err)},
                http_status=400, latency_ms=latency_ms,
                status="DISPATCH_BLOCKED", error_message=err_msg
            )
            self._dispatch_telegram_order_event("ORDER_REJECTED", {"symbol": symbol_clean, "reason": err_msg})
            raise dispatch_err
        except BrokerAuthError as e:
            latency_ms = (time.time() - start_time) * 1000.0
            err_message = f"Broker Auth Error: {e}"
            if order_intent_id and target_tracker:
                try:
                    target_tracker.update_pending_order_status(
                        order_intent_id, "REJECTED",
                        error_message=err_message
                    )
                except Exception as st_err:
                    self.logger.error(f"Failed to update intent {order_intent_id} status: {st_err}")
            self.log_audit(symbol_clean, action_clean, order_type_clean, quantity, price, trigger_price,
                           req_payload, {"error": str(e)}, 401, latency_ms, "AUTH_ERROR", error_message=err_message)
            self._dispatch_telegram_order_event("ORDER_REJECTED", {"symbol": symbol_clean, "reason": err_message})
            raise e
        except TokenExpiredError as e:
            latency_ms = (time.time() - start_time) * 1000.0
            err_message = f"Token Expired: {e}"
            if order_intent_id and target_tracker:
                try:
                    target_tracker.update_pending_order_status(
                        order_intent_id, "REJECTED",
                        error_message=err_message
                    )
                except Exception as st_err:
                    self.logger.error(f"Failed to update intent {order_intent_id} status: {st_err}")
            self.log_audit(symbol_clean, action_clean, order_type_clean, quantity, price, trigger_price,
                           req_payload, {"error": str(e)}, 401, latency_ms, "EXPIRED", error_message=err_message)
            self._dispatch_telegram_order_event("ORDER_REJECTED", {"symbol": symbol_clean, "reason": err_message})
            raise e
        except InsufficientFundsError as e:
            latency_ms = (time.time() - start_time) * 1000.0
            err_message = f"Insufficient Funds: {e}"
            if order_intent_id and target_tracker:
                try:
                    target_tracker.update_pending_order_status(
                        order_intent_id, "REJECTED",
                        error_message=err_message
                    )
                except Exception as st_err:
                    self.logger.error(f"Failed to update intent {order_intent_id} status: {st_err}")
            self.log_audit(symbol_clean, action_clean, order_type_clean, quantity, price, trigger_price,
                           req_payload, {"error": str(e)}, 400, latency_ms, "REJECTED", error_message=err_message)
            self._dispatch_telegram_order_event("ORDER_REJECTED", {"symbol": symbol_clean, "reason": err_message})
            raise e
        except MarketClosedError as e:
            latency_ms = (time.time() - start_time) * 1000.0
            err_message = f"Market Closed: {e}"
            if order_intent_id and target_tracker:
                try:
                    target_tracker.update_pending_order_status(
                        order_intent_id, "REJECTED",
                        error_message=err_message
                    )
                except Exception as st_err:
                    self.logger.error(f"Failed to update intent {order_intent_id} status: {st_err}")
            self.log_audit(symbol_clean, action_clean, order_type_clean, quantity, price, trigger_price,
                           req_payload, {"error": str(e)}, 400, latency_ms, "REJECTED", error_message=err_message)
            self._dispatch_telegram_order_event("ORDER_REJECTED", {"symbol": symbol_clean, "reason": err_message})
            raise e
        except InvalidSymbolError as e:
            latency_ms = (time.time() - start_time) * 1000.0
            err_message = f"Invalid Symbol: {e}"
            if order_intent_id and target_tracker:
                try:
                    target_tracker.update_pending_order_status(
                        order_intent_id, "REJECTED",
                        error_message=err_message
                    )
                except Exception as st_err:
                    self.logger.error(f"Failed to update intent {order_intent_id} status: {st_err}")
            self.log_audit(symbol_clean, action_clean, order_type_clean, quantity, price, trigger_price,
                           req_payload, {"error": str(e)}, 400, latency_ms, "REJECTED", error_message=err_message)
            self._dispatch_telegram_order_event("ORDER_REJECTED", {"symbol": symbol_clean, "reason": err_message})
            raise e
        except NetworkTimeoutError as e:
            latency_ms = (time.time() - start_time) * 1000.0
            err_message = f"Timeout: {e}"
            if order_intent_id and target_tracker:
                try:
                    target_tracker.update_pending_order_status(
                        order_intent_id,
                        "UNKNOWN",
                        reconciliation_state="PENDING_RECONCILIATION",
                        error_message=err_message
                    )
                except Exception as st_err:
                    self.logger.error(f"Failed to update intent {order_intent_id} status: {st_err}")
            self.log_audit(symbol_clean, action_clean, order_type_clean, quantity, price, trigger_price,
                           req_payload, {"error": str(e)}, 408, latency_ms, "TIMEOUT", error_message=err_message)
            # Ambiguous outcome: do NOT dispatch ORDER_REJECTED. Emit ORDER_SUBMISSION_UNKNOWN.
            try:
                self._dispatch_telegram_order_event("ORDER_SUBMISSION_UNKNOWN", {
                    "symbol": symbol_clean,
                    "action": action_clean,
                    "quantity": quantity,
                    "price": price,
                    "order_intent_id": order_intent_id,
                    "reason": "Broker submission outcome is unknown (Network Timeout). Awaiting order-book reconciliation."
                })
            except Exception as tg_err:
                self.logger.warning(f"Telegram timeout alert dispatch failed: {tg_err}")
            raise e
        except Exception as e:
            latency_ms = (time.time() - start_time) * 1000.0
            err_message = str(e)
            if order_intent_id and target_tracker:
                try:
                    target_tracker.update_pending_order_status(
                        order_intent_id,
                        "UNKNOWN",
                        reconciliation_state="PENDING_RECONCILIATION",
                        error_message=f"Ambiguous placement failure: {err_message}"
                    )
                except Exception as st_err:
                    self.logger.error(f"Failed to update intent {order_intent_id} status: {st_err}")
            self.log_audit(symbol_clean, action_clean, order_type_clean, quantity, price, trigger_price,
                           req_payload, {"error": str(e)}, 500, latency_ms, "FAILED", error_message=err_message)
            if order_intent_id:
                try:
                    self._dispatch_telegram_order_event("ORDER_SUBMISSION_UNKNOWN", {
                        "symbol": symbol_clean,
                        "action": action_clean,
                        "quantity": quantity,
                        "price": price,
                        "order_intent_id": order_intent_id,
                        "reason": f"Broker submission outcome is unknown ({err_message}). Awaiting order-book reconciliation."
                    })
                except Exception as tg_err:
                    self.logger.warning(f"Telegram ambiguous failure alert dispatch failed: {tg_err}")
            raise e
        finally:
            if dedup_lock:
                try:
                    rel_tracker = target_tracker
                    if rel_tracker is None:
                        if risk_engine_ref and hasattr(risk_engine_ref, "tracker") and risk_engine_ref.tracker:
                            rel_tracker = risk_engine_ref.tracker
                        else:
                            from core.live_risk_engine import LiveRiskEngine
                            re_inst = LiveRiskEngine.get_instance()
                            if re_inst and hasattr(re_inst, "tracker"):
                                rel_tracker = re_inst.tracker
                    if rel_tracker and hasattr(rel_tracker, "release_order_lock"):
                        rel_tracker.release_order_lock(dedup_lock)
                except Exception as rel_err:
                    self.logger.debug(f"Error releasing dedup_lock: {rel_err}")

    def execute_protective_exit(
        self,
        symbol: str,
        quantity: int,
        order_type_str: str = "MARKET",
        price: float = 0.0,
        trigger_price: float = 0.0,
        product: str = "I",
        exchange: str = "NSE",
        sector: str = "GENERAL",
    ) -> Dict[str, Any]:
        """
        Execute a verified protective SELL exit/reduction for an existing confirmed long position.
        Uses LiveRiskEngine.authorize_protective_exit() and protective_exit_dispatch_guard(),
        enforcing atomic durable SELL reservation even when Kill Switch is active without
        resetting Kill Switch or re-enabling auto_trading.
        """
        start_time = time.time()
        if not symbol or not isinstance(symbol, str) or not symbol.strip():
            raise OrderPlacementError(f"Invalid symbol for protective exit: {symbol!r}")
        symbol_clean = symbol.strip().upper().replace(".NS", "").replace(".BO", "")

        if quantity is None or isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise OrderPlacementError(f"Protective exit requires positive integer quantity. Received: {quantity!r}")

        norm_product = str(product or "I").strip().upper()
        if norm_product not in ("I", "C"):
            raise OrderPlacementError(f"Invalid product type {product!r}. Must be 'I' or 'C'.")

        norm_exchange = str(exchange or "NSE").strip().upper()
        if norm_exchange not in ("NSE", "BSE"):
            raise OrderPlacementError(f"Invalid exchange {exchange!r}. Must be 'NSE' or 'BSE'.")

        order_type_clean = str(order_type_str or "MARKET").strip().upper()
        action_clean = "SELL"
        dedup_lock = None
        order_intent_id = None
        target_tracker = None
        risk_engine_ref = None

        if self.broker is None:
            raise BrokerAuthError("PaytmBroker is unavailable or unconfigured in BrokerManager. Missing required credentials.")

        # 1. Pre-trade reference price verification
        try:
            if order_type_clean == "LIMIT":
                if price <= 0.0 or not math.isfinite(price):
                    raise OrderPlacementError(f"LIMIT order requires a valid positive price. Received: {price}")
                risk_price = float(price)
            elif order_type_clean in ("SL", "STOP_LOSS"):
                if price <= 0.0 or not math.isfinite(price):
                    raise OrderPlacementError(f"SL order requires a valid positive limit price. Received: {price}")
                if trigger_price <= 0.0 or not math.isfinite(trigger_price):
                    raise OrderPlacementError(f"SL order requires a valid positive trigger price. Received: {trigger_price}")
                risk_price = float(price)
            elif order_type_clean in ("SL-M", "SL_M", "STOP_LOSS_MARKET"):
                if trigger_price <= 0.0 or not math.isfinite(trigger_price):
                    raise OrderPlacementError(f"SL-M order requires a valid positive trigger price. Received: {trigger_price}")
                risk_price = self._get_verified_market_price(symbol_clean)
            else:
                if price > 0.0 and math.isfinite(price):
                    risk_price = float(price)
                else:
                    risk_price = self._get_verified_market_price(symbol_clean)

            if risk_price <= 0.0 or not math.isfinite(risk_price):
                raise OrderPlacementError(f"Invalid non-positive risk reference price ({risk_price}) for {symbol_clean}")
        except Exception as price_err:
            err_msg = f"Protective exit price verification failed: {price_err}"
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity, "price": price, "error": err_msg},
                response_data={"error": str(price_err)},
                http_status=400, latency_ms=(time.time() - start_time) * 1000.0,
                status="PRICE_VERIFICATION_FAILED", error_message=err_msg,
            )
            raise OrderPlacementError(err_msg) from price_err

        # 2. Risk Engine & protective-exit authorization
        try:
            from core.live_risk_engine import (
                DailyRiskTracker,
                LiveRiskEngine,
                OrderDispatchBlockedError,
                OrderRiskRequest,
            )
            risk_engine = LiveRiskEngine.get_instance()
            if risk_engine is None or not hasattr(risk_engine, "authorize_protective_exit"):
                raise RuntimeError("LiveRiskEngine instance is invalid or lacks authorize_protective_exit().")
            risk_engine_ref = risk_engine
            resolved_account_id = self._resolve_authenticated_account_id()
            risk_result = risk_engine.authorize_protective_exit(
                OrderRiskRequest(
                    symbol=symbol_clean,
                    action=action_clean,
                    quantity=quantity,
                    price=risk_price,
                    sector=sector,
                    product=norm_product,
                    order_type=order_type_clean,
                    account_id=resolved_account_id,
                )
            )
        except Exception as auth_err:
            err_msg = f"Protective exit authorization failed: {auth_err}"
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity, "price": price},
                response_data={"error": str(auth_err)},
                http_status=500, latency_ms=(time.time() - start_time) * 1000.0,
                status="RISK_GATE_ERROR", error_message=err_msg,
            )
            raise RuntimeError(f"RISK_GATE_ERROR: {err_msg}") from auth_err

        if getattr(risk_result, "is_approved", None) is not True:
            reasons_list = getattr(risk_result, "reasons", [])
            reasons_str = "; ".join(str(r) for r in reasons_list) if isinstance(reasons_list, (list, tuple)) else str(reasons_list)
            reasons_str = reasons_str or "Protective exit rejected by LiveRiskEngine."
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=quantity, price=price, trigger_price=trigger_price,
                request_data={"symbol": symbol_clean, "action": action_clean, "quantity": quantity, "price": price, "risk_reasons": reasons_list},
                response_data={"risk_decision": getattr(risk_result, "decision", "REJECTED"), "reasons": reasons_list},
                http_status=400, latency_ms=(time.time() - start_time) * 1000.0,
                status="RISK_REJECTED", error_message=reasons_str,
            )
            raise ValueError(f"RISK_REJECTED: {reasons_str}")

        approved_qty = int(getattr(risk_result, "approved_quantity", 0))
        if approved_qty <= 0 or approved_qty > quantity:
            raise ValueError(f"RISK_GATE_ERROR: Invalid approved protective exit quantity {approved_qty!r}.")

        target_tracker = getattr(risk_engine_ref, "tracker", None) or DailyRiskTracker.get_instance()
        if target_tracker is None:
            raise RuntimeError("Risk Engine tracker is missing or None.")

        req_payload = {
            "symbol": symbol_clean,
            "action": action_clean,
            "quantity": approved_qty,
            "order_type": order_type_clean,
            "price": price,
            "trigger_price": trigger_price,
            "product": norm_product,
            "exchange": norm_exchange,
            "account_id": resolved_account_id,
            "protective_exit": True,
        }

        if order_type_clean == "LIMIT":
            ot_enum = OrderType.LIMIT
        elif order_type_clean in ("SL", "STOP_LOSS"):
            ot_enum = OrderType.STOP_LOSS
        elif order_type_clean in ("SL-M", "SL_M", "STOP_LOSS_MARKET"):
            ot_enum = OrderType.STOP_LOSS_MARKET
        else:
            ot_enum = OrderType.MARKET

        try:
            # 3. Transient dedup lock + atomic durable SELL reservation
            try:
                dedup_lock = target_tracker.lock_order(symbol_clean, action_clean, approved_qty, price)
                if not dedup_lock or not isinstance(dedup_lock, str) or not dedup_lock.strip():
                    raise RuntimeError(f"Invalid lock identifier: {dedup_lock!r}")
            except Exception as lock_err:
                dedup_lock = None
                err_msg = f"Duplicate protective exit lock failed: {lock_err}"
                self._safe_log_audit(
                    symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                    quantity=approved_qty, price=price, trigger_price=trigger_price,
                    request_data=req_payload, response_data={"error": str(lock_err)},
                    http_status=500, latency_ms=(time.time() - start_time) * 1000.0,
                    status="RISK_LOCK_ERROR", error_message=err_msg,
                )
                raise RuntimeError(f"RISK_LOCK_ERROR: {err_msg}") from lock_err

            try:
                order_intent_id = target_tracker.reserve_order_intent(
                    symbol=symbol_clean,
                    action=action_clean,
                    quantity=approved_qty,
                    price=price,
                    order_type=order_type_clean,
                    product=norm_product,
                    trigger_price=trigger_price,
                    exchange=norm_exchange,
                    account_id=resolved_account_id,
                    sector=sector,
                )
            except Exception as res_err:
                err_msg = f"Durable protective exit reservation failed: {res_err}"
                self._safe_log_audit(
                    symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                    quantity=approved_qty, price=price, trigger_price=trigger_price,
                    request_data=req_payload, response_data={"error": str(res_err)},
                    http_status=400, latency_ms=(time.time() - start_time) * 1000.0,
                    status="RISK_GATE_ERROR", error_message=err_msg,
                )
                raise RuntimeError(f"RISK_GATE_ERROR: {err_msg}") from res_err

            try:
                target_tracker.update_pending_order_status(order_intent_id, "SUBMITTING")
            except Exception as sub_err:
                self.logger.warning(f"Failed to update protective exit intent {order_intent_id} to SUBMITTING: {sub_err}")

            if not self.broker.is_connected:
                self.broker.connect()

            if not callable(getattr(risk_engine_ref, "protective_exit_dispatch_guard", None)):
                raise OrderDispatchBlockedError("Protective exit dispatch guard is unavailable on Risk Engine.")

            with risk_engine_ref.protective_exit_dispatch_guard(
                dedup_lock, symbol_clean, approved_qty, account_id=resolved_account_id
            ):
                order_no = self.broker.place_order(
                    symbol=symbol_clean,
                    qty=approved_qty,
                    order_type=ot_enum,
                    price=price,
                    trigger_price=trigger_price,
                    action=action_clean,
                    product=norm_product,
                    exchange=norm_exchange,
                )

            if not order_no or not str(order_no).strip():
                raise OrderPlacementError("Broker returned empty order_no for protective exit.")

            latency_ms = (time.time() - start_time) * 1000.0
            confirmed_in_db = True
            try:
                if not target_tracker.confirm_order_submitted(order_intent_id, order_no):
                    confirmed_in_db = False
                    target_tracker.update_pending_order_status(
                        order_intent_id,
                        "UNKNOWN",
                        reconciliation_state="PENDING_RECONCILIATION",
                        error_message=f"Broker order_no={order_no} accepted but confirmation persistence failed",
                    )
            except Exception as conf_err:
                confirmed_in_db = False
                try:
                    target_tracker.update_pending_order_status(
                        order_intent_id,
                        "UNKNOWN",
                        reconciliation_state="PENDING_RECONCILIATION",
                        error_message=f"Broker order_no={order_no} accepted but confirmation raised: {conf_err}",
                    )
                except Exception:
                    pass

            res_payload = {
                "status": "success",
                "order_no": order_no,
                "order_intent_id": order_intent_id,
                "protective_exit": True,
            }
            audit_id = self.log_audit(
                symbol=symbol_clean,
                action=action_clean,
                order_type=order_type_clean,
                quantity=approved_qty,
                price=price,
                trigger_price=trigger_price,
                request_data=req_payload,
                response_data=res_payload,
                http_status=200,
                latency_ms=latency_ms,
                status="SUCCESS",
                order_id=order_no,
            )

            return {
                "success": True,
                "order_id": order_no,
                "order_intent_id": order_intent_id,
                "status": "SUBMITTED" if confirmed_in_db else "UNKNOWN",
                "symbol": symbol_clean,
                "action": action_clean,
                "quantity": approved_qty,
                "price": risk_price,
                "product": norm_product,
                "exchange": norm_exchange,
                "audit_id": audit_id,
                "latency_ms": round(latency_ms, 2),
                "timestamp": datetime.now().isoformat(),
            }

        except (
            OrderDispatchBlockedError,
            BrokerAuthError,
            TokenExpiredError,
            InsufficientFundsError,
            MarketClosedError,
            InvalidSymbolError,
            OrderPlacementError,
        ) as known_err:
            latency_ms = (time.time() - start_time) * 1000.0
            if order_intent_id and target_tracker:
                try:
                    target_tracker.update_pending_order_status(
                        order_intent_id,
                        "REJECTED",
                        error_message=str(known_err),
                    )
                except Exception:
                    pass
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=approved_qty, price=price, trigger_price=trigger_price,
                request_data=req_payload, response_data={"error": str(known_err)},
                http_status=400, latency_ms=latency_ms,
                status="REJECTED", error_message=str(known_err),
            )
            raise
        except Exception as unknown_err:
            latency_ms = (time.time() - start_time) * 1000.0
            if order_intent_id and target_tracker:
                try:
                    target_tracker.update_pending_order_status(
                        order_intent_id,
                        "UNKNOWN",
                        reconciliation_state="PENDING_RECONCILIATION",
                        error_message=f"Protective exit raised ambiguous error: {unknown_err}",
                    )
                except Exception:
                    pass
            self._safe_log_audit(
                symbol=symbol_clean, action=action_clean, order_type=order_type_clean,
                quantity=approved_qty, price=price, trigger_price=trigger_price,
                request_data=req_payload, response_data={"error": str(unknown_err)},
                http_status=500, latency_ms=latency_ms,
                status="UNKNOWN", error_message=str(unknown_err),
            )
            raise
        finally:
            if dedup_lock and target_tracker and hasattr(target_tracker, "release_order_lock"):
                try:
                    target_tracker.release_order_lock(dedup_lock)
                except Exception as rel_err:
                    self.logger.debug(f"Error releasing protective exit dedup_lock: {rel_err}")

    def _dispatch_telegram_order_event(self, event_type: str, details: Dict[str, Any]):
        try:
            from core.telegram_intelligence import TelegramIntelligence
            intel = TelegramIntelligence.get_instance()
            msg = intel.format_order_event_alert(event_type, details)
            tg_token = os.environ.get('TELEGRAM_BOT_TOKEN', '')
            tg_chat = os.environ.get('TELEGRAM_CHAT_ID', '')
            if not tg_token or not tg_chat:
                try:
                    with open("config.json") as f:
                        c_json = json.load(f)
                        tg_token = tg_token or c_json.get("telegram_token", "")
                        tg_chat = tg_chat or c_json.get("telegram_chat_id", "")
                except Exception:
                    pass
            if tg_token and tg_chat:
                from telegram_controller import send_message
                send_message(str(tg_token), str(tg_chat), msg)
        except Exception as e:
            self.logger.warning(f"Telegram order alert dispatch skipped: {e}")

    def get_order_book(self) -> List[Dict[str, Any]]:
        if self.broker is None:
            raise BrokerAuthError("PaytmBroker is unavailable or unconfigured in BrokerManager. Missing required credentials.")
        if not self.broker.is_connected:
            self.broker.connect()
        orders = self.broker.get_orders()
        result = []
        for o in orders:
            result.append({
                "order_id": o.order_id,
                "symbol": o.symbol,
                "quantity": o.qty,
                "order_type": o.order_type.value,
                "price": o.price,
                "trigger_price": o.trigger_price,
                "status": o.status.value,
                "timestamp": o.timestamp.isoformat() if hasattr(o, "timestamp") and o.timestamp else datetime.now().isoformat(),
                "action": getattr(o, "action", None),
                "filled_qty": getattr(o, "filled_qty", None),
                "pending_qty": getattr(o, "pending_qty", None),
                "average_price": getattr(o, "average_price", None),
                "raw_status": getattr(o, "raw_status", None),
            })
        return result

    def get_trade_book(self) -> List[Dict[str, Any]]:
        if self.broker is None:
            raise BrokerAuthError("PaytmBroker is unavailable or unconfigured in BrokerManager. Missing required credentials.")
        if not self.broker.is_connected:
            self.broker.connect()
        return self.broker.get_trade_book()

    def cancel_live_order(self, order_id: str) -> bool:
        if self.broker is None:
            raise BrokerAuthError("PaytmBroker is unavailable or unconfigured in BrokerManager. Missing required credentials.")
        start_time = time.time()
        try:
            if not self.broker.is_connected:
                self.broker.connect()
            res = self.broker.cancel_order(order_id)
            latency_ms = (time.time() - start_time) * 1000.0
            self.log_audit(
                symbol="", action="CANCEL", order_type="", quantity=0, price=0.0, trigger_price=0.0,
                request_data={"order_id": order_id}, response_data={"cancelled": res},
                http_status=200, latency_ms=latency_ms, status="CANCELLED", order_id=order_id
            )
            return res
        except Exception as e:
            latency_ms = (time.time() - start_time) * 1000.0
            self.log_audit(
                symbol="", action="CANCEL", order_type="", quantity=0, price=0.0, trigger_price=0.0,
                request_data={"order_id": order_id}, response_data={"error": str(e)},
                http_status=500, latency_ms=latency_ms, status="FAILED", order_id=order_id, error_message=str(e)
            )
            raise e

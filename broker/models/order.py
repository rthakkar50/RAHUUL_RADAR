from dataclasses import dataclass
from typing import Optional, Dict, Any
from enum import Enum
from datetime import datetime

class OrderType(Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP_LOSS = "SL"
    STOP_LOSS_MARKET = "SL-M"

class OrderStatus(Enum):
    PENDING = "PENDING"
    OPEN = "OPEN"
    COMPLETE = "COMPLETE"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    TRIGGER_PENDING = "TRIGGER_PENDING"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    UNKNOWN = "UNKNOWN"

    @property
    def is_terminal(self) -> bool:
        return self in (
            OrderStatus.COMPLETE,
            OrderStatus.COMPLETED,
            OrderStatus.REJECTED,
            OrderStatus.CANCELLED,
        )

    @property
    def is_known_active(self) -> bool:
        return self in (
            OrderStatus.PENDING,
            OrderStatus.OPEN,
            OrderStatus.TRIGGER_PENDING,
            OrderStatus.PARTIALLY_FILLED,
        )

@dataclass
class Order:
    order_id: str
    symbol: str
    qty: int
    order_type: OrderType
    price: float
    trigger_price: float
    status: OrderStatus
    timestamp: datetime
    filled_qty: Optional[int] = None
    pending_qty: Optional[int] = None
    average_price: Optional[float] = None
    raw_status: Optional[str] = None
    action: Optional[str] = None
    # Broker-provided trading client identifier; does not imply verified session identity
    client_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """
        Serializes Order dataclass to dictionary including telemetry and client_id.
        """
        return {
            "order_id": self.order_id,
            "symbol": self.symbol,
            "qty": self.qty,
            "order_type": self.order_type.value if isinstance(self.order_type, OrderType) else str(self.order_type),
            "price": self.price,
            "trigger_price": self.trigger_price,
            "status": self.status.value if isinstance(self.status, OrderStatus) else str(self.status),
            "timestamp": self.timestamp.isoformat() if hasattr(self.timestamp, "isoformat") else str(self.timestamp),
            "filled_qty": self.filled_qty,
            "pending_qty": self.pending_qty,
            "average_price": self.average_price,
            "raw_status": self.raw_status,
            "action": self.action,
            "client_id": self.client_id,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Order":
        """
        Deserializes a dictionary into an Order dataclass.
        Supports legacy dictionaries that lack client_id, filled_qty, or telemetry.
        """
        raw_ot = data.get("order_type")
        if isinstance(raw_ot, OrderType):
            ot = raw_ot
        elif isinstance(raw_ot, str):
            try:
                ot = OrderType(raw_ot)
            except ValueError:
                ot = OrderType[raw_ot] if raw_ot in OrderType.__members__ else OrderType.LIMIT
        else:
            ot = OrderType.LIMIT

        raw_st = data.get("status")
        if isinstance(raw_st, OrderStatus):
            st = raw_st
        elif isinstance(raw_st, str):
            try:
                st = OrderStatus(raw_st)
            except ValueError:
                st = OrderStatus[raw_st] if raw_st in OrderStatus.__members__ else OrderStatus.UNKNOWN
        else:
            st = OrderStatus.UNKNOWN

        raw_ts = data.get("timestamp")
        if isinstance(raw_ts, datetime):
            ts = raw_ts
        elif isinstance(raw_ts, str):
            try:
                ts = datetime.fromisoformat(raw_ts)
            except Exception:
                ts = datetime.now()
        else:
            ts = datetime.now()

        return cls(
            order_id=str(data.get("order_id") or data.get("order_no") or ""),
            symbol=str(data.get("symbol") or ""),
            qty=int(data.get("qty") or data.get("quantity") or 0),
            order_type=ot,
            price=float(data.get("price") or 0.0),
            trigger_price=float(data.get("trigger_price") or 0.0),
            status=st,
            timestamp=ts,
            filled_qty=data.get("filled_qty"),
            pending_qty=data.get("pending_qty"),
            average_price=data.get("average_price"),
            raw_status=data.get("raw_status"),
            action=data.get("action"),
            client_id=data.get("client_id"),
        )

@dataclass
class Position:
    symbol: str
    qty: int
    avg_price: float
    ltp: float
    realized_pnl: float
    unrealized_pnl: float
    
    @property
    def total_pnl(self) -> float:
        return self.realized_pnl + self.unrealized_pnl

@dataclass
class Funds:
    available_margin: float
    used_margin: float
    available_cash: float
    collateral: float

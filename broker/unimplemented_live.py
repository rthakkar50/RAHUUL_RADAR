"""Fail-closed helpers for broker adapters that are not live-capable."""

from typing import List, NoReturn

from .models.order import Funds, Order, OrderType, Position
from .utils.exceptions import BrokerAuthError, OrderPlacementError


class UnimplementedLiveBrokerMixin:
    """Blocks live money operations on stub broker adapters."""

    broker_display_name: str = "Unsupported broker"
    supports_live_holdings: bool = False
    supports_live_funds: bool = False

    def _reject_live(self, operation: str) -> NoReturn:
        raise BrokerAuthError(
            f"{self.broker_display_name} live {operation} is not implemented. "
            "Only Paytm Money is supported for live trading and account data."
        )

    def connect(self) -> bool:
        self._reject_live("connect")

    def login(self, credentials: dict) -> bool:
        self._reject_live("login")

    def refresh_token(self) -> bool:
        self._reject_live("refresh_token")

    def get_funds(self) -> Funds:
        self._reject_live("get_funds")

    def get_margin(self, symbol: str) -> float:
        self._reject_live("get_margin")

    def get_holdings(self) -> List[Position]:
        self._reject_live("get_holdings")

    def get_positions(self) -> List[Position]:
        self._reject_live("get_positions")

    def get_orders(self) -> List[Order]:
        self._reject_live("get_orders")

    def place_order(
        self,
        symbol: str,
        qty: int,
        order_type: OrderType,
        price: float = 0.0,
        trigger_price: float = 0.0,
    ) -> str:
        raise OrderPlacementError(
            f"{self.broker_display_name} live place_order is not implemented. "
            "Only Paytm Money is supported for live trading."
        )

    def modify_order(self, order_id: str, new_qty: int, new_price: float = 0.0) -> bool:
        raise OrderPlacementError(
            f"{self.broker_display_name} live modify_order is not implemented."
        )

    def cancel_order(self, order_id: str) -> bool:
        raise OrderPlacementError(
            f"{self.broker_display_name} live cancel_order is not implemented."
        )

    def square_off(self, symbol: str) -> bool:
        raise OrderPlacementError(
            f"{self.broker_display_name} live square_off is not implemented."
        )

    def get_ltp(self, symbol: str) -> float:
        self._reject_live("get_ltp")
        return 0.0

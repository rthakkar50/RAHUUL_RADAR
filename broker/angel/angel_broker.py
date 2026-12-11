from ..base.base_broker import BaseBroker
from ..unimplemented_live import UnimplementedLiveBrokerMixin


class AngelBroker(UnimplementedLiveBrokerMixin, BaseBroker):
    """Placeholder adapter — live Angel One trading is not implemented."""

    broker_display_name = "Angel One"

    def __init__(self):
        self.client_id = None
        self.auth_token = None

    def disconnect(self):
        self.auth_token = None

    def logout(self) -> bool:
        self.auth_token = None
        return True

    def get_profile(self) -> dict:
        return {"broker": "Angel One", "client_id": self.client_id, "live_supported": False}

    def search_symbol(self, query: str) -> list:
        return []

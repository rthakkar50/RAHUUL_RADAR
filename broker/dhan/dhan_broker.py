from ..base.base_broker import BaseBroker
from ..unimplemented_live import UnimplementedLiveBrokerMixin


class DhanBroker(UnimplementedLiveBrokerMixin, BaseBroker):
    """Placeholder adapter — live Dhan trading is not implemented."""

    broker_display_name = "Dhan"

    def __init__(self):
        self.client_id = None
        self.access_token = None

    def disconnect(self):
        self.access_token = None

    def logout(self) -> bool:
        self.access_token = None
        return True

    def get_profile(self) -> dict:
        return {"broker": "Dhan", "client_id": self.client_id, "live_supported": False}

    def search_symbol(self, query: str) -> list:
        return []

from ..base.base_broker import BaseBroker
from ..unimplemented_live import UnimplementedLiveBrokerMixin


class ZerodhaBroker(UnimplementedLiveBrokerMixin, BaseBroker):
    """Placeholder adapter — live Zerodha trading is not implemented."""

    broker_display_name = "Zerodha"

    def __init__(self):
        self.api_key = None
        self.access_token = None

    def disconnect(self):
        self.access_token = None

    def logout(self) -> bool:
        self.access_token = None
        return True

    def get_profile(self) -> dict:
        return {"broker": "Zerodha", "client_id": self.api_key, "live_supported": False}

    def search_symbol(self, query: str) -> list:
        return []

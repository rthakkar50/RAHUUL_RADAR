from ..base.base_broker import BaseBroker
from ..unimplemented_live import UnimplementedLiveBrokerMixin


class FyersBroker(UnimplementedLiveBrokerMixin, BaseBroker):
    """Placeholder adapter — live Fyers trading is not implemented."""

    broker_display_name = "Fyers"

    def __init__(self):
        self.app_id = None
        self.access_token = None

    def disconnect(self):
        self.access_token = None

    def logout(self) -> bool:
        self.access_token = None
        return True

    def get_profile(self) -> dict:
        return {"broker": "Fyers", "client_id": self.app_id, "live_supported": False}

    def search_symbol(self, query: str) -> list:
        return []

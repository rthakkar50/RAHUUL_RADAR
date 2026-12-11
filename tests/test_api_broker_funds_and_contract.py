import asyncio
import math
from types import SimpleNamespace
from unittest.mock import patch

from broker.angel.angel_broker import AngelBroker
from broker.dhan.dhan_broker import DhanBroker
from broker.models.order import Funds


class _FakePaytmAdapter:
    supports_live_funds = True
    supports_live_holdings = True

    def __init__(self, *, is_connected=True, funds=None, client_id="PAYTM98765", token_expiry=None):
        self.is_connected = is_connected
        self._funds = funds
        self.client_id = client_id
        self.token_expiry = token_expiry

    def get_funds(self):
        return self._funds


class _FakeBrokerManager:
    def __init__(self, active_broker=None, secondary_broker=None):
        self.active_broker = active_broker
        self.secondary_broker = secondary_broker

    def get_broker(self):
        return self.active_broker


def test_funds_supported_adapter_preserves_zero_and_null_buying_power(monkeypatch):
    import api.main as main_mod

    fake_broker = _FakePaytmAdapter(
        is_connected=True,
        funds=Funds(available_margin=0.0, used_margin=0.0, available_cash=0.0, collateral=0.0),
    )
    fake_bm = _FakeBrokerManager(active_broker=fake_broker)

    with patch("broker.broker_manager.BrokerManager", return_value=fake_bm):
        res = asyncio.run(main_mod.get_broker_funds(request=None))

    assert res["status"] == "OK"
    assert res["available"] is True
    assert res["available_cash"] == 0.0
    assert res["used_margin"] == 0.0
    assert res["available_margin"] == 0.0
    assert res["buying_power"] is None


def test_funds_rejects_stub_angel_and_dhan_adapters():
    import api.main as main_mod

    for stub in (AngelBroker(), DhanBroker()):
        fake_bm = _FakeBrokerManager(active_broker=stub)
        with patch("broker.broker_manager.BrokerManager", return_value=fake_bm):
            res = asyncio.run(main_mod.get_broker_funds(request=None))
        assert res["status"] == "UNSUPPORTED"
        assert res["available"] is False
        assert res["available_cash"] is None
        assert res["reason_code"] == "UNSUPPORTED_BROKER_FUNDS"


def test_funds_unauthenticated_and_no_active_broker():
    import api.main as main_mod

    unauth_bm = _FakeBrokerManager(active_broker=_FakePaytmAdapter(is_connected=False))
    with patch("broker.broker_manager.BrokerManager", return_value=unauth_bm):
        res_unauth = asyncio.run(main_mod.get_broker_funds(request=None))
    assert res_unauth["status"] == "UNAUTHENTICATED"
    assert res_unauth["available"] is False
    assert res_unauth["available_cash"] is None

    none_bm = _FakeBrokerManager(active_broker=None)
    with patch("broker.broker_manager.BrokerManager", return_value=none_bm):
        res_none = asyncio.run(main_mod.get_broker_funds(request=None))
    assert res_none["status"] == "UNAVAILABLE"
    assert res_none["available"] is False
    assert res_none["reason_code"] == "NO_ACTIVE_BROKER"
    assert res_none["available_cash"] is None


def test_funds_never_uses_paper_db_and_rejects_non_finite_dict_values():
    import api.main as main_mod

    fake_broker = _FakePaytmAdapter(
        is_connected=True,
        funds={
            "available_cash": None,
            "used_margin": math.nan,
            "available_margin": True,
            "buying_power": 2500.5,
        },
    )
    fake_bm = _FakeBrokerManager(active_broker=fake_broker)

    with patch("broker.broker_manager.BrokerManager", return_value=fake_bm), \
         patch.object(main_mod, "_PORTFOLIO_DB", "/nonexistent/paper.db"):
        res = asyncio.run(main_mod.get_broker_funds(request=None))

    assert res["status"] == "OK"
    assert res["available"] is True
    assert res["available_cash"] is None
    assert res["used_margin"] is None
    assert res["available_margin"] is None
    assert res["buying_power"] == 2500.5


def test_brokers_contract_masks_account_id_and_handles_missing_expiry_and_secondary():
    import api.main as main_mod

    fake_broker = _FakePaytmAdapter(
        is_connected=True,
        client_id="CLIENT9876",
        token_expiry=None,
    )
    fake_bm = _FakeBrokerManager(active_broker=fake_broker, secondary_broker=None)

    with patch("broker.broker_manager.BrokerManager", return_value=fake_bm), \
         patch.object(main_mod, "_check_paytm_authenticated", return_value=True):
        res = asyncio.run(main_mod.get_brokers(request=None))

    assert res["status"] == "ok"
    assert res["masked_account_id"] == "******9876"
    assert "CLIENT9876" not in str(res)
    assert res["token_expires_at"] is None
    assert res["secondary_broker"] == "NOT_CONFIGURED"
    assert isinstance(res["availableBrokers"], list) and len(res["availableBrokers"]) == 4


def test_no_active_broker_does_not_default_to_paytm_and_angel_health_independent():
    import api.main as main_mod

    none_bm = _FakeBrokerManager(active_broker=None)
    with patch("broker.broker_manager.BrokerManager", return_value=none_bm), \
         patch.object(main_mod, "_check_paytm_authenticated", return_value=False):
        brokers_none = asyncio.run(main_mod.get_brokers(request=None))
    assert brokers_none["activeBroker"] is None
    assert brokers_none["active_provider"] == "UNKNOWN"

    angel = AngelBroker()
    angel.auth_token = "angel_session_ok"
    angel_bm = _FakeBrokerManager(active_broker=angel)
    with patch("broker.broker_manager.BrokerManager", return_value=angel_bm), \
         patch.object(main_mod, "_get_provider_metadata", return_value={
             "provider": "ANGEL",
             "market_status": "OPEN",
             "provider_health": "HEALTHY",
             "fallback_used": False,
             "paytm_authenticated": False,
         }):
        health_res = asyncio.run(main_mod.health_check())
    assert health_res["broker_health"] == "HEALTHY"

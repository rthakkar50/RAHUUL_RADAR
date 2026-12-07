import asyncio
import os
import json
from unittest.mock import MagicMock, patch
import pytest
import requests

from broker.base.base_broker import BaseBroker
from broker.paytm.paytm_broker import PaytmBroker
from broker.dhan.dhan_broker import DhanBroker
from broker.angel.angel_broker import AngelBroker
from broker.zerodha.zerodha_broker import ZerodhaBroker
from broker.fyers.fyers_broker import FyersBroker
from broker.models.order import Position
from broker.utils.exceptions import (
    BrokerAuthError,
    BrokerException,
    NetworkTimeoutError,
    TokenExpiredError,
)


def _make_paytm_broker(connected: bool = True) -> PaytmBroker:
    with patch.dict(
        os.environ,
        {
            "PAYTM_API_KEY": "test_key_only",
            "PAYTM_API_SECRET": "test_secret_only",
            "PAYTM_ACCESS_TOKEN": "test_token_only",
        },
        clear=False,
    ):
        broker = PaytmBroker()
    broker.is_connected = connected
    broker._headers = {"x-jwt-token": "test_token_only", "Content-Type": "application/json"}
    return broker


class TestBrokerHoldingsCapabilityFlags:
    def test_capability_flags_for_all_five_brokers_and_base(self):
        assert BaseBroker.supports_live_holdings is False
        assert PaytmBroker.supports_live_holdings is True
        assert DhanBroker().supports_live_holdings is False
        assert AngelBroker().supports_live_holdings is False
        assert ZerodhaBroker().supports_live_holdings is False
        assert FyersBroker().supports_live_holdings is False


class TestPaytmBrokerGetHoldings:
    def test_disconnected_raises_auth_error_without_http_or_auto_connect(self):
        broker = _make_paytm_broker(connected=False)
        broker.connect = MagicMock()
        broker.refresh_token = MagicMock()
        with patch("broker.paytm.paytm_broker.requests.get") as mock_get:
            with pytest.raises(BrokerAuthError):
                broker.get_holdings()
            mock_get.assert_not_called()
        broker.connect.assert_not_called()
        broker.refresh_token.assert_not_called()

    def test_success_preserves_exchange_only_when_supplied_and_calls_once(self):
        broker = _make_paytm_broker(connected=True)
        resp = MagicMock()
        resp.status_code = 200
        resp.content = b"1"
        resp.json.return_value = {
            "data": [
                {
                    "symbol": "RELIANCE",
                    "exchange": "bse",
                    "quantity": 10,
                    "avg_price": 2400.0,
                    "current_price": 2500.0,
                },
                {
                    "symbol": "TCS",
                    "quantity": 5,
                    "avg_price": 3800.0,
                    "current_price": 3900.0,
                },
            ]
        }
        with patch("broker.paytm.paytm_broker.requests.get", return_value=resp) as mock_get:
            holdings = broker.get_holdings()

        assert mock_get.call_count == 1
        assert len(holdings) == 2
        assert holdings[0].symbol == "RELIANCE"
        assert getattr(holdings[0], "exchange", None) == "BSE"
        assert holdings[0].qty == 10
        assert holdings[0].unrealized_pnl == pytest.approx(1000.0)
        assert holdings[1].symbol == "TCS"
        assert not hasattr(holdings[1], "exchange")

    def test_legitimate_empty_data_returns_empty_list(self):
        broker = _make_paytm_broker(connected=True)
        resp = MagicMock()
        resp.status_code = 200
        resp.content = b'{"data": []}'
        resp.json.return_value = {"data": []}
        with patch("broker.paytm.paytm_broker.requests.get", return_value=resp):
            assert broker.get_holdings() == []

    def test_http_401_resets_connected_and_raises_token_expired(self):
        broker = _make_paytm_broker(connected=True)
        resp = MagicMock()
        resp.status_code = 401
        with patch("broker.paytm.paytm_broker.requests.get", return_value=resp):
            with pytest.raises(TokenExpiredError):
                broker.get_holdings()
        assert broker.is_connected is False

    def test_http_500_raises_broker_exception(self):
        broker = _make_paytm_broker(connected=True)
        resp = MagicMock()
        resp.status_code = 500
        resp.text = "Internal Error"
        with patch("broker.paytm.paytm_broker.requests.get", return_value=resp):
            with pytest.raises(BrokerException):
                broker.get_holdings()

    def test_timeout_raises_network_timeout_error(self):
        broker = _make_paytm_broker(connected=True)
        with patch(
            "broker.paytm.paytm_broker.requests.get",
            side_effect=requests.exceptions.Timeout("timed out"),
        ):
            with pytest.raises(NetworkTimeoutError):
                broker.get_holdings()

    def test_invalid_json_raises_broker_exception(self):
        broker = _make_paytm_broker(connected=True)
        resp = MagicMock()
        resp.status_code = 200
        resp.content = b"not-json"
        resp.json.side_effect = ValueError("bad json")
        with patch("broker.paytm.paytm_broker.requests.get", return_value=resp):
            with pytest.raises(BrokerException):
                broker.get_holdings()

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"data": None},
            {"data": {"unexpected": "dict"}},
            {"data": "not-a-list"},
        ],
    )
    def test_missing_null_or_wrong_type_data_raises_broker_exception(self, payload):
        broker = _make_paytm_broker(connected=True)
        resp = MagicMock()
        resp.status_code = 200
        resp.content = b"1"
        resp.json.return_value = payload
        with patch("broker.paytm.paytm_broker.requests.get", return_value=resp):
            with pytest.raises(BrokerException):
                broker.get_holdings()

    @pytest.mark.parametrize(
        "entry",
        [
            "not-a-dict",
            {"quantity": 5, "avg_price": 100.0},
            {"symbol": "INFY", "quantity": None, "avg_price": 100.0},
            {"symbol": "INFY", "quantity": True, "avg_price": 100.0},
            {"symbol": "INFY", "quantity": "bad", "avg_price": 100.0},
            {"symbol": "INFY", "quantity": 5, "avg_price": "bad"},
            {"symbol": "INFY", "quantity": 5, "avg_price": 100.0, "current_price": True},
        ],
    )
    def test_malformed_holding_entry_raises_broker_exception(self, entry):
        broker = _make_paytm_broker(connected=True)
        resp = MagicMock()
        resp.status_code = 200
        resp.content = b"1"
        resp.json.return_value = {"data": [entry]}
        with patch("broker.paytm.paytm_broker.requests.get", return_value=resp):
            with pytest.raises(BrokerException):
                broker.get_holdings()


class TestBrokersHoldingsEndpoint:
    def _call_endpoint(self, main_mod):
        return asyncio.run(main_mod.get_broker_holdings(request=MagicMock()))

    def test_requires_trading_token_auth(self):
        import api.main as main_mod
        with patch.object(
            main_mod,
            "_validate_trading_token",
            side_effect=main_mod.HTTPException(status_code=401, detail="Unauthorized"),
        ):
            with pytest.raises(main_mod.HTTPException) as exc:
                self._call_endpoint(main_mod)
        assert exc.value.status_code == 401

    def test_no_active_broker_returns_broker_unconfigured(self):
        import api.main as main_mod
        bm = MagicMock()
        bm.get_broker.return_value = None
        with (
            patch.object(main_mod, "_validate_trading_token", return_value=True),
            patch("broker.broker_manager.BrokerManager", return_value=bm),
        ):
            body = self._call_endpoint(main_mod)
        assert body["status"] == "BROKER_UNCONFIGURED"
        assert body["broker_connected"] is False
        assert body["active_broker"] is None
        assert body["holdings"] == []
        assert "source" not in body

    @pytest.mark.parametrize(
        "broker_cls,expected_name",
        [
            (DhanBroker, "dhan"),
            (AngelBroker, "angel"),
            (ZerodhaBroker, "zerodha"),
            (FyersBroker, "fyers"),
        ],
    )
    def test_unsupported_brokers_fail_closed_before_invocation(self, broker_cls, expected_name):
        import api.main as main_mod
        stub = broker_cls()
        stub.get_holdings = MagicMock()
        bm = MagicMock()
        bm.get_broker.return_value = stub
        with (
            patch.object(main_mod, "_validate_trading_token", return_value=True),
            patch("broker.broker_manager.BrokerManager", return_value=bm),
        ):
            body = self._call_endpoint(main_mod)
        assert body["status"] == "BROKER_UNSUPPORTED"
        assert body["broker_connected"] is False
        assert body["active_broker"] == expected_name
        assert body["holdings"] == []
        assert "source" not in body
        stub.get_holdings.assert_not_called()

    def test_disconnected_paytm_returns_auth_error_without_auto_connect(self):
        import api.main as main_mod
        broker = _make_paytm_broker(connected=False)
        broker.connect = MagicMock()
        broker.refresh_token = MagicMock()
        broker.get_holdings = MagicMock()
        bm = MagicMock()
        bm.get_broker.return_value = broker
        with (
            patch.object(main_mod, "_validate_trading_token", return_value=True),
            patch("broker.broker_manager.BrokerManager", return_value=bm),
        ):
            body = self._call_endpoint(main_mod)
        assert body["status"] == "BROKER_AUTH_ERROR"
        assert body["broker_connected"] is False
        assert body["active_broker"] == "paytm"
        assert body["holdings"] == []
        assert "source" not in body
        broker.connect.assert_not_called()
        broker.refresh_token.assert_not_called()
        broker.get_holdings.assert_not_called()

    def test_connected_paytm_success_single_call_no_credentials_no_paper_fallback(self):
        import api.main as main_mod
        broker = _make_paytm_broker(connected=True)
        pos1 = Position(symbol="INFY", qty=12, avg_price=1400.0, ltp=1450.0, realized_pnl=0.0, unrealized_pnl=600.0)
        setattr(pos1, "exchange", "NSE")
        pos2 = Position(symbol="SBIN", qty=20, avg_price=750.0, ltp=760.0, realized_pnl=0.0, unrealized_pnl=200.0)
        broker.get_holdings = MagicMock(return_value=[pos1, pos2])
        bm = MagicMock()
        bm.get_broker.return_value = broker

        with (
            patch.object(main_mod, "_validate_trading_token", return_value=True),
            patch("broker.broker_manager.BrokerManager", return_value=bm),
        ):
            body = self._call_endpoint(main_mod)

        broker.get_holdings.assert_called_once()
        assert body["status"] == "OK"
        assert body["broker_connected"] is True
        assert body["active_broker"] == "paytm"
        assert body["source"] == "LIVE_BROKER"
        assert body["provider_health"] == "HEALTHY"
        assert len(body["holdings"]) == 2
        assert body["holdings"][0]["symbol"] == "INFY"
        assert body["holdings"][0]["exchange"] == "NSE"
        assert "exchange" not in body["holdings"][1]
        raw_text = json.dumps(body)
        assert "test_key_only" not in raw_text
        assert "test_secret_only" not in raw_text
        assert "test_token_only" not in raw_text

    def test_connected_paytm_empty_holdings_is_ok(self):
        import api.main as main_mod
        broker = _make_paytm_broker(connected=True)
        broker.get_holdings = MagicMock(return_value=[])
        bm = MagicMock()
        bm.get_broker.return_value = broker

        with (
            patch.object(main_mod, "_validate_trading_token", return_value=True),
            patch("broker.broker_manager.BrokerManager", return_value=bm),
        ):
            body = self._call_endpoint(main_mod)

        assert body["status"] == "OK"
        assert body["broker_connected"] is True
        assert body["source"] == "LIVE_BROKER"
        assert body["holdings"] == []

    def test_paytm_provider_error_returns_broker_error_not_paper_fallback(self):
        import api.main as main_mod
        broker = _make_paytm_broker(connected=True)
        broker.get_holdings = MagicMock(side_effect=BrokerException("Malformed data"))
        bm = MagicMock()
        bm.get_broker.return_value = broker

        with (
            patch.object(main_mod, "_validate_trading_token", return_value=True),
            patch("broker.broker_manager.BrokerManager", return_value=bm),
        ):
            body = self._call_endpoint(main_mod)

        assert body["status"] == "BROKER_ERROR"
        assert body["broker_connected"] is False
        assert body["provider_health"] == "DEGRADED"
        assert body["holdings"] == []
        assert "source" not in body

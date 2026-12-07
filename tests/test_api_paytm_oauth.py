import asyncio
import json
import logging
import os
import sys
import urllib.parse
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
from fastapi import HTTPException

from api import main as api_main


class _DummyRequest:
    def __init__(self, headers=None):
        self.headers = headers or {}


@pytest.fixture(autouse=True)
def _reset_paytm_oauth_state(monkeypatch, tmp_path):
    """Isolate in-memory OAuth transaction store, cwd, and app.state per test."""
    with api_main._PAYTM_OAUTH_LOCK:
        api_main._PAYTM_OAUTH_TRANSACTIONS.clear()
        api_main._PAYTM_OAUTH_STATE_INDEX.clear()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(api_main.app.state, "broker", None, raising=False)
    yield
    with api_main._PAYTM_OAUTH_LOCK:
        api_main._PAYTM_OAUTH_TRANSACTIONS.clear()
        api_main._PAYTM_OAUTH_STATE_INDEX.clear()


def _setup_auth_mgr(monkeypatch, api_key="test_paytm_api_key"):
    auth_mgr = MagicMock()
    auth_mgr.load_credentials.return_value = {
        "api_key": api_key,
        "api_secret": "super_secret_should_never_leak",
    }
    auth_mgr.save_tokens_to_config.return_value = True
    monkeypatch.setattr(
        "market.paytm_auth_manager.PaytmAuthManager.get_instance",
        lambda: auth_mgr,
    )
    return auth_mgr


def _make_fake_broker_cls(
    *,
    login_ok=True,
    profile=None,
    expected_client_id=None,
):
    class FakePaytmBroker:
        instances = []

        @staticmethod
        def _sanitize_expected_client_id(value):
            if not value:
                return None
            v = str(value).strip()
            if not v or v.lower() in {"none", "null", "placeholder"}:
                return None
            return v

        def __init__(self):
            self.is_connected = False
            self.access_token = None
            self.read_access_token = None
            self.public_access_token = None
            self.expected_client_id = expected_client_id
            self.login_calls = []
            self.profile_calls = 0
            self.place_order = MagicMock(side_effect=AssertionError("place_order must not be called"))
            self.modify_order = MagicMock(side_effect=AssertionError("modify_order must not be called"))
            self.cancel_order = MagicMock(side_effect=AssertionError("cancel_order must not be called"))
            FakePaytmBroker.instances.append(self)

        def login(self, credentials):
            self.login_calls.append(credentials)
            if not login_ok:
                self.is_connected = False
                return False
            self.is_connected = True
            self.access_token = "secret_access_jwt_123"
            self.read_access_token = "secret_read_jwt_456"
            self.public_access_token = "secret_public_jwt_789"
            return True

        def get_profile(self):
            self.profile_calls += 1
            return profile if profile is not None else {"status": "success", "data": {"client_id": "UCC998877"}}

    return FakePaytmBroker


def test_oauth_start_and_status_require_trading_token(monkeypatch):
    monkeypatch.setattr(api_main, "_validate_trading_token", lambda req: False)
    req = _DummyRequest()

    with pytest.raises(HTTPException) as exc_start:
        asyncio.run(api_main.start_paytm_oauth(req))
    assert exc_start.value.status_code == 401

    with pytest.raises(HTTPException) as exc_status:
        asyncio.run(api_main.get_paytm_oauth_status(req, transaction_id="tx_missing"))
    assert exc_status.value.status_code == 401


def test_oauth_start_generates_dynamic_state_and_login_url(monkeypatch):
    monkeypatch.setattr(api_main, "_validate_trading_token", lambda req: True)
    _setup_auth_mgr(monkeypatch, api_key="key_abc")
    req = _DummyRequest()

    res1 = asyncio.run(api_main.start_paytm_oauth(req))
    res2 = asyncio.run(api_main.start_paytm_oauth(req))

    assert res1["status"] == "PENDING"
    assert res1["expires_in_seconds"] == 600
    assert res1["transaction_id"] != res2["transaction_id"]
    assert "super_secret_should_never_leak" not in json.dumps(res1)

    parsed1 = urllib.parse.urlparse(res1["login_url"])
    parsed2 = urllib.parse.urlparse(res2["login_url"])
    qs1 = urllib.parse.parse_qs(parsed1.query)
    qs2 = urllib.parse.parse_qs(parsed2.query)

    assert parsed1.scheme == "https"
    assert parsed1.netloc == "login.paytmmoney.com"
    assert parsed1.path == "/merchant-login"
    assert qs1["apiKey"] == ["key_abc"]
    assert qs1["state"][0] != "RADAR"
    assert len(qs1["state"][0]) >= 32
    assert qs1["state"][0] != qs2["state"][0]


def test_oauth_callback_valid_completes_persists_tokens_and_client_id(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(api_main, "_validate_trading_token", lambda req: True)
    auth_mgr = _setup_auth_mgr(monkeypatch)
    fake_broker_cls = _make_fake_broker_cls(
        login_ok=True,
        profile={"status": "success", "data": {"client_id": "CLNT12345"}},
    )
    monkeypatch.setattr("broker.paytm.paytm_broker.PaytmBroker", fake_broker_cls)

    req = _DummyRequest()
    start_res = asyncio.run(api_main.start_paytm_oauth(req))
    tx_id = start_res["transaction_id"]
    state = urllib.parse.parse_qs(urllib.parse.urlparse(start_res["login_url"]).query)["state"][0]

    pending = asyncio.run(api_main.get_paytm_oauth_status(req, transaction_id=tx_id))
    assert pending["status"] == "PENDING"
    assert pending["is_connected"] is False

    with caplog.at_level(logging.INFO):
        cb_res = asyncio.run(
            api_main.paytm_oauth_callback(req, state=state, requestToken="req_tok_secret_999")
        )

    assert cb_res.status_code == 200
    assert "no-store" in cb_res.headers.get("cache-control", "")
    assert cb_res.headers.get("referrer-policy") == "no-referrer"

    html_body = cb_res.body.decode("utf-8")
    for sensitive in (
        "req_tok_secret_999",
        state,
        "secret_access_jwt_123",
        "secret_read_jwt_456",
        "secret_public_jwt_789",
        "super_secret_should_never_leak",
    ):
        assert sensitive not in html_body
        assert sensitive not in caplog.text

    broker = fake_broker_cls.instances[0]
    assert broker.login_calls == [{"request_token": "req_tok_secret_999"}]
    assert broker.profile_calls == 1
    assert broker.expected_client_id == "CLNT12345"
    assert api_main.app.state.broker is broker

    assert auth_mgr.access_token == "secret_access_jwt_123"
    assert auth_mgr.read_access_token == "secret_read_jwt_456"
    assert auth_mgr.public_access_token == "secret_public_jwt_789"
    auth_mgr.save_tokens_to_config.assert_called_once()

    cfg = json.loads((tmp_path / "config.json").read_text())
    assert cfg["paytm"]["client_id"] == "CLNT12345"

    status_res = asyncio.run(api_main.get_paytm_oauth_status(req, transaction_id=tx_id))
    assert status_res["status"] == "COMPLETED"
    assert status_res["is_connected"] is True
    assert status_res["has_expected_client_id"] is True
    assert "secret_access_jwt_123" not in json.dumps(status_res)

    # Replay with same state must be rejected and not call login() again
    replay_res = asyncio.run(
        api_main.paytm_oauth_callback(req, state=state, requestToken="req_tok_secret_999")
    )
    assert replay_res.status_code == 400
    assert len(broker.login_calls) == 1


def test_oauth_callback_without_client_id_preserves_session_and_reports_false(monkeypatch):
    monkeypatch.setattr(api_main, "_validate_trading_token", lambda req: True)
    _setup_auth_mgr(monkeypatch)
    fake_broker_cls = _make_fake_broker_cls(
        login_ok=True,
        profile={"status": "success", "data": {"user_id": "USER_ONLY"}},
        expected_client_id=None,
    )
    monkeypatch.setattr("broker.paytm.paytm_broker.PaytmBroker", fake_broker_cls)

    req = _DummyRequest()
    start_res = asyncio.run(api_main.start_paytm_oauth(req))
    tx_id = start_res["transaction_id"]
    state = urllib.parse.parse_qs(urllib.parse.urlparse(start_res["login_url"]).query)["state"][0]

    cb_res = asyncio.run(
        api_main.paytm_oauth_callback(req, state=state, request_token="req_snake_111")
    )
    assert cb_res.status_code == 200

    status_res = asyncio.run(api_main.get_paytm_oauth_status(req, transaction_id=tx_id))
    assert status_res["status"] == "COMPLETED"
    assert status_res["is_connected"] is True
    assert status_res["has_expected_client_id"] is False


def test_oauth_callback_rejects_missing_invalid_and_expired_state(monkeypatch):
    monkeypatch.setattr(api_main, "_validate_trading_token", lambda req: True)
    _setup_auth_mgr(monkeypatch)
    fake_broker_cls = _make_fake_broker_cls(login_ok=True)
    monkeypatch.setattr("broker.paytm.paytm_broker.PaytmBroker", fake_broker_cls)
    req = _DummyRequest()

    missing_res = asyncio.run(api_main.paytm_oauth_callback(req, state=None, requestToken="rt"))
    assert missing_res.status_code == 400

    invalid_res = asyncio.run(api_main.paytm_oauth_callback(req, state="bad_state", requestToken="rt"))
    assert invalid_res.status_code == 400

    # Expired state
    start_res = asyncio.run(api_main.start_paytm_oauth(req))
    tx_id = start_res["transaction_id"]
    state = urllib.parse.parse_qs(urllib.parse.urlparse(start_res["login_url"]).query)["state"][0]
    with api_main._PAYTM_OAUTH_LOCK:
        api_main._PAYTM_OAUTH_TRANSACTIONS[tx_id]["expires_at_epoch"] -= 1000

    expired_res = asyncio.run(api_main.paytm_oauth_callback(req, state=state, requestToken="rt"))
    assert expired_res.status_code == 400
    assert len(fake_broker_cls.instances) == 0

    status_res = asyncio.run(api_main.get_paytm_oauth_status(req, transaction_id=tx_id))
    assert status_res["status"] == "FAILED"


def test_oauth_callback_handles_missing_token_failed_login_and_failed_profile(monkeypatch):
    monkeypatch.setattr(api_main, "_validate_trading_token", lambda req: True)
    _setup_auth_mgr(monkeypatch)
    req = _DummyRequest()

    # 1. Missing requestToken
    start1 = asyncio.run(api_main.start_paytm_oauth(req))
    state1 = urllib.parse.parse_qs(urllib.parse.urlparse(start1["login_url"]).query)["state"][0]
    res1 = asyncio.run(api_main.paytm_oauth_callback(req, state=state1))
    assert res1.status_code == 400
    assert asyncio.run(api_main.get_paytm_oauth_status(req, start1["transaction_id"]))["status"] == "FAILED"

    # 2. Failed login exchange
    fail_login_cls = _make_fake_broker_cls(login_ok=False)
    monkeypatch.setattr("broker.paytm.paytm_broker.PaytmBroker", fail_login_cls)
    start2 = asyncio.run(api_main.start_paytm_oauth(req))
    state2 = urllib.parse.parse_qs(urllib.parse.urlparse(start2["login_url"]).query)["state"][0]
    res2 = asyncio.run(api_main.paytm_oauth_callback(req, state=state2, requestToken="bad_rt"))
    assert res2.status_code == 400
    st2 = asyncio.run(api_main.get_paytm_oauth_status(req, start2["transaction_id"]))
    assert st2["status"] == "FAILED"
    assert st2["is_connected"] is False

    # 3. Failed profile verification
    fail_profile_cls = _make_fake_broker_cls(login_ok=True, profile={"status": "error", "message": "denied"})
    monkeypatch.setattr("broker.paytm.paytm_broker.PaytmBroker", fail_profile_cls)
    start3 = asyncio.run(api_main.start_paytm_oauth(req))
    state3 = urllib.parse.parse_qs(urllib.parse.urlparse(start3["login_url"]).query)["state"][0]
    res3 = asyncio.run(api_main.paytm_oauth_callback(req, state=state3, requestToken="rt_3"))
    assert res3.status_code == 400
    st3 = asyncio.run(api_main.get_paytm_oauth_status(req, start3["transaction_id"]))
    assert st3["status"] == "FAILED"


def test_oauth_status_wrong_transaction_id_returns_404(monkeypatch):
    monkeypatch.setattr(api_main, "_validate_trading_token", lambda req: True)
    req = _DummyRequest()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(api_main.get_paytm_oauth_status(req, transaction_id="nonexistent_tx"))
    assert exc.value.status_code == 404


def test_oauth_start_handles_none_and_empty_dict_and_env_fallback(monkeypatch):
    monkeypatch.setattr(api_main, "_validate_trading_token", lambda req: True)
    monkeypatch.delenv("PAYTM_API_KEY", raising=False)
    req = _DummyRequest()

    # 1. load_credentials() returns None, api_key populated on manager (real PaytmAuthManager contract)
    mgr_none = SimpleNamespace(api_key="mgr_key_from_attr", load_credentials=lambda: None)
    monkeypatch.setattr("market.paytm_auth_manager.PaytmAuthManager.get_instance", lambda: mgr_none)
    res1 = asyncio.run(api_main.start_paytm_oauth(req))
    assert res1["status"] == "PENDING"
    assert res1["transaction_id"]
    qs1 = urllib.parse.parse_qs(urllib.parse.urlparse(res1["login_url"]).query)
    assert qs1["apiKey"] == ["mgr_key_from_attr"]

    # 2. load_credentials() returns empty dict {}, api_key populated on manager
    mgr_empty = SimpleNamespace(api_key="mgr_key_empty_dict", load_credentials=lambda: {})
    monkeypatch.setattr("market.paytm_auth_manager.PaytmAuthManager.get_instance", lambda: mgr_empty)
    res2 = asyncio.run(api_main.start_paytm_oauth(req))
    qs2 = urllib.parse.parse_qs(urllib.parse.urlparse(res2["login_url"]).query)
    assert qs2["apiKey"] == ["mgr_key_empty_dict"]

    # 3. Environment fallback PAYTM_API_KEY when manager has None
    mgr_env = SimpleNamespace(api_key=None, load_credentials=lambda: None)
    monkeypatch.setattr("market.paytm_auth_manager.PaytmAuthManager.get_instance", lambda: mgr_env)
    monkeypatch.setenv("PAYTM_API_KEY", "env_paytm_key_fallback")
    res3 = asyncio.run(api_main.start_paytm_oauth(req))
    qs3 = urllib.parse.parse_qs(urllib.parse.urlparse(res3["login_url"]).query)
    assert qs3["apiKey"] == ["env_paytm_key_fallback"]

    # 4. Missing API key everywhere returns controlled 503, never 500
    monkeypatch.delenv("PAYTM_API_KEY", raising=False)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(api_main.start_paytm_oauth(req))
    assert exc.value.status_code == 503
    assert "not configured" in exc.value.detail.lower()


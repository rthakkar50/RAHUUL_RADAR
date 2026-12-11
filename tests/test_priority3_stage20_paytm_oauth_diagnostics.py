import asyncio
import logging
import os
import sys
import urllib.parse
from unittest.mock import MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest

from api import main as api_main


class _DummyRequest:
    def __init__(self, headers=None):
        self.headers = headers or {}


@pytest.fixture(autouse=True)
def _reset_paytm_oauth_state(monkeypatch, tmp_path):
    with api_main._PAYTM_OAUTH_LOCK:
        api_main._PAYTM_OAUTH_TRANSACTIONS.clear()
        api_main._PAYTM_OAUTH_STATE_INDEX.clear()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(api_main.app.state, "broker", None, raising=False)
    monkeypatch.setattr(api_main, "_validate_trading_token", lambda req: True)
    yield
    with api_main._PAYTM_OAUTH_LOCK:
        api_main._PAYTM_OAUTH_TRANSACTIONS.clear()
        api_main._PAYTM_OAUTH_STATE_INDEX.clear()


def _setup_auth_mgr(monkeypatch, api_key="SENTINEL_API_KEY_123"):
    auth_mgr = MagicMock()
    auth_mgr.load_credentials.return_value = {
        "api_key": api_key,
        "api_secret": "SENTINEL_SECRET_XYZ",
    }
    auth_mgr.save_tokens_to_config.return_value = True
    monkeypatch.setattr(
        "market.paytm_auth_manager.PaytmAuthManager.get_instance",
        lambda: auth_mgr,
    )
    return auth_mgr


def _install_fake_broker(monkeypatch):
    class FakePaytmBroker:
        @staticmethod
        def _sanitize_expected_client_id(value):
            return str(value).strip() if value else None

        def __init__(self):
            self.is_connected = False
            self.access_token = None
            self.read_access_token = None
            self.public_access_token = None
            self.expected_client_id = None

        def login(self, creds):
            self.is_connected = True
            self.access_token = "SENTINEL_ACCESS_TOKEN_SECRET"
            self.read_access_token = "SENTINEL_READ_TOKEN_SECRET"
            self.public_access_token = "SENTINEL_PUBLIC_TOKEN_SECRET"
            return True

        def get_profile(self):
            return {"status": "success", "data": {"client_id": "CLIENT_999"}}

    monkeypatch.setattr("broker.paytm.paytm_broker.PaytmBroker", FakePaytmBroker)


def _start_session():
    res = asyncio.run(api_main.start_paytm_oauth(_DummyRequest()))
    parsed = urllib.parse.urlparse(res["login_url"])
    state = urllib.parse.parse_qs(parsed.query)["state"][0]
    return res["transaction_id"], state


def test_missing_state_diagnostic(caplog):
    sentinel_req_token = "SENTINEL_REQ_TOKEN_MISSING_STATE"
    with caplog.at_level(logging.INFO, logger=api_main.logger.name):
        resp = asyncio.run(
            api_main.paytm_oauth_callback(
                _DummyRequest(),
                state=None,
                requestToken=sentinel_req_token,
            )
        )
    assert resp.status_code == 400
    assert "Invalid or Expired Session" in resp.body.decode()
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "Paytm OAuth callback_rejected" in joined
    assert "has_state=False" in joined
    assert "has_request_token=True" in joined
    assert "session_found=False" in joined
    assert "state_consumed=False" in joined
    assert "rejection_reason=missing_state" in joined
    assert sentinel_req_token not in joined


def test_unknown_or_expired_state_diagnostic(caplog):
    sentinel_state = "SENTINEL_UNKNOWN_STATE_ABC"
    sentinel_req_token = "SENTINEL_REQ_TOKEN_UNKNOWN"
    with caplog.at_level(logging.INFO, logger=api_main.logger.name):
        resp = asyncio.run(
            api_main.paytm_oauth_callback(
                _DummyRequest(),
                state=sentinel_state,
                requestToken=sentinel_req_token,
            )
        )
    assert resp.status_code == 400
    assert "Invalid or Expired Session" in resp.body.decode()
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "Paytm OAuth callback_rejected" in joined
    assert "has_state=True" in joined
    assert "has_request_token=True" in joined
    assert "session_found=False" in joined
    assert "state_consumed=False" in joined
    assert "rejection_reason=unknown_or_expired_state" in joined
    assert sentinel_state not in joined
    assert sentinel_req_token not in joined


def test_expired_ttl_state_diagnostic(monkeypatch, caplog):
    _setup_auth_mgr(monkeypatch)
    _, state = _start_session()
    with api_main._PAYTM_OAUTH_LOCK:
        for tx in api_main._PAYTM_OAUTH_TRANSACTIONS.values():
            tx["expires_at_epoch"] = tx["created_at_epoch"] - 10.0

    sentinel_req_token = "SENTINEL_REQ_TOKEN_EXPIRED"
    with caplog.at_level(logging.INFO, logger=api_main.logger.name):
        resp = asyncio.run(
            api_main.paytm_oauth_callback(
                _DummyRequest(),
                state=state,
                requestToken=sentinel_req_token,
            )
        )
    assert resp.status_code == 400
    assert "Session Expired" in resp.body.decode()
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "Paytm OAuth callback_rejected" in joined
    assert "has_state=True" in joined
    assert "session_found=True" in joined
    assert "state_consumed=True" in joined
    assert "rejection_reason=unknown_or_expired_state" in joined
    assert "session_age_seconds=" in joined
    assert state not in joined
    assert sentinel_req_token not in joined


def test_already_consumed_state_diagnostic(monkeypatch, caplog):
    _setup_auth_mgr(monkeypatch)
    _install_fake_broker(monkeypatch)
    _, state = _start_session()
    sentinel_req_token_1 = "SENTINEL_REQ_TOKEN_FIRST"
    sentinel_req_token_2 = "SENTINEL_REQ_TOKEN_SECOND"

    resp1 = asyncio.run(
        api_main.paytm_oauth_callback(
            _DummyRequest(),
            state=state,
            requestToken=sentinel_req_token_1,
        )
    )
    assert resp1.status_code == 200

    caplog.clear()
    with caplog.at_level(logging.INFO, logger=api_main.logger.name):
        resp2 = asyncio.run(
            api_main.paytm_oauth_callback(
                _DummyRequest(),
                state=state,
                requestToken=sentinel_req_token_2,
            )
        )
    assert resp2.status_code == 400
    assert "Invalid or Expired Session" in resp2.body.decode()
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "Paytm OAuth callback_rejected" in joined
    assert "has_state=True" in joined
    assert "has_request_token=True" in joined
    assert "session_found=True" in joined
    assert "state_consumed=True" in joined
    assert "rejection_reason=already_consumed" in joined
    assert "session_age_seconds=" in joined
    assert state not in joined
    assert sentinel_req_token_1 not in joined
    assert sentinel_req_token_2 not in joined


def test_missing_request_token_diagnostic(monkeypatch, caplog):
    _setup_auth_mgr(monkeypatch)
    _, state = _start_session()
    with caplog.at_level(logging.INFO, logger=api_main.logger.name):
        resp = asyncio.run(
            api_main.paytm_oauth_callback(
                _DummyRequest(),
                state=state,
                requestToken=None,
            )
        )
    assert resp.status_code == 400
    assert "Missing Authorization Token" in resp.body.decode()
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "Paytm OAuth callback_rejected" in joined
    assert "has_state=True" in joined
    assert "has_request_token=False" in joined
    assert "session_found=True" in joined
    assert "state_consumed=True" in joined
    assert "rejection_reason=missing_request_token" in joined
    assert state not in joined


def test_session_creation_and_completion_diagnostics_never_leak_secrets(monkeypatch, caplog):
    _setup_auth_mgr(monkeypatch)
    _install_fake_broker(monkeypatch)
    sentinel_req_token = "SENTINEL_REQ_TOKEN_SUCCESS"

    with caplog.at_level(logging.INFO, logger=api_main.logger.name):
        tx_id, state = _start_session()
        resp = asyncio.run(
            api_main.paytm_oauth_callback(
                _DummyRequest(),
                state=state,
                requestToken=sentinel_req_token,
            )
        )

    assert resp.status_code == 200
    assert "Paytm Money Connected" in resp.body.decode()
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "Paytm OAuth session_created" in joined
    assert "ttl_seconds=600" in joined
    assert "Paytm OAuth callback_completed" in joined
    assert "has_state=True" in joined
    assert "has_request_token=True" in joined
    assert "has_expected_client_id=True" in joined
    for secret in (
        tx_id,
        state,
        sentinel_req_token,
        "SENTINEL_API_KEY_123",
        "SENTINEL_SECRET_XYZ",
        "SENTINEL_ACCESS_TOKEN_SECRET",
        "SENTINEL_READ_TOKEN_SECRET",
        "SENTINEL_PUBLIC_TOKEN_SECRET",
        "CLIENT_999",
    ):
        assert secret not in joined

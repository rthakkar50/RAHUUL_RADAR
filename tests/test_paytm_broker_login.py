import logging
import os
import sys
from unittest.mock import MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
import requests

from broker.paytm.paytm_broker import PaytmBroker
from broker.utils.exceptions import BrokerAuthError, NetworkTimeoutError


def _make_broker(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PAYTM_API_KEY", "secret_api_key_xyz")
    monkeypatch.setenv("PAYTM_API_SECRET", "secret_api_secret_xyz")
    monkeypatch.setenv("PAYTM_CLIENT_ID", "CLIENT99")
    return PaytmBroker()


def test_login_uses_official_v2_endpoint_and_api_secret_key(monkeypatch, tmp_path, caplog):
    broker = _make_broker(monkeypatch, tmp_path)
    captured = {}

    def fake_post(url, json=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        captured["timeout"] = timeout
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "data": {
                "access_token": "tok_access_secret",
                "public_access_token": "tok_public_secret",
                "read_access_token": "tok_read_secret",
            }
        }
        return resp

    profile_calls = []

    def fake_get_profile():
        profile_calls.append(True)
        return {"status": "success", "data": {"client_id": "CLIENT99"}}

    monkeypatch.setattr("broker.paytm.paytm_broker.requests.post", fake_post)
    monkeypatch.setattr(broker, "get_profile", fake_get_profile)

    with caplog.at_level(logging.DEBUG):
        ok = broker.login({"request_token": "req_tok_secret_123"})

    assert ok is True
    assert broker.is_connected is True
    assert captured["url"] == "https://developer.paytmmoney.com/accounts/v2/gettoken"
    assert captured["timeout"] == 5
    assert captured["json"] == {
        "api_key": "secret_api_key_xyz",
        "api_secret_key": "secret_api_secret_xyz",
        "request_token": "req_tok_secret_123",
    }
    assert "api_secret" not in captured["json"]
    assert broker.access_token == "tok_access_secret"
    assert broker.public_access_token == "tok_public_secret"
    assert broker.read_access_token == "tok_read_secret"
    assert len(profile_calls) == 1

    for sensitive in (
        "secret_api_key_xyz",
        "secret_api_secret_xyz",
        "req_tok_secret_123",
        "tok_access_secret",
        "tok_public_secret",
        "tok_read_secret",
    ):
        assert sensitive not in caplog.text


def test_login_http_error_raises_sanitized_broker_auth_error(monkeypatch, tmp_path, caplog):
    broker = _make_broker(monkeypatch, tmp_path)

    def fake_post(url, json=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 401
        resp.text = '{"message":"secret_leaked_body"}'
        return resp

    monkeypatch.setattr("broker.paytm.paytm_broker.requests.post", fake_post)

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(BrokerAuthError) as exc:
            broker.login({"request_token": "req_tok_secret_123"})

    assert broker.is_connected is False
    assert "401" in str(exc.value)
    assert "secret_leaked_body" not in str(exc.value)
    assert "req_tok_secret_123" not in str(exc.value)
    assert "secret_api_secret_xyz" not in str(exc.value)
    assert "req_tok_secret_123" not in caplog.text


def test_login_timeout_raises_network_timeout_error(monkeypatch, tmp_path):
    broker = _make_broker(monkeypatch, tmp_path)

    def fake_post(url, json=None, timeout=None):
        raise requests.exceptions.Timeout("timed out")

    monkeypatch.setattr("broker.paytm.paytm_broker.requests.post", fake_post)

    with pytest.raises(NetworkTimeoutError):
        broker.login({"request_token": "req_tok_secret_123"})

    assert broker.is_connected is False

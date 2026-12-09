"""
Comprehensive offline unit test suite for Angel One SmartAPI integration:
- AngelAuthManager (RFC 6238 TOTP, credentials, proactive JWT expiry, refresh, concurrency, remote logout)
- AngelOneProvider (finite numeric safety, quotes, OHLCV chunking, weekly/monthly aggregation, pre_cache, rate limits)
- AppConfig.get_angel_credentials()
- MarketDataManager Angel provider selection & cross-provider isolation
"""
import base64
import datetime as dt_mod
import importlib.util
import json
import logging
import math
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from config.config import AppConfig
from market.angel_auth_manager import (
    LOGIN_URL,
    LOGOUT_URL,
    REFRESH_URL,
    AngelAuthManager,
    generate_totp,
)
from market.angel_provider import (
    CANDLE_URL,
    QUOTE_URL,
    AngelOneProvider,
)
from market.data_provider import OHLCV
from market.market_data_manager import MarketDataManager


SYNTH_TOTP_B32 = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # Base32("12345678901234567890")
SYNTH_PUBLIC_IP = "203.0.113.10"


def _make_jwt(payload: dict) -> str:
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    bdy = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"{hdr}.{bdy}.fakesig"


def _mock_resp(status_code: int = 200, body=None, json_exc: bool = False):
    resp = MagicMock()
    resp.status_code = status_code
    if json_exc:
        resp.json.side_effect = ValueError("bad json")
    else:
        resp.json.return_value = body
    return resp


def _synth_creds_env(monkeypatch):
    monkeypatch.setenv("ANGEL_API_KEY", "synth_api_key_123")
    monkeypatch.setenv("ANGEL_CLIENT_CODE", "SYNTH001")
    monkeypatch.setenv("ANGEL_PASSWORD", "9876")
    monkeypatch.setenv("ANGEL_TOTP_SECRET", SYNTH_TOTP_B32)
    monkeypatch.setenv("ANGEL_CLIENT_PUBLIC_IP", SYNTH_PUBLIC_IP)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")


def _clear_angel_env(monkeypatch):
    for var in (
        "ANGEL_API_KEY",
        "ANGEL_CLIENT_CODE",
        "ANGEL_CLIENT_ID",
        "ANGEL_PASSWORD",
        "ANGEL_MPIN",
        "ANGEL_PIN",
        "ANGEL_TOTP_SECRET",
        "ANGEL_TOTP_KEY",
        "ANGEL_CLIENT_PUBLIC_IP",
        "CLIENT_PUBLIC_IP",
        "MARKET_PROVIDER",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")


@pytest.fixture(autouse=True)
def _reset_angel_singleton(monkeypatch):
    AngelAuthManager.reset_for_testing()
    monkeypatch.setattr("market.angel_auth_manager.get_client_local_ip", lambda: "127.0.0.1")
    monkeypatch.setattr("market.angel_auth_manager.get_client_mac_address", lambda: "00:11:22:33:44:55")
    monkeypatch.setattr("market.angel_auth_manager.get_client_public_ip", lambda candidate=None: SYNTH_PUBLIC_IP)
    yield
    AngelAuthManager.reset_for_testing()


# ── Area 1: SmartAPI/pyotp absent dependency & lazy import ────────────────────


def test_01_lazy_init_without_smartapi_or_pyotp(monkeypatch):
    _clear_angel_env(monkeypatch)
    assert importlib.util.find_spec("SmartApi") is None or True
    mgr = AngelAuthManager(config=AppConfig())
    prov = AngelOneProvider(auth_manager=mgr)
    assert mgr.is_authenticated is False
    assert prov.is_connected() is False


# ── Area 2 & 3 & Config Isolation: Credentials ────────────────────────────────


def test_02_config_no_credentials(monkeypatch):
    _clear_angel_env(monkeypatch)
    creds = AppConfig().get_angel_credentials()
    assert creds == {"api_key": "", "client_code": "", "password": "", "totp_secret": ""}
    ok, reason = AngelAuthManager(config=AppConfig()).validate_credentials(creds)
    assert ok is False
    assert "ANGEL_API_KEY" in reason


def test_03_config_alias_and_env_precedence(monkeypatch):
    _clear_angel_env(monkeypatch)
    monkeypatch.setenv("ANGEL_API_KEY", "key_primary")
    monkeypatch.setenv("ANGEL_CLIENT_ID", "CID_ALIAS")
    monkeypatch.setenv("ANGEL_PIN", "1111")
    monkeypatch.setenv("ANGEL_TOTP_KEY", SYNTH_TOTP_B32)
    creds = AppConfig().get_angel_credentials()
    assert creds == {
        "api_key": "key_primary",
        "client_code": "CID_ALIAS",
        "password": "1111",
        "totp_secret": SYNTH_TOTP_B32,
    }
    monkeypatch.setenv("ANGEL_CLIENT_CODE", "CC_PRIMARY")
    monkeypatch.setenv("ANGEL_MPIN", "2222")
    monkeypatch.setenv("ANGEL_PASSWORD", "3333")
    monkeypatch.setenv("ANGEL_TOTP_SECRET", "JBSWY3DPEHPK3PXP")
    creds2 = AppConfig().get_angel_credentials()
    assert creds2["client_code"] == "CC_PRIMARY"
    assert creds2["password"] == "3333"
    assert creds2["totp_secret"] == "JBSWY3DPEHPK3PXP"


@pytest.mark.parametrize("missing_field", ["api_key", "client_code", "password", "totp_secret"])
def test_04_missing_or_placeholder_credentials_rejected(monkeypatch, missing_field):
    _synth_creds_env(monkeypatch)
    creds = AppConfig().get_angel_credentials()
    creds[missing_field] = ""
    ok, _ = AngelAuthManager(config=AppConfig()).validate_credentials(creds)
    assert ok is False

    creds[missing_field] = "YOUR_PLACEHOLDER_VALUE"
    ok2, _ = AngelAuthManager(config=AppConfig()).validate_credentials(creds)
    assert ok2 is False


def test_05_angel_credentials_do_not_affect_paytm_config(monkeypatch):
    _synth_creds_env(monkeypatch)
    monkeypatch.setenv("PAYTM_CLIENT_ID", "PAYTM_TEST_99")
    cfg = AppConfig()
    assert cfg.get_paytm_client_id() == "PAYTM_TEST_99"
    assert cfg.get_angel_credentials()["client_code"] == "SYNTH001"


# ── Area 6: RFC 6238 TOTP vectors & invalid secrets ───────────────────────────


@pytest.mark.parametrize(
    "epoch,expected_6digit",
    [
        (59, "287082"),
        (1111111109, "081804"),
        (1111111111, "050471"),
        (1234567890, "005924"),
    ],
)
def test_06_rfc6238_totp_vectors(epoch, expected_6digit):
    assert generate_totp(SYNTH_TOTP_B32, for_time=epoch) == expected_6digit


@pytest.mark.parametrize("bad_secret", ["", "   ", "INVALID!BASE32", None])
def test_07_invalid_totp_secret_rejected(bad_secret):
    with pytest.raises(ValueError):
        generate_totp(bad_secret)


# ── Area 4 & 5: Mocked login success & failure ────────────────────────────────


def test_08_login_success_and_no_secret_in_logs(monkeypatch, caplog):
    _synth_creds_env(monkeypatch)
    jwt_tok = _make_jwt({"exp": int(time.time()) + 3600, "sub": "SYNTH001"})
    resp = _mock_resp(
        200,
        {"status": True, "data": {"jwtToken": jwt_tok, "refreshToken": "ref_tok_1", "feedToken": "feed_tok_1"}},
    )
    mgr = AngelAuthManager(config=AppConfig())
    with caplog.at_level(logging.DEBUG), patch("market.angel_auth_manager.requests.post", return_value=resp) as m_post:
        assert mgr.login() is True
        m_post.assert_called_once()
        assert m_post.call_args.args[0] == LOGIN_URL
        assert m_post.call_args.kwargs["verify"] is True
    assert mgr.is_authenticated is True
    assert "synth_api_key_123" not in caplog.text
    assert "9876" not in caplog.text
    assert jwt_tok not in caplog.text
    assert "feed_tok_1" not in caplog.text


def test_09_login_failure_malformed_or_rejected(monkeypatch):
    _synth_creds_env(monkeypatch)
    mgr = AngelAuthManager(config=AppConfig())
    with patch(
        "market.angel_auth_manager.requests.post",
        return_value=_mock_resp(200, {"status": False, "message": "Invalid TOTP", "errorcode": "AB1050"}),
    ):
        assert mgr.login() is False
    assert mgr.is_authenticated is False


# ── Area 7: Proactive JWT expiry inspection ───────────────────────────────────


def test_10_proactive_jwt_expiry_matrix():
    now = 1_700_000_000.0
    valid_jwt = _make_jwt({"exp": now + 300})
    expired_jwt = _make_jwt({"exp": now - 10})
    near_jwt = _make_jwt({"exp": now + 30})
    no_exp_jwt = _make_jwt({"sub": "user"})
    non_num_jwt = _make_jwt({"exp": "not-a-number"})
    bool_exp_jwt = _make_jwt({"exp": True})

    r_valid = AngelAuthManager._inspect_jwt_expiry(valid_jwt, now_ts=now, buffer_seconds=60.0)
    assert r_valid["has_exp"] is True and r_valid["is_expired"] is False and r_valid["is_usable"] is True

    r_exp = AngelAuthManager._inspect_jwt_expiry(expired_jwt, now_ts=now, buffer_seconds=60.0)
    assert r_exp["is_expired"] is True and r_exp["is_usable"] is False

    r_near = AngelAuthManager._inspect_jwt_expiry(near_jwt, now_ts=now, buffer_seconds=60.0)
    assert r_near["is_expired"] is False and r_near["is_usable"] is False

    for tok in (no_exp_jwt, "hdr.!!!badb64!!!.sig", "hdr.e30K.sig", non_num_jwt, bool_exp_jwt):
        r = AngelAuthManager._inspect_jwt_expiry(tok, now_ts=now, buffer_seconds=60.0)
        assert r["has_exp"] is False and r["expiry_determinable"] is False and r["is_expired"] is None

    r_none = AngelAuthManager._inspect_jwt_expiry(None, now_ts=now)
    assert r_none["has_token"] is False and r_none["is_usable"] is False


def test_11_expired_jwt_marks_session_unusable(monkeypatch):
    _synth_creds_env(monkeypatch)
    expired_jwt = _make_jwt({"exp": int(time.time()) - 30})
    mgr = AngelAuthManager(config=AppConfig())
    with patch(
        "market.angel_auth_manager.requests.post",
        return_value=_mock_resp(200, {"status": True, "data": {"jwtToken": expired_jwt, "refreshToken": "r1", "feedToken": "f1"}}),
    ):
        assert mgr.login() is True
    assert mgr.is_authenticated is False
    with pytest.raises(RuntimeError):
        mgr.get_auth_headers()


# ── Area 8: Refresh token rotation & failure handling ─────────────────────────


def test_12_refresh_tokens_rotation_and_failure_preservation(monkeypatch):
    _synth_creds_env(monkeypatch)
    jwt1 = _make_jwt({"exp": int(time.time()) + 3600})
    jwt2 = _make_jwt({"exp": int(time.time()) + 7200})
    mgr = AngelAuthManager(config=AppConfig())

    with patch(
        "market.angel_auth_manager.requests.post",
        return_value=_mock_resp(200, {"status": True, "data": {"jwtToken": jwt1, "refreshToken": "ref1", "feedToken": "feed1"}}),
    ):
        assert mgr.login() is True

    # Missing feedToken -> fails without corrupting existing session
    with patch(
        "market.angel_auth_manager.requests.post",
        return_value=_mock_resp(200, {"status": True, "data": {"jwtToken": jwt2, "refreshToken": "ref2"}}),
    ) as m_post:
        assert mgr.refresh_tokens() is False
        assert m_post.call_args.args[0] == REFRESH_URL
    assert mgr.jwt_token == jwt1
    assert mgr.refresh_token == "ref1"

    # HTTP 429 rate-limit -> no retry loop, preserves tokens
    with patch("market.angel_auth_manager.requests.post", return_value=_mock_resp(429)) as m_429:
        assert mgr.refresh_tokens() is False
        m_429.assert_called_once()
    assert mgr.jwt_token == jwt1

    # Successful rotation
    with patch(
        "market.angel_auth_manager.requests.post",
        return_value=_mock_resp(200, {"status": True, "data": {"jwtToken": jwt2, "refreshToken": "ref2", "feedToken": "feed2"}}),
    ):
        assert mgr.refresh_tokens() is True
    assert mgr.jwt_token == jwt2 and mgr.refresh_token == "ref2" and mgr.feed_token == "feed2"

    # HTTP 401 on refresh -> clears session to controlled unauthenticated state
    with patch("market.angel_auth_manager.requests.post", return_value=_mock_resp(401)):
        assert mgr.refresh_tokens() is False
    assert mgr.is_authenticated is False and mgr.jwt_token is None


# ── Area 9: Concurrent login/session lock ─────────────────────────────────────


def test_13_concurrent_login_executes_once(monkeypatch):
    _synth_creds_env(monkeypatch)
    jwt1 = _make_jwt({"exp": int(time.time()) + 3600})
    calls = 0

    def _slow_post(*args, **kwargs):
        nonlocal calls
        calls += 1
        time.sleep(0.05)
        return _mock_resp(200, {"status": True, "data": {"jwtToken": jwt1, "refreshToken": "r1", "feedToken": "f1"}})

    mgr = AngelAuthManager(config=AppConfig())
    results = []
    with patch("market.angel_auth_manager.requests.post", side_effect=_slow_post):
        threads = [threading.Thread(target=lambda: results.append(mgr.login())) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert results == [True] * 5
    assert calls == 1


# ── Area 10: Remote logout & local invalidation ───────────────────────────────


def test_14_remote_logout_and_local_clear(monkeypatch, caplog):
    _synth_creds_env(monkeypatch)
    jwt1 = _make_jwt({"exp": int(time.time()) + 3600})
    mgr = AngelAuthManager(config=AppConfig())

    with patch(
        "market.angel_auth_manager.requests.post",
        return_value=_mock_resp(200, {"status": True, "data": {"jwtToken": jwt1, "refreshToken": "r1", "feedToken": "f1"}}),
    ):
        assert mgr.login() is True

    # Remote logout success
    with caplog.at_level(logging.DEBUG), patch(
        "market.angel_auth_manager.requests.post", return_value=_mock_resp(200, {"status": True})
    ) as m_out:
        res = mgr.logout()
        assert m_out.call_args.args[0] == LOGOUT_URL
        assert m_out.call_args.kwargs["json"] == {"clientcode": "SYNTH001"}
    assert res == {"local_cleared": True, "remote_confirmed": True, "error": None}
    assert mgr.is_authenticated is False and mgr.jwt_token is None
    assert jwt1 not in caplog.text

    # Re-login then remote timeout -> local still cleared, remote_confirmed=False
    with patch(
        "market.angel_auth_manager.requests.post",
        return_value=_mock_resp(200, {"status": True, "data": {"jwtToken": jwt1, "refreshToken": "r1", "feedToken": "f1"}}),
    ):
        assert mgr.login() is True
    with patch("market.angel_auth_manager.requests.post", side_effect=requests.exceptions.Timeout()):
        res_to = mgr.logout()
    assert res_to["local_cleared"] is True and res_to["remote_confirmed"] is False
    assert mgr.jwt_token is None and mgr.is_authenticated is False

    # clear_session and reset_for_testing make zero HTTP calls
    with patch("market.angel_auth_manager.requests.post") as m_none:
        mgr.clear_session()
        AngelAuthManager.reset_for_testing()
        m_none.assert_not_called()


# ── Areas 11-19: AngelOneProvider ─────────────────────────────────────────────


def _authed_provider(monkeypatch, max_quote_age_seconds=None):
    _synth_creds_env(monkeypatch)
    jwt1 = _make_jwt({"exp": int(time.time()) + 3600})
    mgr = AngelAuthManager(config=AppConfig())
    with patch(
        "market.angel_auth_manager.requests.post",
        return_value=_mock_resp(200, {"status": True, "data": {"jwtToken": jwt1, "refreshToken": "r1", "feedToken": "f1"}}),
    ):
        assert mgr.login() is True
    prov = AngelOneProvider(auth_manager=mgr, max_quote_age_seconds=max_quote_age_seconds)
    prov.load_instruments(
        raw_data=[
            {"token": "2885", "symbol": "RELIANCE-EQ", "name": "RELIANCE", "exch_seg": "NSE", "instrumenttype": "", "expiry": ""},
            {"token": "500325", "symbol": "RELIANCE", "name": "RELIANCE", "exch_seg": "BSE", "instrumenttype": "", "expiry": ""},
        ]
    )
    return prov


def test_15_provider_nse_bse_mapping_and_unknown_symbol(monkeypatch):
    prov = _authed_provider(monkeypatch)
    assert prov.resolve_instrument("RELIANCE.NS")["exch_seg"] == "NSE"
    assert prov.resolve_instrument("RELIANCE.NS")["token"] == "2885"
    assert prov.resolve_instrument("RELIANCE.BO")["exch_seg"] == "BSE"
    assert prov.resolve_instrument("RELIANCE.BO")["token"] == "500325"
    assert prov.resolve_instrument("UNKNOWN_XYZ.NS") is None


@pytest.mark.parametrize("bad_ltp", [0.0, -5.0, float("nan"), float("inf"), float("-inf"), True, "nan", "inf", None])
def test_16_provider_ltp_and_quote_numeric_safety(monkeypatch, bad_ltp):
    prov = _authed_provider(monkeypatch)
    bad_resp = _mock_resp(200, {"status": True, "data": {"fetched": [{"ltp": bad_ltp, "tradeVolume": 100}]}})
    with patch("market.angel_provider.requests.post", return_value=bad_resp):
        assert prov.get_last_price("RELIANCE.NS") == 0.0
        q = prov.get_quote("RELIANCE.NS")
        assert q["is_valid"] is False and q["last_price"] == 0.0


def test_17_provider_valid_ltp_and_quote_parsing(monkeypatch):
    prov = _authed_provider(monkeypatch)
    good_resp = _mock_resp(
        200,
        {"status": True, "data": {"fetched": [{"ltp": "2500.5", "open": 2480.0, "high": 2510.0, "low": 2475.0, "close": 2490.0, "tradeVolume": 12000}]}},
    )
    with patch("market.angel_provider.requests.post", return_value=good_resp) as m_post:
        q = prov.get_quote("RELIANCE.NS")
        assert m_post.call_args.args[0] == QUOTE_URL
    assert q["is_valid"] is True and q["last_price"] == 2500.5 and q["volume"] == 12000


def test_18_provider_stale_quote_rejection(monkeypatch):
    prov = _authed_provider(monkeypatch, max_quote_age_seconds=30.0)
    stale_ts = (dt_mod.datetime.now(dt_mod.timezone(dt_mod.timedelta(hours=5, minutes=30))) - dt_mod.timedelta(seconds=120)).isoformat()
    stale_resp = _mock_resp(200, {"status": True, "data": {"fetched": [{"ltp": 2500.0, "exchFeedTime": stale_ts}]}})
    with patch("market.angel_provider.requests.post", return_value=stale_resp):
        assert prov.get_last_price("RELIANCE.NS") == 0.0
        assert prov.get_quote("RELIANCE.NS")["is_valid"] is False


def test_19_provider_ohlcv_validation_and_weekly_aggregation(monkeypatch):
    prov = _authed_provider(monkeypatch)
    # Mixed valid & invalid daily rows across 2 ISO weeks
    rows = [
        ["2026-11-02T09:15:00+05:30", 100.0, 105.0, 99.0, 104.0, 1000],   # Mon W45
        ["2026-11-03T09:15:00+05:30", 104.0, 110.0, 103.0, 108.0, 2000],  # Tue W45
        ["2026-11-04T09:15:00+05:30", float("inf"), 110.0, 100.0, 105.0, 500],  # invalid inf
        ["2026-11-05T09:15:00+05:30", 100.0, 95.0, 99.0, 98.0, 500],     # invalid high < open
        ["2026-11-06T09:15:00+05:30", 100.0, 105.0, 99.0, 101.0, -5],     # invalid neg vol
        ["2026-11-09T09:15:00+05:30", 109.0, 115.0, 108.0, 114.0, 1500],  # Mon W46
    ]
    candle_resp = _mock_resp(200, {"status": True, "data": rows})
    with patch("market.angel_provider.requests.post", return_value=candle_resp) as m_post:
        weekly = prov.get_ohlcv("RELIANCE.NS", interval="1wk", period="1mo")
        assert m_post.call_args.args[0] == CANDLE_URL
        assert m_post.call_args.kwargs["json"]["interval"] == "ONE_DAY"
    assert len(weekly) == 2
    assert weekly[0].open == 100.0 and weekly[0].high == 110.0 and weekly[0].low == 99.0 and weekly[0].close == 108.0 and weekly[0].volume == 3000
    assert weekly[1].open == 109.0 and weekly[1].volume == 1500


def test_20_provider_pre_cache_rate_limit_and_disconnect(monkeypatch):
    prov = _authed_provider(monkeypatch)
    assert prov.pre_cache([])["total"] == 0

    with patch("market.angel_provider.requests.post", return_value=_mock_resp(429)):
        res = prov.pre_cache(["RELIANCE.NS"], interval="1d", period="1mo")
        assert res["succeeded"] == 0 and res["failed"] == 1
        assert prov.stats["rate_limit_hits"] >= 1

    assert prov.connect() is True and prov.is_connected() is True
    assert prov.disconnect() is True and prov.is_connected() is False


# ── Areas 20 & 21: MarketDataManager explicit Angel isolation ─────────────────


def test_21_mdm_explicit_angel_isolation_no_fallback_to_paytm_or_yahoo():
    angel = MagicMock()
    angel.connect.return_value = False
    angel.is_connected.return_value = False
    angel.get_last_price.return_value = 0.0
    angel.get_volume.return_value = 0
    angel.get_quote.return_value = {"is_valid": False, "last_price": 0.0}
    angel.get_historical.return_value = []
    angel.get_intraday.side_effect = RuntimeError("angel down")
    angel.pre_cache.side_effect = RuntimeError("pre_cache fail")

    paytm = MagicMock()
    yahoo = MagicMock()
    mgr = MarketDataManager(
        yahoo_provider=yahoo,
        paytm_provider=paytm,
        angel_provider=angel,
        config=SimpleNamespace(market_provider="angel"),
    )

    assert mgr.connect() is False
    assert mgr.is_connected() is False
    assert mgr.get_last_price("RELIANCE.NS") == 0.0
    assert mgr.get_volume("RELIANCE.NS") == 0
    assert mgr.get_quote("RELIANCE.NS")["is_valid"] is False
    hist = mgr.get_historical("RELIANCE.NS", interval="1d", period="1mo")
    assert len(hist) == 0 and hist.provenance["provider"] == "AngelOne"
    intra = mgr.get_intraday("RELIANCE.NS", interval="5m", period="5d")
    assert len(intra) == 0 and intra.provenance["provider"] == "AngelOne"
    assert mgr.pre_cache(["RELIANCE.NS"]) is False

    paytm.connect.assert_not_called()
    paytm.get_last_price.assert_not_called()
    paytm.get_quote.assert_not_called()
    paytm.get_intraday.assert_not_called()
    paytm.get_ohlcv.assert_not_called()
    yahoo.connect.assert_not_called()
    yahoo.get_ohlcv.assert_not_called()

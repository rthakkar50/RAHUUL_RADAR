"""
Offline unit tests for AngelOneProvider optional WebSocket cache integration (Stage 2).
Zero live connections, zero .env loading, deterministic mocked WebSocket & REST.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List
from unittest.mock import MagicMock, patch

import pytest

from market.angel_auth_manager import AngelAuthManager
from market.angel_provider import AngelOneProvider


class _MockWSClient:
    def __init__(self) -> None:
        self.callbacks: List[Callable[[Dict[str, Any]], None]] = []
        self.connect_called = False
        self.disconnect_called = False

    def add_callback(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        if cb not in self.callbacks:
            self.callbacks.append(cb)

    def remove_callback(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        if cb in self.callbacks:
            self.callbacks.remove(cb)

    def connect(self) -> None:
        self.connect_called = True

    def disconnect(self) -> None:
        self.disconnect_called = True

    def emit(self, event: Any) -> None:
        for cb in list(self.callbacks):
            cb(event)


def _mock_http_resp(body: Dict[str, Any]):
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = body
    return resp


@pytest.fixture
def provider_factory(monkeypatch):
    AngelAuthManager.reset_for_testing()
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    auth = MagicMock()
    auth.is_authenticated = True
    auth.last_error = None
    auth.get_auth_headers.return_value = {"Authorization": "Bearer synth", "X-PrivateKey": "synth"}

    def _make(**kwargs):
        prov = AngelOneProvider(auth_manager=auth, **kwargs)
        prov.load_instruments(
            raw_data=[
                {"token": "2885", "symbol": "RELIANCE-EQ", "name": "RELIANCE", "exch_seg": "NSE", "instrumenttype": "", "expiry": ""},
                {"token": "500325", "symbol": "RELIANCE", "name": "RELIANCE", "exch_seg": "BSE", "instrumenttype": "", "expiry": ""},
            ]
        )
        return prov

    yield _make
    AngelAuthManager.reset_for_testing()


def test_01_default_rest_only_constructor_and_no_auto_connect(provider_factory):
    prov = provider_factory()
    assert prov._ws_client is None
    assert prov.is_connected() is False

    ws = _MockWSClient()
    prov2 = provider_factory(ws_client=ws)
    assert ws.connect_called is False
    assert ws.disconnect_called is False
    assert len(ws.callbacks) == 1
    prov2.detach_ws_client()
    assert len(ws.callbacks) == 0
    assert ws.disconnect_called is False


def test_02_fresh_ltp_cache_used_without_rest(provider_factory):
    ws = _MockWSClient()
    prov = provider_factory(ws_client=ws, ws_cache_ttl_seconds=15.0)
    ws.emit({
        "provider": "angel",
        "subscription_mode": 1,
        "exchange_type": 1,
        "symbol_token": "2885",
        "ltp": 1325.5,
        "exchange_timestamp": datetime(2026, 12, 9, 5, 0, tzinfo=timezone.utc),
    })
    with patch("market.angel_provider.requests.post") as m_post:
        assert prov.get_last_price("RELIANCE.NS") == 1325.5
        m_post.assert_not_called()


def test_03_expired_ltp_falls_back_to_rest(provider_factory, monkeypatch):
    ws = _MockWSClient()
    prov = provider_factory(ws_client=ws, ws_cache_ttl_seconds=5.0)
    t = 1000.0
    monkeypatch.setattr("market.angel_provider.time.monotonic", lambda: t)
    ws.emit({"provider": "angel", "subscription_mode": 1, "exchange_type": 1, "symbol_token": "2885", "ltp": 1325.5})
    t = 1006.0  # expired (> 5.0s)

    rest_resp = _mock_http_resp({"status": True, "data": {"fetched": [{"ltp": 1330.0}]}})
    with patch("market.angel_provider.requests.post", return_value=rest_resp) as m_post:
        assert prov.get_last_price("RELIANCE.NS") == 1330.0
        m_post.assert_called_once()


@pytest.mark.parametrize(
    "bad_event",
    [
        "not-a-dict",
        {"provider": "paytm", "subscription_mode": 1, "exchange_type": 1, "symbol_token": "2885", "ltp": 1325.0},
        {"provider": "angel", "subscription_mode": 4, "exchange_type": 1, "symbol_token": "2885", "ltp": 1325.0},
        {"provider": "angel", "subscription_mode": 1, "exchange_type": 99, "symbol_token": "2885", "ltp": 1325.0},
        {"provider": "angel", "subscription_mode": 1, "exchange_type": 1, "symbol_token": "", "ltp": 1325.0},
        {"provider": "angel", "subscription_mode": 1, "exchange_type": 1, "symbol_token": "2885", "ltp": float("nan")},
        {"provider": "angel", "subscription_mode": 1, "exchange_type": 1, "symbol_token": "2885", "ltp": float("inf")},
        {"provider": "angel", "subscription_mode": 1, "exchange_type": 1, "symbol_token": "2885", "ltp": -10.0},
        # Wrong exchange/token for RELIANCE.NS (BSE 500325 vs NSE 2885)
        {"provider": "angel", "subscription_mode": 1, "exchange_type": 3, "symbol_token": "500325", "ltp": 1999.0},
    ],
)
def test_04_invalid_malformed_and_wrong_identity_ltp_rejected(provider_factory, bad_event):
    ws = _MockWSClient()
    prov = provider_factory(ws_client=ws)
    ws.emit(bad_event)

    rest_resp = _mock_http_resp({"status": True, "data": {"fetched": [{"ltp": 1340.0}]}})
    with patch("market.angel_provider.requests.post", return_value=rest_resp) as m_post:
        assert prov.get_last_price("RELIANCE.NS") == 1340.0
        m_post.assert_called_once()


def test_05_ltp_only_event_rejected_by_get_quote_while_complete_quote_used(provider_factory):
    ws = _MockWSClient()
    prov = provider_factory(ws_client=ws)
    # Mode 1 LTP-only -> get_quote must NOT manufacture a quote from it
    ws.emit({"provider": "angel", "subscription_mode": 1, "exchange_type": 1, "symbol_token": "2885", "ltp": 1325.0})
    rest_resp = _mock_http_resp(
        {"status": True, "data": {"fetched": [{"ltp": 1326.0, "open": 1320.0, "high": 1330.0, "low": 1315.0, "close": 1322.0, "tradeVolume": 100}]}}
    )
    with patch("market.angel_provider.requests.post", return_value=rest_resp) as m_post:
        q = prov.get_quote("RELIANCE.NS")
        m_post.assert_called_once()
        assert q["last_price"] == 1326.0

    # Mode 2 complete Quote -> get_quote serves fresh WS quote without REST
    exch_dt = datetime(2026, 12, 9, 5, 1, tzinfo=timezone.utc)
    ws.emit({
        "provider": "angel",
        "subscription_mode": 2,
        "exchange_type": 1,
        "symbol_token": "2885",
        "ltp": 1328.0,
        "open": 1320.0,
        "high": 1332.0,
        "low": 1318.0,
        "closed_price": 1322.0,
        "volume": 5000,
        "exchange_timestamp": exch_dt,
    })
    with patch("market.angel_provider.requests.post") as m_post2:
        q2 = prov.get_quote("RELIANCE.NS")
        m_post2.assert_not_called()
        assert q2["is_valid"] is True
        assert q2["source"] == "websocket"
        assert q2["last_price"] == 1328.0
        assert q2["volume"] == 5000
        assert q2["exchange_timestamp"] == exch_dt


def test_06_expired_quote_falls_back_to_rest_and_rest_cache_separate(provider_factory, monkeypatch):
    ws = _MockWSClient()
    prov = provider_factory(ws_client=ws, ws_cache_ttl_seconds=5.0)
    t = 2000.0
    monkeypatch.setattr("market.angel_provider.time.monotonic", lambda: t)
    ws.emit({
        "provider": "angel",
        "subscription_mode": 2,
        "exchange_type": 1,
        "symbol_token": "2885",
        "ltp": 1328.0,
        "open": 1320.0,
        "high": 1332.0,
        "low": 1318.0,
        "closed_price": 1322.0,
        "volume": 5000,
    })
    assert len(prov._cache_quotes) == 0  # REST cache untouched
    t = 2010.0  # expired
    rest_resp = _mock_http_resp(
        {"status": True, "data": {"fetched": [{"ltp": 1335.0, "open": 1320.0, "high": 1336.0, "low": 1318.0, "close": 1322.0, "tradeVolume": 6000}]}}
    )
    with patch("market.angel_provider.requests.post", return_value=rest_resp) as m_post:
        q = prov.get_quote("RELIANCE.NS")
        m_post.assert_called_once()
        assert q["last_price"] == 1335.0
        assert "RELIANCE.NS" in prov._cache_quotes


def test_07_ohlcv_batch_precache_unchanged_and_thread_safe_ingestion(provider_factory):
    ws = _MockWSClient()
    prov = provider_factory(ws_client=ws)

    # Thread-safe concurrent tick ingestion
    def _worker(i: int):
        ws.emit({"provider": "angel", "subscription_mode": 1, "exchange_type": 1, "symbol_token": "2885", "ltp": 1300.0 + i})

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(20)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert prov.get_last_price("RELIANCE.NS") >= 1300.0

    # Historical OHLCV, batch quotes, and pre_cache continue using REST
    candle_resp = _mock_http_resp({"status": True, "data": [["2026-12-09T09:15:00+05:30", 1320.0, 1330.0, 1315.0, 1325.0, 1000]]})
    with patch("market.angel_provider.requests.post", return_value=candle_resp) as m_hist:
        bars = prov.get_ohlcv("RELIANCE.NS", interval="1d", period="5d")
        m_hist.assert_called_once()
        assert len(bars) == 1

    batch_resp = _mock_http_resp({"status": True, "data": {"fetched": [{"exchange": "NSE", "symbolToken": "2885", "ltp": 1329.0, "tradeVolume": 200}]}})
    with patch("market.angel_provider.requests.post", return_value=batch_resp) as m_batch:
        b = prov.get_quotes_batch(["RELIANCE.NS"])
        m_batch.assert_called_once()
        assert b["RELIANCE.NS"]["last_price"] == 1329.0

    with patch("market.angel_provider.requests.post", return_value=candle_resp) as m_pre:
        pc = prov.pre_cache(["RELIANCE.NS"], interval="1d", period="5d")
        m_pre.assert_called_once()
        assert pc["succeeded"] == 1

    # Provider disconnect does not disconnect externally owned ws_client
    prov.disconnect()
    assert ws.disconnect_called is False

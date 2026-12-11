"""
Offline integration tests for MarketBroadcaster Angel One SmartStream support (Stage 3).
Zero live connections, zero .env loading, deterministic mocked adapters.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Set, Tuple
from unittest.mock import MagicMock, patch

import pytest

from market.angel_websocket import (
    EXCHANGE_BSE_CM,
    EXCHANGE_BSE_FO,
    EXCHANGE_MCX_FO,
    EXCHANGE_NSE_CM,
    EXCHANGE_NSE_FO,
    MAX_SUBSCRIPTION_UNITS,
    MODE_LTP,
)
from market.stream_manager import MarketBroadcaster


class _MockAngelWS:
    def __init__(self, fail_connect: bool = False):
        self.callbacks: List[Callable[[Dict[str, Any]], None]] = []
        self.connect_calls = 0
        self.disconnect_calls = 0
        self.connected = False
        self.fail_connect = fail_connect
        self.last_error = "mock_angel_connect_failed" if fail_connect else None
        self.subs: Dict[Tuple[int, str, int], Set[str]] = {}
        self.subscribe_calls: List[Tuple[str, int, List[str], int]] = []
        self.unsubscribe_calls: List[Tuple[str, int, List[str], int]] = []

    def add_callback(self, cb):
        if cb not in self.callbacks:
            self.callbacks.append(cb)

    def remove_callback(self, cb):
        if cb in self.callbacks:
            self.callbacks.remove(cb)

    def is_connected(self) -> bool:
        return self.connected

    async def connect(self) -> bool:
        self.connect_calls += 1
        if self.fail_connect:
            return False
        self.connected = True
        return True

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        self.connected = False

    async def subscribe(self, owner_id: str, exchange_type: int, tokens: List[str], mode: int = MODE_LTP) -> List[str]:
        self.subscribe_calls.append((owner_id, exchange_type, list(tokens), mode))
        new_keys = [t for t in tokens if (exchange_type, t, mode) not in self.subs]
        if len(self.subs) + len(new_keys) > MAX_SUBSCRIPTION_UNITS:
            raise ValueError(f"SmartStream quota exceeded: > {MAX_SUBSCRIPTION_UNITS}")
        for t in tokens:
            self.subs.setdefault((exchange_type, t, mode), set()).add(owner_id)
        return new_keys

    async def unsubscribe(self, owner_id: str, exchange_type: int, tokens: List[str], mode: int = MODE_LTP) -> List[str]:
        self.unsubscribe_calls.append((owner_id, exchange_type, list(tokens), mode))
        released = []
        for t in tokens:
            key = (exchange_type, t, mode)
            owners = self.subs.get(key)
            if owners:
                owners.discard(owner_id)
                if not owners:
                    self.subs.pop(key, None)
                    released.append(t)
        return released

    def emit(self, event: Dict[str, Any]) -> None:
        for cb in list(self.callbacks):
            cb(event)


@pytest.fixture(autouse=True)
def _reset_broadcaster(monkeypatch):
    MarketBroadcaster.reset_for_testing()
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.delenv("MARKET_PROVIDER", raising=False)
    yield
    MarketBroadcaster.reset_for_testing()


def test_01_default_provider_is_paytm_and_paytm_dhan_paths_unchanged():
    async def _run():
        mock_pb = MagicMock()
        mock_pb.is_connected.return_value = True
        mock_db = MagicMock()
        with patch("market.paytm_websocket.PaytmLiveBroadcast.get_instance", return_value=mock_pb), patch(
            "market.dhan_websocket.DhanLiveBroadcast.get_instance", return_value=mock_db
        ):
            mb = MarketBroadcaster()
            assert mb._is_angel_mode() is False
            mb.start(asyncio.get_running_loop())
            mock_pb.add_callback.assert_called_once_with(mb.on_broker_tick)
            mock_db.add_callback.assert_called_once_with(mb.on_broker_tick)
            await mb.stop()
            mock_pb.remove_callback.assert_called_once_with(mb.on_broker_tick)
            mock_db.remove_callback.assert_called_once_with(mb.on_broker_tick)
            mock_db.disconnect.assert_called_once()

    asyncio.run(_run())


def test_02_angel_mode_lazy_construction_no_auth_no_paytm_or_dhan(monkeypatch):
    monkeypatch.setenv("MARKET_PROVIDER", "angel")
    mock_pb = MagicMock()
    mock_db = MagicMock()
    with patch("market.paytm_websocket.PaytmLiveBroadcast.get_instance", return_value=mock_pb), patch(
        "market.dhan_websocket.DhanLiveBroadcast.get_instance", return_value=mock_db
    ), patch("market.angel_auth_manager.AngelAuthManager.login") as m_login:
        mb = MarketBroadcaster()
        assert mb._angel_ws is None
        m_login.assert_not_called()
        mock_pb.add_callback.assert_not_called()
        mock_db.add_callback.assert_not_called()


def test_03_angel_lifecycle_single_connection_tick_routing_and_shutdown(monkeypatch):
    monkeypatch.setenv("MARKET_PROVIDER", "angel")
    aws = _MockAngelWS()
    mb = MarketBroadcaster(angel_ws=aws)

    async def _run():
        mb.start(asyncio.get_running_loop())
        await asyncio.sleep(0.02)
        assert aws.connect_calls == 1
        assert aws.is_connected() is True

        q = await mb.register_client("client_1")
        await mb.subscribe_topics("client_1", ["2885", "BSE:500325"])
        assert len(aws.subscribe_calls) == 2

        exch_ts = datetime(2026, 12, 9, 5, 0, tzinfo=timezone.utc)
        recv_ts = datetime(2026, 12, 9, 5, 0, 1, tzinfo=timezone.utc)
        aws.emit({
            "provider": "angel",
            "symbol_token": "2885",
            "exchange_type": EXCHANGE_NSE_CM,
            "subscription_mode": MODE_LTP,
            "sequence_number": 42,
            "ltp": 1325.5,
            "volume": 1000,
            "exchange_timestamp": exch_ts,
            "received_at": recv_ts,
        })
        aws.emit({
            "provider": "angel",
            "symbol_token": "500325",
            "exchange_type": EXCHANGE_BSE_CM,
            "subscription_mode": MODE_LTP,
            "sequence_number": 43,
            "ltp": 1326.0,
            "exchange_timestamp": exch_ts,
            "received_at": recv_ts,
        })
        # Malformed Angel events (NaN / negative / empty token) must be rejected
        aws.emit({"provider": "angel", "symbol_token": "2885", "exchange_type": 1, "ltp": float("nan")})
        aws.emit({"provider": "angel", "symbol_token": "", "exchange_type": 1, "ltp": 100.0})

        await asyncio.sleep(0.02)
        ev1 = q.get_nowait()
        ev2 = q.get_nowait()
        assert q.empty() is True
        assert ev1["provider"] == "angel" and ev1["security_id"] == "2885" and ev1["ltp"] == 1325.5
        assert ev1["sequence_number"] == 42
        assert ev1["exchange_timestamp"] == exch_ts.isoformat()
        assert ev1["received_at"] == recv_ts.isoformat()
        assert ev2["security_id"] == "BSE_CM:500325" and ev2["exchange_type"] == EXCHANGE_BSE_CM

        with patch("market.angel_auth_manager.AngelAuthManager.logout") as m_logout:
            await mb.stop()
            m_logout.assert_not_called()
        assert aws.disconnect_calls == 1
        assert len(aws.callbacks) == 0

    asyncio.run(_run())


def test_04_angel_refcounting_disconnect_cleanup_and_quota(monkeypatch):
    monkeypatch.setenv("MARKET_PROVIDER", "angel")
    aws = _MockAngelWS()
    mb = MarketBroadcaster(angel_ws=aws)

    async def _run():
        mb.start(asyncio.get_running_loop())
        await asyncio.sleep(0.02)

        await mb.register_client("c1")
        await mb.register_client("c2")
        await mb.subscribe_topics("c1", ["2885"])
        await mb.subscribe_topics("c1", ["2885"])  # duplicate same owner
        await mb.subscribe_topics("c2", ["2885"])  # second owner
        assert len(aws.subscribe_calls) == 1  # upstream subscribed only once

        await mb.unsubscribe_topics("c1", ["2885"])
        assert len(aws.unsubscribe_calls) == 0  # c2 still owns it

        await mb.unregister_client("c2")
        assert len(aws.unsubscribe_calls) == 1  # final owner released

        # Quota exceeded (> 1000) is surfaced safely in _last_angel_error without crashing
        await mb.register_client("c3")
        bulk = [str(10000 + i) for i in range(MAX_SUBSCRIPTION_UNITS + 1)]
        await mb.subscribe_topics("c3", bulk)
        assert "quota" in (mb._last_angel_error or "").lower()

        await mb.stop()

    asyncio.run(_run())


def test_05_angel_failure_isolation_no_paytm_or_dhan_fallback(monkeypatch, caplog):
    monkeypatch.setenv("MARKET_PROVIDER", "angel")
    aws = _MockAngelWS(fail_connect=True)
    mock_pb = MagicMock()
    mock_db = MagicMock()
    mb = MarketBroadcaster(angel_ws=aws)

    async def _run():
        with caplog.at_level(logging.DEBUG), patch(
            "market.paytm_websocket.PaytmLiveBroadcast.get_instance", return_value=mock_pb
        ), patch("market.dhan_websocket.DhanLiveBroadcast.get_instance", return_value=mock_db):
            mb.start(asyncio.get_running_loop())
            await asyncio.sleep(0.03)
            assert mb._last_angel_error == "mock_angel_connect_failed"
            mock_pb.connect.assert_not_called()
            mock_db.connect.assert_not_called()
            await mb.stop()

    asyncio.run(_run())


def test_06_angel_never_calls_paytm_resolver_and_fails_closed_on_unknown(monkeypatch):
    monkeypatch.setenv("MARKET_PROVIDER", "angel")
    aws = _MockAngelWS()
    mb = MarketBroadcaster(angel_ws=aws)

    async def _run():
        with patch("market.paytm_provider.PaytmMoneyProvider._get_security_id") as m_paytm_res:
            mb.start(asyncio.get_running_loop())
            await mb.register_client("c1")
            res = await mb.subscribe_topics("c1", ["UNKNOWN_SYMBOL_XYZ", "FOO:12345"])
            m_paytm_res.assert_not_called()
            assert res == []
            assert len(aws.subscribe_calls) == 0
            assert mb._last_angel_error is not None
            await mb.stop()

    asyncio.run(_run())


def test_07_angel_injected_resolver_and_exchange_segment_isolation(monkeypatch):
    monkeypatch.setenv("MARKET_PROVIDER", "angel")
    aws = _MockAngelWS()

    def _resolver(sym: str):
        mapping = {
            "RELIANCE": {"exch_seg": "NSE", "token": "2885"},
            "NIFTYFUT": {"exch_seg": "NFO", "token": "35001"},
            "SENSEXFUT": {"exch_seg": "BFO", "token": "88001"},
            "CRUDEOIL": "MCX_FO:44001",
        }
        return mapping.get(sym)

    mb = MarketBroadcaster(angel_ws=aws, angel_symbol_resolver=_resolver)

    async def _run():
        mb.start(asyncio.get_running_loop())
        q_nse = await mb.register_client("c_nse")
        q_nfo = await mb.register_client("c_nfo")
        q_bse = await mb.register_client("c_bse")
        q_bfo = await mb.register_client("c_bfo")
        q_mcx = await mb.register_client("c_mcx")

        await mb.subscribe_topics("c_nse", ["RELIANCE"])
        await mb.subscribe_topics("c_nfo", ["NIFTYFUT"])
        await mb.subscribe_topics("c_bse", ["BSE:500325"])
        await mb.subscribe_topics("c_bfo", ["SENSEXFUT"])
        await mb.subscribe_topics("c_mcx", ["CRUDEOIL"])

        # Verify exact exchange_type routing: NFO!=NSE_CM, BFO!=BSE_CM, MCX=5
        exch_by_tok = {toks[0]: exch for _, exch, toks, _ in aws.subscribe_calls}
        assert exch_by_tok["2885"] == EXCHANGE_NSE_CM
        assert exch_by_tok["35001"] == EXCHANGE_NSE_FO
        assert exch_by_tok["500325"] == EXCHANGE_BSE_CM
        assert exch_by_tok["88001"] == EXCHANGE_BSE_FO
        assert exch_by_tok["44001"] == EXCHANGE_MCX_FO

        # Emit NSE_FO tick -> must reach q_nfo ONLY, never q_nse
        aws.emit({"provider": "angel", "symbol_token": "35001", "exchange_type": EXCHANGE_NSE_FO, "ltp": 24500.0})
        # Emit BSE_FO tick -> must reach q_bfo ONLY, never q_bse
        aws.emit({"provider": "angel", "symbol_token": "88001", "exchange_type": EXCHANGE_BSE_FO, "ltp": 81000.0})
        # Emit MCX_FO tick -> must reach q_mcx
        aws.emit({"provider": "angel", "symbol_token": "44001", "exchange_type": EXCHANGE_MCX_FO, "ltp": 6200.0})

        await asyncio.sleep(0.03)
        assert q_nse.empty() is True
        assert q_bse.empty() is True
        ev_nfo = q_nfo.get_nowait()
        ev_bfo = q_bfo.get_nowait()
        ev_mcx = q_mcx.get_nowait()
        assert ev_nfo["exchange_type"] == EXCHANGE_NSE_FO and ev_nfo["security_id"] == "NSE_FO:35001"
        assert ev_bfo["exchange_type"] == EXCHANGE_BSE_FO and ev_bfo["security_id"] == "BSE_FO:88001"
        assert ev_mcx["exchange_type"] == EXCHANGE_MCX_FO and ev_mcx["security_id"] == "MCX_FO:44001"

        await mb.stop()
        assert mb._worker_task is None
        assert mb._angel_connect_task is None

    asyncio.run(_run())

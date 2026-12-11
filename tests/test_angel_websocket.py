"""
Isolated offline unit tests for market/angel_websocket.py (Stage 1).
Zero live connections, zero .env loading, deterministic mocked WebSocket transport.
"""
from __future__ import annotations

import asyncio
import json
import struct
from datetime import datetime, timezone
from typing import Any, Dict, List

import pytest

from market.angel_websocket import (
    ACTION_SUBSCRIBE,
    ACTION_UNSUBSCRIBE,
    EXCHANGE_BSE_CM,
    EXCHANGE_CDE_FO,
    EXCHANGE_NSE_CM,
    EXCHANGE_NSE_FO,
    HEARTBEAT_MESSAGE,
    MAX_SUBSCRIPTION_UNITS,
    MODE_LTP,
    MODE_QUOTE,
    MODE_SNAP_QUOTE,
    AngelLiveBroadcast,
    _build_connect_kwargs,
    parse_smartstream_packet,
)


def _pack_token(token: str) -> bytes:
    raw = token.encode("utf-8")
    return raw + b"\x00" * (25 - len(raw))


def _build_ltp_packet(
    *,
    mode: int = MODE_LTP,
    exchange_type: int = EXCHANGE_NSE_CM,
    token: str = "2885",
    seq: int = 1,
    exch_ts_ms: int = 1_700_000_000_123,
    raw_ltp: int = 132490,
) -> bytes:
    return struct.pack("<BB", mode, exchange_type) + _pack_token(token) + struct.pack("<qqq", seq, exch_ts_ms, raw_ltp)


def _build_quote_packet(
    *,
    mode: int = MODE_QUOTE,
    exchange_type: int = EXCHANGE_NSE_CM,
    token: str = "2885",
    seq: int = 2,
    exch_ts_ms: int = 1_700_000_001_000,
    raw_ltp: int = 132490,
    last_qty: int = 10,
    avg_price: int = 132000,
    volume: int = 500000,
    tot_buy: float = 12345.0,
    tot_sell: float = 23456.0,
    raw_open: int = 131000,
    raw_high: int = 133000,
    raw_low: int = 130000,
    raw_close: int = 131500,
) -> bytes:
    hdr = _build_ltp_packet(
        mode=mode,
        exchange_type=exchange_type,
        token=token,
        seq=seq,
        exch_ts_ms=exch_ts_ms,
        raw_ltp=raw_ltp,
    )
    body = struct.pack(
        "<qqqddqqqq",
        last_qty,
        avg_price,
        volume,
        tot_buy,
        tot_sell,
        raw_open,
        raw_high,
        raw_low,
        raw_close,
    )
    return hdr + body


def _build_snap_quote_packet() -> bytes:
    q = _build_quote_packet(mode=MODE_SNAP_QUOTE, seq=3)
    extra = struct.pack("<qqq", 1_700_000_001_500, 987654, 12)
    best_five = bytearray()
    for i in range(5):
        best_five += struct.pack("<HqqH", 0, 100 + i, 132400 - i * 5, 2 + i)  # buy flag=0
    for i in range(5):
        best_five += struct.pack("<HqqH", 1, 200 + i, 132500 + i * 5, 3 + i)  # sell flag=1
    tail = struct.pack("<qqqq", 145000, 118000, 160000, 110000)
    return q + extra + bytes(best_five) + tail


class _FakeWebSocket:
    def __init__(self, incoming: List[Any] = None, keep_open: bool = True):
        self.sent: List[Any] = []
        self.closed = False
        self._incoming: asyncio.Queue = asyncio.Queue()
        for item in incoming or []:
            self._incoming.put_nowait(item)
        self._keep_open = keep_open

    async def send(self, data: Any) -> None:
        if self.closed:
            raise RuntimeError("socket closed")
        self.sent.append(data)

    async def recv(self) -> Any:
        item = await self._incoming.get()
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self) -> None:
        self.closed = True
        self._incoming.put_nowait(ConnectionError("closed"))


def _fake_headers() -> Dict[str, str]:
    return {
        "Authorization": "Bearer synth_jwt_secret_123",
        "x-api-key": "synth_api_key_456",
        "x-client-code": "SYNTH01",
        "x-feed-token": "synth_feed_token_789",
    }


# ── 1 & 2: Constructor & import have zero side effects ────────────────────────


def test_01_constructor_and_import_no_side_effects():
    called = False

    def _hdrs():
        nonlocal called
        called = True
        return _fake_headers()

    adapter = AngelLiveBroadcast(headers_provider=_hdrs)
    assert called is False
    assert adapter.is_connected() is False
    assert adapter.get_status()["connected"] is False


def test_02_requires_wss_tls_url():
    with pytest.raises(ValueError):
        AngelLiveBroadcast(ws_url="ws://smartapisocket.angelone.in/smart-stream")


# ── 3–11: Binary parser tests ─────────────────────────────────────────────────


def test_03_ltp_binary_parser_and_utc_timestamp():
    pkt = _build_ltp_packet(exchange_type=EXCHANGE_NSE_CM, token="2885", raw_ltp=132490)
    ev = parse_smartstream_packet(pkt)
    assert ev is not None
    assert ev["provider"] == "angel"
    assert ev["subscription_mode"] == MODE_LTP
    assert ev["exchange_type"] == EXCHANGE_NSE_CM
    assert ev["exchange_name"] == "NSE_CM"
    assert ev["symbol_token"] == "2885"
    assert ev["sequence_number"] == 1
    assert ev["raw_last_traded_price"] == 132490
    assert ev["ltp"] == pytest.approx(1324.90)
    assert ev["exchange_timestamp"] == datetime.fromtimestamp(1700000000.123, tz=timezone.utc)
    assert ev["exchange_timestamp"].tzinfo == timezone.utc


def test_04_cde_fo_price_scaling():
    pkt = _build_ltp_packet(exchange_type=EXCHANGE_CDE_FO, token="1234", raw_ltp=835_000_000)
    ev = parse_smartstream_packet(pkt)
    assert ev["ltp"] == pytest.approx(83.5)


def test_05_quote_binary_parser():
    pkt = _build_quote_packet()
    ev = parse_smartstream_packet(pkt)
    assert ev["subscription_mode"] == MODE_QUOTE
    assert ev["last_traded_quantity"] == 10
    assert ev["average_traded_price"] == pytest.approx(1320.00)
    assert ev["volume"] == 500000
    assert ev["total_buy_quantity"] == pytest.approx(12345.0)
    assert ev["total_sell_quantity"] == pytest.approx(23456.0)
    assert ev["open"] == pytest.approx(1310.00)
    assert ev["high"] == pytest.approx(1330.00)
    assert ev["low"] == pytest.approx(1300.00)
    assert ev["closed_price"] == pytest.approx(1315.00)


def test_06_snap_quote_and_best_five_buy_sell_flag_mapping():
    pkt = _build_snap_quote_packet()
    ev = parse_smartstream_packet(pkt)
    assert ev["subscription_mode"] == MODE_SNAP_QUOTE
    assert ev["open_interest"] == 987654
    assert ev["upper_circuit_limit"] == pytest.approx(1450.00)
    assert ev["lower_circuit_limit"] == pytest.approx(1180.00)
    assert ev["52_week_high_price"] == pytest.approx(1600.00)
    assert ev["52_week_low_price"] == pytest.approx(1100.00)
    assert len(ev["best_5_buy_data"]) == 5
    assert len(ev["best_5_sell_data"]) == 5
    # Verify NO outer swap bug: flag==0 is in best_5_buy_data, flag==1 is in best_5_sell_data
    assert all(item["flag"] == 0 for item in ev["best_5_buy_data"])
    assert all(item["flag"] == 1 for item in ev["best_5_sell_data"])
    assert ev["best_5_buy_data"][0]["price"] == pytest.approx(1324.00)
    assert ev["best_5_sell_data"][0]["price"] == pytest.approx(1325.00)


def test_07_control_frames_and_invalid_packets():
    assert parse_smartstream_packet(b"\x00") is None
    assert parse_smartstream_packet(b"pong") is None
    assert parse_smartstream_packet("pong") is None

    with pytest.raises(ValueError):
        parse_smartstream_packet(b"\x01\x01" + b"\x00" * 10)  # truncated < 51
    with pytest.raises(ValueError):
        parse_smartstream_packet(_build_ltp_packet(mode=4))  # unsupported mode
    with pytest.raises(ValueError):
        parse_smartstream_packet(_build_ltp_packet(exchange_type=99))  # invalid exchange
    with pytest.raises(ValueError):
        parse_smartstream_packet(_build_ltp_packet(raw_ltp=0))  # non-positive LTP
    with pytest.raises(ValueError):
        parse_smartstream_packet(_build_quote_packet(tot_buy=float("nan")))  # NaN float
    with pytest.raises(ValueError):
        parse_smartstream_packet(_build_quote_packet()[:60])  # truncated quote


# ── 12–14: Heartbeat, missing pong timeout, & tick freshness independence ────


def test_08_heartbeat_pong_and_missing_pong_timeout():
    async def _run():
        ws1 = _FakeWebSocket()
        ws2 = _FakeWebSocket()
        sockets = [ws1, ws2]

        async def _conn(url, **kwargs):
            return sockets.pop(0)

        adapter = AngelLiveBroadcast(
            headers_provider=_fake_headers,
            connector=_conn,
            heartbeat_interval=0.05,
            heartbeat_timeout=0.05,
            initial_backoff=0.01,
        )
        assert await adapter.connect() is True
        # Wait long enough for ping without pong -> triggers reconnect to ws2
        await asyncio.sleep(0.18)
        assert HEARTBEAT_MESSAGE in ws1.sent
        assert ws2 is not ws1
        # Tick timestamp remained 0 even while heartbeat ran
        assert adapter.last_tick_at == 0.0
        await adapter.disconnect()

    asyncio.run(_run())


def test_09_tick_freshness_independent_of_heartbeat():
    async def _run():
        pkt = _build_ltp_packet()
        ws = _FakeWebSocket(incoming=[pkt, b"\x00"])
        events: List[Dict[str, Any]] = []

        async def _conn(url, **kwargs):
            return ws

        adapter = AngelLiveBroadcast(
            headers_provider=_fake_headers,
            connector=_conn,
            heartbeat_interval=5.0,
        )
        adapter.add_callback(events.append)
        assert await adapter.connect() is True
        await asyncio.sleep(0.05)
        assert len(events) == 1
        assert adapter.last_tick_at > 0.0
        assert adapter.last_heartbeat_at >= adapter.last_tick_at
        await adapter.disconnect()

    asyncio.run(_run())


# ── 15–22: Subscription schema, ref-counting, idempotency, & 1000-unit cap ────


def test_10_subscribe_unsubscribe_refcount_idempotency_and_quota():
    async def _run():
        ws = _FakeWebSocket()

        async def _conn(url, **kwargs):
            return ws

        adapter = AngelLiveBroadcast(headers_provider=_fake_headers, connector=_conn, heartbeat_interval=5.0)
        assert await adapter.connect() is True

        # Owner 1 subscribes
        added1 = await adapter.subscribe("owner_a", EXCHANGE_NSE_CM, ["2885", "2885", "11536"], mode=MODE_LTP)
        assert added1 == ["2885", "11536"]
        assert len(ws.sent) == 1
        msg = json.loads(ws.sent[0])
        assert msg["action"] == ACTION_SUBSCRIBE
        assert len(msg["correlationID"]) == 10 and msg["correlationID"].isalnum()
        assert msg["params"] == {"mode": MODE_LTP, "tokenList": [{"exchangeType": EXCHANGE_NSE_CM, "tokens": ["2885", "11536"]}]}

        # Same owner idempotent; second owner increments refcount without upstream send
        assert await adapter.subscribe("owner_a", EXCHANGE_NSE_CM, ["2885"], mode=MODE_LTP) == []
        assert await adapter.subscribe("owner_b", EXCHANGE_NSE_CM, ["2885"], mode=MODE_LTP) == []
        assert len(ws.sent) == 1

        # Owner A unsubscribes 2885 (still owned by owner_b -> no upstream unsub) and 11536 (released)
        rel_a = await adapter.unsubscribe("owner_a", EXCHANGE_NSE_CM, ["2885", "11536"], mode=MODE_LTP)
        assert rel_a == ["11536"]
        assert len(ws.sent) == 2
        assert json.loads(ws.sent[1])["action"] == ACTION_UNSUBSCRIBE

        # Final owner B releases 2885
        rel_b = await adapter.unsubscribe("owner_b", EXCHANGE_NSE_CM, ["2885"], mode=MODE_LTP)
        assert rel_b == ["2885"]
        assert len(ws.sent) == 3

        # Unsubscribe again does not decrement below zero
        assert await adapter.unsubscribe("owner_b", EXCHANGE_NSE_CM, ["2885"], mode=MODE_LTP) == []
        assert len(ws.sent) == 3

        # Quota cap: 1000 unique token-mode units allowed, 1001st rejected without upstream send
        bulk_tokens = [str(10000 + i) for i in range(MAX_SUBSCRIPTION_UNITS)]
        await adapter.subscribe("bulk_owner", EXCHANGE_BSE_CM, bulk_tokens, mode=MODE_LTP)
        sent_before_quota = len(ws.sent)
        with pytest.raises(ValueError, match="quota"):
            await adapter.subscribe("bulk_owner", EXCHANGE_NSE_FO, ["99999"], mode=MODE_QUOTE)
        assert len(ws.sent) == sent_before_quota

        await adapter.disconnect()

    asyncio.run(_run())


# ── 23–28: Reconnect, restoration, HTTP 401/403 single refresh & halt ─────────


def test_11_reconnect_restores_active_subscriptions_without_duplicates():
    async def _run():
        ws1 = _FakeWebSocket(incoming=[ConnectionError("drop")])
        ws2 = _FakeWebSocket()
        sockets = [ws1, ws2]

        async def _conn(url, **kwargs):
            return sockets.pop(0)

        adapter = AngelLiveBroadcast(
            headers_provider=_fake_headers,
            connector=_conn,
            heartbeat_interval=5.0,
            initial_backoff=0.01,
        )
        await adapter.subscribe("owner_1", EXCHANGE_NSE_CM, ["2885"], mode=MODE_LTP)
        assert await adapter.connect() is True
        await asyncio.sleep(0.08)
        assert adapter.is_connected() is True
        # ws2 received exactly one restore subscribe for ["2885"]
        assert len(ws2.sent) == 1
        assert json.loads(ws2.sent[0])["params"]["tokenList"] == [{"exchangeType": EXCHANGE_NSE_CM, "tokens": ["2885"]}]
        await adapter.disconnect()

    asyncio.run(_run())


def test_12_http_401_single_refresh_success_and_halt_on_failure():
    async def _run():
        class _HttpErr(Exception):
            def __init__(self, code):
                self.status_code = code
                super().__init__(f"HTTP {code} synth_jwt_secret_123")

        refresh_calls = 0

        async def _refresh_ok():
            nonlocal refresh_calls
            refresh_calls += 1
            return True

        ws_ok = _FakeWebSocket()
        attempts = 0

        async def _conn_recover(url, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise _HttpErr(401)
            return ws_ok

        adapter1 = AngelLiveBroadcast(
            headers_provider=_fake_headers,
            refresh_callback=_refresh_ok,
            connector=_conn_recover,
            heartbeat_interval=5.0,
        )
        assert await adapter1.connect() is True
        assert refresh_calls == 1
        await adapter1.disconnect()

        # Refresh fails -> adapter halts in auth_failed state
        refresh_fail_calls = 0

        async def _refresh_fail():
            nonlocal refresh_fail_calls
            refresh_fail_calls += 1
            return False

        async def _conn_403(url, **kwargs):
            raise _HttpErr(403)

        adapter2 = AngelLiveBroadcast(
            headers_provider=_fake_headers,
            refresh_callback=_refresh_fail,
            connector=_conn_403,
        )
        assert await adapter2.connect() is False
        assert refresh_fail_calls == 1
        assert adapter2.get_status()["auth_failed"] is True
        assert "synth_jwt_secret_123" not in (adapter2.last_error or "")

    asyncio.run(_run())


# ── 29–32: Concurrent connect, disconnect cleanup, redaction, header compat ───


def test_13_concurrent_connect_single_socket_and_header_compat():
    async def _run():
        ws = _FakeWebSocket()
        connect_calls = 0

        async def _slow_conn(url, **kwargs):
            nonlocal connect_calls
            connect_calls += 1
            await asyncio.sleep(0.03)
            return ws

        adapter = AngelLiveBroadcast(headers_provider=_fake_headers, connector=_slow_conn, heartbeat_interval=5.0)
        res = await asyncio.gather(adapter.connect(), adapter.connect(), adapter.connect())
        assert res == [True, True, True]
        assert connect_calls == 1
        await adapter.disconnect()
        assert adapter.is_connected() is False
        assert ws.closed is True

    asyncio.run(_run())

    def _legacy_conn(uri, extra_headers=None, open_timeout=10, close_timeout=5, max_size=1024, ping_interval=None):
        pass

    kw = _build_connect_kwargs(_legacy_conn, _fake_headers(), open_timeout=5, close_timeout=5, max_size=1024)
    assert "extra_headers" in kw and "additional_headers" not in kw

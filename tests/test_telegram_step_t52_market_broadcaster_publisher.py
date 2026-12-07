import asyncio
import datetime
import math
import threading

import pytest

from core.telegram_service import TelegramService
from market.stream_manager import MarketBroadcaster


@pytest.fixture(autouse=True)
def reset_broadcaster():
    MarketBroadcaster.reset_for_testing()
    yield
    MarketBroadcaster.reset_for_testing()


def test_allowed_alert_events_constant():
    assert MarketBroadcaster.WS_ALLOWED_ALERT_EVENTS == frozenset(
        {"trade_alert", "scanner_signal", "risk_alert"}
    )


def test_publish_trade_alert_dict_delivers_to_client():
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q = await broadcaster.register_client("tg-client-1")

        count = broadcaster.publish_alert_event(
            {
                "event_type": "trade_alert",
                "symbol": "RELIANCE",
                "signal": "BUY",
                "price": 2850.5,
                "confidence": 88.0,
                "risk_reward": 2.5,
                "freshness": "LIVE",
            }
        )

        assert count == 1
        item = q.get_nowait()
        assert item["event_type"] == "trade_alert"
        assert item["symbol"] == "RELIANCE"
        assert item["signal"] == "BUY"
        assert item["price"] == 2850.5
        assert item["confidence"] == 88.0
        assert item["risk_reward"] == 2.5
        assert item["freshness"] == "LIVE"
        assert isinstance(item["timestamp"], str) and len(item["timestamp"]) > 0

    asyncio.run(scenario())


def test_publish_scanner_signal_kwargs_delivers_to_client():
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q = await broadcaster.register_client("tg-client-1")

        count = broadcaster.publish_alert_event(
            event_type="scanner_signal",
            symbol="TCS",
            signal="SELL",
            price=3900.0,
            confidence=76.5,
        )

        assert count == 1
        item = q.get_nowait()
        assert item["event_type"] == "scanner_signal"
        assert item["symbol"] == "TCS"
        assert item["signal"] == "SELL"
        assert item["price"] == 3900.0
        assert item["confidence"] == 76.5

    asyncio.run(scenario())


def test_publish_risk_alert_delivers_to_client():
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q = await broadcaster.register_client("tg-client-1")

        count = broadcaster.publish_alert_event(
            event_type="risk_alert",
            symbol="BANKNIFTY",
            signal="EXIT",
            price=48200.0,
        )

        assert count == 1
        item = q.get_nowait()
        assert item["event_type"] == "risk_alert"
        assert item["symbol"] == "BANKNIFTY"

    asyncio.run(scenario())


def test_publish_alert_fanout_to_multiple_clients():
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q1 = await broadcaster.register_client("client-a")
        q2 = await broadcaster.register_client("client-b")
        q3 = await broadcaster.register_client("client-c")

        count = broadcaster.publish_alert_event(
            event_type="trade_alert",
            symbol="INFY",
            signal="BUY",
            price=1600.0,
        )

        assert count == 3
        for q in (q1, q2, q3):
            item = q.get_nowait()
            assert item["event_type"] == "trade_alert"
            assert item["symbol"] == "INFY"

    asyncio.run(scenario())


def test_publish_alert_zero_clients_returns_zero():
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        count = broadcaster.publish_alert_event(
            event_type="trade_alert",
            symbol="HDFCBANK",
            signal="BUY",
            price=1700.0,
        )
        assert count == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("bad_type", ["tick", "broker_status", "unknown", "", "   ", None, 123])
def test_publish_rejects_unsupported_event_type(bad_type):
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q = await broadcaster.register_client("tg-client")

        count = broadcaster.publish_alert_event({"event_type": bad_type, "symbol": "SBIN"})
        assert count == 0
        assert q.empty()

    asyncio.run(scenario())


@pytest.mark.parametrize("bad_symbol", ["", "   ", None, 12345])
def test_publish_rejects_missing_or_invalid_symbol(bad_symbol):
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q = await broadcaster.register_client("tg-client")

        count = broadcaster.publish_alert_event({"event_type": "trade_alert", "symbol": bad_symbol})
        assert count == 0
        assert q.empty()

    asyncio.run(scenario())


@pytest.mark.parametrize("bad_event", ["string", 123, ["list"], object()])
def test_publish_rejects_non_dict_event(bad_event):
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q = await broadcaster.register_client("tg-client")

        count = broadcaster.publish_alert_event(bad_event)  # type: ignore[arg-type]
        assert count == 0
        assert q.empty()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "bad_extra",
    [
        {"obj": object()},
        {"bad_set": {1, 2}},
        {"price": float("nan")},
        {"price": math.inf},
        {"confidence": -math.inf},
    ],
)
def test_publish_rejects_non_json_serializable_payload(bad_extra):
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q = await broadcaster.register_client("tg-client")

        count = broadcaster.publish_alert_event(
            {"event_type": "trade_alert", "symbol": "ICICIBANK", **bad_extra}
        )
        assert count == 0
        assert q.empty()

    asyncio.run(scenario())


def test_publish_preserves_explicit_timestamp_and_defaults_blank_timestamp():
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q = await broadcaster.register_client("tg-client")

        explicit_ts = "2026-12-01T09:15:00+00:00"
        broadcaster.publish_alert_event(
            event_type="trade_alert",
            symbol="AXISBANK",
            timestamp=explicit_ts,
        )
        first = q.get_nowait()
        assert first["timestamp"] == explicit_ts

        broadcaster.publish_alert_event(
            event_type="trade_alert",
            symbol="AXISBANK",
            timestamp="   ",
        )
        second = q.get_nowait()
        parsed = datetime.datetime.fromisoformat(second["timestamp"])
        assert parsed.tzinfo is not None

    asyncio.run(scenario())


def test_publish_preserves_extra_metadata_and_strips_symbol():
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q = await broadcaster.register_client("tg-client")

        count = broadcaster.publish_alert_event(
            event_type="scanner_signal",
            symbol="  WIPRO  ",
            signal="BUY",
            strategy="SWING_BREAKOUT",
        )
        assert count == 1
        item = q.get_nowait()
        assert item["symbol"] == "WIPRO"
        assert item["strategy"] == "SWING_BREAKOUT"

    asyncio.run(scenario())


def test_published_event_compatible_with_telegram_format_ws_alert():
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q = await broadcaster.register_client("tg-consumer")

        broadcaster.publish_alert_event(
            event_type="trade_alert",
            symbol="LT",
            signal="BUY",
            price=3650.25,
            confidence=84.0,
            risk_reward=2.1,
            freshness="LIVE",
        )

        event = q.get_nowait()
        assert event["event_type"] in TelegramService.WS_ALLOWED_EVENTS
        formatted = TelegramService().format_ws_alert(event)
        assert "LT" in formatted
        assert "BUY" in formatted
        assert "3650.25" in formatted

    asyncio.run(scenario())


def test_publish_from_background_thread_uses_call_soon_threadsafe():
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        broadcaster.start(loop=asyncio.get_running_loop())
        try:
            q = await broadcaster.register_client("tg-thread-client")
            results = []

            def worker():
                res = broadcaster.publish_alert_event(
                    event_type="trade_alert",
                    symbol="MARUTI",
                    signal="BUY",
                    price=12400.0,
                )
                results.append(res)

            t = threading.Thread(target=worker)
            t.start()
            t.join(timeout=2.0)

            assert results == [1]
            item = await asyncio.wait_for(q.get(), timeout=2.0)
            assert item["event_type"] == "trade_alert"
            assert item["symbol"] == "MARUTI"
        finally:
            await broadcaster.stop()

    asyncio.run(scenario())


def test_publish_slow_client_queue_full_drops_oldest_without_blocking():
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        slow_q = await broadcaster.register_client("slow-client", queue_size=2)
        fast_q = await broadcaster.register_client("fast-client", queue_size=10)

        for idx in range(4):
            count = broadcaster.publish_alert_event(
                event_type="scanner_signal",
                symbol=f"SYM{idx}",
                signal="BUY",
            )
            assert count == 2

        assert slow_q.qsize() == 2
        assert fast_q.qsize() == 4
        slow_items = [slow_q.get_nowait()["symbol"], slow_q.get_nowait()["symbol"]]
        assert slow_items == ["SYM2", "SYM3"]
        assert broadcaster.get_stats()["client_dropped"] == 2

    asyncio.run(scenario())


def test_publish_with_closed_loop_returns_zero_safely():
    broadcaster = MarketBroadcaster.get_instance()
    loop = asyncio.new_event_loop()
    broadcaster._loop = loop
    broadcaster._clients["c1"] = asyncio.Queue(maxsize=10)
    loop.close()

    count = broadcaster.publish_alert_event(
        event_type="trade_alert",
        symbol="TITAN",
        signal="BUY",
    )
    assert count == 0


def test_publish_without_event_loop_returns_zero_safely():
    broadcaster = MarketBroadcaster.get_instance()
    count = broadcaster.publish_alert_event(
        event_type="trade_alert",
        symbol="TITAN",
        signal="BUY",
    )
    assert count == 0


def test_market_tick_flow_unaffected_after_alert_publish():
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        broadcaster.start(loop=asyncio.get_running_loop())
        try:
            q = await broadcaster.register_client("mixed-client")
            await broadcaster.subscribe_topics("mixed-client", ["RELIANCE"])

            alert_count = broadcaster.publish_alert_event(
                event_type="trade_alert",
                symbol="RELIANCE",
                signal="BUY",
                price=2850.0,
            )
            assert alert_count == 1

            broadcaster.on_broker_tick(
                {
                    "event_type": "broker_status",
                    "data": {"connected": True},
                }
            )

            ev1 = await asyncio.wait_for(q.get(), timeout=2.0)
            ev2 = await asyncio.wait_for(q.get(), timeout=2.0)
            assert {ev1["event_type"], ev2["event_type"]} == {"trade_alert", "broker_status"}
        finally:
            await broadcaster.stop()

    asyncio.run(scenario())

"""
Unit tests for AngelOneProvider serialized historical request gate (1.0s pacing),
shared post-rejection cooldown (AB1021 / HTTP 403), and thread-safe 30s OHLCV cache.
Zero real network calls.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import threading
from unittest.mock import MagicMock

import pandas as pd
import pytest

from market.angel_auth_manager import AngelAuthManager
import market.angel_provider as angel_provider_mod
from market.angel_provider import (
    AngelOneProvider,
    CANDLE_URL,
    HISTORICAL_DAILY_WEEKLY_CACHE_TTL_SECONDS,
    HISTORICAL_MIN_INTERVAL_SECONDS,
    HISTORICAL_OHLCV_CACHE_TTL_SECONDS,
    HISTORICAL_RATE_LIMIT_COOLDOWN_SECONDS,
    QUOTE_URL,
)


def _make_mock_auth():
    auth = MagicMock(spec=AngelAuthManager)
    auth.is_authenticated = True
    auth.last_error = None
    auth.get_auth_headers.return_value = {"Authorization": "Bearer test-token"}
    auth.refresh_tokens.return_value = False
    return auth


def _make_response(status_code=200, json_body=None, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    if json_body is not None:
        resp.json.return_value = json_body
    else:
        resp.json.side_effect = ValueError("No JSON")
    return resp


def _attach_instruments(prov: AngelOneProvider):
    instruments = {
        "RELIANCE": {"exch_seg": "NSE", "token": "2885", "symbol": "RELIANCE-EQ"},
        "ICICIBANK": {"exch_seg": "NSE", "token": "4963", "symbol": "ICICIBANK-EQ"},
    }
    prov.resolve_instrument = lambda sym: instruments.get(
        str(sym).strip().upper().replace(".NS", "").replace("-EQ", "")
    )


@pytest.fixture(autouse=True)
def reset_shared_state():
    AngelOneProvider.reset_historical_rate_limiter_for_testing()
    AngelOneProvider.reset_ohlcv_cache_for_testing()
    yield
    AngelOneProvider.reset_historical_rate_limiter_for_testing()
    AngelOneProvider.reset_ohlcv_cache_for_testing()


def test_01_minimum_one_second_pacing(monkeypatch):
    assert HISTORICAL_MIN_INTERVAL_SECONDS == 1.0
    clock = {"now": 100.0}
    sleeps = []

    def fake_monotonic():
        return clock["now"]

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(angel_provider_mod.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(angel_provider_mod.time, "sleep", fake_sleep)
    monkeypatch.setattr(
        angel_provider_mod.requests,
        "post",
        lambda *a, **kw: _make_response(200, {"status": True, "data": []}),
    )

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    ok1, _, _ = prov._send_request(CANDLE_URL, {"symboltoken": "2885"})
    ok2, _, _ = prov._send_request(CANDLE_URL, {"symboltoken": "4963"})

    assert ok1 is True and ok2 is True
    assert sleeps == [pytest.approx(1.0)]


def test_02_concurrent_thread_serialization(monkeypatch):
    clock = {"now": 200.0}
    clock_lock = threading.Lock()
    in_flight = {"count": 0, "max": 0}
    send_times = []

    def fake_monotonic():
        with clock_lock:
            return clock["now"]

    def fake_sleep(seconds):
        with clock_lock:
            clock["now"] += seconds

    def fake_post(url, json=None, headers=None, timeout=None, verify=True):
        with clock_lock:
            in_flight["count"] += 1
            in_flight["max"] = max(in_flight["max"], in_flight["count"])
            send_times.append(clock["now"])
        try:
            return _make_response(200, {"status": True, "data": []})
        finally:
            with clock_lock:
                in_flight["count"] -= 1

    monkeypatch.setattr(angel_provider_mod.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(angel_provider_mod.time, "sleep", fake_sleep)
    monkeypatch.setattr(angel_provider_mod.requests, "post", fake_post)

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda i: prov._send_request(CANDLE_URL, {"idx": i}), range(4)))

    assert all(ok for ok, _, _ in results)
    assert in_flight["max"] == 1  # Strictly serialized HTTP calls
    assert len(send_times) == 4
    for a, b in zip(send_times, send_times[1:]):
        assert (b - a) >= HISTORICAL_MIN_INTERVAL_SECONDS - 1e-6


def test_03_shared_limiter_across_provider_instances(monkeypatch):
    clock = {"now": 300.0}
    sleeps = []

    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: clock["now"])

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(angel_provider_mod.time, "sleep", fake_sleep)
    monkeypatch.setattr(
        angel_provider_mod.requests,
        "post",
        lambda *a, **kw: _make_response(200, {"status": True, "data": []}),
    )

    prov_a = AngelOneProvider(auth_manager=_make_mock_auth())
    prov_b = AngelOneProvider(auth_manager=_make_mock_auth())

    assert prov_a._send_request(CANDLE_URL, {"symboltoken": "2885"})[0] is True
    assert prov_b._send_request(CANDLE_URL, {"symboltoken": "4963"})[0] is True
    assert sleeps == [pytest.approx(1.0)]


def test_04_cooldown_after_ab1021(monkeypatch):
    clock = {"now": 400.0}
    sleeps = []
    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: clock["now"])

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(angel_provider_mod.time, "sleep", fake_sleep)
    responses = iter([
        _make_response(200, {"status": False, "errorcode": "AB1021", "message": "Too many requests"}),
        _make_response(200, {"status": True, "data": []}),
    ])
    monkeypatch.setattr(angel_provider_mod.requests, "post", lambda *a, **kw: next(responses))

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    ok1, _, status1 = prov._send_request(CANDLE_URL, {"symboltoken": "2885"})
    ok2, _, status2 = prov._send_request(CANDLE_URL, {"symboltoken": "4963"})

    assert ok1 is False and status1 == "RATE_LIMIT_EXCEEDED"
    assert ok2 is True and status2 == "SUCCESS"
    assert sleeps[0] >= HISTORICAL_RATE_LIMIT_COOLDOWN_SECONDS
    assert prov.stats["rate_limit_hits"] == 1


def test_05_cooldown_after_http_403(monkeypatch):
    clock = {"now": 500.0}
    sleeps = []
    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: clock["now"])

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(angel_provider_mod.time, "sleep", fake_sleep)
    responses = iter([
        _make_response(403, text="Access denied because of exceeding access rate."),
        _make_response(200, {"status": True, "data": []}),
    ])
    monkeypatch.setattr(angel_provider_mod.requests, "post", lambda *a, **kw: next(responses))

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    ok1, _, status1 = prov._send_request(CANDLE_URL, {"symboltoken": "2885"})
    ok2, _, status2 = prov._send_request(CANDLE_URL, {"symboltoken": "4963"})

    assert ok1 is False and status1 == "RATE_LIMIT_EXCEEDED"
    assert ok2 is True and status2 == "SUCCESS"
    assert sleeps[0] >= HISTORICAL_RATE_LIMIT_COOLDOWN_SECONDS
    assert prov.stats["rate_limit_hits"] == 1


def test_06_queued_threads_cannot_bypass_cooldown(monkeypatch):
    clock = {"now": 600.0}
    clock_lock = threading.Lock()
    first_entered = threading.Event()
    second_waiting = threading.Event()
    send_times = []

    def fake_monotonic():
        with clock_lock:
            return clock["now"]

    def fake_sleep(seconds):
        with clock_lock:
            clock["now"] += seconds

    def fake_post(url, json=None, headers=None, timeout=None, verify=True):
        with clock_lock:
            idx = len(send_times)
            send_times.append(clock["now"])
        if idx == 0:
            first_entered.set()
            second_waiting.wait(timeout=2.0)
            return _make_response(403, text="Access denied because of exceeding access rate.")
        return _make_response(200, {"status": True, "data": []})

    monkeypatch.setattr(angel_provider_mod.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(angel_provider_mod.time, "sleep", fake_sleep)
    monkeypatch.setattr(angel_provider_mod.requests, "post", fake_post)

    prov = AngelOneProvider(auth_manager=_make_mock_auth())

    def t1():
        return prov._send_request(CANDLE_URL, {"t": 1})

    def t2():
        first_entered.wait(timeout=2.0)
        second_waiting.set()
        return prov._send_request(CANDLE_URL, {"t": 2})

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(t1)
        f2 = pool.submit(t2)
        r1 = f1.result(timeout=5.0)
        r2 = f2.result(timeout=5.0)

    assert r1[0] is False and r1[2] == "RATE_LIMIT_EXCEEDED"
    assert r2[0] is True and r2[2] == "SUCCESS"
    assert (send_times[1] - send_times[0]) >= HISTORICAL_RATE_LIMIT_COOLDOWN_SECONDS


def test_07_no_automatic_retry_and_unrelated_endpoint_unthrottled(monkeypatch):
    sleeps = []
    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: 700.0)
    monkeypatch.setattr(angel_provider_mod.time, "sleep", lambda s: sleeps.append(s))

    post_calls = []

    def fake_post(url, json=None, headers=None, timeout=None, verify=True):
        post_calls.append(url)
        if url == CANDLE_URL:
            return _make_response(200, {"status": False, "errorcode": "AB1021", "message": "Too many requests"})
        return _make_response(200, {"status": True, "data": {"fetched": []}})

    monkeypatch.setattr(angel_provider_mod.requests, "post", fake_post)

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    ok, _, status = prov._send_request(CANDLE_URL, {"symboltoken": "2885"})
    assert ok is False and status == "RATE_LIMIT_EXCEEDED"
    assert len(post_calls) == 1

    # Unrelated QUOTE_URL is not throttled by historical cooldown
    assert prov._send_request(QUOTE_URL, {"mode": "FULL"})[0] is True
    assert sleeps == []


def test_08_auth_errors_remain_distinct(monkeypatch):
    clock = {"now": 800.0}

    def fake_sleep(seconds):
        clock["now"] += seconds

    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(angel_provider_mod.time, "sleep", fake_sleep)

    responses = iter([
        _make_response(401, json_body={"status": False, "message": "Invalid Token"}),
        _make_response(200, json_body={"status": False, "errorcode": "AG8001", "message": "Token expired"}),
    ])
    monkeypatch.setattr(angel_provider_mod.requests, "post", lambda *a, **kw: next(responses))

    auth = _make_mock_auth()
    auth.refresh_tokens.return_value = False
    prov = AngelOneProvider(auth_manager=auth)

    ok1, _, status1 = prov._send_request(CANDLE_URL, {"symboltoken": "2885"})
    ok2, _, status2 = prov._send_request(CANDLE_URL, {"symboltoken": "2885"})

    assert ok1 is False and status1 == "AUTH_ERROR_TOKEN_EXPIRED"
    assert ok2 is False and status2 == "AUTH_ERROR_AG8001"
    assert prov.stats["rate_limit_hits"] == 0


def test_09_identical_ohlcv_requests_use_cache_across_instances(monkeypatch):
    clock = {"now": 900.0}
    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(angel_provider_mod.time, "sleep", lambda s: None)

    post_calls = []

    def fake_post(url, json=None, headers=None, timeout=None, verify=True):
        post_calls.append(json)
        return _make_response(
            200,
            {"status": True, "data": [["2026-12-10T00:00:00+05:30", 1320.6, 1323.5, 1275.0, 1278.8, 20770090]]},
        )

    monkeypatch.setattr(angel_provider_mod.requests, "post", fake_post)

    prov_a = AngelOneProvider(auth_manager=_make_mock_auth())
    prov_b = AngelOneProvider(auth_manager=_make_mock_auth())
    _attach_instruments(prov_a)
    _attach_instruments(prov_b)
    fixed_from = datetime(2026, 12, 9, 17, 0)
    fixed_to = datetime(2026, 12, 10, 17, 0)
    prov_a._period_to_dates = lambda period: (fixed_from, fixed_to)
    prov_b._period_to_dates = lambda period: (fixed_from, fixed_to)

    c1 = prov_a.get_ohlcv("RELIANCE", interval="1d", period="1d")
    c2 = prov_b.get_ohlcv("RELIANCE", interval="1d", period="1d")

    assert len(c1) == 1 and len(c2) == 1
    assert len(post_calls) == 1
    assert prov_a.stats["cache_misses"] == 1
    assert prov_b.stats["cache_hits"] == 1


def test_10_different_symbols_do_not_share_cache(monkeypatch):
    clock = {"now": 1000.0}

    def fake_sleep(seconds):
        clock["now"] += seconds

    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(angel_provider_mod.time, "sleep", fake_sleep)

    post_calls = []

    def fake_post(url, json=None, headers=None, timeout=None, verify=True):
        post_calls.append(json["symboltoken"])
        return _make_response(
            200,
            {"status": True, "data": [["2026-12-10T00:00:00+05:30", 100.0, 105.0, 99.0, 102.0, 1000]]},
        )

    monkeypatch.setattr(angel_provider_mod.requests, "post", fake_post)

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    _attach_instruments(prov)
    prov._period_to_dates = lambda period: (datetime(2026, 12, 9, 17, 0), datetime(2026, 12, 10, 17, 0))

    prov.get_ohlcv("RELIANCE", interval="1d", period="1d")
    prov.get_ohlcv("ICICIBANK", interval="1d", period="1d")

    assert post_calls == ["2885", "4963"]
    assert prov.stats["cache_misses"] == 2


def test_11_different_intervals_do_not_share_cache(monkeypatch):
    clock = {"now": 1100.0}

    def fake_sleep(seconds):
        clock["now"] += seconds

    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(angel_provider_mod.time, "sleep", fake_sleep)

    post_calls = []

    def fake_post(url, json=None, headers=None, timeout=None, verify=True):
        post_calls.append(json["interval"])
        return _make_response(
            200,
            {"status": True, "data": [["2026-12-10T09:15:00+05:30", 100.0, 105.0, 99.0, 102.0, 1000]]},
        )

    monkeypatch.setattr(angel_provider_mod.requests, "post", fake_post)

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    _attach_instruments(prov)
    prov._period_to_dates = lambda period: (datetime(2026, 12, 9, 17, 0), datetime(2026, 12, 10, 17, 0))

    prov.get_ohlcv("RELIANCE", interval="1d", period="1d")
    prov.get_ohlcv("RELIANCE", interval="15m", period="1d")

    assert post_calls == ["ONE_DAY", "FIFTEEN_MINUTE"]
    assert prov.stats["cache_misses"] == 2


def test_12_expired_cache_entries_not_served_as_fresh(monkeypatch):
    clock = {"now": 1200.0}
    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(angel_provider_mod.time, "sleep", lambda s: None)

    post_calls = []

    def fake_post(url, json=None, headers=None, timeout=None, verify=True):
        post_calls.append(1)
        return _make_response(
            200,
            {"status": True, "data": [["2026-12-10T09:15:00+05:30", 100.0, 105.0, 99.0, 102.0, 1000]]},
        )

    monkeypatch.setattr(angel_provider_mod.requests, "post", fake_post)

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    _attach_instruments(prov)
    prov._period_to_dates = lambda period: (datetime(2026, 12, 9, 17, 0), datetime(2026, 12, 10, 17, 0))

    # Intraday (15m) uses 30s TTL
    prov.get_ohlcv("RELIANCE", interval="15m", period="1d")
    clock["now"] += HISTORICAL_OHLCV_CACHE_TTL_SECONDS + 0.1
    prov.get_ohlcv("RELIANCE", interval="15m", period="1d")

    assert len(post_calls) == 2
    assert prov.stats["cache_misses"] == 2
    assert prov.stats["cache_hits"] == 0


def test_13_returned_dataframe_and_item_mutation_does_not_corrupt_cache(monkeypatch):
    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: 1300.0)

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    df = pd.DataFrame({"close": [100.0, 101.0]})
    key = ("RELIANCE", "NSE", "2885", "1d", "1d", "2026-12-09 17:00", "2026-12-10 17:00")
    prov._store_cached_ohlcv(key, [df])

    out1 = prov._get_cached_ohlcv(key)
    out1[0].loc[0, "close"] = 9999.0
    out1.append("corrupted")

    out2 = prov._get_cached_ohlcv(key)
    assert len(out2) == 1
    assert out2[0].loc[0, "close"] == 100.0


def test_14_failed_and_rate_limited_requests_are_not_cached(monkeypatch):
    clock = {"now": 1400.0}

    def fake_sleep(seconds):
        clock["now"] += seconds

    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(angel_provider_mod.time, "sleep", fake_sleep)

    responses = iter([
        _make_response(403, text="Access denied because of exceeding access rate."),
        _make_response(200, {"status": True, "data": [["2026-12-10T00:00:00+05:30", 100.0, 105.0, 99.0, 102.0, 1000]]}),
    ])
    monkeypatch.setattr(angel_provider_mod.requests, "post", lambda *a, **kw: next(responses))

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    _attach_instruments(prov)
    prov._period_to_dates = lambda period: (datetime(2026, 12, 9, 17, 0), datetime(2026, 12, 10, 17, 0))

    c1 = prov.get_ohlcv("RELIANCE", interval="1d", period="1d")
    c2 = prov.get_ohlcv("RELIANCE", interval="1d", period="1d")

    assert c1 == []
    assert len(c2) == 1
    assert prov.stats["cache_hits"] == 0
    assert prov.stats["cache_misses"] == 2


def test_15_statistics_remain_thread_safe(monkeypatch):
    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: 1500.0)
    monkeypatch.setattr(angel_provider_mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        angel_provider_mod.requests,
        "post",
        lambda *a, **kw: _make_response(200, {"status": True, "data": {"fetched": []}}),
    )

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda i: prov._send_request(QUOTE_URL, {"i": i}), range(40)))

    assert all(ok for ok, _, _ in results)
    assert prov.stats["total_requests"] == 40
    assert prov.stats["success"] == 40
    assert prov.stats["failure"] == 0


def test_16_daily_and_weekly_ttl_300s_and_intraday_30s(monkeypatch):
    assert HISTORICAL_DAILY_WEEKLY_CACHE_TTL_SECONDS == 300.0
    assert HISTORICAL_OHLCV_CACHE_TTL_SECONDS == 30.0
    clock = {"now": 1600.0}

    def fake_sleep(seconds):
        clock["now"] += seconds

    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(angel_provider_mod.time, "sleep", fake_sleep)

    post_calls = []

    def fake_post(url, json=None, headers=None, timeout=None, verify=True):
        post_calls.append(json["interval"])
        return _make_response(
            200,
            {"status": True, "data": [["2026-12-10T00:00:00+05:30", 100.0, 105.0, 99.0, 102.0, 1000]]},
        )

    monkeypatch.setattr(angel_provider_mod.requests, "post", fake_post)

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    _attach_instruments(prov)
    prov._period_to_dates = lambda period: (datetime(2026, 12, 1, 17, 0), datetime(2026, 12, 10, 17, 0))

    # Daily (1d) & Weekly (1wk) stay cached at +200s, expire at +300.1s
    prov.get_ohlcv("RELIANCE", interval="1d", period="3mo")
    prov.get_ohlcv("RELIANCE", interval="1wk", period="1y")
    prov.get_ohlcv("RELIANCE", interval="1h", period="1mo")
    assert len(post_calls) == 3

    clock["now"] += 40.0  # 1h (30s TTL) expired; 1d & 1wk (300s TTL) still valid
    prov.get_ohlcv("RELIANCE", interval="1d", period="3mo")
    prov.get_ohlcv("RELIANCE", interval="1wk", period="1y")
    prov.get_ohlcv("RELIANCE", interval="1h", period="1mo")
    assert len(post_calls) == 4  # Only 1h re-fetched

    clock["now"] += 261.0  # > 300s since initial 1d/1wk store
    prov.get_ohlcv("RELIANCE", interval="1d", period="3mo")
    prov.get_ohlcv("RELIANCE", interval="1wk", period="1y")
    assert len(post_calls) == 6
    assert prov.stats["cache_hits"] == 2
    assert prov.stats["cache_misses"] == 6


def test_17_same_symbol_period_reused_across_minute_rollover(monkeypatch):
    clock = {"now": 1700.0}
    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(angel_provider_mod.time, "sleep", lambda s: clock.__setitem__("now", clock["now"] + s))

    post_calls = []

    def fake_post(url, json=None, headers=None, timeout=None, verify=True):
        post_calls.append(1)
        return _make_response(
            200,
            {"status": True, "data": [["2026-12-10T00:00:00+05:30", 100.0, 105.0, 99.0, 102.0, 1000]]},
        )

    monkeypatch.setattr(angel_provider_mod.requests, "post", fake_post)

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    _attach_instruments(prov)
    windows = iter([
        (datetime(2026, 9, 11, 19, 52), datetime(2026, 12, 10, 19, 52)),
        (datetime(2026, 9, 11, 19, 53), datetime(2026, 12, 10, 19, 53)),
        (datetime(2026, 9, 12, 10, 0), datetime(2026, 12, 11, 10, 0)),  # Next trading session date
    ])
    prov._period_to_dates = lambda period: next(windows)

    prov.get_ohlcv("RELIANCE", interval="1d", period="3mo")
    clock["now"] += 45.0  # > 30s, < 300s, different minute same day -> cache HIT
    prov.get_ohlcv("RELIANCE", interval="1d", period="3mo")
    assert len(post_calls) == 1
    assert prov.stats["cache_hits"] == 1

    # Different session date -> cache MISS
    prov.get_ohlcv("RELIANCE", interval="1d", period="3mo")
    assert len(post_calls) == 2
    assert prov.stats["cache_misses"] == 2


def test_18_different_periods_explicit_ranges_and_exchange_tokens_distinct(monkeypatch):
    clock = {"now": 1800.0}
    monkeypatch.setattr(angel_provider_mod.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(angel_provider_mod.time, "sleep", lambda s: clock.__setitem__("now", clock["now"] + s))

    post_calls = []

    def fake_post(url, json=None, headers=None, timeout=None, verify=True):
        post_calls.append((json["exchange"], json["symboltoken"], json["fromdate"], json["todate"]))
        return _make_response(
            200,
            {"status": True, "data": [["2026-12-10T00:00:00+05:30", 100.0, 105.0, 99.0, 102.0, 1000]]},
        )

    monkeypatch.setattr(angel_provider_mod.requests, "post", fake_post)

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    _attach_instruments(prov)
    prov._period_to_dates = lambda period: (datetime(2026, 12, 1, 17, 0), datetime(2026, 12, 10, 17, 0))

    # Different periods must not collide
    prov.get_ohlcv("RELIANCE", interval="1d", period="1mo")
    prov.get_ohlcv("RELIANCE", interval="1d", period="3mo")
    assert len(post_calls) == 2

    # Explicit date ranges on the same day must remain distinct
    prov._get_ohlcv_impl(
        "RELIANCE",
        interval="15m",
        from_date=datetime(2026, 12, 10, 9, 15),
        to_date=datetime(2026, 12, 10, 12, 0),
    )
    prov._get_ohlcv_impl(
        "RELIANCE",
        interval="15m",
        from_date=datetime(2026, 12, 10, 12, 0),
        to_date=datetime(2026, 12, 10, 15, 30),
    )
    assert len(post_calls) == 4

    # Different exchange/token for same symbol string must remain distinct
    prov.resolve_instrument = lambda sym: {"exch_seg": "BSE", "token": "500325", "symbol": "RELIANCE"}
    prov.get_ohlcv("RELIANCE", interval="1d", period="3mo")
    assert len(post_calls) == 5
    assert post_calls[-1][0] == "BSE" and post_calls[-1][1] == "500325"


def test_19_concurrent_thread_safe_cache_access(monkeypatch):
    clock = {"now": 1900.0}
    clock_lock = threading.Lock()

    def fake_monotonic():
        with clock_lock:
            return clock["now"]

    def fake_sleep(seconds):
        with clock_lock:
            clock["now"] += seconds

    monkeypatch.setattr(angel_provider_mod.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(angel_provider_mod.time, "sleep", fake_sleep)

    post_calls = []

    def fake_post(url, json=None, headers=None, timeout=None, verify=True):
        post_calls.append(1)
        return _make_response(
            200,
            {"status": True, "data": [["2026-12-10T00:00:00+05:30", 100.0, 105.0, 99.0, 102.0, 1000]]},
        )

    monkeypatch.setattr(angel_provider_mod.requests, "post", fake_post)

    prov = AngelOneProvider(auth_manager=_make_mock_auth())
    _attach_instruments(prov)
    prov._period_to_dates = lambda period: (datetime(2026, 9, 11, 17, 0), datetime(2026, 12, 10, 17, 0))

    # Warm cache once, then read concurrently from 8 threads
    first = prov.get_ohlcv("RELIANCE", interval="1d", period="3mo")
    assert len(first) == 1

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: prov.get_ohlcv("RELIANCE", interval="1d", period="3mo"), range(16)))

    assert all(len(r) == 1 for r in results)
    assert len(post_calls) == 1
    assert prov.stats["cache_misses"] == 1
    assert prov.stats["cache_hits"] == 16

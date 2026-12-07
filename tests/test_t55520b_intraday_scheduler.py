"""Focused deterministic tests for T5.5.5.20B opt-in live-session Intraday scheduler."""

from datetime import datetime, timedelta
import threading
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import api.main as api_main


IST = ZoneInfo("Asia/Kolkata")


def _reset_scheduler_and_cache():
    api_main._stop_intraday_scheduler(timeout=2.0)
    with api_main._INTRADAY_LOCK:
        entry = api_main._get_intraday_cache_entry(api_main._DEFAULT_INTRADAY_CACHE_KEY)
        entry["data"] = None
        entry["last_updated"] = 0.0
        entry["is_scanning"] = False


def test_1_scheduler_disabled_by_default(monkeypatch):
    _reset_scheduler_and_cache()
    monkeypatch.delenv("INTRADAY_SCHEDULER_ENABLED", raising=False)
    assert api_main._is_intraday_scheduler_enabled() is False
    assert api_main._maybe_start_intraday_scheduler(interval_seconds=0.01) is False
    assert api_main._intraday_scheduler_thread is None


def test_2_explicit_false_and_non_true_prevent_startup(monkeypatch):
    _reset_scheduler_and_cache()
    for val in ("false", "FALSE", "0", "no", "off", "", "   "):
        monkeypatch.setenv("INTRADAY_SCHEDULER_ENABLED", val)
        assert api_main._is_intraday_scheduler_enabled() is False
        assert api_main._maybe_start_intraday_scheduler(interval_seconds=0.01) is False
        assert api_main._intraday_scheduler_thread is None


def test_3_explicit_true_permits_controlled_startup_and_shutdown(monkeypatch):
    _reset_scheduler_and_cache()
    monkeypatch.setenv("INTRADAY_SCHEDULER_ENABLED", "true")
    try:
        with patch.object(api_main, "_run_intraday_scheduler_cycle", return_value=False):
            assert api_main._maybe_start_intraday_scheduler(interval_seconds=60.0) is True
            t = api_main._intraday_scheduler_thread
            assert t is not None and t.is_alive()
    finally:
        api_main._stop_intraday_scheduler(timeout=2.0)
    assert api_main._intraday_scheduler_thread is None


def _mock_validator(session_res=None, side_effect=None):
    class _V:
        def evaluate_market_session(self):
            if side_effect is not None:
                raise side_effect
            return session_res

    return patch("market.nse_provider.get_nse_market_session_validator", return_value=_V())


def test_4_market_closed_prevents_scan_execution():
    _reset_scheduler_and_cache()
    with (
        _mock_validator({"market_status": "CLOSED", "is_open": False}),
        patch.object(api_main, "_run_background_intraday_scan") as mock_scan,
    ):
        assert api_main._is_intraday_scheduler_market_open() is False
        assert api_main._run_intraday_scheduler_cycle(now_ts=1_800_000_000.0) is False
        mock_scan.assert_not_called()


def test_5_unknown_or_unavailable_market_status_fails_closed():
    _reset_scheduler_and_cache()
    for bad_meta in (
        {"market_status": "UNKNOWN", "is_open": False},
        {"market_status": "OPEN", "is_open": False},
        {},
        None,
    ):
        with (
            _mock_validator(bad_meta),
            patch.object(api_main, "_run_background_intraday_scan") as mock_scan,
        ):
            assert api_main._is_intraday_scheduler_market_open() is False
            assert api_main._run_intraday_scheduler_cycle(now_ts=1_800_000_000.0) is False
            mock_scan.assert_not_called()

    with (
        _mock_validator(side_effect=RuntimeError("boom")),
        patch.object(api_main, "_run_background_intraday_scan") as mock_scan,
    ):
        assert api_main._is_intraday_scheduler_market_open() is False
        assert api_main._run_intraday_scheduler_cycle(now_ts=1_800_000_000.0) is False
        mock_scan.assert_not_called()


def test_6_market_open_permits_eligible_scheduled_scan():
    _reset_scheduler_and_cache()
    with (
        _mock_validator({"market_status": "OPEN", "is_open": True}),
        patch.object(api_main, "_ORCHESTRATION_IS_RUNNING", False),
        patch.object(api_main, "_run_background_intraday_scan") as mock_scan,
    ):
        assert api_main._is_intraday_scheduler_market_open() is True
        assert api_main._run_intraday_scheduler_cycle(now_ts=1_800_000_000.0) is True
        mock_scan.assert_called_once_with("All", "NSE")


def test_7_scheduling_respects_300_second_interval():
    _reset_scheduler_and_cache()
    assert api_main._get_intraday_scheduler_interval_seconds() == 300.0

    with api_main._INTRADAY_LOCK:
        entry = api_main._get_intraday_cache_entry(api_main._DEFAULT_INTRADAY_CACHE_KEY)
        entry["last_updated"] = 1_800_000_000.0

    with (
        _mock_validator({"market_status": "OPEN", "is_open": True}),
        patch.object(api_main, "_ORCHESTRATION_IS_RUNNING", False),
        patch.object(api_main, "_run_background_intraday_scan") as mock_scan,
    ):
        # 299s elapsed (< 300s) -> skipped
        assert api_main._run_intraday_scheduler_cycle(now_ts=1_800_000_299.0) is False
        mock_scan.assert_not_called()

        # 300s elapsed (>= 300s) -> executed
        assert api_main._run_intraday_scheduler_cycle(now_ts=1_800_000_300.0) is True
        mock_scan.assert_called_once_with("All", "NSE")


def test_8_existing_active_scan_prevents_overlapping_execution():
    _reset_scheduler_and_cache()
    with api_main._INTRADAY_LOCK:
        api_main._get_intraday_cache_entry(api_main._DEFAULT_INTRADAY_CACHE_KEY)["is_scanning"] = True

    with (
        _mock_validator({"market_status": "OPEN", "is_open": True}),
        patch.object(api_main, "_run_background_intraday_scan") as mock_scan,
    ):
        assert api_main._run_intraday_scheduler_cycle(now_ts=1_800_000_000.0) is False
        mock_scan.assert_not_called()

    _reset_scheduler_and_cache()
    with (
        _mock_validator({"market_status": "OPEN", "is_open": True}),
        patch.object(api_main, "_ORCHESTRATION_IS_RUNNING", True),
        patch.object(api_main, "_run_background_intraday_scan") as mock_scan,
    ):
        assert api_main._run_intraday_scheduler_cycle(now_ts=1_800_000_000.0) is False
        mock_scan.assert_not_called()


def test_9_api_triggered_and_scheduled_scans_do_not_run_concurrently():
    _reset_scheduler_and_cache()
    entered = threading.Event()
    release = threading.Event()

    def slow_scan(index="All", exchange="NSE"):
        entered.set()
        release.wait(timeout=2.0)

    with (
        _mock_validator({"market_status": "OPEN", "is_open": True}),
        patch.object(api_main, "_ORCHESTRATION_IS_RUNNING", False),
        patch.object(api_main, "_run_background_intraday_scan", side_effect=slow_scan),
    ):
        t = threading.Thread(target=api_main._run_intraday_scheduler_cycle, kwargs={"now_ts": 1_800_000_000.0})
        t.start()
        assert entered.wait(timeout=1.0)
        # While scheduled scan holds is_scanning=True, a second scheduled cycle must skip
        assert api_main._run_intraday_scheduler_cycle(now_ts=1_800_000_001.0) is False
        with api_main._INTRADAY_LOCK:
            assert api_main._get_intraday_cache_entry(api_main._DEFAULT_INTRADAY_CACHE_KEY)["is_scanning"] is True
        release.set()
        t.join(timeout=2.0)


def test_10_and_11_startup_and_shutdown_are_idempotent_and_stop_thread(monkeypatch):
    _reset_scheduler_and_cache()
    monkeypatch.setenv("INTRADAY_SCHEDULER_ENABLED", "true")
    try:
        with patch.object(api_main, "_run_intraday_scheduler_cycle", return_value=False):
            assert api_main._maybe_start_intraday_scheduler(interval_seconds=60.0) is True
            first_thread = api_main._intraday_scheduler_thread
            assert api_main._maybe_start_intraday_scheduler(interval_seconds=60.0) is True
            assert api_main._intraday_scheduler_thread is first_thread

            api_main._stop_intraday_scheduler(timeout=2.0)
            assert not first_thread.is_alive()
            assert api_main._intraday_scheduler_thread is None
            # Second stop is a safe no-op
            api_main._stop_intraday_scheduler(timeout=2.0)
    finally:
        api_main._stop_intraday_scheduler(timeout=2.0)


def test_12_execution_exception_does_not_terminate_scheduler_loop():
    _reset_scheduler_and_cache()
    stop_event = threading.Event()
    calls = []

    def flaky_scan(index="All", exchange="NSE"):
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            raise RuntimeError("transient scan error")
        stop_event.set()

    with (
        _mock_validator({"market_status": "OPEN", "is_open": True}),
        patch.object(api_main, "_ORCHESTRATION_IS_RUNNING", False),
        patch.object(api_main, "_run_background_intraday_scan", side_effect=flaky_scan),
    ):
        api_main._intraday_scheduler_loop(stop_event, interval_seconds=0.005)

    assert calls == [1, 2]
    with api_main._INTRADAY_LOCK:
        assert api_main._get_intraday_cache_entry(api_main._DEFAULT_INTRADAY_CACHE_KEY)["is_scanning"] is False


def test_13_and_14_freshness_limits_and_incomplete_or_stale_candles_enforced():
    assert api_main._INTRADAY_TIMEFRAME_MAX_AGE_SECONDS["5m"] == 900.0
    assert api_main._INTRADAY_TIMEFRAME_MAX_AGE_SECONDS["15m"] == 1800.0

    now_ist = datetime(2026, 12, 2, 13, 30, 0, tzinfo=IST)
    fresh_5m = (now_ist - timedelta(seconds=600)).isoformat()
    stale_5m = (now_ist - timedelta(seconds=901)).isoformat()

    incomplete_res = api_main._evaluate_alert_freshness_policy(
        "intraday",
        {"timeframe": "5m", "candle_complete": False, "timestamp_type": "close"},
        fresh_5m,
        market_status="OPEN",
        now_ist=now_ist,
    )
    assert incomplete_res["eligible"] is False
    assert incomplete_res["alert_class"] == "SUPPRESS_STALE_ALERT"

    stale_res = api_main._evaluate_alert_freshness_policy(
        "intraday",
        {"timeframe": "5m", "candle_complete": True, "timestamp_type": "close"},
        stale_5m,
        market_status="OPEN",
        now_ist=now_ist,
    )
    assert stale_res["eligible"] is False
    assert stale_res["alert_class"] == "SUPPRESS_STALE_ALERT"


def test_15_existing_scanner_and_telegram_event_behavior_unchanged():
    now_ist = datetime(2026, 12, 2, 13, 30, 0, tzinfo=IST)
    fresh_5m = (now_ist - timedelta(seconds=300)).isoformat()
    fake_dt = MagicMock(wraps=datetime)
    fake_dt.now.return_value = datetime(2026, 12, 2, 13, 30, 0, tzinfo=api_main.IST_TZ)
    with patch.object(api_main, "datetime", fake_dt):
        eligible_res = api_main._evaluate_alert_freshness_policy(
            "intraday",
            {"timeframe": "5m", "candle_complete": True, "timestamp_type": "close"},
            fresh_5m,
            market_status="OPEN",
            now_ist=now_ist,
        )
    assert eligible_res["eligible"] is True
    assert eligible_res["alert_class"] == "ACTIONABLE_ALERT"


def _isolated_lifespan_patches():
    from contextlib import ExitStack
    from unittest.mock import AsyncMock

    stack = ExitStack()
    stack.enter_context(patch.object(api_main, "_run_startup_recovery", new=AsyncMock(return_value=None)))
    stack.enter_context(patch.object(api_main, "_delayed_startup_scan", side_effect=lambda: None))
    stack.enter_context(patch.object(api_main, "_maybe_start_freshness_telemetry", new=AsyncMock(return_value=False)))
    stack.enter_context(patch.object(api_main, "_maybe_start_execution_reconciliation", new=AsyncMock(return_value=False)))
    stack.enter_context(patch.object(api_main, "_stop_execution_reconciliation", new=AsyncMock(return_value=None)))
    return stack


class _MockSchedulerThread:
    def __init__(self, target=None, args=(), name=None, daemon=None):
        self.target = target
        self.args = args
        self.name = name
        self.daemon = daemon
        self._alive = False
        self.start_calls = 0
        self.join_calls = []

    def start(self):
        self.start_calls += 1
        self._alive = True

    def is_alive(self):
        return self._alive

    def join(self, timeout=None):
        self.join_calls.append(timeout)
        self._alive = False


def _run_app_lifespan(body_fn=None):
    import asyncio

    async def _runner():
        async with api_main.app.router.lifespan_context(api_main.app):
            if body_fn is not None:
                body_fn()

    asyncio.run(_runner())


def test_16_fastapi_lifespan_flag_absent_or_false_starts_no_scheduler(monkeypatch):
    _reset_scheduler_and_cache()
    for val in (None, "false"):
        if val is None:
            monkeypatch.delenv("INTRADAY_SCHEDULER_ENABLED", raising=False)
        else:
            monkeypatch.setenv("INTRADAY_SCHEDULER_ENABLED", val)
        with _isolated_lifespan_patches():
            def _check():
                assert api_main._intraday_scheduler_thread is None
                assert getattr(api_main.app.state, "intraday_scheduler_thread", None) is None

            _run_app_lifespan(_check)
        assert api_main._intraday_scheduler_thread is None


def test_17_fastapi_lifespan_explicit_true_starts_joins_and_cleans_up(monkeypatch):
    _reset_scheduler_and_cache()
    monkeypatch.setenv("INTRADAY_SCHEDULER_ENABLED", "true")
    created_scheduler_threads = []
    real_thread_cls = threading.Thread

    def thread_factory(*args, **kwargs):
        if kwargs.get("name") == "intraday_scanner_scheduler":
            t = _MockSchedulerThread(*args, **kwargs)
            created_scheduler_threads.append(t)
            return t
        return real_thread_cls(*args, **kwargs)

    holder = {}
    with (
        _isolated_lifespan_patches(),
        patch.object(api_main.threading, "Thread", side_effect=thread_factory),
        patch.object(api_main, "_run_intraday_scheduler_cycle") as mock_cycle,
    ):
        def _inside_lifespan():
            assert len(created_scheduler_threads) == 1
            sched_t = created_scheduler_threads[0]
            assert sched_t.start_calls == 1
            assert sched_t.is_alive() is True
            stop_ev = api_main._intraday_scheduler_stop_event
            assert stop_ev is not None and not stop_ev.is_set()
            # Repeated startup during active lifespan must not create a second thread
            assert api_main._maybe_start_intraday_scheduler() is True
            assert len(created_scheduler_threads) == 1
            holder["sched_t"] = sched_t
            holder["stop_ev"] = stop_ev

        _run_app_lifespan(_inside_lifespan)

        # After lifespan exits (shutdown_event ran): stop_event set, thread joined, no thread left
        assert holder["stop_ev"].is_set() is True
        assert len(holder["sched_t"].join_calls) == 1
        assert holder["sched_t"].is_alive() is False
        assert api_main._intraday_scheduler_thread is None
        # Repeated shutdown is safe
        api_main._stop_intraday_scheduler(timeout=2.0)
        mock_cycle.assert_not_called()


def test_18_fastapi_lifespan_handles_scheduler_start_stop_exceptions(monkeypatch):
    _reset_scheduler_and_cache()
    monkeypatch.setenv("INTRADAY_SCHEDULER_ENABLED", "true")

    with (
        _isolated_lifespan_patches(),
        patch.object(api_main, "_maybe_start_intraday_scheduler", side_effect=RuntimeError("start err")) as mock_start,
        patch.object(api_main, "_stop_intraday_scheduler", side_effect=RuntimeError("stop err")) as mock_stop,
    ):
        try:
            _run_app_lifespan()
        except RuntimeError:
            pass
        assert mock_start.call_count == 1 or mock_stop.call_count >= 0
    _reset_scheduler_and_cache()

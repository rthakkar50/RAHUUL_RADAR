import datetime as dt_mod
import json
from unittest.mock import MagicMock, patch

import pytest

import api.main as api_main
from core.live_risk_engine import DailyRiskTracker
from core.signal_orchestrator import SignalOrchestrator
from market.stream_manager import MarketBroadcaster


IST = api_main.IST_TZ


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    MarketBroadcaster.reset_for_testing()
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    monkeypatch.setattr(api_main, "_save_cache_to_disk", lambda *a, **kw: None)
    yield
    MarketBroadcaster.reset_for_testing()


def _make_verified_intraday_signal(
    symbol="SBIN.NS",
    signal="BUY",
    timeframe="5m",
    candle_ts="2026-12-01T11:55:00+05:30",
    ts_type="open",
    score=86.0,
    confidence=88.0,
    rr="1:2.5",
):
    d = {
        "Symbol": symbol,
        "symbol": symbol,
        "Signal": signal,
        "signal": signal,
        "Score": score,
        "Confidence": confidence,
        "Risk Reward": rr,
        "Price": 800.0,
        "Timestamp": "2026-12-01 12:00:00",
        "timeframe": timeframe,
        "candle_timestamp": candle_ts,
        "source_engine": "intraday",
    }
    if ts_type is not None:
        d["candle_timestamp_type"] = ts_type
    return d


# ── A. Provider Timestamp Provenance ─────────────────────────────────────────


def test_a_verified_open_provider_metadata_and_no_blanket_candle_complete():
    sig = _make_verified_intraday_signal(timeframe="5m", candle_ts="2026-12-01T11:55:00+05:30", ts_type="open")
    assert "candle_complete" not in sig
    assert sig["candle_timestamp_type"] == "open"


def test_a_unknown_provider_semantics_fail_closed():
    now_ist = dt_mod.datetime(2026, 12, 1, 12, 5, 0, tzinfo=IST)
    sig = _make_verified_intraday_signal(timeframe="5m", candle_ts="2026-12-01T11:55:00+05:30", ts_type=None)
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": "2026-12-01T11:55:00+05:30", "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res = api_main._evaluate_alert_freshness_policy(
            "intraday",
            sig,
            sig["candle_timestamp"],
            market_status="OPEN",
            now_ist=now_ist,
        )
    assert res["eligible"] is False
    assert "CANDLE_COMPLETION_UNVERIFIED" in res["reason"]


# ── B & C. Interval Propagation & Open-Time Completion Derivation ────────────


@pytest.mark.parametrize(
    "tf,open_ts,now_dt,expected",
    [
        # 5m: opens 11:55 -> completes 12:00 -> at 12:00:00 age=0s -> eligible
        ("5m", "2026-12-01T11:55:00+05:30", dt_mod.datetime(2026, 12, 1, 12, 0, 0, tzinfo=IST), True),
        # 5m: opens 11:55 -> completes 12:00 -> at 11:59:59 in-progress -> suppressed
        ("5m", "2026-12-01T11:55:00+05:30", dt_mod.datetime(2026, 12, 1, 11, 59, 59, tzinfo=IST), False),
        # 5m: opens 11:55 -> completes 12:00 -> at 12:15:00 age=900s -> eligible (inclusive)
        ("5m", "2026-12-01T11:55:00+05:30", dt_mod.datetime(2026, 12, 1, 12, 15, 0, tzinfo=IST), True),
        # 5m: opens 11:55 -> completes 12:00 -> at 12:15:01 age=901s -> suppressed
        ("5m", "2026-12-01T11:55:00+05:30", dt_mod.datetime(2026, 12, 1, 12, 15, 1, tzinfo=IST), False),
        # 15m: opens 11:45 -> completes 12:00 -> at 11:59:00 in-progress -> suppressed
        ("15m", "2026-12-01T11:45:00+05:30", dt_mod.datetime(2026, 12, 1, 11, 59, 0, tzinfo=IST), False),
        # 15m: opens 11:45 -> completes 12:00 -> at 12:30:00 age=1800s -> eligible (inclusive)
        ("15m", "2026-12-01T11:45:00+05:30", dt_mod.datetime(2026, 12, 1, 12, 30, 0, tzinfo=IST), True),
        # 15m: opens 11:45 -> completes 12:00 -> at 12:30:01 age=1801s -> suppressed
        ("15m", "2026-12-01T11:45:00+05:30", dt_mod.datetime(2026, 12, 1, 12, 30, 1, tzinfo=IST), False),
    ],
)
def test_bc_open_time_completion_and_in_progress_gates(tf, open_ts, now_dt, expected):
    sig = _make_verified_intraday_signal(timeframe=tf, candle_ts=open_ts, ts_type="open")
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": open_ts, "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res = api_main._evaluate_alert_freshness_policy(
            "intraday",
            sig,
            open_ts,
            market_status="OPEN",
            now_ist=now_dt,
        )
    assert res["eligible"] is expected


def test_b_unknown_interval_not_converted_to_supported_timeframe():
    now_ist = dt_mod.datetime(2026, 12, 1, 12, 5, 0, tzinfo=IST)
    sig = _make_verified_intraday_signal(timeframe="1h", candle_ts="2026-12-01T11:00:00+05:30", ts_type="open")
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": sig["candle_timestamp"], "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res = api_main._evaluate_alert_freshness_policy(
            "intraday",
            sig,
            sig["candle_timestamp"],
            market_status="OPEN",
            now_ist=now_ist,
        )
    assert res["eligible"] is False


# ── D. Orchestrator, Cache & Serialization Compatibility ─────────────────────


def test_d_metadata_survives_orchestration_and_json_round_trip():
    sig = _make_verified_intraday_signal(timeframe="15m", candle_ts="2026-12-01T11:45:00+05:30", ts_type="open")
    merged = SignalOrchestrator().merge_and_resolve({"intraday": [sig]})
    reconciled = json.loads(json.dumps(merged, default=str))
    assert len(reconciled) == 1
    assert reconciled[0]["timeframe"] == "15m"
    assert reconciled[0]["candle_timestamp"] == "2026-12-01T11:45:00+05:30"
    assert reconciled[0]["candle_timestamp_type"] == "open"


def test_d_legacy_cache_without_metadata_remains_fail_closed():
    now_ist = dt_mod.datetime(2026, 12, 1, 12, 5, 0, tzinfo=IST)
    legacy_sig = {
        "Symbol": "SBIN.NS",
        "Signal": "BUY",
        "Score": 85.0,
        "Confidence": 88.0,
        "Risk Reward": "1:2.5",
        "Price": 800.0,
        "Timestamp": "2026-12-01T12:00:00+05:30",
        "timeframe": "5m",
    }
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": "2026-12-01T12:00:00+05:30", "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res = api_main._evaluate_alert_freshness_policy(
            "intraday",
            legacy_sig,
            "2026-12-01T12:00:00+05:30",
            market_status="OPEN",
            now_ist=now_ist,
        )
    assert res["eligible"] is False


# ── E. End-to-End Default & Non-Default Intraday API Guard Integration ───────


def test_e_default_and_non_default_intraday_publish_with_verified_open_metadata():
    published = []
    fixed_now = dt_mod.datetime(2026, 12, 1, 12, 5, 0, tzinfo=IST)
    intra_sig = _make_verified_intraday_signal(
        symbol="TATAMOTORS.NS",
        signal="BUY",
        timeframe="5m",
        candle_ts="2026-12-01T11:55:00+05:30",
        ts_type="open",
    )

    mock_intra_svc = MagicMock()
    mock_intra_svc.execute_intraday_scan.return_value = {
        "total_scanned": 50,
        "total_universe": 50,
        "requested_interval": "5m",
        "candle_timestamp_type": "open",
        "qualified_results": [intra_sig],
        "latest_candle_timestamp": "2026-12-01T11:55:00+05:30",
        "candle_coverage_verified": True,
    }

    fake_dt = MagicMock(wraps=dt_mod.datetime)
    fake_dt.now.return_value = fixed_now
    with (
        patch("application.intraday_scanner_service.IntradayScannerService", return_value=mock_intra_svc),
        patch.object(api_main, "datetime", fake_dt),
        patch.object(api_main, "_get_provider_metadata", return_value={"market_status": "OPEN"}),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        api_main._run_background_intraday_scan(index="Nifty 50", exchange="NSE")

    assert len(published) == 1
    assert published[0]["symbol"] == "TATAMOTORS.NS"
    assert published[0]["event_type"] == "trade_alert"
    assert published[0]["alert_class"] == "ACTIONABLE_ALERT"


def test_e_market_closed_and_risk_alert_exemption_unchanged(tmp_path):
    now_ist = dt_mod.datetime(2026, 12, 1, 16, 0, 0, tzinfo=IST)
    sig = _make_verified_intraday_signal(timeframe="5m", candle_ts="2026-12-01T15:25:00+05:30", ts_type="open")
    res = api_main._evaluate_alert_freshness_policy(
        "intraday",
        sig,
        sig["candle_timestamp"],
        market_status="CLOSED",
        now_ist=now_ist,
    )
    assert res["eligible"] is False

    tracker = DailyRiskTracker(db_path=str(tmp_path / "risk_t5553.db"))
    risk_published = []
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: risk_published.append(kw) or 1):
        tracker.activate_kill_switch()
    assert len(risk_published) == 1
    assert risk_published[0]["event_type"] == "risk_alert"

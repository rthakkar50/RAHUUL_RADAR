from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

import api.main as api_main
from core.live_risk_engine import DailyRiskTracker
from core.telegram_service import TelegramService
from market.stream_manager import MarketBroadcaster


IST = api_main.IST_TZ


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    MarketBroadcaster.reset_for_testing()
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    monkeypatch.setattr(api_main, "_save_cache_to_disk", lambda *a, **kw: None)
    yield
    MarketBroadcaster.reset_for_testing()


def _sig(
    symbol="RELIANCE.NS",
    signal="STRONG_BUY",
    score=88.0,
    confidence=90.0,
    rr="1:2.5",
    price=2850.0,
    timestamp="2026-12-01T15:15:00+05:30",
    **extra,
):
    d = {
        "Symbol": symbol,
        "symbol": symbol,
        "Signal": signal,
        "signal": signal,
        "Score": score,
        "Confidence": confidence,
        "Risk Reward": rr,
        "Price": price,
        "Timestamp": timestamp,
    }
    d.update(extra)
    return d


# ── Swing Tests ──────────────────────────────────────────────────────────────


def test_swing_open_eligible_completed_candle_publishes_actionable():
    now_ist = datetime(2026, 12, 1, 14, 30, 0, tzinfo=IST)
    candle_ts = "2026-12-01T14:15:00+05:30"
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": candle_ts, "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res = api_main._evaluate_alert_freshness_policy(
            "swing",
            _sig(timestamp=candle_ts, candle_complete=True),
            candle_ts,
            market_status="OPEN",
            total_scanned=200,
            total_universe=200,
            candle_coverage_verified=True,
            now_ist=now_ist,
        )
    assert res["eligible"] is True
    assert res["alert_class"] == "ACTIONABLE_ALERT"
    assert res["notification_label"] is None


def test_swing_open_incomplete_daily_candle_suppressed():
    now_ist = datetime(2026, 12, 1, 14, 30, 0, tzinfo=IST)
    candle_ts = "2026-12-01"
    res = api_main._evaluate_alert_freshness_policy(
        "swing",
        _sig(timestamp=candle_ts),
        candle_ts,
        market_status="OPEN",
        now_ist=now_ist,
    )
    assert res["eligible"] is False
    assert res["alert_class"] == "SUPPRESS_STALE_ALERT"


def test_swing_closed_today_completed_candle_is_informational_with_label():
    published = []
    now_ist = datetime(2026, 12, 1, 16, 20, 0, tzinfo=IST)
    candle_ts = "2026-12-01T15:15:00+05:30"
    mock_eval = {
        "freshness": "PARTIAL",
        "market_data_timestamp": candle_ts,
        "detail": "Market is CLOSED. Matches latest completed session.",
    }
    with (
        patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        count = api_main._publish_orchestrated_scanner_alerts(
            "swing",
            [_sig(symbol="IDFCFIRSTB.NS", signal="INSTITUTIONAL_BUY", timestamp=candle_ts)],
            latest_candle_timestamp=candle_ts,
            market_status="CLOSED",
            now_ist=now_ist,
        )

    assert count == 1
    assert published[0]["alert_class"] == "INFORMATIONAL_ALERT"
    assert published[0]["freshness"] == "POST_MARKET_INFO"
    assert published[0]["notification_label"] == "POST-MARKET — FOR NEXT SESSION"
    assert published[0]["event_id"] == f"swing:IDFCFIRSTB.NS:INSTITUTIONAL_BUY:{candle_ts}"

    # Verify TelegramService.format_ws_alert renders freshness=POST_MARKET_INFO
    # (note: notification_label is preserved in payload; format_ws_alert does not render notification_label directly)
    formatted = TelegramService().format_ws_alert(published[0])
    assert formatted is not None
    assert "POST\\_MARKET\\_INFO" in formatted or "POST_MARKET_INFO" in formatted


def test_swing_closed_older_trading_day_candle_suppressed():
    mock_eval = {
        "freshness": "STALE",
        "market_data_timestamp": "2026-11-28T15:15:00+05:30",
        "detail": "Older trading day.",
    }
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res = api_main._evaluate_alert_freshness_policy(
            "swing",
            _sig(),
            "2026-11-28T15:15:00+05:30",
            market_status="CLOSED",
        )
    assert res["eligible"] is False
    assert res["alert_class"] == "SUPPRESS_STALE_ALERT"


@pytest.mark.parametrize("bad_ts", ["", "not-a-date", "2099-12-31T15:15:00+05:30"])
def test_swing_invalid_missing_future_timestamps_suppressed(bad_ts):
    res = api_main._evaluate_alert_freshness_policy(
        "swing",
        _sig(),
        bad_ts,
        market_status="CLOSED",
    )
    assert res["eligible"] is False


def test_swing_weekly_bar_unverified_completion_suppressed():
    now_ist = datetime(2026, 12, 2, 16, 0, 0, tzinfo=IST)  # Wednesday same week
    candle_ts = "2026-12-01T15:15:00+05:30"
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": candle_ts, "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res = api_main._evaluate_alert_freshness_policy(
            "swing",
            _sig(timeframe="1wk"),
            candle_ts,
            market_status="CLOSED",
            now_ist=now_ist,
        )
    assert res["eligible"] is False


# ── Intraday 5m & 15m Tests ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "tf,age_sec,expected",
    [
        ("5m", 899, True),
        ("5m", 900, True),
        ("5m", 901, False),
        ("15m", 1799, True),
        ("15m", 1800, True),
        ("15m", 1801, False),
    ],
)
def test_intraday_5m_and_15m_exact_boundaries(tf, age_sec, expected):
    now_ist = datetime(2026, 12, 1, 12, 0, 0, tzinfo=IST)
    candle_dt = now_ist - timedelta(seconds=age_sec)
    candle_ts = candle_dt.isoformat()
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": candle_ts, "detail": "ok"}

    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res = api_main._evaluate_alert_freshness_policy(
            "intraday",
            _sig(timeframe=tf, candle_complete=True),
            candle_ts,
            market_status="OPEN",
            now_ist=now_ist,
        )
    assert res["eligible"] is expected


@pytest.mark.parametrize("tf", ["5m", "15m"])
def test_intraday_closed_suppresses_fresh_cached_candles(tf):
    now_ist = datetime(2026, 12, 1, 16, 20, 0, tzinfo=IST)
    candle_ts = "2026-12-01T15:15:00+05:30"
    res = api_main._evaluate_alert_freshness_policy(
        "intraday",
        _sig(timeframe=tf),
        candle_ts,
        market_status="CLOSED",
        now_ist=now_ist,
    )
    assert res["eligible"] is False
    assert res["alert_class"] == "SUPPRESS_STALE_ALERT"


def test_intraday_incomplete_and_unknown_timeframe_suppressed():
    now_ist = datetime(2026, 12, 1, 12, 0, 0, tzinfo=IST)
    candle_ts = "2026-12-01T11:55:00+05:30"
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": candle_ts, "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res_inc = api_main._evaluate_alert_freshness_policy(
            "intraday",
            _sig(timeframe="5m", candle_complete=False),
            candle_ts,
            market_status="OPEN",
            now_ist=now_ist,
        )
        res_unk = api_main._evaluate_alert_freshness_policy(
            "intraday",
            _sig(),  # no timeframe
            candle_ts,
            market_status="OPEN",
            requested_interval=None,
            now_ist=now_ist,
        )
    assert res_inc["eligible"] is False
    assert res_unk["eligible"] is False


# ── Startup, Cache & Path Parity Tests ───────────────────────────────────────


def test_post_market_startup_scan_suppresses_intraday_and_marks_swing_informational():
    published = []
    swing_raw = [_sig(symbol="HDFCBANK.NS", signal="BUY", score=86.0, confidence=88.0, rr="1:2.5")]
    intra_raw = [_sig(symbol="SBIN.NS", signal="BUY", score=70.0, confidence=75.0, rr="1:2.0", timeframe="5m")]

    mock_swing_svc = MagicMock()
    mock_swing_svc.execute_swing_scan.return_value = {
        "total_scanned": 200,
        "total_universe": 200,
        "qualified_results": swing_raw,
        "scanner_health": {"latest_candle_timestamp": "2026-12-01T15:15:00+05:30"},
    }
    mock_intra_svc = MagicMock()
    mock_intra_svc.execute_intraday_scan.return_value = {
        "total_scanned": 200,
        "total_universe": 200,
        "requested_interval": "5m",
        "qualified_results": intra_raw,
        "latest_candle_timestamp": "2026-12-01T15:15:00+05:30",
    }

    with (
        patch("application.swing_scanner_service.SwingScannerService", return_value=mock_swing_svc),
        patch("application.intraday_scanner_service.IntradayScannerService", return_value=mock_intra_svc),
        patch.object(api_main, "_get_provider_metadata", return_value={"market_status": "CLOSED"}),
        patch.object(
            api_main,
            "_evaluate_market_data_freshness",
            return_value={"freshness": "PARTIAL", "market_data_timestamp": "2026-12-01T15:15:00+05:30", "detail": "ok"},
        ),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        api_main._run_enterprise_orchestration()

    assert len(published) == 1
    assert published[0]["engine"] == "swing"
    assert published[0]["alert_class"] == "INFORMATIONAL_ALERT"
    assert published[0]["notification_label"] == "POST-MARKET — FOR NEXT SESSION"


# ── Risk Alert Isolation Tests ───────────────────────────────────────────────


def test_risk_alerts_exempt_from_market_closed_suppression(tmp_path):
    tracker = DailyRiskTracker(db_path=str(tmp_path / "risk_closed.db"))
    published = []
    with (
        patch.object(api_main, "_get_provider_metadata", return_value={"market_status": "CLOSED"}),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        tracker.activate_kill_switch()

    assert len(published) == 1
    assert published[0]["event_type"] == "risk_alert"
    assert published[0]["signal"] == "KILL_SWITCH_ACTIVE"

    risk_policy = api_main._evaluate_alert_freshness_policy(
        "risk",
        {"symbol": "PORTFOLIO", "signal": "DAILY_LOSS_LIMIT"},
        "2026-12-01T16:30:00+05:30",
        market_status="CLOSED",
    )
    assert risk_policy["eligible"] is True
    assert risk_policy["alert_class"] == "PRESERVE_RISK_ALERT"


def test_evaluator_exception_never_marks_unknown_data_fresh():
    published = []
    with (
        patch.object(api_main, "_evaluate_alert_freshness_policy", side_effect=RuntimeError("eval boom")),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        count = api_main._publish_orchestrated_scanner_alerts(
            "swing",
            [_sig()],
            latest_candle_timestamp="2026-12-01T15:15:00+05:30",
            market_status="OPEN",
        )
    assert count == 0
    assert published == []


# ── Intraday Completion Verification Matrix (STEP T5.5.5.1) ──────────────────


def test_intraday_completion_explicit_true_accepted():
    now_ist = datetime(2026, 12, 1, 12, 0, 0, tzinfo=IST)
    candle_ts = "2026-12-01T11:55:00+05:30"
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": candle_ts, "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res = api_main._evaluate_alert_freshness_policy(
            "intraday",
            _sig(timeframe="5m", candle_complete=True),
            candle_ts,
            market_status="OPEN",
            now_ist=now_ist,
        )
    assert res["eligible"] is True


def test_intraday_completion_none_or_missing_without_timestamp_type_suppressed():
    now_ist = datetime(2026, 12, 1, 12, 0, 0, tzinfo=IST)
    candle_ts = "2026-12-01T11:55:00+05:30"
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": candle_ts, "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res_none = api_main._evaluate_alert_freshness_policy(
            "intraday",
            _sig(timeframe="5m", candle_complete=None),
            candle_ts,
            market_status="OPEN",
            now_ist=now_ist,
        )
        res_missing = api_main._evaluate_alert_freshness_policy(
            "intraday",
            _sig(timeframe="5m"),
            candle_ts,
            market_status="OPEN",
            now_ist=now_ist,
        )
    assert res_none["eligible"] is False
    assert "CANDLE_COMPLETION_UNVERIFIED" in res_none["reason"]
    assert res_missing["eligible"] is False
    assert "CANDLE_COMPLETION_UNVERIFIED" in res_missing["reason"]


@pytest.mark.parametrize("bad_complete", ["true", 1, "completed", []])
def test_intraday_completion_invalid_type_suppressed(bad_complete):
    now_ist = datetime(2026, 12, 1, 12, 0, 0, tzinfo=IST)
    candle_ts = "2026-12-01T11:55:00+05:30"
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": candle_ts, "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res = api_main._evaluate_alert_freshness_policy(
            "intraday",
            _sig(timeframe="5m", candle_complete=bad_complete),
            candle_ts,
            market_status="OPEN",
            now_ist=now_ist,
        )
    assert res["eligible"] is False
    assert "CANDLE_COMPLETION_UNVERIFIED" in res["reason"]


def test_intraday_open_timestamp_derivation_and_in_progress_suppression():
    now_ist = datetime(2026, 12, 1, 12, 5, 0, tzinfo=IST)
    # 5m bar opened at 11:55 -> completed at 12:00 -> age = 300s <= 900s -> eligible
    open_done = "2026-12-01T11:55:00+05:30"
    # 5m bar opened at 12:02 -> completes at 12:07 -> in-progress -> suppressed
    open_live = "2026-12-01T12:02:00+05:30"
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": open_done, "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res_done = api_main._evaluate_alert_freshness_policy(
            "intraday",
            _sig(timeframe="5m", candle_timestamp_type="open"),
            open_done,
            market_status="OPEN",
            now_ist=now_ist,
        )
        res_live = api_main._evaluate_alert_freshness_policy(
            "intraday",
            _sig(timeframe="5m", candle_timestamp_type="open"),
            open_live,
            market_status="OPEN",
            now_ist=now_ist,
        )
    assert res_done["eligible"] is True
    assert res_live["eligible"] is False


def test_intraday_close_timestamp_and_unknown_timestamp_type():
    now_ist = datetime(2026, 12, 1, 12, 5, 0, tzinfo=IST)
    close_ts = "2026-12-01T12:00:00+05:30"
    future_ts = "2026-12-01T12:05:10+05:30"
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": close_ts, "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        res_close = api_main._evaluate_alert_freshness_policy(
            "intraday",
            _sig(timeframe="5m", candle_timestamp_type="close"),
            close_ts,
            market_status="OPEN",
            now_ist=now_ist,
        )
        res_unknown_kind = api_main._evaluate_alert_freshness_policy(
            "intraday",
            _sig(timeframe="5m", candle_timestamp_type="provider_tick"),
            close_ts,
            market_status="OPEN",
            now_ist=now_ist,
        )
        res_future = api_main._evaluate_alert_freshness_policy(
            "intraday",
            _sig(timeframe="5m", candle_timestamp_type="close"),
            future_ts,
            market_status="OPEN",
            now_ist=now_ist,
        )
    assert res_close["eligible"] is True
    assert res_unknown_kind["eligible"] is False
    assert res_future["eligible"] is False


# ── Swing Post-Market Formatter Tests (STEP T5.5.5.1) ────────────────────────


def test_format_ws_alert_renders_post_market_label_prominently():
    svc = TelegramService()
    msg = svc.format_ws_alert(
        {
            "event_type": "trade_alert",
            "symbol": "IDFCFIRSTB.NS",
            "signal": "INSTITUTIONAL_BUY",
            "price": 85.5,
            "confidence": 100.0,
            "risk_reward": 2.5,
            "timestamp": "2026-12-01T15:15:00+05:30",
            "alert_class": "INFORMATIONAL_ALERT",
            "freshness": "POST_MARKET_INFO",
            "notification_label": "POST-MARKET — FOR NEXT SESSION",
        }
    )
    assert msg is not None
    label = "POST-MARKET — FOR NEXT SESSION"
    assert label in msg
    assert msg.index(label) < msg.index("*Signal*")


def test_format_ws_alert_actionable_intraday_risk_and_untrusted_label():
    svc = TelegramService()
    # Normal actionable Swing alert -> no post-market label
    actionable = svc.format_ws_alert(
        {
            "event_type": "trade_alert",
            "symbol": "RELIANCE.NS",
            "signal": "STRONG_BUY",
            "price": 2850.0,
            "freshness": "FRESH",
        }
    )
    assert "POST-MARKET — FOR NEXT SESSION" not in actionable

    # Risk alert -> never receives Swing post-market label even if metadata injected
    risk_msg = svc.format_ws_alert(
        {
            "event_type": "risk_alert",
            "symbol": "PORTFOLIO",
            "signal": "KILL_SWITCH_ACTIVE",
            "alert_class": "INFORMATIONAL_ALERT",
            "freshness": "POST_MARKET_INFO",
            "notification_label": "POST-MARKET — FOR NEXT SESSION",
        }
    )
    assert "POST-MARKET — FOR NEXT SESSION" not in risk_msg

    # Untrusted arbitrary notification_label -> suppressed
    untrusted = svc.format_ws_alert(
        {
            "event_type": "trade_alert",
            "symbol": "TCS.NS",
            "signal": "BUY",
            "alert_class": "INFORMATIONAL_ALERT",
            "freshness": "POST_MARKET_INFO",
            "notification_label": "BUY NOW GUARANTEED 100%",
        }
    )
    assert "BUY NOW GUARANTEED 100%" not in untrusted
    assert "POST-MARKET — FOR NEXT SESSION" not in untrusted

import asyncio
import datetime as dt_mod
import json
import math
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import api.main as api_main
from core.telegram_intelligence import TelegramIntelligence
from core.telegram_service import TelegramService
from market.stream_manager import MarketBroadcaster


@pytest.fixture(autouse=True)
def reset_state(monkeypatch, tmp_path):
    MarketBroadcaster.reset_for_testing()
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    monkeypatch.setattr(api_main, "_save_cache_to_disk", lambda *a, **kw: None)
    with api_main._CACHE_LOCK:
        api_main._SCANNER_CACHE["data"] = None
        api_main._SCANNER_CACHE["last_updated"] = 0.0
        api_main._SCANNER_CACHE["is_scanning"] = False
        api_main._SCANNER_CACHE_BY_KEY.clear()
        api_main._SCANNER_CACHE_BY_KEY[("swing", "NIFTY 200")] = api_main._SCANNER_CACHE
    with api_main._INTRADAY_LOCK:
        api_main._INTRADAY_CACHE["data"] = None
        api_main._INTRADAY_CACHE["last_updated"] = 0.0
        api_main._INTRADAY_CACHE["is_scanning"] = False
        api_main._INTRADAY_CACHE_BY_KEY.clear()
        api_main._INTRADAY_CACHE_BY_KEY[("intraday", "All", "NSE")] = api_main._INTRADAY_CACHE
    yield
    MarketBroadcaster.reset_for_testing()


def _make_signal(
    symbol="RELIANCE.NS",
    signal="STRONG_BUY",
    score=85.0,
    confidence=88.0,
    rr="1:2.5",
    price=2850.5,
    timestamp="2026-12-01T09:15:00+05:30",
    source_engine="swing",
):
    return {
        "Symbol": symbol,
        "symbol": symbol,
        "Signal": signal,
        "signal": signal,
        "Score": score,
        "Confidence": confidence,
        "Risk Reward": rr,
        "Price": price,
        "Timestamp": timestamp,
        "source_engine": source_engine,
    }


def test_1_qualified_post_orchestration_swing_publishes_trade_alert():
    published = []
    fixed_now = dt_mod.datetime(2026, 12, 1, 9, 35, 0, tzinfo=api_main.IST_TZ)
    fake_dt = MagicMock(wraps=dt_mod.datetime)
    fake_dt.now.return_value = fixed_now
    with (
        patch.object(api_main, "datetime", fake_dt),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        count = api_main._publish_orchestrated_scanner_alerts(
            "swing",
            [_make_signal(symbol="RELIANCE.NS", signal="STRONG_BUY", score=86.0, confidence=88.0, rr="1:2.5")],
            latest_candle_timestamp="2026-12-01T09:15:00+05:30",
            market_status="OPEN",
            now_ist=fixed_now,
        )
    assert count == 1
    assert len(published) == 1
    assert published[0]["event_type"] == "trade_alert"
    assert published[0]["symbol"] == "RELIANCE.NS"
    assert published[0]["signal"] == "STRONG_BUY"
    assert published[0]["engine"] == "swing"


def test_2_unqualified_swing_signal_does_not_publish_trade_alert():
    published = []
    fixed_now = dt_mod.datetime(2026, 12, 1, 9, 35, 0, tzinfo=api_main.IST_TZ)
    fake_dt = MagicMock(wraps=dt_mod.datetime)
    fake_dt.now.return_value = fixed_now
    with (
        patch.object(api_main, "datetime", fake_dt),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        # BUY (not STRONG_BUY) and low confidence -> must be scanner_signal, never trade_alert
        count = api_main._publish_orchestrated_scanner_alerts(
            "swing",
            [_make_signal(symbol="TCS.NS", signal="BUY", score=70.0, confidence=72.0, rr="1:1.5")],
            latest_candle_timestamp="2026-12-01T09:15:00+05:30",
            market_status="OPEN",
            now_ist=fixed_now,
        )
    assert count == 1
    assert published[0]["event_type"] == "scanner_signal"


@pytest.mark.parametrize("non_actionable", ["WATCH", "READY", "REJECTED", "NEUTRAL", "", None])
def test_3_non_actionable_signals_publish_nothing(non_actionable):
    published = []
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        count = api_main._publish_orchestrated_scanner_alerts(
            "swing",
            [_make_signal(symbol="INFY.NS", signal=non_actionable)],
            latest_candle_timestamp="2026-12-01T09:15:00+05:30",
        )
    assert count == 0
    assert published == []


def test_4_and_10_default_enterprise_orchestration_publishes_final_swing_and_intraday():
    published = []
    fixed_now = dt_mod.datetime(2026, 12, 1, 9, 35, 0, tzinfo=api_main.IST_TZ)
    swing_raw = [_make_signal(symbol="RELIANCE.NS", signal="BUY", score=86.0, confidence=88.0, rr="1:2.5", source_engine="swing")]
    swing_raw[0]["candle_complete"] = True
    intra_raw = [_make_signal(symbol="SBIN.NS", signal="BUY", score=65.0, confidence=75.0, rr="1:2.0", source_engine="intraday")]
    intra_raw[0]["timeframe"] = "5m"
    intra_raw[0]["candle_complete"] = True
    intra_raw[0]["Timestamp"] = "2026-12-01T09:30:00+05:30"

    mock_swing_svc = MagicMock()
    mock_swing_svc.execute_swing_scan.return_value = {
        "total_scanned": 200,
        "qualified_results": swing_raw,
        "scanner_health": {"latest_candle_timestamp": "2026-12-01T09:15:00+05:30"},
    }
    mock_intra_svc = MagicMock()
    mock_intra_svc.execute_intraday_scan.return_value = {
        "total_scanned": 200,
        "total_universe": 200,
        "requested_interval": "5m",
        "qualified_results": intra_raw,
        "latest_candle_timestamp": "2026-12-01T09:30:00+05:30",
        "candle_coverage_verified": True,
    }

    fake_dt = MagicMock(wraps=dt_mod.datetime)
    fake_dt.now.return_value = fixed_now
    with (
        patch("application.swing_scanner_service.SwingScannerService", return_value=mock_swing_svc),
        patch("application.intraday_scanner_service.IntradayScannerService", return_value=mock_intra_svc),
        patch.object(api_main, "datetime", fake_dt),
        patch.object(api_main, "_get_provider_metadata", return_value={"market_status": "OPEN"}),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        api_main._run_enterprise_orchestration()

    engines = {p["engine"]: p for p in published}
    assert set(engines.keys()) == {"swing", "intraday"}
    # Swing was upgraded by SignalOrchestrator from BUY -> STRONG_BUY -> trade_alert
    assert engines["swing"]["signal"] == "STRONG_BUY"
    assert engines["swing"]["event_type"] == "trade_alert"
    # Intraday stayed BUY -> scanner_signal
    assert engines["intraday"]["signal"] == "BUY"
    assert engines["intraday"]["event_type"] == "scanner_signal"


def test_5_non_default_swing_publishes_only_final_orchestrated_results():
    published = []
    fixed_now = dt_mod.datetime(2026, 12, 1, 9, 35, 0, tzinfo=api_main.IST_TZ)
    swing_raw = [_make_signal(symbol="HDFCBANK.NS", signal="BUY", score=86.0, confidence=88.0, rr="1:2.5")]
    mock_swing_svc = MagicMock()
    mock_swing_svc.execute_swing_scan.return_value = {
        "total_scanned": 50,
        "qualified_results": swing_raw,
        "scanner_health": {"latest_candle_timestamp": "2026-12-01T09:15:00+05:30"},
    }

    fake_dt = MagicMock(wraps=dt_mod.datetime)
    fake_dt.now.return_value = fixed_now
    with (
        patch("application.swing_scanner_service.SwingScannerService", return_value=mock_swing_svc),
        patch.object(api_main, "datetime", fake_dt),
        patch.object(api_main, "_get_provider_metadata", return_value={"market_status": "OPEN"}),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        api_main._run_background_scan(universe="Nifty 50")

    assert len(published) == 1
    assert published[0]["engine"] == "swing"
    assert published[0]["symbol"] == "HDFCBANK.NS"
    assert published[0]["signal"] == "STRONG_BUY"
    assert published[0]["event_type"] == "trade_alert"


def test_6_and_7_legacy_process_post_scan_setup_info_does_not_qualify_for_direct_send():
    # Verify actual setup_info structure from SwingScannerService.process_post_scan()
    # lacks "score", so evaluate_trade_alert_eligibility() returns False -> no dual send.
    intel = TelegramIntelligence.get_instance()
    setup_info_like_process_post_scan = {
        "symbol": "RELIANCE.NS",
        "decision": "BUY",
        "signal": "BUY",
        "confidence": 88.0,
        "risk_reward": 2.5,
        "passed_quality_gates": True,
        "current_price": 2850.5,
        "entry_price": 2850.5,
        "sl": 2800.0,
        "target_1": 2975.0,
        "target_2": 3050.0,
        "reasons": [],
    }
    eligible, reason = intel.evaluate_trade_alert_eligibility(setup_info_like_process_post_scan)
    assert eligible is False
    assert "STRONG BUY" in reason or "score" in reason.lower()


def test_8_and_9_intraday_qualified_and_eligible_classification():
    published = []
    fixed_now = dt_mod.datetime(2026, 12, 1, 10, 5, 0, tzinfo=api_main.IST_TZ)
    signals = [
        _make_signal(symbol="AXISBANK.NS", signal="STRONG_SELL", score=82.0, confidence=85.0, rr="1:2.2", source_engine="intraday"),
        _make_signal(symbol="ICICIBANK.NS", signal="SELL", score=60.0, confidence=70.0, rr="1:1.5", source_engine="intraday"),
    ]
    for s in signals:
        s["timeframe"] = "5m"
        s["candle_complete"] = True
        s["Timestamp"] = "2026-12-01T10:00:00+05:30"
    with (
        patch.object(api_main, "_evaluate_market_data_freshness", return_value={"freshness": "FRESH", "market_data_timestamp": "2026-12-01T10:00:00+05:30", "detail": "ok"}),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        count = api_main._publish_orchestrated_scanner_alerts(
            "intraday",
            signals,
            latest_candle_timestamp="2026-12-01T10:00:00+05:30",
            market_status="OPEN",
            requested_interval="5m",
            now_ist=fixed_now,
        )
    assert count == 2
    by_sym = {p["symbol"]: p for p in published}
    assert by_sym["AXISBANK.NS"]["event_type"] == "trade_alert"
    assert by_sym["ICICIBANK.NS"]["event_type"] == "scanner_signal"


def test_11_and_12_non_default_intraday_publishes_without_opposite_engine_cache():
    published = []
    fixed_now = dt_mod.datetime(2026, 12, 1, 10, 20, 0, tzinfo=api_main.IST_TZ)
    # Seed default Swing cache to prove non-default Intraday never uses it
    with api_main._CACHE_LOCK:
        api_main._SCANNER_CACHE["data"] = {
            "qualified_results": [_make_signal(symbol="SWING_ONLY.NS", signal="STRONG_BUY")]
        }

    sig_intra = _make_signal(symbol="KOTAKBANK.NS", signal="BUY", score=72.0, confidence=76.0, rr="1:1.8")
    sig_intra["timeframe"] = "5m"
    sig_intra["candle_complete"] = True
    sig_intra["Timestamp"] = "2026-12-01T10:15:00+05:30"

    mock_intra_svc = MagicMock()
    mock_intra_svc.execute_intraday_scan.return_value = {
        "total_scanned": 50,
        "total_universe": 50,
        "requested_interval": "5m",
        "qualified_results": [sig_intra],
        "latest_candle_timestamp": "2026-12-01T10:15:00+05:30",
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
    assert published[0]["engine"] == "intraday"
    assert published[0]["symbol"] == "KOTAKBANK.NS"


def test_13_and_14_deterministic_event_id_and_distinct_engines():
    published = []
    fixed_now = dt_mod.datetime(2026, 12, 1, 9, 20, 0, tzinfo=api_main.IST_TZ)
    sig_swing = _make_signal(symbol="LT.NS", signal="BUY", timestamp="2026-12-01T09:15:00+05:30")
    sig_swing["candle_complete"] = True
    sig_intra = _make_signal(symbol="LT.NS", signal="BUY", timestamp="2026-12-01T09:15:00+05:30")
    sig_intra["timeframe"] = "5m"
    sig_intra["candle_complete"] = True
    with (
        patch.object(api_main, "_evaluate_market_data_freshness", return_value={"freshness": "FRESH", "market_data_timestamp": "2026-12-01T09:15:00+05:30", "detail": "ok"}),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        api_main._publish_orchestrated_scanner_alerts("swing", [sig_swing], latest_candle_timestamp="2026-12-01T09:15:00+05:30", market_status="OPEN", now_ist=fixed_now)
        api_main._publish_orchestrated_scanner_alerts("swing", [sig_swing], latest_candle_timestamp="2026-12-01T09:15:00+05:30", market_status="OPEN", now_ist=fixed_now)
        api_main._publish_orchestrated_scanner_alerts("intraday", [sig_intra], latest_candle_timestamp="2026-12-01T09:15:00+05:30", market_status="OPEN", requested_interval="5m", now_ist=fixed_now)

    assert published[0]["event_id"] == published[1]["event_id"]
    assert published[0]["event_id"] == "swing:LT.NS:BUY:2026-12-01T09:15:00+05:30"
    assert published[2]["event_id"] == "intraday:LT.NS:BUY:2026-12-01T09:15:00+05:30"
    assert published[0]["event_id"] != published[2]["event_id"]


def test_15_single_signal_produces_at_most_one_event_and_dedups_within_scan():
    published = []
    fixed_now = dt_mod.datetime(2026, 12, 1, 9, 35, 0, tzinfo=api_main.IST_TZ)
    fake_dt = MagicMock(wraps=dt_mod.datetime)
    fake_dt.now.return_value = fixed_now
    sig = _make_signal(symbol="MARUTI.NS", signal="STRONG_BUY", score=90.0, confidence=92.0, rr="1:3.0")
    with (
        patch.object(api_main, "datetime", fake_dt),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        count = api_main._publish_orchestrated_scanner_alerts(
            "swing",
            [sig, dict(sig)],  # duplicate inside same scan
            latest_candle_timestamp="2026-12-01T09:15:00+05:30",
            market_status="OPEN",
            now_ist=fixed_now,
        )
    assert count == 1
    assert len(published) == 1


def test_16_and_17_stable_timestamp_preserved_and_missing_timestamp_skips():
    published = []
    fixed_now = dt_mod.datetime(2026, 12, 1, 9, 35, 0, tzinfo=api_main.IST_TZ)
    fake_dt = MagicMock(wraps=dt_mod.datetime)
    fake_dt.now.return_value = fixed_now
    sig_no_ts = {
        "Symbol": "NO_TS.NS",
        "Signal": "BUY",
        "Score": 75.0,
        "Confidence": 78.0,
        "Risk Reward": "1:2.0",
        "Price": 100.0,
    }
    sig_with_ts = _make_signal(symbol="WITH_TS.NS", signal="BUY", timestamp="2026-12-01T09:15:00+05:30")
    with (
        patch.object(api_main, "datetime", fake_dt),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        count = api_main._publish_orchestrated_scanner_alerts(
            "swing",
            [sig_no_ts, sig_with_ts],
            latest_candle_timestamp=None,
            market_status="OPEN",
            now_ist=fixed_now,
        )
    assert count == 1
    assert published[0]["symbol"] == "WITH_TS.NS"
    assert published[0]["timestamp"] == "2026-12-01T09:15:00+05:30"


def test_18_19_and_20_omits_missing_and_non_finite_values_and_json_serializable():
    published = []
    fixed_now = dt_mod.datetime(2026, 12, 1, 9, 35, 0, tzinfo=api_main.IST_TZ)
    fake_dt = MagicMock(wraps=dt_mod.datetime)
    fake_dt.now.return_value = fixed_now
    sig = {
        "Symbol": "WIPRO.NS",
        "Signal": "BUY",
        "Price": float("nan"),
        "Confidence": math.inf,
        "Risk Reward": "invalid",
        "Timestamp": "2026-12-01T09:15:00+05:30",
    }
    original_snapshot = dict(sig)
    with (
        patch.object(api_main, "datetime", fake_dt),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        count = api_main._publish_orchestrated_scanner_alerts(
            "swing",
            [sig],
            market_status="OPEN",
            now_ist=fixed_now,
        )

    assert count == 1
    ev = published[0]
    assert "price" not in ev
    assert "confidence" not in ev
    assert "risk_reward" not in ev
    json.dumps(ev, allow_nan=False)
    # Original signal dict was not mutated
    assert sig["Symbol"] == original_snapshot["Symbol"]
    assert math.isnan(sig["Price"])


def test_21_publisher_exception_does_not_fail_scan():
    mock_swing_svc = MagicMock()
    mock_swing_svc.execute_swing_scan.return_value = {
        "total_scanned": 50,
        "qualified_results": [_make_signal(symbol="SUNPHARMA.NS", signal="BUY")],
        "scanner_health": {"latest_candle_timestamp": "2026-12-01T09:15:00+05:30"},
    }
    with (
        patch("application.swing_scanner_service.SwingScannerService", return_value=mock_swing_svc),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=RuntimeError("ws failure")),
    ):
        api_main._run_background_scan(universe="Nifty 50")

    with api_main._CACHE_LOCK:
        entry = api_main._get_swing_cache_entry(("swing", "Nifty 50"))
        assert entry["data"] is not None
        assert entry["is_scanning"] is False


def test_22_zero_subscribers_does_not_fail_scan():
    fixed_now = dt_mod.datetime(2026, 12, 1, 9, 35, 0, tzinfo=api_main.IST_TZ)
    fake_dt = MagicMock(wraps=dt_mod.datetime)
    fake_dt.now.return_value = fixed_now

    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        broadcaster.start(loop=asyncio.get_running_loop())
        try:
            with patch.object(api_main, "datetime", fake_dt):
                count = api_main._publish_orchestrated_scanner_alerts(
                    "swing",
                    [_make_signal(symbol="TITAN.NS", signal="BUY")],
                    latest_candle_timestamp="2026-12-01T09:15:00+05:30",
                    market_status="OPEN",
                    now_ist=fixed_now,
                )
            assert count == 1
        finally:
            await broadcaster.stop()

    asyncio.run(scenario())


def test_23_and_24_incomplete_partial_scan_publishes_no_alerts_and_preserves_cache():
    published = []
    # Seed valid existing cache so partial scan is rejected by _is_valid_complete_cache
    existing_data = {"total_scanned": 200, "qualified_results": [_make_signal(symbol="EXISTING.NS")]}
    with api_main._CACHE_LOCK:
        api_main._SCANNER_CACHE_BY_KEY[("swing", "Nifty 50")] = {
            "data": existing_data,
            "last_updated": 1e12,
            "is_scanning": True,
        }

    mock_swing_svc = MagicMock()
    mock_swing_svc.execute_swing_scan.return_value = {
        "total_scanned": 10,  # partial (< 100)
        "qualified_results": [_make_signal(symbol="PARTIAL.NS", signal="STRONG_BUY")],
        "scanner_health": {"latest_candle_timestamp": "2026-12-01T09:15:00+05:30"},
    }

    with (
        patch("application.swing_scanner_service.SwingScannerService", return_value=mock_swing_svc),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        api_main._run_background_scan(universe="Nifty 50")

    assert published == []
    with api_main._CACHE_LOCK:
        assert api_main._SCANNER_CACHE_BY_KEY[("swing", "Nifty 50")]["data"] is existing_data


def test_25_consumer_dedup_suppresses_repeated_event_id_with_zero_http(tmp_path):
    db_file = tmp_path / "tg_dedup.db"
    svc = TelegramService()
    published = []
    fixed_now = dt_mod.datetime(2026, 12, 1, 9, 35, 0, tzinfo=api_main.IST_TZ)
    fake_dt = MagicMock(wraps=dt_mod.datetime)
    fake_dt.now.return_value = fixed_now

    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q = await broadcaster.register_client("tg-ws-test")
        with patch.object(api_main, "datetime", fake_dt):
            api_main._publish_orchestrated_scanner_alerts(
                "swing",
                [_make_signal(symbol="BAJFINANCE.NS", signal="STRONG_BUY", score=88.0, confidence=90.0, rr="1:2.6")],
                latest_candle_timestamp="2026-12-01T09:15:00+05:30",
                market_status="OPEN",
                now_ist=fixed_now,
            )
            api_main._publish_orchestrated_scanner_alerts(
                "swing",
                [_make_signal(symbol="BAJFINANCE.NS", signal="STRONG_BUY", score=88.0, confidence=90.0, rr="1:2.6")],
                latest_candle_timestamp="2026-12-01T09:15:00+05:30",
                market_status="OPEN",
                now_ist=fixed_now,
            )
        published.append(q.get_nowait())
        published.append(q.get_nowait())

    asyncio.run(scenario())

    with (
        patch.object(svc, "is_outbound_enabled", return_value=True),
        patch.object(svc, "send_message", return_value=True) as mock_send,
        patch("urllib.request.urlopen") as mock_urlopen,
    ):
        first_ok = svc.process_ws_event(published[0], "123:tok", "999", db_path=db_file)
        second_ok = svc.process_ws_event(published[1], "123:tok", "999", db_path=db_file)

    assert first_ok is True
    assert second_ok is False
    assert mock_send.call_count == 1
    mock_urlopen.assert_not_called()

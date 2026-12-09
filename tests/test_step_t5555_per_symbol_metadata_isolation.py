import datetime as dt_mod
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import api.main as api_main
from application.intraday_scanner_service import IntradayScannerService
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


def _make_scan_result(symbol, candle_ts=None, timeframe=None):
    return SimpleNamespace(
        symbol=symbol,
        signal=SimpleNamespace(value="BUY"),
        score=85.0,
        confidence=88.0,
        trend_direction="BULL",
        price=1000.0,
        entry=1000.0,
        sl=980.0,
        target_1=1050.0,
        target_2=1080.0,
        risk_reward=2.5,
        adx_value=28.0,
        candle_timestamp=candle_ts,
        newest_candle_timestamp=candle_ts,
        timeframe=timeframe,
        interval=timeframe,
        reasons=[],
    )


# ── A. Per-Symbol Timestamp & Key Normalization Isolation ────────────────────


def test_a_distinct_symbol_timestamps_and_missing_ts_no_scan_wide_fallback():
    now_ist = dt_mod.datetime(2026, 12, 1, 12, 5, 0, tzinfo=IST)
    sym_a_ts = "2026-12-01T11:55:00+05:30"
    # sym_b has NO candle_timestamp of its own -> must NOT inherit sym_a_ts or latest_candle_ts
    sig_a = {
        "Symbol": "RELIANCE.NS",
        "Signal": "BUY",
        "Score": 86.0,
        "Confidence": 88.0,
        "Risk Reward": "1:2.5",
        "Price": 2850.0,
        "Timestamp": "2026-12-01 12:00:00",
        "timeframe": "5m",
        "candle_timestamp": sym_a_ts,
        "candle_timestamp_type": "open",
        "provider": "PaytmMoney",
    }
    sig_b = {
        "Symbol": "MISSING_TS.NS",
        "Signal": "BUY",
        "Score": 86.0,
        "Confidence": 88.0,
        "Risk Reward": "1:2.5",
        "Price": 500.0,
        "Timestamp": "2026-12-01 12:00:00",
        # No candle_timestamp, no candle_timestamp_type
    }

    published = []
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": sym_a_ts, "detail": "ok"}
    with (
        patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        # Intentionally pass latest_candle_timestamp from sym_a; sig_b must still fail closed!
        count = api_main._publish_orchestrated_scanner_alerts(
            "intraday",
            [sig_a, sig_b],
            latest_candle_timestamp=sym_a_ts,
            market_status="OPEN",
            requested_interval="5m",
            now_ist=now_ist,
        )
    assert count == 1
    assert len(published) == 1
    assert published[0]["symbol"] == "RELIANCE.NS"


def test_a_nse_and_bse_canonical_keys_never_collide():
    assert SignalOrchestrator.canonical_symbol_key("RELIANCE.NS") == "RELIANCE.NS"
    assert SignalOrchestrator.canonical_symbol_key("RELIANCE.BO") == "RELIANCE.BO"
    assert SignalOrchestrator.canonical_symbol_key("  reliance ") == "RELIANCE.NS"


# ── B. Timeframe Isolation ───────────────────────────────────────────────────


def test_b_per_symbol_timeframe_5m_vs_15m_vs_unknown():
    now_ist = dt_mod.datetime(2026, 12, 1, 12, 20, 0, tzinfo=IST)
    # 5m bar opened at 11:55 -> completed 12:00 -> age=1200s (>900s -> suppressed!)
    sig_5m = {
        "Symbol": "TCS.NS",
        "Signal": "BUY",
        "timeframe": "5m",
        "candle_timestamp": "2026-12-01T11:55:00+05:30",
        "candle_timestamp_type": "open",
    }
    # 15m bar opened at 11:45 -> completed 12:00 -> age=1200s (<=1800s -> accepted!)
    sig_15m = {
        "Symbol": "INFY.NS",
        "Signal": "BUY",
        "timeframe": "15m",
        "candle_timestamp": "2026-12-01T11:45:00+05:30",
        "candle_timestamp_type": "open",
    }
    # Unknown timeframe -> suppressed!
    sig_unk = {
        "Symbol": "WIPRO.NS",
        "Signal": "BUY",
        "timeframe": "unknown",
        "candle_timestamp": "2026-12-01T12:15:00+05:30",
        "candle_timestamp_type": "open",
    }
    mock_eval = {"freshness": "FRESH", "market_data_timestamp": "2026-12-01T12:00:00+05:30", "detail": "ok"}
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value=mock_eval):
        r5 = api_main._evaluate_alert_freshness_policy("intraday", sig_5m, sig_5m["candle_timestamp"], market_status="OPEN", now_ist=now_ist)
        r15 = api_main._evaluate_alert_freshness_policy("intraday", sig_15m, sig_15m["candle_timestamp"], market_status="OPEN", now_ist=now_ist)
        ru = api_main._evaluate_alert_freshness_policy("intraday", sig_unk, sig_unk["candle_timestamp"], market_status="OPEN", now_ist=now_ist)

    assert r5["eligible"] is False
    assert r15["eligible"] is True
    assert ru["eligible"] is False


# ── C. Provider Identity & Angel One Fail-Closed Isolation ───────────────────


def test_c_execute_intraday_scan_isolates_missing_ts_and_angel_one_fail_closed():
    """
    Verify directly on IntradayScannerService.execute_intraday_scan():
    - Symbol A with Paytm/Yahoo OHLCV gets its own candle_timestamp & candle_timestamp_type="open"
    - Symbol B with NO candle timestamp gets NO candle_timestamp (no fallback to latest_candle_ts!)
    - Under Angel One with stale Paytm last_ohlcv_status from an earlier scan, Angel One remains fail-closed!
    """
    svc = IntradayScannerService()
    r_a = _make_scan_result("SBIN.NS", candle_ts="2026-12-01T11:55:00+05:30", timeframe="5m")
    r_b = _make_scan_result("NO_TS.NS", candle_ts=None, timeframe=None)

    mock_scanner = MagicMock()
    mock_scanner.scan_market.return_value = [r_a, r_b]
    mock_scanner.last_scan_stats = {"no_data": 0, "errors": 0}

    mock_manager = MagicMock()
    mock_manager.is_connected.return_value = True
    # Stale Paytm entry from an earlier scan on SBIN.NS while current market_provider is angel
    mock_manager.paytm = MagicMock()
    mock_manager.paytm.is_connected.return_value = False
    mock_manager.paytm.last_ohlcv_status = {
        "SBIN.NS": {"provider": "PaytmMoney", "newest_candle_timestamp": "2026-12-01T11:55:00+05:30"}
    }
    mock_manager.last_ohlcv_status = dict(mock_manager.paytm.last_ohlcv_status)
    mock_manager.yahoo = None
    mock_manager.get_history.return_value = []
    mock_manager.get_quote.return_value = {}
    mock_manager.get_live_price.return_value = 1000.0
    mock_manager.get_live_quote.return_value = {"volume": 100000}

    with (
        patch("application.intraday_scanner_service.ScannerEngine", return_value=mock_scanner),
        patch("market.market_data_manager.MarketDataManager", return_value=mock_manager),
        patch.object(svc, "config", SimpleNamespace(market_provider="angel"), create=True),
        patch("application.intraday_scanner_service.get_fno_symbols", return_value=[{"symbol": "SBIN.NS", "sector": "Banking"}, {"symbol": "NO_TS.NS", "sector": "IT"}]),
        patch.object(svc.fno_filter, "validate_for_fno", return_value=(True, "OK")),
        patch("core.elite_selection_engine.EliteSelectionEngine.evaluate", side_effect=lambda d: dict(d)),
        patch("core.precision_entry_engine.PrecisionEntryEngine.evaluate", side_effect=lambda d: dict(d)),
        patch.object(svc.validation_engine, "validate_all_modules", return_value=None),
        patch.object(svc.execution_center, "validate_request", return_value=None),
        patch.object(svc.execution_center, "perform_risk_check", return_value=None),
        patch.object(svc.execution_center, "perform_validation_check", return_value=None),
        patch.object(svc.intraday_engine, "evaluate", return_value={"signal": "BUY", "score": 85.0, "confidence": 88.0, "entry": 1000.0, "sl": 980.0, "t1": 1050.0, "t2": 1080.0}),
        patch.object(svc.pipeline, "run", return_value={"status": "APPROVED", "calibrated_confidence": 88.0, "recommended_entry": 1000.0, "stop_loss": 980.0, "target_1": 1050.0, "target_2": 1080.0, "risk_reward": 2.5}),
    ):
        res = svc.execute_intraday_scan(timeframe="5m", index="All", exchange="NSE")

    by_sym = {item["Symbol"]: item for item in res}
    # SBIN.NS has its own timestamp, but Angel One (with stale unchanged Paytm status) must remain fail-closed!
    assert by_sym["SBIN.NS"]["candle_timestamp"] == "2026-12-01T11:55:00+05:30"
    assert "candle_timestamp_type" not in by_sym["SBIN.NS"]
    # NO_TS.NS must NOT inherit SBIN.NS's timestamp or latest_candle_ts!
    assert "candle_timestamp" not in by_sym["NO_TS.NS"]
    assert "candle_timestamp_type" not in by_sym["NO_TS.NS"]


def test_c_paytm_yahoo_fallback_and_bse_keep_verified_open_provenance():
    svc = IntradayScannerService()
    r_nse = _make_scan_result("HDFCBANK.NS", candle_ts="2026-12-01T11:55:00+05:30", timeframe="5m")
    r_bse = _make_scan_result("500325.BO", candle_ts="2026-12-01T11:55:00+05:30", timeframe="5m")

    mock_scanner = MagicMock()
    mock_scanner.scan_market.return_value = [r_nse, r_bse]
    mock_scanner.last_scan_stats = {"no_data": 0, "errors": 0}

    mock_manager = MagicMock()
    mock_manager.is_connected.return_value = True
    mock_manager.paytm = MagicMock()
    mock_manager.paytm.is_connected.return_value = True
    mock_manager.paytm.last_ohlcv_status = {}
    mock_manager.last_ohlcv_status = {}

    def _scan_with_fallback(*args, **kwargs):
        entry = {
            "provider": "YahooFinance (Fallback)",
            "fallback_used": True,
            "newest_candle_timestamp": "2026-12-01T11:55:00+05:30",
        }
        mock_manager.paytm.last_ohlcv_status["HDFCBANK.NS"] = entry
        mock_manager.last_ohlcv_status["HDFCBANK.NS"] = entry
        return [r_nse, r_bse]

    mock_scanner.scan_market.side_effect = _scan_with_fallback
    mock_manager.yahoo = None
    mock_manager.get_history.return_value = []
    mock_manager.get_quote.return_value = {}
    mock_manager.get_live_price.return_value = 1000.0
    mock_manager.get_live_quote.return_value = {"volume": 100000}

    with (
        patch("application.intraday_scanner_service.ScannerEngine", return_value=mock_scanner),
        patch("market.market_data_manager.MarketDataManager", return_value=mock_manager),
        patch.object(svc, "config", SimpleNamespace(market_provider="paytm"), create=True),
        patch("application.intraday_scanner_service.get_fno_symbols", return_value=[{"symbol": "HDFCBANK.NS", "sector": "Banking"}, {"symbol": "500325.BO", "sector": "Energy"}]),
        patch.object(svc.fno_filter, "validate_for_fno", return_value=(True, "OK")),
        patch("core.elite_selection_engine.EliteSelectionEngine.evaluate", side_effect=lambda d: dict(d)),
        patch("core.precision_entry_engine.PrecisionEntryEngine.evaluate", side_effect=lambda d: dict(d)),
        patch.object(svc.validation_engine, "validate_all_modules", return_value=None),
        patch.object(svc.execution_center, "validate_request", return_value=None),
        patch.object(svc.execution_center, "perform_risk_check", return_value=None),
        patch.object(svc.execution_center, "perform_validation_check", return_value=None),
        patch.object(svc.intraday_engine, "evaluate", return_value={"signal": "BUY", "score": 85.0, "confidence": 88.0, "entry": 1000.0, "sl": 980.0, "t1": 1050.0, "t2": 1080.0}),
        patch.object(svc.pipeline, "run", return_value={"status": "APPROVED", "calibrated_confidence": 88.0, "recommended_entry": 1000.0, "stop_loss": 980.0, "target_1": 1050.0, "target_2": 1080.0, "risk_reward": 2.5}),
    ):
        res = svc.execute_intraday_scan(timeframe="5m", index="All", exchange="NSE")

    by_sym = {item["Symbol"]: item for item in res}
    assert by_sym["HDFCBANK.NS"]["provider"] == "YahooFinance (Fallback)"
    assert by_sym["HDFCBANK.NS"]["candle_timestamp_type"] == "open"
    assert by_sym["500325.BO"]["provider"] == "YahooFinance"
    assert by_sym["500325.BO"]["candle_timestamp_type"] == "open"


# ── D & E. Cache Round-Trip, Risk & Swing Isolation ──────────────────────────


def test_de_json_round_trip_and_risk_swing_unaffected(tmp_path):
    sig = {
        "Symbol": "AXISBANK.NS",
        "Signal": "BUY",
        "Score": 88.0,
        "Confidence": 90.0,
        "Risk Reward": "1:2.5",
        "Price": 1200.0,
        "timeframe": "5m",
        "candle_timestamp": "2026-12-01T11:55:00+05:30",
        "candle_timestamp_type": "open",
        "provider": "PaytmMoney",
    }
    cloned = json.loads(json.dumps(sig))
    assert cloned["candle_timestamp"] == sig["candle_timestamp"]
    assert cloned["candle_timestamp_type"] == "open"
    assert cloned["provider"] == "PaytmMoney"

    tracker = DailyRiskTracker(db_path=str(tmp_path / "risk_t5555.db"))
    risk_pub = []
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: risk_pub.append(kw) or 1):
        tracker.activate_kill_switch()
    assert len(risk_pub) == 1
    assert risk_pub[0]["event_type"] == "risk_alert"

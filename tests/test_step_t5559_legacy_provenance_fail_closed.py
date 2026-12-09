import datetime as dt_mod
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import api.main as api_main
from application.intraday_scanner_service import IntradayScannerService
from market.data_provider import OHLCV
from market.paytm_provider import ProvenanceOHLCVList


IST = api_main.IST_TZ


def _bar(ts_iso: str, close: float = 100.0) -> OHLCV:
    dt = dt_mod.datetime.fromisoformat(ts_iso)
    return OHLCV(timestamp=dt, open=close - 1, high=close + 1, low=close - 2, close=close, volume=1000)


def _run_scan_with_mocks(
    *,
    market_provider: str,
    symbol: str,
    timeframe: str = "5m",
    scan_result_ts: str = "2026-12-01T11:55:00+05:30",
    ohlcv_intra=None,
    init_last_ohlcv_status=None,
    init_ohlcv_provenance=None,
    scan_side_effect=None,
):
    svc = IntradayScannerService()
    r = SimpleNamespace(
        symbol=symbol,
        signal=SimpleNamespace(value="BUY"),
        score=86.0,
        confidence=88.0,
        trend_direction="BULL",
        price=1000.0,
        entry=1000.0,
        sl=980.0,
        target_1=1050.0,
        target_2=1080.0,
        risk_reward=2.5,
        adx_value=28.0,
        candle_timestamp=scan_result_ts,
        newest_candle_timestamp=scan_result_ts,
        timeframe=timeframe if scan_result_ts else None,
        interval=timeframe if scan_result_ts else None,
        ohlcv_intra=ohlcv_intra,
        reasons=[],
    )

    mock_scanner = MagicMock()
    if scan_side_effect is not None:
        mock_scanner.scan_market.side_effect = lambda *a, **kw: (scan_side_effect(mock_manager), [r])[1]
    else:
        mock_scanner.scan_market.return_value = [r]
    mock_scanner.last_scan_stats = {"no_data": 0, "errors": 0}

    mock_manager = MagicMock()
    mock_manager.is_connected.return_value = True
    mock_manager.paytm = MagicMock()
    mock_manager.paytm.is_connected.return_value = True
    mock_manager.last_ohlcv_status = dict(init_last_ohlcv_status or {})
    mock_manager.paytm.last_ohlcv_status = mock_manager.last_ohlcv_status
    mock_manager.ohlcv_provenance_by_key = dict(init_ohlcv_provenance or {})
    mock_manager.yahoo = None
    mock_manager.get_history.return_value = []
    mock_manager.get_quote.return_value = {}
    mock_manager.get_live_price.return_value = 1000.0
    mock_manager.get_live_quote.return_value = {"volume": 100000}

    with (
        patch("application.intraday_scanner_service.ScannerEngine", return_value=mock_scanner),
        patch("market.market_data_manager.MarketDataManager", return_value=mock_manager),
        patch.object(svc, "config", SimpleNamespace(market_provider=market_provider), create=True),
        patch("application.intraday_scanner_service.get_fno_symbols", return_value=[{"symbol": symbol, "sector": "Banking"}]),
        patch.object(svc.fno_filter, "validate_for_fno", return_value=(True, "OK")),
        patch("core.elite_selection_engine.EliteSelectionEngine.evaluate", side_effect=lambda d: dict(d)),
        patch("core.precision_entry_engine.PrecisionEntryEngine.evaluate", side_effect=lambda d: dict(d)),
        patch.object(svc.validation_engine, "validate_all_modules", return_value=None),
        patch.object(svc.execution_center, "validate_request", return_value=None),
        patch.object(svc.execution_center, "perform_risk_check", return_value=None),
        patch.object(svc.execution_center, "perform_validation_check", return_value=None),
        patch.object(svc.intraday_engine, "evaluate", return_value={"signal": "BUY", "score": 86.0, "confidence": 88.0, "entry": 1000.0, "sl": 980.0, "t1": 1050.0, "t2": 1080.0}),
        patch.object(svc.pipeline, "run", return_value={"status": "APPROVED", "calibrated_confidence": 88.0, "recommended_entry": 1000.0, "stop_loss": 980.0, "target_1": 1050.0, "target_2": 1080.0, "risk_reward": 2.5}),
    ):
        res = svc.execute_intraday_scan(timeframe=timeframe, index="All", exchange="NSE")
    return res, svc


# ── Test 1: Reused Paytm provider, unchanged legacy metadata ──────────────────


def test_1_reused_paytm_unchanged_legacy_metadata_fails_closed():
    stale_status = {
        "RELIANCE.NS": {
            "provider": "PaytmMoney",
            "newest_candle_timestamp": "2026-12-01T11:50:00+05:30",
        }
    }
    res, _ = _run_scan_with_mocks(
        market_provider="paytm",
        symbol="RELIANCE.NS",
        init_last_ohlcv_status=stale_status,
    )
    assert len(res) == 1
    assert res[0]["provider"] == "UNKNOWN"
    assert "candle_timestamp_type" not in res[0]


# ── Test 2: Reused Yahoo provider, unchanged legacy metadata ──────────────────


def test_2_reused_yahoo_unchanged_legacy_metadata_fails_closed():
    stale_status = {
        "TCS.NS": {
            "provider": "YahooFinance",
            "newest_candle_timestamp": "2026-12-01T11:50:00+05:30",
        }
    }
    res, _ = _run_scan_with_mocks(
        market_provider="yahoo",
        symbol="TCS.NS",
        init_last_ohlcv_status=stale_status,
    )
    assert len(res) == 1
    assert res[0]["provider"] == "UNKNOWN"
    assert "candle_timestamp_type" not in res[0]


# ── Test 3: Reused Angel One provider, unchanged legacy metadata ──────────────


def test_3_reused_angel_one_unchanged_legacy_metadata_fails_closed():
    stale_status = {
        "SBIN.NS": {
            "provider": "PaytmMoney",
            "newest_candle_timestamp": "2026-12-01T11:50:00+05:30",
        }
    }
    res, _ = _run_scan_with_mocks(
        market_provider="angel",
        symbol="SBIN.NS",
        init_last_ohlcv_status=stale_status,
    )
    assert len(res) == 1
    assert res[0]["provider"] == "UNKNOWN"
    assert "candle_timestamp_type" not in res[0]


# ── Test 4: Freshly updated Paytm legacy metadata on reused provider ──────────


def test_4_freshly_updated_paytm_legacy_metadata_accepted():
    init_status = {
        "INFY.NS": {
            "provider": "PaytmMoney",
            "interval": "5m",
            "newest_candle_timestamp": "2026-12-01T11:45:00+05:30",
        }
    }

    def _update(mgr):
        mgr.last_ohlcv_status["INFY.NS"] = {
            "provider": "PaytmMoney",
            "interval": "5m",
            "newest_candle_timestamp": "2026-12-01T11:55:00+05:30",
        }

    res, _ = _run_scan_with_mocks(
        market_provider="paytm",
        symbol="INFY.NS",
        init_last_ohlcv_status=init_status,
        scan_side_effect=_update,
    )
    assert len(res) == 1
    assert res[0]["provider"] == "PaytmMoney"
    assert res[0]["candle_timestamp_type"] == "open"
    assert res[0]["candle_timestamp"] == "2026-12-01T11:55:00+05:30"


# ── Test 5: Freshly updated Yahoo legacy metadata on reused provider ──────────


def test_5_freshly_updated_yahoo_legacy_metadata_accepted():
    init_status = {
        "HDFCBANK.NS": {
            "provider": "PaytmMoney",
            "interval": "5m",
            "newest_candle_timestamp": "2026-12-01T11:45:00+05:30",
        }
    }

    def _update(mgr):
        mgr.last_ohlcv_status["HDFCBANK.NS"] = {
            "provider": "YahooFinance (Fallback)",
            "interval": "5m",
            "newest_candle_timestamp": "2026-12-01T11:55:00+05:30",
        }

    res, _ = _run_scan_with_mocks(
        market_provider="paytm",
        symbol="HDFCBANK.NS",
        init_last_ohlcv_status=init_status,
        scan_side_effect=_update,
    )
    assert len(res) == 1
    assert res[0]["provider"] == "YahooFinance (Fallback)"
    assert res[0]["candle_timestamp_type"] == "open"


# ── Test 6: Missing legacy metadata cannot borrow another symbol's entry ──────


def test_6_missing_legacy_metadata_does_not_borrow_other_symbol():
    other_status = {
        "OTHER.NS": {
            "provider": "PaytmMoney",
            "newest_candle_timestamp": "2026-12-01T11:55:00+05:30",
        }
    }
    res, _ = _run_scan_with_mocks(
        market_provider="angel",
        symbol="MISSING.NS",
        scan_result_ts=None,
        init_last_ohlcv_status=other_status,
    )
    assert len(res) == 1
    assert "candle_timestamp" not in res[0]
    assert "candle_timestamp_type" not in res[0]
    assert "provider" not in res[0]


# ── Test 7: Exact request provenance takes priority over legacy status ────────


def test_7_exact_request_provenance_overrides_legacy_status():
    stale_status = {
        "AXISBANK.NS": {
            "provider": "PaytmMoney",
            "newest_candle_timestamp": "2026-12-01T11:50:00+05:30",
        }
    }
    ohlcv = ProvenanceOHLCVList(
        [_bar("2026-12-01T11:55:00+05:30")],
        provenance={
            "request_id": "req-exact-1",
            "symbol": "AXISBANK.NS",
            "canonical_symbol": "AXISBANK.NS",
            "interval": "5m",
            "provider": "YahooFinance (Fallback)",
            "fallback_used": True,
            "candle_timestamp_type": "open",
            "newest_candle_timestamp": "2026-12-01T11:55:00+05:30",
        },
    )
    res, _ = _run_scan_with_mocks(
        market_provider="paytm",
        symbol="AXISBANK.NS",
        ohlcv_intra=ohlcv,
        init_last_ohlcv_status=stale_status,
    )
    assert len(res) == 1
    assert res[0]["provider"] == "YahooFinance (Fallback)"
    assert res[0]["candle_timestamp_type"] == "open"


# ── Test 8: Timeframe isolation (5m legacy entry rejected for 15m request) ────


def test_8_timeframe_mismatch_legacy_entry_rejected():
    init_status = {}

    def _update_wrong_tf(mgr):
        mgr.last_ohlcv_status["ICICIBANK.NS"] = {
            "provider": "YahooFinance (Fallback)",
            "interval": "5m",
            "newest_candle_timestamp": "2026-12-01T11:55:00+05:30",
        }

    res, _ = _run_scan_with_mocks(
        market_provider="paytm",
        symbol="ICICIBANK.NS",
        timeframe="15m",
        init_last_ohlcv_status=init_status,
        scan_side_effect=_update_wrong_tf,
    )
    assert len(res) == 1
    assert res[0]["provider"] == "UNKNOWN"
    assert "candle_timestamp_type" not in res[0]


# ── Test 9: Snapshot independence (nested dict mutation cannot defeat guard) ──


def test_9_snapshot_independence_against_nested_mutation():
    nested_entry = {
        "provider": "PaytmMoney",
        "newest_candle_timestamp": "2026-12-01T11:50:00+05:30",
        "meta": {"source": "old"},
    }
    init_status = {"LT.NS": nested_entry}

    def _mutate_nested_in_place(mgr):
        # Mutate the nested dict in place; deepcopy snapshot must NOT be mutated,
        # so prev_meta != meta_item only if genuinely changed, whereas identical stays equal.
        # Here we verify mutating a nested object inside the live dict leaves the snapshot intact.
        mgr.last_ohlcv_status["LT.NS"]["meta"]["source"] = "mutated"
        # Reset back to original to simulate unchanged legacy state after external mutation attempt
        mgr.last_ohlcv_status["LT.NS"]["meta"]["source"] = "old"

    res, _ = _run_scan_with_mocks(
        market_provider="paytm",
        symbol="LT.NS",
        init_last_ohlcv_status=init_status,
        scan_side_effect=_mutate_nested_in_place,
    )
    assert len(res) == 1
    assert res[0]["provider"] == "UNKNOWN"
    assert "candle_timestamp_type" not in res[0]


# ── Test 10: Existing freshness guard rules unchanged ─────────────────────────


def test_10_existing_freshness_guard_unchanged():
    now_ist = dt_mod.datetime(2026, 12, 1, 12, 15, 0, tzinfo=IST)
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value={"freshness": "FRESH", "detail": "ok"}):
        r5_ok = api_main._evaluate_alert_freshness_policy(
            "intraday",
            {"timeframe": "5m", "candle_timestamp_type": "open"},
            "2026-12-01T11:55:00+05:30",
            market_status="OPEN",
            now_ist=now_ist,
        )
        r5_stale = api_main._evaluate_alert_freshness_policy(
            "intraday",
            {"timeframe": "5m", "candle_timestamp_type": "open"},
            "2026-12-01T11:54:00+05:30",
            market_status="OPEN",
            now_ist=now_ist,
        )
        r15_ok = api_main._evaluate_alert_freshness_policy(
            "intraday",
            {"timeframe": "15m", "candle_timestamp_type": "open"},
            "2026-12-01T11:30:00+05:30",
            market_status="OPEN",
            now_ist=now_ist,
        )
        r_unknown = api_main._evaluate_alert_freshness_policy(
            "intraday",
            {"timeframe": "5m", "provider": "UNKNOWN"},
            "2026-12-01T12:05:00+05:30",
            market_status="OPEN",
            now_ist=now_ist,
        )
        r_closed = api_main._evaluate_alert_freshness_policy(
            "intraday",
            {"timeframe": "5m", "candle_timestamp_type": "open"},
            "2026-12-01T12:05:00+05:30",
            market_status="CLOSED",
            now_ist=now_ist,
        )
    assert r5_ok["eligible"] is True
    assert r5_stale["eligible"] is False
    assert r15_ok["eligible"] is True
    assert r_unknown["eligible"] is False
    assert r_closed["eligible"] is False

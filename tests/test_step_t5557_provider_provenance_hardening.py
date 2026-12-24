import datetime as dt_mod
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import api.main as api_main
from application.intraday_scanner_service import IntradayScannerService
from market.data_provider import OHLCV
from market.market_data_manager import MarketDataManager
from market.paytm_provider import PaytmMoneyProvider, ProvenanceOHLCVList


IST = api_main.IST_TZ


def _bar(ts_iso: str, close: float = 100.0) -> OHLCV:
    dt = dt_mod.datetime.fromisoformat(ts_iso)
    return OHLCV(timestamp=dt, open=close - 1, high=close + 1, low=close - 2, close=close, volume=1000)


# ── Test 1: Same symbol, different intervals (5m vs 15m) ──────────────────────


def test_1_same_symbol_different_intervals_isolated():
    paytm = PaytmMoneyProvider()

    def _fake_fetch(symbol, interval="1d", period="3mo"):
        if interval == "5m":
            return [_bar("2026-12-01T11:55:00+05:30")], {"http_status": 200, "newest_candle_timestamp": "2026-12-01T11:55:00+05:30"}
        return [_bar("2026-12-01T11:45:00+05:30")], {"http_status": 200, "newest_candle_timestamp": "2026-12-01T11:45:00+05:30"}

    with patch.object(paytm, "_fetch_paytm_historical_ohlcv", side_effect=_fake_fetch):
        res_5m = paytm.get_ohlcv("RELIANCE.NS", interval="5m", period="5d")
        res_15m = paytm.get_ohlcv("RELIANCE.NS", interval="15m", period="5d")

    assert isinstance(res_5m, ProvenanceOHLCVList)
    assert isinstance(res_15m, ProvenanceOHLCVList)
    assert res_5m.provenance["interval"] == "5m"
    assert res_5m.provenance["newest_candle_timestamp"] == "2026-12-01T11:55:00+05:30"
    assert res_5m.provenance["request_id"] != res_15m.provenance["request_id"]
    assert res_15m.provenance["interval"] == "15m"
    assert res_15m.provenance["newest_candle_timestamp"] == "2026-12-01T11:45:00+05:30"
    assert paytm.ohlcv_provenance_by_key[("RELIANCE.NS", "5m")]["newest_candle_timestamp"] == "2026-12-01T11:55:00+05:30"
    assert paytm.ohlcv_provenance_by_key[("RELIANCE.NS", "15m")]["newest_candle_timestamp"] == "2026-12-01T11:45:00+05:30"


# ── Test 2: Paytm and Yahoo interleaving on same symbol ───────────────────────


def test_2_paytm_and_yahoo_interleaving_same_symbol_no_overwrite():
    paytm = PaytmMoneyProvider()
    yahoo = MagicMock()
    yahoo.get_ohlcv.return_value = [_bar("2026-12-01T11:45:00+05:30")]
    paytm.fallback = yahoo

    def _fake_fetch(symbol, interval="1d", period="3mo"):
        if interval == "5m":
            return [_bar("2026-12-01T11:55:00+05:30")], {"http_status": 200, "newest_candle_timestamp": "2026-12-01T11:55:00+05:30"}
        return [], {"error": "paytm_15m_unavailable", "http_status": 503}

    with patch.object(paytm, "_fetch_paytm_historical_ohlcv", side_effect=_fake_fetch):
        res_5m = paytm.get_ohlcv("TCS.NS", interval="5m", period="5d")
        res_15m = paytm.get_ohlcv("TCS.NS", interval="15m", period="5d")

    assert res_5m.provenance["provider"] == "PaytmMoney"
    assert res_5m.provenance["fallback_used"] is False
    assert res_15m.provenance["provider"] == "YahooFinance (Fallback)"
    assert res_15m.provenance["fallback_used"] is True
    # Registry preserves both intervals independently!
    assert paytm.ohlcv_provenance_by_key[("TCS.NS", "5m")]["provider"] == "PaytmMoney"
    assert paytm.ohlcv_provenance_by_key[("TCS.NS", "15m")]["provider"] == "YahooFinance (Fallback)"


# ── Test 3: Concurrent same-symbol, same-interval requests ────────────────────


def test_3_concurrent_same_symbol_same_interval_isolated_request_provenance():
    paytm = PaytmMoneyProvider()
    yahoo = MagicMock()
    yahoo.get_ohlcv.return_value = [_bar("2026-12-01T11:55:00+05:30", close=202.0)]
    paytm.fallback = yahoo

    barrier = threading.Barrier(2)
    results = {}
    tl = threading.local()

    def _shared_fetch(symbol, interval="1d", period="3mo"):
        barrier.wait(timeout=5)
        if getattr(tl, "succeed", False):
            return [_bar("2026-12-01T11:55:00+05:30", close=101.0)], {
                "http_status": 200,
                "newest_candle_timestamp": "2026-12-01T11:55:00+05:30",
            }
        return [], {"error": "simulated_timeout", "http_status": 504}

    def _run(tag: str, succeed: bool):
        tl.succeed = succeed
        results[tag] = paytm.get_ohlcv("INFY.NS", interval="5m", period="5d")

    with patch.object(paytm, "_fetch_paytm_historical_ohlcv", side_effect=_shared_fetch):
        t1 = threading.Thread(target=_run, args=("paytm_ok", True))
        t2 = threading.Thread(target=_run, args=("fallback_ok", False))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

    r_ok = results["paytm_ok"]
    r_fb = results["fallback_ok"]
    assert r_ok.provenance["request_id"] != r_fb.provenance["request_id"]
    assert r_ok.provenance["provider"] == "PaytmMoney"
    assert r_ok.provenance["fallback_used"] is False
    assert r_fb.provenance["provider"] == "YahooFinance (Fallback)"
    assert r_fb.provenance["fallback_used"] is True


# ── Test 4: Failed request isolation ──────────────────────────────────────────


def test_4_failed_request_after_success_cannot_reuse_prior_provenance():
    paytm = PaytmMoneyProvider()
    yahoo = MagicMock()
    paytm.fallback = yahoo

    with patch.object(
        paytm,
        "_fetch_paytm_historical_ohlcv",
        return_value=([_bar("2026-12-01T11:55:00+05:30")], {"http_status": 200, "newest_candle_timestamp": "2026-12-01T11:55:00+05:30"}),
    ):
        ok_res = paytm.get_ohlcv("SBIN.NS", interval="5m", period="5d")
    assert ok_res.provenance["candle_count"] == 1

    yahoo.get_ohlcv.return_value = []
    with patch.object(paytm, "_fetch_paytm_historical_ohlcv", return_value=([], {"error": "network_down"})):
        fail_res = paytm.get_ohlcv("SBIN.NS", interval="5m", period="5d")

    assert len(fail_res) == 0
    assert fail_res.provenance["candle_count"] == 0
    assert fail_res.provenance["newest_candle_timestamp"] is None
    assert fail_res.provenance["candle_timestamp_type"] is None
    assert paytm.ohlcv_provenance_by_key[("SBIN.NS", "5m")]["newest_candle_timestamp"] is None


# ── Test 5: Provider fallback isolation ───────────────────────────────────────


def test_5_paytm_failure_then_yahoo_success_identifies_yahoo():
    paytm = PaytmMoneyProvider()
    yahoo = MagicMock()
    yahoo.get_ohlcv.return_value = [_bar("2026-12-01T11:55:00+05:30")]
    paytm.fallback = yahoo

    with patch.object(paytm, "_fetch_paytm_historical_ohlcv", return_value=([], {"error": "429_rate_limit", "http_status": 429})):
        res = paytm.get_ohlcv("HDFCBANK.NS", interval="5m", period="5d")

    assert len(res) == 1
    assert res.provenance["provider"] == "YahooFinance (Fallback)"
    assert res.provenance["fallback_used"] is True
    # A bare fallback list does not establish Yahoo candle timestamp semantics.
    assert res.provenance["candle_timestamp_type"] is None


# ── Test 6: Canonical symbol isolation (.NS vs .BO) ───────────────────────────


def test_6_canonical_ns_and_bo_remain_distinct():
    paytm = PaytmMoneyProvider()
    yahoo = MagicMock()
    yahoo.get_ohlcv.return_value = [_bar("2026-12-01T11:50:00+05:30")]
    paytm.fallback = yahoo
    mgr = MarketDataManager(yahoo_provider=yahoo, paytm_provider=paytm, config=SimpleNamespace(market_provider="paytm"))

    with patch.object(
        paytm,
        "_fetch_paytm_historical_ohlcv",
        return_value=([_bar("2026-12-01T11:55:00+05:30")], {"http_status": 200, "newest_candle_timestamp": "2026-12-01T11:55:00+05:30"}),
    ):
        ns_res = mgr.get_intraday("RELIANCE.NS", interval="5m", period="5d")
        bo_res = mgr.get_intraday("RELIANCE.BO", interval="5m", period="5d")

    assert ns_res.provenance["canonical_symbol"] == "RELIANCE.NS"
    assert ns_res.provenance["provider"] == "PaytmMoney"
    assert bo_res.provenance["canonical_symbol"] == "RELIANCE.BO"
    assert bo_res.provenance["provider"] == "YahooFinance"
    assert mgr.ohlcv_provenance_by_key[("RELIANCE.NS", "5m")]["provider"] == "PaytmMoney"
    assert mgr.ohlcv_provenance_by_key[("RELIANCE.BO", "5m")]["provider"] == "YahooFinance"


# ── Test 8: Scanner propagation to processed_results & copied elite_picks ───


def test_8_scanner_propagation_to_processed_and_elite_picks():
    svc = IntradayScannerService()
    r_nse = SimpleNamespace(
        symbol="AXISBANK.NS",
        signal=SimpleNamespace(value="BUY"),
        score=85.0,
        confidence=88.0,
        trend_direction="BULL",
        price=1200.0,
        entry=1200.0,
        sl=1180.0,
        target_1=1250.0,
        target_2=1280.0,
        risk_reward=2.5,
        adx_value=28.0,
        ohlcv_intra=ProvenanceOHLCVList(
            [_bar("2026-12-01T11:55:00+05:30")],
            provenance={
                "request_id": "req-axis-5m",
                "symbol": "AXISBANK.NS",
                "canonical_symbol": "AXISBANK.NS",
                "interval": "5m",
                "provider": "YahooFinance (Fallback)",
                "fallback_used": True,
                "candle_timestamp_type": "open",
                "newest_candle_timestamp": "2026-12-01T11:55:00+05:30",
            },
        ),
        reasons=[],
    )
    mock_scanner = MagicMock()
    mock_scanner.scan_market.return_value = [r_nse]
    mock_scanner.last_scan_stats = {"no_data": 0, "errors": 0}

    mock_manager = MagicMock()
    mock_manager.is_connected.return_value = True
    mock_manager.paytm = MagicMock()
    mock_manager.paytm.is_connected.return_value = True
    mock_manager.paytm.last_ohlcv_status = {}
    mock_manager.last_ohlcv_status = {}
    mock_manager.ohlcv_provenance_by_key = {}
    mock_manager.yahoo = None
    mock_manager.get_history.return_value = []
    mock_manager.get_quote.return_value = {}
    mock_manager.get_live_price.return_value = 1200.0
    mock_manager.get_live_quote.return_value = {"volume": 100000}

    with (
        patch("application.intraday_scanner_service.ScannerEngine", return_value=mock_scanner),
        patch("market.market_data_manager.MarketDataManager", return_value=mock_manager),
        patch.object(svc, "config", SimpleNamespace(market_provider="paytm"), create=True),
        patch("application.intraday_scanner_service.get_fno_symbols", return_value=[{"symbol": "AXISBANK.NS", "sector": "Banking"}]),
        patch.object(svc.fno_filter, "validate_for_fno", return_value=(True, "OK")),
        patch("core.elite_selection_engine.EliteSelectionEngine.evaluate", side_effect=lambda d: dict(d)),
        patch("core.precision_entry_engine.PrecisionEntryEngine.evaluate", side_effect=lambda d: dict(d)),
        patch.object(svc.validation_engine, "validate_all_modules", return_value=None),
        patch.object(svc.execution_center, "validate_request", return_value=None),
        patch.object(svc.execution_center, "perform_risk_check", return_value=None),
        patch.object(svc.execution_center, "perform_validation_check", return_value=None),
        patch.object(svc.intraday_engine, "evaluate", return_value={"signal": "BUY", "score": 85.0, "confidence": 88.0, "entry": 1200.0, "sl": 1180.0, "t1": 1250.0, "t2": 1280.0}),
        patch.object(svc.pipeline, "run", return_value={"status": "APPROVED", "calibrated_confidence": 88.0, "recommended_entry": 1200.0, "stop_loss": 1180.0, "target_1": 1250.0, "target_2": 1280.0, "risk_reward": 2.5}),
    ):
        elite_res = svc.execute_intraday_scan(timeframe="5m", index="All", exchange="NSE")

    assert len(elite_res) == 1
    assert len(svc.last_full_results) == 1
    for item in (elite_res[0], svc.last_full_results[0]):
        assert item["provider"] == "YahooFinance (Fallback)"
        assert item["timeframe"] == "5m"
        assert item["candle_timestamp"] == "2026-12-01T11:55:00+05:30"
        assert item["candle_timestamp_type"] == "open"


# ── Test 9: Existing freshness guard rules unchanged ──────────────────────────


def test_9_existing_freshness_guard_thresholds_unchanged():
    now_ist = dt_mod.datetime(2026, 12, 1, 12, 15, 0, tzinfo=IST)
    with patch.object(api_main, "_evaluate_market_data_freshness", return_value={"freshness": "FRESH", "detail": "ok"}):
        # 5m open @ 11:55 -> complete @ 12:00 -> age = 900s (inclusive) -> eligible
        r5_ok = api_main._evaluate_alert_freshness_policy(
            "intraday",
            {"timeframe": "5m", "candle_timestamp_type": "open"},
            "2026-12-01T11:55:00+05:30",
            market_status="OPEN",
            now_ist=now_ist,
        )
        # 5m open @ 11:54 -> complete @ 11:59 -> age = 960s > 900s -> suppressed
        r5_stale = api_main._evaluate_alert_freshness_policy(
            "intraday",
            {"timeframe": "5m", "candle_timestamp_type": "open"},
            "2026-12-01T11:54:00+05:30",
            market_status="OPEN",
            now_ist=now_ist,
        )
        # 15m open @ 11:30 -> complete @ 11:45 -> age = 1800s (inclusive) -> eligible
        r15_ok = api_main._evaluate_alert_freshness_policy(
            "intraday",
            {"timeframe": "15m", "candle_timestamp_type": "open"},
            "2026-12-01T11:30:00+05:30",
            market_status="OPEN",
            now_ist=now_ist,
        )
        # Angel One (no candle_timestamp_type) -> fail-closed
        r_angel = api_main._evaluate_alert_freshness_policy(
            "intraday",
            {"timeframe": "5m", "provider": "AngelOne"},
            "2026-12-01T12:05:00+05:30",
            market_status="OPEN",
            now_ist=now_ist,
        )
    assert r5_ok["eligible"] is True
    assert r5_stale["eligible"] is False
    assert r15_ok["eligible"] is True
    assert r_angel["eligible"] is False

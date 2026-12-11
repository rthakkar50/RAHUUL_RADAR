"""
Unit tests for IntradayScannerService.execute_intraday_scan(symbols=...)
controlled <=5-symbol F&O subset validation. Zero real API calls.
"""
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from application.intraday_scanner_service import IntradayScannerService
from market.data_provider import OHLCV
from core.models import ScanResult
from ranking.scoring_rules import SignalStrength


def _make_mock_manager():
    mgr = MagicMock()
    mgr.market_provider = "angel"
    mgr.is_connected.return_value = True
    mgr.connect.return_value = True
    mgr.yahoo = None
    mgr.paytm = None
    mgr.last_ohlcv_status = {}
    mgr.ohlcv_provenance_by_key = {}
    mgr.pre_cache.return_value = True
    # Return sufficient 5m candles for ^NSEI market trend check
    bars = [
        OHLCV(
            timestamp=datetime(2026, 12, 10, 9, 15),
            open=100.0,
            high=102.0,
            low=99.0,
            close=101.0 + i * 0.1,
            volume=1000,
        )
        for i in range(25)
    ]
    mgr.get_history.return_value = bars
    mgr.get_ohlcv.return_value = bars
    return mgr


def test_default_universe_unchanged_when_symbols_none():
    svc = IntradayScannerService(market_data_manager=_make_mock_manager())
    captured_stocks = []

    def fake_scan_market(stock_list, mode="INTRADAY", progress_callback=None):
        captured_stocks.extend(stock_list)
        return []

    with patch("scanner.scanner_engine.ScannerEngine.scan_market", side_effect=fake_scan_market):
        res = svc.execute_intraday_scan(timeframe="5m")

    assert len(captured_stocks) > 50  # Full F&O universe (~218 symbols)
    assert res.payload["total_universe"] == len(captured_stocks)


def test_five_symbol_subset_works_and_normalizes():
    svc = IntradayScannerService(market_data_manager=_make_mock_manager())
    captured_stocks = []

    def fake_scan_market(stock_list, mode="INTRADAY", progress_callback=None):
        captured_stocks.extend(stock_list)
        return []

    with patch("scanner.scanner_engine.ScannerEngine.scan_market", side_effect=fake_scan_market):
        res = svc.execute_intraday_scan(
            timeframe="5m",
            symbols=["ICICIBANK", "hdfcbank.ns", "NSE:INFY", "SBIN", "AXISBANK"],
        )

    assert [s.symbol for s in captured_stocks] == [
        "ICICIBANK.NS",
        "HDFCBANK.NS",
        "INFY.NS",
        "SBIN.NS",
        "AXISBANK.NS",
    ]
    assert all(s.is_fno is True for s in captured_stocks)
    assert res.payload["total_universe"] == 5


def test_more_than_five_symbols_rejected():
    svc = IntradayScannerService(market_data_manager=_make_mock_manager())
    with pytest.raises(ValueError, match="at most 5 symbols"):
        svc.execute_intraday_scan(
            timeframe="5m",
            symbols=["ICICIBANK", "HDFCBANK", "INFY", "SBIN", "AXISBANK", "RELIANCE"],
        )


def test_symbols_outside_fno_universe_rejected():
    svc = IntradayScannerService(market_data_manager=_make_mock_manager())
    with pytest.raises(ValueError, match="outside configured F&O universe"):
        svc.execute_intraday_scan(timeframe="5m", symbols=["NOT_A_REAL_FNO_STOCK"])

    with pytest.raises(ValueError, match="outside the NSE F&O universe"):
        svc.execute_intraday_scan(timeframe="5m", symbols=["RELIANCE.BO"])


def test_duplicate_symbols_removed_preserving_order():
    svc = IntradayScannerService(market_data_manager=_make_mock_manager())
    captured_stocks = []

    def fake_scan_market(stock_list, mode="INTRADAY", progress_callback=None):
        captured_stocks.extend(stock_list)
        return []

    with patch("scanner.scanner_engine.ScannerEngine.scan_market", side_effect=fake_scan_market):
        res = svc.execute_intraday_scan(
            timeframe="5m",
            symbols=["ICICIBANK", "icicibank.ns", "NSE:ICICIBANK", "INFY"],
        )

    assert [s.symbol for s in captured_stocks] == ["ICICIBANK.NS", "INFY.NS"]
    assert res.payload["total_universe"] == 2


def test_existing_scoring_and_classification_preserved():
    svc = IntradayScannerService(market_data_manager=_make_mock_manager())

    fake_result = ScanResult(
        symbol="ICICIBANK.NS",
        company_name="ICICIBANK.NS",
        sector="Banking",
        trend_direction="BULL",
        trend_score=80.0,
        momentum_score=75.0,
        structure_score=70.0,
        volume_score=65.0,
        volatility_score=50.0,
        relative_strength_score=60.0,
        risk_score=70.0,
        mtf_score=10.0,
        total_score=78.0,
        price=1660.0,
        volume=100000.0,
        signal=SignalStrength.BUY,
        timestamp=datetime(2026, 12, 10, 15, 25),
        status="OK",
    )

    with patch("scanner.scanner_engine.ScannerEngine.scan_market", return_value=[fake_result]):
        res = svc.execute_intraday_scan(timeframe="5m", symbols=["ICICIBANK"])

    assert res.payload["total_universe"] == 1
    assert res.payload["total_scanned"] == 1
    assert res.payload["wait_count"] + res.payload["filter_rejected_count"] + len(res) == 1
    assert "ICICIBANK.NS" in res.payload["symbol_dispositions"]

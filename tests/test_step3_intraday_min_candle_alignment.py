from types import SimpleNamespace
from unittest.mock import MagicMock

from application.intraday_scanner_service import IntradayScannerService
from market.yahoo_provider import MIN_CANDLES_INTRADAY


def _make_candles(count: int, bullish: bool = True):
    candles = []
    for i in range(count):
        base = 100.0 + i if bullish else 200.0 - i
        candles.append(
            SimpleNamespace(
                high=base + 1.0,
                low=base - 1.0,
                close=base + (0.8 if bullish else -0.8),
                volume=1000 + i * 10,
            )
        )
    return candles


def _make_service() -> IntradayScannerService:
    return IntradayScannerService.__new__(IntradayScannerService)


def test_single_source_of_truth_constant():
    assert MIN_CANDLES_INTRADAY == 20


def test_10_candles_rejected_returns_neutral():
    svc = _make_service()
    mgr = MagicMock()
    mgr.get_history.return_value = _make_candles(10, bullish=True)
    assert svc._get_market_trend(mgr) == "NEUTRAL"


def test_19_candles_rejected_returns_neutral():
    svc = _make_service()
    mgr = MagicMock()
    mgr.get_history.return_value = _make_candles(19, bullish=True)
    assert svc._get_market_trend(mgr) == "NEUTRAL"


def test_20_candles_accepted():
    svc = _make_service()
    mgr = MagicMock()
    mgr.get_history.return_value = _make_candles(20, bullish=True)
    assert svc._get_market_trend(mgr) == "BULLISH"

    mgr.get_history.return_value = _make_candles(20, bullish=False)
    assert svc._get_market_trend(mgr) == "BEARISH"


def test_21_candles_accepted():
    svc = _make_service()
    mgr = MagicMock()
    mgr.get_history.return_value = _make_candles(21, bullish=True)
    assert svc._get_market_trend(mgr) == "BULLISH"


def test_empty_none_and_error_handling_returns_neutral():
    svc = _make_service()
    mgr = MagicMock()

    mgr.get_history.return_value = []
    assert svc._get_market_trend(mgr) == "NEUTRAL"

    mgr.get_history.return_value = None
    assert svc._get_market_trend(mgr) == "NEUTRAL"

    mgr.get_history.side_effect = RuntimeError("provider timeout")
    assert svc._get_market_trend(mgr) == "NEUTRAL"

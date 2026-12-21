import os
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from application.intraday_scanner_service import IntradayScannerService
from market.data_provider import OHLCV


def _sample_candles(n: int = 40, base_price: float = 150.0):
    now = datetime(2026, 12, 21, 10, 0, 0)
    return [
        OHLCV(
            timestamp=now + timedelta(minutes=5 * i),
            open=base_price,
            high=base_price + 2.0,
            low=base_price - 1.0,
            close=base_price + 1.0,
            volume=250000,
        )
        for i in range(n)
    ]


def _make_scan_result(symbol: str, signal: str, adjusted_score: float, confidence: float):
    candles = _sample_candles()
    return SimpleNamespace(
        symbol=symbol,
        signal=SimpleNamespace(value=signal),
        adjusted_score=adjusted_score,
        total_score=adjusted_score,
        confidence=confidence,
        price=151.0,
        volume=250000.0,
        sector="IT",
        trend_direction="BULLISH" if "BUY" in signal else "BEARISH",
        trend_score=80.0,
        momentum_score=75.0,
        structure_score=75.0,
        volume_score=80.0,
        risk_score=75.0,
        relative_strength_score=70.0,
        adx_value=28.0,
        avwap_status="Above",
        mtf_data=None,
        oi_change_pct=5.0,
        pcr=1.1,
        max_pain=150.0,
        total_oi=100000,
        fno_bias="BULLISH" if "BUY" in signal else "BEARISH",
        ohlcv_5m=candles,
        ohlcv_15m=candles,
        ohlcv_1h=candles,
        ohlcv_1d=candles,
    )


def _mock_manager():
    candles = _sample_candles()
    mgr = MagicMock()
    mgr.last_ohlcv_status = {}
    mgr.last_scan_cache_hits = 4
    mgr.last_scan_successful_downloads = 0
    mgr.is_connected.return_value = True
    mgr.get_intraday.return_value = candles
    mgr.get_historical.return_value = candles
    mgr.get_history.return_value = candles
    mgr.get_live_price.return_value = 151.0
    mgr.get_live_quote.return_value = {"volume": 250000}
    return mgr


def test_mixed_htf_promotes_high_score_buy_and_sell_to_watch_and_keeps_low_or_other_wait():
    svc = IntradayScannerService()
    svc.intraday_engine = MagicMock()

    def _fake_ie(symbol, **kwargs):
        if symbol == "OTHERWAIT.NS":
            return {"status": "WAIT", "signal": "WAIT", "reason": "Low Volume / Liquidity"}
        return {"status": "WAIT", "signal": "WAIT", "reason": "Weak Trend (Mixed HTF)"}

    svc.intraday_engine.evaluate.side_effect = _fake_ie

    raw_results = [
        _make_scan_result("HIGHBUY.NS", "BUY", adjusted_score=78, confidence=75.0),
        _make_scan_result("HIGHSELL.NS", "SELL", adjusted_score=22, confidence=75.0),
        _make_scan_result("LOWBUY.NS", "BUY", adjusted_score=55, confidence=55.0),
        _make_scan_result("OTHERWAIT.NS", "BUY", adjusted_score=85, confidence=85.0),
    ]

    mock_pipeline_res = {
        "status": "APPROVED",
        "calibrated_confidence": 75.0,
        "recommended_entry": 151.0,
        "stop_loss": 148.0,
        "target_1": 157.0,
        "target_2": 160.0,
        "risk_reward": 2.0,
        "entry_score": 85.0,
        "exit_action": "HOLD",
        "report": {"status": "APPROVED"},
    }

    with (
        patch("market.market_data_manager.MarketDataManager", return_value=_mock_manager()),
        patch("scanner.scanner_engine.ScannerEngine.scan_market", return_value=raw_results),
        patch.object(svc.pipeline, "run", return_value=mock_pipeline_res),
    ):
        res = svc.execute_intraday_scan(timeframe="5m", index="All", exchange="NSE")

    picks_by_sym = {p["Symbol"]: p for p in res}
    assert set(picks_by_sym.keys()) == {"HIGHBUY.NS", "HIGHSELL.NS"}
    assert picks_by_sym["HIGHBUY.NS"]["Signal"] == "WATCH"
    assert picks_by_sym["HIGHSELL.NS"]["Signal"] == "WATCH"
    assert "[Mixed HTF (15m/1h)]" in picks_by_sym["HIGHBUY.NS"]["Reason Selected"]
    assert "[Mixed HTF (15m/1h)]" in picks_by_sym["HIGHSELL.NS"]["Reason Selected"]
    assert res.payload["buy_count"] == 0
    assert res.payload["sell_count"] == 0
    assert res.payload["watch_count"] == 2

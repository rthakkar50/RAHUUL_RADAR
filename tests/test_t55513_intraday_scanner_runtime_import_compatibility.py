import datetime as dt_mod
import os
import subprocess
import sys
import textwrap
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import application.intraday_scanner_service as iss_mod
from application.intraday_scanner_service import IntradayScannerService
from market.data_provider import OHLCV


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _bar(close: float = 100.0) -> OHLCV:
    return OHLCV(
        timestamp=dt_mod.datetime(2026, 12, 1, 11, 55, 0),
        open=close - 1,
        high=close + 1,
        low=close - 2,
        close=close,
        volume=1000,
    )


def _run_isolated_import_script(script: str) -> None:
    """Run an import-compatibility scenario in an isolated child process."""
    env = dict(os.environ)
    env["PYTHONPATH"] = _REPO_ROOT + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        cwd=_REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, (
        f"Subprocess failed with exit code {proc.returncode}\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )


# ── Test 1: Missing MIN_CANDLES_INTRADAY (isolated subprocess) ────────────────


def test_1_missing_min_candles_intraday_resolves_to_20():
    _run_isolated_import_script(
        """
        import sys, types
        from unittest.mock import MagicMock
        import market

        yahoo_stub = types.ModuleType("market.yahoo_provider")
        yahoo_stub.YahooFinanceProvider = MagicMock
        sys.modules["market.yahoo_provider"] = yahoo_stub
        market.yahoo_provider = yahoo_stub

        import application.intraday_scanner_service as iss
        assert iss.MIN_CANDLES_INTRADAY == 20
        assert iss._resolve_min_candles_intraday() == 20
        """
    )


# ── Test 2: Existing MIN_CANDLES_INTRADAY respected (isolated subprocess) ─────


def test_2_existing_positive_min_candles_intraday_respected():
    _run_isolated_import_script(
        """
        import sys, types
        from unittest.mock import MagicMock
        import market

        yahoo_stub = types.ModuleType("market.yahoo_provider")
        yahoo_stub.YahooFinanceProvider = MagicMock
        yahoo_stub.MIN_CANDLES_INTRADAY = 35
        sys.modules["market.yahoo_provider"] = yahoo_stub
        market.yahoo_provider = yahoo_stub

        import application.intraday_scanner_service as iss
        assert iss.MIN_CANDLES_INTRADAY == 35
        assert iss._resolve_min_candles_intraday() == 35
        """
    )


# ── Test 3: Invalid threshold rejected explicitly ─────────────────────────────


@pytest.mark.parametrize("bad_val", [None, 0, -5, True, "20"])
def test_3_invalid_min_candles_intraday_rejected(monkeypatch, bad_val):
    monkeypatch.setattr(iss_mod._yahoo_provider_mod, "MIN_CANDLES_INTRADAY", bad_val, raising=False)
    with pytest.raises(ValueError, match="Invalid MIN_CANDLES_INTRADAY"):
        iss_mod._resolve_min_candles_intraday()


# ── Test 4: Missing optional universe helpers (isolated subprocess) ───────────


def test_4_missing_optional_universe_helpers_imports_cleanly():
    _run_isolated_import_script(
        """
        import sys, types
        import market

        univ_stub = types.ModuleType("market.universe")
        univ_stub.get_all_symbols = lambda: [{"symbol": "RELIANCE.NS", "sector": "Energy"}]
        univ_stub.get_fno_symbols = lambda: [{"symbol": "RELIANCE.NS", "sector": "Energy"}]
        sys.modules["market.universe"] = univ_stub
        market.universe = univ_stub

        import application.intraday_scanner_service as iss
        assert iss.get_nifty50_symbols is None
        assert iss.get_nifty_bank_symbols is None
        assert iss.get_bse_symbols is None
        assert callable(iss.get_all_symbols)
        assert callable(iss.get_fno_symbols)
        """
    )


# ── Test 5: Default All / NSE workflow without optional helpers ───────────────


def test_5_default_all_nse_workflow_works_without_optional_helpers(monkeypatch):
    monkeypatch.setattr(iss_mod, "get_nifty50_symbols", None)
    monkeypatch.setattr(iss_mod, "get_nifty_bank_symbols", None)
    monkeypatch.setattr(iss_mod, "get_bse_symbols", None)
    monkeypatch.delattr(iss_mod._universe_mod, "get_nifty50_symbols", raising=False)
    monkeypatch.delattr(iss_mod._universe_mod, "get_nifty_bank_symbols", raising=False)
    monkeypatch.delattr(iss_mod._universe_mod, "get_bse_symbols", raising=False)

    svc = IntradayScannerService()
    mock_scanner = MagicMock()
    mock_scanner.scan_market.return_value = []
    mock_scanner.last_scan_stats = {"no_data": 0, "errors": 0}
    mock_manager = MagicMock()
    mock_manager.is_connected.return_value = True
    mock_manager.last_ohlcv_status = {}
    mock_manager.ohlcv_provenance_by_key = {}
    mock_manager.yahoo = None

    with (
        patch.object(iss_mod, "ScannerEngine", return_value=mock_scanner),
        patch("market.market_data_manager.MarketDataManager", return_value=mock_manager),
        patch.object(iss_mod, "get_fno_symbols", return_value=[{"symbol": "RELIANCE.NS", "sector": "Energy"}]),
    ):
        res = svc.execute_intraday_scan(timeframe="5m", index="All", exchange="NSE")

    assert isinstance(res, list)
    mock_scanner.scan_market.assert_called_once()


# ── Tests 6, 7, 8: Nifty 50, Nifty Bank, BSE unavailable ─────────────────────


@pytest.mark.parametrize(
    "exchange,index,attr_name",
    [
        ("NSE", "Nifty 50", "get_nifty50_symbols"),
        ("NSE", "Nifty Bank", "get_nifty_bank_symbols"),
        ("BSE", "All", "get_bse_symbols"),
    ],
)
def test_6_7_8_unavailable_optional_universe_raises_explicit_error(monkeypatch, exchange, index, attr_name):
    monkeypatch.setattr(iss_mod, attr_name, None)
    monkeypatch.delattr(iss_mod._universe_mod, attr_name, raising=False)
    svc = IntradayScannerService()
    with pytest.raises(ValueError, match="Unsupported universe"):
        svc.execute_intraday_scan(timeframe="5m", index=index, exchange=exchange)


# ── Test 9: Optional helpers available preserve local functionality ───────────


def test_9_optional_helpers_available_preserve_routes(monkeypatch):
    svc = IntradayScannerService()
    mock_scanner = MagicMock()
    mock_scanner.scan_market.return_value = []
    mock_scanner.last_scan_stats = {"no_data": 0, "errors": 0}
    mock_manager = MagicMock()
    mock_manager.is_connected.return_value = True
    mock_manager.last_ohlcv_status = {}
    mock_manager.ohlcv_provenance_by_key = {}
    mock_manager.yahoo = None

    with (
        patch.object(iss_mod, "ScannerEngine", return_value=mock_scanner),
        patch("market.market_data_manager.MarketDataManager", return_value=mock_manager),
        patch.object(iss_mod, "get_nifty50_symbols", return_value=[{"symbol": "TCS.NS", "sector": "IT"}]),
        patch.object(iss_mod, "get_nifty_bank_symbols", return_value=[{"symbol": "HDFCBANK.NS", "sector": "Banking"}]),
        patch.object(iss_mod, "get_bse_symbols", return_value=["500325.BO"]),
        patch.object(iss_mod, "get_fno_symbols", return_value=[{"symbol": "TCS.NS", "sector": "IT"}]),
    ):
        svc.execute_intraday_scan(timeframe="5m", index="Nifty 50", exchange="NSE")
        svc.execute_intraday_scan(timeframe="5m", index="Nifty Bank", exchange="NSE")
        svc.execute_intraday_scan(timeframe="5m", index="All", exchange="BSE")

    assert mock_scanner.scan_market.call_count == 3


# ── Test 10: Genuine required YahooFinanceProvider import failure visible ─────


def test_10_genuine_yahoo_provider_import_failure_not_hidden():
    _run_isolated_import_script(
        """
        import sys, types
        import market

        broken_yahoo = types.ModuleType("market.yahoo_provider")
        sys.modules["market.yahoo_provider"] = broken_yahoo
        market.yahoo_provider = broken_yahoo

        try:
            import application.intraday_scanner_service  # noqa: F401
        except ImportError:
            pass
        else:
            raise AssertionError("Expected ImportError when YahooFinanceProvider is missing")
        """
    )


# ── Test 11: Required universe helper failure visible ─────────────────────────


def test_11_required_universe_helper_failure_not_hidden():
    _run_isolated_import_script(
        """
        import sys, types
        import market

        broken_univ = types.ModuleType("market.universe")
        broken_univ.get_all_symbols = lambda: []
        sys.modules["market.universe"] = broken_univ
        market.universe = broken_univ

        try:
            import application.intraday_scanner_service  # noqa: F401
        except ImportError:
            pass
        else:
            raise AssertionError("Expected ImportError when get_fno_symbols is missing")
        """
    )


# ── Test 12: _get_market_trend minimum-candle threshold regression ────────────


def test_12_get_market_trend_respects_min_candles_threshold(monkeypatch):
    svc = IntradayScannerService()
    mgr = MagicMock()
    # 19 bars (< 20) -> NEUTRAL
    mgr.get_history.return_value = [_bar(100.0 + i) for i in range(19)]
    assert svc._get_market_trend(mgr) == "NEUTRAL"
    # 20 bars (>= 20, rising) -> BULLISH
    mgr.get_history.return_value = [_bar(100.0 + i) for i in range(20)]
    assert svc._get_market_trend(mgr) == "BULLISH"


# ── Test 13: Scanner metadata preservation intact ─────────────────────────────


def test_13_scanner_metadata_preservation_intact():
    from market.paytm_provider import ProvenanceOHLCVList

    svc = IntradayScannerService()
    r = SimpleNamespace(
        symbol="SBIN.NS",
        signal=SimpleNamespace(value="BUY"),
        score=86.0,
        confidence=88.0,
        trend_direction="BULL",
        price=800.0,
        entry=800.0,
        sl=785.0,
        target_1=830.0,
        target_2=850.0,
        risk_reward=2.0,
        adx_value=28.0,
        ohlcv_intra=ProvenanceOHLCVList(
            [_bar(800.0)],
            provenance={
                "request_id": "req-t55513",
                "symbol": "SBIN.NS",
                "canonical_symbol": "SBIN.NS",
                "interval": "5m",
                "provider": "PaytmMoney",
                "fallback_used": False,
                "candle_timestamp_type": "open",
                "newest_candle_timestamp": "2026-12-01T11:55:00+05:30",
            },
        ),
        reasons=[],
    )
    mock_scanner = MagicMock()
    mock_scanner.scan_market.return_value = [r]
    mock_scanner.last_scan_stats = {"no_data": 0, "errors": 0}
    mock_manager = MagicMock()
    mock_manager.is_connected.return_value = True
    mock_manager.last_ohlcv_status = {}
    mock_manager.ohlcv_provenance_by_key = {}
    mock_manager.yahoo = None
    mock_manager.get_history.return_value = []
    mock_manager.get_quote.return_value = {}
    mock_manager.get_live_price.return_value = 800.0
    mock_manager.get_live_quote.return_value = {"volume": 100000}

    with (
        patch.object(iss_mod, "ScannerEngine", return_value=mock_scanner),
        patch("market.market_data_manager.MarketDataManager", return_value=mock_manager),
        patch.object(svc, "config", SimpleNamespace(market_provider="paytm"), create=True),
        patch.object(iss_mod, "get_fno_symbols", return_value=[{"symbol": "SBIN.NS", "sector": "Banking"}]),
        patch.object(svc.fno_filter, "validate_for_fno", return_value=(True, "OK")),
        patch("core.elite_selection_engine.EliteSelectionEngine.evaluate", side_effect=lambda d: dict(d)),
        patch("core.precision_entry_engine.PrecisionEntryEngine.evaluate", side_effect=lambda d: dict(d)),
        patch.object(svc.validation_engine, "validate_all_modules", return_value=None),
        patch.object(svc.execution_center, "validate_request", return_value=None),
        patch.object(svc.execution_center, "perform_risk_check", return_value=None),
        patch.object(svc.execution_center, "perform_validation_check", return_value=None),
        patch.object(svc.intraday_engine, "evaluate", return_value={"signal": "BUY", "score": 86.0, "confidence": 88.0, "entry": 800.0, "sl": 785.0, "t1": 830.0, "t2": 850.0}),
        patch.object(svc.pipeline, "run", return_value={"status": "APPROVED", "calibrated_confidence": 88.0, "recommended_entry": 800.0, "stop_loss": 785.0, "target_1": 830.0, "target_2": 850.0, "risk_reward": 2.0}),
    ):
        elite_res = svc.execute_intraday_scan(timeframe="5m", index="All", exchange="NSE")

    assert len(elite_res) == 1
    assert elite_res[0]["provider"] == "PaytmMoney"
    assert elite_res[0]["candle_timestamp_type"] == "open"
    assert svc.last_full_results[0]["provider"] == "PaytmMoney"


# ── Test 14: Import side-effect safety (isolated subprocess) ──────────────────


def test_14_import_has_no_scan_or_telegram_side_effects():
    _run_isolated_import_script(
        """
        import importlib
        from unittest.mock import patch
        import application.intraday_scanner_service as iss
        from market.stream_manager import MarketBroadcaster

        with (
            patch.object(iss.IntradayScannerService, "execute_intraday_scan") as m_scan,
            patch.object(MarketBroadcaster, "publish_alert_event") as m_pub,
        ):
            importlib.reload(iss)
        m_scan.assert_not_called()
        m_pub.assert_not_called()
        """
    )

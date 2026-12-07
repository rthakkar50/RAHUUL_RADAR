from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from application.swing_scanner_service import SwingScannerService


def _make_service() -> SwingScannerService:
    svc = SwingScannerService.__new__(SwingScannerService)
    svc.is_scanning = False
    svc.config = SimpleNamespace(swing_signal_mode="Balanced")
    svc.market_data_manager = None
    svc.data_manager = None
    svc.pipeline = MagicMock()
    svc.pipeline.run.return_value = {
        "decision": "WATCH",
        "is_valid": True,
        "reasons": [],
        "trade_levels": {},
    }
    svc.validation_engine = MagicMock()
    svc.validation_engine.validate_setup.return_value = SimpleNamespace(
        is_valid=True,
        rejection_reasons=[],
        warnings=[],
        summary="",
    )
    svc.engines = {
        "trend": MagicMock(),
        "momentum": MagicMock(),
        "structure": MagicMock(),
        "relative_strength": MagicMock(),
    }
    return svc


def _run_with_mocked_providers(
    *,
    exchange="NSE",
    universe=None,
    call_zero_arg=False,
    nifty200_data=None,
    fno_data=None,
    nifty50_data=None,
    nifty_bank_data=None,
    bse_data=None,
):
    svc = _make_service()
    captured = {"pre_cache": [], "scan": []}

    fake_mgr = MagicMock()
    fake_mgr.paytm = None
    fake_mgr.yahoo = None
    fake_mgr.get_ohlcv.return_value = []
    fake_mgr.get_active_provider.return_value = MagicMock()
    fake_mgr.get_provider_status.return_value = {"provider": "Mock", "connected": True}
    fake_mgr.pre_cache.side_effect = lambda syms, interval=None, period=None: captured["pre_cache"].append(
        (interval, period, list(syms))
    )

    class FakeScanner:
        last_scan_stats = {"no_data": 0, "errors": 0}

        def __init__(self, **kwargs):
            pass

        def scan_market(self, stock_list, mode="SWING", progress_callback=None):
            captured["scan"].append([s.symbol for s in stock_list])
            captured["stock_objects"] = list(stock_list)
            return [
                SimpleNamespace(
                    symbol=s.symbol,
                    signal="WATCH",
                    score=60.0,
                    confidence=60.0,
                    trend="NEUTRAL",
                    price=100.0,
                    entry=0.0,
                    stop_loss=0.0,
                    target1=0.0,
                    target2=0.0,
                    target3=0.0,
                    reasons=[],
                    indicators={},
                    volume=100000,
                    ohlcv_daily=[],
                    rs_rating=60.0,
                    atr=1.0,
                    atr_pct=1.0,
                    raw_score=60.0,
                    risk_reward="1:2.0",
                    execution_time_ms=10.0,
                )
                for s in stock_list
            ]

    n200 = nifty200_data if nifty200_data is not None else [{"symbol": "RELIANCE.NS", "sector": "ENERGY", "company_name": "Reliance"}]
    fno = fno_data if fno_data is not None else [{"symbol": "SBIN.NS", "sector": "BANK", "company_name": "SBI"}]
    n50 = nifty50_data if nifty50_data is not None else [{"symbol": "TCS.NS", "sector": "IT", "company_name": "TCS"}]
    nbank = nifty_bank_data if nifty_bank_data is not None else [{"symbol": "HDFCBANK.NS", "sector": "BANK", "company_name": "HDFC"}]
    bse = bse_data if bse_data is not None else ["BOM500325.BO"]

    with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=n200) as m_n200, \
         patch("application.swing_scanner_service.get_fno_symbols", return_value=fno) as m_fno, \
         patch("application.swing_scanner_service.get_nifty50_symbols", return_value=n50) as m_n50, \
         patch("application.swing_scanner_service.get_nifty_bank_symbols", return_value=nbank) as m_nbank, \
         patch("application.swing_scanner_service.get_bse_symbols", return_value=bse) as m_bse, \
         patch("application.swing_scanner_service.ScannerEngine", FakeScanner), \
         patch("application.swing_scanner_service.SectorEngine", MagicMock()), \
         patch("application.swing_scanner_service.ScoreEngine", MagicMock()):
        if call_zero_arg:
            svc.market_data_manager = fake_mgr
            res = svc.execute_swing_scan()
        else:
            res = svc.execute_swing_scan(market_data_manager=fake_mgr, exchange=exchange, universe=universe)

    return res, captured, {
        "n200": m_n200,
        "fno": m_fno,
        "n50": m_n50,
        "nbank": m_nbank,
        "bse": m_bse,
    }


def test_1_zero_arg_preserves_nifty200_default():
    res, captured, mocks = _run_with_mocked_providers(call_zero_arg=True)
    mocks["n200"].assert_called_once()
    assert captured["scan"] == [["RELIANCE.NS"]]
    assert res["total_universe"] == 1
    assert res["total_scanned"] == 1


def test_2_explicit_nifty200_selects_nifty200_provider():
    res, captured, mocks = _run_with_mocked_providers(universe="NIFTY 200")
    mocks["n200"].assert_called_once()
    assert captured["scan"] == [["RELIANCE.NS"]]
    assert res["total_universe"] == 1


def test_3_existing_exchange_bse_remains_intact():
    res, captured, mocks = _run_with_mocked_providers(exchange="BSE")
    mocks["bse"].assert_called_once()
    assert captured["scan"] == [["BOM500325.BO"]]
    assert res["total_universe"] == 1


def test_4_explicit_bse_and_nse_universes_route_correctly():
    _, cap_bse, m_bse = _run_with_mocked_providers(universe="BSE")
    m_bse["bse"].assert_called_once()
    assert cap_bse["scan"] == [["BOM500325.BO"]]

    _, cap_fno, m_fno = _run_with_mocked_providers(universe="F&O Stocks")
    m_fno["fno"].assert_called_once()
    assert cap_fno["scan"] == [["SBIN.NS"]]

    _, cap_n50, m_n50 = _run_with_mocked_providers(universe="Nifty 50")
    m_n50["n50"].assert_called_once()
    assert cap_n50["scan"] == [["TCS.NS"]]

    _, cap_nb, m_nb = _run_with_mocked_providers(universe="Nifty Bank")
    m_nb["nbank"].assert_called_once()
    assert cap_nb["scan"] == [["HDFCBANK.NS"]]


def test_5_explicit_universe_takes_precedence_over_exchange():
    _, cap_nse, m_nse = _run_with_mocked_providers(exchange="BSE", universe="NIFTY 200")
    m_nse["n200"].assert_called_once()
    m_nse["bse"].assert_not_called()
    assert cap_nse["scan"] == [["RELIANCE.NS"]]

    _, cap_bse, m_bse = _run_with_mocked_providers(exchange="NSE", universe="BSE")
    m_bse["bse"].assert_called_once()
    m_bse["n200"].assert_not_called()
    assert cap_bse["scan"] == [["BOM500325.BO"]]


@pytest.mark.parametrize("bad_universe", ["NIFTY 500", "UNKNOWN", "", "   ", 123])
def test_6_unsupported_universe_rejected_safely(bad_universe):
    svc = _make_service()
    with pytest.raises(ValueError):
        svc.execute_swing_scan(universe=bad_universe)


def test_7_8_9_10_dedup_first_occurrence_ns_bo_distinction_precache_and_counts():
    fno_dups = [
        {"symbol": "RELIANCE.NS", "sector": "ENERGY", "company_name": "Reliance First"},
        {"symbol": "RELIANCE.NS", "sector": "ENERGY", "company_name": "Reliance Dup"},
        {"symbol": "NSE:TCS.NS", "sector": "IT", "company_name": "TCS First"},
        {"symbol": "TCS.NS", "sector": "IT", "company_name": "TCS Dup"},
        {"symbol": "RELIANCE.BO", "sector": "ENERGY", "company_name": "Reliance BSE"},
    ]
    res, captured, mocks = _run_with_mocked_providers(universe="F&O Stocks", fno_data=fno_dups)
    mocks["fno"].assert_called_once()

    expected_syms = ["RELIANCE.NS", "NSE:TCS.NS", "RELIANCE.BO"]
    assert captured["scan"] == [expected_syms]
    assert captured["stock_objects"][0].company_name == "Reliance First"
    assert len(captured["pre_cache"]) == 2
    for _, _, syms in captured["pre_cache"]:
        assert syms == expected_syms

    assert res["total_universe"] == 3
    assert res["total_scanned"] == 3

from unittest.mock import MagicMock, patch

from application.swing_scanner_service import SwingScannerService
from data.stocks import Stock


def _make_stock(symbol: str, company: str = "Co", sector: str = "IT") -> Stock:
    return Stock(symbol=symbol, company_name=company, sector=sector, is_fno=True, is_nifty50=False)


def test_exact_duplicate_symbols():
    s1 = _make_stock("RELIANCE.NS", company="Reliance First")
    s2 = _make_stock("RELIANCE.NS", company="Reliance Second")
    s3 = _make_stock("INFY.NS", company="Infosys")
    res = SwingScannerService.deduplicate_stock_list([s1, s2, s3])
    assert res == [s1, s3]
    assert res[0].company_name == "Reliance First"


def test_case_and_whitespace_variations():
    s1 = _make_stock("tcs.ns", company="TCS First")
    s2 = _make_stock("  TCS.NS  ", company="TCS Second")
    s3 = _make_stock("Tcs.Ns", company="TCS Third")
    res = SwingScannerService.deduplicate_stock_list([s1, s2, s3])
    assert res == [s1]


def test_supported_exchange_prefixes():
    s1 = _make_stock("NSE:HDFCBANK.NS", company="HDFC First")
    s2 = _make_stock("hdfcbank.ns", company="HDFC Second")
    s3 = _make_stock("BSE:RELIANCE.BO", company="Reliance BSE First")
    s4 = _make_stock("reliance.bo", company="Reliance BSE Second")
    res = SwingScannerService.deduplicate_stock_list([s1, s2, s3, s4])
    assert res == [s1, s3]


def test_nse_and_bse_distinction_preserved():
    nse = _make_stock("RELIANCE.NS", company="Reliance NSE")
    bse = _make_stock("RELIANCE.BO", company="Reliance BSE")
    res = SwingScannerService.deduplicate_stock_list([nse, bse])
    assert res == [nse, bse]


def test_dict_and_stock_inputs_and_metadata_preserved():
    d1 = {"symbol": "  sbin.ns ", "sector": "BANK", "meta": 1}
    s_dup = _make_stock("SBIN.NS", company="SBI")
    d2 = {"symbol": "AXISBANK.NS", "sector": "BANK", "meta": 2}
    res = SwingScannerService.deduplicate_stock_list([d1, s_dup, d2])
    assert res == [d1, d2]
    assert res[0] is d1
    assert res[1] is d2


def test_empty_and_invalid_symbols_ignored():
    valid = _make_stock("WIPRO.NS")
    items = [
        _make_stock(""),
        _make_stock("   "),
        {"symbol": None},
        {"symbol": 12345},
        object(),
        valid,
    ]
    res = SwingScannerService.deduplicate_stock_list(items)
    assert res == [valid]


def test_first_occurrence_ordering_and_empty_input():
    assert SwingScannerService.deduplicate_stock_list([]) == []
    assert SwingScannerService.deduplicate_stock_list(None) == []

    a = _make_stock("ZOMATO.NS")
    b = _make_stock("AAVAS.NS")
    c = _make_stock("zomato.ns")
    d = _make_stock("MARUTI.NS")
    assert SwingScannerService.deduplicate_stock_list([a, b, c, d]) == [a, b, d]


def test_execute_swing_scan_deduplicates_before_scanning():
    svc = SwingScannerService.__new__(SwingScannerService)
    svc.is_scanning = False
    svc.market_data_manager = None
    svc.data_manager = None
    svc.engines = {
        "trend": MagicMock(),
        "momentum": MagicMock(),
        "structure": MagicMock(),
        "relative_strength": MagicMock(),
    }

    fake_mgr = MagicMock()
    fake_mgr.paytm = None
    fake_mgr.yahoo = None
    fake_mgr.get_active_provider.return_value = MagicMock()
    fake_mgr.get_provider_status.return_value = {"provider": "Mock", "connected": True}

    captured = {}

    class FakeScanner:
        last_scan_stats = {"no_data": 0, "errors": 0}

        def __init__(self, **kwargs):
            pass

        def scan_market(self, stock_list, mode="SWING", progress_callback=None):
            captured["symbols"] = [s.symbol for s in stock_list]
            return []

    universe = [
        {"symbol": "RELIANCE.NS", "sector": "ENERGY", "company_name": "Reliance"},
        {"symbol": "RELIANCE.NS", "sector": "ENERGY", "company_name": "Reliance Dup"},
        {"symbol": "NSE:TCS.NS", "sector": "IT", "company_name": "TCS"},
        {"symbol": "TCS.NS", "sector": "IT", "company_name": "TCS Dup"},
    ]

    with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=universe), \
         patch("application.swing_scanner_service.ScannerEngine", FakeScanner), \
         patch("application.swing_scanner_service.SectorEngine", MagicMock()), \
         patch("application.swing_scanner_service.ScoreEngine", MagicMock()):
        svc.execute_swing_scan(market_data_manager=fake_mgr)

    assert captured["symbols"] == ["RELIANCE.NS", "NSE:TCS.NS"]

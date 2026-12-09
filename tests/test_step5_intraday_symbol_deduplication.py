from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from application.intraday_scanner_service import FNOFilterEngine, IntradayScannerService
from data.stocks import Stock


def _make_stock(symbol: str, company: str = "Co", sector: str = "BANK") -> Stock:
    return Stock(symbol=symbol, company_name=company, sector=sector, is_fno=True, is_nifty50=False)


def _make_service() -> IntradayScannerService:
    svc = IntradayScannerService.__new__(IntradayScannerService)
    svc.is_scanning = False
    svc.config = SimpleNamespace(market_provider="yahoo", data_provider="yahoo")
    svc.market_data_manager = None
    svc.data_manager = None
    svc.last_results = []
    svc.last_full_results = []
    svc.last_health = None
    svc.last_cache_payload = None
    svc.intraday_engine = MagicMock()
    svc.lock_engine = MagicMock()
    svc.validation_engine = MagicMock()
    svc.execution_center = MagicMock()
    svc.fno_filter = FNOFilterEngine()
    svc.engines = {
        "trend": MagicMock(),
        "momentum": MagicMock(),
        "structure": MagicMock(),
        "relative_strength": MagicMock(),
    }
    return svc


def test_exact_duplicate_symbols():
    s1 = _make_stock("SBIN.NS", company="SBI First")
    s2 = _make_stock("SBIN.NS", company="SBI Second")
    s3 = _make_stock("ICICIBANK.NS", company="ICICI")
    res = IntradayScannerService.deduplicate_stock_list([s1, s2, s3])
    assert res == [s1, s3]
    assert res[0] is s1


def test_case_and_whitespace_duplicates():
    s1 = _make_stock("hdfcbank.ns", company="HDFC First")
    s2 = _make_stock("  HDFCBANK.NS  ", company="HDFC Second")
    s3 = _make_stock("Hdfcbank.Ns", company="HDFC Third")
    res = IntradayScannerService.deduplicate_stock_list([s1, s2, s3])
    assert res == [s1]


def test_supported_nse_and_bse_prefixes():
    s1 = _make_stock("NSE:AXISBANK.NS", company="Axis First")
    s2 = _make_stock("axisbank.ns", company="Axis Second")
    s3 = _make_stock("BSE:TATAMOTORS.BO", company="Tata BSE First")
    s4 = _make_stock("tatamotors.bo", company="Tata BSE Second")
    res = IntradayScannerService.deduplicate_stock_list([s1, s2, s3, s4])
    assert res == [s1, s3]


def test_ns_and_bo_remain_distinct():
    nse = _make_stock("RELIANCE.NS", company="Reliance NSE")
    bse = _make_stock("RELIANCE.BO", company="Reliance BSE")
    res = IntradayScannerService.deduplicate_stock_list([nse, bse])
    assert res == [nse, bse]


def test_dict_stock_and_string_inputs_and_metadata_preserved():
    d1 = {"symbol": "  infy.ns ", "sector": "IT", "tag": "primary"}
    s_dup = _make_stock("INFY.NS", company="Infosys")
    str_item = "TCS.NS"
    str_dup = "  tcs.ns  "
    res = IntradayScannerService.deduplicate_stock_list([d1, s_dup, str_item, str_dup])
    assert res == [d1, str_item]
    assert res[0] is d1
    assert res[0]["tag"] == "primary"


def test_invalid_missing_empty_none_and_non_string_ignored():
    valid = _make_stock("KOTAKBANK.NS")
    items = [
        _make_stock(""),
        _make_stock("   "),
        {"sector": "BANK"},
        {"symbol": None},
        {"symbol": 999},
        "",
        "   ",
        None,
        123,
        object(),
        valid,
    ]
    res = IntradayScannerService.deduplicate_stock_list(items)
    assert res == [valid]


def test_first_occurrence_ordering_and_empty_input():
    assert IntradayScannerService.deduplicate_stock_list([]) == []
    assert IntradayScannerService.deduplicate_stock_list(None) == []

    a = _make_stock("WIPRO.NS")
    b = _make_stock("LT.NS")
    c = _make_stock("wipro.ns")
    d = _make_stock("MARUTI.NS")
    assert IntradayScannerService.deduplicate_stock_list([a, b, c, d]) == [a, b, d]


def test_execute_intraday_scan_passes_deduped_list_to_precache_and_scan_market():
    svc = _make_service()

    precache_calls = []
    scan_calls = []

    fake_mgr = MagicMock()
    fake_mgr.paytm = None
    fake_mgr.yahoo = None
    fake_mgr.is_connected.return_value = True
    fake_mgr.get_history.return_value = []
    fake_mgr.get_active_provider.return_value = MagicMock()
    fake_mgr.get_provider_status.return_value = {"provider": "Mock", "connected": True}
    fake_mgr.pre_cache.side_effect = lambda syms, interval=None, period=None: precache_calls.append(
        (interval, period, list(syms))
    )

    class FakeScanner:
        last_scan_stats = {"no_data": 0, "errors": 0}

        def __init__(self, **kwargs):
            self.paytm_provider = None

        def scan_market(self, stock_list, mode="INTRADAY", progress_callback=None):
            scan_calls.append((mode, [s.symbol for s in stock_list]))
            return [
                SimpleNamespace(
                    symbol=s.symbol,
                    signal="WAIT",
                    score=50.0,
                    confidence=50.0,
                    trend="NEUTRAL",
                    price=100.0,
                    entry=0.0,
                    stop_loss=0.0,
                    target1=0.0,
                    target2=0.0,
                    target3=0.0,
                    reasons=[],
                    indicators={},
                )
                for s in stock_list
            ]

    universe = [
        {"symbol": "RELIANCE.NS", "sector": "ENERGY"},
        {"symbol": "  reliance.ns  ", "sector": "ENERGY"},
        {"symbol": "NSE:TCS.NS", "sector": "IT"},
        {"symbol": "TCS.NS", "sector": "IT"},
        {"symbol": "RELIANCE.BO", "sector": "ENERGY"},
    ]

    with patch("market.market_data_manager.MarketDataManager", return_value=fake_mgr), \
         patch("application.intraday_scanner_service.get_fno_symbols", return_value=universe), \
         patch("application.intraday_scanner_service.ScannerEngine", FakeScanner), \
         patch("application.intraday_scanner_service.SectorEngine", MagicMock()), \
         patch("application.intraday_scanner_service.ScoreEngine", MagicMock()):
        res = svc.execute_intraday_scan()

    expected_syms = ["RELIANCE.NS", "NSE:TCS.NS", "RELIANCE.BO"]
    assert scan_calls == [("INTRADAY", expected_syms)]
    assert len(precache_calls) >= 3
    for interval, period, syms in precache_calls:
        assert syms == expected_syms, f"pre_cache({interval}, {period}) received duplicates: {syms}"
    assert res["total_universe"] == 3
    assert res["total_scanned"] == 3

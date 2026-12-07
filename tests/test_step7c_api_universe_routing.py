import asyncio
import threading
import time
from unittest.mock import patch

import pytest
from fastapi import HTTPException

import api.main as main_mod


@pytest.fixture(autouse=True)
def reset_scanner_caches():
    with main_mod._CACHE_LOCK:
        main_mod._SCANNER_CACHE.update({"data": None, "last_updated": 0.0, "is_scanning": False})
        for k in list(main_mod._SCANNER_CACHE_BY_KEY.keys()):
            if k != main_mod._DEFAULT_SWING_CACHE_KEY:
                del main_mod._SCANNER_CACHE_BY_KEY[k]
    with main_mod._INTRADAY_LOCK:
        main_mod._INTRADAY_CACHE.update({"data": None, "last_updated": 0.0, "is_scanning": False})
        for k in list(main_mod._INTRADAY_CACHE_BY_KEY.keys()):
            if k != main_mod._DEFAULT_INTRADAY_CACHE_KEY:
                del main_mod._INTRADAY_CACHE_BY_KEY[k]
    yield


def _swing_payload(symbol: str, total_universe: int = 200):
    return {
        "total_universe": total_universe,
        "total_scanned": total_universe,
        "qualified_count": 1,
        "buy_count": 1,
        "sell_count": 0,
        "watch_count": 0,
        "qualified_results": [{"Symbol": symbol, "Signal": "BUY", "Score": 80.0}],
    }


def _intraday_payload(symbol: str, total_universe: int = 184):
    return {
        "total_universe": total_universe,
        "total_scanned": total_universe,
        "qualified_count": 1,
        "buy_count": 1,
        "sell_count": 0,
        "watch_count": 0,
        "qualified_results": [{"Symbol": symbol, "Signal": "BUY", "Score": 82.0}],
    }


# --- Swing API (1-8) ---

def test_1_swing_no_param_preserves_nifty200():
    with patch.object(main_mod, "_run_background_scan") as bg:
        resp = asyncio.run(main_mod.run_swing_scanner())
    assert resp["is_scanning"] is True
    bg.assert_called_once_with("NIFTY 200")


@pytest.mark.parametrize(
    "universe_param,expected_resolved",
    [
        ("NIFTY 200", "NIFTY 200"),
        ("F&O Stocks", "F&O Stocks"),
        ("Nifty 50", "Nifty 50"),
        ("Nifty Bank", "Nifty Bank"),
        ("BSE", "BSE"),
    ],
)
def test_2_to_6_swing_universes_route_to_service(universe_param, expected_resolved):
    with patch.object(main_mod, "_run_background_scan") as bg:
        resp = asyncio.run(main_mod.run_swing_scanner(universe=universe_param))
    assert resp["is_scanning"] is True
    bg.assert_called_once_with(expected_resolved)

    with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan") as mock_exec, \
         patch.object(main_mod, "_run_enterprise_orchestration") as mock_orch:
        mock_exec.return_value = _swing_payload(f"{expected_resolved}.NS", total_universe=50)
        main_mod._run_background_scan(expected_resolved)
        if expected_resolved == "NIFTY 200":
            mock_orch.assert_called_once()
        else:
            mock_exec.assert_called_once_with(universe=expected_resolved)


@pytest.mark.parametrize("bad_universe", ["NIFTY 500", "UNKNOWN", "", "   "])
def test_7_8_swing_unsupported_universe_returns_4xx_and_no_scan(bad_universe):
    with patch.object(main_mod, "_run_background_scan") as bg, \
         patch("threading.Thread") as th:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(main_mod.run_swing_scanner(universe=bad_universe))
    assert 400 <= exc.value.status_code < 500
    bg.assert_not_called()
    th.assert_not_called()


# --- Intraday API (9-15) ---

def test_9_intraday_no_param_preserves_fno_default():
    with patch.object(main_mod, "_run_background_intraday_scan") as bg:
        resp = asyncio.run(main_mod.run_intraday_scanner())
    assert resp["is_scanning"] is True
    bg.assert_called_once_with("All", "NSE")


@pytest.mark.parametrize(
    "params,expected_args",
    [
        ({"index": "All"}, ("All", "NSE")),
        ({"index": "Nifty 50"}, ("Nifty 50", "NSE")),
        ({"index": "Nifty Bank"}, ("Nifty Bank", "NSE")),
        ({"exchange": "BSE"}, ("All", "BSE")),
        ({"index": "All", "exchange": "BSE"}, ("All", "BSE")),
    ],
)
def test_10_to_13_intraday_params_route_correctly(params, expected_args):
    with patch.object(main_mod, "_run_background_intraday_scan") as bg:
        resp = asyncio.run(main_mod.run_intraday_scanner(**params))
    assert resp["is_scanning"] is True
    bg.assert_called_once_with(*expected_args)

    with patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan") as mock_exec, \
         patch.object(main_mod, "_run_enterprise_orchestration") as mock_orch:
        mock_exec.return_value = _intraday_payload("SBIN.NS", total_universe=50)
        main_mod._run_background_intraday_scan(*expected_args)
        if expected_args == ("All", "NSE"):
            mock_orch.assert_called_once()
        else:
            mock_exec.assert_called_once_with(index=expected_args[0], exchange=expected_args[1])


@pytest.mark.parametrize(
    "bad_params",
    [
        {"index": "Nifty 200"},
        {"exchange": "MCX"},
        {"index": "Nifty 50", "exchange": "BSE"},
    ],
)
def test_14_15_intraday_invalid_params_return_4xx_and_no_scan(bad_params):
    with patch.object(main_mod, "_run_background_intraday_scan") as bg, \
         patch("threading.Thread") as th:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(main_mod.run_intraday_scanner(**bad_params))
    assert 400 <= exc.value.status_code < 500
    bg.assert_not_called()
    th.assert_not_called()


# --- Cache Isolation, Concurrency & SWR (16-22) ---

def test_16_17_20_swing_cache_isolation_across_universes():
    now = time.time()
    with main_mod._CACHE_LOCK:
        main_mod._SCANNER_CACHE.update({
            "data": _swing_payload("N200_SYM.NS", total_universe=200),
            "last_updated": now,
            "is_scanning": False,
        })
        main_mod._get_swing_cache_entry(("swing", "F&O Stocks")).update({
            "data": _swing_payload("FNO_SYM.NS", total_universe=184),
            "last_updated": now,
            "is_scanning": False,
        })
        main_mod._get_swing_cache_entry(("swing", "Nifty 50")).update({
            "data": _swing_payload("N50_SYM.NS", total_universe=50),
            "last_updated": now,
            "is_scanning": False,
        })
        main_mod._get_swing_cache_entry(("swing", "Nifty Bank")).update({
            "data": _swing_payload("NBANK_SYM.NS", total_universe=12),
            "last_updated": now,
            "is_scanning": False,
        })

    r_default = asyncio.run(main_mod.run_swing_scanner())
    r_fno = asyncio.run(main_mod.run_swing_scanner(universe="F&O Stocks"))
    r_n50 = asyncio.run(main_mod.run_swing_scanner(universe="Nifty 50"))
    r_nb = asyncio.run(main_mod.run_swing_scanner(universe="Nifty Bank"))

    assert [x["Symbol"] for x in r_default["qualified_results"]] == ["N200_SYM.NS"]
    assert [x["Symbol"] for x in r_fno["qualified_results"]] == ["FNO_SYM.NS"]
    assert [x["Symbol"] for x in r_n50["qualified_results"]] == ["N50_SYM.NS"]
    assert [x["Symbol"] for x in r_nb["qualified_results"]] == ["NBANK_SYM.NS"]

    with patch.object(main_mod, "_run_background_scan"):
        r_bse = asyncio.run(main_mod.run_swing_scanner(universe="BSE"))
    assert r_bse["qualified_results"] == []
    assert r_bse["is_scanning"] is True


def test_18_19_intraday_cache_isolation_and_nse_bse_separation():
    now = time.time()
    with main_mod._INTRADAY_LOCK:
        main_mod._INTRADAY_CACHE.update({
            "data": _intraday_payload("FNO_INTRA.NS", total_universe=184),
            "last_updated": now,
            "is_scanning": False,
        })
        main_mod._get_intraday_cache_entry(("intraday", "Nifty 50", "NSE")).update({
            "data": _intraday_payload("N50_INTRA.NS", total_universe=50),
            "last_updated": now,
            "is_scanning": False,
        })
        main_mod._get_intraday_cache_entry(("intraday", "All", "BSE")).update({
            "data": _intraday_payload("BSE_INTRA.BO", total_universe=100),
            "last_updated": now,
            "is_scanning": False,
        })

    r_def = asyncio.run(main_mod.run_intraday_scanner())
    r_n50 = asyncio.run(main_mod.run_intraday_scanner(index="Nifty 50"))
    r_bse = asyncio.run(main_mod.run_intraday_scanner(exchange="BSE"))

    assert [x["Symbol"] for x in r_def["qualified_results"]] == ["FNO_INTRA.NS"]
    assert [x["Symbol"] for x in r_n50["qualified_results"]] == ["N50_INTRA.NS"]
    assert [x["Symbol"] for x in r_bse["qualified_results"]] == ["BSE_INTRA.BO"]


def test_21_concurrent_background_requests_retain_own_params():
    def fake_swing_exec(*, universe=None, **kwargs):
        time.sleep(0.02)
        return _swing_payload(f"{universe}_SYM.NS", total_universe=50)

    with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", side_effect=fake_swing_exec):
        t1 = threading.Thread(target=main_mod._run_background_scan, args=("Nifty 50",))
        t2 = threading.Thread(target=main_mod._run_background_scan, args=("Nifty Bank",))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

    n50_data = main_mod._SCANNER_CACHE_BY_KEY[("swing", "Nifty 50")]["data"]
    nb_data = main_mod._SCANNER_CACHE_BY_KEY[("swing", "Nifty Bank")]["data"]
    assert [x["Symbol"] for x in n50_data["qualified_results"]] == ["NIFTY 50_SYM.NS"]
    assert [x["Symbol"] for x in nb_data["qualified_results"]] == ["NIFTY BANK_SYM.NS"]


def test_22_existing_swr_and_stale_cache_preserved():
    stale_ts = time.time() - (main_mod.CACHE_TTL_SECONDS + 60.0)
    with main_mod._CACHE_LOCK:
        main_mod._get_swing_cache_entry(("swing", "Nifty 50")).update({
            "data": _swing_payload("STALE_N50.NS", total_universe=50),
            "last_updated": stale_ts,
            "is_scanning": False,
        })

    with patch.object(main_mod, "_run_background_scan") as bg:
        body = asyncio.run(main_mod.run_swing_scanner(universe="Nifty 50"))
    assert [x["Symbol"] for x in body["qualified_results"]] == ["STALE_N50.NS"]
    assert body["is_scanning"] is True
    bg.assert_called_once_with("Nifty 50")

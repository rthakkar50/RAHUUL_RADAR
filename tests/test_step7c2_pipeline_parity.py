import asyncio
import threading
import time
from unittest.mock import patch

import pytest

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


def _raw_signal(
    symbol: str,
    signal: str = "BUY",
    score: float = 82.0,
    confidence: float = 88.0,
    rr: str = "1:2.5",
):
    return {
        "Symbol": symbol,
        "Signal": signal,
        "Score": score,
        "Raw Score": score,
        "Confidence": confidence,
        "Trend": "BULLISH",
        "Risk Reward": rr,
        "Trend Score": 80.0,
        "Volume Score": 78.0,
    }


def _swing_service_payload(signals, total_universe: int = 50, total_scanned: int = 50):
    return {
        "total_universe": total_universe,
        "total_scanned": total_scanned,
        "qualified_count": len(signals),
        "buy_count": sum(1 for s in signals if "BUY" in s["Signal"]),
        "sell_count": sum(1 for s in signals if "SELL" in s["Signal"]),
        "watch_count": sum(1 for s in signals if s["Signal"] in ("WATCH", "READY")),
        "qualified_results": list(signals),
        "scanner_health": {"latest_candle_timestamp": "2026-12-01T10:00:00+05:30"},
    }


# --- Orchestration Behavior (1-12) ---

def test_1_2_default_swing_and_intraday_use_enterprise_orchestration():
    with patch.object(main_mod, "_run_enterprise_orchestration") as mock_orch:
        main_mod._run_background_scan("NIFTY 200")
        main_mod._run_background_intraday_scan("All", "NSE")
    assert mock_orch.call_count == 2


def test_3_5_6_7_8_9_10_11_12_non_default_swing_single_engine_orchestration():
    raw_signals = [
        _raw_signal("INFY.NS", signal="BUY", score=70.0, confidence=72.0, rr="1:1.5"),
        _raw_signal("TCS.NS", signal="BUY", score=85.0, confidence=88.0, rr="1:2.5"),
        _raw_signal("WIPRO.NS", signal="WATCH", score=90.0, confidence=95.0, rr="1:2.0"),
        _raw_signal("SBIN.NS", signal="SELL", score=92.0, confidence=96.0, rr="1:3.0"),
    ]
    # Populate unrelated default cache to prove it is NOT used as orchestration input
    with main_mod._CACHE_LOCK:
        main_mod._SCANNER_CACHE["data"] = _swing_service_payload([_raw_signal("UNRELATED.NS")], total_universe=200, total_scanned=200)

    with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan") as mock_exec:
        mock_exec.return_value = _swing_service_payload(raw_signals, total_universe=50, total_scanned=50)
        main_mod._run_background_scan("Nifty 50")

    cached = main_mod._SCANNER_CACHE_BY_KEY[("swing", "Nifty 50")]["data"]
    qr = cached["qualified_results"]
    assert len(qr) == 4
    by_sym = {item["Symbol"]: item for item in qr}

    # No synthetic intraday signals introduced
    assert all(item["source_engine"] == "swing" for item in qr)
    assert "UNRELATED.NS" not in by_sym

    # Priority upgrade rules preserved (WATCH never becomes BUY; high-conf BUY/SELL upgrade)
    assert by_sym["INFY.NS"]["Signal"] == "BUY"
    assert by_sym["TCS.NS"]["Signal"] == "STRONG_BUY"
    assert by_sym["WIPRO.NS"]["Signal"] == "WATCH"
    assert by_sym["SBIN.NS"]["Signal"] == "INSTITUTIONAL_SELL"

    # Composite Score, Confidence, Explainability/Pattern, deterministic descending sort
    for item in qr:
        assert "Composite Score" in item
        assert item["Score"] == item["Composite Score"]
        assert "Pattern" in item and item["Signal"] in item["Pattern"]
    scores = [item["Composite Score"] for item in qr]
    assert scores == sorted(scores, reverse=True)
    assert cached["latest_candle_timestamp"] == "2026-12-01T10:00:00+05:30"
    assert cached["buy_count"] == 2
    assert cached["sell_count"] == 1
    assert cached["watch_count"] == 1


def test_4_non_default_intraday_single_engine_orchestration():
    raw_signals = [
        _raw_signal("HDFCBANK.NS", signal="BUY", score=86.0, confidence=88.0, rr="1:2.5"),
        _raw_signal("ICICIBANK.NS", signal="READY", score=75.0, confidence=75.0, rr="1:2.0"),
    ]
    with patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan") as mock_exec:
        mock_exec.return_value = _swing_service_payload(raw_signals, total_universe=12, total_scanned=12)
        main_mod._run_background_intraday_scan("Nifty Bank", "NSE")

    cached = main_mod._INTRADAY_CACHE_BY_KEY[("intraday", "Nifty Bank", "NSE")]["data"]
    qr = cached["qualified_results"]
    by_sym = {item["Symbol"]: item for item in qr}
    assert all(item["source_engine"] == "intraday" for item in qr)
    assert by_sym["HDFCBANK.NS"]["Signal"] == "STRONG_BUY"
    assert by_sym["ICICIBANK.NS"]["Signal"] == "READY"
    assert "Composite Score" in by_sym["HDFCBANK.NS"]
    assert "Pattern" in by_sym["HDFCBANK.NS"]
    assert cached["index"] == "Nifty Bank"
    assert cached["exchange"] == "NSE"


# --- Cache Safety (13-18) ---

def test_13_14_15_non_default_swing_cache_validation_and_failure_preservation():
    valid_existing = _swing_service_payload([_raw_signal("TCS.NS")], total_universe=50, total_scanned=50)
    now = time.time()
    with main_mod._CACHE_LOCK:
        main_mod._get_swing_cache_entry(("swing", "Nifty 50")).update({
            "data": valid_existing,
            "last_updated": now,
            "is_scanning": True,
        })

    # 14. Failed scan preserves existing valid cache and clears only its own is_scanning
    with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", side_effect=RuntimeError("boom")):
        main_mod._run_background_scan("Nifty 50")
    entry = main_mod._SCANNER_CACHE_BY_KEY[("swing", "Nifty 50")]
    assert entry["data"] == valid_existing
    assert entry["is_scanning"] is False

    # 15. Unexpired empty/0-result scan rejected by _is_valid_complete_cache()
    with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan") as mock_exec:
        mock_exec.return_value = _swing_service_payload([], total_universe=50, total_scanned=10)
        main_mod._run_background_scan("Nifty 50")
    assert main_mod._SCANNER_CACHE_BY_KEY[("swing", "Nifty 50")]["data"] == valid_existing

    # 13. Valid new scan replaces matching cache
    with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan") as mock_exec:
        mock_exec.return_value = _swing_service_payload([_raw_signal("INFY.NS")], total_universe=50, total_scanned=50)
        main_mod._run_background_scan("Nifty 50")
    new_qr = main_mod._SCANNER_CACHE_BY_KEY[("swing", "Nifty 50")]["data"]["qualified_results"]
    assert [x["Symbol"] for x in new_qr] == ["INFY.NS"]


def test_16_17_18_intraday_isolation_and_concurrent_error_flag_isolation():
    with main_mod._CACHE_LOCK:
        main_mod._SCANNER_CACHE["is_scanning"] = True
        main_mod._get_swing_cache_entry(("swing", "Nifty 50"))["is_scanning"] = True

    with patch("application.swing_scanner_service.SwingScannerService.execute_swing_scan", side_effect=RuntimeError("fail n50")):
        main_mod._run_background_scan("Nifty 50")

    assert main_mod._SCANNER_CACHE_BY_KEY[("swing", "Nifty 50")]["is_scanning"] is False
    assert main_mod._SCANNER_CACHE["is_scanning"] is True

    def fake_intra(*, index="All", exchange="NSE", **kwargs):
        time.sleep(0.01)
        return _swing_service_payload([_raw_signal(f"{index}_{exchange}.NS")], total_universe=50, total_scanned=50)

    with patch("application.intraday_scanner_service.IntradayScannerService.execute_intraday_scan", side_effect=fake_intra):
        t1 = threading.Thread(target=main_mod._run_background_intraday_scan, args=("Nifty 50", "NSE"))
        t2 = threading.Thread(target=main_mod._run_background_intraday_scan, args=("All", "BSE"))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

    assert main_mod._INTRADAY_CACHE_BY_KEY[("intraday", "Nifty 50", "NSE")]["data"]["index"] == "Nifty 50"
    assert main_mod._INTRADAY_CACHE_BY_KEY[("intraday", "All", "BSE")]["data"]["exchange"] == "BSE"


# --- Response Contract (19-22) ---

def test_19_20_21_22_response_contract_and_metadata_preservation():
    with patch.object(main_mod, "_run_background_scan"):
        swing_scanning = asyncio.run(main_mod.run_swing_scanner(universe="Nifty 50"))
    assert swing_scanning["universe"] == "Nifty 50"
    assert swing_scanning["status"] == "SCANNING"

    with patch.object(main_mod, "_run_background_intraday_scan"):
        intra_scanning = asyncio.run(main_mod.run_intraday_scanner(index="Nifty Bank", exchange="NSE"))
    assert intra_scanning["index"] == "Nifty Bank"
    assert intra_scanning["exchange"] == "NSE"
    assert intra_scanning["status"] == "SCANNING"

    # Default response shape backward-compatible
    with patch.object(main_mod, "_run_background_scan"):
        default_swing = asyncio.run(main_mod.run_swing_scanner())
    for required_key in (
        "total_universe",
        "total_scanned",
        "qualified_count",
        "buy_count",
        "sell_count",
        "watch_count",
        "qualified_results",
        "is_scanning",
        "is_stale",
        "status",
        "scan_timestamp",
        "cache_timestamp",
        "cache_age_seconds",
    ):
        assert required_key in default_swing

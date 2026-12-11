"""
Permanent regression tests for truthful Intraday Scanner data provenance classification.
"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from application.intraday_scanner_service import IntradayScannerService


def _run_with_yahoo_state(
    *,
    initial_stats,
    final_stats,
    initial_cache,
    final_cache,
    index="Nifty Bank",
    exchange="NSE",
    signal="WAIT",
    with_quote=False,
):
    service = IntradayScannerService()
    service.intraday_engine = MagicMock()
    if signal == "WAIT":
        service.intraday_engine.evaluate.return_value = {"status": "WAIT", "signal": "WAIT"}
    else:
        service.intraday_engine.evaluate.return_value = {"status": "APPROVED", "signal": signal}
        service.pipeline = MagicMock()
        service.pipeline.run.return_value = {
            "status": "APPROVED",
            "calibrated_confidence": 85.0,
            "recommended_entry": 1500.0,
            "stop_loss": 1480.0,
            "target_1": 1540.0,
            "target_2": 1560.0,
            "risk_reward": 2.0,
            "entry_score": 85.0,
            "exit_action": "HOLD",
            "report": {"status": "APPROVED"},
        }
        service.validation_engine = MagicMock()
        service.execution_center = MagicMock()

    yahoo_mock = MagicMock()
    yahoo_mock.stats = dict(initial_stats) if initial_stats is not None else None
    yahoo_mock._cache = dict(initial_cache) if initial_cache is not None else None

    mgr = MagicMock()
    mgr.is_connected.return_value = True
    mgr.connect.return_value = True
    mgr.paytm = None
    mgr.yahoo = yahoo_mock
    mgr.last_ohlcv_status = {}
    mgr.pre_cache.return_value = {}
    mgr.get_history.return_value = []
    mgr.get_live_price.return_value = 1500.0
    mgr.get_live_quote.return_value = {"volume": 50000} if with_quote else {}

    def _fake_scan_market(stock_list, mode="INTRADAY", progress_callback=None):
        if final_stats is not None and isinstance(yahoo_mock.stats, dict):
            yahoo_mock.stats.update(final_stats)
        if final_cache is not None and isinstance(yahoo_mock._cache, dict):
            yahoo_mock._cache.clear()
            yahoo_mock._cache.update(final_cache)
        return [
            SimpleNamespace(
                symbol=s.symbol,
                signal=SimpleNamespace(value=signal),
                sector=s.sector,
                price=1500.0,
                volume=50000,
                confidence=85.0,
                adjusted_score=78,
                total_score=78,
                adx_value=25.0,
                trend_direction="UPTREND",
                candle_timestamp="2026-11-26T15:25:00+05:30",
            )
            for s in stock_list
        ]

    with (
        patch("market.market_data_manager.MarketDataManager", return_value=mgr),
        patch("scanner.scanner_engine.ScannerEngine.scan_market", side_effect=_fake_scan_market),
    ):
        res = service.execute_intraday_scan(timeframe="5m", index=index, exchange=exchange)
    return res


class TestIntradayDataProvenance(unittest.TestCase):
    """Verifies honest provenance classification without fabricated RAM/disk/live claims."""

    def test_1_2_3_cache_hits_classify_as_honest_cached_historical_regardless_of_unrelated_initial_keys(self):
        # Empty initial cache (RAM hit)
        res_ram = _run_with_yahoo_state(
            initial_stats={"cache_hits": 0, "cache_misses": 0, "successful_downloads": 0},
            final_stats={"cache_hits": 14, "cache_misses": 0, "successful_downloads": 0},
            initial_cache={},
            final_cache={},
        )
        # Non-empty unrelated initial cache keys must NOT force a false Disk Cache label
        unrelated_keys = {"UNRELATED.NS_1d_1mo": {"data": [1], "timestamp": 1000.0}}
        res_unrelated = _run_with_yahoo_state(
            initial_stats={"cache_hits": 0, "cache_misses": 0, "successful_downloads": 0},
            final_stats={"cache_hits": 14, "cache_misses": 0, "successful_downloads": 0},
            initial_cache=unrelated_keys,
            final_cache=unrelated_keys,
        )
        for res in (res_ram, res_unrelated):
            health = res.payload["scanner_health"]
            self.assertEqual(health["primary_provider"], "Yahoo Finance (Cached Historical)")
            self.assertEqual(health["candle_provenance"], "YAHOO_CACHED_HISTORICAL")
            self.assertNotIn("Live", health["primary_provider"])
            self.assertNotIn("Disk", health["primary_provider"])

    def test_4_failed_cache_miss_does_not_become_fetched_historical(self):
        res = _run_with_yahoo_state(
            initial_stats={"cache_hits": 0, "cache_misses": 0, "successful_downloads": 0},
            final_stats={"cache_hits": 0, "cache_misses": 14, "successful_downloads": 0},
            initial_cache={},
            final_cache={},
        )
        health = res.payload["scanner_health"]
        self.assertEqual(health["primary_provider"], "Yahoo Finance (Provenance Unknown)")
        self.assertEqual(health["candle_provenance"], "UNKNOWN")
        self.assertNotIn("Fetched", health["primary_provider"])
        self.assertNotIn("Live", health["primary_provider"])

    def test_5_successful_provider_fetch_identified_as_fetched_historical(self):
        res = _run_with_yahoo_state(
            initial_stats={"cache_hits": 0, "cache_misses": 0, "successful_downloads": 0},
            final_stats={"cache_hits": 0, "cache_misses": 14, "successful_downloads": 14},
            initial_cache={},
            final_cache={"AXISBANK.NS_5m_5d": {"data": [1]}},
        )
        health = res.payload["scanner_health"]
        self.assertEqual(health["primary_provider"], "Yahoo Finance (Fetched Historical)")
        self.assertEqual(health["candle_provenance"], "YAHOO_FETCHED_HISTORICAL")
        self.assertEqual(health["quote_provenance"], "NOT_FETCHED")
        self.assertNotIn("Live", health["primary_provider"])

    def test_6_unknown_provenance_never_displayed_as_live(self):
        res = _run_with_yahoo_state(
            initial_stats=None,
            final_stats=None,
            initial_cache=None,
            final_cache=None,
        )
        health = res.payload["scanner_health"]
        self.assertEqual(health["primary_provider"], "Yahoo Finance (Provenance Unknown)")
        self.assertEqual(health["candle_provenance"], "UNKNOWN")
        self.assertNotIn("Live", health["primary_provider"])

    def test_7_yahoo_quote_fetch_not_labeled_live(self):
        res = _run_with_yahoo_state(
            initial_stats={"cache_hits": 0, "cache_misses": 0, "successful_downloads": 0},
            final_stats={"cache_hits": 14, "cache_misses": 0, "successful_downloads": 0},
            initial_cache={},
            final_cache={},
            signal="BUY",
            with_quote=True,
        )
        health = res.payload["scanner_health"]
        self.assertEqual(health["quote_provenance"], "QUOTE_PROVENANCE_UNVERIFIED")
        self.assertNotIn("LIVE", health["quote_provenance"])

    def test_8_9_timestamps_accounting_and_signals_unchanged(self):
        res_bse = _run_with_yahoo_state(
            initial_stats={"cache_hits": 0, "cache_misses": 0, "successful_downloads": 0},
            final_stats={"cache_hits": 30, "cache_misses": 0, "successful_downloads": 0},
            initial_cache={},
            final_cache={},
            index="All",
            exchange="BSE",
        )
        self.assertEqual(res_bse.payload["total_universe"], 30)
        self.assertEqual(res_bse.payload["wait_count"], 30)
        self.assertEqual(res_bse.payload["latest_candle_timestamp"], "2026-11-26T15:25:00+05:30")
        self.assertEqual(res_bse.payload["scanner_health"]["primary_provider"], "Yahoo Finance (Cached Historical)")

    def test_10_forwards_self_config_and_preserves_di_and_angel_provenance(self):
        # 1. Default path forwards exact self.config to MarketDataManager
        service = IntradayScannerService()
        service.config.market_provider = "angel"
        service.intraday_engine = MagicMock()
        service.intraday_engine.evaluate.return_value = {"status": "WAIT", "signal": "WAIT", "reason": "Insufficient Intraday Data"}

        mgr_default = MagicMock()
        mgr_default.market_provider = "angel"
        mgr_default.is_connected.return_value = True
        mgr_default.connect.return_value = True
        mgr_default.paytm = None
        mgr_default.yahoo = None
        mgr_default.last_ohlcv_status = {}
        mgr_default.ohlcv_provenance_by_key = {
            ("RELIANCE.NS", "5m"): {
                "symbol": "RELIANCE.NS",
                "canonical_symbol": "RELIANCE.NS",
                "interval": "5m",
                "provider": "AngelOne",
                "fallback_used": False,
                "candle_count": 0,
            }
        }
        mgr_default.pre_cache.return_value = False
        mgr_default.get_history.return_value = []
        mgr_default.get_ohlcv.return_value = []

        mock_scanner = MagicMock()
        mock_scanner.scan_market.return_value = [
            SimpleNamespace(
                symbol="RELIANCE.NS",
                signal=SimpleNamespace(value="WATCH"),
                sector="Energy",
                price=0.0,
                volume=0,
                confidence=0.0,
                adjusted_score=0,
                total_score=0.0,
                trend_direction="N/A",
                status="NO_DATA",
                timestamp=None,
                breakdown_detail={"atr": 0.0},
            )
        ]

        with patch("market.market_data_manager.MarketDataManager", return_value=mgr_default) as mock_mdm_cls, \
             patch("application.intraday_scanner_service.get_fno_symbols", return_value=[{"symbol": "RELIANCE.NS", "sector": "Energy"}]), \
             patch("application.intraday_scanner_service.ScannerEngine", return_value=mock_scanner):
            res = service.execute_intraday_scan(timeframe="5m", index="All", exchange="NSE")

        mock_mdm_cls.assert_called_once_with(config=service.config)
        self.assertEqual(res.payload["qualified_count"], 0)
        self.assertEqual(res.payload["qualified_results"], [])

        # 2. Explicitly injected manager (via execute_intraday_scan and __init__) is reused without constructing a new one
        injected_mgr = MagicMock()
        injected_mgr.market_provider = "angel"
        injected_mgr.is_connected.return_value = True
        injected_mgr.connect.return_value = True
        injected_mgr.paytm = None
        injected_mgr.yahoo = None
        injected_mgr.last_ohlcv_status = {}
        injected_mgr.ohlcv_provenance_by_key = {}
        injected_mgr.pre_cache.return_value = False
        injected_mgr.get_history.return_value = []

        with patch("market.market_data_manager.MarketDataManager") as mock_mdm_cls, \
             patch("application.intraday_scanner_service.get_fno_symbols", return_value=[{"symbol": "RELIANCE.NS", "sector": "Energy"}]), \
             patch("application.intraday_scanner_service.ScannerEngine", return_value=mock_scanner):
            service_di = IntradayScannerService(market_data_manager=injected_mgr)
            service_di.execute_intraday_scan(timeframe="5m", index="All", exchange="NSE")
            service.execute_intraday_scan(timeframe="5m", market_data_manager=injected_mgr, index="All", exchange="NSE")
        mock_mdm_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()

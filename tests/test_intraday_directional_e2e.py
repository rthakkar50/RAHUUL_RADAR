"""
End-to-end directional signal pipeline validation using real production
IntradayScannerPage, IntradayScanWorkerObject, QThread, IntradayScannerService,
IntradayEngine, ScannerEngine, MasterSignalPipeline, and downstream risk/validation gates.
Only external MarketDataManager / provider boundaries are mocked.
"""

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication
from core.master_signal_pipeline import MasterSignalPipeline
from ui.pages.intraday_scanner_page import IntradayScannerPage


def _make_directional_candles(count: int = 80, *, breakout: bool = True, low_vol: bool = False):
    """
    Deterministic bullish OHLCV candles that naturally satisfy IntradayEngine gates
    when breakout=True (EMA9 > EMA20, ADX >= 25, RSI > 55, MACD > Signal, +DI > -DI,
    Close > VWAP, Donchian breakout, and >= 2x Vol_MA spike on the final candle).
    """
    base_ts = datetime(2026, 11, 26, 9, 15)
    candles = []
    for i in range(count):
        if i < count - 1:
            price = 100.0 + i * 1.0
            high = price + 1.5 + (i * 0.1)
            low = price - 0.5
            vol = 1000 if low_vol else 120000
        else:
            if breakout:
                price = 100.0 + (count - 1) * 1.0 + 15.0
                high = price + 1.5 + (i * 0.1)
                low = price - 0.5
                vol = 1000 if low_vol else 450000  # > 3x Vol_MA
            else:
                price = 100.0 + (count - 2) * 1.0 - 0.5
                high = price + 0.2
                low = price - 0.4
                vol = 1000 if low_vol else 120000

        candles.append(
            SimpleNamespace(
                timestamp=base_ts + timedelta(minutes=5 * i),
                open=round(price - 0.2, 2),
                high=round(high, 2),
                low=round(low, 2),
                close=round(price, 2),
                volume=vol,
            )
        )
    return candles


def _make_daily_candles(count: int = 30):
    base_ts = datetime(2026, 10, 15, 15, 30)
    candles = []
    for i in range(count):
        price = 100.0 + i * 0.5
        candles.append(
            SimpleNamespace(
                timestamp=base_ts + timedelta(days=i),
                open=round(price - 0.5, 2),
                high=round(price + 1.0, 2),
                low=round(price - 1.0, 2),
                close=round(price, 2),
                volume=200000,
            )
        )
    return candles


def _wait_for_cleanup(page: IntradayScannerPage, timeout_s: float = 15.0):
    deadline = time.time() + timeout_s
    while time.time() < timeout_s + (deadline - timeout_s):
        QCoreApplication.processEvents()
        if getattr(page, "scan_thread", None) is None and getattr(page, "scan_worker", None) is None:
            break
        time.sleep(0.01)
    for _ in range(15):
        QCoreApplication.processEvents()
        time.sleep(0.005)


class TestIntradayDirectionalE2E(unittest.TestCase):
    """Validates directional signal lifecycle end-to-end through real production engines and UI."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.temp_cache_dir = tempfile.TemporaryDirectory(prefix="rahuul_dir_e2e_")
        os.environ["RAHUUL_YAHOO_CACHE_DIR"] = cls.temp_cache_dir.name

    @classmethod
    def tearDownClass(cls):
        cls.temp_cache_dir.cleanup()

    def _build_manager(self, *, ohlcv_5m, ohlcv_15m, ohlcv_1h, ohlcv_1d, live_price=140.0, live_quote=None, quote_raises=False):
        yahoo_mock = MagicMock()
        yahoo_mock.stats = {"cache_hits": 0, "cache_misses": 0, "successful_downloads": 0}
        yahoo_mock._cache = {}

        mgr = MagicMock()
        mgr.is_connected.return_value = True
        mgr.connect.return_value = True
        mgr.paytm = None
        mgr.yahoo = yahoo_mock
        mgr.last_ohlcv_status = {}

        def _pre_cache(symbols, interval="1d", period="3mo"):
            yahoo_mock.stats["cache_hits"] += len(symbols)
            return {}

        def _get_data(symbol, interval="1d", period="3mo"):
            if interval == "5m":
                return ohlcv_5m
            if interval == "15m":
                return ohlcv_15m
            if interval == "1h":
                return ohlcv_1h
            if interval == "1d":
                return ohlcv_1d
            return ohlcv_1d

        mgr.pre_cache.side_effect = _pre_cache
        mgr.get_ohlcv.side_effect = _get_data
        mgr.get_intraday.side_effect = _get_data
        mgr.get_historical.side_effect = _get_data
        mgr.get_history.side_effect = _get_data
        mgr.get_live_price.return_value = live_price
        if quote_raises:
            mgr.get_live_quote.side_effect = RuntimeError("quote timeout")
        else:
            mgr.get_live_quote.return_value = live_quote if live_quote is not None else {"volume": 450000}
        return mgr

    def _run_single_symbol_ui_scan(self, mgr, *, symbol="RELIANCE.NS"):
        page = IntradayScannerPage()
        page.combo_exchange.setCurrentText("NSE")
        page.combo_index.setCurrentText("Nifty Bank")

        single_universe = [{"symbol": symbol, "sector": "Energy", "mcap": "Large Cap"}]
        pipeline_calls = []
        orig_pipeline_run = MasterSignalPipeline.run

        def _spy_pipeline_run(self_pipe, *args, **kwargs):
            res = orig_pipeline_run(self_pipe, *args, **kwargs)
            pipeline_calls.append({"kwargs": kwargs, "result": res})
            return res

        with (
            patch("application.intraday_scanner_service.get_nifty_bank_symbols", return_value=single_universe),
            patch("market.market_data_manager.MarketDataManager", return_value=mgr),
            patch.object(page.service.intraday_engine.rs_engine, "get_rs_data", return_value={"score": 75.0, "status": "OUTPERFORMING"}),
            patch.object(MasterSignalPipeline, "run", _spy_pipeline_run),
        ):
            page.run_scan()
            _wait_for_cleanup(page)

        return page, pipeline_calls

    def test_1_valid_directional_candidate_reaches_pipeline_and_ui_table(self):
        candles_intra = _make_directional_candles(80, breakout=True)
        candles_daily = _make_daily_candles(30)
        mgr = self._build_manager(
            ohlcv_5m=candles_intra,
            ohlcv_15m=candles_intra,
            ohlcv_1h=candles_intra,
            ohlcv_1d=candles_daily,
            live_price=candles_intra[-1].close,
            live_quote={"volume": 450000},
        )
        page, pipeline_calls = self._run_single_symbol_ui_scan(mgr, symbol="RELIANCE.NS")

        # 1. Pipeline was actually invoked with real IntradayEngine BUY decision
        self.assertEqual(len(pipeline_calls), 1)
        self.assertEqual(pipeline_calls[0]["kwargs"]["symbol"], "RELIANCE.NS")
        self.assertEqual(pipeline_calls[0]["kwargs"]["decision"], "BUY")

        # 2. Live quote was requested only after directional decision
        mgr.get_live_price.assert_called_once_with("RELIANCE.NS")
        mgr.get_live_quote.assert_called_once_with("RELIANCE.NS")

        # 3. Provenance is truthful (never Live for Yahoo candles or Yahoo quote)
        health = page.service.last_health
        self.assertEqual(health["primary_provider"], "Yahoo Finance (Cached Historical)")
        self.assertEqual(health["candle_provenance"], "YAHOO_CACHED_HISTORICAL")
        self.assertEqual(health["quote_provenance"], "QUOTE_PROVENANCE_UNVERIFIED")

        # 4. UI table & stats populated cleanly and QThread/worker cleaned up
        self.assertEqual(page.table.rowCount(), 1)
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: 1")
        self.assertIsNone(page.scan_thread)
        self.assertIsNone(page.scan_worker)
        self.assertTrue(page.btn_scan.isEnabled())

        # 5. Summary accounting reconciles
        summary = page.service.last_results
        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0]["Symbol"], "RELIANCE.NS")
        self.assertGreater(float(summary[0]["Entry"]), 0.0)
        self.assertGreater(float(summary[0]["Stop Loss"]), 0.0)
        self.assertGreater(float(summary[0]["Target 1"]), 0.0)

    def test_2_negative_upstream_wait_skips_quote_and_pipeline(self):
        candles_wait = _make_directional_candles(80, breakout=False, low_vol=True)
        candles_daily = _make_daily_candles(30)
        mgr = self._build_manager(
            ohlcv_5m=candles_wait,
            ohlcv_15m=candles_wait,
            ohlcv_1h=candles_wait,
            ohlcv_1d=candles_daily,
        )
        page, pipeline_calls = self._run_single_symbol_ui_scan(mgr, symbol="RELIANCE.NS")

        self.assertEqual(len(pipeline_calls), 0)
        mgr.get_live_price.assert_not_called()
        mgr.get_live_quote.assert_not_called()
        self.assertEqual(page.table.rowCount(), 0)
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: 1")
        self.assertEqual(page.lbl_stat_buy.text(), "BUY: 0")
        self.assertEqual(page.service.last_health["quote_provenance"], "NOT_FETCHED")

    def test_3_negative_downstream_fno_filter_downgrades_to_watch_on_low_volume(self):
        from application.intraday_scanner_service import FNOFilterEngine, IntradayScannerService

        candles_intra = _make_directional_candles(80, breakout=True)
        candles_daily = _make_daily_candles(30)

        # Low quote volume (500 < FNO_MIN_LIQUIDITY=1000)
        mgr_low = self._build_manager(
            ohlcv_5m=candles_intra,
            ohlcv_15m=candles_intra,
            ohlcv_1h=candles_intra,
            ohlcv_1d=candles_daily,
            live_price=candles_intra[-1].close,
            live_quote={"volume": 500},
        )

        fno_calls = []
        orig_validate = FNOFilterEngine.validate_for_fno

        def _spy_fno_validate(result):
            is_valid, reason = orig_validate(result)
            fno_calls.append((is_valid, reason, result.get("Symbol"), result.get("Volume")))
            return is_valid, reason

        service_payloads = []
        orig_exec = IntradayScannerService.execute_intraday_scan

        def _spy_exec(self_svc, timeframe="5m", progress_callback=None, *, index="All", exchange="NSE"):
            res = orig_exec(self_svc, timeframe, progress_callback, index=index, exchange=exchange)
            service_payloads.append(dict(getattr(res, "payload", {}) or {}))
            return res

        page = IntradayScannerPage()
        page.combo_exchange.setCurrentText("NSE")
        page.combo_index.setCurrentText("Nifty Bank")
        single_universe = [{"symbol": "RELIANCE.NS", "sector": "Energy", "mcap": "Large Cap"}]

        with (
            patch("application.intraday_scanner_service.get_nifty_bank_symbols", return_value=single_universe),
            patch("market.market_data_manager.MarketDataManager", return_value=mgr_low),
            patch.object(page.service.intraday_engine.rs_engine, "get_rs_data", return_value={"score": 75.0, "status": "OUTPERFORMING"}),
            patch.object(FNOFilterEngine, "validate_for_fno", side_effect=_spy_fno_validate),
            patch.object(IntradayScannerService, "execute_intraday_scan", _spy_exec),
        ):
            page.run_scan()
            _wait_for_cleanup(page)

        # 1-3. Reached FNOFilterEngine and rejected with exact low-volume reason
        self.assertEqual(len(fno_calls), 1)
        is_valid, filter_reason, sym, vol = fno_calls[0]
        self.assertFalse(is_valid)
        self.assertEqual(sym, "RELIANCE.NS")
        self.assertEqual(vol, 500)
        self.assertEqual(filter_reason, "Volume 500 < 1,000 (low liquidity)")

        # 4-7. Downgraded to WATCH, then rejected by PrecisionEntryEngine -> PIPELINE_REJECTED, UI empty & reconciled
        p = service_payloads[-1]
        self.assertEqual(p["total_universe"], 1)
        self.assertEqual(p["total_scanned"], 1)
        self.assertEqual(p["elite_buy_count"], 0)
        self.assertEqual(p["elite_watch_count"], 0)
        self.assertEqual(p["elite_sell_count"], 0)
        self.assertEqual(p["pipeline_rejected_count"], 1)
        self.assertEqual(p["symbol_dispositions"].get("RELIANCE.NS"), "PIPELINE_REJECTED")
        self.assertEqual(p["pipeline_rejected_records"][0]["stage"], "PrecisionEntryEngine")
        self.assertEqual(p["pipeline_rejected_records"][0]["original_signal"], "WATCH")
        self.assertEqual(page.table.rowCount(), 0)
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: 1")
        self.assertEqual(page.lbl_stat_buy.text(), "BUY: 0")
        self.assertEqual(page.lbl_stat_watch.text(), "WATCH: 0")
        self.assertEqual(page.lbl_stat_sell.text(), "SELL: 0")

        # 8-9. Thread/worker cleaned up and Scan button re-enabled
        self.assertIsNone(page.scan_thread)
        self.assertIsNone(page.scan_worker)
        self.assertTrue(page.btn_scan.isEnabled())

        # STEP 4: Negative control on the SAME page instance with sufficient quote volume (450,000 >= 1,000)
        mgr_ok = self._build_manager(
            ohlcv_5m=candles_intra,
            ohlcv_15m=candles_intra,
            ohlcv_1h=candles_intra,
            ohlcv_1d=candles_daily,
            live_price=candles_intra[-1].close,
            live_quote={"volume": 450000},
        )
        with (
            patch("application.intraday_scanner_service.get_nifty_bank_symbols", return_value=single_universe),
            patch("market.market_data_manager.MarketDataManager", return_value=mgr_ok),
            patch.object(page.service.intraday_engine.rs_engine, "get_rs_data", return_value={"score": 75.0, "status": "OUTPERFORMING"}),
            patch.object(FNOFilterEngine, "validate_for_fno", side_effect=_spy_fno_validate),
            patch.object(IntradayScannerService, "execute_intraday_scan", _spy_exec),
        ):
            page.run_scan()
            _wait_for_cleanup(page)

        self.assertEqual(len(fno_calls), 2)
        self.assertTrue(fno_calls[1][0])  # passes FNOFilterEngine
        p_ok = service_payloads[-1]
        self.assertEqual(p_ok["qualified_count"], 1)
        self.assertEqual(p_ok["elite_buy_count"], 1)
        self.assertEqual(p_ok["symbol_dispositions"].get("RELIANCE.NS"), "ELITE_BUY")
        self.assertEqual(page.table.rowCount(), 1)
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: 1")
        self.assertEqual(page.lbl_stat_buy.text(), "BUY: 1")
        self.assertIsNone(page.scan_thread)
        self.assertIsNone(page.scan_worker)
        self.assertTrue(page.btn_scan.isEnabled())

    def test_4_negative_quote_failure_does_not_fabricate_quote_provenance(self):
        candles_intra = _make_directional_candles(80, breakout=True)
        candles_daily = _make_daily_candles(30)
        mgr = self._build_manager(
            ohlcv_5m=candles_intra,
            ohlcv_15m=candles_intra,
            ohlcv_1h=candles_intra,
            ohlcv_1d=candles_daily,
            live_price=candles_intra[-1].close,
            quote_raises=True,
        )
        page, pipeline_calls = self._run_single_symbol_ui_scan(mgr, symbol="RELIANCE.NS")
        self.assertEqual(len(pipeline_calls), 1)
        self.assertEqual(page.service.last_health["quote_provenance"], "NOT_FETCHED")
        self.assertIsNone(page.scan_thread)
        self.assertIsNone(page.scan_worker)

    def test_5_negative_missing_ohlcv_results_in_no_data_and_zero_table_rows(self):
        mgr = self._build_manager(
            ohlcv_5m=[],
            ohlcv_15m=[],
            ohlcv_1h=[],
            ohlcv_1d=[],
        )
        page, pipeline_calls = self._run_single_symbol_ui_scan(mgr, symbol="RELIANCE.NS")
        self.assertEqual(len(pipeline_calls), 0)
        mgr.get_live_price.assert_not_called()
        mgr.get_live_quote.assert_not_called()
        self.assertEqual(page.table.rowCount(), 0)
        self.assertEqual(page.lbl_stat_buy.text(), "BUY: 0")


if __name__ == "__main__":
    unittest.main()

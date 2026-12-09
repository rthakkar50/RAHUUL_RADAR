"""
Permanent regression tests for IntradayScannerService 1d/1mo bulk pre-cache optimization.

Covers:
  1. All 218 symbols receive 1d/1mo bulk pre-cache before the per-symbol loop.
  2. Existing sufficient 1d/1mo cache entries are reused (0 redundant Ticker calls).
  3. Missing batch symbols retain safe individual fallback.
  4. Failed 1d/1mo pre-cache preserves individual fallback without aborting scan.
  5. No 1wk/1d timeframe substitution (reject_mismatched=True preserved).
  6. PDH/PDL values, WAIT classification, BUY/SELL pipeline, and 218-symbol accounting remain equivalent.
"""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch
import pandas as pd

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from application.intraday_scanner_service import IntradayScannerService
from core.models import ScanResult
from market.data_provider import OHLCV
from market.yahoo_provider import YahooFinanceProvider
from ranking.scoring_rules import SignalStrength


def _make_daily_ohlcv(count: int = 22, base_price: float = 100.0):
    start = datetime(2026, 11, 1)
    return [
        OHLCV(
            timestamp=start + timedelta(days=i),
            open=base_price + i,
            high=base_price + i + 5.0,
            low=base_price + i - 2.0,
            close=base_price + i + 2.0,
            volume=100000,
        )
        for i in range(count)
    ]


def _make_bullish_5m(count: int = 35, base_price: float = 900.0):
    start = datetime(2026, 11, 26, 9, 15)
    candles = []
    for i in range(count):
        o = base_price + i * 2.0
        c = o + (30.0 if i == count - 1 else 2.0)
        h = c + 1.0 + i * 0.5
        l = base_price + i * 1.5 - 1.0
        vol = 500000 if i == count - 1 else 100000
        candles.append(OHLCV(timestamp=start + timedelta(minutes=5 * i), open=o, high=h, low=l, close=c, volume=vol))
    return candles


def _make_scan_result(symbol: str, signal: SignalStrength = SignalStrength.BUY, score: float = 88.0) -> ScanResult:
    sr = ScanResult(
        symbol=symbol,
        company_name=symbol.replace(".NS", ""),
        sector="IT",
        trend_direction="BULLISH",
        trend_score=25.0,
        momentum_score=20.0,
        structure_score=20.0,
        volume_score=60.0,
        volatility_score=50.0,
        relative_strength_score=60.0,
        risk_score=60.0,
        mtf_score=5.0,
        total_score=score,
        price=1000.0,
        volume=500000.0,
        signal=signal,
        timestamp=datetime.now(),
        status="RANKED",
        adx_value=28.0,
    )
    sr.adjusted_score = score
    sr.confidence = 85.0
    return sr


class TestIntradayDailyPrecache(unittest.TestCase):

    def test_01_218_symbols_trigger_1d_1mo_precache_and_accounting_balances(self):
        universe = [{"symbol": f"SYM_{i:03d}.NS", "sector": "IT"} for i in range(218)]
        raw_results = [_make_scan_result(u["symbol"], SignalStrength.WATCH, 50.0) for u in universe]

        mock_manager = MagicMock()
        mock_manager.is_connected.return_value = True
        mock_manager.get_live_price.return_value = 1000.0
        mock_manager.get_live_quote.return_value = {"volume": 500000}
        mock_manager.get_history.return_value = _make_daily_ohlcv()
        mock_manager.last_ohlcv_status = {}
        mock_manager.paytm = None

        svc = IntradayScannerService()

        def fake_scan_market(self_scanner, stock_list, mode="INTRADAY", progress_callback=None):
            self_scanner.last_scan_stats = {"universe": 218, "engine_success": 218, "no_data": 0, "errors": 0}
            return raw_results

        with patch("application.intraday_scanner_service.get_fno_symbols", return_value=universe), \
             patch("market.market_data_manager.MarketDataManager", return_value=mock_manager), \
             patch("scanner.scanner_engine.ScannerEngine.scan_market", new=fake_scan_market), \
             patch.object(svc.intraday_engine, "evaluate", return_value={"status": "WAIT", "signal": "WAIT", "reason": "Weak Trend (Mixed HTF)"}):
            res = svc.execute_intraday_scan(timeframe="5m")

        daily_calls = [c for c in mock_manager.pre_cache.call_args_list if c[1].get("interval") == "1d" and c[1].get("period") == "1mo"]
        self.assertEqual(len(daily_calls), 1)
        self.assertEqual(len(daily_calls[0][0][0]), 218)
        self.assertEqual(res.get("total_universe"), 218)
        self.assertEqual(res.get("wait_count"), 218)

    def test_02_precached_1d_1mo_reused_without_individual_ticker_calls(self):
        with tempfile.TemporaryDirectory() as tmp_dir, patch.dict(
            os.environ, {"RAHUUL_YAHOO_CACHE_DIR": tmp_dir}
        ):
            provider = YahooFinanceProvider()
            provider.connect()
            provider._cache.clear()
            self.assertTrue(bool(os.environ.get("RAHUUL_YAHOO_CACHE_DIR")))

            dates = pd.date_range("2026-11-01", periods=22, freq="1D")
            df = pd.DataFrame({
                ("RELIANCE.NS", "Open"): [100.0 + i for i in range(22)],
                ("RELIANCE.NS", "High"): [105.0 + i for i in range(22)],
                ("RELIANCE.NS", "Low"): [98.0 + i for i in range(22)],
                ("RELIANCE.NS", "Close"): [102.0 + i for i in range(22)],
                ("RELIANCE.NS", "Volume"): [100000] * 22,
            }, index=dates)
            df.columns = pd.MultiIndex.from_tuples(df.columns)

            with patch("yfinance.download", return_value=df) as mock_dl:
                provider.pre_cache(["RELIANCE.NS"], interval="1d", period="1mo")
                mock_dl.assert_called_once()

            with patch("yfinance.Ticker") as mock_ticker:
                candles = provider.get_ohlcv("RELIANCE.NS", interval="1d", period="1mo")
                mock_ticker.assert_not_called()
                self.assertEqual(len(candles), 22)

    def test_03_missing_batch_symbol_and_failed_precache_retain_individual_fallback(self):
        universe = [{"symbol": "RELIANCE.NS", "sector": "Energy"}]
        raw_results = [_make_scan_result("RELIANCE.NS", SignalStrength.BUY, 90.0)]

        mock_manager = MagicMock()
        mock_manager.is_connected.return_value = True
        mock_manager.get_live_price.return_value = 1000.0
        mock_manager.get_live_quote.return_value = {"volume": 500000}
        mock_manager.last_ohlcv_status = {}
        mock_manager.paytm = None

        def pre_cache_side_effect(syms, interval="1d", period="3mo"):
            if interval == "1d" and period == "1mo":
                raise RuntimeError("1d batch failed")
            return True

        mock_manager.pre_cache.side_effect = pre_cache_side_effect
        c5 = _make_bullish_5m()
        c1d = _make_daily_ohlcv()

        def get_hist_side_effect(sym, interval="1d", period="3mo"):
            if interval == "1d":
                return c1d
            return c5

        mock_manager.get_history.side_effect = get_hist_side_effect

        svc = IntradayScannerService()

        def fake_scan_market(self_scanner, stock_list, mode="INTRADAY", progress_callback=None):
            self_scanner.last_scan_stats = {"universe": 1, "engine_success": 1, "no_data": 0, "errors": 0}
            return raw_results

        with patch("application.intraday_scanner_service.get_fno_symbols", return_value=universe), \
             patch("market.market_data_manager.MarketDataManager", return_value=mock_manager), \
             patch("scanner.scanner_engine.ScannerEngine.scan_market", new=fake_scan_market), \
             patch.object(svc.intraday_engine.rs_engine, "get_rs_data", return_value={"score": 60}), \
             patch("core.master_signal_pipeline.MasterSignalPipeline.run", return_value={
                 "status": "APPROVED", "recommended_entry": 1000.0, "stop_loss": 990.0,
                 "target_1": 1020.0, "target_2": 1040.0, "risk_reward": 2.0, "calibrated_confidence": 88.0,
             }):
            res = svc.execute_intraday_scan(timeframe="5m")

        # Individual 1d/1mo fallback succeeded even though 1d pre_cache raised
        self.assertTrue(any(c[1].get("interval") == "1d" and c[1].get("period") == "1mo" for c in mock_manager.get_history.call_args_list))
        self.assertEqual(res.get("qualified_count"), 1)
        self.assertEqual(res.get("elite_buy_count"), 1)

    def test_04_no_1wk_for_1d_substitution_and_pdh_pdl_preserved(self):
        universe = [{"symbol": "TCS.NS", "sector": "IT"}]
        sr = _make_scan_result("TCS.NS", SignalStrength.BUY, 88.0)
        # Attach weekly candles on ohlcv_1wk to confirm reject_mismatched=True refuses 1wk for 1d
        sr.ohlcv_1wk = [OHLCV(datetime(2026, 11, 1) + timedelta(weeks=i), 100, 110, 90, 105, 1000) for i in range(25)]
        daily_candles = _make_daily_ohlcv(22, 500.0)

        mock_manager = MagicMock()
        mock_manager.is_connected.return_value = True
        mock_manager.get_live_price.return_value = 520.0
        mock_manager.get_live_quote.return_value = {"volume": 500000}
        mock_manager.last_ohlcv_status = {}
        mock_manager.paytm = None
        mock_manager.get_history.side_effect = lambda sym, interval="1d", period="3mo": daily_candles if interval == "1d" else _make_bullish_5m()

        svc = IntradayScannerService()

        def fake_scan_market(self_scanner, stock_list, mode="INTRADAY", progress_callback=None):
            self_scanner.last_scan_stats = {"universe": 1, "engine_success": 1, "no_data": 0, "errors": 0}
            return [sr]

        captured_1d = []

        def spy_eval(**kwargs):
            captured_1d.append(kwargs.get("ohlcv_1d"))
            return {"status": "WAIT", "signal": "WAIT", "reason": "Weak Trend (Mixed HTF)"}

        with patch("application.intraday_scanner_service.get_fno_symbols", return_value=universe), \
             patch("market.market_data_manager.MarketDataManager", return_value=mock_manager), \
             patch("scanner.scanner_engine.ScannerEngine.scan_market", new=fake_scan_market), \
             patch.object(svc.intraday_engine, "evaluate", side_effect=spy_eval):
            res = svc.execute_intraday_scan(timeframe="5m")

        self.assertEqual(len(captured_1d), 1)
        self.assertEqual(captured_1d[0], daily_candles)
        self.assertEqual(res.get("wait_count"), 1)


if __name__ == "__main__":
    unittest.main()

"""
Permanent regression tests proving get_live_price() and get_live_quote() are
deferred until after IntradayEngine.evaluate() and WAIT/NO_DATA early exits.

Covers:
  A. Intraday WAIT -> get_live_price=0, get_live_quote=0, MasterSignalPipeline uncalled.
  B. Intraday NO_DATA -> get_live_price=0, get_live_quote=0.
  C. Intraday BUY -> get_live_price and get_live_quote called before MasterSignalPipeline.run.
  D. Intraday SELL -> downstream behavior unchanged.
  E. Intraday WATCH -> downstream behavior preserved.
  F. Mixed 218-symbol scan -> only non-WAIT/non-NO_DATA candidates trigger quote retrieval.
  G. Quote retrieval failure -> safe fallback/error behavior preserved.
  H. Final accounting -> every symbol has exactly one terminal disposition.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from application.intraday_scanner_service import IntradayScannerService
from core.models import ScanResult
from market.data_provider import OHLCV
from ranking.scoring_rules import SignalStrength


def _make_scan_result(symbol: str, signal: SignalStrength, score: float = 85.0) -> ScanResult:
    sr = ScanResult(
        symbol=symbol,
        company_name=symbol.replace(".NS", ""),
        sector="IT",
        trend_direction="BULLISH" if signal != SignalStrength.SELL else "BEARISH",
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
    sr.ohlcv_5m = [OHLCV(datetime(2026, 11, 26, 9, 15) + timedelta(minutes=5 * i), 100, 102, 99, 101, 100000) for i in range(35)]
    sr.ohlcv_15m = sr.ohlcv_5m
    sr.ohlcv_1h = sr.ohlcv_5m
    return sr


class TestIntradayDeferLiveQuote(unittest.TestCase):

    def _run_scan(self, raw_results, universe_size=None, ie_side_effect=None, quote_side_effect=None, price_side_effect=None):
        n = universe_size if universe_size is not None else len(raw_results)
        universe = [{"symbol": f"SYM_{i:03d}.NS", "sector": "IT"} for i in range(n)]

        mock_manager = MagicMock()
        mock_manager.is_connected.return_value = True
        mock_manager.last_ohlcv_status = {}
        mock_manager.paytm = None
        mock_manager.get_history.return_value = []
        if price_side_effect is not None:
            mock_manager.get_live_price.side_effect = price_side_effect
        else:
            mock_manager.get_live_price.return_value = 1005.0
        if quote_side_effect is not None:
            mock_manager.get_live_quote.side_effect = quote_side_effect
        else:
            mock_manager.get_live_quote.return_value = {"volume": 600000}

        svc = IntradayScannerService()

        def fake_scan_market(self_scanner, stock_list, mode="INTRADAY", progress_callback=None):
            self_scanner.last_scan_stats = {"universe": n, "engine_success": len(raw_results), "no_data": 0, "errors": 0}
            return raw_results

        def default_ie(**kwargs):
            return {"status": "OK", "signal": "BUY"}

        def fake_pipeline(**kwargs):
            dec = kwargs["decision"]
            return {
                "status": "APPROVED",
                "recommended_entry": kwargs["price"],
                "stop_loss": kwargs["price"] - 10.0,
                "target_1": kwargs["price"] + 20.0,
                "target_2": kwargs["price"] + 40.0,
                "risk_reward": 2.0,
                "calibrated_confidence": 88.0,
                "decision": dec,
            }

        with patch("application.intraday_scanner_service.get_fno_symbols", return_value=universe), \
             patch("market.market_data_manager.MarketDataManager", return_value=mock_manager), \
             patch("scanner.scanner_engine.ScannerEngine.scan_market", new=fake_scan_market), \
             patch.object(svc.intraday_engine, "evaluate", side_effect=ie_side_effect or default_ie), \
             patch.object(svc.pipeline, "run", side_effect=fake_pipeline) as mock_pipe:
            res = svc.execute_intraday_scan(timeframe="5m")
        return res, mock_manager, mock_pipe

    def test_a_wait_never_calls_live_price_or_quote_or_pipeline(self):
        raw = [_make_scan_result("SYM_000.NS", SignalStrength.BUY)]
        res, mgr, pipe = self._run_scan(
            raw,
            ie_side_effect=lambda **kw: {"status": "WAIT", "signal": "WAIT", "reason": "Weak Trend (Mixed HTF)"},
        )
        mgr.get_live_price.assert_not_called()
        mgr.get_live_quote.assert_not_called()
        pipe.assert_not_called()
        self.assertEqual(res.get("wait_count"), 1)

    def test_b_no_data_never_calls_live_price_or_quote(self):
        sr = _make_scan_result("SYM_000.NS", SignalStrength.BUY)
        sr.signal = "NO_DATA"
        res, mgr, pipe = self._run_scan([sr])
        mgr.get_live_price.assert_not_called()
        mgr.get_live_quote.assert_not_called()
        pipe.assert_not_called()
        self.assertEqual(res.get("pipeline_rejected_count"), 1)

    def test_c_d_e_buy_sell_watch_fetch_price_and_quote_and_preserve_downstream(self):
        raw = [
            _make_scan_result("SYM_000.NS", SignalStrength.BUY, 90.0),
            _make_scan_result("SYM_001.NS", SignalStrength.SELL, 10.0),
            _make_scan_result("SYM_002.NS", SignalStrength.WATCH, 88.0),
        ]

        def ie_map(**kw):
            s = kw["symbol"]
            if s == "SYM_000.NS":
                return {"status": "OK", "signal": "BUY"}
            if s == "SYM_001.NS":
                return {"status": "OK", "signal": "SELL"}
            raise RuntimeError("fallback to WATCH")

        res, mgr, pipe = self._run_scan(raw, ie_side_effect=ie_map)
        self.assertEqual(mgr.get_live_price.call_count, 3)
        self.assertEqual(mgr.get_live_quote.call_count, 3)
        self.assertEqual(pipe.call_count, 3)
        self.assertEqual(res.get("elite_buy_count"), 1)
        self.assertEqual(res.get("elite_sell_count"), 1)
        self.assertEqual(res.get("qualified_count") + res.get("pipeline_rejected_count"), 3)

    def test_f_h_mixed_218_scan_defers_quotes_and_reconciles_dispositions(self):
        raw = []
        for i in range(218):
            sr = _make_scan_result(f"SYM_{i:03d}.NS", SignalStrength.BUY, 90.0 - i * 0.1)
            if i == 5:
                sr.signal = "NO_DATA"
            raw.append(sr)

        def ie_mixed(**kw):
            idx = int(kw["symbol"].split("_")[1].split(".")[0])
            if idx < 5:
                return {"status": "OK", "signal": "BUY"}
            return {"status": "WAIT", "signal": "WAIT", "reason": "Low Volume / Liquidity"}

        res, mgr, pipe = self._run_scan(raw, universe_size=218, ie_side_effect=ie_mixed)
        self.assertEqual(mgr.get_live_price.call_count, 5)
        self.assertEqual(mgr.get_live_quote.call_count, 5)
        self.assertEqual(pipe.call_count, 5)
        self.assertEqual(res.get("elite_buy_count"), 5)
        self.assertEqual(res.get("pipeline_rejected_count"), 1)
        self.assertEqual(res.get("wait_count"), 212)
        self.assertEqual(len(res.get("symbol_dispositions")), 218)

    def test_g_quote_and_price_failure_fall_back_safely(self):
        raw = [_make_scan_result("SYM_000.NS", SignalStrength.BUY, 90.0)]
        res, mgr, pipe = self._run_scan(
            raw,
            price_side_effect=RuntimeError("price down"),
            quote_side_effect=RuntimeError("quote down"),
        )
        mgr.get_live_price.assert_called_once_with("SYM_000.NS")
        mgr.get_live_quote.assert_called_once_with("SYM_000.NS")
        pipe.assert_called_once()
        # Falls back to r.price (1000.0) and r.volume (500000.0)
        self.assertEqual(pipe.call_args[1]["price"], 1000.0)
        self.assertEqual(res.get("qualified_count"), 1)


if __name__ == "__main__":
    unittest.main()

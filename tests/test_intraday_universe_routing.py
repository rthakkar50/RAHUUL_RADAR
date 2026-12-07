"""
Permanent regression tests for IntradayScannerService index & exchange universe routing.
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
from market.universe import (
    get_bse_symbols,
    get_fno_symbols,
    get_nifty50_symbols,
    get_nifty_bank_symbols,
)


def _make_scan_result(symbol: str, signal: str = "BUY"):
    return SimpleNamespace(
        symbol=symbol,
        signal=SimpleNamespace(value=signal),
        sector="Financial",
        price=1500.0,
        volume=50000,
        confidence=85.0,
        adjusted_score=78,
        total_score=78,
        trend_score=80.0,
        momentum_score=75.0,
        structure_score=78.0,
        volume_score=72.0,
        risk_score=75.0,
        relative_strength_score=70.0,
        adx_value=26.0,
        avwap_status="Above",
        trend_direction="UPTREND",
        mtf_data=None,
    )


def _make_mock_manager():
    mgr = MagicMock()
    mgr.is_connected.return_value = True
    mgr.connect.return_value = True
    mgr.pre_cache.return_value = {}
    mgr.get_history.return_value = []
    mgr.get_live_price.return_value = 1500.0
    mgr.get_live_quote.return_value = {"volume": 50000}
    return mgr


class TestIntradayUniverseRouting(unittest.TestCase):
    """Validates index & exchange routing, Stock flags, validation, and accounting."""

    def _run_mocked_scan(self, *args, signal_mode="WAIT", **kwargs):
        service = IntradayScannerService()
        service.intraday_engine = MagicMock()
        service.intraday_engine.evaluate.return_value = {"status": "APPROVED", "signal": "BUY"}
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

        captured = {"stock_list": None, "pre_cache_calls": []}
        mock_mgr = _make_mock_manager()

        def _record_pre_cache(symbols, interval=None, period=None):
            captured["pre_cache_calls"].append((list(symbols), interval, period))
            return {}

        mock_mgr.pre_cache.side_effect = _record_pre_cache

        def _fake_scan_market(stock_list, mode="INTRADAY", progress_callback=None):
            captured["stock_list"] = list(stock_list)
            return [_make_scan_result(s.symbol, signal=signal_mode) for s in stock_list]

        def _fake_ese_eval(res):
            return res

        def _fake_pee_eval(res):
            out = dict(res)
            out["Trade Quality Index"] = res.get("Score", 78)
            out["Trade Grade"] = "A"
            out["Risk Grade"] = "LOW"
            out["Entry Decision"] = "ENTER NOW"
            out["Entry Score"] = 85
            out["Expected Holding Time"] = "30m"
            out["Reason Selected"] = "Breakout"
            return out

        with (
            patch("market.market_data_manager.MarketDataManager", return_value=mock_mgr),
            patch("scanner.scanner_engine.ScannerEngine.scan_market", side_effect=_fake_scan_market),
            patch("core.elite_selection_engine.EliteSelectionEngine.evaluate", side_effect=_fake_ese_eval),
            patch("core.precision_entry_engine.PrecisionEntryEngine.evaluate", side_effect=_fake_pee_eval),
        ):
            response = service.execute_intraday_scan(*args, **kwargs)

        return service, response, captured, mock_mgr

    def _assert_accounting_reconciles(self, response, expected_total):
        self.assertEqual(response["total_universe"], expected_total)
        reconciled = (
            response["elite_buy_count"]
            + response["elite_watch_count"]
            + response["elite_sell_count"]
            + response["rank_limited_count"]
            + response["wait_count"]
            + response["pipeline_rejected_count"]
            + response["no_data_count"]
            + response["error_count"]
        )
        self.assertEqual(reconciled, expected_total)

    def test_a_b_default_and_positional_callers_use_218_fno(self):
        expected = {x["symbol"] for x in get_fno_symbols()}
        self.assertEqual(len(expected), 218)

        # Default call
        _, res1, cap1, _ = self._run_mocked_scan()
        self.assertEqual(len(cap1["stock_list"]), 218)
        self.assertEqual({s.symbol for s in cap1["stock_list"]}, expected)
        self.assertTrue(all(s.is_fno is True and s.is_nifty50 is False for s in cap1["stock_list"]))
        self._assert_accounting_reconciles(res1, 218)

        # Positional timeframe + callback
        progress_vals = []
        _, res2, cap2, _ = self._run_mocked_scan("5m", progress_vals.append)
        self.assertEqual(len(cap2["stock_list"]), 218)
        self.assertTrue(len(progress_vals) > 0)
        self._assert_accounting_reconciles(res2, 218)

    def test_c_h_nifty50_selection_and_flags(self):
        expected = {x["symbol"] for x in get_nifty50_symbols()}
        fno_set = {x["symbol"] for x in get_fno_symbols()}
        self.assertEqual(len(expected), 50)

        _, res, cap, _ = self._run_mocked_scan(timeframe="5m", index="Nifty 50", exchange="NSE")
        stocks = cap["stock_list"]
        self.assertEqual(len(stocks), 50)
        self.assertEqual({s.symbol for s in stocks}, expected)
        self.assertTrue(all(s.symbol.endswith(".NS") for s in stocks))
        self.assertTrue(all(s.is_nifty50 is True for s in stocks))
        for s in stocks:
            self.assertEqual(s.is_fno, s.symbol in fno_set)
        for syms, _, _ in cap["pre_cache_calls"]:
            self.assertEqual(set(syms), expected)
        self._assert_accounting_reconciles(res, 50)

    def test_d_i_nifty_bank_selection_and_fno_eligibility(self):
        expected = {x["symbol"] for x in get_nifty_bank_symbols()}
        fno_set = {x["symbol"] for x in get_fno_symbols()}
        self.assertEqual(len(expected), 14)

        _, res, cap, _ = self._run_mocked_scan(timeframe="5m", index="Nifty Bank", exchange="NSE")
        stocks = cap["stock_list"]
        self.assertEqual(len(stocks), 14)
        self.assertEqual({s.symbol for s in stocks}, expected)
        self.assertTrue(all(s.symbol.endswith(".NS") for s in stocks))
        for s in stocks:
            self.assertEqual(s.is_fno, s.symbol in fno_set)
            self.assertFalse(s.is_nifty50)
        for syms, _, _ in cap["pre_cache_calls"]:
            self.assertEqual(set(syms), expected)
        self._assert_accounting_reconciles(res, 14)

    def test_e_f_g_bse_all_routing_and_non_fno_buy_preserved(self):
        expected = set(get_bse_symbols())
        self.assertEqual(len(expected), 30)

        _, res, cap, _ = self._run_mocked_scan(
            timeframe="5m", index="All", exchange="BSE", signal_mode="BUY"
        )
        stocks = cap["stock_list"]
        self.assertEqual(len(stocks), 30)
        self.assertEqual({s.symbol for s in stocks}, expected)
        self.assertTrue(all(s.symbol.endswith(".BO") for s in stocks))
        self.assertFalse(any(s.symbol.endswith(".NS") for s in stocks))
        self.assertTrue(all(s.is_fno is False for s in stocks))
        for syms, _, _ in cap["pre_cache_calls"]:
            self.assertEqual(set(syms), expected)
        # Verify real FNOFilter does not reject valid BSE cash equities
        elite_results = list(res)
        self.assertEqual(len(elite_results), 10)  # capped at top 10 elite buys
        self.assertEqual(res["elite_buy_count"], 10)
        self.assertEqual(res["rank_limited_count"], 20)
        self.assertTrue(all(r["Symbol"].endswith(".BO") for r in elite_results))
        self._assert_accounting_reconciles(res, 30)

    def test_j_k_l_invalid_inputs_raise_before_market_data_calls(self):
        service = IntradayScannerService()
        invalid_cases = [
            {"index": "SENSEX", "exchange": "NSE"},
            {"index": "Nifty 200", "exchange": "NSE"},
            {"index": "All", "exchange": "MCX"},
            {"index": "Nifty 50", "exchange": "BSE"},
            {"index": "Nifty Bank", "exchange": "BSE"},
        ]
        for kwargs in invalid_cases:
            with patch("market.market_data_manager.MarketDataManager") as mock_mgr_cls:
                with self.assertRaises(ValueError):
                    service.execute_intraday_scan(**kwargs)
                mock_mgr_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()

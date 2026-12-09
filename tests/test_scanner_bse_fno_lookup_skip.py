"""
Permanent regression tests verifying ScannerEngine skips unnecessary Paytm F&O
lookups for BSE .BO cash-market stocks and explicit is_fno=False stocks while
preserving existing NSE F&O and legacy behavior.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from core.momentum_engine import MomentumEngine
from core.relative_strength_engine import RelativeStrengthEngine
from core.structure_engine import StructureEngine
from core.trend_engine import TrendEngine
from data.stocks import Stock
from ranking.score_engine import ScoreEngine
from scanner.scanner_engine import ScannerEngine


def _make_candles(count: int = 80, start_price: float = 100.0):
    base_ts = datetime(2026, 11, 20, 9, 15)
    candles = []
    for i in range(count):
        price = start_price + (i * 0.25)
        candles.append(
            SimpleNamespace(
                timestamp=base_ts + timedelta(minutes=5 * i),
                open=price - 0.1,
                high=price + 0.3,
                low=price - 0.3,
                close=price,
                volume=10000 + i * 100,
            )
        )
    return candles


def _build_scanner_with_mocks():
    data_provider = MagicMock()
    candles = _make_candles(80)
    data_provider.get_ohlcv.return_value = candles
    data_provider.get_historical.return_value = candles

    scanner = ScannerEngine(
        data_provider=data_provider,
        trend_engine=TrendEngine(),
        momentum_engine=MomentumEngine(),
        structure_engine=StructureEngine(),
        score_engine=ScoreEngine(),
        sector_engine=None,
        relative_strength_engine=RelativeStrengthEngine(),
    )
    paytm_mock = MagicMock()
    paytm_mock.get_fno_summary.return_value = {
        "total_oi": 500000,
        "oi_change_pct": 6.5,
        "pcr": 0.85,
        "max_pain": 120,
    }
    scanner.paytm_provider = paytm_mock
    return scanner, paytm_mock


class TestScannerBseFnoLookupSkip(unittest.TestCase):
    """Verifies get_fno_summary() gating in ScannerEngine.scan_market()."""

    def test_1_5_bse_bo_stock_skips_get_fno_summary_and_completes(self):
        scanner, paytm_mock = _build_scanner_with_mocks()
        bse_stock = Stock(
            symbol="RELIANCE.BO",
            company_name="RELIANCE.BO",
            sector="BSE",
            is_fno=False,
            is_nifty50=False,
        )
        results = scanner.scan_market([bse_stock], mode="INTRADAY")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].symbol, "RELIANCE.BO")
        paytm_mock.get_fno_summary.assert_not_called()

    def test_2_nse_stock_with_explicit_is_fno_false_skips_lookup(self):
        scanner, paytm_mock = _build_scanner_with_mocks()
        cash_nse = Stock(
            symbol="YESBANK.NS",
            company_name="YESBANK.NS",
            sector="Banking",
            is_fno=False,
            is_nifty50=False,
        )
        results = scanner.scan_market([cash_nse], mode="INTRADAY")
        self.assertEqual(len(results), 1)
        paytm_mock.get_fno_summary.assert_not_called()

    def test_3_6_nse_stock_with_is_fno_true_calls_get_fno_summary(self):
        scanner, paytm_mock = _build_scanner_with_mocks()
        fno_nse = Stock(
            symbol="RELIANCE.NS",
            company_name="RELIANCE.NS",
            sector="Energy",
            is_fno=True,
            is_nifty50=True,
        )
        results = scanner.scan_market([fno_nse], mode="INTRADAY")
        self.assertEqual(len(results), 1)
        paytm_mock.get_fno_summary.assert_called_once_with("RELIANCE")
        self.assertEqual(getattr(results[0], "total_oi", 0), 500000)
        self.assertEqual(getattr(results[0], "fno_bias", None), "BULLISH")

    def test_4_legacy_inputs_without_is_fno_metadata(self):
        scanner, paytm_mock = _build_scanner_with_mocks()
        legacy_nse = SimpleNamespace(symbol="TCS.NS", company_name="TCS.NS", sector="IT")
        legacy_bse = SimpleNamespace(symbol="TCS.BO", company_name="TCS.BO", sector="BSE")

        results = scanner.scan_market([legacy_nse, legacy_bse], mode="INTRADAY")
        self.assertEqual(len(results), 2)
        paytm_mock.get_fno_summary.assert_called_once_with("TCS")


if __name__ == "__main__":
    unittest.main()

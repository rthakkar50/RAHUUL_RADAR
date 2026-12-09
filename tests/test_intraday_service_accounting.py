"""
tests/test_intraday_service_accounting.py
========================================
Permanent regression tests for IntradayScannerService WAIT preservation,
pipeline rejection accounting, Elite Selection cap accounting, and final
disposition reconciliation.
"""

import os
import sys
import unittest
from datetime import datetime
from unittest.mock import patch, MagicMock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from application.intraday_scanner_service import IntradayScannerService, IntradayScanResultList
from core.models import ScanResult
from ranking.scoring_rules import SignalStrength
from market.data_provider import MarketStatus


def _make_scan_result(symbol: str, signal: SignalStrength, score: float = 85.0, conf: float = 80.0) -> ScanResult:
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
        price=100.0,
        volume=500000.0,
        signal=signal,
        timestamp=datetime.now(),
        status="RANKED",
        adx_value=28.0,
    )
    sr.adjusted_score = score
    sr.confidence = conf
    return sr


class TestIntradayServiceAccounting(unittest.TestCase):

    def _run_intraday(
        self,
        raw_results,
        universe_size=None,
        scan_stats=None,
        ie_overrides=None,
        pipeline_overrides=None,
        ese_reject=None,
        pee_reject=None,
    ):
        n = universe_size if universe_size is not None else len(raw_results)
        universe = [{"symbol": f"SYM{i:03d}.NS", "sector": "IT"} for i in range(n)]

        mock_manager = MagicMock()
        mock_manager.is_connected.return_value = True
        mock_manager.get_live_price.return_value = 100.0
        mock_manager.get_live_quote.return_value = {"volume": 500000}
        mock_manager.get_history.return_value = []
        mock_manager.last_ohlcv_status = {}
        mock_manager.paytm = None

        service = IntradayScannerService()

        def fake_scan_market(self_scanner, stock_list, mode="INTRADAY", progress_callback=None):
            if scan_stats is not None:
                self_scanner.last_scan_stats = scan_stats
            else:
                self_scanner.last_scan_stats = {
                    "universe": len(stock_list),
                    "engine_success": len(raw_results),
                    "no_data": 0,
                    "errors": 0,
                }
            return raw_results

        def fake_ie_eval(**kwargs):
            sym = kwargs["symbol"]
            if ie_overrides and sym in ie_overrides:
                return ie_overrides[sym]
            return {"status": "OK", "signal": "BUY"}

        def fake_pipeline_run(**kwargs):
            sym = kwargs["symbol"]
            if pipeline_overrides and sym in pipeline_overrides:
                return pipeline_overrides[sym]
            dec = kwargs["decision"]
            return {
                "status": "APPROVED",
                "score": 85.0,
                "calibrated_confidence": kwargs["confidence"],
                "recommended_entry": 100.0,
                "stop_loss": 95.0 if dec != "SELL" else 105.0,
                "target_1": 110.0 if dec != "SELL" else 90.0,
                "target_2": 115.0 if dec != "SELL" else 85.0,
                "risk_reward": 2.0,
                "execution_status": "READY",
                "execution_reason": "Valid",
            }

        def fake_ese_eval(item):
            if ese_reject and item["Symbol"] in ese_reject:
                return None
            return dict(item)

        def fake_pee_eval(item):
            if pee_reject and item["Symbol"] in pee_reject:
                return None
            res = dict(item)
            res["Trade Quality Index"] = res.get("Score", 85.0)
            res["Trade Grade"] = "A"
            res["Risk Grade"] = "LOW"
            res["Entry Decision"] = "ENTER NOW"
            res["Entry Score"] = 85
            res["Expected Holding Time"] = "30m"
            res["Reason Selected"] = "Breakout"
            return res

        with patch("application.intraday_scanner_service.get_fno_symbols", return_value=universe), \
             patch("market.market_data_manager.MarketDataManager", return_value=mock_manager), \
             patch("scanner.scanner_engine.ScannerEngine.scan_market", new=fake_scan_market), \
             patch.object(service.intraday_engine, "evaluate", side_effect=fake_ie_eval), \
             patch.object(service.pipeline, "run", side_effect=fake_pipeline_run), \
             patch("core.elite_selection_engine.EliteSelectionEngine.evaluate", side_effect=fake_ese_eval), \
             patch("core.precision_entry_engine.PrecisionEntryEngine.evaluate", side_effect=fake_pee_eval), \
             patch.object(service.fno_filter, "validate_for_fno", return_value=(True, "OK")):
            return service.execute_intraday_scan(timeframe="5m")

    def test_01_wait_preservation_for_upstream_buy_and_sell(self):
        """Upstream BUY and SELL overridden by IntradayEngine WAIT must remain WAIT."""
        raw = [
            _make_scan_result("SYM000.NS", SignalStrength.BUY),
            _make_scan_result("SYM001.NS", SignalStrength.SELL),
            _make_scan_result("SYM002.NS", SignalStrength.BUY),
        ]
        ie_overrides = {
            "SYM000.NS": {"status": "WAIT", "signal": "WAIT"},
            "SYM001.NS": {"status": "WAIT", "signal": "WAIT"},
            "SYM002.NS": {"status": "OK", "signal": "BUY"},
        }
        res = self._run_intraday(raw, ie_overrides=ie_overrides)
        self.assertEqual(res.get("wait_count"), 2)
        self.assertEqual(res.get("elite_buy_count"), 1)
        self.assertEqual(res.get("elite_sell_count"), 0)
        self.assertEqual(res.get("qualified_count"), 1)
        disps = res.get("symbol_dispositions")
        self.assertEqual(disps["SYM000.NS"], "WAIT")
        self.assertEqual(disps["SYM001.NS"], "WAIT")
        self.assertEqual(disps["SYM002.NS"], "ELITE_BUY")

    def test_02_pipeline_rejection_accounting_invalid_entry_sl_target(self):
        """Invalid Entry, Stop Loss, and Target are recorded as PIPELINE_REJECTED, never NO_DATA or WAIT."""
        raw = [
            _make_scan_result("SYM000.NS", SignalStrength.BUY),
            _make_scan_result("SYM001.NS", SignalStrength.BUY),
            _make_scan_result("SYM002.NS", SignalStrength.BUY),
            _make_scan_result("SYM003.NS", SignalStrength.BUY),
        ]
        pipe_overrides = {
            "SYM000.NS": {"status": "REJECTED", "recommended_entry": 0.0, "stop_loss": 95.0, "target_1": 110.0},
            "SYM001.NS": {"status": "REJECTED", "recommended_entry": 100.0, "stop_loss": 0.0, "target_1": 110.0},
            "SYM002.NS": {"status": "REJECTED", "recommended_entry": 100.0, "stop_loss": 95.0, "target_1": 0.0},
        }
        res = self._run_intraday(raw, pipeline_overrides=pipe_overrides)
        self.assertEqual(res.get("pipeline_rejected_count"), 3)
        self.assertEqual(res.get("no_data_count"), 0)
        self.assertEqual(res.get("wait_count"), 0)
        self.assertEqual(res.get("elite_buy_count"), 1)

        rej_map = {r["symbol"]: r for r in res.get("pipeline_rejected_records")}
        self.assertIn("Entry", rej_map["SYM000.NS"]["reason"])
        self.assertIn("Stop Loss", rej_map["SYM001.NS"]["reason"])
        self.assertIn("Target 1", rej_map["SYM002.NS"]["reason"])

    def test_03_pre_cap_vs_post_cap_and_rank_limited_reconciliation(self):
        """Pre-cap vs post-cap counts, rank_limited_count, NO_DATA, ERROR, and full invariant."""
        # Universe = 40: 15 BUY, 2 SELL, 12 WATCH, 3 WAIT, 3 ESE_REJECT, 3 NO_DATA, 2 ERROR
        raw = []
        ie_overrides = {}
        ese_reject = set()
        for i in range(15):
            sym = f"SYM{i:03d}.NS"
            raw.append(_make_scan_result(sym, SignalStrength.BUY, score=90.0 - i))
            ie_overrides[sym] = {"status": "OK", "signal": "BUY"}
        for i in range(15, 17):
            sym = f"SYM{i:03d}.NS"
            raw.append(_make_scan_result(sym, SignalStrength.SELL, score=20.0))
            ie_overrides[sym] = {"status": "OK", "signal": "SELL"}
        for i in range(17, 29):
            sym = f"SYM{i:03d}.NS"
            raw.append(_make_scan_result(sym, SignalStrength.WATCH, score=60.0))
            ie_overrides[sym] = {"status": "OK", "signal": "WATCH"}
        for i in range(29, 32):
            sym = f"SYM{i:03d}.NS"
            raw.append(_make_scan_result(sym, SignalStrength.BUY))
            ie_overrides[sym] = {"status": "WAIT", "signal": "WAIT"}
        for i in range(32, 35):
            sym = f"SYM{i:03d}.NS"
            raw.append(_make_scan_result(sym, SignalStrength.BUY))
            ie_overrides[sym] = {"status": "OK", "signal": "BUY"}
            ese_reject.add(sym)

        res = self._run_intraday(
            raw,
            universe_size=40,
            scan_stats={"universe": 40, "engine_success": 35, "no_data": 3, "errors": 2},
            ie_overrides=ie_overrides,
            ese_reject=ese_reject,
        )

        self.assertEqual(res.get("pre_cap_buy_count"), 15)
        self.assertEqual(res.get("pre_cap_watch_count"), 12)
        self.assertEqual(res.get("pre_cap_sell_count"), 2)

        self.assertEqual(res.get("elite_buy_count"), 10)
        self.assertEqual(res.get("elite_watch_count"), 10)
        self.assertEqual(res.get("elite_sell_count"), 2)
        self.assertEqual(res.get("buy_count"), 10)
        self.assertEqual(res.get("watch_count"), 10)
        self.assertEqual(res.get("sell_count"), 2)
        self.assertEqual(res.get("qualified_count"), 22)
        self.assertEqual(len(res), 22)

        self.assertEqual(res.get("rank_limited_count"), 7)  # 5 BUY + 2 WATCH
        self.assertEqual(res.get("wait_count"), 3)
        self.assertEqual(res.get("pipeline_rejected_count"), 3)
        self.assertEqual(res.get("no_data_count"), 3)
        self.assertEqual(res.get("error_count"), 2)

        # Master Disposition Invariant
        total_accounted = (
            res.get("elite_buy_count")
            + res.get("elite_watch_count")
            + res.get("elite_sell_count")
            + res.get("rank_limited_count")
            + res.get("wait_count")
            + res.get("pipeline_rejected_count")
            + res.get("no_data_count")
            + res.get("error_count")
        )
        self.assertEqual(total_accounted, 40)
        self.assertEqual(total_accounted, res.get("total_universe"))

        # Unique dispositions
        self.assertEqual(len(res.get("symbol_dispositions")), 35)

    def test_04_empty_and_partial_scan_results(self):
        """Empty scan with NO_DATA and ERROR maintains exact invariants."""
        res = self._run_intraday(
            [],
            universe_size=10,
            scan_stats={"universe": 10, "engine_success": 0, "no_data": 7, "errors": 3},
        )
        self.assertEqual(res.get("total_universe"), 10)
        self.assertEqual(res.get("total_scanned"), 0)
        self.assertEqual(res.get("qualified_count"), 0)
        self.assertEqual(res.get("no_data_count"), 7)
        self.assertEqual(res.get("error_count"), 3)
        self.assertEqual(res.get("pipeline_rejected_count"), 0)
        self.assertEqual(res.get("rank_limited_count"), 0)
        self.assertEqual(res.get("wait_count"), 0)

    def test_05_ui_counts_match_elite_counts(self):
        """IntradayScannerPage UI stat labels and table rows match final elite counts."""
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from ui.pages.intraday_scanner_page import IntradayScannerPage

        app = QApplication.instance() or QApplication([])
        raw = [_make_scan_result(f"SYM{i:03d}.NS", SignalStrength.BUY, score=90.0 - i) for i in range(14)]
        res = self._run_intraday(raw)

        page = IntradayScannerPage()
        page.on_scan_completed(res, "")
        self.assertEqual(page.table.rowCount(), 10)
        self.assertEqual(page.lbl_stat_total.text(), "Total Symbols: 10")
        self.assertEqual(page.lbl_stat_buy.text(), "BUY: 10")
        self.assertEqual(page.lbl_stat_watch.text(), "WATCH: 0")
        self.assertEqual(page.lbl_stat_sell.text(), "SELL: 0")

    def test_06_wait_fallback_eliminated_across_all_empty_and_valid_ohlcv_cases(self):
        """
        Verify IntradayEngine WAIT is unconditionally preserved across all 5 cases:
        A. Upstream BUY + IntradayEngine WAIT + valid OHLCV
        B. Upstream SELL + IntradayEngine WAIT + valid OHLCV
        C. Upstream BUY + IntradayEngine WAIT + empty OHLCV
        D. Upstream SELL + IntradayEngine WAIT + empty OHLCV
        E. Unmocked IntradayEngine.evaluate() on empty OHLCV [] (Insufficient Intraday Data)
        Plus positive control: genuine directional IntradayEngine BUY reaches pipeline.
        """
        from datetime import timedelta
        from market.data_provider import OHLCV

        start_ts = datetime(2026, 10, 30, 9, 15)
        valid_ohlcv = [
            OHLCV(
                timestamp=start_ts + timedelta(minutes=5 * i),
                open=100.0 + i * 0.5,
                high=100.0 + i * 0.5 + (3.0 if i == 34 else 1.0),
                low=100.0 + i * 0.5 - 0.5,
                close=100.0 + i * 0.5 + (2.5 if i == 34 else 0.5),
                volume=300000 if i == 34 else 100000,
            )
            for i in range(35)
        ]

        # Cases A-D (mocked IntradayEngine returning WAIT with valid or empty OHLCV)
        for case_name, sig, ohlcv in [
            ("A_buy_valid_wait", SignalStrength.BUY, valid_ohlcv),
            ("B_sell_valid_wait", SignalStrength.SELL, valid_ohlcv),
            ("C_buy_empty_wait", SignalStrength.BUY, []),
            ("D_sell_empty_wait", SignalStrength.SELL, []),
        ]:
            with self.subTest(case=case_name):
                raw = [_make_scan_result("SYM000.NS", sig, score=88.0)]
                mock_manager = MagicMock()
                mock_manager.is_connected.return_value = True
                mock_manager.get_live_price.return_value = 100.0
                mock_manager.get_live_quote.return_value = {"volume": 500000}
                mock_manager.get_history.return_value = ohlcv
                mock_manager.last_ohlcv_status = {}
                mock_manager.paytm = None

                service = IntradayScannerService()

                def fake_scan_market(self_scanner, stock_list, mode="INTRADAY", progress_callback=None):
                    self_scanner.last_scan_stats = {
                        "universe": len(stock_list),
                        "engine_success": len(raw),
                        "no_data": 0,
                        "errors": 0,
                    }
                    return raw

                with patch("application.intraday_scanner_service.get_fno_symbols", return_value=[{"symbol": "SYM000.NS", "sector": "IT"}]), \
                     patch("market.market_data_manager.MarketDataManager", return_value=mock_manager), \
                     patch("scanner.scanner_engine.ScannerEngine.scan_market", new=fake_scan_market), \
                     patch("strategy.intraday_engine.IntradayEngine.evaluate", return_value={"status": "WAIT", "signal": "WAIT", "reason": "Insufficient Intraday Data" if not ohlcv else "Setup Conditions Not Met"}), \
                     patch("core.master_signal_pipeline.MasterSignalPipeline.run") as mock_pipeline_run:
                    res = service.execute_intraday_scan(timeframe="5m")

                mock_pipeline_run.assert_not_called()
                self.assertEqual(res.get("qualified_count"), 0)
                self.assertEqual(res.get("buy_count"), 0)
                self.assertEqual(res.get("sell_count"), 0)
                self.assertEqual(res.get("wait_count"), 1)
                self.assertEqual(res.get("symbol_dispositions").get("SYM000.NS"), "WAIT")

        # Case E: Unmocked IntradayEngine.evaluate() on empty OHLCV [] + upstream BUY & SELL
        raw_e = [
            _make_scan_result("SYM000.NS", SignalStrength.BUY, score=90.0),
            _make_scan_result("SYM001.NS", SignalStrength.SELL, score=89.0),
        ]
        mock_manager_e = MagicMock()
        mock_manager_e.is_connected.return_value = True
        mock_manager_e.get_live_price.return_value = 100.0
        mock_manager_e.get_live_quote.return_value = {"volume": 500000}
        mock_manager_e.get_history.return_value = []
        mock_manager_e.last_ohlcv_status = {}
        mock_manager_e.paytm = None

        service_e = IntradayScannerService()

        def fake_scan_market_e(self_scanner, stock_list, mode="INTRADAY", progress_callback=None):
            self_scanner.last_scan_stats = {
                "universe": len(stock_list),
                "engine_success": len(raw_e),
                "no_data": 0,
                "errors": 0,
            }
            return raw_e

        with patch("application.intraday_scanner_service.get_fno_symbols", return_value=[{"symbol": "SYM000.NS", "sector": "IT"}, {"symbol": "SYM001.NS", "sector": "IT"}]), \
             patch("market.market_data_manager.MarketDataManager", return_value=mock_manager_e), \
             patch("scanner.scanner_engine.ScannerEngine.scan_market", new=fake_scan_market_e), \
             patch("core.master_signal_pipeline.MasterSignalPipeline.run") as mock_pipeline_run_e:
            res_e = service_e.execute_intraday_scan(timeframe="5m")

        mock_pipeline_run_e.assert_not_called()
        self.assertEqual(res_e.get("qualified_count"), 0)
        self.assertEqual(res_e.get("wait_count"), 2)
        self.assertEqual(res_e.get("symbol_dispositions"), {"SYM000.NS": "WAIT", "SYM001.NS": "WAIT"})

        # Positive control: genuine directional IntradayEngine BUY with valid OHLCV still reaches MasterSignalPipeline
        res_pos = self._run_intraday([_make_scan_result("SYM000.NS", SignalStrength.BUY, score=88.0)])
        self.assertEqual(res_pos.get("qualified_count"), 1)
        self.assertEqual(res_pos.get("elite_buy_count"), 1)
        self.assertEqual(res_pos.get("wait_count"), 0)


if __name__ == "__main__":
    unittest.main()

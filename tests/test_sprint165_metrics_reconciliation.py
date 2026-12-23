import unittest
from unittest.mock import MagicMock, patch
from application.swing_scanner_service import SwingScannerService
from core.models import ScanResult
from ranking.scoring_rules import SignalStrength

class TestSprint165MetricsReconciliation(unittest.TestCase):
    def test_sprint165_scanner_metrics_reconciliation_formulas(self):
        """Verify SPRINT-165 metrics reconciliation formulas."""
        manager = MagicMock()
        manager.paytm = None
        manager.yahoo = None
        manager.connect.return_value = True
        manager.pre_cache.return_value = True
        manager.last_ohlcv_status = {}
        service = SwingScannerService(market_data_manager=manager)
        universe = [
            {"symbol": "RELIANCE.NS", "sector": "ENERGY", "mcap": "Large Cap"},
            {"symbol": "TCS.NS", "sector": "IT", "mcap": "Large Cap"},
        ]
        raw_results = [
            ScanResult(
                symbol="RELIANCE.NS",
                company_name="Reliance Industries",
                sector="ENERGY",
                trend_direction="BULLISH",
                trend_score=25.0,
                momentum_score=20.0,
                structure_score=75.0,
                volume_score=60.0,
                volatility_score=0.0,
                relative_strength_score=65.0,
                risk_score=50.0,
                mtf_score=80.0,
                total_score=88.0,
                price=2500.0,
                volume=1500000.0,
                signal=SignalStrength.BUY,
                timestamp=None,
            ),
        ]
        raw_results[0].adjusted_score = 88.0
        raw_results[0].reasons = ["Synthetic scanner test result"]

        def fake_scan_market(self_scanner, stock_list, mode="SWING", progress_callback=None):
            self_scanner.last_scan_stats = {
                "universe": len(stock_list),
                "engine_success": len(raw_results),
                "no_data": 1,
                "errors": 0,
            }
            return raw_results

        def fake_pipeline_run(**kwargs):
            return {
                "status": "APPROVED",
                "score": 85.0,
                "calibrated_confidence": kwargs["confidence"],
                "recommended_entry": 100.0,
                "stop_loss": 95.0,
                "target_1": 110.0,
                "target_2": 115.0,
                "execution_status": "READY",
                "execution_reason": "Valid",
                "reasons": [],
                "trend": {"score": 25.0},
                "momentum": {"score": 20.0},
                "sector_rotation": {"score": 60.0},
                "volume": {"score": 60.0},
                "risk": {"score": 60.0},
            }

        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=universe), \
             patch.object(service.pipeline, "run", side_effect=fake_pipeline_run), \
             patch("scanner.scanner_engine.ScannerEngine.scan_market", new=fake_scan_market):
            res = service.execute_swing_scan(exchange="NSE")
        
        tot_universe = res.get("total_universe", 0)
        tot_scanned = res.get("total_scanned", 0)
        qualified = res.get("qualified_count", 0)
        filter_rejected = res.get("filter_rejected_count", 0)
        no_data = res.get("no_data_count", 0)
        rejected = res.get("rejected_count", 0)
        
        # Formula 1: qualified_count + filter_rejected_count == total_scanned
        self.assertEqual(
            qualified + filter_rejected, tot_scanned,
            f"Formula 1 Failure: qualified({qualified}) + filter_rejected({filter_rejected}) != total_scanned({tot_scanned})"
        )
        
        # Formula 2: total_scanned + no_data_count == total_universe
        self.assertEqual(
            tot_scanned + no_data, tot_universe,
            f"Formula 2 Failure: total_scanned({tot_scanned}) + no_data({no_data}) != total_universe({tot_universe})"
        )
        
        # Formula 3: filter_rejected_count + no_data_count == rejected_count
        self.assertEqual(
            filter_rejected + no_data, rejected,
            f"Formula 3 Failure: filter_rejected({filter_rejected}) + no_data({no_data}) != rejected({rejected})"
        )
        
        # Master Identity: total_universe == qualified + filter_rejected + no_data
        self.assertEqual(
            tot_universe, qualified + filter_rejected + no_data,
            "Master Identity Failure: total_universe != qualified + filter_rejected + no_data"
        )

if __name__ == "__main__":
    unittest.main()

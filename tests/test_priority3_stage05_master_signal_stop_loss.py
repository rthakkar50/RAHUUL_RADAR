"""
Priority 3 Stage 05: Isolated unit tests for MasterSignalPipeline fail-closed
Stop Loss validation on optimizer failure and invalid Stop Loss outputs.
"""

import math
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.master_signal_pipeline import MasterSignalPipeline


def _base_collected():
    return {
        "trend": {"score": 82.0},
        "momentum": {"score": 78.0},
        "volume": {"score": 80.0},
        "structure": {"score": 75.0, "current_structure": "Confirmed"},
        "risk": {"score": 80.0},
        "relative_strength": {"score": 85.0},
        "sector_rotation": {"score": 75.0},
        "adaptive_strategy": {"score": 80.0},
        "master_ai": {"score": 85.0},
    }


def _base_kwargs(price=1000.0):
    return {
        "symbol": "RELIANCE",
        "price": price,
        "atr": 15.0,
        "timeframe": "15m",
        "risk_reward": 2.0,
        "structure": {"details": {}},
    }


def _make_mock_optimizer(rec_entry=1000.0, sl_value=970.0, targets=(1060.0, 1090.0, 1120.0), sl_exc=None):
    opt = MagicMock()
    opt.evaluate_entry.return_value = None
    opt.calculate_entry_score.return_value = 85.0
    opt.recommend_entry.return_value = rec_entry
    if sl_exc is not None:
        opt.recommend_stop_loss.side_effect = sl_exc
    else:
        opt.recommend_stop_loss.return_value = sl_value
    opt.recommend_targets.return_value = targets
    return opt


def _make_mock_srre(recommendation="APPROVE", rr_ratio=2.0):
    srre = MagicMock()
    srre.evaluate.return_value = SimpleNamespace(
        rr_ratio=rr_ratio,
        reasons=["Good R:R"],
        recommendation=recommendation,
        risk_score=80.0,
    )
    return srre


class TestMasterSignalPipelineStopLossFailClosed(unittest.TestCase):
    @patch("core.risk_reward_engine.RiskRewardEngine")
    @patch("core.smart_entry_optimizer.SmartEntryOptimizer")
    def test_01_optimizer_succeeds_for_buy_entry(self, mock_opt_cls, mock_srre_cls):
        mock_opt_cls.return_value = _make_mock_optimizer(rec_entry=1000.0, sl_value=975.0)
        mock_srre_cls.return_value = _make_mock_srre("APPROVE", 2.4)

        pipeline = MasterSignalPipeline()
        report = []
        mapped = {"confidence": 85.0}
        res = pipeline._run_entry(
            _base_collected(), _base_kwargs(1000.0), "BUY", 82.0, 85.0, 100.0, report, mapped
        )

        self.assertFalse(res["entry_rejected"])
        self.assertEqual(res["decision"], "BUY")
        self.assertEqual(res["sl_level"], 975.0)
        self.assertEqual(res["weighted_score"], 82.0)
        self.assertEqual(res["confidence"], 85.0)

    @patch("core.risk_reward_engine.RiskRewardEngine")
    @patch("core.smart_entry_optimizer.SmartEntryOptimizer")
    def test_02_optimizer_succeeds_for_sell_entry(self, mock_opt_cls, mock_srre_cls):
        mock_opt_cls.return_value = _make_mock_optimizer(
            rec_entry=1000.0, sl_value=1025.0, targets=(950.0, 925.0, 900.0)
        )
        mock_srre_cls.return_value = _make_mock_srre("APPROVE", 2.0)

        pipeline = MasterSignalPipeline()
        report = []
        mapped = {"confidence": 82.0}
        res = pipeline._run_entry(
            _base_collected(), _base_kwargs(1000.0), "SELL", 80.0, 82.0, 100.0, report, mapped
        )

        self.assertFalse(res["entry_rejected"])
        self.assertEqual(res["decision"], "SELL")
        self.assertEqual(res["sl_level"], 1025.0)
        self.assertEqual(res["weighted_score"], 80.0)
        self.assertEqual(res["confidence"], 82.0)

    @patch("core.risk_reward_engine.RiskRewardEngine")
    @patch("core.smart_entry_optimizer.SmartEntryOptimizer")
    def test_03_optimizer_exception_fails_closed_for_buy_and_sell(self, mock_opt_cls, mock_srre_cls):
        mock_srre_cls.return_value = _make_mock_srre("APPROVE", 2.0)
        for side in ("BUY", "SELL"):
            with self.subTest(side=side):
                mock_opt_cls.return_value = _make_mock_optimizer(
                    sl_exc=RuntimeError("Optimizer crashed")
                )
                pipeline = MasterSignalPipeline()
                report = []
                mapped = {"confidence": 85.0}
                res = pipeline._run_entry(
                    _base_collected(), _base_kwargs(1000.0), side, 82.0, 85.0, 100.0, report, mapped
                )

                self.assertTrue(res["entry_rejected"])
                self.assertEqual(res["decision"], "WAIT")
                self.assertIsNone(res["sl_level"])
                self.assertEqual(res["weighted_score"], 0.0)
                self.assertEqual(res["confidence"], 0.0)
                self.assertIn("Stop Loss optimizer failed", res["rejection_reason"])
                self.assertTrue(any("Stop Loss optimizer failed" in r for r in pipeline.rejection_reasons))

    @patch("core.risk_reward_engine.RiskRewardEngine")
    @patch("core.smart_entry_optimizer.SmartEntryOptimizer")
    def test_04_to_07_invalid_stop_loss_values_rejected(self, mock_opt_cls, mock_srre_cls):
        mock_srre_cls.return_value = _make_mock_srre("APPROVE", 2.0)
        invalid_cases = [
            ("missing_none", "BUY", None),
            ("zero", "BUY", 0.0),
            ("negative", "BUY", -50.0),
            ("nan", "BUY", math.nan),
            ("pos_inf", "BUY", math.inf),
            ("neg_inf", "BUY", -math.inf),
            ("bool_true", "BUY", True),
            ("buy_sl_above_entry", "BUY", 1010.0),
            ("buy_sl_equal_entry", "BUY", 1000.0),
            ("sell_sl_below_entry", "SELL", 990.0),
            ("sell_sl_equal_entry", "SELL", 1000.0),
            ("sell_zero", "SELL", 0.0),
            ("sell_nan", "SELL", math.nan),
        ]

        for label, side, bad_sl in invalid_cases:
            with self.subTest(case=label):
                mock_opt_cls.return_value = _make_mock_optimizer(rec_entry=1000.0, sl_value=bad_sl)
                pipeline = MasterSignalPipeline()
                report = []
                mapped = {"confidence": 85.0}
                res = pipeline._run_entry(
                    _base_collected(), _base_kwargs(1000.0), side, 82.0, 85.0, 100.0, report, mapped
                )
                self.assertTrue(res["entry_rejected"], f"Expected rejection for {label}")
                self.assertEqual(res["decision"], "WAIT")
                self.assertIsNone(res["sl_level"])
                self.assertEqual(res["weighted_score"], 0.0)
                self.assertEqual(res["confidence"], 0.0)
                self.assertTrue(len(pipeline.rejection_reasons) >= 1)

    @patch("core.risk_reward_engine.RiskRewardEngine")
    @patch("core.smart_entry_optimizer.SmartEntryOptimizer")
    def test_08_run_never_returns_executable_entry_on_invalid_stop_loss(self, mock_opt_cls, mock_srre_cls):
        mock_opt_cls.return_value = _make_mock_optimizer(
            sl_exc=ValueError("ATR missing")
        )
        mock_srre_cls.return_value = _make_mock_srre("APPROVE", 2.0)

        pipeline = MasterSignalPipeline()
        with patch.object(pipeline, "_run_validation", return_value=(_base_collected(), 84.0, {"confidence": 84.0}, "SUCCESS")), \
             patch.object(pipeline, "_run_false_signal", return_value=None), \
             patch.object(pipeline, "_run_mtf", return_value={
                 "status": "OK",
                 "alignment_status": "ALIGNED",
                 "alignment_score": 100.0,
                 "alignment_report": [],
                 "confidence": 84.0,
             }):
            out = pipeline.run(decision="BUY", confidence=84.0, **_base_kwargs(1000.0))

        self.assertEqual(out["status"], "REJECTED")
        self.assertEqual(out["decision"], "WAIT")
        self.assertIsNone(out["stop_loss"])
        self.assertEqual(out["score"], 0.0)
        self.assertEqual(out["confidence"], 0.0)
        self.assertIn("Stop Loss optimizer failed", out["reason"])

    @patch("core.risk_reward_engine.RiskRewardEngine")
    @patch("core.smart_entry_optimizer.SmartEntryOptimizer")
    def test_09_watch_and_non_entry_behavior_preserved(self, mock_opt_cls, mock_srre_cls):
        mock_opt_cls.return_value = _make_mock_optimizer(
            sl_exc=RuntimeError("No SL needed for WATCH")
        )
        mock_srre_cls.return_value = _make_mock_srre("APPROVE", 2.0)

        pipeline = MasterSignalPipeline()
        report = []
        mapped = {"confidence": 60.0}
        res = pipeline._run_entry(
            _base_collected(), _base_kwargs(1000.0), "WATCH", 60.0, 60.0, 50.0, report, mapped
        )

        self.assertFalse(res["entry_rejected"])
        self.assertEqual(res["decision"], "WATCH")
        self.assertEqual(res["weighted_score"], 60.0)
        self.assertEqual(res["confidence"], 60.0)

    def test_10_live_risk_engine_still_rejects_zero_stop_loss_downstream(self):
        from core.live_risk_engine import LiveRiskEngine, OrderRiskRequest, RiskDecision
        engine = LiveRiskEngine.get_instance()
        req = OrderRiskRequest(
            symbol="RELIANCE",
            action="BUY",
            quantity=10,
            price=1000.0,
            stop_loss=0.0,
        )
        res = engine.validate_order(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)


if __name__ == "__main__":
    unittest.main()

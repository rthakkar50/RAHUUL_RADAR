import unittest
from types import SimpleNamespace

from strategy.uts.position_sizing_engine import PositionSizingResult
from strategy.uts.risk_gate import UTSRiskGateResult
from strategy.uts.trade_plan_engine import TradePlanResult
from strategy.uts.trade_readiness import TradeReadinessEngine


def trade_plan(status="READY", decision="BUY"):
    return TradePlanResult(
        status=status,
        decision=decision,
        symbol="TEST",
        entry_timeframe="5m",
        signal_id="UTS-001",
        entry=100.0,
        stop_loss=95.0,
        target_1=110.0,
        target_2=115.0,
        risk_per_unit=5.0,
        reward_per_unit=10.0,
        rr_ratio=2.0,
        risk_score=80,
        execution_eligible=False,
        risk_approved=False,
        reasons=("trade plan ready",),
    )


def strategy_result(status="READY", decision="BUY", plan=None):
    signal = SimpleNamespace(signal_id="UTS-SIGNAL-001")
    return SimpleNamespace(
        status=status,
        decision=decision,
        symbol="TEST",
        entry_timeframe="5m",
        signal=signal,
        trade_plan=plan or trade_plan(status="READY" if decision in {"BUY", "SELL"} else "NO_TRADE", decision=decision),
        reasons=("strategy ready",),
    )


def sizing_result(status="READY", decision="BUY"):
    return PositionSizingResult(
        status=status,
        decision=decision,
        symbol="TEST",
        entry_timeframe="5m",
        signal_id="UTS-001",
        account_id="PAYTM:ACC123",
        quantity=100,
        quantity_step=25,
        equity_value=100000.0,
        risk_pct=0.5,
        risk_budget=500.0,
        risk_per_quantity_unit=5.0,
        estimated_risk=500.0,
        unused_risk_budget=0.0,
        entry=100.0,
        stop_loss=95.0,
        execution_eligible=False,
        risk_approved=False,
        reasons=("sizing ready",),
    )


def gate_result(
    status="APPROVED",
    decision="BUY",
    risk_approved=True,
    execution_eligible=False,
):
    return UTSRiskGateResult(
        status=status,
        decision=decision,
        symbol="TEST",
        account_id="PAYTM:ACC123",
        product="I",
        requested_quantity=100,
        approved_quantity=100 if status == "APPROVED" else 0,
        quantity_step=25,
        estimated_risk=500.0,
        risk_budget=500.0,
        risk_approved=risk_approved,
        execution_eligible=execution_eligible,
        risk_check_decision="APPROVED" if status == "APPROVED" else "REJECTED",
        reasons=("live risk approval",),
        warnings=(),
    )


class StubStrategyController:
    def __init__(self, result=None, exception=None):
        self.result = result or strategy_result()
        self.exception = exception
        self.kwargs = None

    def evaluate(self, **kwargs):
        self.kwargs = kwargs
        if self.exception:
            raise self.exception
        return self.result


class StubPositionSizer:
    def __init__(self, result=None, exception=None):
        self.result = result or sizing_result()
        self.exception = exception
        self.kwargs = None

    def calculate(self, **kwargs):
        self.kwargs = kwargs
        if self.exception:
            raise self.exception
        return self.result


class StubRiskGate:
    def __init__(self, result=None, exception=None):
        self.result = result or gate_result()
        self.exception = exception
        self.kwargs = None

    def evaluate(self, **kwargs):
        self.kwargs = kwargs
        if self.exception:
            raise self.exception
        return self.result


class TestUTSTradeReadinessEngine(unittest.TestCase):
    def setUp(self):
        self.controller = StubStrategyController()
        self.sizer = StubPositionSizer()
        self.gate = StubRiskGate()
        self.engine = TradeReadinessEngine(
            strategy_controller=self.controller,
            position_sizing_engine=self.sizer,
            risk_gate=self.gate,
        )

    def evaluate(self, **kwargs):
        values = {
            "symbol": "test",
            "timeframe_candles": {"1h": [], "15m": [], "5m": []},
            "required_timeframes": ("1h", "15m", "5m"),
            "entry_timeframe": "5m",
            "equity_snapshot": object(),
            "expected_account_id": "PAYTM:ACC123",
            "point_value_per_quantity_unit": 1.0,
            "quantity_step": 25,
            "product": "I",
            "sector": "BANK",
            "order_type": "LIMIT",
        }
        values.update(kwargs)
        return self.engine.evaluate(**values)

    def test_complete_pipeline_returns_approved_non_executable_readiness(self):
        result = self.evaluate()
        self.assertEqual(result.status, "APPROVED")
        self.assertEqual(result.decision, "BUY")
        self.assertTrue(result.risk_approved)
        self.assertFalse(result.execution_eligible)
        self.assertEqual(result.approved_quantity if hasattr(result, "approved_quantity") else result.risk_gate.approved_quantity, 100)
        self.assertEqual(self.controller.kwargs["symbol"], "TEST")
        self.assertEqual(self.sizer.kwargs["expected_account_id"], "PAYTM:ACC123")
        self.assertEqual(self.gate.kwargs["product"], "I")

    def test_watch_signal_skips_sizing_and_risk_gate(self):
        self.controller.result = strategy_result(status="READY", decision="WATCH")
        result = self.evaluate()
        self.assertEqual(result.status, "NO_TRADE")
        self.assertIsNone(result.position_sizing)
        self.assertIsNone(result.risk_gate)
        self.assertIsNone(self.sizer.kwargs)
        self.assertIsNone(self.gate.kwargs)

    def test_incomplete_strategy_skips_sizing_and_risk_gate(self):
        self.controller.result = strategy_result(status="INCOMPLETE", decision="NO_TRADE")
        result = self.evaluate()
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIsNone(self.sizer.kwargs)
        self.assertIsNone(self.gate.kwargs)

    def test_strategy_rejected_does_not_reach_sizing(self):
        self.controller.result = strategy_result(status="REJECTED", decision="NO_TRADE")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(result.position_sizing)
        self.assertIsNone(self.sizer.kwargs)

    def test_non_ready_trade_plan_skips_sizing(self):
        self.controller.result = strategy_result(
            status="READY",
            decision="BUY",
            plan=trade_plan(status="REJECTED"),
        )
        result = self.evaluate()
        self.assertEqual(result.status, "NO_TRADE")
        self.assertIsNone(self.sizer.kwargs)

    def test_position_sizing_rejection_skips_final_gate(self):
        self.sizer.result = sizing_result(status="REJECTED")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNotNone(result.position_sizing)
        self.assertIsNone(result.risk_gate)
        self.assertIsNone(self.gate.kwargs)

    def test_position_sizing_direction_mismatch_skips_final_gate(self):
        self.sizer.result = sizing_result(decision="SELL")
        result = self.evaluate()
        self.assertEqual(result.status, "NO_TRADE")
        self.assertIsNone(self.gate.kwargs)

    def test_live_risk_gate_rejection_blocks_readiness(self):
        self.gate.result = gate_result(status="REJECTED", risk_approved=False)
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertFalse(result.risk_approved)
        self.assertFalse(result.execution_eligible)

    def test_live_risk_gate_cannot_authorize_execution(self):
        self.gate.result = gate_result(execution_eligible=True)
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertFalse(result.execution_eligible)
        self.assertFalse(result.risk_approved)

    def test_live_risk_gate_must_set_risk_approved(self):
        self.gate.result = gate_result(risk_approved=False)
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")

    def test_strategy_exception_fails_closed(self):
        self.controller.exception = RuntimeError("strategy error")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(result.strategy_result)
        self.assertIsNone(self.sizer.kwargs)

    def test_position_sizer_exception_fails_closed(self):
        self.sizer.exception = RuntimeError("sizing error")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(result.position_sizing)
        self.assertIsNone(self.gate.kwargs)

    def test_risk_gate_exception_fails_closed(self):
        self.gate.exception = RuntimeError("risk gate error")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(result.risk_gate)
        self.assertFalse(result.risk_approved)

    def test_missing_account_identity_fails_before_strategy(self):
        result = self.evaluate(expected_account_id="")
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.controller.kwargs)

    def test_symbol_and_timeframe_are_normalized(self):
        self.evaluate(symbol=" test ", entry_timeframe=" 5M ")
        self.assertEqual(self.controller.kwargs["symbol"], "TEST")
        self.assertEqual(self.controller.kwargs["entry_timeframe"], "5m")

    def test_dependencies_are_mandatory(self):
        with self.assertRaises(ValueError):
            TradeReadinessEngine(
                strategy_controller=None,
                position_sizing_engine=self.sizer,
                risk_gate=self.gate,
            )
        with self.assertRaises(ValueError):
            TradeReadinessEngine(
                strategy_controller=self.controller,
                position_sizing_engine=None,
                risk_gate=self.gate,
            )
        with self.assertRaises(ValueError):
            TradeReadinessEngine(
                strategy_controller=self.controller,
                position_sizing_engine=self.sizer,
                risk_gate=None,
            )


if __name__ == "__main__":
    unittest.main()

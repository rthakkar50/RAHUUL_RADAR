import unittest
from dataclasses import replace

from core.live_risk_engine import RiskCheckResult, RiskDecision, SizingMethod
from strategy.uts.position_sizing_engine import PositionSizingResult
from strategy.uts.risk_gate import UTSRiskGate
from strategy.uts.trade_plan_engine import TradePlanResult


def plan(decision="BUY", status="READY"):
    entry = 100.0
    stop = 95.0 if decision == "BUY" else 105.0
    return TradePlanResult(
        status=status,
        decision=decision,
        symbol="TEST",
        entry_timeframe="5m",
        signal_id="UTS-PLAN-001",
        entry=entry,
        stop_loss=stop,
        target_1=110.0 if decision == "BUY" else 90.0,
        target_2=115.0 if decision == "BUY" else 85.0,
        risk_per_unit=5.0,
        reward_per_unit=10.0,
        rr_ratio=2.0,
        risk_score=80,
        execution_eligible=False,
        risk_approved=False,
        reasons=("fixture",),
    )


def sizing(
    *,
    decision="BUY",
    quantity=100,
    quantity_step=25,
    account_id="PAYTM:ACC123",
    status="READY",
    risk_per_unit=5.0,
    risk_budget=500.0,
    execution_eligible=False,
    risk_approved=False,
):
    return PositionSizingResult(
        status=status,
        decision=decision,
        symbol="TEST",
        entry_timeframe="5m",
        signal_id="UTS-PLAN-001",
        account_id=account_id,
        quantity=quantity,
        quantity_step=quantity_step,
        equity_value=100000.0,
        risk_pct=0.5,
        risk_budget=risk_budget,
        risk_per_quantity_unit=risk_per_unit,
        estimated_risk=risk_per_unit * quantity,
        unused_risk_budget=risk_budget - (risk_per_unit * quantity),
        entry=100.0,
        stop_loss=95.0 if decision == "BUY" else 105.0,
        execution_eligible=execution_eligible,
        risk_approved=risk_approved,
        reasons=("fixture",),
    )


class StubLiveRiskEngine:
    def __init__(self, result=None, exception=None):
        self.result = result or RiskCheckResult(
            decision=RiskDecision.APPROVED,
            approved_quantity=100,
            reasons=["Existing risk checks passed."],
            warnings=[],
        )
        self.exception = exception
        self.request = None

    def validate_order(self, request):
        self.request = request
        if self.exception:
            raise self.exception
        return self.result


class TestUTSRiskGate(unittest.TestCase):
    def test_live_risk_approval_is_reported_without_execution(self):
        live = StubLiveRiskEngine()
        gate = UTSRiskGate(live)
        result = gate.evaluate(
            plan=plan(),
            sizing=sizing(),
            expected_account_id="PAYTM:ACC123",
            product="I",
            sector="BANK",
            order_type="LIMIT",
        )
        self.assertEqual(result.status, "APPROVED")
        self.assertEqual(result.decision, "BUY")
        self.assertEqual(result.approved_quantity, 100)
        self.assertTrue(result.risk_approved)
        self.assertFalse(result.execution_eligible)
        self.assertEqual(live.request.sizing_method, SizingMethod.FIXED_QUANTITY)
        self.assertEqual(live.request.quantity, 100)
        self.assertEqual(live.request.account_id, "PAYTM:ACC123")
        self.assertEqual(live.request.product, "I")
        self.assertEqual(live.request.order_type, "LIMIT")

    def test_valid_live_margin_reduction_is_accepted_within_budget(self):
        live = StubLiveRiskEngine(RiskCheckResult(
            decision=RiskDecision.REDUCED,
            approved_quantity=75,
            reasons=["Quantity reduced due to available margin."],
            warnings=["Margin limit applied."],
        ))
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=sizing(),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "APPROVED")
        self.assertEqual(result.approved_quantity, 75)
        self.assertEqual(result.estimated_risk, 375.0)
        self.assertEqual(result.warnings, ("Margin limit applied.",))

    def test_live_risk_rejection_blocks_candidate(self):
        live = StubLiveRiskEngine(RiskCheckResult(
            decision=RiskDecision.REJECTED,
            approved_quantity=0,
            reasons=["KILL SWITCH ACTIVE"],
            warnings=[],
        ))
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=sizing(),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertEqual(result.decision, "NO_TRADE")
        self.assertFalse(result.risk_approved)
        self.assertEqual(result.approved_quantity, 0)

    def test_reduced_quantity_must_preserve_instrument_step(self):
        live = StubLiveRiskEngine(RiskCheckResult(
            decision=RiskDecision.REDUCED,
            approved_quantity=80,
            reasons=[],
            warnings=[],
        ))
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=sizing(quantity_step=25),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertIn("quantity step", result.reasons[0])

    def test_final_quantity_must_remain_within_uts_risk_budget(self):
        live = StubLiveRiskEngine(RiskCheckResult(
            decision=RiskDecision.APPROVED,
            approved_quantity=100,
            reasons=[],
            warnings=[],
        ))
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=sizing(risk_per_unit=6.0, risk_budget=500.0),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertEqual(result.approved_quantity, 0)

    def test_account_mismatch_blocks_before_live_risk_call(self):
        live = StubLiveRiskEngine()
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=sizing(account_id="PAYTM:OTHER"),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(live.request)

    def test_product_mapping_is_explicit_and_limited(self):
        live = StubLiveRiskEngine()
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=sizing(),
            expected_account_id="PAYTM:ACC123",
            product="N",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(live.request)

    def test_non_ready_trade_plan_blocks_before_live_risk_call(self):
        live = StubLiveRiskEngine()
        result = UTSRiskGate(live).evaluate(
            plan=plan(status="REJECTED"),
            sizing=sizing(),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "NO_TRADE")
        self.assertIsNone(live.request)

    def test_non_ready_position_sizing_blocks_before_live_risk_call(self):
        live = StubLiveRiskEngine()
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=sizing(status="REJECTED"),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "NO_TRADE")
        self.assertIsNone(live.request)

    def test_unexpected_upstream_approval_flags_fail_closed(self):
        live = StubLiveRiskEngine()
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=sizing(risk_approved=True),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(live.request)

    def test_live_risk_exception_fails_closed(self):
        live = StubLiveRiskEngine(exception=RuntimeError("broker unavailable"))
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=sizing(),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertFalse(result.risk_approved)

    def test_new_sell_entry_rejection_is_preserved(self):
        live = StubLiveRiskEngine(RiskCheckResult(
            decision=RiskDecision.REJECTED,
            approved_quantity=0,
            reasons=["SELL blocked: No confirmed position exists for TEST."],
            warnings=[],
        ))
        result = UTSRiskGate(live).evaluate(
            plan=plan("SELL"),
            sizing=sizing(decision="SELL"),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertFalse(result.risk_approved)
        self.assertFalse(result.execution_eligible)


    def test_risk_percentage_above_half_percent_is_rejected(self):
        live = StubLiveRiskEngine()
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=replace(sizing(), risk_pct=0.51, risk_budget=510.0, estimated_risk=500.0),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(live.request)

    def test_sizing_entry_must_match_trade_plan(self):
        live = StubLiveRiskEngine()
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=replace(sizing(), entry=101.0),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(live.request)

    def test_sizing_stop_must_match_trade_plan(self):
        live = StubLiveRiskEngine()
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=replace(sizing(), stop_loss=94.0),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(live.request)

    def test_risk_budget_must_match_equity_and_risk_percentage(self):
        live = StubLiveRiskEngine()
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=replace(sizing(), risk_budget=450.0, unused_risk_budget=-50.0),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(live.request)

    def test_estimated_risk_must_match_quantity_and_risk_per_unit(self):
        live = StubLiveRiskEngine()
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=replace(sizing(), estimated_risk=450.0),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(live.request)

    def test_risk_decision_enum_is_returned_as_plain_value(self):
        live = StubLiveRiskEngine()
        result = UTSRiskGate(live).evaluate(
            plan=plan(),
            sizing=sizing(),
            expected_account_id="PAYTM:ACC123",
            product="I",
        )
        self.assertEqual(result.risk_check_decision, "APPROVED")

    def test_invalid_engine_is_rejected_at_construction(self):
        with self.assertRaises(ValueError):
            UTSRiskGate(None)


if __name__ == "__main__":
    unittest.main()

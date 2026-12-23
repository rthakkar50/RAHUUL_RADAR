import unittest
from datetime import datetime, timedelta, timezone

from core.live_risk_engine import VerifiedEquitySnapshot
from strategy.uts.position_sizing_engine import (
    MAX_UTS_RISK_PCT,
    PositionSizingConfig,
    PositionSizingEngine,
)
from strategy.uts.trade_plan_engine import TradePlanResult


NOW = datetime(2026, 3, 4, 10, 15, tzinfo=timezone.utc)


def plan(
    *,
    status="READY",
    decision="BUY",
    entry=100.0,
    stop_loss=95.0,
    execution_eligible=False,
    risk_approved=False,
):
    return TradePlanResult(
        status=status,
        decision=decision,
        symbol="TEST",
        entry_timeframe="5m",
        signal_id="UTS-PLAN-001",
        entry=entry,
        stop_loss=stop_loss,
        target_1=entry + 10 if decision == "BUY" else entry - 10,
        target_2=entry + 15 if decision == "BUY" else entry - 15,
        risk_per_unit=abs(entry - stop_loss),
        reward_per_unit=abs((entry + 10 if decision == "BUY" else entry - 10) - entry),
        rr_ratio=2.0,
        risk_score=80,
        execution_eligible=execution_eligible,
        risk_approved=risk_approved,
        reasons=("fixture",),
    )


def snapshot(
    *,
    account_id="PAYTM:ACC123",
    equity=100000.0,
    source="CERTIFIED_BROKER_EQUITY",
    retrieved_at=NOW,
    broker_timestamp=NOW,
    data_availability="AVAILABLE",
    validation_status="VERIFIED",
):
    return VerifiedEquitySnapshot(
        account_id=account_id,
        equity_value=equity,
        source=source,
        retrieved_at=retrieved_at.isoformat(),
        broker_timestamp=broker_timestamp.isoformat() if broker_timestamp else None,
        provenance={"provider": "fixture", "snapshot_id": "test-snapshot"},
        data_availability=data_availability,
        validation_status=validation_status,
        max_staleness_seconds=60.0,
    )


class TestUTSPositionSizingEngine(unittest.TestCase):
    def setUp(self):
        self.engine = PositionSizingEngine()
        self.equity = snapshot()

    def calculate(self, **kwargs):
        values = {
            "plan": plan(),
            "equity_snapshot": self.equity,
            "expected_account_id": "PAYTM:ACC123",
            "point_value_per_quantity_unit": 1.0,
            "quantity_step": 1,
            "now_dt": NOW,
        }
        values.update(kwargs)
        return self.engine.calculate(**values)

    def test_default_risk_cap_is_exactly_point_five_percent(self):
        self.assertEqual(MAX_UTS_RISK_PCT, __import__("decimal").Decimal("0.50"))
        self.assertEqual(PositionSizingConfig().risk_pct, MAX_UTS_RISK_PCT)

    def test_equity_based_position_size_respects_risk_budget(self):
        result = self.calculate()
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.decision, "BUY")
        self.assertEqual(result.quantity, 100)
        self.assertEqual(result.equity_value, 100000.0)
        self.assertEqual(result.risk_pct, 0.5)
        self.assertEqual(result.risk_budget, 500.0)
        self.assertEqual(result.estimated_risk, 500.0)
        self.assertEqual(result.unused_risk_budget, 0.0)
        self.assertFalse(result.execution_eligible)
        self.assertFalse(result.risk_approved)

    def test_quantity_is_rounded_down_to_instrument_step(self):
        result = self.calculate(quantity_step=25)
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.quantity, 100)
        self.assertEqual(result.quantity % 25, 0)
        self.assertLessEqual(result.estimated_risk, result.risk_budget)

    def test_point_value_changes_quantity_for_derivative_multiplier(self):
        result = self.calculate(point_value_per_quantity_unit=10.0)
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.quantity, 10)
        self.assertEqual(result.estimated_risk, 500.0)

    def test_max_quantity_cap_is_respected(self):
        result = self.calculate(max_quantity=35, quantity_step=5)
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.quantity, 35)
        self.assertEqual(result.estimated_risk, 175.0)

    def test_sell_trade_uses_distance_above_entry(self):
        result = self.calculate(
            plan=plan(decision="SELL", entry=100.0, stop_loss=105.0),
        )
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.decision, "SELL")
        self.assertEqual(result.quantity, 100)
        self.assertEqual(result.estimated_risk, 500.0)

    def test_insufficient_budget_for_minimum_lot_rejects(self):
        small_equity = snapshot(equity=5000.0)
        result = self.calculate(
            equity_snapshot=small_equity,
            quantity_step=10,
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertEqual(result.quantity, 0)

    def test_non_ready_trade_plan_blocks_sizing(self):
        result = self.calculate(plan=plan(status="REJECTED", decision="NO_TRADE"))
        self.assertEqual(result.status, "NO_TRADE")
        self.assertEqual(result.quantity, 0)

    def test_trade_plan_with_approval_flags_fails_closed(self):
        result = self.calculate(
            plan=plan(execution_eligible=True, risk_approved=True),
        )
        self.assertEqual(result.status, "NO_TRADE")
        self.assertEqual(result.quantity, 0)

    def test_account_mismatch_rejects_snapshot(self):
        result = self.calculate(
            equity_snapshot=snapshot(account_id="PAYTM:OTHER"),
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertEqual(result.quantity, 0)

    def test_stale_equity_snapshot_is_rejected(self):
        result = self.calculate(
            equity_snapshot=snapshot(retrieved_at=NOW - timedelta(seconds=90)),
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertEqual(result.quantity, 0)

    def test_synthetic_equity_is_not_accepted_for_uts_sizing(self):
        result = self.calculate(
            equity_snapshot=snapshot(source="SYNTHETIC_TEST_EQUITY"),
        )
        self.assertEqual(result.status, "REJECTED")

    def test_broker_timestamp_is_mandatory(self):
        result = self.calculate(
            equity_snapshot=snapshot(broker_timestamp=None),
        )
        self.assertEqual(result.status, "REJECTED")

    def test_invalid_snapshot_type_is_rejected_without_exception(self):
        result = self.calculate(equity_snapshot={"equity_value": 100000})
        self.assertEqual(result.status, "REJECTED")
        self.assertEqual(result.quantity, 0)

    def test_invalid_point_value_is_rejected(self):
        for value in (0, -1, float("nan"), float("inf")):
            with self.subTest(value=value):
                result = self.calculate(point_value_per_quantity_unit=value)
                self.assertEqual(result.status, "REJECTED")

    def test_invalid_quantity_step_is_rejected(self):
        for value in (0, -1, 1.5, True):
            with self.subTest(value=value):
                result = self.calculate(quantity_step=value)
                self.assertEqual(result.status, "REJECTED")

    def test_invalid_max_quantity_is_rejected(self):
        for value in (0, -1, 1.5, True):
            with self.subTest(value=value):
                result = self.calculate(max_quantity=value)
                self.assertEqual(result.status, "REJECTED")

    def test_zero_distance_or_wrong_stop_geometry_is_rejected(self):
        result = self.calculate(plan=plan(entry=100.0, stop_loss=100.0))
        self.assertEqual(result.status, "REJECTED")
        result = self.calculate(plan=plan(entry=100.0, stop_loss=105.0))
        self.assertEqual(result.status, "REJECTED")

    def test_custom_risk_pct_cannot_exceed_point_five_percent(self):
        with self.assertRaises(ValueError):
            PositionSizingConfig(risk_pct=0.51)
        with self.assertRaises(ValueError):
            PositionSizingConfig(risk_pct=0)
        self.assertEqual(PositionSizingConfig(risk_pct=0.25).risk_pct, __import__("decimal").Decimal("0.25"))

    def test_account_snapshot_must_be_verified_and_available(self):
        for data in (
            snapshot(data_availability="UNAVAILABLE"),
            snapshot(validation_status="UNVERIFIED"),
        ):
            with self.subTest(data=data):
                result = self.calculate(equity_snapshot=data)
                self.assertEqual(result.status, "REJECTED")

    def test_future_snapshot_time_is_rejected(self):
        future = NOW + timedelta(seconds=20)
        result = self.calculate(
            equity_snapshot=snapshot(retrieved_at=future, broker_timestamp=future),
        )
        self.assertEqual(result.status, "REJECTED")


if __name__ == "__main__":
    unittest.main()

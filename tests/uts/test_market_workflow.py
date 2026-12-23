import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from strategy.uts.market_data_adapter import UTSMarketDataResult, UTSMarketDataRequest
from strategy.uts.market_workflow import UTSMarketWorkflow
from strategy.uts.trade_readiness import TradeReadinessResult


NOW = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)
REQUIRED = ("1h", "15m", "5m")


def market_data_result(
    *,
    status="READY",
    symbol="TEST",
    timeframe_candles=None,
    candle_counts=None,
    provenance=None,
    missing=(),
):
    candles = timeframe_candles or {name: [{"timestamp": NOW, "close": 100.0}] for name in REQUIRED}
    counts = candle_counts or {name: len(candles.get(name, [])) for name in REQUIRED}
    metadata = provenance or {
        name: {"provider": "PaytmMoney", "timestamp_type_used": "open", "fallback_used": False}
        for name in REQUIRED
    }
    return UTSMarketDataResult(
        status=status,
        symbol=symbol,
        required_timeframes=REQUIRED,
        timeframe_candles=candles,
        provenance=metadata,
        missing_timeframes=tuple(missing),
        candle_counts=counts,
        reasons=("market data validated",),
    )


def readiness_result(
    *,
    status="APPROVED",
    decision="BUY",
    symbol="TEST",
    entry_timeframe="5m",
    risk_approved=True,
    execution_eligible=False,
    gate_status="APPROVED",
    gate_risk_approved=True,
    gate_execution_eligible=False,
    approved_quantity=25,
):
    plan = SimpleNamespace(status="READY", decision=decision, signal_id="UTS-SIG-1")
    sizing = SimpleNamespace(status="READY", decision=decision, quantity=50, signal_id="UTS-SIG-1")
    gate = SimpleNamespace(
        status=gate_status,
        decision=decision,
        risk_approved=gate_risk_approved,
        execution_eligible=gate_execution_eligible,
        approved_quantity=approved_quantity,
    )
    return TradeReadinessResult(
        status=status,
        decision=decision,
        symbol=symbol,
        entry_timeframe=entry_timeframe,
        signal_id="UTS-SIG-1",
        strategy_result=None,
        trade_plan=plan,
        position_sizing=sizing,
        risk_gate=gate,
        risk_approved=risk_approved,
        execution_eligible=execution_eligible,
        reasons=("risk readiness checked",),
    )


class FakeMarketDataAdapter:
    def __init__(self, result=None, exception=None):
        self.result = result or market_data_result()
        self.exception = exception
        self.kwargs = None

    def fetch(self, **kwargs):
        self.kwargs = kwargs
        if self.exception:
            raise self.exception
        return self.result


class FakeReadinessEngine:
    def __init__(self, result=None, exception=None):
        self.result = result or readiness_result()
        self.exception = exception
        self.kwargs = None

    def evaluate(self, **kwargs):
        self.kwargs = kwargs
        if self.exception:
            raise self.exception
        return self.result


class TestUTSMarketWorkflow(unittest.TestCase):
    def setUp(self):
        self.adapter = FakeMarketDataAdapter()
        self.readiness = FakeReadinessEngine()
        self.workflow = UTSMarketWorkflow(
            market_data_adapter=self.adapter,
            trade_readiness_engine=self.readiness,
        )
        self.requests = {
            name: UTSMarketDataRequest(
                interval=name,
                period="5d",
                fetch_method="get_intraday",
                min_candles=1,
                timestamp_type="open",
            )
            for name in REQUIRED
        }

    def evaluate(self, **kwargs):
        values = {
            "symbol": " test ",
            "timeframe_requests": self.requests,
            "required_timeframes": REQUIRED,
            "entry_timeframe": "5M",
            "equity_snapshot": object(),
            "expected_account_id": "PAYTM:ACC123",
            "point_value_per_quantity_unit": 1.0,
            "quantity_step": 25,
            "product": "I",
            "sector": "BANK",
            "order_type": "LIMIT",
            "now_dt": NOW,
        }
        values.update(kwargs)
        return self.workflow.evaluate(**values)

    def test_complete_market_to_readiness_flow_returns_approved_non_executable(self):
        result = self.evaluate()
        self.assertEqual(result.status, "APPROVED")
        self.assertEqual(result.decision, "BUY")
        self.assertTrue(result.risk_approved)
        self.assertFalse(result.execution_eligible)
        self.assertIs(result.market_data, self.adapter.result)
        self.assertIs(result.readiness, self.readiness.result)
        self.assertEqual(self.adapter.kwargs["symbol"], "TEST")
        self.assertEqual(self.readiness.kwargs["symbol"], "TEST")
        self.assertEqual(self.readiness.kwargs["timeframe_candles"], self.adapter.result.timeframe_candles)
        self.assertEqual(self.readiness.kwargs["entry_timeframe"], "5m")
        self.assertEqual(self.adapter.kwargs["now_dt"], NOW)

    def test_incomplete_market_data_skips_strategy_and_risk_readiness(self):
        self.adapter.result = market_data_result(status="INCOMPLETE", missing=("15m",))
        result = self.evaluate()
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertEqual(result.decision, "NO_TRADE")
        self.assertIsNone(result.readiness)
        self.assertIsNone(self.readiness.kwargs)

    def test_market_data_fetch_exception_fails_closed(self):
        self.adapter.exception = RuntimeError("provider down")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertFalse(result.risk_approved)
        self.assertFalse(result.execution_eligible)
        self.assertIsNone(self.readiness.kwargs)

    def test_ready_status_with_missing_timeframe_candles_is_rejected(self):
        self.adapter.result = market_data_result(
            timeframe_candles={"1h": [{"close": 1}], "15m": [], "5m": [{"close": 1}]},
        )
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_ready_status_with_inconsistent_candle_count_is_rejected(self):
        self.adapter.result = market_data_result(candle_counts={"1h": 2, "15m": 1, "5m": 1})
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_ready_status_without_verified_timestamp_provenance_is_rejected(self):
        metadata = {
            "1h": {"provider": "PaytmMoney", "timestamp_type_used": "open"},
            "15m": {"provider": "PaytmMoney"},
            "5m": {"provider": "PaytmMoney", "timestamp_type_used": "open"},
        }
        self.adapter.result = market_data_result(provenance=metadata)
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_readiness_exception_fails_closed(self):
        self.readiness.exception = RuntimeError("readiness failure")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIs(result.market_data, self.adapter.result)
        self.assertIsNone(result.readiness)
        self.assertFalse(result.execution_eligible)

    def test_readiness_no_trade_is_not_promoted_to_approval(self):
        self.readiness.result = readiness_result(
            status="NO_TRADE",
            decision="NO_TRADE",
            risk_approved=False,
            gate_status="REJECTED",
            gate_risk_approved=False,
            approved_quantity=0,
        )
        result = self.evaluate()
        self.assertEqual(result.status, "NO_TRADE")
        self.assertEqual(result.decision, "NO_TRADE")
        self.assertFalse(result.risk_approved)
        self.assertFalse(result.execution_eligible)

    def test_inconsistent_approved_readiness_is_rejected(self):
        for changes in (
            {"execution_eligible": True},
            {"risk_approved": False},
            {"gate_status": "REJECTED"},
            {"gate_risk_approved": False},
            {"gate_execution_eligible": True},
            {"approved_quantity": 0},
            {"approved_quantity": 75},
        ):
            with self.subTest(changes=changes):
                self.readiness.result = readiness_result(**changes)
                result = self.evaluate()
                self.assertEqual(result.status, "REJECTED")
                self.assertFalse(result.risk_approved)
                self.assertFalse(result.execution_eligible)

    def test_readiness_symbol_or_timeframe_mismatch_is_rejected(self):
        self.readiness.result = readiness_result(symbol="OTHER")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertFalse(result.risk_approved)

    def test_entry_timeframe_must_be_required(self):
        with self.assertRaises(ValueError):
            self.evaluate(entry_timeframe="1m")

    def test_required_timeframes_must_be_unique(self):
        with self.assertRaises(ValueError):
            self.evaluate(required_timeframes=("1h", "15m", "1H"))

    def test_missing_account_identity_blocks_before_market_fetch(self):
        result = self.evaluate(expected_account_id="")
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.adapter.kwargs)
        self.assertIsNone(self.readiness.kwargs)

    def test_dependencies_are_mandatory(self):
        with self.assertRaises(ValueError):
            UTSMarketWorkflow(market_data_adapter=None, trade_readiness_engine=self.readiness)
        with self.assertRaises(ValueError):
            UTSMarketWorkflow(market_data_adapter=self.adapter, trade_readiness_engine=None)


if __name__ == "__main__":
    unittest.main()

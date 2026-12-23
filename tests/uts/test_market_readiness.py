import unittest
from datetime import datetime, timezone
from dataclasses import replace
from types import SimpleNamespace

from strategy.uts.market_data_adapter import UTSMarketDataRequest, UTSMarketDataResult
from strategy.uts.market_readiness import UTSMarketReadinessEngine
from strategy.uts.position_sizing_engine import PositionSizingResult
from strategy.uts.risk_gate import UTSRiskGateResult
from strategy.uts.trade_plan_engine import TradePlanResult
from strategy.uts.trade_readiness import TradeReadinessResult


NOW = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)
REQUIRED = ("1h", "15m", "5m")
ACCOUNT = "PAYTM:ACCOUNT-1"


def make_market_data(
    *,
    status="READY",
    symbol="TEST",
    required=REQUIRED,
    timeframe_candles=None,
    candle_counts=None,
    provenance=None,
    missing=(),
):
    candles = timeframe_candles or {
        name: [
            {
                "timestamp": NOW,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.5,
                "volume": 1000,
            },
            {
                "timestamp": NOW,
                "open": 100.5,
                "high": 102.0,
                "low": 100.0,
                "close": 101.5,
                "volume": 1100,
            },
        ]
        for name in required
    }
    counts = candle_counts or {name: len(candles.get(name, [])) for name in required}
    metadata = provenance or {
        name: {
            "provider": "PaytmMoney",
            "fallback_used": False,
            "timestamp_type_used": "close",
            "raw_candle_count": len(candles.get(name, [])),
            "closed_candle_count": len(candles.get(name, [])),
        }
        for name in required
    }
    return UTSMarketDataResult(
        status=status,
        symbol=symbol,
        required_timeframes=tuple(required),
        timeframe_candles=candles,
        provenance=metadata,
        missing_timeframes=tuple(missing),
        candle_counts=counts,
        reasons=("closed market data validated",),
    )


def make_readiness(
    *,
    status="APPROVED",
    decision="BUY",
    symbol="TEST",
    entry_timeframe="5m",
    account_id=ACCOUNT,
    quantity=50,
    quantity_step=25,
    approved_quantity=25,
    risk_approved=True,
    execution_eligible=False,
):
    plan = TradePlanResult(
        status="READY",
        decision=decision,
        symbol=symbol,
        entry_timeframe=entry_timeframe,
        signal_id="UTS-SIGNAL-1",
        entry=100.0,
        stop_loss=99.0 if decision == "BUY" else 101.0,
        target_1=102.0 if decision == "BUY" else 98.0,
        target_2=103.0 if decision == "BUY" else 97.0,
        risk_per_unit=1.0,
        reward_per_unit=2.0,
        rr_ratio=2.0,
        risk_score=80,
        execution_eligible=False,
        risk_approved=False,
        reasons=("trade plan ready",),
    )
    sizing = PositionSizingResult(
        status="READY",
        decision=decision,
        symbol=symbol,
        entry_timeframe=entry_timeframe,
        signal_id="UTS-SIGNAL-1",
        account_id=account_id,
        quantity=quantity,
        quantity_step=quantity_step,
        equity_value=100000.0,
        risk_pct=0.50,
        risk_budget=500.0,
        risk_per_quantity_unit=10.0,
        estimated_risk=500.0,
        unused_risk_budget=0.0,
        entry=100.0,
        stop_loss=plan.stop_loss,
        execution_eligible=False,
        risk_approved=False,
        reasons=("0.50 percent verified-equity sizing",),
    )
    gate = UTSRiskGateResult(
        status="APPROVED",
        decision=decision,
        symbol=symbol,
        account_id=account_id,
        product="I",
        requested_quantity=quantity,
        approved_quantity=approved_quantity,
        quantity_step=quantity_step,
        estimated_risk=250.0,
        risk_budget=500.0,
        risk_approved=True,
        execution_eligible=False,
        risk_check_decision="APPROVED",
        reasons=("LiveRiskEngine approved quantity",),
        warnings=(),
    )
    return TradeReadinessResult(
        status=status,
        decision=decision,
        symbol=symbol,
        entry_timeframe=entry_timeframe,
        signal_id="UTS-SIGNAL-1",
        strategy_result=None,
        trade_plan=plan if status == "APPROVED" else None,
        position_sizing=sizing if status == "APPROVED" else None,
        risk_gate=gate if status == "APPROVED" else None,
        risk_approved=risk_approved,
        execution_eligible=execution_eligible,
        reasons=("risk readiness evaluated",),
    )


class FakeMarketDataAdapter:
    def __init__(self, result=None, exception=None):
        self.result = result if result is not None else make_market_data()
        self.exception = exception
        self.kwargs = None

    def fetch(self, **kwargs):
        self.kwargs = kwargs
        if self.exception:
            raise self.exception
        return self.result


class FakeTradeReadinessEngine:
    def __init__(self, result=None, exception=None):
        self.result = result if result is not None else make_readiness()
        self.exception = exception
        self.kwargs = None

    def evaluate(self, **kwargs):
        self.kwargs = kwargs
        if self.exception:
            raise self.exception
        return self.result


class TestUTSMarketReadinessEngine(unittest.TestCase):
    def setUp(self):
        self.adapter = FakeMarketDataAdapter()
        self.readiness = FakeTradeReadinessEngine()
        self.engine = UTSMarketReadinessEngine(
            market_data_adapter=self.adapter,
            trade_readiness_engine=self.readiness,
        )
        self.requests = {
            timeframe: UTSMarketDataRequest(
                interval=timeframe,
                period="5d",
                fetch_method="get_intraday",
                min_candles=1,
                timestamp_type="close",
            )
            for timeframe in REQUIRED
        }

    def evaluate(self, **overrides):
        values = {
            "symbol": " test ",
            "timeframe_requests": self.requests,
            "required_timeframes": REQUIRED,
            "entry_timeframe": "5M",
            "equity_snapshot": object(),
            "expected_account_id": ACCOUNT,
            "point_value_per_quantity_unit": 1.0,
            "quantity_step": 25,
            "product": "I",
            "sector": "BANK",
            "order_type": "MARKET",
            "now_dt": NOW,
        }
        values.update(overrides)
        return self.engine.evaluate(**values)

    def test_valid_market_data_and_live_risk_approval_returns_non_executable_approval(self):
        result = self.evaluate()
        self.assertEqual(result.status, "APPROVED")
        self.assertEqual(result.decision, "BUY")
        self.assertTrue(result.risk_approved)
        self.assertFalse(result.execution_eligible)
        self.assertEqual(result.provider_by_timeframe, {name: "PaytmMoney" for name in REQUIRED})
        self.assertIs(result.market_data, self.adapter.result)
        self.assertIs(result.trade_readiness, self.readiness.result)
        self.assertEqual(self.adapter.kwargs["symbol"], "TEST")
        self.assertEqual(self.readiness.kwargs["symbol"], "TEST")
        self.assertEqual(self.readiness.kwargs["entry_timeframe"], "5m")
        self.assertEqual(
            self.readiness.kwargs["timeframe_candles"],
            self.adapter.result.timeframe_candles,
        )

    def test_incomplete_market_data_skips_strategy_sizing_and_risk(self):
        self.adapter.result = make_market_data(status="INCOMPLETE", missing=("15m",))
        result = self.evaluate()
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertEqual(result.decision, "NO_TRADE")
        self.assertIsNone(result.trade_readiness)
        self.assertIsNone(self.readiness.kwargs)

    def test_market_data_fetch_exception_fails_closed(self):
        self.adapter.exception = RuntimeError("provider unavailable")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertFalse(result.risk_approved)
        self.assertFalse(result.execution_eligible)
        self.assertIsNone(self.readiness.kwargs)

    def test_wrong_market_data_result_type_is_rejected(self):
        self.adapter.result = SimpleNamespace(status="READY")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_market_data_symbol_mismatch_is_rejected(self):
        self.adapter.result = make_market_data(symbol="OTHER")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_market_data_timeframe_set_mismatch_is_rejected(self):
        self.adapter.result = make_market_data(required=("1h", "15m"))
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_ready_result_with_missing_candles_is_rejected(self):
        candles = {
            "1h": [{"close": 1}],
            "15m": [],
            "5m": [{"close": 1}],
        }
        self.adapter.result = make_market_data(timeframe_candles=candles)
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_candle_count_mismatch_is_rejected(self):
        self.adapter.result = make_market_data(
            candle_counts={"1h": 1, "15m": 2, "5m": 2}
        )
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_missing_or_unknown_provider_identity_is_rejected(self):
        for provider in ("", "UNKNOWN"):
            with self.subTest(provider=provider):
                metadata = {
                    name: dict(meta)
                    for name, meta in make_market_data().provenance.items()
                }
                metadata["15m"]["provider"] = provider
                self.adapter.result = make_market_data(provenance=metadata)
                result = self.evaluate()
                self.assertEqual(result.status, "REJECTED")
                self.assertIsNone(self.readiness.kwargs)

    def test_invalid_fallback_flag_is_rejected(self):
        metadata = {
            name: dict(meta)
            for name, meta in make_market_data().provenance.items()
        }
        metadata["15m"].pop("fallback_used")
        self.adapter.result = make_market_data(provenance=metadata)
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_fallback_is_blocked_by_default(self):
        metadata = {
            name: dict(meta)
            for name, meta in make_market_data().provenance.items()
        }
        metadata["15m"]["fallback_used"] = True
        self.adapter.result = make_market_data(provenance=metadata)
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertFalse(result.risk_approved)
        self.assertIsNone(self.readiness.kwargs)

    def test_explicit_fallback_allowance_can_proceed(self):
        metadata = {
            name: dict(meta)
            for name, meta in make_market_data().provenance.items()
        }
        metadata["15m"]["provider"] = "YahooFinance"
        metadata["15m"]["fallback_used"] = True
        self.adapter.result = make_market_data(provenance=metadata)
        result = self.evaluate(allow_fallback=True)
        self.assertEqual(result.status, "APPROVED")
        self.assertEqual(result.provider_by_timeframe["15m"], "YahooFinance")

    def test_missing_timestamp_semantics_is_rejected(self):
        metadata = {
            name: dict(meta)
            for name, meta in make_market_data().provenance.items()
        }
        metadata["5m"]["timestamp_type_used"] = "unknown"
        self.adapter.result = make_market_data(provenance=metadata)
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_closed_candle_provenance_count_must_match(self):
        metadata = {
            name: dict(meta)
            for name, meta in make_market_data().provenance.items()
        }
        metadata["1h"]["closed_candle_count"] = 999
        self.adapter.result = make_market_data(provenance=metadata)
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_provider_allowlist_rejects_unapproved_source(self):
        allowlist = {name: ("PaytmMoney",) for name in REQUIRED}
        allowlist["1h"] = ("YahooFinance",)
        result = self.evaluate(allowed_providers_by_timeframe=allowlist)
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_provider_allowlist_requires_each_timeframe(self):
        with self.assertRaises(ValueError):
            self.evaluate(allowed_providers_by_timeframe={"1h": ("PaytmMoney",)})

    def test_provider_allowlist_must_not_be_empty(self):
        allowlist = {name: ("PaytmMoney",) for name in REQUIRED}
        allowlist["5m"] = ()
        with self.assertRaises(ValueError):
            self.evaluate(allowed_providers_by_timeframe=allowlist)

    def test_mixed_providers_can_be_used_when_each_is_valid(self):
        metadata = {
            name: dict(meta)
            for name, meta in make_market_data().provenance.items()
        }
        metadata["1h"]["provider"] = "YahooFinance"
        self.adapter.result = make_market_data(provenance=metadata)
        result = self.evaluate()
        self.assertEqual(result.status, "APPROVED")
        self.assertEqual(result.provider_by_timeframe["1h"], "YahooFinance")

    def test_single_provider_policy_can_block_mixed_sources(self):
        metadata = {
            name: dict(meta)
            for name, meta in make_market_data().provenance.items()
        }
        metadata["1h"]["provider"] = "YahooFinance"
        self.adapter.result = make_market_data(provenance=metadata)
        result = self.evaluate(require_single_provider=True)
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.readiness.kwargs)

    def test_trade_readiness_exception_fails_closed(self):
        self.readiness.exception = RuntimeError("readiness unavailable")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertTrue(result.provider_by_timeframe)
        self.assertFalse(result.risk_approved)
        self.assertFalse(result.execution_eligible)

    def test_wrong_trade_readiness_result_type_is_rejected(self):
        self.readiness.result = SimpleNamespace(status="APPROVED", decision="BUY")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertFalse(result.risk_approved)

    def test_no_trade_readiness_is_not_promoted_to_approval(self):
        self.readiness.result = make_readiness(
            status="NO_TRADE",
            decision="NO_TRADE",
            risk_approved=False,
        )
        result = self.evaluate()
        self.assertEqual(result.status, "NO_TRADE")
        self.assertEqual(result.decision, "NO_TRADE")
        self.assertFalse(result.risk_approved)
        self.assertFalse(result.execution_eligible)

    def test_approved_readiness_must_not_be_execution_eligible(self):
        self.readiness.result = replace(make_readiness(), execution_eligible=True)
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertFalse(result.execution_eligible)
        self.assertFalse(result.risk_approved)

    def test_approved_readiness_must_contain_typed_trade_plan_sizing_and_gate(self):
        invalid_results = (
            replace(make_readiness(), trade_plan=None),
            replace(make_readiness(), position_sizing=None),
            replace(make_readiness(), risk_gate=None),
        )
        for readiness in invalid_results:
            with self.subTest(readiness=readiness):
                self.readiness.result = readiness
                result = self.evaluate()
                self.assertEqual(result.status, "REJECTED")
                self.assertFalse(result.risk_approved)

    def test_approved_quantity_must_not_exceed_requested_quantity_or_break_step(self):
        invalid_sizing = replace(make_readiness().position_sizing, quantity=0)
        invalid_gate = replace(make_readiness().risk_gate, approved_quantity=75)
        for readiness in (
            replace(make_readiness(), position_sizing=invalid_sizing),
            replace(make_readiness(), risk_gate=invalid_gate),
        ):
            with self.subTest(readiness=readiness):
                self.readiness.result = readiness
                result = self.evaluate()
                self.assertEqual(result.status, "REJECTED")
                self.assertFalse(result.risk_approved)

    def test_account_identity_must_match_approved_sizing_and_gate(self):
        self.readiness.result = make_readiness(account_id="OTHER:ACCOUNT")
        result = self.evaluate()
        self.assertEqual(result.status, "REJECTED")
        self.assertFalse(result.risk_approved)

    def test_entry_timeframe_must_be_in_required_timeframes(self):
        with self.assertRaises(ValueError):
            self.evaluate(entry_timeframe="1m")

    def test_duplicate_required_timeframes_are_rejected(self):
        with self.assertRaises(ValueError):
            self.evaluate(required_timeframes=("1h", "15m", "1H"))

    def test_invalid_policy_flags_are_rejected(self):
        with self.assertRaises(TypeError):
            self.evaluate(allow_fallback="yes")
        with self.assertRaises(TypeError):
            self.evaluate(require_single_provider=1)

    def test_missing_account_identity_blocks_before_market_data_fetch(self):
        result = self.evaluate(expected_account_id="")
        self.assertEqual(result.status, "REJECTED")
        self.assertIsNone(self.adapter.kwargs)
        self.assertIsNone(self.readiness.kwargs)

    def test_dependencies_are_mandatory(self):
        with self.assertRaises(ValueError):
            UTSMarketReadinessEngine(
                market_data_adapter=None,
                trade_readiness_engine=self.readiness,
            )
        with self.assertRaises(ValueError):
            UTSMarketReadinessEngine(
                market_data_adapter=self.adapter,
                trade_readiness_engine=None,
            )


if __name__ == "__main__":
    unittest.main()

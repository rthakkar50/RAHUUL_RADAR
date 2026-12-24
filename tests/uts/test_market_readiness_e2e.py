import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch, Mock

from core.live_risk_engine import RiskCheckResult, RiskDecision, VerifiedEquitySnapshot
from market.data_provider import OHLCV
from market.market_data_manager import MarketDataManager
from market.paytm_provider import PaytmMoneyProvider, ProvenanceOHLCVList
from strategy.uts.market_data_adapter import UTSMarketDataAdapter, UTSMarketDataRequest
from strategy.uts.market_readiness import UTSMarketReadinessEngine, UTSProfiledMarketReadinessEngine
from strategy.uts.market_profiles import InstrumentContractSpec
from strategy.uts.position_sizing_engine import PositionSizingEngine
from strategy.uts.risk_gate import UTSRiskGate
from strategy.uts.strategy_controller import StrategyController
from strategy.uts.trade_readiness import TradeReadinessEngine


ACCOUNT_ID = "PAYTM:UTS-INTEGRATION-ACCOUNT"


def rising_series(*, count=240, interval_minutes=5, now=None, entry_pattern=False):
    """Closed candles with a controlled final sell-side sweep + upside BOS."""
    now = now or datetime.now(timezone.utc)
    end_timestamp = now - timedelta(minutes=interval_minutes)
    start_timestamp = end_timestamp - timedelta(minutes=interval_minutes * (count - 1))
    rows = []
    for index in range(count):
        timestamp = start_timestamp + timedelta(minutes=interval_minutes * index)
        base_close = 100.0 + (0.12 * index)
        open_price = base_close - 0.08
        high = base_close + 0.20
        low = base_close - 0.20
        close = base_close
        if entry_pattern and index == 224:
            low = base_close - 1.0
        if entry_pattern and index == 230:
            high = 130.0
        if entry_pattern and index == count - 1:
            open_price = 128.8
            high = 130.5
            low = 125.5
            close = 130.2
        rows.append(OHLCV(
            timestamp=timestamp,
            open=open_price,
            high=high,
            low=low,
            close=close,
            volume=1000 + index,
        ))
    return rows


class MultiTimeframePaytmProvider:
    def __init__(self, candles_by_interval, *, timestamp_type="close"):
        self.candles_by_interval = candles_by_interval
        self.timestamp_type = timestamp_type
        self.calls = []

    def get_intraday(self, symbol, interval="15m", period="5d"):
        self.calls.append((symbol, interval, period))
        candles = self.candles_by_interval[interval]
        metadata = {
            "provider": "PaytmMoney",
            "fallback_used": False,
            "candle_count": len(candles),
        }
        timestamp_type = (self.timestamp_type.get(interval)
                          if isinstance(self.timestamp_type, dict) else self.timestamp_type)
        if timestamp_type is not None:
            metadata["candle_timestamp_type"] = timestamp_type
        return ProvenanceOHLCVList(candles, provenance=metadata)


class NeverCallYahoo:
    def get_ohlcv(self, *args, **kwargs):
        raise AssertionError("Unexpected Yahoo fallback in this Paytm-only UTS test.")


class FakeLiveRiskEngine:
    """Return a controlled approval without touching the real order lifecycle."""
    def __init__(self):
        self.requests = []

    def validate_order(self, request):
        self.requests.append(request)
        return RiskCheckResult(
            decision=RiskDecision.APPROVED,
            approved_quantity=request.quantity,
            reasons=["Isolated test risk approval."],
            warnings=[],
        )


class TestUTSMarketReadinessEndToEnd(unittest.TestCase):
    def test_profiled_real_wiring_blocks_unverified_timestamp_before_strategy_and_risk(self):
        now = datetime.now(timezone.utc)
        candles = {
            "1h": rising_series(interval_minutes=60, now=now),
            "15m": rising_series(interval_minutes=15, now=now),
            "5m": rising_series(interval_minutes=5, now=now),
        }
        paytm = MultiTimeframePaytmProvider(candles, timestamp_type=None)
        live_risk = FakeLiveRiskEngine()
        strategy = StrategyController()
        with patch.dict("os.environ", {"MARKET_PROVIDER": "paytm"}):
            manager = MarketDataManager(
                yahoo_provider=NeverCallYahoo(), paytm_provider=paytm,
                config=SimpleNamespace(market_provider="paytm"))
            engine = UTSProfiledMarketReadinessEngine(
                market_data_adapter=UTSMarketDataAdapter(manager),
                trade_readiness_engine=TradeReadinessEngine(
                    strategy_controller=strategy,
                    position_sizing_engine=PositionSizingEngine(),
                    risk_gate=UTSRiskGate(live_risk)))
            contract = InstrumentContractSpec(
                symbol="TEST", market_id="NSE_CASH", exchange_segment="NSE",
                instrument_type="EQUITY", instrument_token="TEST-TOKEN",
                lot_size=1, quantity_step=1, point_value_per_quantity_unit=1.0,
                tick_size=0.05, product="I", source="BROKER_INSTRUMENT_MASTER",
                retrieved_at=now)
            result = engine.evaluate_profiled(
                market_id="NSE_CASH", trading_style="INTRADAY",
                provider="PaytmMoney", contract=contract, symbol="TEST",
                expected_account_id=ACCOUNT_ID, equity_snapshot=None,
                sector="GENERAL", order_type="MARKET", now_dt=now)
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertFalse(result.execution_eligible)
        self.assertFalse(result.risk_approved)
        self.assertEqual([call[1] for call in paytm.calls], ["1h", "15m", "5m"])
        self.assertIn("timestamp semantics are unknown", " | ".join(result.reasons))
        self.assertIsNone(result.trade_readiness)
        self.assertEqual(live_risk.requests, [])

    def test_profiled_intraday_verified_paytm_reaches_risk_but_never_execution(self):
        now = datetime.now(timezone.utc)
        candles = {
            "1h": rising_series(interval_minutes=60, now=now),
            "15m": rising_series(interval_minutes=15, now=now),
            "5m": rising_series(interval_minutes=5, now=now, entry_pattern=True),
        }
        paytm = MultiTimeframePaytmProvider(
            candles, timestamp_type={"1h": "close", "15m": "open", "5m": "open"})
        live_risk = FakeLiveRiskEngine()
        strategy = StrategyController()
        snapshot = VerifiedEquitySnapshot(
            account_id=ACCOUNT_ID, equity_value=100000.0,
            source="CERTIFIED_BROKER_EQUITY", retrieved_at=now.isoformat(),
            broker_timestamp=now.isoformat(),
            provenance={"provider": "PaytmMoney", "snapshot_id": "UTS-PROFILED-E2E"},
            data_availability="AVAILABLE", validation_status="VERIFIED",
            max_staleness_seconds=60.0)
        contract = InstrumentContractSpec(
            symbol="TEST", market_id="NSE_CASH", exchange_segment="NSE",
            instrument_type="EQUITY", instrument_token="TEST-TOKEN",
            lot_size=1, quantity_step=1, point_value_per_quantity_unit=1.0,
            tick_size=0.05, product="I", source="BROKER_INSTRUMENT_MASTER",
            retrieved_at=now)
        with patch.dict("os.environ", {"MARKET_PROVIDER": "paytm"}):
            manager = MarketDataManager(
                yahoo_provider=NeverCallYahoo(), paytm_provider=paytm,
                config=SimpleNamespace(market_provider="paytm"))
            engine = UTSProfiledMarketReadinessEngine(
                market_data_adapter=UTSMarketDataAdapter(manager),
                trade_readiness_engine=TradeReadinessEngine(
                    strategy_controller=strategy,
                    position_sizing_engine=PositionSizingEngine(),
                    risk_gate=UTSRiskGate(live_risk)))
            result = engine.evaluate_profiled(
                market_id="NSE_CASH", trading_style="INTRADAY",
                provider="PaytmMoney", contract=contract, symbol="TEST",
                timestamp_contract_overrides={"1h": "close"},
                expected_account_id=ACCOUNT_ID, equity_snapshot=snapshot,
                sector="GENERAL", order_type="MARKET", now_dt=now)

        self.assertEqual(result.status, "APPROVED", msg=" | ".join(result.reasons))
        self.assertEqual(result.decision, "BUY")
        self.assertTrue(result.risk_approved)
        self.assertFalse(result.execution_eligible)
        self.assertEqual([call[1] for call in paytm.calls], ["1h", "15m", "5m"])
        self.assertEqual(result.provider_by_timeframe, {
            "1h": "PaytmMoney", "15m": "PaytmMoney", "5m": "PaytmMoney"})
        self.assertEqual(len(live_risk.requests), 1)
        self.assertEqual(live_risk.requests[0].account_id, ACCOUNT_ID)
        readiness = result.trade_readiness
        self.assertEqual(readiness.trade_plan.status, "READY")
        self.assertEqual(readiness.position_sizing.status, "READY")
        self.assertEqual(readiness.risk_gate.status, "APPROVED")
        self.assertFalse(readiness.execution_eligible)
        self.assertFalse(readiness.trade_plan.execution_eligible)
        self.assertFalse(readiness.position_sizing.execution_eligible)
        self.assertFalse(readiness.risk_gate.execution_eligible)
        self.assertTrue(any("no order was dispatched or reserved" in reason.lower()
                            for reason in result.reasons))

    def test_profiled_policy_rejections_never_fetch_or_reach_risk(self):
        now = datetime.now(timezone.utc)
        paytm = MultiTimeframePaytmProvider({})
        live_risk = FakeLiveRiskEngine()
        contract = InstrumentContractSpec(
            symbol="TEST", market_id="NSE_CASH", exchange_segment="NSE",
            instrument_type="EQUITY", instrument_token="TEST-TOKEN",
            lot_size=1, quantity_step=1, point_value_per_quantity_unit=1.0,
            tick_size=0.05, product="I", source="BROKER_INSTRUMENT_MASTER",
            retrieved_at=now)
        with patch.dict("os.environ", {"MARKET_PROVIDER": "paytm"}):
            manager = MarketDataManager(
                yahoo_provider=NeverCallYahoo(), paytm_provider=paytm,
                config=SimpleNamespace(market_provider="paytm"))
            engine = UTSProfiledMarketReadinessEngine(
                market_data_adapter=UTSMarketDataAdapter(manager),
                trade_readiness_engine=TradeReadinessEngine(
                    strategy_controller=StrategyController(),
                    position_sizing_engine=PositionSizingEngine(),
                    risk_gate=UTSRiskGate(live_risk)))
            base = dict(
                market_id="NSE_CASH", trading_style="INTRADAY",
                provider="PaytmMoney", contract=contract, symbol="TEST",
                expected_account_id=ACCOUNT_ID, equity_snapshot=None,
                sector="GENERAL", order_type="MARKET", now_dt=now)
            cases = (
                ("unknown market", {"market_id": "UNKNOWN"}, "Unsupported"),
                ("unknown style", {"trading_style": "UNKNOWN"}, "Unsupported"),
                ("missing contract", {"contract": None}, "Current authoritative"),
                ("unsupported provider", {"provider": "UNKNOWN"}, "not configured"),
                ("analysis-only index", {"market_id": "NSE_INDEX", "contract": None},
                 "Signal analysis may run"),
                ("symbol mismatch", {"symbol": "OTHER"}, "symbol mismatch"),
                ("fallback override", {"allow_fallback": True}, "protected"),
                ("mixed-provider override", {"require_single_provider": False}, "protected"),
                ("provider allowlist override", {"allowed_providers_by_timeframe": {
                    "1h": ("YahooFinance",)}}, "protected"),
                ("timeframe override", {"required_timeframes": ("5m",)}, "protected"),
                ("request override", {"timeframe_requests": {}}, "protected"),
                ("entry override", {"entry_timeframe": "5m"}, "protected"),
                ("product mismatch", {"product": "C"}, "does not match"),
                ("quantity mismatch", {"quantity_step": 2}, "does not match"),
                ("point-value mismatch", {"point_value_per_quantity_unit": 2.0}, "does not match"),
                ("invalid timestamp", {"timestamp_contract_overrides": {"1h": "unknown"}},
                 "Invalid timeframe configuration"),
                ("non-required timestamp", {"timestamp_contract_overrides": {"1m": "close"}},
                 "Invalid timeframe configuration"),
            )
            for label, changes, expected_reason in cases:
                with self.subTest(label=label):
                    result = engine.evaluate_profiled(**{**base, **changes})
                    self.assertEqual(result.status, "INCOMPLETE" if label == "missing contract" else "REJECTED")
                    self.assertFalse(result.risk_approved)
                    self.assertFalse(result.execution_eligible)
                    self.assertIsNone(result.trade_readiness)
                    self.assertIn(expected_reason, " | ".join(result.reasons))
            self.assertEqual(paytm.calls, [])
            self.assertEqual(live_risk.requests, [])

    def test_real_manager_rejects_stale_or_unsupported_contract_before_any_fetch_or_risk(self):
        now = datetime.now(timezone.utc)
        candles = {
            "1h": rising_series(interval_minutes=60, now=now),
            "15m": rising_series(interval_minutes=15, now=now),
            "5m": rising_series(interval_minutes=5, now=now),
        }
        invalid_contracts = (
            InstrumentContractSpec(
                symbol="TEST", market_id="NSE_CASH", exchange_segment="NSE",
                instrument_type="EQUITY", instrument_token="TEST-TOKEN",
                lot_size=1, quantity_step=1, point_value_per_quantity_unit=1.0,
                tick_size=0.05, product="I", source="BROKER_INSTRUMENT_MASTER",
                retrieved_at=now - timedelta(hours=25)),
            InstrumentContractSpec(
                symbol="TEST", market_id="NSE_CASH", exchange_segment="NSE",
                instrument_type="EQUITY", instrument_token="TEST-TOKEN",
                lot_size=1, quantity_step=1, point_value_per_quantity_unit=1.0,
                tick_size=0.05, product="NRML", source="BROKER_INSTRUMENT_MASTER",
                retrieved_at=now),
        )

        for contract in invalid_contracts:
            with self.subTest(contract=contract):
                paytm = MultiTimeframePaytmProvider(candles)
                live_risk = FakeLiveRiskEngine()
                strategy = StrategyController()
                with patch.dict("os.environ", {"MARKET_PROVIDER": "paytm"}):
                    manager = MarketDataManager(
                        yahoo_provider=NeverCallYahoo(), paytm_provider=paytm,
                        config=SimpleNamespace(market_provider="paytm"))
                    engine = UTSProfiledMarketReadinessEngine(
                        market_data_adapter=UTSMarketDataAdapter(manager),
                        trade_readiness_engine=TradeReadinessEngine(
                            strategy_controller=strategy,
                            position_sizing_engine=PositionSizingEngine(),
                            risk_gate=UTSRiskGate(live_risk)))
                    result = engine.evaluate_profiled(
                        market_id="NSE_CASH", trading_style="INTRADAY",
                        provider="PaytmMoney", contract=contract, symbol="TEST",
                        expected_account_id=ACCOUNT_ID, equity_snapshot=None,
                        sector="GENERAL", order_type="MARKET", now_dt=now)

                self.assertEqual(result.status, "REJECTED")
                self.assertFalse(result.risk_approved)
                self.assertFalse(result.execution_eligible)
                self.assertIsNone(result.market_data)
                self.assertIsNone(result.trade_readiness)
                self.assertEqual(paytm.calls, [])
                self.assertEqual(live_risk.requests, [])

    def test_analysis_only_and_unconfigured_market_profiles_block_before_market_fetch_and_risk(self):
        now = datetime.now(timezone.utc)
        paytm = MultiTimeframePaytmProvider({})
        live_risk = FakeLiveRiskEngine()
        with patch.dict("os.environ", {"MARKET_PROVIDER": "paytm"}):
            manager = MarketDataManager(
                yahoo_provider=NeverCallYahoo(), paytm_provider=paytm,
                config=SimpleNamespace(market_provider="paytm"))
            engine = UTSProfiledMarketReadinessEngine(
                market_data_adapter=UTSMarketDataAdapter(manager),
                trade_readiness_engine=TradeReadinessEngine(
                    strategy_controller=StrategyController(),
                    position_sizing_engine=PositionSizingEngine(),
                    risk_gate=UTSRiskGate(live_risk)))
            blocked_profiles = (
                ("NSE_INDEX", "PaytmMoney"),
                ("NSE_FNO", "AngelOne"),
                ("MCX_COMMODITY", "AngelOne"),
                ("NSE_CURRENCY_DERIVATIVES", "AngelOne"),
                ("FOREX_SPOT_CFD", "AngelOne"),
                ("BSE_CASH", "PaytmMoney"),
            )
            for market_id, provider in blocked_profiles:
                with self.subTest(market_id=market_id, provider=provider):
                    result = engine.evaluate_profiled(
                        market_id=market_id, trading_style="INTRADAY",
                        provider=provider, contract=None, symbol="TEST",
                        expected_account_id=ACCOUNT_ID, equity_snapshot=None,
                        sector="GENERAL", order_type="MARKET", now_dt=now)
                    self.assertEqual(result.status, "REJECTED")
                    self.assertFalse(result.risk_approved)
                    self.assertFalse(result.execution_eligible)
                    self.assertIsNone(result.market_data)
                    self.assertIsNone(result.trade_readiness)
                    self.assertTrue(any(
                        "Market profile blocked trade readiness" in reason
                        for reason in result.reasons
                    ))
        self.assertEqual(paytm.calls, [])
        self.assertEqual(live_risk.requests, [])

    def test_paytm_fallback_does_not_inherit_paytm_timestamp_semantics(self):
        provider = PaytmMoneyProvider()
        rows = rising_series(count=3)
        provider.fallback = Mock()
        provider.fallback.get_ohlcv.return_value = rows
        with patch.object(provider, "_fetch_paytm_historical_ohlcv",
                          return_value=([], {"error": "controlled fallback"})):
            result = provider.get_ohlcv("TEST", interval="5m", period="5d")
        self.assertEqual(list(result), rows)
        self.assertEqual(result.provenance["provider"], "YahooFinance (Fallback)")
        self.assertTrue(result.provenance["fallback_used"])
        self.assertIsNone(result.provenance["candle_timestamp_type"])
        self.assertIsNone(provider.last_ohlcv_status["TEST"]["candle_timestamp_type"])

    def test_market_manager_to_strategy_position_sizing_and_risk_gate(self):
        now = datetime.now(timezone.utc)
        candles_by_interval = {
            "1h": rising_series(interval_minutes=60, now=now),
            "15m": rising_series(interval_minutes=15, now=now),
            "5m": rising_series(interval_minutes=5, now=now, entry_pattern=True),
        }
        paytm = MultiTimeframePaytmProvider(candles_by_interval)
        live_risk = FakeLiveRiskEngine()
        strategy_controller = StrategyController()
        trade_readiness = TradeReadinessEngine(
            strategy_controller=strategy_controller,
            position_sizing_engine=PositionSizingEngine(),
            risk_gate=UTSRiskGate(live_risk),
        )
        with patch.dict("os.environ", {"MARKET_PROVIDER": "paytm"}):
            manager = MarketDataManager(
                yahoo_provider=NeverCallYahoo(),
                paytm_provider=paytm,
                config=SimpleNamespace(market_provider="paytm"),
            )
            adapter = UTSMarketDataAdapter(manager)
            engine = UTSMarketReadinessEngine(
                market_data_adapter=adapter,
                trade_readiness_engine=trade_readiness,
            )
            snapshot_time = datetime.now(timezone.utc)
            equity_snapshot = VerifiedEquitySnapshot(
                account_id=ACCOUNT_ID,
                equity_value=100000.0,
                source="CERTIFIED_BROKER_EQUITY",
                retrieved_at=snapshot_time.isoformat(),
                broker_timestamp=snapshot_time.isoformat(),
                provenance={"provider": "PaytmMoney", "snapshot_id": "UTS-E2E-TEST"},
                data_availability="AVAILABLE",
                validation_status="VERIFIED",
                max_staleness_seconds=60.0,
            )
            requests = {
                timeframe: UTSMarketDataRequest(
                    interval=timeframe,
                    period="5d",
                    fetch_method="get_intraday",
                    min_candles=200,
                    timestamp_type="close",
                )
                for timeframe in ("1h", "15m", "5m")
            }
            result = engine.evaluate(
                symbol="TEST",
                timeframe_requests=requests,
                required_timeframes=("1h", "15m", "5m"),
                entry_timeframe="5m",
                equity_snapshot=equity_snapshot,
                expected_account_id=ACCOUNT_ID,
                point_value_per_quantity_unit=1.0,
                quantity_step=1,
                product="I",
                sector="GENERAL",
                order_type="MARKET",
                now_dt=now,
            )

        self.assertEqual(result.status, "APPROVED", msg=" | ".join(result.reasons))
        self.assertEqual(result.decision, "BUY")
        self.assertEqual(result.symbol, "TEST")
        self.assertTrue(result.risk_approved)
        self.assertFalse(result.execution_eligible)
        self.assertEqual(result.provider_by_timeframe, {
            "1h": "PaytmMoney", "15m": "PaytmMoney", "5m": "PaytmMoney"
        })
        self.assertEqual(len(paytm.calls), 3)
        self.assertEqual(len(live_risk.requests), 1)
        self.assertEqual(live_risk.requests[0].account_id, ACCOUNT_ID)
        self.assertEqual(live_risk.requests[0].sizing_method.value, "FIXED_QUANTITY")
        readiness = result.trade_readiness
        self.assertEqual(readiness.trade_plan.status, "READY")
        self.assertEqual(readiness.trade_plan.decision, "BUY")
        self.assertEqual(readiness.position_sizing.status, "READY")
        self.assertEqual(readiness.position_sizing.risk_pct, 0.50)
        self.assertLessEqual(
            readiness.position_sizing.estimated_risk,
            readiness.position_sizing.risk_budget,
        )
        self.assertEqual(readiness.risk_gate.status, "APPROVED")
        self.assertFalse(readiness.execution_eligible)
        self.assertFalse(readiness.trade_plan.execution_eligible)
        self.assertFalse(readiness.position_sizing.execution_eligible)
        self.assertFalse(readiness.risk_gate.execution_eligible)
        self.assertTrue(any(
            "no order was dispatched or reserved" in reason.lower()
            for reason in result.reasons
        ))


if __name__ == "__main__":
    unittest.main()

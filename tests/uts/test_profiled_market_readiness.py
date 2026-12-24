import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from strategy.uts.market_profiles import InstrumentContractSpec
from strategy.uts.market_readiness import UTSMarketReadinessEngine, UTSProfiledMarketReadinessEngine

NOW = datetime(2026, 12, 24, 5, 0, tzinfo=timezone.utc)

def contract(**changes):
    data = dict(symbol="RELIANCE", market_id="NSE_CASH", exchange_segment="NSE",
        instrument_type="EQUITY", instrument_token="2885", lot_size=1, quantity_step=1,
        point_value_per_quantity_unit=1.0, tick_size=0.05, product="I",
        source="BROKER_INSTRUMENT_MASTER", retrieved_at=NOW)
    data.update(changes)
    return InstrumentContractSpec(**data)

class ProfiledReadinessTests(unittest.TestCase):
    def setUp(self):
        self.adapter = Mock()
        self.readiness = Mock()
        self.engine = UTSProfiledMarketReadinessEngine(
            market_data_adapter=self.adapter, trade_readiness_engine=self.readiness)

    def call(self, **kwargs):
        args = dict(market_id="NSE_CASH", trading_style="INTRADAY", provider="PaytmMoney",
                    symbol="RELIANCE", now_dt=NOW, expected_account_id="test", equity_snapshot={})
        args.update(kwargs)
        return self.engine.evaluate_profiled(**args)

    def assert_stopped(self, result, status):
        self.assertEqual(result.status, status)
        self.assertFalse(result.execution_eligible)
        self.assertFalse(result.risk_approved)
        self.adapter.fetch.assert_not_called()
        self.readiness.evaluate.assert_not_called()

    def test_missing_contract_stops_before_data_and_risk(self):
        self.assert_stopped(self.call(), "INCOMPLETE")

    def test_invalid_or_mismatched_contract_stops(self):
        for c in (contract(symbol="TCS"), contract(retrieved_at=None),
                  contract(point_value_per_quantity_unit=float("nan")),
                  contract(instrument_token=None)):
            self.assert_stopped(self.call(contract=c), "REJECTED")

    def test_unsupported_and_analysis_only_markets_stop(self):
        for market, provider in (("FOREX_SPOT_CFD", "AngelOne"), ("MCX_COMMODITY", "AngelOne"),
                                 ("NSE_FNO", "AngelOne"), ("NSE_INDEX", "PaytmMoney"),
                                 ("NSE_CURRENCY_DERIVATIVES", "AngelOne")):
            self.assert_stopped(self.call(market_id=market, provider=provider, contract=None), "REJECTED")

    def test_provider_and_policy_overrides_cannot_bypass_profile(self):
        self.assert_stopped(self.call(contract=contract(), provider="YahooFinance"), "REJECTED")
        self.assert_stopped(self.call(contract=contract(), allow_fallback=True), "REJECTED")
        self.assert_stopped(self.call(contract=contract(), quantity_step=2), "REJECTED")
        self.assert_stopped(self.call(contract=contract(), product="C"), "REJECTED")
        self.assert_stopped(self.call(contract=contract(), point_value_per_quantity_unit=True), "REJECTED")

    def test_conflicting_timestamp_override_stops(self):
        self.assert_stopped(self.call(contract=contract(),
            timestamp_contract_overrides={"5m": "close"}), "REJECTED")

    def test_valid_cash_contract_delegates_with_exact_provider_and_policy(self):
        sentinel = object()
        with patch.object(UTSMarketReadinessEngine, "evaluate", return_value=sentinel) as parent:
            result = self.call(contract=contract(), timestamp_contract_overrides={"1h": "open"})
        self.assertIs(result, sentinel)
        args = parent.call_args.kwargs
        self.assertEqual(args["required_timeframes"], ("1h", "15m", "5m"))
        self.assertEqual(args["entry_timeframe"], "5m")
        self.assertEqual(args["allowed_providers_by_timeframe"],
                         {tf: ("PaytmMoney",) for tf in ("1h", "15m", "5m")})
        self.assertFalse(args["allow_fallback"])
        self.assertTrue(args["require_single_provider"])
        self.assertEqual(args["quantity_step"], 1)
        self.assertEqual(args["product"], "I")
        self.assertEqual(args["timeframe_requests"]["1h"].min_candles, 200)

    def test_scalping_requires_explicit_unverified_timestamp(self):
        sentinel = object()
        with patch.object(UTSMarketReadinessEngine, "evaluate", return_value=sentinel) as parent:
            result = self.call(contract=contract(), trading_style="SCALPING",
                               timestamp_contract_overrides={"1m": "open"})
        self.assertIs(result, sentinel)
        self.assertEqual(parent.call_args.kwargs["entry_timeframe"], "1m")
        self.assertEqual(parent.call_args.kwargs["timeframe_requests"]["1m"].timestamp_type, "open")

if __name__ == "__main__":
    unittest.main()

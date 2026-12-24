import unittest
from datetime import datetime, timedelta, timezone

from strategy.uts.market_profiles import (
    InstrumentContractSpec,
    UTSMarketProfileRegistry,
)


NOW = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)


def cash_contract(**overrides):
    values = {
        "symbol": "RELIANCE",
        "market_id": "NSE_CASH",
        "exchange_segment": "NSE",
        "instrument_type": "EQUITY",
        "instrument_token": "2885",
        "lot_size": 1,
        "quantity_step": 1,
        "point_value_per_quantity_unit": 1.0,
        "tick_size": 0.05,
        "product": "I",
        "source": "BROKER_INSTRUMENT_MASTER",
        "retrieved_at": NOW,
        "expiry": None,
    }
    values.update(overrides)
    return InstrumentContractSpec(**values)


def derivative_contract(**overrides):
    values = {
        "symbol": "GOLD-FUT-TEST",
        "market_id": "MCX_COMMODITY",
        "exchange_segment": "MCX",
        "instrument_type": "FUTURE",
        "instrument_token": "MCX-TEST-TOKEN",
        "lot_size": 100,
        "quantity_step": 100,
        "point_value_per_quantity_unit": 1.0,
        "tick_size": 1.0,
        "product": "",
        "source": "EXCHANGE_CONTRACT_MASTER",
        "retrieved_at": NOW,
        "expiry": "2027-02-05",
    }
    values.update(overrides)
    return InstrumentContractSpec(**values)


class TestUTSMarketProfileRegistry(unittest.TestCase):
    def test_expected_market_profiles_are_explicit(self):
        self.assertEqual(
            set(UTSMarketProfileRegistry.supported_market_ids()),
            {
                "NSE_CASH",
                "BSE_CASH",
                "NSE_INDEX",
                "NSE_FNO",
                "MCX_COMMODITY",
                "NSE_CURRENCY_DERIVATIVES",
                "FOREX_SPOT_CFD",
            },
        )

    def test_scalping_and_intraday_timeframes_are_explicit(self):
        scalp = UTSMarketProfileRegistry.get_timeframe_profile("scalping")
        intraday = UTSMarketProfileRegistry.get_timeframe_profile("intraday")
        self.assertEqual(scalp.required_timeframes, ("15m", "5m", "1m"))
        self.assertEqual(scalp.entry_timeframe, "1m")
        self.assertEqual(intraday.required_timeframes, ("1h", "15m", "5m"))
        self.assertEqual(intraday.entry_timeframe, "5m")
        self.assertEqual(scalp.min_candles, 200)
        self.assertEqual(intraday.min_candles, 200)

    def test_provider_allowlist_matches_market_readiness_contract(self):
        nse = UTSMarketProfileRegistry.allowed_providers_by_timeframe(
            market_id="NSE_CASH",
            trading_style="INTRADAY",
        )
        self.assertEqual(set(nse), {"1h", "15m", "5m"})
        self.assertTrue(all(set(values) == {"PaytmMoney", "AngelOne"} for values in nse.values()))

        mcx = UTSMarketProfileRegistry.allowed_providers_by_timeframe(
            market_id="MCX_COMMODITY",
            trading_style="SCALPING",
        )
        self.assertTrue(all(values == ("AngelOne",) for values in mcx.values()))

        bse = UTSMarketProfileRegistry.allowed_providers_by_timeframe(
            market_id="BSE_CASH",
            trading_style="INTRADAY",
        )
        self.assertTrue(all(values == ("YahooFinance",) for values in bse.values()))

        with self.assertRaises(ValueError):
            UTSMarketProfileRegistry.allowed_providers_by_timeframe(
                market_id="FOREX_SPOT_CFD",
                trading_style="SCALPING",
            )

    def test_paytm_windows_respect_current_five_day_provider_cap(self):
        requests = UTSMarketProfileRegistry.build_timeframe_requests(
            market_id="NSE_CASH",
            trading_style="INTRADAY",
            provider="PaytmMoney",
        )
        self.assertEqual({key: item.period for key, item in requests.items()}, {
            "1h": "5d", "15m": "5d", "5m": "5d"
        })
        self.assertEqual({key: item.min_candles for key, item in requests.items()}, {
            "1h": 200, "15m": 200, "5m": 200
        })

    def test_paytm_timestamp_types_only_include_verified_repository_contracts(self):
        requests = UTSMarketProfileRegistry.build_timeframe_requests(
            market_id="NSE_CASH",
            trading_style="INTRADAY",
            provider="PaytmMoney",
        )
        self.assertIsNone(requests["1h"].timestamp_type)
        self.assertEqual(requests["15m"].timestamp_type, "open")
        self.assertEqual(requests["5m"].timestamp_type, "open")

        scalp = UTSMarketProfileRegistry.build_timeframe_requests(
            market_id="NSE_CASH",
            trading_style="SCALPING",
            provider="PaytmMoney",
        )
        self.assertEqual(scalp["15m"].timestamp_type, "open")
        self.assertEqual(scalp["5m"].timestamp_type, "open")
        self.assertIsNone(scalp["1m"].timestamp_type)

    def test_unknown_timestamp_semantics_require_explicit_verified_override(self):
        requests = UTSMarketProfileRegistry.build_timeframe_requests(
            market_id="NSE_CASH",
            trading_style="SCALPING",
            provider="PaytmMoney",
            timestamp_contract_overrides={"1m": "open"},
        )
        self.assertEqual(requests["1m"].timestamp_type, "open")

    def test_override_cannot_conflict_with_known_provider_contract(self):
        with self.assertRaises(ValueError):
            UTSMarketProfileRegistry.build_timeframe_requests(
                market_id="NSE_CASH",
                trading_style="SCALPING",
                provider="PaytmMoney",
                timestamp_contract_overrides={"5m": "close"},
            )

    def test_angelone_period_windows_match_repository_interval_limits(self):
        scalp = UTSMarketProfileRegistry.build_timeframe_requests(
            market_id="NSE_FNO",
            trading_style="SCALPING",
            provider="AngelOne",
        )
        self.assertEqual({key: item.period for key, item in scalp.items()}, {
            "15m": "200d", "5m": "100d", "1m": "30d"
        })
        intraday = UTSMarketProfileRegistry.build_timeframe_requests(
            market_id="MCX_COMMODITY",
            trading_style="INTRADAY",
            provider="AngelOne",
        )
        self.assertEqual({key: item.period for key, item in intraday.items()}, {
            "1h": "200d", "15m": "200d", "5m": "100d"
        })
        self.assertTrue(all(item.timestamp_type is None for item in scalp.values()))

    def test_unknown_market_or_provider_is_not_silently_defaulted(self):
        with self.assertRaises(KeyError):
            UTSMarketProfileRegistry.get_market_profile("GOLD")
        with self.assertRaises(ValueError):
            UTSMarketProfileRegistry.build_timeframe_requests(
                market_id="NSE_CASH",
                trading_style="INTRADAY",
                provider="YahooFinance",
            )
        with self.assertRaises(KeyError):
            UTSMarketProfileRegistry.get_timeframe_profile("SWING")

    def test_timestamp_overrides_must_be_valid_and_required(self):
        for overrides in (
            {"2m": "open"},
            {"1m": "closee"},
            {"1m": ""},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                UTSMarketProfileRegistry.build_timeframe_requests(
                    market_id="NSE_CASH",
                    trading_style="SCALPING",
                    provider="PaytmMoney",
                    timestamp_contract_overrides=overrides,
                )

    def test_nifty_index_is_analysis_only_not_directly_orderable(self):
        result = UTSMarketProfileRegistry.assess_compatibility(
            market_id="NSE_INDEX",
            trading_style="INTRADAY",
            provider="PaytmMoney",
        )
        self.assertEqual(result.status, "ANALYSIS_ONLY")
        self.assertTrue(result.signal_analysis_supported)
        self.assertFalse(result.risk_gate_supported)
        self.assertFalse(result.broker_order_route_supported)

    def test_nse_cash_needs_a_fresh_authoritative_contract_before_risk_gate(self):
        missing = UTSMarketProfileRegistry.assess_compatibility(
            market_id="NSE_CASH",
            trading_style="INTRADAY",
            provider="PaytmMoney",
        )
        self.assertEqual(missing.status, "INCOMPLETE")
        self.assertFalse(missing.contract_spec_valid)

        ready = UTSMarketProfileRegistry.assess_compatibility(
            market_id="NSE_CASH",
            trading_style="INTRADAY",
            provider="PaytmMoney",
            contract=cash_contract(),
            now_dt=NOW,
        )
        self.assertEqual(ready.status, "RISK_GATE_ELIGIBLE")
        self.assertTrue(ready.contract_spec_valid)
        self.assertTrue(ready.risk_gate_supported)
        self.assertTrue(ready.broker_order_route_supported)
        self.assertTrue(any("order dispatch remains disabled" in item for item in ready.reasons))

    def test_wrong_exchange_market_and_product_are_rejected(self):
        bad_contracts = (
            cash_contract(exchange_segment="NFO"),
            cash_contract(market_id="BSE_CASH"),
            cash_contract(product="NRML"),
        )
        for contract in bad_contracts:
            with self.subTest(contract=contract):
                valid, reasons = UTSMarketProfileRegistry.validate_contract_spec(
                    market_id="NSE_CASH",
                    contract=contract,
                    now_dt=NOW,
                )
                self.assertFalse(valid)
                self.assertTrue(reasons)

    def test_stale_future_and_unverified_contract_metadata_are_rejected(self):
        bad_contracts = (
            cash_contract(retrieved_at=NOW - timedelta(hours=25)),
            cash_contract(retrieved_at=NOW + timedelta(seconds=1)),
            cash_contract(source="MANUAL_GUESS"),
        )
        for contract in bad_contracts:
            with self.subTest(contract=contract):
                valid, reasons = UTSMarketProfileRegistry.validate_contract_spec(
                    market_id="NSE_CASH",
                    contract=contract,
                    now_dt=NOW,
                )
                self.assertFalse(valid)
                self.assertTrue(reasons)

    def test_derivative_contract_requires_expiry_lot_and_authoritative_values(self):
        valid, reasons = UTSMarketProfileRegistry.validate_contract_spec(
            market_id="MCX_COMMODITY",
            contract=derivative_contract(),
            now_dt=NOW,
        )
        self.assertTrue(valid, msg=" | ".join(reasons))
        self.assertEqual(reasons, ())

        invalid, invalid_reasons = UTSMarketProfileRegistry.validate_contract_spec(
            market_id="MCX_COMMODITY",
            contract=derivative_contract(expiry=None, quantity_step=1, tick_size=0),
            now_dt=NOW,
        )
        self.assertFalse(invalid)
        self.assertGreaterEqual(len(invalid_reasons), 3)

    def test_mcx_and_currency_derivatives_are_analysis_only_with_paytm_broker_route(self):
        for market_id in ("MCX_COMMODITY", "NSE_FNO", "NSE_CURRENCY_DERIVATIVES"):
            result = UTSMarketProfileRegistry.assess_compatibility(
                market_id=market_id,
                trading_style="INTRADAY",
                provider="AngelOne",
                contract=derivative_contract(market_id=market_id, exchange_segment={
                    "MCX_COMMODITY": "MCX",
                    "NSE_FNO": "NFO",
                    "NSE_CURRENCY_DERIVATIVES": "CDS",
                }[market_id], instrument_type="FUTURE"),
            )
            self.assertEqual(result.status, "ANALYSIS_ONLY")
            self.assertTrue(result.signal_analysis_supported)
            self.assertFalse(result.risk_gate_supported)
            self.assertFalse(result.broker_order_route_supported)

    def test_otc_forex_spot_cfd_is_not_supported_and_not_relabelled_as_cds(self):
        result = UTSMarketProfileRegistry.assess_compatibility(
            market_id="FOREX_SPOT_CFD",
            trading_style="SCALPING",
            provider="AngelOne",
        )
        self.assertEqual(result.status, "NOT_SUPPORTED")
        self.assertFalse(result.signal_analysis_supported)
        self.assertFalse(result.broker_order_route_supported)

    def test_derivative_expiry_must_be_in_future(self):
        valid, reasons = UTSMarketProfileRegistry.validate_contract_spec(
            market_id="MCX_COMMODITY",
            contract=derivative_contract(expiry="2026-12-01"),
            now_dt=NOW,
        )
        self.assertFalse(valid)
        self.assertTrue(any("expired" in item.lower() for item in reasons))


    def test_malformed_contract_field_types_fail_closed_without_exceptions(self):
        malformed = (
            cash_contract(symbol=None),
            cash_contract(market_id=None),
            cash_contract(exchange_segment=123),
            cash_contract(instrument_type=None),
            cash_contract(instrument_token=None),
            cash_contract(product=None),
            cash_contract(source=None),
            cash_contract(expiry=123),
            cash_contract(retrieved_at="2026-12-23T10:00:00+00:00"),
            cash_contract(retrieved_at=datetime(2026, 12, 23, 10, 0)),
            cash_contract(point_value_per_quantity_unit=10 ** 1000),
            cash_contract(tick_size=10 ** 1000),
        )
        for contract in malformed:
            with self.subTest(contract=contract):
                valid, reasons = UTSMarketProfileRegistry.validate_contract_spec(
                    market_id="NSE_CASH", contract=contract, now_dt=NOW)
                self.assertFalse(valid)
                self.assertTrue(reasons)

    def test_invalid_now_datetime_fails_closed_without_exceptions(self):
        for invalid_now in ("2026-12-23T10:00:00Z", datetime(2026, 12, 23, 10, 0)):
            with self.subTest(now_dt=invalid_now):
                valid, reasons = UTSMarketProfileRegistry.validate_contract_spec(
                    market_id="NSE_CASH", contract=cash_contract(), now_dt=invalid_now)
                self.assertFalse(valid)
                self.assertTrue(any("now_dt must be a timezone-aware datetime" in reason
                                    for reason in reasons))

                compatibility = UTSMarketProfileRegistry.assess_compatibility(
                    market_id="NSE_CASH", trading_style="INTRADAY",
                    provider="PaytmMoney", contract=cash_contract(), now_dt=invalid_now)
                self.assertEqual(compatibility.status, "REJECTED")
                self.assertTrue(any("now_dt must be a timezone-aware datetime" in reason
                                    for reason in compatibility.reasons))


if __name__ == "__main__":
    unittest.main()

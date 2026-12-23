import unittest
from datetime import datetime, timedelta, timezone

from strategy.uts.market_data_adapter import (
    UTSMarketDataAdapter,
    UTSMarketDataRequest,
)


NOW = datetime(2026, 4, 6, 10, 18, tzinfo=timezone.utc)


class ProvenanceCandles(list):
    def __init__(self, items, provenance):
        super().__init__(items)
        self.provenance = provenance


def make_candles(
    start=NOW - timedelta(minutes=20),
    count=4,
    *,
    timezone_aware=True,
    interval_minutes=5,
):
    rows = []
    for index in range(count):
        timestamp = start + timedelta(minutes=interval_minutes * index)
        if not timezone_aware:
            timestamp = timestamp.replace(tzinfo=None)
        rows.append({
            "timestamp": timestamp,
            "open": 100.0 + index,
            "high": 101.0 + index,
            "low": 99.0 + index,
            "close": 100.5 + index,
            "volume": 1000 + index,
        })
    return rows


class FakeMarketDataManager:
    def __init__(self, responses=None, exception=None):
        self.responses = responses or {}
        self.exception = exception
        self.calls = []

    def _get(self, method, symbol, interval, period):
        self.calls.append((method, symbol, interval, period))
        if self.exception:
            raise self.exception
        return self.responses.get(interval, [])

    def get_ohlcv(self, symbol, interval="1d", period="3mo"):
        return self._get("get_ohlcv", symbol, interval, period)

    def get_historical(self, symbol, interval="1d", period="3mo"):
        return self._get("get_historical", symbol, interval, period)

    def get_intraday(self, symbol, interval="15m", period="5d"):
        return self._get("get_intraday", symbol, interval, period)


def provenance(provider="YahooFinance", timestamp_type="open"):
    return {
        "provider": provider,
        "candle_timestamp_type": timestamp_type,
        "fallback_used": False,
    }


class TestUTSMarketDataAdapter(unittest.TestCase):
    def request(self, **kwargs):
        values = {
            "interval": "5m",
            "period": "5d",
            "fetch_method": "get_intraday",
            "min_candles": 3,
        }
        values.update(kwargs)
        return UTSMarketDataRequest(**values)

    def adapter_with(self, candles, meta=None, exception=None):
        manager = FakeMarketDataManager(
            responses={
                "5m": ProvenanceCandles(
                    candles,
                    meta or provenance(),
                )
            },
            exception=exception,
        )
        return UTSMarketDataAdapter(manager), manager

    def test_open_timestamp_filters_forming_candle(self):
        rows = make_candles(start=NOW - timedelta(minutes=18), count=4)
        adapter, manager = self.adapter_with(rows)
        result = adapter.fetch(
            symbol="test",
            timeframe_requests={"5m": self.request()},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.symbol, "TEST")
        self.assertEqual(result.candle_counts["5m"], 3)
        self.assertEqual(result.timeframe_candles["5m"][-1]["timestamp"], NOW - timedelta(minutes=13))
        self.assertEqual(manager.calls, [("get_intraday", "TEST", "5m", "5d")])

    def test_close_timestamp_keeps_only_timestamps_at_or_before_now(self):
        rows = make_candles(start=NOW - timedelta(minutes=15), count=4)
        adapter, _ = self.adapter_with(rows, provenance(timestamp_type="close"))
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request(timestamp_type=None)},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.candle_counts["5m"], 3)

    def test_provider_naive_paytm_timestamp_defaults_to_ist(self):
        start_ist = datetime(2026, 4, 6, 15, 25)
        rows = make_candles(start=start_ist, count=3, timezone_aware=False)
        adapter, _ = self.adapter_with(rows, provenance(provider="PaytmMoney"))
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request()},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.candle_counts["5m"], 3)
        self.assertEqual(result.timeframe_candles["5m"][0]["timestamp"].tzinfo, timezone.utc)

    def test_naive_unknown_provider_requires_explicit_timezone(self):
        rows = make_candles(start=datetime(2026, 4, 6, 15, 25), count=3, timezone_aware=False)
        adapter, _ = self.adapter_with(rows, provenance(provider="CustomProvider"))
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request()},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("timezone", result.reasons[0])

    def test_explicit_timezone_allows_custom_naive_provider(self):
        rows = make_candles(start=datetime(2026, 4, 6, 15, 25), count=3, timezone_aware=False)
        adapter, _ = self.adapter_with(rows, provenance(provider="CustomProvider"))
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request(timezone_name="Asia/Kolkata")},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "READY")

    def test_unknown_timestamp_semantics_fail_closed(self):
        rows = make_candles(count=3)
        adapter, _ = self.adapter_with(rows, provenance(timestamp_type=None))
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request()},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("semantics are unknown", result.reasons[0])

    def test_explicit_timestamp_contract_can_be_used_without_provenance(self):
        rows = make_candles(count=3)
        manager = FakeMarketDataManager(responses={"5m": rows})
        result = UTSMarketDataAdapter(manager).fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request(timestamp_type="open")},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "READY")

    def test_conflicting_timestamp_contract_and_provider_metadata_fail(self):
        rows = make_candles(count=3)
        adapter, _ = self.adapter_with(rows, provenance(timestamp_type="close"))
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request(timestamp_type="open")},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("conflicts", result.reasons[0])

    def test_open_daily_timestamp_cannot_be_verified_without_session_close(self):
        rows = make_candles(count=3, interval_minutes=1440)
        manager = FakeMarketDataManager(
            responses={"1d": ProvenanceCandles(rows, provenance(timestamp_type="open"))}
        )
        result = UTSMarketDataAdapter(manager).fetch(
            symbol="TEST",
            timeframe_requests={
                "1d": UTSMarketDataRequest(
                    interval="1d",
                    period="1y",
                    fetch_method="get_historical",
                    min_candles=1,
                )
            },
            required_timeframes=("1d",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("Cannot verify a forming candle", result.reasons[0])

    def test_close_timestamp_daily_candles_can_be_used(self):
        rows = make_candles(start=NOW - timedelta(days=3), count=3, interval_minutes=1440)
        manager = FakeMarketDataManager(
            responses={"1d": ProvenanceCandles(rows, provenance(timestamp_type="close"))}
        )
        result = UTSMarketDataAdapter(manager).fetch(
            symbol="TEST",
            timeframe_requests={
                "1d": UTSMarketDataRequest(
                    interval="1d",
                    period="1y",
                    fetch_method="get_historical",
                    min_candles=3,
                )
            },
            required_timeframes=("1d",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.candle_counts["1d"], 3)

    def test_insufficient_closed_candles_return_incomplete(self):
        rows = make_candles(count=2)
        adapter, _ = self.adapter_with(rows)
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request(min_candles=3)},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("2 closed", result.reasons[0])

    def test_empty_provider_result_returns_incomplete(self):
        manager = FakeMarketDataManager(responses={"5m": []})
        result = UTSMarketDataAdapter(manager).fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request()},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("no OHLCV", result.reasons[0])

    def test_invalid_ohlc_is_rejected(self):
        rows = make_candles(count=3)
        rows[1]["low"] = rows[1]["high"] + 1
        adapter, _ = self.adapter_with(rows)
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request()},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("Invalid OHLC", result.reasons[0])

    def test_duplicate_timestamp_is_rejected(self):
        rows = make_candles(count=3)
        rows[1]["timestamp"] = rows[0]["timestamp"]
        adapter, _ = self.adapter_with(rows)
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request()},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("chronological", result.reasons[0])

    def test_non_monotonic_candles_are_rejected(self):
        rows = make_candles(count=3)
        rows[1]["timestamp"], rows[2]["timestamp"] = rows[2]["timestamp"], rows[1]["timestamp"]
        adapter, _ = self.adapter_with(rows)
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request()},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "INCOMPLETE")

    def test_missing_required_timeframe_is_reported(self):
        rows = make_candles(count=3)
        adapter, _ = self.adapter_with(rows)
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request()},
            required_timeframes=("1h", "5m"),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertEqual(result.missing_timeframes, ("1h",))

    def test_fetch_exception_is_fail_closed(self):
        manager = FakeMarketDataManager(exception=RuntimeError("provider error"))
        result = UTSMarketDataAdapter(manager).fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request()},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("fetch failed", result.reasons[0])

    def test_invalid_now_datetime_is_rejected(self):
        rows = make_candles(count=3)
        adapter, _ = self.adapter_with(rows)
        with self.assertRaises(ValueError):
            adapter.fetch(
                symbol="TEST",
                timeframe_requests={"5m": self.request()},
                required_timeframes=("5m",),
                now_dt=datetime(2026, 4, 6, 10, 18),
            )

    def test_request_validation_rejects_invalid_config(self):
        with self.assertRaises(ValueError):
            UTSMarketDataRequest(interval="", period="5d")
        with self.assertRaises(ValueError):
            UTSMarketDataRequest(interval="5m", period="5d", fetch_method="unknown")
        with self.assertRaises(ValueError):
            UTSMarketDataRequest(interval="5m", period="5d", min_candles=0)
        with self.assertRaises(ValueError):
            UTSMarketDataRequest(interval="5m", period="5d", timestamp_type="unknown")
        with self.assertRaises(ValueError):
            UTSMarketDataRequest(interval="5m", period="5d", timezone_name="Mars/Olympus")

    def test_timeframe_keys_are_normalized_and_duplicate_keys_rejected(self):
        rows = make_candles(count=3)
        adapter, _ = self.adapter_with(rows)
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5M": self.request()},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        self.assertEqual(result.status, "READY")
        with self.assertRaises(ValueError):
            adapter.fetch(
                symbol="TEST",
                timeframe_requests={"5m": self.request(), "5M": self.request()},
                required_timeframes=("5m",),
                now_dt=NOW,
            )

    def test_invalid_manager_or_request_mapping_is_rejected(self):
        with self.assertRaises(ValueError):
            UTSMarketDataAdapter(None)
        adapter, _ = self.adapter_with(make_candles(count=3))
        with self.assertRaises(TypeError):
            adapter.fetch(
                symbol="TEST",
                timeframe_requests=[],
                required_timeframes=("5m",),
                now_dt=NOW,
            )

    def test_candles_are_normalized_to_utc_dicts(self):
        rows = make_candles(count=3)
        adapter, _ = self.adapter_with(rows)
        result = adapter.fetch(
            symbol="TEST",
            timeframe_requests={"5m": self.request()},
            required_timeframes=("5m",),
            now_dt=NOW,
        )
        first = result.timeframe_candles["5m"][0]
        self.assertIsInstance(first, dict)
        self.assertEqual(first["timestamp"].tzinfo, timezone.utc)
        self.assertEqual(first["open"], 100.0)


if __name__ == "__main__":
    unittest.main()

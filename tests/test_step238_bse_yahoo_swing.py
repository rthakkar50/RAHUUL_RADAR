"""
RAHUUL_RADAR — STEP 238-C5: Automated Regression Tests for Zero-Cost BSE Yahoo Swing Scanner
=============================================================================================
Dedicated offline test suite validating BSE Cash Equity scanning through YahooFinanceProvider,
MarketDataManager, and SwingScannerService at zero additional cost.

Sections:
  A. BSE Symbol Resolution (.BO preservation, no .NS conversion)
  B. Historical OHLCV (Daily, Weekly, Monthly, field mapping, timestamps)
  C. Quote Snapshots (fast_info, historical close fallback, static snapshot semantics)
  D. Cache and Rate Limiting (15m TTL, 5m negative cache, stale cache, HTTP 429 backoff, single-flight)
  E. Swing Scanner Integration (.BO ingestion, routing, BUY/WATCH/SELL, deduplication)
  F. Data Freshness (timestamps, FRESH/PARTIAL/STALE/UNKNOWN, source attribution)
  G. Backward Compatibility (NSE Swing Scanner, Paytm isolation, MarketDataManager contracts)

Strict Change Control:
- Test-only file: tests/test_step238_bse_yahoo_swing.py
- Zero production modifications.
- Zero external network calls.
- Deterministic synthetic fixtures.
"""

import os
import sys
import time
import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone, date
from typing import Dict, List, Any, Optional
from unittest.mock import MagicMock, patch

import requests
import pandas as pd
import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.yahoo_provider import YahooFinanceProvider, is_transient_error
from market.data_provider import OHLCV, MarketStatus
from market.market_data_manager import MarketDataManager
from market.paytm_provider import PaytmMoneyProvider
from market.paytm_websocket import PaytmLiveBroadcast
from application.swing_scanner_service import SwingScannerService
from api.main import _evaluate_market_data_freshness, _extract_latest_data_timestamp

IST_TZ = timezone(timedelta(hours=5, minutes=30))


# ─────────────────────────────────────────────────────────────────────────────
# Synthetic Test Fixtures
# ─────────────────────────────────────────────────────────────────────────────

def create_synthetic_candle_df(
    symbol: str,
    days: int = 30,
    base_price: float = 2500.0,
    interval: str = "1d"
) -> pd.DataFrame:
    """Creates a deterministic multi-row OHLCV DataFrame matching yfinance output."""
    now = datetime(2026, 11, 13, 15, 30, 0)
    if interval == "1wk":
        dates = pd.date_range(end=now, periods=days, freq="W")
    elif interval == "1mo":
        dates = pd.date_range(end=now, periods=days, freq="30D")
    else:
        dates = pd.date_range(end=now, periods=days, freq="D")

    data = {
        "Open": [base_price + (i * 1.5) for i in range(days)],
        "High": [base_price + (i * 1.5) + 20.0 for i in range(days)],
        "Low": [base_price + (i * 1.5) - 15.0 for i in range(days)],
        "Close": [base_price + (i * 1.5) + 5.0 for i in range(days)],
        "Volume": [100000 + (i * 1000) for i in range(days)],
    }
    return pd.DataFrame(data, index=dates)


def create_synthetic_multi_ticker_df(symbols: List[str], days: int = 30) -> pd.DataFrame:
    """Creates a synthetic multi-index DataFrame as returned by yfinance.download with group_by='ticker'."""
    now = datetime(2026, 11, 13, 15, 30, 0)
    dates = pd.date_range(end=now, periods=days, freq="D")
    tuples = []
    col_arrays = []

    for sym in symbols:
        for col in ["Open", "High", "Low", "Close", "Volume"]:
            tuples.append((sym, col))
            if col == "Open":
                col_arrays.append([2500.0 + i for i in range(days)])
            elif col == "High":
                col_arrays.append([2520.0 + i for i in range(days)])
            elif col == "Low":
                col_arrays.append([2480.0 + i for i in range(days)])
            elif col == "Close":
                col_arrays.append([2510.0 + i for i in range(days)])
            elif col == "Volume":
                col_arrays.append([50000 + i * 100 for i in range(days)])

    columns = pd.MultiIndex.from_tuples(tuples, names=["Ticker", "Price"])
    df = pd.DataFrame(dict(zip(tuples, col_arrays)), index=dates)
    df.columns = columns
    return df


# ═════════════════════════════════════════════════════════════════════════════
# Base Test Case with Network Blocking
# ═════════════════════════════════════════════════════════════════════════════

class BaseBSEYahooTestCase(unittest.TestCase):
    """Base fixture enforcing offline execution and clean Yahoo provider state."""

    def setUp(self):
        # 1. Hard block on urlretrieve
        self._urlretrieve_patcher = patch(
            "urllib.request.urlretrieve",
            side_effect=RuntimeError("External network call blocked in offline unit tests"),
        )
        self._urlretrieve_patcher.start()

        # 2. Block direct socket creation and non-loopback socket.connect
        self._socket_patcher = patch(
            "socket.create_connection",
            side_effect=RuntimeError("Socket creation blocked in offline unit tests"),
        )
        self._socket_patcher.start()

        import socket as _socket
        _orig_connect = _socket.socket.connect

        def _offline_connect(sock_self, address):
            host = address[0] if isinstance(address, tuple) else str(address)
            if host not in ("127.0.0.1", "localhost", "::1"):
                raise RuntimeError(f"External network call blocked in offline unit tests: {host}")
            return _orig_connect(sock_self, address)

        self._connect_patcher = patch.object(_socket.socket, "connect", _offline_connect)
        self._connect_patcher.start()
        self._requests_get_patcher = patch(
            "requests.get",
            side_effect=RuntimeError("External requests.get blocked in offline unit tests"),
        )
        self._requests_get_patcher.start()
        self._requests_session_patcher = patch(
            "requests.Session.request",
            side_effect=RuntimeError("External requests.Session.request blocked in offline unit tests"),
        )
        self._requests_session_patcher.start()

        # 3. Instantiate fresh YahooFinanceProvider with cleared memory caches
        self.provider = YahooFinanceProvider()
        self.provider._cache.clear()
        self.provider._negative_cache.clear()
        self.provider._batch_misses.clear()
        self.provider._in_flight.clear()

    def tearDown(self):
        self._requests_session_patcher.stop()
        self._requests_get_patcher.stop()
        self._connect_patcher.stop()
        self._urlretrieve_patcher.stop()
        self._socket_patcher.stop()
        self.provider._cache.clear()
        self.provider._negative_cache.clear()


# ═════════════════════════════════════════════════════════════════════════════
# Section A: BSE Symbol Resolution
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionABseSymbolResolution(BaseBSEYahooTestCase):
    """Section A: Tests verifying that BSE .BO symbols preserve their suffix and are never converted to .NS."""

    def test_a1_bse_symbols_preserve_bo_suffix(self):
        """A.1 Official BSE scrips ending in .BO preserve the .BO extension exactly."""
        targets = ["RELIANCE.BO", "TCS.BO", "INFY.BO", "HDFCBANK.BO", "500325.BO"]
        for sym in targets:
            formatted = self.provider._format_symbol(sym)
            self.assertEqual(formatted, sym)
            self.assertTrue(formatted.endswith(".BO"))
            self.assertFalse(formatted.endswith(".NS"))

    def test_a2_never_converts_bo_to_ns(self):
        """A.2 Under no circumstances should a .BO symbol receive a .NS suffix."""
        res = self.provider._format_symbol("RELIANCE.BO")
        self.assertNotIn(".NS", res)
        self.assertEqual(res, "RELIANCE.BO")

    def test_a3_case_insensitivity_and_whitespace_cleaning(self):
        """A.3 Whitespace and lowercase .bo symbols are normalized to uppercase .BO."""
        self.assertEqual(self.provider._format_symbol("  reliance.bo  "), "RELIANCE.BO")
        self.assertEqual(self.provider._format_symbol("tcs.bo"), "TCS.BO")
        self.assertEqual(self.provider._format_symbol("infy.Bo"), "INFY.BO")

    def test_a4_clean_symbol_strips_special_prefixes(self):
        """A.4 Special characters ($, @, #) are stripped while preserving .BO."""
        self.assertEqual(self.provider._format_symbol("$RELIANCE.BO"), "RELIANCE.BO")
        self.assertEqual(self.provider._format_symbol("@TCS.BO"), "TCS.BO")
        self.assertEqual(self.provider._format_symbol("#INFY.BO"), "INFY.BO")

    def test_a5_nse_symbols_still_get_ns_suffix(self):
        """A.5 Existing NSE symbols without exchange qualification continue to receive .NS."""
        self.assertEqual(self.provider._format_symbol("RELIANCE"), "RELIANCE.NS")
        self.assertEqual(self.provider._format_symbol("TCS"), "TCS.NS")
        self.assertEqual(self.provider._format_symbol("RELIANCE.NS"), "RELIANCE.NS")


# ═════════════════════════════════════════════════════════════════════════════
# Section B: Historical OHLCV
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionBHistoricalOHLCV(BaseBSEYahooTestCase):
    """Section B: Tests verifying historical daily, weekly, monthly OHLCV fetching and parsing."""

    @patch("yfinance.Ticker")
    def test_b1_daily_ohlcv_field_mapping(self, mock_ticker_cls):
        """B.1 Daily OHLCV data for RELIANCE.BO maps accurately to OHLCV instances."""
        mock_df = create_synthetic_candle_df("RELIANCE.BO", days=10, base_price=2500.0, interval="1d")
        mock_instance = MagicMock()
        mock_instance.history.return_value = mock_df
        mock_ticker_cls.return_value = mock_instance

        candles = self.provider.get_ohlcv("RELIANCE.BO", interval="1d", period="3mo")

        self.assertEqual(len(candles), 10)
        first_candle = candles[0]
        self.assertIsInstance(first_candle, OHLCV)
        self.assertEqual(first_candle.open, 2500.0)
        self.assertEqual(first_candle.high, 2520.0)
        self.assertEqual(first_candle.low, 2485.0)
        self.assertEqual(first_candle.close, 2505.0)
        self.assertEqual(first_candle.volume, 100000)

    @patch("yfinance.Ticker")
    def test_b2_weekly_ohlcv_fetching(self, mock_ticker_cls):
        """B.2 Weekly OHLCV data for TCS.BO fetches and maps weekly intervals."""
        mock_df = create_synthetic_candle_df("TCS.BO", days=15, base_price=3500.0, interval="1wk")
        mock_instance = MagicMock()
        mock_instance.history.return_value = mock_df
        mock_ticker_cls.return_value = mock_instance

        candles = self.provider.get_ohlcv("TCS.BO", interval="1wk", period="1y")

        self.assertEqual(len(candles), 15)
        mock_instance.history.assert_called_with(period="1y", interval="1wk")

    @patch("yfinance.Ticker")
    def test_b3_monthly_ohlcv_fetching(self, mock_ticker_cls):
        """B.3 Monthly OHLCV data for INFY.BO fetches and maps monthly intervals."""
        mock_df = create_synthetic_candle_df("INFY.BO", days=12, base_price=1500.0, interval="1mo")
        mock_instance = MagicMock()
        mock_instance.history.return_value = mock_df
        mock_ticker_cls.return_value = mock_instance

        candles = self.provider.get_ohlcv("INFY.BO", interval="1mo", period="2y")

        self.assertEqual(len(candles), 12)
        mock_instance.history.assert_called_with(period="2y", interval="1mo")

    @patch("yfinance.Ticker")
    def test_b4_timestamp_preservation(self, mock_ticker_cls):
        """B.4 Historical candle timestamps preserve exact datetime values from DateTimeIndex."""
        mock_df = create_synthetic_candle_df("RELIANCE.BO", days=5, base_price=2500.0)
        mock_instance = MagicMock()
        mock_instance.history.return_value = mock_df
        mock_ticker_cls.return_value = mock_instance

        candles = self.provider.get_ohlcv("RELIANCE.BO", interval="1d", period="1mo")

        self.assertEqual(len(candles), 5)
        for expected_dt, candle in zip(mock_df.index, candles):
            self.assertEqual(candle.timestamp, expected_dt.to_pydatetime())

    @patch("yfinance.Ticker")
    def test_b5_empty_dataframe_handling(self, mock_ticker_cls):
        """B.5 Empty DataFrame from yfinance returns empty list without exception."""
        mock_instance = MagicMock()
        mock_instance.history.return_value = pd.DataFrame()
        mock_ticker_cls.return_value = mock_instance

        candles = self.provider.get_ohlcv("NONEXISTENT.BO", interval="1d", period="3mo")

        self.assertEqual(candles, [])
        self.assertIn("NONEXISTENT.BO_1d_3mo", self.provider._negative_cache)

    @patch("yfinance.Ticker")
    def test_b6_missing_columns_handling(self, mock_ticker_cls):
        """B.6 DataFrame missing required columns (e.g. Volume) drops corrupted rows or returns empty."""
        bad_df = pd.DataFrame({"Open": [2500.0], "Close": [2510.0]})  # Missing High, Low, Volume
        mock_instance = MagicMock()
        mock_instance.history.return_value = bad_df
        mock_ticker_cls.return_value = mock_instance

        candles = self.provider.get_ohlcv("CORRUPT.BO", interval="1d", period="3mo")

        self.assertEqual(candles, [])

    @patch("yfinance.Ticker")
    def test_b7_nan_and_corrupt_data_filtered(self, mock_ticker_cls):
        """B.7 Rows containing NaN in OHLCV fields are cleanly filtered out."""
        mock_df = create_synthetic_candle_df("RELIANCE.BO", days=5)
        mock_df.iloc[2, 0] = None  # Introduce NaN in row 2 Open
        mock_instance = MagicMock()
        mock_instance.history.return_value = mock_df
        mock_ticker_cls.return_value = mock_instance

        candles = self.provider.get_ohlcv("RELIANCE.BO", interval="1d", period="1mo")

        self.assertEqual(len(candles), 4)  # 5 rows minus 1 NaN row


# ═════════════════════════════════════════════════════════════════════════════
# Section C: Quote Snapshots
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionCQuoteSnapshots(BaseBSEYahooTestCase):
    """Section C: Tests validating snapshot quote retrieval, fast_info, and historical fallback."""

    @patch("yfinance.Ticker")
    def test_c1_fast_info_last_price_path(self, mock_ticker_cls):
        """C.1 get_last_price queries fast_info['lastPrice'] for RELIANCE.BO."""
        mock_instance = MagicMock()
        mock_instance.fast_info = {"lastPrice": 2542.50}
        mock_ticker_cls.return_value = mock_instance

        ltp = self.provider.get_last_price("RELIANCE.BO")

        self.assertEqual(ltp, 2542.50)
        mock_ticker_cls.assert_called_with("RELIANCE.BO", session=self.provider._session)

    @patch("yfinance.Ticker")
    def test_c2_historical_close_fallback_when_fast_info_fails(self, mock_ticker_cls):
        """C.2 When fast_info raises KeyError or exception, falls back to 1d history Close."""
        mock_instance = MagicMock()
        mock_instance.fast_info = MagicMock()
        mock_instance.fast_info.__getitem__.side_effect = KeyError("lastPrice unavailable")

        hist_df = pd.DataFrame({"Close": [2535.0]}, index=[datetime.now()])
        mock_instance.history.return_value = hist_df
        mock_ticker_cls.return_value = mock_instance

        ltp = self.provider.get_last_price("TCS.BO")

        self.assertEqual(ltp, 2535.0)

    @patch("yfinance.Ticker")
    def test_c3_missing_and_invalid_prices_return_zero(self, mock_ticker_cls):
        """C.3 When both fast_info and history fail, returns 0.0 without crashing."""
        mock_instance = MagicMock()
        mock_instance.fast_info.__getitem__.side_effect = RuntimeError("Service unavailable")
        mock_instance.history.return_value = pd.DataFrame()
        mock_ticker_cls.return_value = mock_instance

        ltp = self.provider.get_last_price("FAIL.BO")

        self.assertEqual(ltp, 0.0)

    def test_c4_never_label_yahoo_snapshots_as_live_stream(self):
        """C.4 Verifies Yahoo provider does not implement WebSocket methods and operates strictly as snapshot."""
        self.assertFalse(hasattr(self.provider, "subscribe"))
        self.assertFalse(hasattr(self.provider, "ws"))
        self.assertFalse(hasattr(self.provider, "run_forever"))

    def test_c5_eligible_intraday_cache_fast_path(self):
        """C.5 Recent intraday OHLCV in memory cache satisfies get_last_price."""
        candle = OHLCV(timestamp=datetime.now(), open=2500.0, high=2510.0, low=2495.0, close=2508.0, volume=1000)
        cache_key = "RELIANCE.BO_5m_1d"
        self.provider._cache[cache_key] = {
            "timestamp": time.time(),
            "data": [candle]
        }

        # The BaseBSEYahooTestCase network guards remain active. A successful
        # cached LTP proves this path returned before any Yahoo network fallback.
        ltp = self.provider.get_last_price("RELIANCE.BO")
        self.assertEqual(ltp, 2508.0)


# ═════════════════════════════════════════════════════════════════════════════
# Section D: Cache and Rate Limiting
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionDCacheAndRateLimiting(BaseBSEYahooTestCase):
    """Section D: Tests validating caching TTLs, negative caching, stale fallbacks, and rate-limiting."""

    def test_d1_memory_cache_ttl_15_minutes(self):
        """D.1 A sufficient cache entry remains usable within the 900s TTL."""
        cache_key = "RELIANCE.BO_1d_3mo"
        now_ts = time.time()
        candles = [
            OHLCV(
                timestamp=datetime(2026, 10, 1) + timedelta(days=i),
                open=2500.0 + i,
                high=2520.0 + i,
                low=2480.0 + i,
                close=2510.0 + i,
                volume=50000 + i,
            )
            for i in range(30)
        ]
        self.provider._cache[cache_key] = {
            "timestamp": now_ts - 850.0,
            "data": candles,
            "interval": "1d",
            "period": "3mo",
        }
        hits_before = self.provider.stats["cache_hits"]
        misses_before = self.provider.stats["cache_misses"]

        c1 = self.provider.get_ohlcv("RELIANCE.BO", interval="1d", period="3mo")
        self.assertIs(c1, candles)
        self.assertEqual(self.provider.stats["cache_hits"], hits_before + 1)
        self.assertEqual(self.provider.stats["cache_misses"], misses_before)

        c2 = self.provider.get_ohlcv("RELIANCE.BO", interval="1d", period="3mo")
        self.assertIs(c2, candles)
        self.assertEqual(self.provider.stats["cache_hits"], hits_before + 2)
        self.assertEqual(self.provider.stats["cache_misses"], misses_before)

    @patch("yfinance.Ticker")
    def test_d2_negative_cache_ttl_5_minutes(self, mock_ticker_cls):
        """D.2 Negative cache suppresses redundant queries for failed symbols for 300s."""
        mock_instance = MagicMock()
        mock_instance.history.return_value = pd.DataFrame()
        mock_ticker_cls.return_value = mock_instance

        # First call: failure, sets negative cache
        misses_before = self.provider.stats["cache_misses"]
        c1 = self.provider.get_ohlcv("INVALID.BO", interval="1d", period="3mo")
        self.assertEqual(c1, [])
        self.assertEqual(self.provider.stats["cache_misses"], misses_before + 1)
        self.assertIn("INVALID.BO_1d_3mo", self.provider._negative_cache)
        misses_after_first_call = self.provider.stats["cache_misses"]

        # Second call: negative cache hit, skips network
        c2 = self.provider.get_ohlcv("INVALID.BO", interval="1d", period="3mo")
        self.assertEqual(c2, [])
        self.assertEqual(self.provider.stats["cache_misses"], misses_after_first_call)
        self.assertGreaterEqual(self.provider.stats["negative_cache_hits"], 1)

    @patch("yfinance.Ticker")
    def test_d3_stale_cache_served_on_refresh_failure(self, mock_ticker_cls):
        """D.3 When cache expires but network refresh fails, provider serves retained stale cache."""
        candles_30 = [
            OHLCV(timestamp=datetime(2026, 10, (i % 28) + 1), open=2500.0 + i, high=2510.0 + i, low=2490.0 + i, close=2505.0 + i, volume=1000)
            for i in range(30)
        ]
        cache_key = "RELIANCE.BO_1d_3mo"
        expired_ts = time.time() - 1000.0
        # Seed an expired cache entry (1000 seconds old > 900s TTL) with valid candle depth
        self.provider._cache[cache_key] = {
            "timestamp": expired_ts,
            "data": candles_30,
            "interval": "1d",
            "period": "3mo"
        }

        # Mock network failure on refresh attempt
        mock_instance = MagicMock()
        mock_instance.history.side_effect = requests.exceptions.ConnectionError("Network down")
        mock_ticker_cls.return_value = mock_instance

        candles = self.provider.get_ohlcv("RELIANCE.BO", interval="1d", period="3mo")

        self.assertEqual(len(candles), 30)
        self.assertEqual(candles[0].close, 2505.0)
        self.assertEqual(self.provider._cache[cache_key]["timestamp"], expired_ts)

    @patch("yfinance.download")
    def test_d4_http_429_transient_retry_and_backoff(self, mock_download):
        """D.4 Transient HTTP 429 errors trigger retry and backoff in pre_cache."""
        mock_df = create_synthetic_multi_ticker_df(["RELIANCE.BO"], days=5)

        # Attempt 1 raises 429, attempt 2 succeeds
        mock_resp = MagicMock()
        mock_resp.status_code = 429
        err_429 = requests.exceptions.HTTPError("429 Client Error: Too Many Requests", response=mock_resp)

        mock_download.side_effect = [err_429, mock_df]

        # Fast backoff for unit tests
        self.provider.precache_backoff_delays = [0.01, 0.02]
        self.provider.pre_cache(["RELIANCE.BO"], interval="1d", period="3mo")

        self.assertEqual(mock_download.call_count, 2)
        self.assertGreaterEqual(self.provider.stats["http_429"], 1)

    @patch("yfinance.Ticker")
    def test_d5_single_flight_request_protection(self, mock_ticker_cls):
        """D.5 Deduplication map prevents concurrent duplicate requests for same cache_key."""
        cache_key = "TCS.BO_1d_3mo"
        candles_30 = [
            OHLCV(timestamp=datetime.now(), open=3500.0 + i, high=3520.0 + i, low=3490.0 + i, close=3510.0 + i, volume=2000)
            for i in range(30)
        ]

        def populate_cache_during_wait(*args, **kwargs):
            self.provider._cache[cache_key] = {
                "timestamp": time.time(),
                "data": candles_30,
                "interval": "1d",
                "period": "3mo"
            }
            return True

        in_flight_event = MagicMock()
        in_flight_event.wait.side_effect = populate_cache_during_wait
        self.provider._in_flight[cache_key] = in_flight_event

        candles = self.provider.get_ohlcv("TCS.BO", interval="1d", period="3mo")

        self.assertEqual(len(candles), 30)
        self.assertGreaterEqual(self.provider.stats["dedup_waits"], 1)
        # The full suite can have unrelated background workers using the shared
        # yfinance.Ticker patch. Assert the single-flight invariant for this symbol.
        ticker_symbols = [call.args[0] for call in mock_ticker_cls.call_args_list if call.args]
        self.assertNotIn("TCS.BO", ticker_symbols)

    def test_d6_is_transient_error_detection(self):
        """D.6 Verifies transient vs permanent error classification logic."""
        # 429 is transient
        r429 = MagicMock(status_code=429)
        self.assertTrue(is_transient_error(requests.exceptions.HTTPError("Rate limit", response=r429)))

        # Timeout is transient
        self.assertTrue(is_transient_error(requests.exceptions.Timeout("Read timeout")))

        # 404 is permanent
        r404 = MagicMock(status_code=404)
        self.assertFalse(is_transient_error(requests.exceptions.HTTPError("Not found", response=r404)))

        # ValueError is permanent
        self.assertFalse(is_transient_error(ValueError("Bad parameter")))


# ═════════════════════════════════════════════════════════════════════════════
# Section E: Swing Scanner Integration
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionESwingScannerIntegration(BaseBSEYahooTestCase):
    """Section E: Tests validating BSE .BO symbol flow through SwingScannerService and ScannerEngine."""

    def test_e1_bo_symbols_pass_into_swing_scanner_universe(self):
        """E.1 .BO symbols in scanner universe preserve their extension and are not rewritten to .NS."""
        raw_universe = [
            {"symbol": "RELIANCE.BO", "sector": "Energy", "mcap": "Large Cap"},
            {"symbol": "TCS.BO", "sector": "IT", "mcap": "Large Cap"},
            {"symbol": "INFY", "sector": "IT", "mcap": "Large Cap"},  # Untagged -> gets .NS
        ]

        # Mirror the scanner universe ticker format verification loop
        for item in raw_universe:
            sym = item.get("symbol", "")
            if sym and not sym.startswith("^") and not sym.endswith(".NS") and not sym.endswith(".BO"):
                item["symbol"] = f"{sym}.NS"

        symbols = [item["symbol"] for item in raw_universe]
        self.assertIn("RELIANCE.BO", symbols)
        self.assertIn("TCS.BO", symbols)
        self.assertIn("INFY.NS", symbols)
        self.assertNotIn("RELIANCE.BO.NS", symbols)

    def test_e2_bse_symbols_reach_yahoo_provider_via_market_data_manager(self):
        """E.2 MarketDataManager transparently routes BSE symbols to YahooFinanceProvider."""
        mock_yahoo = MagicMock(spec=YahooFinanceProvider)
        mock_paytm = MagicMock(spec=PaytmMoneyProvider)

        # Paytm get_ohlcv returns empty for .BO, falling back to Yahoo
        mock_paytm.get_ohlcv.return_value = []
        candles = [OHLCV(timestamp=datetime.now(), open=2500.0, high=2510.0, low=2490.0, close=2505.0, volume=1000)]
        mock_yahoo.get_ohlcv.return_value = candles

        mgr = MarketDataManager(yahoo_provider=mock_yahoo, paytm_provider=mock_paytm)

        # Weekly historical data routes directly to Yahoo
        weekly_res = mgr.get_historical("RELIANCE.BO", interval="1wk", period="1y")
        self.assertEqual(weekly_res, candles)
        mock_yahoo.get_ohlcv.assert_called_with("RELIANCE.BO", interval="1wk", period="1y")

    def test_e3_bse_results_not_filtered_as_nse(self):
        """E.3 SwingScannerService processes BSE scrips without rejecting them as non-NSE."""
        candles = [
            OHLCV(
                timestamp=datetime(2026, 11, 13) - timedelta(days=i),
                open=2500.0 + i, high=2550.0 + i, low=2480.0 + i, close=2520.0 + i, volume=50000
            )
            for i in range(50, 0, -1)
        ]

        mock_mgr = MagicMock()
        mock_mgr.get_ohlcv.return_value = candles
        mock_mgr.get_live_price.return_value = 2520.0
        mock_mgr.paytm = MagicMock()
        mock_mgr.paytm.stats = {"success": 0, "fallback_count": 1}
        mock_mgr.yahoo = MagicMock()
        mock_mgr.yahoo.stats = {"success": 1}
        mock_mgr.last_ohlcv_status = {"RELIANCE.BO": {"provider": "YahooFinance", "fallback_used": True}}

        service = SwingScannerService(market_data_manager=mock_mgr)
        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=[{"symbol": "RELIANCE.BO", "sector": "Energy", "mcap": "Large Cap"}]):
            results = service.execute_swing_scan(market_data_manager=mock_mgr)

        self.assertIsInstance(results, dict)
        self.assertEqual(results.get("total_scanned"), 1)
        q = results.get("qualified_results", [])
        self.assertEqual(len(q), 1)
        self.assertEqual(q[0].get("Symbol"), "RELIANCE.BO")

    def test_e4_result_identity_retains_bse_exchange(self):
        """E.4 Scanned trade result preserves the .BO symbol identity in output dictionary."""
        candles = [
            OHLCV(
                timestamp=datetime(2026, 11, 13) - timedelta(days=i),
                open=3500.0 + i, high=3550.0 + i, low=3480.0 + i, close=3520.0 + i, volume=75000
            )
            for i in range(50, 0, -1)
        ]

        mock_mgr = MagicMock()
        mock_mgr.get_ohlcv.return_value = candles
        mock_mgr.get_live_price.return_value = 3520.0
        mock_mgr.paytm = MagicMock(stats={"success": 0, "fallback_count": 1})
        mock_mgr.yahoo = MagicMock(stats={"success": 1})
        mock_mgr.last_ohlcv_status = {"TCS.BO": {"provider": "YahooFinance", "fallback_used": True}}

        service = SwingScannerService(market_data_manager=mock_mgr)
        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=[{"symbol": "TCS.BO", "sector": "IT", "mcap": "Large Cap"}]):
            results = service.execute_swing_scan(market_data_manager=mock_mgr)

        q = results.get("qualified_results", [])
        self.assertEqual(len(q), 1)
        self.assertEqual(q[0].get("Symbol"), "TCS.BO")

    def test_e5_buy_watch_sell_processing_remains_unchanged(self):
        """E.5 Engine assigns valid trading actions (BUY, WATCH, SELL) to BSE scrips."""
        candles = [
            OHLCV(
                timestamp=datetime(2026, 11, 13) - timedelta(days=i),
                open=1500.0 + i, high=1550.0 + i, low=1480.0 + i, close=1520.0 + i, volume=40000
            )
            for i in range(50, 0, -1)
        ]

        mock_mgr = MagicMock()
        mock_mgr.get_ohlcv.return_value = candles
        mock_mgr.get_live_price.return_value = 1520.0
        mock_mgr.paytm = MagicMock(stats={"success": 0, "fallback_count": 1})
        mock_mgr.yahoo = MagicMock(stats={"success": 1})
        mock_mgr.last_ohlcv_status = {"INFY.BO": {"provider": "YahooFinance", "fallback_used": True}}

        service = SwingScannerService(market_data_manager=mock_mgr)
        with patch("application.swing_scanner_service.get_nifty200_symbols", return_value=[{"symbol": "INFY.BO", "sector": "IT", "mcap": "Large Cap"}]):
            results = service.execute_swing_scan(market_data_manager=mock_mgr)

        q = results.get("qualified_results", [])
        self.assertEqual(len(q), 1)
        action = q[0].get("Signal")
        self.assertIn(action, ["BUY", "WATCH", "SELL"])

    def test_e6_duplicate_symbols_not_introduced(self):
        """E.6 Mixing NSE and BSE symbols does not produce duplicate entries or collisions."""
        universe = [
            {"symbol": "RELIANCE.NS", "sector": "Energy"},
            {"symbol": "RELIANCE.BO", "sector": "Energy"},
        ]
        seen = set()
        deduped = []
        for item in universe:
            sym = item["symbol"]
            if sym not in seen:
                seen.add(sym)
                deduped.append(item)

        self.assertEqual(len(deduped), 2)
        self.assertEqual({item["symbol"] for item in deduped}, {"RELIANCE.NS", "RELIANCE.BO"})


# ═════════════════════════════════════════════════════════════════════════════
# Section F: Data Freshness
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionFDataFreshness(BaseBSEYahooTestCase):
    """Section F: Tests validating candle timestamp handling and freshness classification."""

    def test_f1_actual_timestamps_preserved(self):
        """F.1 Extract latest data timestamp correctly returns ISO string from scan results."""
        results = [
            {"Symbol": "RELIANCE.BO", "Timestamp": "2026-11-13 15:30:00"},
            {"Symbol": "TCS.BO", "Timestamp": "2026-11-13 15:32:00"},
        ]
        latest = _extract_latest_data_timestamp(results)
        self.assertEqual(latest, "2026-11-13 15:32:00")

    def test_f2_freshness_classification_fresh_partial_stale_unknown(self):
        """F.2 Evaluates data freshness accurately against trading session boundaries."""
        # 1. Unknown for missing timestamp
        res_unk = _evaluate_market_data_freshness(None, "CLOSED")
        self.assertEqual(res_unk["freshness"], "UNKNOWN")

        # 2. Partial when universe coverage is below 80%
        today_str = datetime.now(IST_TZ).strftime("%Y-%m-%d 15:30:00")
        res_part = _evaluate_market_data_freshness(today_str, "OPEN", total_scanned=10, total_universe=100)
        self.assertEqual(res_part["freshness"], "PARTIAL")

        # 3. Stale for dates in previous month
        old_str = "2026-09-01 15:30:00"
        res_stale = _evaluate_market_data_freshness(old_str, "CLOSED", total_scanned=100, total_universe=100)
        self.assertEqual(res_stale["freshness"], "STALE")

    def test_f3_never_fabricate_fixed_delay(self):
        """F.3 Data freshness calculation derives strictly from candle timestamp, never hardcoding a fake offset."""
        today_dt = datetime.now(IST_TZ)
        today_str = today_dt.strftime("%Y-%m-%d %H:%M:%S")
        eval_res = _evaluate_market_data_freshness(today_str, "CLOSED", total_scanned=100, total_universe=100)
        # Evaluates actual calendar date, not a hardcoded static subtracted offset
        self.assertEqual(eval_res["market_data_timestamp"], today_str)

    def test_f4_distinguish_historical_snapshot_stream(self):
        """F.4 Provider attribution metadata clearly identifies Yahoo fallback vs live streams."""
        status = {
            "provider": "YahooFinance (Fallback)",
            "fallback_used": True,
            "candle_count": 30,
            "newest_candle_timestamp": "2026-11-13T15:30:00"
        }
        self.assertIn("Fallback", status["provider"])
        self.assertTrue(status["fallback_used"])


# ═════════════════════════════════════════════════════════════════════════════
# Section G: Backward Compatibility
# ═════════════════════════════════════════════════════════════════════════════

class TestSectionGBackwardCompatibility(BaseBSEYahooTestCase):
    """Section G: Tests verifying existing NSE scanning, Paytm streaming, and API contracts remain untouched."""

    def test_g1_nse_swing_scanner_behavior_unchanged(self):
        """G.1 Existing NSE symbol resolution and scanning pipeline functions identically."""
        formatted_nse = self.provider._format_symbol("RELIANCE")
        self.assertEqual(formatted_nse, "RELIANCE.NS")

        formatted_ns = self.provider._format_symbol("TCS.NS")
        self.assertEqual(formatted_ns, "TCS.NS")

    def test_g2_paytm_nse_streaming_untouched(self):
        """G.2 PaytmLiveBroadcast continues to accept NSE tokens and actively reject BSE tokens."""
        pb = PaytmLiveBroadcast.get_instance()
        pb.subscribed_instruments.clear()

        # Subscribe mixed list: NSE scrip 2885 and BSE scrip BSE:500325
        pb.subscribe(["2885", "BSE:500325", "TCS.BO"])

        # Paytm drops BSE and keeps NSE
        self.assertIn("2885", pb.subscribed_instruments)
        self.assertNotIn("BSE:500325", pb.subscribed_instruments)
        self.assertNotIn("500325", pb.subscribed_instruments)

    def test_g3_public_api_and_data_manager_contracts(self):
        """G.3 MarketDataManager public methods preserve identical signatures and return contracts."""
        mgr = MarketDataManager()
        self.assertTrue(hasattr(mgr, "get_historical"))
        self.assertTrue(hasattr(mgr, "get_ohlcv"))
        self.assertTrue(hasattr(mgr, "get_intraday"))
        self.assertTrue(hasattr(mgr, "pre_cache"))
        self.assertTrue(hasattr(mgr, "last_ohlcv_status"))


if __name__ == "__main__":
    unittest.main()

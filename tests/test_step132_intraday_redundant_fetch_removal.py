import unittest
import socket
from unittest.mock import MagicMock, patch, call
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any
import pandas as pd

from application.intraday_scanner_service import (
    IntradayScannerService,
    IntradayScanResultList,
    _resolve_reusable_timeframe,
    _normalize_ohlcv_container,
    _IntradayMarketDataCacheWrapper
)
from core.models.domain_models import ScanResult, SignalStrength
from market.data_provider import OHLCV


class TestStep132IntradayRedundantFetchRemoval(unittest.TestCase):
    """
    STEP 132 Regression Test Suite:
    Eliminates redundant market-data network calls in the Intraday scanner by reusing
    timeframe data (5m, 15m, 1h) already fetched during ScannerEngine.scan_market() or
    present on ScanResult, while strictly preserving genuine 1d fetches and rejecting
    incorrect timeframe substitutions.
    """

    def setUp(self):
        self.ist_tz = timezone(timedelta(hours=5, minutes=30))
        self.base_time = datetime(2026, 10, 30, 10, 15, tzinfo=self.ist_tz)
        orig_connect = socket.socket.connect

        def _offline_connect(sock_self, address):
            host = address[0] if isinstance(address, tuple) else str(address)
            if host not in ("127.0.0.1", "localhost", "::1"):
                raise RuntimeError(f"External network call blocked in offline test: {host}")
            return orig_connect(sock_self, address)

        self._net_patchers = [
            patch.object(socket.socket, "connect", _offline_connect),
            patch("requests.get", side_effect=RuntimeError("External requests.get blocked in offline test")),
            patch("requests.Session.request", side_effect=RuntimeError("External requests.Session.request blocked in offline test")),
        ]
        for p in self._net_patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self._net_patchers):
            p.stop()

    def _create_mock_candles(self, count: int = 25, interval_minutes: int = 5, timeframe: str = "5m") -> List[OHLCV]:
        candles = []
        for i in range(count):
            t = self.base_time + timedelta(minutes=i * interval_minutes)
            candles.append(OHLCV(
                timestamp=t,
                open=100.0 + i,
                high=105.0 + i,
                low=99.0 + i,
                close=103.0 + i,
                volume=1000 * (i + 1)
            ))
        return candles

    def _create_mock_scan_result(self, symbol: str, score: float = 85.0, signal_str: str = "BUY") -> ScanResult:
        sr = ScanResult(
            symbol=symbol,
            company_name=symbol.replace(".NS", ""),
            sector="Finance",
            trend_direction="BULLISH",
            trend_score=score,
            momentum_score=score,
            structure_score=score,
            volume_score=score,
            volatility_score=50.0,
            relative_strength_score=score,
            risk_score=50.0,
            mtf_score=5.0,
            total_score=score,
            price=1500.0,
            volume=75000.0,
            signal=SignalStrength.BUY if signal_str == "BUY" else SignalStrength.WATCH,
            timestamp=datetime.now(),
            status="RANKED"
        )
        setattr(sr, "oi_change_pct", 4.5)
        setattr(sr, "pcr", 0.9)
        setattr(sr, "max_pain", 1500)
        setattr(sr, "total_oi", 600000)
        setattr(sr, "fno_bias", "BULLISH")
        setattr(sr, "adjusted_score", score)
        setattr(sr, "confidence", 85.0)
        setattr(sr, "adx_value", 30.0)
        return sr

    # ─────────────────────────────────────────────────────────────────────────
    # 1. Existing 5m ScanResult data is reused without an additional request
    # ─────────────────────────────────────────────────────────────────────────
    def test_01_existing_5m_scanresult_reused_without_additional_request(self):
        """
        Verify that when 5m data already exists on ScanResult (as List[OHLCV] or DataFrame),
        it is reused directly and the fallback provider fetch is NEVER called.
        """
        r = self._create_mock_scan_result("RELIANCE.NS")
        mock_candles_5m = self._create_mock_candles(25, 5, "5m")
        setattr(r, "ohlcv_5m", mock_candles_5m)

        mock_fallback = MagicMock()
        result = _resolve_reusable_timeframe(
            result=r,
            target_timeframe="5m",
            cache_key=("RELIANCE.NS", "5m", "5d"),
            cache_provider=None,
            fallback_fn=mock_fallback
        )

        # Fallback fetch must NOT be called
        mock_fallback.assert_not_called()
        self.assertEqual(len(result), 25)
        self.assertEqual(result[0].open, mock_candles_5m[0].open)
        self.assertEqual(result[-1].close, mock_candles_5m[-1].close)

        # Also verify with DataFrame container
        df_5m = pd.DataFrame([
            {"Open": 100.0, "High": 105.0, "Low": 99.0, "Close": 104.0, "Volume": 5000, "Datetime": self.base_time}
        ])
        r_df = self._create_mock_scan_result("TCS.NS")
        setattr(r_df, "df_5m", df_5m)

        mock_fallback_df = MagicMock()
        res_df = _resolve_reusable_timeframe(
            result=r_df,
            target_timeframe="5m",
            cache_key=("TCS.NS", "5m", "5d"),
            cache_provider=None,
            fallback_fn=mock_fallback_df
        )
        mock_fallback_df.assert_not_called()
        self.assertEqual(len(res_df), 1)
        self.assertEqual(res_df[0].close, 104.0)

    # ─────────────────────────────────────────────────────────────────────────
    # 2. Existing 15m data is reused
    # ─────────────────────────────────────────────────────────────────────────
    def test_02_existing_15m_data_reused(self):
        """
        Verify that existing 15m data on ScanResult is reused without calling provider fetch.
        """
        r = self._create_mock_scan_result("HDFCBANK.NS")
        mock_candles_15m = self._create_mock_candles(20, 15, "15m")
        setattr(r, "ohlcv_15m", mock_candles_15m)

        mock_fallback = MagicMock()
        result = _resolve_reusable_timeframe(
            result=r,
            target_timeframe="15m",
            cache_key=("HDFCBANK.NS", "15m", "5d"),
            cache_provider=None,
            fallback_fn=mock_fallback
        )

        mock_fallback.assert_not_called()
        self.assertEqual(len(result), 20)
        self.assertEqual(result[0].open, mock_candles_15m[0].open)

    # ─────────────────────────────────────────────────────────────────────────
    # 3. Existing 1h data is reused
    # ─────────────────────────────────────────────────────────────────────────
    def test_03_existing_1h_data_reused(self):
        """
        Verify that existing 1h data on ScanResult is reused without calling provider fetch.
        """
        r = self._create_mock_scan_result("ICICIBANK.NS")
        mock_candles_1h = self._create_mock_candles(20, 60, "1h")
        setattr(r, "ohlcv_1h", mock_candles_1h)

        mock_fallback = MagicMock()
        result = _resolve_reusable_timeframe(
            result=r,
            target_timeframe="1h",
            cache_key=("ICICIBANK.NS", "1h", "1mo"),
            cache_provider=None,
            fallback_fn=mock_fallback
        )

        mock_fallback.assert_not_called()
        self.assertEqual(len(result), 20)
        self.assertEqual(result[-1].close, mock_candles_1h[-1].close)

    # ─────────────────────────────────────────────────────────────────────────
    # 4. Missing 1d data still follows legitimate existing retrieval path
    # ─────────────────────────────────────────────────────────────────────────
    def test_04_missing_1d_data_follows_legitimate_existing_retrieval_path(self):
        """
        Verify that when 1d data is genuinely absent (as expected in INTRADAY mode),
        it calls the fallback provider fetch. If genuine daily data IS already present,
        no fetch occurs.
        """
        r = self._create_mock_scan_result("SBIN.NS")
        # Attach 5m, 15m, 1h but leave 1d completely missing
        setattr(r, "ohlcv_5m", self._create_mock_candles(25, 5))
        setattr(r, "ohlcv_15m", self._create_mock_candles(20, 15))
        setattr(r, "ohlcv_1h", self._create_mock_candles(20, 60))

        daily_candles = self._create_mock_candles(30, 1440, "1d")
        mock_fallback = MagicMock(return_value=daily_candles)

        result = _resolve_reusable_timeframe(
            result=r,
            target_timeframe="1d",
            cache_key=("SBIN.NS", "1d", "1mo"),
            cache_provider=None,
            fallback_fn=mock_fallback,
            reject_mismatched=True
        )

        # 1d was missing, so fallback MUST have been called exactly once
        mock_fallback.assert_called_once()
        self.assertEqual(len(result), 30)
        self.assertEqual(result[0].open, daily_candles[0].open)

        # Conversely, if genuine 1d IS attached to r, fallback is NOT called
        setattr(r, "ohlcv_1d", daily_candles)
        mock_fallback_2 = MagicMock()
        res_with_1d = _resolve_reusable_timeframe(
            result=r,
            target_timeframe="1d",
            cache_key=("SBIN.NS", "1d", "1mo"),
            cache_provider=None,
            fallback_fn=mock_fallback_2,
            reject_mismatched=True
        )
        mock_fallback_2.assert_not_called()
        self.assertEqual(len(res_with_1d), 30)

    # ─────────────────────────────────────────────────────────────────────────
    # 5. Incorrect timeframe substitution is rejected
    # ─────────────────────────────────────────────────────────────────────────
    def test_05_incorrect_timeframe_substitution_is_rejected(self):
        """
        Verify that non-daily data (such as 1wk weekly candles or 15m candles)
        is strictly rejected as a substitute for 1d, and triggers the legitimate fallback.
        """
        r = self._create_mock_scan_result("INFY.NS")
        weekly_candles = self._create_mock_candles(10, 10080, "1wk")
        setattr(r, "ohlcv_weekly", weekly_candles)
        setattr(r, "ohlcv_1wk", weekly_candles)

        daily_candles = self._create_mock_candles(30, 1440, "1d")
        mock_fallback = MagicMock(return_value=daily_candles)

        result = _resolve_reusable_timeframe(
            result=r,
            target_timeframe="1d",
            cache_key=("INFY.NS", "1d", "1mo"),
            cache_provider=None,
            fallback_fn=mock_fallback,
            reject_mismatched=True
        )

        # Weekly data on r must NOT have been used for 1d!
        mock_fallback.assert_called_once()
        self.assertEqual(len(result), 30)
        self.assertEqual(result[0].open, daily_candles[0].open)

        # Also test explicit mismatched metadata tagged onto candidate
        class TaggedCandles(list):
            pass

        mock_fallback_mismatch = MagicMock(return_value=daily_candles)
        mislabeled_candles = TaggedCandles(self._create_mock_candles(10, 10080, "1wk"))
        mislabeled_candles.timeframe = "1wk"
        setattr(r, "ohlcv_1d", mislabeled_candles)

        result_mismatch = _resolve_reusable_timeframe(
            result=r,
            target_timeframe="1d",
            cache_key=("INFY.NS", "1d", "1mo"),
            cache_provider=None,
            fallback_fn=mock_fallback_mismatch,
            reject_mismatched=True
        )
        mock_fallback_mismatch.assert_called_once()
        self.assertEqual(len(result_mismatch), 30)

    # ─────────────────────────────────────────────────────────────────────────
    # 6. Existing data, timestamps and provider metadata are preserved
    # ─────────────────────────────────────────────────────────────────────────
    def test_06_data_timestamps_and_provider_metadata_preserved(self):
        """
        Verify that candidate timestamps, candle freshness, and provider attribution
        metadata remain uncorrupted during reuse.
        """
        mock_manager = MagicMock()
        mock_manager.is_connected.return_value = True
        mock_manager.last_ohlcv_status = {
            "TATASTEEL.NS": {
                "provider": "PaytmMoney",
                "fallback_used": False,
                "http_status": 200,
                "newest_candle_timestamp": "2026-10-30T10:15:00+05:30"
            }
        }
        mock_manager.get_live_price.return_value = 160.0
        mock_manager.get_live_quote.return_value = {"volume": 200000}
        mock_manager.get_history.return_value = self._create_mock_candles(30, 1440, "1d")

        wrapper = _IntradayMarketDataCacheWrapper(mock_manager)

        # Put 5m candles into wrapper cache
        candles_5m = self._create_mock_candles(25, 5, "5m")
        wrapper._cache[("TATASTEEL.NS", "5m", "5d")] = candles_5m
        wrapper._cache[("TATASTEEL.NS", "15m", "5d")] = self._create_mock_candles(20, 15, "15m")
        wrapper._cache[("TATASTEEL.NS", "1h", "1mo")] = self._create_mock_candles(20, 60, "1h")

        # Provider metadata delegation check
        self.assertEqual(wrapper.last_ohlcv_status, mock_manager.last_ohlcv_status)
        self.assertTrue(wrapper.is_connected())

        # Verify timestamp preservation
        r = self._create_mock_scan_result("TATASTEEL.NS")
        reused_5m = _resolve_reusable_timeframe(
            result=r,
            target_timeframe="5m",
            cache_key=("TATASTEEL.NS", "5m", "5d"),
            cache_provider=wrapper,
            fallback_fn=lambda: mock_manager.get_history("TATASTEEL.NS", interval="5m", period="5d")
        )
        self.assertEqual(len(reused_5m), 25)
        self.assertEqual(reused_5m[-1].timestamp, candles_5m[-1].timestamp)

    # ─────────────────────────────────────────────────────────────────────────
    # 7. Scanner results and counts remain unchanged for identical fixtures
    # ─────────────────────────────────────────────────────────────────────────
    @patch("application.intraday_scanner_service.get_fno_symbols")
    @patch("market.market_data_manager.MarketDataManager")
    @patch("scanner.scanner_engine.ScannerEngine.scan_market")
    def test_07_scanner_results_and_counts_remain_unchanged(
        self, mock_scan_market, mock_mdm_cls, mock_get_fno
    ):
        """
        Verify that reusing in-memory timeframe data preserves identical candidate
        evaluation, decision outputs, and universe count structures.
        """
        universe_symbols = [f"STOCK_{i:02d}.NS" for i in range(5)]
        mock_get_fno.return_value = [{"symbol": s, "sector": "General"} for s in universe_symbols]

        mock_manager = MagicMock()
        mock_manager.is_connected.return_value = True
        mock_manager.get_live_price.return_value = 500.0
        mock_manager.get_live_quote.return_value = {"volume": 80000}
        mock_manager.get_history.return_value = self._create_mock_candles(30, 1440, "1d")
        mock_manager.last_ohlcv_status = {}
        mock_mdm_cls.return_value = mock_manager

        # Create mock candidate with pre-populated timeframe data
        candidates = []
        for sym in universe_symbols:
            c = self._create_mock_scan_result(sym, score=85.0)
            setattr(c, "ohlcv_5m", self._create_mock_candles(25, 5))
            setattr(c, "ohlcv_15m", self._create_mock_candles(20, 15))
            setattr(c, "ohlcv_1h", self._create_mock_candles(20, 60))
            candidates.append(c)

        mock_scan_market.return_value = candidates

        service = IntradayScannerService()
        result = service.execute_intraday_scan(timeframe="5m")

        self.assertIsInstance(result, IntradayScanResultList)
        self.assertEqual(result.get("total_universe"), 5)
        self.assertEqual(result.get("total_scanned"), 5)

    # ─────────────────────────────────────────────────────────────────────────
    # 8. Provider-call counters demonstrate exactly which requests were eliminated
    # ─────────────────────────────────────────────────────────────────────────
    @patch("application.intraday_scanner_service.get_fno_symbols")
    @patch("market.market_data_manager.MarketDataManager")
    @patch("scanner.scanner_engine.ScannerEngine.scan_market")
    def test_08_provider_call_counters_demonstrate_eliminated_requests(
        self, mock_scan_market, mock_mdm_cls, mock_get_fno
    ):
        """
        Verify provider-call counters:
        For 5 qualified candidate stocks flowing through the pipeline:
        - Naive baseline without reuse:
          5 stocks × (5m + 15m + 1h + 1d) = 20 post-processing calls to get_history.
        - STEP 132 optimized pipeline:
          5m calls eliminated: 5
          15m calls eliminated: 5
          1h calls eliminated: 5
          1d calls preserved: 5 (genuine daily fetch)
          Total post-processing calls: 5 (a 75% reduction!)
        """
        symbols = [f"SYM_{i:02d}.NS" for i in range(5)]
        mock_get_fno.return_value = [{"symbol": s, "sector": "Auto"} for s in symbols]

        mock_manager = MagicMock()
        mock_manager.is_connected.return_value = True
        mock_manager.get_live_price.return_value = 1200.0
        mock_manager.get_live_quote.return_value = {"volume": 60000}
        mock_manager.get_history.return_value = self._create_mock_candles(30, 1440, "1d")
        mock_manager.last_ohlcv_status = {}
        mock_mdm_cls.return_value = mock_manager

        # Set up candidates that have 5m, 15m, 1h attached from the scan pass
        candidates = []
        for s in symbols:
            cand = self._create_mock_scan_result(s, score=80.0)
            setattr(cand, "ohlcv_5m", self._create_mock_candles(25, 5))
            setattr(cand, "ohlcv_15m", self._create_mock_candles(20, 15))
            setattr(cand, "ohlcv_1h", self._create_mock_candles(20, 60))
            candidates.append(cand)

        mock_scan_market.return_value = candidates

        service = IntradayScannerService()
        service.execute_intraday_scan(timeframe="5m")

        # Inspect all calls made to mock_manager.get_history
        history_calls = mock_manager.get_history.call_args_list

        calls_5m = [c for c in history_calls if c.kwargs.get("interval") == "5m" or (len(c.args) > 1 and c.args[1] == "5m")]
        calls_15m = [c for c in history_calls if c.kwargs.get("interval") == "15m" or (len(c.args) > 1 and c.args[1] == "15m")]
        calls_1h = [c for c in history_calls if c.kwargs.get("interval") == "1h" or (len(c.args) > 1 and c.args[1] == "1h")]
        calls_1d = [c for c in history_calls if c.kwargs.get("interval") == "1d" or (len(c.args) > 1 and c.args[1] == "1d")]

        # EXACT REDUCTION ASSERTIONS:
        # Redundant calls must be ZERO:
        self.assertEqual(len(calls_5m), 0, f"Expected 0 redundant 5m calls, got {len(calls_5m)}")
        self.assertEqual(len(calls_15m), 0, f"Expected 0 redundant 15m calls, got {len(calls_15m)}")
        self.assertEqual(len(calls_1h), 0, f"Expected 0 redundant 1h calls, got {len(calls_1h)}")

        # Legitimate 1d calls must be preserved (1 per candidate):
        self.assertEqual(len(calls_1d), 5, f"Expected 5 legitimate 1d calls, got {len(calls_1d)}")

        # Total calls reduced from 20 to 5 (exactly 15 eliminated):
        self.assertEqual(len(history_calls), 5)


if __name__ == "__main__":
    unittest.main()

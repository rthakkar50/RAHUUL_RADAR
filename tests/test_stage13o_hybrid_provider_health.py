import datetime as real_datetime
import unittest
from unittest.mock import MagicMock, patch

import api.main as api_main
from market.paytm_websocket import PaytmLiveBroadcast


def _fixed_utc_for_ist(hour: int, minute: int, weekday_offset: int = 0):
    """Returns a fake datetime class whose .now(tz) yields an IST-equivalent UTC datetime."""
    # 2026-12-17 is Thursday (weekday 3)
    base_ist = real_datetime.datetime(
        2026, 12, 17 + weekday_offset, hour, minute, 0, tzinfo=real_datetime.timezone.utc
    )
    utc_dt = base_ist - real_datetime.timedelta(hours=5, minutes=30)

    class _FakeDateTime(real_datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return utc_dt if tz is not None else utc_dt.replace(tzinfo=None)

    return _FakeDateTime


def _mock_ws_instance(connected=True, ticks=10, tick_age=1.0, stale_timeout=15.0):
    ws = MagicMock()
    ws.stale_timeout = stale_timeout
    ws.get_diagnostics.return_value = {
        "websocket_connected": connected,
        "market_ticks_received_total": ticks,
        "last_market_tick_age_seconds": tick_age,
    }
    return ws


class TestStage13OHybridProviderHealth(unittest.TestCase):
    def setUp(self):
        PaytmLiveBroadcast._instance = None

    def tearDown(self):
        PaytmLiveBroadcast._instance = None

    def test_01_native_paytm_healthy(self):
        scan_data = {"provider_statistics": {"paytm": {"success": 50, "fallback_count": 0}, "yahoo": {"success": 0, "total_requests": 0}}}
        with patch("api.main._check_paytm_authenticated", return_value=True):
            meta = api_main._get_provider_metadata(mode="LIVE", scan_data=scan_data)
        self.assertEqual(meta["provider_mode"], "NATIVE_PAYTM")
        self.assertEqual(meta["provider_health"], "HEALTHY")
        self.assertFalse(meta["fallback_used"])

    def test_02_03_hybrid_fallback_healthy_when_market_open_and_ws_fresh(self):
        scan_data = {
            "provider_statistics": {
                "paytm": {"success": 198, "fallback_count": 208},
                "yahoo": {"total_requests": 808, "success": 824, "failure": 0, "timeout": 0, "http_429": 0, "average_latency_ms": 168.4},
            }
        }
        PaytmLiveBroadcast._instance = _mock_ws_instance(connected=True, ticks=2639, tick_age=0.5, stale_timeout=15.0)
        with patch("api.main._check_paytm_authenticated", return_value=True), \
             patch("api.main.datetime", _fixed_utc_for_ist(12, 30)):
            meta = api_main._get_provider_metadata(mode="LIVE", scan_data=scan_data)
        self.assertEqual(meta["market_status"], "OPEN")
        self.assertEqual(meta["provider_mode"], "HYBRID_FALLBACK")
        self.assertEqual(meta["provider_health"], "HEALTHY")
        self.assertTrue(meta["fallback_used"])

    def test_04_market_open_disconnected_ws_is_degraded(self):
        scan_data = {
            "provider_statistics": {
                "paytm": {"success": 100, "fallback_count": 50},
                "yahoo": {"total_requests": 50, "success": 50, "failure": 0},
            }
        }
        PaytmLiveBroadcast._instance = _mock_ws_instance(connected=False, ticks=10, tick_age=1.0)
        with patch("api.main._check_paytm_authenticated", return_value=True), \
             patch("api.main.datetime", _fixed_utc_for_ist(11, 0)):
            meta = api_main._get_provider_metadata(mode="LIVE", scan_data=scan_data)
        self.assertEqual(meta["provider_mode"], "HYBRID_FALLBACK")
        self.assertEqual(meta["provider_health"], "DEGRADED")

    def test_05_market_open_stale_ws_ticks_is_degraded(self):
        scan_data = {
            "provider_statistics": {
                "paytm": {"success": 100, "fallback_count": 50},
                "yahoo": {"total_requests": 50, "success": 50, "failure": 0},
            }
        }
        PaytmLiveBroadcast._instance = _mock_ws_instance(connected=True, ticks=10, tick_age=25.0, stale_timeout=15.0)
        with patch("api.main._check_paytm_authenticated", return_value=True), \
             patch("api.main.datetime", _fixed_utc_for_ist(11, 0)):
            meta = api_main._get_provider_metadata(mode="LIVE", scan_data=scan_data)
        self.assertEqual(meta["provider_mode"], "HYBRID_FALLBACK")
        self.assertEqual(meta["provider_health"], "DEGRADED")

    def test_06_market_closed_stale_ws_not_degraded(self):
        scan_data = {
            "provider_statistics": {
                "paytm": {"success": 100, "fallback_count": 50},
                "yahoo": {"total_requests": 50, "success": 50, "failure": 0},
            }
        }
        PaytmLiveBroadcast._instance = _mock_ws_instance(connected=False, ticks=0, tick_age=999.0)
        with patch("api.main._check_paytm_authenticated", return_value=True), \
             patch("api.main.datetime", _fixed_utc_for_ist(19, 0)):
            meta = api_main._get_provider_metadata(mode="LIVE", scan_data=scan_data)
        self.assertEqual(meta["market_status"], "CLOSED")
        self.assertEqual(meta["provider_mode"], "HYBRID_FALLBACK")
        self.assertEqual(meta["provider_health"], "HEALTHY")

    def test_07_yahoo_failures_cause_degraded(self):
        scan_data = {
            "provider_statistics": {
                "paytm": {"success": 100, "fallback_count": 50},
                "yahoo": {"total_requests": 50, "success": 45, "failure": 5, "timeout": 0, "http_429": 0},
            }
        }
        PaytmLiveBroadcast._instance = _mock_ws_instance(connected=True, ticks=100, tick_age=0.5)
        with patch("api.main._check_paytm_authenticated", return_value=True), \
             patch("api.main.datetime", _fixed_utc_for_ist(12, 0)):
            meta = api_main._get_provider_metadata(mode="LIVE", scan_data=scan_data)
        self.assertEqual(meta["provider_mode"], "HYBRID_FALLBACK")
        self.assertEqual(meta["provider_health"], "DEGRADED")

    def test_08_paytm_auth_failure_yields_yahoo_fallback_degraded(self):
        scan_data = {
            "provider_statistics": {
                "paytm": {"success": 0, "fallback_count": 20},
                "yahoo": {"total_requests": 20, "success": 20, "failure": 0},
            }
        }
        with patch("api.main._check_paytm_authenticated", return_value=False):
            meta = api_main._get_provider_metadata(mode="LIVE", scan_data=scan_data)
        self.assertEqual(meta["provider_mode"], "YAHOO_FALLBACK_ONLY")
        self.assertEqual(meta["provider_health"], "DEGRADED")
        self.assertTrue(meta["fallback_used"])

    def test_09_no_successful_provider_or_fallback_is_offline(self):
        scan_data = {
            "provider_statistics": {
                "paytm": {"success": 0, "fallback_count": 5},
                "yahoo": {"total_requests": 5, "success": 0, "failure": 5},
            }
        }
        with patch("api.main._check_paytm_authenticated", return_value=False):
            meta = api_main._get_provider_metadata(mode="LIVE", scan_data=scan_data)
        self.assertEqual(meta["provider_health"], "OFFLINE")

    def test_10_missing_ws_instance_handled_without_creating_singleton(self):
        PaytmLiveBroadcast._instance = None
        scan_data = {
            "provider_statistics": {
                "paytm": {"success": 100, "fallback_count": 50},
                "yahoo": {"total_requests": 50, "success": 50, "failure": 0},
            }
        }
        with patch("api.main._check_paytm_authenticated", return_value=True), \
             patch("api.main.datetime", _fixed_utc_for_ist(12, 0)):
            meta = api_main._get_provider_metadata(mode="LIVE", scan_data=scan_data)
        self.assertIsNone(PaytmLiveBroadcast._instance)
        self.assertEqual(meta["provider_health"], "DEGRADED")

    def test_11_counter_inconsistency_zero_total_requests_not_trusted(self):
        scan_data = {
            "provider_statistics": {
                "paytm": {"success": 100, "fallback_count": 50},
                "yahoo": {"total_requests": 0, "success": 25, "failure": 0},
            }
        }
        with patch("api.main._check_paytm_authenticated", return_value=True):
            meta = api_main._get_provider_metadata(mode="LIVE", scan_data=scan_data)
        # effective_yahoo_success clamped to 0 when total_requests=0 -> does not claim HEALTHY HYBRID_FALLBACK
        self.assertNotEqual(meta["provider_health"], "HEALTHY")

    def test_12_response_schema_compatibility(self):
        scan_data = {
            "provider_statistics": {
                "paytm": {"success": 10, "fallback_count": 5},
                "yahoo": {"total_requests": 5, "success": 5, "failure": 0, "average_latency_ms": 120.0},
            }
        }
        PaytmLiveBroadcast._instance = _mock_ws_instance(connected=True, ticks=50, tick_age=1.0)
        with patch("api.main._check_paytm_authenticated", return_value=True), \
             patch("api.main.datetime", _fixed_utc_for_ist(12, 0)):
            meta = api_main._get_provider_metadata(mode="LIVE", scan_data=scan_data)
        expected_keys = {
            "provider",
            "market_status",
            "timestamp",
            "server_timestamp",
            "provider_latency",
            "provider_health",
            "provider_mode",
            "provider_status_detail",
            "fallback_used",
            "paytm_authenticated",
        }
        self.assertEqual(set(meta.keys()), expected_keys)


if __name__ == "__main__":
    unittest.main()

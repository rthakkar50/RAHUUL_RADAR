import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from market.market_data_manager import MarketDataManager
from market.paytm_websocket import PaytmLiveBroadcast


class TestStage13DPaytmWebSocketAndMapping(unittest.TestCase):
    def test_01_zero_subscriptions_do_not_trigger_stale_disconnect(self):
        ws_client = PaytmLiveBroadcast(stale_timeout=15.0)
        fake_ws = MagicMock()
        ws_client.ws = fake_ws
        ws_client._connected = True
        ws_client.last_msg_time = 100.0
        ws_client.subscribed_instruments.clear()

        triggered = ws_client._check_stale_once(now=125.0)
        self.assertFalse(triggered)
        fake_ws.close.assert_not_called()

    def test_02_pong_updates_last_msg_time_and_active_sub_triggers_genuine_stale(self):
        ws_client = PaytmLiveBroadcast(stale_timeout=15.0)
        fake_ws = MagicMock()
        ws_client.ws = fake_ws
        ws_client._connected = True
        ws_client.subscribed_instruments.add("2885")
        ws_client.last_msg_time = 100.0

        # Pong updates last_msg_time
        ws_client.last_ping_time = 109.9
        ws_client._on_pong(fake_ws, b"")
        self.assertGreater(ws_client.last_msg_time, 100.0)

        # Genuine stale (> 15.0s) with active subscription triggers force-close
        ws_client.last_msg_time = 200.0
        triggered = ws_client._check_stale_once(now=216.0)
        self.assertTrue(triggered)
        fake_ws.close.assert_called_once()
        self.assertIn("Stale connection detected", ws_client.last_disconnect_reason)

    def test_03_ping_interval_10_and_timeout_5_with_reconnect_preserved(self):
        ws_client = PaytmLiveBroadcast(stale_timeout=15.0)
        ws_client.public_access_token = "dummy_jwt_for_mock_test"
        ws_client._should_reconnect = True

        recorded_kwargs = {}

        class FakeApp:
            def __init__(self, url, **kwargs):
                self.url = url

            def run_forever(self, **kwargs):
                recorded_kwargs.update(kwargs)
                ws_client._should_reconnect = False

            def close(self):
                pass

        with patch("market.paytm_websocket.websocket", SimpleNamespace(WebSocketApp=FakeApp)):
            ws_client._ws_run_loop()

        self.assertEqual(recorded_kwargs.get("ping_interval"), 10)
        self.assertEqual(recorded_kwargs.get("ping_timeout"), 5)

    def test_04_connect_rejects_empty_token(self):
        ws_client = PaytmLiveBroadcast()
        ws_client.public_access_token = ""
        self.assertFalse(ws_client.connect())

    def test_05_nse_symbol_resolves_numeric_id_filters_unresolved_and_dedups(self):
        mdm = MarketDataManager.__new__(MarketDataManager)
        mdm.market_provider = "paytm"
        mdm.yahoo = MagicMock()
        mdm.angel = None
        mdm.dhan = None
        mdm.paytm = MagicMock()
        mdm.paytm.ws_cache = MagicMock()

        mapping = {
            "RELIANCE.NS": "2885",
            "RELIANCE": "2885",
            "INFY.NS": "1594",
            "UNKNOWN.NS": "UNKNOWN",
            "EMPTY.NS": "",
        }
        mdm.paytm._get_security_id.side_effect = lambda s: mapping.get(s, "UNKNOWN")

        ok = mdm.subscribe(["RELIANCE.NS", "RELIANCE", "INFY.NS", "UNKNOWN.NS", "EMPTY.NS", "TCS.BO"])
        self.assertTrue(ok)
        mdm.paytm.ws_cache.subscribe.assert_called_once_with(["2885", "1594"])

        # Unsubscribe resolves and deduplicates identically
        ok_unsub = mdm.unsubscribe(["RELIANCE.NS", "RELIANCE", "UNKNOWN.NS"])
        self.assertTrue(ok_unsub)
        mdm.paytm.ws_cache.unsubscribe.assert_called_once_with(["2885"])

    def test_06_all_unresolved_symbols_not_subscribed_and_bse_preserved(self):
        mdm = MarketDataManager.__new__(MarketDataManager)
        mdm.paytm = MagicMock()
        mdm.paytm.ws_cache = MagicMock()
        mdm.paytm._get_security_id.return_value = "UNRESOLVED"

        self.assertFalse(mdm.subscribe(["FAKE.NS"]))
        mdm.paytm.ws_cache.subscribe.assert_not_called()

        # BSE-only returns True without calling Paytm ws_cache
        self.assertTrue(mdm.subscribe(["TCS.BO"]))
        mdm.paytm.ws_cache.subscribe.assert_not_called()

        # Non-Paytm fallback when paytm is absent
        mdm.paytm = None
        self.assertFalse(mdm.subscribe(["RELIANCE.NS"]))


if __name__ == "__main__":
    unittest.main()

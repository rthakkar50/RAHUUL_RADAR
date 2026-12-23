import asyncio
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import api.main as api_main
from market.paytm_websocket import PaytmLiveBroadcast


class TestStage13HOAuthWebSocketTokenSync(unittest.TestCase):
    def setUp(self):
        PaytmLiveBroadcast._instance = None

    def tearDown(self):
        if PaytmLiveBroadcast._instance is not None:
            PaytmLiveBroadcast._instance._should_reconnect = False
        PaytmLiveBroadcast._instance = None

    def test_01_02_oauth_callback_persists_tokens_before_ws_sync(self):
        call_order = []

        class FakeBroker:
            is_connected = True
            access_token = "acc_new"
            read_access_token = "read_new"
            public_access_token = "pub_new"
            expected_client_id = "CLIENT123"

            def login(self, payload):
                return True

            def get_profile(self):
                return {"status": "success", "data": {"client_id": "CLIENT123"}}

        fake_auth_mgr = MagicMock()
        fake_auth_mgr.save_tokens_to_config.side_effect = lambda: call_order.append("save_tokens")

        fake_ws = MagicMock()
        fake_ws.update_token_and_resume.side_effect = lambda tok: (call_order.append(("ws_sync", tok)) or True)

        tx_id = "tx_stage13h_1"
        state = "state_stage13h_1"
        with api_main._PAYTM_OAUTH_LOCK:
            api_main._PAYTM_OAUTH_TRANSACTIONS[tx_id] = {
                "transaction_id": tx_id,
                "state": state,
                "status": "PENDING",
                "created_at": time.time(),
                "created_at_epoch": time.time(),
                "expires_at": time.time() + 300,
                "expires_at_epoch": time.time() + 300,
                "state_consumed": False,
                "is_connected": False,
                "has_expected_client_id": False,
                "message": "pending",
            }
            api_main._PAYTM_OAUTH_STATE_INDEX[state] = tx_id

        try:
            with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=FakeBroker()), \
                 patch("market.paytm_auth_manager.PaytmAuthManager.get_instance", return_value=fake_auth_mgr), \
                 patch("market.paytm_websocket.PaytmLiveBroadcast.get_instance", return_value=fake_ws), \
                 patch("api.main._persist_paytm_client_id"):
                resp = asyncio.run(api_main.paytm_oauth_callback(MagicMock(), state=state, requestToken="req_tok_1"))
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(call_order, ["save_tokens", ("ws_sync", "pub_new")])
        finally:
            with api_main._PAYTM_OAUTH_LOCK:
                api_main._PAYTM_OAUTH_TRANSACTIONS.pop(tx_id, None)
                api_main._PAYTM_OAUTH_STATE_INDEX.pop(state, None)

    def test_03_04_05_06_07_resume_after_5_auth_failures_uses_new_token_and_preserves_subs(self):
        ws_client = PaytmLiveBroadcast(stale_timeout=15.0)
        ws_client.public_access_token = "expired_jwt"
        ws_client._consecutive_auth_failures = 5
        ws_client._backoff_seconds = 60
        ws_client._should_reconnect = False
        ws_client.subscribed_instruments.update({"2885", "1594"})

        handshake_urls = []
        sent_payloads = []
        opened_event = threading.Event()

        class FakeWebSocketApp:
            def __init__(self, url, on_open=None, **kwargs):
                handshake_urls.append(url)
                self._on_open_cb = on_open

            def send(self, payload):
                sent_payloads.append(payload)

            def run_forever(self, **kwargs):
                self._on_open_cb(self)
                opened_event.set()
                # Exit cleanly on next loop iteration
                ws_client._should_reconnect = False

            def close(self):
                pass

        with patch("market.paytm_websocket.websocket", SimpleNamespace(WebSocketApp=FakeWebSocketApp)), \
             patch.object(ws_client, "_start_heartbeat_monitor"):
            res = ws_client.update_token_and_resume("fresh_jwt_123")
            self.assertTrue(res)
            self.assertTrue(opened_event.wait(timeout=2.0))
            if ws_client.ws_thread:
                ws_client.ws_thread.join(timeout=2.0)

        self.assertEqual(len(handshake_urls), 1)
        self.assertIn("x_jwt_token=fresh_jwt_123", handshake_urls[0])
        self.assertEqual(ws_client._consecutive_auth_failures, 0)
        self.assertEqual(ws_client._backoff_seconds, 1)
        self.assertEqual(ws_client.subscribed_instruments, {"2885", "1594"})
        self.assertEqual(len(sent_payloads), 1)
        self.assertIn("2885", sent_payloads[0])
        self.assertIn("1594", sent_payloads[0])

    def test_08_missing_public_token_never_starts_reconnect(self):
        ws_client = PaytmLiveBroadcast()
        with patch.object(ws_client, "_start_session_locked") as start_mock:
            self.assertFalse(ws_client.update_token_and_resume(""))
            self.assertFalse(ws_client.update_token_and_resume(None))
            start_mock.assert_not_called()
        self.assertFalse(ws_client.is_connected())

    def test_09_failed_persistence_blocks_ws_activation(self):
        class FakeBroker:
            is_connected = True
            access_token = "acc_new"
            read_access_token = "read_new"
            public_access_token = "pub_new"
            expected_client_id = "CLIENT123"

            def login(self, payload):
                return True

            def get_profile(self):
                return {"status": "success", "data": {"client_id": "CLIENT123"}}

        fake_auth_mgr = MagicMock()
        fake_auth_mgr.save_tokens_to_config.side_effect = OSError("disk full")
        fake_ws = MagicMock()

        tx_id = "tx_stage13h_fail"
        state = "state_stage13h_fail"
        with api_main._PAYTM_OAUTH_LOCK:
            api_main._PAYTM_OAUTH_TRANSACTIONS[tx_id] = {
                "transaction_id": tx_id,
                "state": state,
                "status": "PENDING",
                "created_at": time.time(),
                "created_at_epoch": time.time(),
                "expires_at": time.time() + 300,
                "expires_at_epoch": time.time() + 300,
                "state_consumed": False,
                "is_connected": False,
                "has_expected_client_id": False,
                "message": "pending",
            }
            api_main._PAYTM_OAUTH_STATE_INDEX[state] = tx_id

        try:
            with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=FakeBroker()), \
                 patch("market.paytm_auth_manager.PaytmAuthManager.get_instance", return_value=fake_auth_mgr), \
                 patch("market.paytm_websocket.PaytmLiveBroadcast.get_instance", return_value=fake_ws), \
                 patch("api.main._persist_paytm_client_id"):
                resp = asyncio.run(api_main.paytm_oauth_callback(MagicMock(), state=state, requestToken="req_tok_2"))
            self.assertEqual(resp.status_code, 500)
            fake_ws.update_token_and_resume.assert_not_called()
        finally:
            with api_main._PAYTM_OAUTH_LOCK:
                api_main._PAYTM_OAUTH_TRANSACTIONS.pop(tx_id, None)
                api_main._PAYTM_OAUTH_STATE_INDEX.pop(state, None)

    def test_10_11_duplicate_token_on_active_socket_no_duplicate_thread_and_no_false_connected(self):
        ws_client = PaytmLiveBroadcast()
        ws_client.public_access_token = "same_jwt"
        ws_client._connected = True
        ws_client.ws = MagicMock()
        ws_client.ws_thread = MagicMock()
        ws_client.ws_thread.is_alive.return_value = True

        with patch.object(ws_client, "_start_session_locked") as start_mock:
            self.assertTrue(ws_client.update_token_and_resume("same_jwt"))
            start_mock.assert_not_called()
            ws_client.ws.close.assert_not_called()

        # REST auth success / WS update failure never marks disconnected WS as connected
        ws_offline = PaytmLiveBroadcast()
        self.assertFalse(ws_offline.is_connected())


if __name__ == "__main__":
    unittest.main()

import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import telegram_controller as tc


def _clear_chat_env(monkeypatch):
    monkeypatch.delenv("AUTHORIZED_CHAT_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)


def test_valid_configured_and_matching_incoming_chat_id(monkeypatch):
    _clear_chat_env(monkeypatch)
    with patch.object(tc.service, "get_config", return_value={"telegram_authorized_chat_id": "123456789"}):
        assert tc.is_authorized("123456789") is True
        assert tc.is_authorized(123456789) is True


def test_different_incoming_chat_id_denied(monkeypatch):
    _clear_chat_env(monkeypatch)
    with patch.object(tc.service, "get_config", return_value={"telegram_authorized_chat_id": "123456789"}):
        assert tc.is_authorized("999999999") is False
        assert tc.is_authorized(999999999) is False


def test_missing_empty_and_malformed_configured_chat_id_fail_closed(monkeypatch):
    _clear_chat_env(monkeypatch)
    for bad_cfg in (
        {},
        {"telegram_authorized_chat_id": None},
        {"telegram_authorized_chat_id": ""},
        {"telegram_authorized_chat_id": "   "},
        {"telegram_authorized_chat_id": "dummy_chat_id"},
        {"telegram_authorized_chat_id": "your_chat_id"},
        {"telegram_authorized_chat_id": "abc"},
        {"telegram_authorized_chat_id": "0"},
    ):
        with patch.object(tc.service, "get_config", return_value=bad_cfg):
            assert tc.is_authorized("123456789") is False


def test_missing_empty_bool_and_malformed_incoming_chat_id_denied(monkeypatch):
    _clear_chat_env(monkeypatch)
    with patch.object(tc.service, "get_config", return_value={"telegram_authorized_chat_id": "123456789"}):
        for bad_incoming in (None, "", "   ", True, False, "abc", "dummy_chat_id", "0", 0):
            assert tc.is_authorized(bad_incoming) is False


def test_unauthorized_command_and_callback_denied_and_redacted(monkeypatch):
    _clear_chat_env(monkeypatch)
    with patch.object(tc.service, "get_config", return_value={"telegram_authorized_chat_id": "123456789"}), \
         patch.object(tc, "send_message") as mock_send, \
         patch.object(tc, "edit_message") as mock_edit, \
         patch.object(tc, "answer_callback") as mock_answer, \
         patch.object(tc.service, "audit_command") as mock_audit:
        tc.handle_text_command("/health", "tok", "999999999")
        mock_send.assert_not_called()
        assert mock_audit.call_args[0][0] == "redacted"
        assert mock_audit.call_args[0][3] is False

        tc.handle_callback("menu_dashboard", "cb1", 999999999, 42, "tok")
        mock_answer.assert_not_called()
        mock_edit.assert_not_called()
        assert mock_audit.call_args[0][0] == "redacted"
        assert mock_audit.call_args[0][3] is False


def test_authorized_callback_order_and_routing(monkeypatch):
    _clear_chat_env(monkeypatch)
    call_order = []

    def fake_auth(cid):
        call_order.append("is_authorized")
        return True

    def fake_answer(tok, cb_id, text=""):
        call_order.append("answer_callback")
        return True

    with patch.object(tc, "is_authorized", side_effect=fake_auth), \
         patch.object(tc, "answer_callback", side_effect=fake_answer), \
         patch.object(tc, "edit_message") as mock_edit, \
         patch.object(tc.intel, "get_sentinel_report", return_value="SENTINEL_OK"):
        tc.handle_callback("menu_home", "cb-menu", 123456789, 10, "tok")
        assert call_order == ["is_authorized", "answer_callback"]
        assert "COMMAND CENTER" in mock_edit.call_args[0][3]

        tc.handle_callback("action_sentinel", "cb-act", 123456789, 10, "tok")
        assert "SENTINEL_OK" in mock_edit.call_args[0][3]

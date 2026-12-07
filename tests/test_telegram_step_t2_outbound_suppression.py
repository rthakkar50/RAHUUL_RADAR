import json
import logging
import os
import sqlite3
import tempfile
import urllib.error
from pathlib import Path
from unittest.mock import patch

from alerts.alert_manager import AlertManager

DUMMY_TOKEN = "123456789:ABCdefGHIjklmnOPQRstuvwXYZ_123456"
DUMMY_CHAT_ID = "987654321"


class _MockHTTPResponse:
    def __init__(self, status: int, data: dict):
        self.status = status
        self._bytes = json.dumps(data).encode("utf-8")

    def read(self):
        return self._bytes

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass


def _make_am(tmp_path: Path):
    db_path = str(tmp_path / "t2_alerts.db")
    cfg = {"telegram_bot_token": DUMMY_TOKEN, "telegram_authorized_chat_id": DUMMY_CHAT_ID}
    return AlertManager(db_path=db_path, config=cfg), db_path


def _get_status(db_path: str, alert_id: str) -> str:
    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT delivery_status FROM alerts WHERE id = ?", (alert_id,)).fetchone()
    conn.close()
    return row[0]


def test_1_2_3_outbound_disabled_dispatch_alert_leaves_queued_no_sending_no_http(tmp_path):
    am, db_path = _make_am(tmp_path)
    alert = am.create_alert("RELIANCE", "BREAKOUT", "BUY signal", channel="TELEGRAM")
    assert alert["delivery_status"] == "QUEUED"

    with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
         patch.object(am, "update_delivery_status", wraps=am.update_delivery_status) as mock_update, \
         patch("urllib.request.urlopen") as mock_urlopen:
        ok = am.dispatch_alert(alert["id"])

    assert ok is False
    assert _get_status(db_path, alert["id"]) == "QUEUED"
    mock_update.assert_not_called()
    mock_urlopen.assert_not_called()


def test_4_5_outbound_disabled_dispatch_queued_alerts_preserves_multiple_queued(tmp_path):
    am, db_path = _make_am(tmp_path)
    a1 = am.create_alert("TCS", "SIGNAL", "Msg 1", channel="TELEGRAM")
    a2 = am.create_alert("INFY", "SIGNAL", "Msg 2", channel="TELEGRAM")

    with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
         patch("urllib.request.urlopen") as mock_urlopen:
        summary = am.dispatch_queued_alerts(limit=10)

    assert summary == {"claimed": 0, "sent": 0, "failed": 0, "skipped": 0}
    assert _get_status(db_path, a1["id"]) == "QUEUED"
    assert _get_status(db_path, a2["id"]) == "QUEUED"
    mock_urlopen.assert_not_called()


def test_6_outbound_enabled_mocked_dispatch_reaches_sent(tmp_path):
    am, db_path = _make_am(tmp_path)
    alert = am.create_alert("SBIN", "SIGNAL", "BUY SBIN", channel="TELEGRAM")

    with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true"}), \
         patch("urllib.request.urlopen", return_value=_MockHTTPResponse(200, {"ok": True, "result": {"message_id": 42}})):
        ok = am.dispatch_alert(alert["id"])

    assert ok is True
    assert _get_status(db_path, alert["id"]) == "SENT"


def test_7_outbound_enabled_http_error_marks_failed(tmp_path):
    am, db_path = _make_am(tmp_path)
    alert = am.create_alert("HDFCBANK", "SIGNAL", "SELL HDFC", channel="TELEGRAM")

    with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true"}), \
         patch("urllib.request.urlopen", side_effect=urllib.error.HTTPError("https://api.telegram.org", 500, "Err", {}, None)):
        ok = am.dispatch_alert(alert["id"])

    assert ok is False
    assert _get_status(db_path, alert["id"]) == "FAILED"


def test_8_send_telegram_http_retains_fail_closed_guard(tmp_path):
    am, _ = _make_am(tmp_path)
    with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
         patch("urllib.request.urlopen") as mock_urlopen:
        ok, msg_id, err = am._send_telegram_http(DUMMY_TOKEN, DUMMY_CHAT_ID, "msg")

    assert ok is False
    assert msg_id is None
    assert "suppressed" in err.lower()
    mock_urlopen.assert_not_called()


def test_9_10_repeated_suppressed_dispatches_safe_and_no_credentials_in_logs(tmp_path, caplog):
    am, db_path = _make_am(tmp_path)
    alert = am.create_alert("MARUTI", "SIGNAL", "WATCH Maruti", channel="TELEGRAM")

    with caplog.at_level(logging.INFO, logger="AlertManager"), \
         patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
         patch("urllib.request.urlopen") as mock_urlopen:
        for _ in range(3):
            assert am.dispatch_alert(alert["id"]) is False
            assert am.dispatch_queued_alerts(limit=5) == {"claimed": 0, "sent": 0, "failed": 0, "skipped": 0}

    assert _get_status(db_path, alert["id"]) == "QUEUED"
    mock_urlopen.assert_not_called()
    log_text = " ".join(caplog.messages)
    assert DUMMY_TOKEN not in log_text
    assert DUMMY_CHAT_ID not in log_text

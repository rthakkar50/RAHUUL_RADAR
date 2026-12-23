"""
Offline data-integrity tests for GET /api/v1/journal (Stage M4B).
Verifies scanner signals, radar.db rows, and locked_trades.json are never
returned as executed trades or fabricated into synthetic P&L/qty/exit_price.
"""
import asyncio
import sqlite3
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from starlette.requests import Request

import api.main as api_main


def _make_request(path: str, headers=None) -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": raw_headers,
        "query_string": b"",
        "client": ("127.0.0.1", 12345),
    }
    return Request(scope)


def _auth_headers(monkeypatch):
    monkeypatch.setenv("RADAR_TRADING_TOKEN", "synth_trading_token_m4b")
    monkeypatch.setenv("RADAR_API_KEY", "synth_trading_token_m4b")
    monkeypatch.setenv("ENFORCE_API_AUTH", "true")
    return {"Authorization": "Bearer synth_trading_token_m4b", "X-Trading-Key": "synth_trading_token_m4b"}


def test_01_journal_requires_authentication(monkeypatch):
    monkeypatch.setenv("RADAR_TRADING_TOKEN", "synth_trading_token_m4b")
    monkeypatch.setenv("ENFORCE_API_AUTH", "true")
    req = _make_request("/api/v1/journal")
    try:
        asyncio.run(api_main.get_trade_journal(request=req))
        raise AssertionError("Expected HTTPException for unauthenticated request")
    except HTTPException as exc:
        assert exc.status_code in (401, 403)


def test_02_journal_returns_empty_executions_even_with_scanner_signals(monkeypatch, tmp_path):
    headers = _auth_headers(monkeypatch)
    db_path = tmp_path / "radar.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE trades (id INTEGER PRIMARY KEY, symbol TEXT, entry REAL, sl REAL, target REAL, signal TEXT, result TEXT, score REAL, date TEXT)"
    )
    conn.execute(
        "INSERT INTO trades VALUES (1, 'RELIANCE', 1320.0, 1300.0, 1360.0, 'BUY', 'WIN', 92.0, '2026-12-09')"
    )
    conn.commit()
    conn.close()

    fake_signal_rows = [
        {"trade_id": "TRD-20261209-RELIANCE-1", "symbol": "RELIANCE", "signal": "BUY", "entry": 1320.0}
    ]
    req = _make_request("/api/v1/journal", headers=headers)
    with patch("core.live_trade_journal.journal_engine.get_all_trades", return_value=fake_signal_rows):
        body = asyncio.run(api_main.get_trade_journal(request=req))

    assert body["status"] == "ok"
    assert body["count"] == 0
    assert body["trades"] == []
    assert body["journal"] == []

    analytics = body["analytics"]
    assert analytics["total_trades"] == 0
    assert analytics["winning_trades"] == 0
    assert analytics["losing_trades"] == 0
    assert analytics["win_rate"] == 0.0
    assert analytics["average_profit"] == 0.0
    assert analytics["average_loss"] == 0.0
    assert analytics["profit_factor"] == 0.0
    assert analytics["average_hold_time"] == "N/A"
    assert analytics["daily_pnl"] == []
    assert analytics["monthly_pnl"] == []
    assert analytics["equity_curve"] == []
    assert "timestamp" in body


def test_03_orders_trades_endpoint_untouched(monkeypatch):
    headers = _auth_headers(monkeypatch)
    mock_engine = MagicMock()
    mock_engine.get_trade_book.return_value = [
        {"trade_no": "T1", "order_no": "O1", "symbol": "RELIANCE", "txn_type": "BUY", "quantity": 1, "trade_price": 1324.9, "trade_time": "10:00:00"}
    ]
    req = _make_request("/api/v1/orders/trades", headers=headers)
    with patch("core.paytm_order_engine.PaytmOrderEngine", return_value=mock_engine):
        body = asyncio.run(api_main.get_trade_book(request=req))
    assert body["status"] == "OK"
    assert len(body["trades"]) == 1


def test_04_journal_pro_requires_auth_and_returns_truthful_empty(monkeypatch):
    monkeypatch.setenv("RADAR_TRADING_TOKEN", "synth_trading_token_m4b")
    monkeypatch.setenv("ENFORCE_API_AUTH", "true")
    unauth_req = _make_request("/api/v1/journal/pro")
    try:
        asyncio.run(api_main.get_journal_pro(request=unauth_req))
        raise AssertionError("Expected HTTPException for unauthenticated /journal/pro")
    except HTTPException as exc:
        assert exc.status_code in (401, 403)

    headers = _auth_headers(monkeypatch)
    req = _make_request("/api/v1/journal/pro", headers=headers)
    body = asyncio.run(api_main.get_journal_pro(request=req))
    assert body["status"] == "ok"
    assert body["total_trades"] == 0
    assert body["win_rate"] == 0.0
    assert body["profit_factor"] == 0.0
    assert body["sharpe_ratio"] == 0.0
    assert body["max_drawdown"] == 0.0
    assert body["trades"] == []
    assert "timestamp" in body
    raw = str(body)
    assert "RELIANCE" not in raw and "trd_001" not in raw and "3250.0" not in raw


def test_05_journal_analytics_requires_auth_and_returns_zeroed(monkeypatch):
    monkeypatch.setenv("RADAR_TRADING_TOKEN", "synth_trading_token_m4b")
    monkeypatch.setenv("ENFORCE_API_AUTH", "true")
    unauth_req = _make_request("/api/v1/journal/analytics")
    try:
        asyncio.run(api_main.get_journal_analytics(request=unauth_req))
        raise AssertionError("Expected HTTPException for unauthenticated /journal/analytics")
    except HTTPException as exc:
        assert exc.status_code in (401, 403)

    headers = _auth_headers(monkeypatch)
    req = _make_request("/api/v1/journal/analytics", headers=headers)
    body = asyncio.run(api_main.get_journal_analytics(request=req))
    assert body["status"] == "ok"
    for field in (
        "win_rate",
        "loss_rate",
        "avg_winner",
        "avg_loser",
        "expectancy",
        "profit_factor",
        "sharpe_ratio",
        "sortino_ratio",
        "calmar_ratio",
        "recovery_factor",
        "kelly_percentage",
    ):
        assert body[field] == 0.0
    assert "timestamp" in body


def test_06_journal_review_requires_auth_and_returns_truthful_unavailable(monkeypatch):
    monkeypatch.setenv("RADAR_TRADING_TOKEN", "synth_trading_token_m4b")
    monkeypatch.setenv("ENFORCE_API_AUTH", "true")
    unauth_req = _make_request("/api/v1/journal/review")
    try:
        asyncio.run(api_main.get_journal_review(request=unauth_req))
        raise AssertionError("Expected HTTPException for unauthenticated /journal/review")
    except HTTPException as exc:
        assert exc.status_code in (401, 403)

    headers = _auth_headers(monkeypatch)
    req = _make_request("/api/v1/journal/review", headers=headers)
    with patch("core.live_trade_journal.journal_engine.get_all_trades", side_effect=AssertionError("Must not read scanner journal")), \
         patch("sqlite3.connect", side_effect=AssertionError("Must not open sqlite DB")):
        body = asyncio.run(api_main.get_journal_review(request=req))

    assert body["status"] == "ok"
    assert body["review_available"] is False
    assert body["grade"] == "N/A"
    assert "unavailable" in body["overall_assessment"].lower() or "no verified trade executions" in body["overall_assessment"].lower()
    assert body["key_takeaways"] == []
    assert body["discipline_score"] == 0
    assert body["fomo_frequency"] == 0.0
    assert body["revenge_trading_risk"] == "UNKNOWN"
    assert "placeholder" in body["score_note"].lower()
    assert "not measured" in body["score_note"].lower()
    assert "timestamp" in body
    assert "data_source" in body or "provider" in body or "timestamp" in body

    sanitized = {k: v for k, v in body.items() if k not in ("timestamp", "server_timestamp")}
    raw = str(sanitized)
    for forbidden in ("A+", "Outstanding Execution", "Scanner Breakout", "1:2.4", "92", "LOW"):
        assert forbidden not in raw



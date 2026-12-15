"""
Offline server-safety tests for application.paper_trading_service (Stage M3B2).
Verifies headless import/instantiation without PySide6, pure-Python signal semantics,
config starting capital, SQLite schema preservation using isolated tmp_path DBs,
and desktop Qt signal compatibility when PySide6 is installed.
"""
import importlib.util
import inspect
import os
import sqlite3
import subprocess
import sys
import types

import pytest

import application.paper_trading_service as pts


def _load_headless_module():
    """Load a fresh copy of paper_trading_service with PySide6 blocked, without mutating global state."""
    module_path = os.path.abspath(pts.__file__)
    spec = importlib.util.spec_from_file_location("paper_trading_service_headless", module_path)
    mod = importlib.util.module_from_spec(spec)

    sentinel = object()
    saved = {
        "PySide6": sys.modules.get("PySide6", sentinel),
        "PySide6.QtCore": sys.modules.get("PySide6.QtCore", sentinel),
    }
    sys.modules["PySide6"] = None
    sys.modules["PySide6.QtCore"] = None
    try:
        spec.loader.exec_module(mod)
    finally:
        for key, val in saved.items():
            if val is sentinel:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = val
    return mod


def _isolated_sqlite_proxy(db_file: str):
    """Create a module-like proxy for sqlite3 that redirects data/paper_trading.db to tmp_path."""
    proxy = types.SimpleNamespace()
    for attr in dir(sqlite3):
        if not attr.startswith("__"):
            setattr(proxy, attr, getattr(sqlite3, attr))

    orig_connect = sqlite3.connect

    def _redirect_connect(path, *args, **kwargs):
        norm = os.path.normpath(str(path))
        target = (
            db_file
            if norm == os.path.join("data", "paper_trading.db")
            or norm.endswith(os.sep + os.path.join("data", "paper_trading.db"))
            else path
        )
        return orig_connect(target, *args, **kwargs)

    proxy.connect = _redirect_connect
    return proxy


def test_01_isolated_import_succeeds_without_pyside6():
    code = (
        "import sys; sys.modules['PySide6'] = None; sys.modules['PySide6.QtCore'] = None; "
        "import application.paper_trading_service as m; "
        "assert m.HAS_PYSIDE6 is False; "
        "assert hasattr(m, 'PaperTradingEngine'); "
        "print('OK')"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = os.getcwd()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"Subprocess failed: {proc.stderr}"
    assert "OK" in proc.stdout


def test_02_has_pyside6_is_false_when_absent():
    headless = _load_headless_module()
    assert headless.HAS_PYSIDE6 is False


def test_03_all_four_fallback_signals_exist():
    headless = _load_headless_module()
    sig = headless.PaperTradingSignals()
    for name in ("portfolio_updated", "position_updated", "order_executed", "notification"):
        s = getattr(sig, name)
        assert callable(getattr(s, "connect", None))
        assert callable(getattr(s, "disconnect", None))
        assert callable(getattr(s, "emit", None))


def test_04_connect_and_emit_dispatch_exact_args():
    headless = _load_headless_module()
    sig = headless.PaperTradingSignals()
    received_dict = []
    received_notif = []

    sig.portfolio_updated.connect(lambda d: received_dict.append(d))
    sig.notification.connect(lambda title, msg: received_notif.append((title, msg)))

    sig.portfolio_updated.emit({"capital": 1000000.0})
    sig.notification.emit("Order Executed", "BUY RELIANCE")

    assert received_dict == [{"capital": 1000000.0}]
    assert received_notif == [("Order Executed", "BUY RELIANCE")]


def test_05_disconnect_selected_and_all_callbacks():
    headless = _load_headless_module()
    sig = headless.PaperTradingSignals()
    calls = []
    cb1 = lambda d: calls.append(("cb1", d))
    cb2 = lambda d: calls.append(("cb2", d))

    sig.position_updated.connect(cb1)
    sig.position_updated.connect(cb2)
    sig.position_updated.disconnect(cb1)
    sig.position_updated.emit({"id": "p1"})
    assert calls == [("cb2", {"id": "p1"})]

    calls.clear()
    sig.position_updated.disconnect()
    sig.position_updated.emit({"id": "p2"})
    assert calls == []


def test_06_duplicate_registration_is_idempotent():
    headless = _load_headless_module()
    sig = headless.PaperTradingSignals()
    calls = []
    cb = lambda d: calls.append(d)

    sig.order_executed.connect(cb)
    sig.order_executed.connect(cb)
    sig.order_executed.emit({"id": "o1"})
    assert calls == [{"id": "o1"}]


def test_07_mutation_during_emit_and_callback_outside_lock():
    headless = _load_headless_module()
    sig = headless.PaperTradingSignals()
    calls = []

    def self_disconnecting_cb(d):
        # Verify internal lock is NOT held during callback invocation
        assert sig.portfolio_updated._lock.acquire(blocking=False) is True
        sig.portfolio_updated._lock.release()
        sig.portfolio_updated.disconnect(self_disconnecting_cb)
        calls.append(("first", d))

    sig.portfolio_updated.connect(self_disconnecting_cb)
    sig.portfolio_updated.connect(lambda d: calls.append(("second", d)))

    sig.portfolio_updated.emit({"step": 1})
    sig.portfolio_updated.emit({"step": 2})

    assert calls == [
        ("first", {"step": 1}),
        ("second", {"step": 1}),
        ("second", {"step": 2}),
    ]


def test_08_independent_signal_instances_isolated():
    headless = _load_headless_module()
    sig_a = headless.PaperTradingSignals()
    sig_b = headless.PaperTradingSignals()
    calls_a = []
    calls_b = []

    sig_a.portfolio_updated.connect(lambda d: calls_a.append(d))
    sig_b.portfolio_updated.connect(lambda d: calls_b.append(d))

    sig_a.portfolio_updated.emit({"a": 1})
    assert calls_a == [{"a": 1}]
    assert calls_b == []


def test_09_callback_exception_is_not_silently_swallowed():
    headless = _load_headless_module()
    sig = headless.PaperTradingSignals()

    def failing_cb(_d):
        raise ValueError("boom")

    sig.order_executed.connect(failing_cb)
    with pytest.raises(ValueError, match="boom"):
        sig.order_executed.emit({"id": "err"})


def test_10_engine_instantiation_config_schema_and_emit_sites(tmp_path):
    headless = _load_headless_module()
    db_file = str(tmp_path / "paper_trading_test.db")
    headless.sqlite3 = _isolated_sqlite_proxy(db_file)
    headless.PaperTradingEngine._instance = None

    engine = headless.PaperTradingEngine()
    assert os.path.isabs(engine.db_path)
    assert engine.db_path.endswith(os.path.join("data", "paper_trading.db"))
    assert engine.engine.starting_capital == 1000000.0

    conn = sqlite3.connect(db_file)
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    conn.close()
    assert {"positions", "portfolio"}.issubset(tables)

    events = []
    engine.signals.order_executed.connect(lambda p: events.append(("order", p["symbol"])))
    engine.signals.position_updated.connect(lambda p: events.append(("pos", p["cmp"])))
    engine.signals.notification.connect(lambda title, _msg: events.append(("notif", title)))

    pos_id = engine.execute_trade("RELIANCE", "BUY", 1000.0, 950.0, 1100.0)
    assert pos_id is not None
    engine.update_market_price("RELIANCE", 1020.0)
    engine.close_position(pos_id, 1050.0, reason="TestExit")

    assert ("order", "RELIANCE") in events
    assert ("pos", 1020.0) in events
    assert ("notif", "Order Executed") in events
    assert ("notif", "Position Closed") in events


def test_11_desktop_qt_branch_preserved_and_functional():
    src = inspect.getsource(pts)
    assert "from PySide6.QtCore import QObject, Signal" in src
    assert "if HAS_PYSIDE6:" in src
    assert "portfolio_updated = Signal(dict)" in src
    assert "position_updated = Signal(dict)" in src
    assert "order_executed = Signal(dict)" in src
    assert "notification = Signal(str, str)" in src

    if pts.HAS_PYSIDE6:
        sig = pts.PaperTradingSignals()
        received = []
        sig.portfolio_updated.connect(lambda d: received.append(d))
        sig.portfolio_updated.emit({"qt": True})
        assert received == [{"qt": True}]


# --- Stage M3B3: Paper Trading Backend API Data Integrity Tests ---

import asyncio
from unittest.mock import patch
from fastapi import HTTPException
from starlette.requests import Request
import api.main as api_main


def _make_api_request(path: str, headers=None) -> Request:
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


def _api_auth_headers(monkeypatch):
    monkeypatch.setenv("RADAR_TRADING_TOKEN", "synth_trading_token_m3b3")
    monkeypatch.setenv("RADAR_API_KEY", "synth_trading_token_m3b3")
    monkeypatch.setenv("ENFORCE_API_AUTH", "true")
    return {
        "Authorization": "Bearer synth_trading_token_m3b3",
        "X-Trading-Key": "synth_trading_token_m3b3",
    }


def _make_isolated_service_instance(tmp_path, monkeypatch):
    db_file = str(tmp_path / "m3b3_paper_trading.db")
    monkeypatch.setattr(pts, "sqlite3", _isolated_sqlite_proxy(db_file))
    orig_instance = pts.PaperTradingEngine._instance
    pts.PaperTradingEngine._instance = None
    engine = pts.PaperTradingEngine()
    engine.db_path = db_file
    return engine, db_file, orig_instance


def test_12_paper_endpoints_enforce_authentication(monkeypatch):
    monkeypatch.setenv("RADAR_TRADING_TOKEN", "synth_trading_token_m3b3")
    monkeypatch.setenv("ENFORCE_API_AUTH", "true")

    for fn, path in (
        (api_main.get_paper_account, "/api/v1/paper-trading/account"),
        (api_main.get_paper_positions, "/api/v1/paper-trading/positions"),
        (api_main.get_paper_journal, "/api/v1/paper-trading/journal"),
        (api_main.get_paper_analytics, "/api/v1/paper-trading/analytics"),
    ):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(fn(request=_make_api_request(path)))
        assert exc_info.value.status_code in (401, 403)


def test_13_paper_account_returns_configured_10l_and_sqlite_state(tmp_path, monkeypatch):
    headers = _api_auth_headers(monkeypatch)
    engine, _db_file, orig_instance = _make_isolated_service_instance(tmp_path, monkeypatch)
    try:
        with patch("application.paper_trading_service.PaperTradingEngine.get_instance", return_value=engine):
            empty_body = asyncio.run(
                api_main.get_paper_account(request=_make_api_request("/api/v1/paper-trading/account", headers))
            )
            assert empty_body["starting_capital"] == 1000000.0
            assert empty_body["total_equity"] == 1000000.0
            assert empty_body["used_margin"] == 0.0
            assert empty_body["open_positions_count"] == 0
            assert empty_body["is_paper_trading"] is True
            assert empty_body["broker_order_placed"] is False

            pos_id = engine.execute_trade("INFY", "BUY", 1500.0, 1450.0, 1600.0)
            assert pos_id is not None
            populated_body = asyncio.run(
                api_main.get_paper_account(request=_make_api_request("/api/v1/paper-trading/account", headers))
            )
            assert populated_body["open_positions_count"] == 1
            assert populated_body["used_margin"] > 0.0
            assert populated_body["available_cash"] < 1000000.0
    finally:
        pts.PaperTradingEngine._instance = orig_instance


def test_14_paper_account_failure_returns_503_never_100k_fallback(monkeypatch):
    headers = _api_auth_headers(monkeypatch)
    with patch(
        "application.paper_trading_service.PaperTradingEngine.get_instance",
        side_effect=RuntimeError("secret_sqlite_path_failure"),
    ):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                api_main.get_paper_account(request=_make_api_request("/api/v1/paper-trading/account", headers))
            )
    assert exc_info.value.status_code == 503
    assert "secret_sqlite_path_failure" not in exc_info.value.detail
    assert "unavailable" in exc_info.value.detail.lower()


def test_15_paper_positions_preserves_real_positions_and_fails_with_503(tmp_path, monkeypatch):
    headers = _api_auth_headers(monkeypatch)
    engine, _db_file, orig_instance = _make_isolated_service_instance(tmp_path, monkeypatch)
    try:
        with patch("application.paper_trading_service.PaperTradingEngine.get_instance", return_value=engine):
            empty_body = asyncio.run(
                api_main.get_paper_positions(request=_make_api_request("/api/v1/paper-trading/positions", headers))
            )
            assert empty_body["open_positions"] == []
            assert empty_body["closed_positions"] == []
            assert empty_body["is_paper_trading"] is True

            engine.execute_trade("TCS", "BUY", 3500.0, 3400.0, 3700.0)
            pop_body = asyncio.run(
                api_main.get_paper_positions(request=_make_api_request("/api/v1/paper-trading/positions", headers))
            )
            assert len(pop_body["open_positions"]) == 1
            assert pop_body["open_positions"][0]["symbol"] == "TCS"
    finally:
        pts.PaperTradingEngine._instance = orig_instance

    with patch(
        "application.paper_trading_service.PaperTradingEngine.get_instance",
        side_effect=sqlite3.OperationalError("db locked"),
    ):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                api_main.get_paper_positions(request=_make_api_request("/api/v1/paper-trading/positions", headers))
            )
    assert exc_info.value.status_code == 503
    assert "db locked" not in exc_info.value.detail


def test_16_paper_journal_strips_fake_metadata_and_fails_with_503(tmp_path, monkeypatch):
    headers = _api_auth_headers(monkeypatch)
    engine, _db_file, orig_instance = _make_isolated_service_instance(tmp_path, monkeypatch)
    try:
        engine.execute_trade("SBIN", "BUY", 800.0, 780.0, 840.0)
        with patch("application.paper_trading_service.PaperTradingEngine.get_instance", return_value=engine):
            body = asyncio.run(
                api_main.get_paper_journal(request=_make_api_request("/api/v1/paper-trading/journal", headers))
            )
        assert body["total_count"] == 1
        entry = body["journal_entries"][0]
        assert entry["symbol"] == "SBIN"
        assert entry["signal"] == "BUY"
        assert entry["entry_price"] == 800.0
        assert entry["is_paper_trading"] is True
        assert entry["strategy"] is None
        assert entry["ai_score"] is None
        assert entry["confidence"] is None
        assert entry["scanner_score"] is None
        assert entry["sector"] is None
        assert entry["exit_reason"] is None
        raw = str(body)
        for forbidden in ("Scanner Signal Breakout", "91.5", "95.0", "88.0", "Target Hit", "SL Hit"):
            assert forbidden not in raw
    finally:
        pts.PaperTradingEngine._instance = orig_instance

    with patch(
        "application.paper_trading_service.PaperTradingEngine.get_instance",
        side_effect=sqlite3.OperationalError("no such table"),
    ):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                api_main.get_paper_journal(request=_make_api_request("/api/v1/paper-trading/journal", headers))
            )
    assert exc_info.value.status_code == 503
    assert "no such table" not in exc_info.value.detail


def test_17_paper_analytics_removes_mock_and_preserves_truthful_stats(tmp_path, monkeypatch):
    headers = _api_auth_headers(monkeypatch)
    engine, _db_file, orig_instance = _make_isolated_service_instance(tmp_path, monkeypatch)
    try:
        pos_id = engine.execute_trade("HDFCBANK", "BUY", 1600.0, 1550.0, 1700.0)
        engine.close_position(pos_id, 1650.0, reason="TestClose")

        with patch("application.paper_trading_service.PaperTradingEngine.get_instance", return_value=engine):
            body = asyncio.run(
                api_main.get_paper_analytics(request=_make_api_request("/api/v1/paper-trading/analytics", headers))
            )
        assert body["analytics_available"] is False
        assert body["detailed_breakdown_available"] is False
        assert "unavailable" in body["availability_note"].lower()
        assert body["is_paper_trading"] is True
        for field in (
            "best_sector",
            "worst_sector",
            "best_strategy",
            "worst_strategy",
            "best_time",
            "worst_time",
            "longest_winner",
            "longest_loser",
            "average_holding_time",
        ):
            assert body[field] is None

        assert body["total_trades"] == 1
        assert body["closed_trades"] == 1
        assert body["winning_trades"] == 1
        assert body["win_rate"] == 100.0
        raw = str(body)
        for forbidden in ("Auto & Financials", "IT & Telecom", "09:30 - 11:30 AM", "2.4 Days"):
            assert forbidden not in raw
    finally:
        pts.PaperTradingEngine._instance = orig_instance

    with patch(
        "application.paper_trading_service.PaperTradingEngine.get_instance",
        side_effect=RuntimeError("analytics_db_error"),
    ):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                api_main.get_paper_analytics(request=_make_api_request("/api/v1/paper-trading/analytics", headers))
            )
    assert exc_info.value.status_code == 503
    assert "analytics_db_error" not in exc_info.value.detail


# --- Stage M3B3.1: Closed-Position Rehydration & Accounting Consistency Tests ---


def test_18_empty_db_rehydrates_zero_positions_and_configured_capital(tmp_path, monkeypatch):
    engine, _db_file, orig_instance = _make_isolated_service_instance(tmp_path, monkeypatch)
    try:
        assert engine.engine.starting_capital == 1000000.0
        assert engine.engine.virtual_capital == 1000000.0
        assert engine.engine.open_positions == {}
        assert engine.engine.closed_positions == []
        state = engine.engine.get_portfolio_state()
        assert state.realized_pnl == 0.0
        assert state.unrealized_pnl == 0.0
        assert state.total_equity == 1000000.0
    finally:
        pts.PaperTradingEngine._instance = orig_instance


def test_19_open_and_closed_positions_rehydrate_accurately_across_restarts(tmp_path, monkeypatch):
    engine1, db_file, orig_instance = _make_isolated_service_instance(tmp_path, monkeypatch)
    try:
        closed_id = engine1.execute_trade("RELIANCE", "BUY", 1000.0, 950.0, 1100.0)
        assert closed_id is not None
        engine1.close_position(closed_id, 1080.0, reason="TargetHit")

        open_id = engine1.execute_trade("INFY", "BUY", 1500.0, 1450.0, 1600.0)
        assert open_id is not None
        engine1.update_market_price("INFY", 1530.0)

        pre_state = engine1.engine.get_portfolio_state()
        pre_stats = engine1.get_statistics()
        pre_closed = engine1.engine.closed_positions[0]
        pre_open = engine1.engine.open_positions[open_id]

        # Simulate restart 1 (new engine instance against the same tmp_path DB)
        pts.PaperTradingEngine._instance = None
        engine2 = pts.PaperTradingEngine()
        engine2.db_path = db_file
        post_state = engine2.engine.get_portfolio_state()
        post_stats = engine2.get_statistics()

        assert list(engine2.engine.open_positions.keys()) == [open_id]
        assert len(engine2.engine.closed_positions) == 1

        restored_open = engine2.engine.open_positions[open_id]
        restored_closed = engine2.engine.closed_positions[0]

        assert restored_open.position_id == open_id
        assert restored_open.symbol == "INFY"
        assert restored_open.status == "OPEN"
        assert restored_open.qty == pre_open.qty
        assert restored_open.entry_price == pre_open.entry_price
        assert restored_open.current_price == 1530.0
        assert restored_open.sl == pre_open.sl
        assert restored_open.target == pre_open.target
        assert round(restored_open.unrealized_pnl, 2) == round(pre_open.unrealized_pnl, 2)

        assert restored_closed.position_id == closed_id
        assert restored_closed.symbol == "RELIANCE"
        assert restored_closed.status == "CLOSED"
        assert restored_closed.qty == pre_closed.qty
        assert restored_closed.entry_price == pre_closed.entry_price
        assert restored_closed.exit_price == 1080.0
        assert restored_closed.used_margin == 0.0
        assert restored_closed.unrealized_pnl == 0.0
        assert round(restored_closed.realized_pnl, 2) == round(pre_closed.realized_pnl, 2)

        # Accounting consistency: no double-counting of realized P&L, unrealized excludes closed
        assert round(post_state.virtual_capital, 2) == round(pre_state.virtual_capital, 2)
        assert round(post_state.realized_pnl, 2) == round(pre_state.realized_pnl, 2)
        assert round(post_state.unrealized_pnl, 2) == round(pre_state.unrealized_pnl, 2)
        assert round(post_state.total_equity, 2) == round(pre_state.total_equity, 2)
        assert round(post_state.used_margin, 2) == round(pre_state.used_margin, 2)
        assert round(post_state.available_cash, 2) == round(pre_state.available_cash, 2)
        assert post_stats == pre_stats

        # Repeated _load_state() and second restart must not duplicate or drift
        engine2._load_state()
        engine2._load_state()
        assert len(engine2.engine.open_positions) == 1
        assert len(engine2.engine.closed_positions) == 1

        pts.PaperTradingEngine._instance = None
        engine3 = pts.PaperTradingEngine()
        engine3.db_path = db_file
        state3 = engine3.engine.get_portfolio_state()
        assert len(engine3.engine.open_positions) == 1
        assert len(engine3.engine.closed_positions) == 1
        assert round(state3.total_equity, 2) == round(post_state.total_equity, 2)
        assert round(state3.realized_pnl, 2) == round(post_state.realized_pnl, 2)
    finally:
        pts.PaperTradingEngine._instance = orig_instance



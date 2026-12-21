import json
import os
from unittest.mock import patch

import pytest

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    OrderRiskRequest,
    RiskDecision,
)
from market.stream_manager import MarketBroadcaster


@pytest.fixture(autouse=True)
def reset_broadcaster(monkeypatch):
    MarketBroadcaster.reset_for_testing()
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    yield
    MarketBroadcaster.reset_for_testing()


def _make_engine(tmp_path, db_name="risk_state.db"):
    cfg_path = tmp_path / "risk_config.json"
    if not cfg_path.exists():
        cfg_path.write_text(
            json.dumps(
                {
                    "capital": 100000.0,
                    "risk_pct": 1.0,
                    "daily_loss_limit": 5000.0,
                    "daily_profit_target": 10000.0,
                    "max_consecutive_losses": 3,
                    "max_open_trades": 5,
                    "max_orders_per_day": 20,
                    "total_exposure_limit_pct": 80.0,
                    "sector_exposure_limit_pct": 40.0,
                    "kill_switch_active": False,
                    "auto_trading_enabled": True,
                }
            ),
            encoding="utf-8",
        )
    db_path = str(tmp_path / db_name)
    tracker = DailyRiskTracker(db_path=db_path)
    tracker.configure_account_drawdown("ACC_TEST_1", enabled=False, updated_by="test", reason="test fixture")
    engine = LiveRiskEngine(config_path=str(cfg_path))
    engine.tracker = tracker
    return engine, tracker


def _make_order(symbol="RELIANCE.NS"):
    return OrderRiskRequest(
        symbol=symbol,
        action="BUY",
        quantity=5,
        price=1000.0,
        stop_loss=950.0,
        sector="ENERGY",
        account_id="ACC_TEST_1",
    )


def test_a_primary_db_persistence_failure_remains_fail_closed_in_process(tmp_path):
    engine, tracker = _make_engine(tmp_path, db_name="primary_fail.db")
    published = []

    with (
        patch.object(tracker, "_persist_daily_state", return_value=False),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        engine.activate_kill_switch()

    assert tracker.kill_switch is True
    assert tracker.auto_trading is False
    assert tracker.has_unresolved_persistence_fault() is True
    assert os.path.exists(tracker._kill_switch_fault_path)
    assert published == []
    assert engine.validate_order(_make_order()).decision == RiskDecision.REJECTED


def test_b_simulated_process_restart_blocks_trading_despite_stale_permissive_db(tmp_path):
    db_name = "restart_fail_closed.db"
    engine1, tracker1 = _make_engine(tmp_path, db_name=db_name)
    # Seed permissive daily_state row in SQLite first
    tracker1._persist_daily_state()

    # Now fail primary DB write during kill-switch activation
    with patch.object(tracker1, "_persist_daily_state", return_value=False):
        engine1.activate_kill_switch()

    # Confirm primary SQLite STILL holds stale kill_switch=0
    conn = tracker1._get_connection()
    row = conn.execute(
        "SELECT kill_switch, auto_trading FROM daily_state WHERE trade_date = ?",
        (tracker1._today,),
    ).fetchone()
    conn.close()
    assert row == (0, 1)

    # Simulated process restart: fresh tracker & engine on same DB
    engine2, tracker2 = _make_engine(tmp_path, db_name=db_name)
    assert tracker2.has_unresolved_persistence_fault() is True
    assert tracker2.kill_switch is True
    assert tracker2.auto_trading is False
    res = engine2.validate_order(_make_order())
    assert res.decision == RiskDecision.REJECTED
    assert "KILL SWITCH ACTIVE" in res.reasons[0]


def test_c_recovery_store_failure_stays_fail_closed_in_memory(tmp_path):
    engine, tracker = _make_engine(tmp_path, db_name="both_fail.db")
    published = []

    with (
        patch.object(tracker, "_persist_daily_state", return_value=False),
        patch("core.live_risk_engine.os.replace", side_effect=OSError("disk full")),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        engine.activate_kill_switch()

    assert tracker.kill_switch is True
    assert tracker.auto_trading is False
    assert tracker.has_unresolved_persistence_fault() is True
    assert not os.path.exists(tracker._kill_switch_fault_path)
    assert published == []
    assert engine.validate_order(_make_order()).decision == RiskDecision.REJECTED


def test_d_normal_recovery_requires_explicit_authorized_reconciliation(tmp_path):
    db_name = "recovery.db"
    engine1, tracker1 = _make_engine(tmp_path, db_name=db_name)
    tracker1._persist_daily_state()

    with patch.object(tracker1, "_persist_daily_state", return_value=False):
        engine1.activate_kill_switch()

    # Restart when SQLite is writable again: fault must NOT clear automatically
    engine2, tracker2 = _make_engine(tmp_path, db_name=db_name)
    assert tracker2.has_unresolved_persistence_fault() is True
    assert tracker2.kill_switch is True

    # Cannot bypass via enable_auto_trading()
    with pytest.raises(RuntimeError):
        engine2.enable_auto_trading()
    assert tracker2.auto_trading is False

    # Cannot deactivate if DB persistence still fails
    with patch.object(tracker2, "_persist_daily_state", return_value=False):
        with pytest.raises(RuntimeError):
            engine2.deactivate_kill_switch()
    assert tracker2.kill_switch is True
    assert tracker2.has_unresolved_persistence_fault() is True

    # Explicit reconciliation persists kill_switch=True and clears fault marker, keeping kill_switch=True
    assert engine2.reconcile_kill_switch_persistence_fault() is True
    assert tracker2.has_unresolved_persistence_fault() is False
    assert tracker2.kill_switch is True
    assert not os.path.exists(tracker2._kill_switch_fault_path)

    # Authorized deactivation persists kill_switch=False and allows normal validation
    engine2.deactivate_kill_switch()
    assert tracker2.kill_switch is False
    with patch.object(engine2, "_get_available_margin_checked", return_value=(100000.0, None)):
        assert engine2.validate_order(_make_order()).decision == RiskDecision.APPROVED


def test_e_and_f_ordinary_kill_switch_lifecycle_and_publisher_isolation(tmp_path):
    engine, tracker = _make_engine(tmp_path, db_name="ordinary.db")
    with (
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=RuntimeError("ws down")),
        patch("urllib.request.urlopen") as mock_urlopen,
    ):
        engine.activate_kill_switch()
        assert tracker.kill_switch is True
        assert tracker.has_unresolved_persistence_fault() is False
        mock_urlopen.assert_not_called()

    engine.deactivate_kill_switch()
    assert tracker.kill_switch is False

    published = []
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        engine.activate_kill_switch()
    assert len(published) == 1
    assert published[0]["event_id"].endswith(":ep2")


def test_g_ist_rollover_preserves_unresolved_persistence_fault(tmp_path):
    db_name = "rollover_fault.db"
    day1 = "2026-12-01"
    day2 = "2026-12-02"

    with patch.object(DailyRiskTracker, "_get_current_ist_date", return_value=day1):
        engine, tracker = _make_engine(tmp_path, db_name=db_name)
        with patch.object(tracker, "_persist_daily_state", return_value=False):
            engine.activate_kill_switch()

    with patch.object(DailyRiskTracker, "_get_current_ist_date", return_value=day2):
        assert engine.validate_order(_make_order()).decision == RiskDecision.REJECTED
        assert tracker.kill_switch is True
        assert tracker.auto_trading is False

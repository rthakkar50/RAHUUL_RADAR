import json
import sqlite3
import threading
from unittest.mock import patch

import pytest

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    OrderRiskRequest,
    RiskDecision,
)
from core.telegram_service import TelegramService
from market.stream_manager import MarketBroadcaster


@pytest.fixture(autouse=True)
def reset_broadcaster(monkeypatch):
    MarketBroadcaster.reset_for_testing()
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    yield
    MarketBroadcaster.reset_for_testing()


def _make_engine(tmp_path, db_name="risk_state.db", daily_loss_limit=5000.0, max_consecutive_losses=3):
    cfg_path = tmp_path / "risk_config.json"
    if not cfg_path.exists():
        cfg_path.write_text(
            json.dumps(
                {
                    "capital": 100000.0,
                    "risk_pct": 1.0,
                    "daily_loss_limit": daily_loss_limit,
                    "daily_profit_target": 10000.0,
                    "max_consecutive_losses": max_consecutive_losses,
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


def _set_acc_state(tracker, *, pnl=None, consec=None):
    st = tracker._get_or_init_account_daily_locked("ACC_TEST_1")
    if pnl is not None:
        st["daily_realized_pnl"] = pnl
    if consec is not None:
        st["consecutive_losses"] = consec
    tracker._persist_account_daily_state("ACC_TEST_1")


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


def test_a_kill_switch_same_day_restart_produces_new_unique_event_id(tmp_path):
    db_file = "ks_restart.db"
    tg_db = tmp_path / "tg_dedup.db"
    svc = TelegramService()
    published = []

    # Process 1: activate kill switch -> ep1
    engine1, _ = _make_engine(tmp_path, db_name=db_file)
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        engine1.activate_kill_switch()

    assert len(published) == 1
    assert published[0]["event_id"].endswith(":ep1")

    # Simulated Process 2 (fresh tracker/engine on same DB) -> deactivate then genuinely reactivate -> ep2
    engine2, tracker2 = _make_engine(tmp_path, db_name=db_file)
    assert tracker2.kill_switch is True
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        # Repeated activation while still active -> no duplicate
        engine2.activate_kill_switch()
        assert len(published) == 1
        # Deactivate and genuinely reactivate -> new episode ep2
        engine2.deactivate_kill_switch()
        engine2.activate_kill_switch()

    assert len(published) == 2
    assert published[1]["event_id"].endswith(":ep2")
    assert published[0]["event_id"] != published[1]["event_id"]

    # Neither episode is falsely suppressed by TelegramService dedup
    with (
        patch.object(svc, "is_outbound_enabled", return_value=True),
        patch.object(svc, "send_message", return_value=True) as mock_send,
        patch("urllib.request.urlopen") as mock_urlopen,
    ):
        assert svc.process_ws_event(published[0], "123:tok", "999", db_path=tg_db) is True
        assert svc.process_ws_event(published[1], "123:tok", "999", db_path=tg_db) is True
        assert mock_send.call_count == 2
        mock_urlopen.assert_not_called()


def test_b_daily_loss_limit_same_day_restart_suppresses_ongoing_and_distinguishes_new_episode(tmp_path):
    db_file = "dl_restart.db"
    published = []

    engine1, tracker1 = _make_engine(tmp_path, db_name=db_file, daily_loss_limit=5000.0)
    _set_acc_state(tracker1, pnl=-6000.0)
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        res1 = engine1.validate_order(_make_order())
    assert res1.decision == RiskDecision.REJECTED
    assert len(published) == 1
    assert published[0]["event_id"].endswith(":ep1")

    # Simulated restart while still breached -> ongoing episode must NOT republish
    engine2, tracker2 = _make_engine(tmp_path, db_name=db_file, daily_loss_limit=5000.0)
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        res2 = engine2.validate_order(_make_order())
    assert res2.decision == RiskDecision.REJECTED
    assert len(published) == 1

    # Simulate recovery above limit then a genuinely new breach -> ep2
    _set_acc_state(tracker2, pnl=-1000.0)
    with (
        patch.object(engine2, "_get_available_margin_checked", return_value=(100000.0, None)),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        assert engine2.validate_order(_make_order()).decision == RiskDecision.APPROVED

    _set_acc_state(tracker2, pnl=-5500.0)
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        res3 = engine2.validate_order(_make_order())
    assert res3.decision == RiskDecision.REJECTED
    assert len(published) == 2
    assert published[1]["event_id"].endswith(":ep2")


def test_c_consecutive_losses_same_day_restart_suppresses_ongoing_and_distinguishes_new_episode(tmp_path):
    db_file = "cl_restart.db"
    published = []

    engine1, tracker1 = _make_engine(tmp_path, db_name=db_file, max_consecutive_losses=3)
    _set_acc_state(tracker1, consec=3)
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        assert engine1.validate_order(_make_order()).decision == RiskDecision.REJECTED
    assert len(published) == 1
    assert published[0]["event_id"].endswith(":ep1")

    # Restart while still >= 3 -> ongoing episode must NOT republish
    engine2, tracker2 = _make_engine(tmp_path, db_name=db_file, max_consecutive_losses=3)
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        assert engine2.validate_order(_make_order()).decision == RiskDecision.REJECTED
    assert len(published) == 1

    # Reset consecutive losses (e.g., winning trade), validate OK, then hit 3 losses again -> ep2
    _set_acc_state(tracker2, consec=0)
    with (
        patch.object(engine2, "_get_available_margin_checked", return_value=(100000.0, None)),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        assert engine2.validate_order(_make_order()).decision == RiskDecision.APPROVED

    _set_acc_state(tracker2, consec=3)
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        assert engine2.validate_order(_make_order()).decision == RiskDecision.REJECTED
    assert len(published) == 2
    assert published[1]["event_id"].endswith(":ep2")


def test_d_repeated_calls_within_one_episode_produce_no_duplicates(tmp_path):
    engine, tracker = _make_engine(tmp_path, db_name="dedup_ep.db")
    published = []
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        for _ in range(5):
            engine.activate_kill_switch()
    assert len(published) == 1


def test_e_ist_trading_day_rollover_initializes_fresh_episode_state(tmp_path):
    db_file = str(tmp_path / "rollover.db")
    day1 = "2026-12-01"
    day2 = "2026-12-02"

    with patch.object(DailyRiskTracker, "_get_current_ist_date", return_value=day1):
        tracker = DailyRiskTracker(db_path=db_file)
        assert tracker.claim_daily_loss_episode(True) == f"risk:DAILY_LOSS_LIMIT:PORTFOLIO:{day1}:ep1"

    # Roll over to next IST trading day
    with patch.object(DailyRiskTracker, "_get_current_ist_date", return_value=day2):
        ep_day2 = tracker.claim_daily_loss_episode(True)
        assert ep_day2 == f"risk:DAILY_LOSS_LIMIT:PORTFOLIO:{day2}:ep1"
        assert tracker._today == day2


def test_f_legacy_database_compatibility_migrates_without_data_loss(tmp_path):
    db_file = str(tmp_path / "legacy.db")
    today = DailyRiskTracker._get_current_ist_date()
    conn = sqlite3.connect(db_file)
    conn.execute("""
        CREATE TABLE daily_state (
            trade_date TEXT PRIMARY KEY,
            realized_pnl REAL DEFAULT 0.0,
            orders_count INTEGER DEFAULT 0,
            consecutive_losses INTEGER DEFAULT 0,
            kill_switch INTEGER DEFAULT 0,
            auto_trading INTEGER DEFAULT 1
        )
    """)
    conn.execute(
        "INSERT INTO daily_state VALUES (?, ?, ?, ?, ?, ?)",
        (today, -1250.0, 4, 2, 0, 1),
    )
    conn.commit()
    conn.close()

    tracker = DailyRiskTracker(db_path=db_file)
    assert tracker.daily_realized_pnl == -1250.0
    assert tracker.orders_today == 4
    assert tracker.consecutive_losses == 2
    assert tracker.kill_switch is False

    published = []
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        tracker.activate_kill_switch()
    assert len(published) == 1
    assert published[0]["event_id"].endswith(":ep1")


def test_g_persistence_failure_prevents_uncommitted_publish_and_preserves_enforcement(tmp_path):
    engine, tracker = _make_engine(tmp_path, db_name="fail_persist.db", daily_loss_limit=5000.0)
    published = []

    with (
        patch.object(tracker, "_persist_daily_state", return_value=False),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        engine.activate_kill_switch()
        assert tracker.kill_switch is True
        assert tracker.auto_trading is False
        assert tracker._kill_switch_episode == 0
        assert published == []

        tracker.kill_switch = False
        tracker.daily_realized_pnl = -6000.0
        res = engine.validate_order(_make_order())
        assert res.decision == RiskDecision.REJECTED
        assert tracker._daily_loss_episode == 0
        assert published == []


def test_h_concurrent_kill_switch_activation_publishes_once(tmp_path):
    tracker = DailyRiskTracker(db_path=str(tmp_path / "concurrent.db"))
    published = []
    pub_lock = threading.Lock()

    def record_pub(**kw):
        with pub_lock:
            published.append(kw)
        return 1

    barrier = threading.Barrier(6)

    def worker():
        barrier.wait(timeout=2.0)
        tracker.activate_kill_switch()

    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=record_pub):
        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=3.0)

    assert len(published) == 1
    assert published[0]["event_id"].endswith(":ep1")

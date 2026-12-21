import asyncio
import json
from unittest.mock import patch

import pytest

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    OrderRiskRequest,
    RiskConfig,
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


def _make_engine(tmp_path, daily_loss_limit=5000.0, max_consecutive_losses=3):
    cfg_path = tmp_path / "risk_config.json"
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
    db_path = str(tmp_path / "risk_state.db")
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


def _make_order(symbol="RELIANCE.NS", action="BUY", qty=5, price=1000.0, sl=950.0):
    return OrderRiskRequest(
        symbol=symbol,
        action=action,
        quantity=qty,
        price=price,
        stop_loss=sl,
        sector="ENERGY",
        account_id="ACC_TEST_1",
    )


def test_1_daily_risk_tracker_kill_switch_publishes_one_risk_alert(tmp_path):
    tracker = DailyRiskTracker(db_path=str(tmp_path / "risk.db"))
    published = []
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        tracker.activate_kill_switch()

    assert tracker.kill_switch is True
    assert len(published) == 1
    assert published[0]["event_type"] == "risk_alert"
    assert published[0]["signal"] == "KILL_SWITCH_ACTIVE"
    assert published[0]["symbol"] == "PORTFOLIO"


def test_2_and_3_live_risk_engine_kill_switch_publishes_one_canonical_event_without_nested_duplicates(tmp_path):
    engine, tracker = _make_engine(tmp_path)
    published = []
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        engine.activate_kill_switch()

    assert tracker.kill_switch is True
    assert len(published) == 1
    assert published[0]["signal"] == "KILL_SWITCH_ACTIVE"


def test_4_risk_state_persisted_and_locks_released_before_publication(tmp_path):
    tracker = DailyRiskTracker(db_path=str(tmp_path / "risk.db"))
    observations = []

    def check_during_publish(**kw):
        # Verify locks are NOT held and SQLite already reflects kill_switch=1
        lock_free = tracker._lock.acquire(blocking=False)
        if lock_free:
            tracker._lock.release()
        gate_free = tracker._dispatch_gate.acquire(blocking=False)
        if gate_free:
            tracker._dispatch_gate.release()
        conn = tracker._get_connection()
        row = conn.execute("SELECT kill_switch FROM daily_state WHERE trade_date = ?", (tracker._today,)).fetchone()
        conn.close()
        observations.append((lock_free, gate_free, bool(row and row[0] == 1)))
        return 1

    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=check_during_publish):
        tracker.activate_kill_switch()

    assert observations == [(True, True, True)]


def test_5_repeated_kill_switch_activation_does_not_republish(tmp_path):
    engine, _ = _make_engine(tmp_path)
    published = []
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        engine.activate_kill_switch()
        engine.activate_kill_switch()
        engine.tracker.activate_kill_switch()

    assert len(published) == 1


def test_6_kill_switch_remains_active_if_publication_fails(tmp_path):
    engine, tracker = _make_engine(tmp_path)
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=RuntimeError("ws down")):
        engine.activate_kill_switch()

    assert tracker.kill_switch is True
    assert tracker.auto_trading is False
    res = engine.validate_order(_make_order())
    assert res.decision == RiskDecision.REJECTED


def test_7_daily_loss_limit_breach_publishes_daily_loss_limit(tmp_path):
    engine, tracker = _make_engine(tmp_path, daily_loss_limit=5000.0)
    _set_acc_state(tracker, pnl=-5000.0)
    published = []

    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        res = engine.validate_order(_make_order())

    assert res.decision == RiskDecision.REJECTED
    assert len(published) == 1
    assert published[0]["event_type"] == "risk_alert"
    assert published[0]["signal"] == "DAILY_LOSS_LIMIT"
    assert published[0]["symbol"] == "PORTFOLIO"


def test_8_ordinary_order_rejection_unrelated_to_critical_limits_does_not_publish(tmp_path):
    engine, _ = _make_engine(tmp_path)
    published = []
    # Invalid stop loss (>= entry for BUY) -> ordinary rejection
    bad_sl_order = _make_order(price=1000.0, sl=1050.0)
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        res = engine.validate_order(bad_sl_order)

    assert res.decision == RiskDecision.REJECTED
    assert published == []


def test_9_and_10_repeated_daily_loss_checks_do_not_republish_and_decision_unchanged(tmp_path):
    engine, tracker = _make_engine(tmp_path, daily_loss_limit=5000.0)
    _set_acc_state(tracker, pnl=-6200.0)
    published = []

    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        r1 = engine.validate_order(_make_order())
        r2 = engine.validate_order(_make_order(symbol="TCS.NS"))
        r3 = engine.validate_order(_make_order(symbol="INFY.NS"))

    assert r1.decision == RiskDecision.REJECTED
    assert r2.decision == RiskDecision.REJECTED
    assert r3.decision == RiskDecision.REJECTED
    assert len(published) == 1


def test_11_max_consecutive_losses_publishes_max_consecutive_losses(tmp_path):
    engine, tracker = _make_engine(tmp_path, max_consecutive_losses=3)
    _set_acc_state(tracker, consec=3)
    published = []

    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        res = engine.validate_order(_make_order())

    assert res.decision == RiskDecision.REJECTED
    assert len(published) == 1
    assert published[0]["event_type"] == "risk_alert"
    assert published[0]["signal"] == "MAX_CONSECUTIVE_LOSSES"


def test_12_consecutive_losses_below_threshold_does_not_publish(tmp_path):
    engine, tracker = _make_engine(tmp_path, max_consecutive_losses=3)
    _set_acc_state(tracker, consec=2)
    published = []

    with (
        patch.object(engine, "_get_available_margin_checked", return_value=(100000.0, None)),
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1),
    ):
        res = engine.validate_order(_make_order())

    assert res.decision == RiskDecision.APPROVED
    assert published == []


def test_13_and_14_repeated_consecutive_loss_checks_do_not_republish(tmp_path):
    engine, tracker = _make_engine(tmp_path, max_consecutive_losses=3)
    _set_acc_state(tracker, consec=4)
    published = []

    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        r1 = engine.validate_order(_make_order())
        r2 = engine.validate_order(_make_order(symbol="HDFCBANK.NS"))

    assert r1.decision == RiskDecision.REJECTED
    assert r2.decision == RiskDecision.REJECTED
    assert len(published) == 1


def test_15_and_16_deterministic_and_distinguishable_episode_ids(tmp_path):
    engine, tracker = _make_engine(tmp_path)
    published = []
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        # Episode 1
        engine.activate_kill_switch()
        engine.deactivate_kill_switch()
        # Episode 2 (genuinely new activation after deactivation)
        engine.activate_kill_switch()

    assert len(published) == 2
    assert published[0]["event_id"] != published[1]["event_id"]
    assert ":ep1" in published[0]["event_id"]
    assert ":ep2" in published[1]["event_id"]


def test_17_18_19_20_payload_safety_and_json_serializability(tmp_path):
    engine, _ = _make_engine(tmp_path)
    published = []
    with patch.object(MarketBroadcaster, "publish_alert_event", side_effect=lambda **kw: published.append(kw) or 1):
        engine.activate_kill_switch()

    ev = published[0]
    assert ev["symbol"] == "PORTFOLIO"
    assert "price" not in ev
    assert "confidence" not in ev
    assert "token" not in ev
    assert "chat_id" not in ev
    assert "daily_realized_pnl" not in ev
    json.dumps(ev, allow_nan=False)


def test_21_payload_compatible_with_telegram_format_ws_alert(tmp_path):
    async def scenario():
        broadcaster = MarketBroadcaster.get_instance()
        q = await broadcaster.register_client("tg-risk-consumer")
        engine, _ = _make_engine(tmp_path)
        engine.activate_kill_switch()
        ev = q.get_nowait()
        assert ev["event_type"] == "risk_alert"
        formatted = TelegramService().format_ws_alert(ev)
        assert formatted is not None
        assert "RISK\\_ALERT" in formatted or "RISK_ALERT" in formatted
        assert "PORTFOLIO" in formatted
        assert "KILL\\_SWITCH\\_ACTIVE" in formatted or "KILL_SWITCH_ACTIVE" in formatted

    asyncio.run(scenario())


def test_22_23_24_25_26_failure_safety_and_zero_http_calls(tmp_path):
    engine, tracker = _make_engine(tmp_path, daily_loss_limit=5000.0)
    _set_acc_state(tracker, pnl=-5500.0)

    # 1. Publisher exception
    with (
        patch.object(MarketBroadcaster, "publish_alert_event", side_effect=RuntimeError("boom")),
        patch("urllib.request.urlopen") as mock_urlopen,
    ):
        res = engine.validate_order(_make_order())
        assert res.decision == RiskDecision.REJECTED
        mock_urlopen.assert_not_called()

    # 2. Closed / missing event loop & zero subscribers (real broadcaster, no clients)
    tracker2 = DailyRiskTracker(db_path=str(tmp_path / "risk2.db"))
    with patch("urllib.request.urlopen") as mock_urlopen:
        tracker2.activate_kill_switch()
        assert tracker2.kill_switch is True
        mock_urlopen.assert_not_called()

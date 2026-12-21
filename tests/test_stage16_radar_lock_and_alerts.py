import asyncio
from unittest.mock import patch

from core.radar_lock_manager import RadarLockManager
from api.main import get_stock_news


def test_radar_lock_preserves_entry_sl_target_until_hit(tmp_path):
    db_file = str(tmp_path / "radar_locks.db")
    mgr = RadarLockManager(db_path=db_file)

    scan1 = [
        {
            "symbol": "TATAPOWER.NS",
            "signal": "BUY",
            "ltp": 400.0,
            "entry": 400.0,
            "stop_loss": 385.0,
            "target": 430.0,
            "confidence": 85.0,
            "score": 82.0,
        }
    ]
    res1, ev1 = mgr.process_scan_results(scan1, mode="SWING")
    assert len(ev1) == 1
    assert ev1[0]["event_type"] == "LOCKED"
    assert res1[0]["lock_status"] == "LOCKED"

    # Next day rescan proposes different Entry/SL/Target -> must keep locked values
    scan2 = [
        {
            "symbol": "TATAPOWER.NS",
            "signal": "STRONG_BUY",
            "ltp": 412.0,
            "entry": 412.0,
            "stop_loss": 395.0,
            "target": 445.0,
        }
    ]
    res2, ev2 = mgr.process_scan_results(scan2, mode="SWING")
    assert ev2 == []
    assert res2[0]["entry"] == 400.0
    assert res2[0]["stop_loss"] == 385.0
    assert res2[0]["target"] == 430.0
    assert res2[0]["signal"] == "BUY"

    # Target hit unlocks/closes the signal
    scan3 = [
        {
            "symbol": "TATAPOWER.NS",
            "signal": "BUY",
            "ltp": 432.0,
            "entry": 432.0,
            "stop_loss": 410.0,
            "target": 460.0,
        }
    ]
    res3, ev3 = mgr.process_scan_results(scan3, mode="SWING")
    assert len(ev3) == 1
    assert ev3[0]["event_type"] == "TARGET_HIT"
    assert mgr.get_locks(status="ACTIVE") == []


def test_radar_lock_sl_hit_and_price_alerts(tmp_path):
    db_file = str(tmp_path / "radar_sl_alerts.db")
    mgr = RadarLockManager(db_path=db_file)

    mgr.process_scan_results(
        [{"symbol": "INFY.NS", "signal": "BUY", "ltp": 1500.0, "entry": 1500.0, "stop_loss": 1460.0, "target": 1580.0}],
        mode="SWING",
    )
    hits = mgr.check_active_locks_with_prices({"INFY.NS": 1455.0})
    assert len(hits) == 1
    assert hits[0]["event_type"] == "SL_HIT"

    pa = mgr.create_price_alert("RELIANCE.NS", "ABOVE", 3000.0, notify_telegram=True)
    assert pa["status"] == "ACTIVE"
    assert len(mgr.list_price_alerts("RELIANCE.NS")) == 1

    not_yet = mgr.evaluate_price_alerts({"RELIANCE.NS": 2950.0})
    assert not_yet == []

    triggered = mgr.evaluate_price_alerts({"RELIANCE.NS": 3005.0})
    assert len(triggered) == 1
    assert triggered[0]["status"] == "TRIGGERED"
    assert mgr.delete_price_alert(pa["id"]) is True


def test_stock_news_endpoint_returns_real_articles_or_empty():
    class _FakeTicker:
        news = [
            {
                "content": {
                    "title": "Tata Power expands renewable capacity",
                    "provider": {"displayName": "Reuters"},
                    "canonicalUrl": {"url": "https://example.com/news/1"},
                    "pubDate": "2026-12-17T10:00:00Z",
                }
            }
        ]

    with patch("yfinance.Ticker", return_value=_FakeTicker()):
        res = asyncio.run(get_stock_news("TATAPOWER.NS", request=None))
    assert res["status"] == "ok"
    assert res["count"] == 1
    assert res["news"][0]["title"] == "Tata Power expands renewable capacity"
    assert res["news"][0]["publisher"] == "Reuters"


def test_radar_lock_handles_title_case_swing_keys(tmp_path):
    db_file = str(tmp_path / "radar_title_case.db")
    mgr = RadarLockManager(db_path=db_file)
    swing_item = {
        "Symbol": "BIOCON.NS",
        "Signal": "INSTITUTIONAL_BUY",
        "Price": 350.0,
        "Entry": 350.0,
        "Stop Loss": 335.0,
        "Target 1": 380.0,
        "Target 2": 395.0,
        "Confidence": 88.0,
        "Score": 84.0,
        "symbol": "BIOCON.NS",
        "signal": "INSTITUTIONAL_BUY",
    }
    res, ev = mgr.process_scan_results([swing_item], mode="SWING")
    assert len(ev) == 1
    assert ev[0]["event_type"] == "LOCKED"
    assert res[0]["lock_status"] == "LOCKED"

    # Second run with changed Entry/SL/Target must preserve locked Title-Case keys too
    res2, ev2 = mgr.process_scan_results(
        [{**swing_item, "Price": 360.0, "Entry": 360.0, "Stop Loss": 345.0, "Target 1": 400.0}],
        mode="SWING",
    )
    assert ev2 == []
    assert res2[0]["Entry"] == 350.0
    assert res2[0]["Stop Loss"] == 335.0
    assert res2[0]["Target 1"] == 380.0


def test_notify_radar_events_creates_telegram_and_in_app_alerts(tmp_path):
    from alerts.alert_manager import AlertManager
    from api.main import _notify_radar_events_and_price_alerts

    db_file = str(tmp_path / "alerts_test.db")
    am = AlertManager(db_path=db_file)
    with patch("alerts.alert_manager.AlertManager", return_value=am):
        _notify_radar_events_and_price_alerts(
            [
                {
                    "event_type": "LOCKED",
                    "symbol": "BIOCON.NS",
                    "mode": "SWING",
                    "signal": "INSTITUTIONAL_BUY",
                    "entry_price": 430.0,
                    "stop_loss": 358.4,
                    "target_1": 573.2,
                }
            ],
            [
                {
                    "symbol": "TATAPOWER.NS",
                    "condition": "ABOVE",
                    "target_price": 420.0,
                    "triggered_price": 422.5,
                    "notify_telegram": True,
                }
            ],
        )

    created = [a for a in am.get_alerts() if a["symbol"] in ("BIOCON.NS", "TATAPOWER.NS")]
    assert len(created) == 4
    channels = {a["channel"] for a in created}
    assert channels == {"TELEGRAM", "IN_APP"}

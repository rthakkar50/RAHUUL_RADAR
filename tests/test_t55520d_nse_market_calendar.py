"""Deterministic mocked tests for T5.5.5.20D official NSE holiday-master and marketStatus validator."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import api.main as api_main
from market.nse_provider import (
    NSE_HOLIDAY_MASTER_URL,
    NSE_MARKET_STATUS_URL,
    NSEMarketSessionValidator,
)


IST = ZoneInfo("Asia/Kolkata")


def _sample_holiday_master():
    return {
        "CM": [
            {"tradingDate": "26-Jan-2026", "weekDay": "Monday", "description": "Republic Day"},
            {"tradingDate": "08-Nov-2026", "weekDay": "Sunday", "description": "Diwali Laxmi Pujan"},
            {"tradingDate": "25-Dec-2026", "weekDay": "Friday", "description": "Christmas"},
        ],
        "FO": [],
    }


def _make_validator(holiday_payload, status_payload, *, now_ist: datetime, clock_box=None):
    clock_box = clock_box if clock_box is not None else [100.0]

    def _fetcher(url: str):
        if url == NSE_HOLIDAY_MASTER_URL:
            if isinstance(holiday_payload, Exception):
                raise holiday_payload
            return holiday_payload
        if url == NSE_MARKET_STATUS_URL:
            if isinstance(status_payload, Exception):
                raise status_payload
            return status_payload
        raise AssertionError(f"Unexpected URL: {url}")

    return NSEMarketSessionValidator(
        fetcher=_fetcher,
        clock=lambda: clock_box[0],
        now_ist_fn=lambda: now_ist,
    )


def test_1_valid_cm_holiday_master_parsing():
    now_ist = datetime(2026, 12, 2, 10, 0, tzinfo=IST)
    v = _make_validator(_sample_holiday_master(), {"marketState": []}, now_ist=now_ist)
    res = v.get_cm_holidays(now_ist=now_ist)
    assert res["status"] == "OK"
    assert date(2026, 1, 26) in res["holidays"]
    assert date(2026, 11, 8) in res["holidays"]
    assert date(2026, 12, 25) in res["holidays"]


def test_2_missing_or_malformed_cm_section():
    now_ist = datetime(2026, 12, 2, 10, 0, tzinfo=IST)
    for bad in (None, [], {}, {"FO": []}, {"CM": []}, {"CM": ["not-a-dict"]}):
        v = _make_validator(bad, {}, now_ist=now_ist)
        res = v.get_cm_holidays(now_ist=now_ist)
        assert res["status"] == "UNKNOWN"
        assert res["holidays"] is None


def test_3_invalid_dates_and_duplicate_dates():
    now_ist = datetime(2026, 12, 2, 10, 0, tzinfo=IST)
    invalid_dt = {"CM": [{"tradingDate": "2026-12-25"}]}
    dup_dt = {"CM": [{"tradingDate": "25-Dec-2026"}, {"tradingDate": "25-Dec-2026"}]}
    wrong_year = {"CM": [{"tradingDate": "25-Dec-2025"}]}
    for bad in (invalid_dt, dup_dt, wrong_year):
        v = _make_validator(bad, {}, now_ist=now_ist)
        res = v.get_cm_holidays(now_ist=now_ist)
        assert res["status"] == "UNKNOWN"


def test_4_expired_cache_and_network_failure():
    now_ist = datetime(2026, 12, 2, 10, 0, tzinfo=IST)
    clock_box = [100.0]
    calls = {"hm": 0}
    fail_after_first = [False]

    def fetcher(url: str):
        if url == NSE_HOLIDAY_MASTER_URL:
            calls["hm"] += 1
            if fail_after_first[0]:
                raise RuntimeError("network timeout")
            return _sample_holiday_master()
        return {"marketState": []}

    v = NSEMarketSessionValidator(
        holiday_ttl_seconds=21600.0,
        fetcher=fetcher,
        clock=lambda: clock_box[0],
        now_ist_fn=lambda: now_ist,
    )
    assert v.get_cm_holidays(now_ist=now_ist)["status"] == "OK"
    assert calls["hm"] == 1

    # Within 6h TTL -> cached
    clock_box[0] = 21699.0
    fail_after_first[0] = True
    assert v.get_cm_holidays(now_ist=now_ist)["status"] == "OK"
    assert calls["hm"] == 1

    # Expired TTL + network failure -> UNKNOWN fail-closed
    clock_box[0] = 21700.0
    res = v.get_cm_holidays(now_ist=now_ist)
    assert res["status"] == "UNKNOWN"
    assert calls["hm"] == 2


def test_5_valid_current_capital_market_open_status():
    now_ist = datetime(2026, 12, 2, 13, 42, tzinfo=IST)
    status_payload = {
        "marketState": [
            {"market": "Capital Market", "marketStatus": "Open", "tradeDate": "02-Dec-2026 13:42", "marketStatusMessage": "Normal Market is Open"},
        ]
    }
    v = _make_validator(_sample_holiday_master(), status_payload, now_ist=now_ist)
    res = v.evaluate_market_session(now_ist=now_ist)
    assert res["market_status"] == "OPEN"
    assert res["is_open"] is True
    assert res["is_holiday"] is False
    assert res["is_special_session"] is False


def test_6_capital_market_closed_status():
    now_ist = datetime(2026, 12, 2, 16, 0, tzinfo=IST)
    status_payload = {
        "marketState": [
            {"market": "Capital Market", "marketStatus": "Closed", "tradeDate": "02-Dec-2026 15:30", "marketStatusMessage": "Market is Closed"},
        ]
    }
    v = _make_validator(_sample_holiday_master(), status_payload, now_ist=now_ist)
    res = v.evaluate_market_session(now_ist=now_ist)
    assert res["market_status"] == "CLOSED"
    assert res["is_open"] is False


def test_7_other_segments_open_while_capital_market_closed():
    now_ist = datetime(2026, 12, 2, 18, 0, tzinfo=IST)
    status_payload = {
        "marketState": [
            {"market": "Capital Market", "marketStatus": "Closed", "tradeDate": "02-Dec-2026 15:30"},
            {"market": "Commodity", "marketStatus": "Open", "tradeDate": "02-Dec-2026 18:00"},
            {"market": "Currency", "marketStatus": "Open", "tradeDate": "02-Dec-2026 18:00"},
        ]
    }
    v = _make_validator(_sample_holiday_master(), status_payload, now_ist=now_ist)
    res = v.evaluate_market_session(now_ist=now_ist)
    assert res["market_status"] == "CLOSED"
    assert res["is_open"] is False


def test_8_missing_capital_market_entry():
    now_ist = datetime(2026, 12, 2, 10, 0, tzinfo=IST)
    status_payload = {
        "marketState": [{"market": "Currency", "marketStatus": "Open", "tradeDate": "02-Dec-2026"}]
    }
    v = _make_validator(_sample_holiday_master(), status_payload, now_ist=now_ist)
    res = v.evaluate_market_session(now_ist=now_ist)
    assert res["market_status"] == "UNKNOWN"
    assert res["is_open"] is False


def test_9_stale_or_wrong_date_trade_date():
    now_ist = datetime(2026, 12, 2, 10, 0, tzinfo=IST)
    status_payload = {
        "marketState": [{"market": "Capital Market", "marketStatus": "Open", "tradeDate": "01-Dec-2026 15:30"}]
    }
    v = _make_validator(_sample_holiday_master(), status_payload, now_ist=now_ist)
    res = v.evaluate_market_session(now_ist=now_ist)
    assert res["market_status"] == "UNKNOWN"
    assert res["is_open"] is False


def test_10_holiday_date_with_capital_market_closed():
    now_ist = datetime(2026, 12, 25, 11, 0, tzinfo=IST)
    status_payload = {
        "marketState": [{"market": "Capital Market", "marketStatus": "Closed", "tradeDate": "25-Dec-2026"}]
    }
    v = _make_validator(_sample_holiday_master(), status_payload, now_ist=now_ist)
    res = v.evaluate_market_session(now_ist=now_ist)
    assert res["market_status"] == "CLOSED"
    assert res["is_open"] is False
    assert res["is_holiday"] is True


def test_11_holiday_date_with_verified_special_session_muhurat_fixture():
    # Historical 08-Nov-2026 Muhurat Trading fixture only (not hardcoded as recurring)
    now_ist = datetime(2026, 11, 8, 18, 15, tzinfo=IST)
    status_payload = {
        "marketState": [
            {"market": "Capital Market", "marketStatus": "Open", "tradeDate": "08-Nov-2026 18:15", "marketStatusMessage": "Special Trading Session is Open"}
        ]
    }
    v = _make_validator(_sample_holiday_master(), status_payload, now_ist=now_ist)
    res = v.evaluate_market_session(now_ist=now_ist)
    assert res["market_status"] == "OPEN"
    assert res["is_open"] is True
    assert res["is_holiday"] is True
    assert res["is_special_session"] is True


def test_12_special_session_with_ambiguous_status_fails_closed():
    now_ist = datetime(2026, 11, 8, 18, 15, tzinfo=IST)
    status_payload = {
        "marketState": [
            {"market": "Capital Market", "marketStatus": "Open", "tradeDate": "08-Nov-2026 18:15", "marketStatusMessage": "Market is Closed"}
        ]
    }
    v = _make_validator(_sample_holiday_master(), status_payload, now_ist=now_ist)
    res = v.evaluate_market_session(now_ist=now_ist)
    assert res["market_status"] == "UNKNOWN"
    assert res["is_open"] is False


def test_13_weekend_without_active_special_session_is_closed():
    now_ist = datetime(2026, 12, 5, 11, 0, tzinfo=IST)  # Saturday
    status_payload = {
        "marketState": [{"market": "Capital Market", "marketStatus": "Closed", "tradeDate": "05-Dec-2026"}]
    }
    v = _make_validator(_sample_holiday_master(), status_payload, now_ist=now_ist)
    res = v.evaluate_market_session(now_ist=now_ist)
    assert res["market_status"] == "CLOSED"
    assert res["is_open"] is False


def test_14_api_exception_and_malformed_response_fail_closed():
    now_ist = datetime(2026, 12, 2, 11, 0, tzinfo=IST)
    v_err = _make_validator(_sample_holiday_master(), RuntimeError("timeout"), now_ist=now_ist)
    res_err = v_err.evaluate_market_session(now_ist=now_ist)
    assert res_err["market_status"] == "UNKNOWN"
    assert res_err["is_open"] is False

    v_bad = _make_validator(_sample_holiday_master(), "not-json", now_ist=now_ist)
    res_bad = v_bad.evaluate_market_session(now_ist=now_ist)
    assert res_bad["market_status"] == "UNKNOWN"
    assert res_bad["is_open"] is False


def test_15_scheduler_remains_off_unless_explicitly_enabled(monkeypatch):
    api_main._stop_intraday_scheduler(timeout=2.0)
    monkeypatch.delenv("INTRADAY_SCHEDULER_ENABLED", raising=False)
    assert api_main._maybe_start_intraday_scheduler(interval_seconds=60.0) is False
    assert api_main._intraday_scheduler_thread is None

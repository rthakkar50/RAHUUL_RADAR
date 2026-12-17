import asyncio
from fastapi import HTTPException
from starlette.requests import Request

from api.main import get_watchlists, update_watchlist
from market import watchlist_manager


def _make_request(method: str = "GET", headers=None, body: bytes = b"") -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": method,
        "path": "/api/v1/watchlists",
        "headers": raw_headers,
    }

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


def test_watchlist_manager_sqlite_persistence(tmp_path):
    db_file = str(tmp_path / "watchlist_test.db")
    wm = watchlist_manager.WatchlistManager(db_path=db_file)
    lists = wm.get_all_watchlists()
    assert len(lists) >= 1
    default_wl = next(w for w in lists if w["id"] == "default")
    assert "RELIANCE" in default_wl["symbols"]

    updated = wm.update_watchlist("default", symbols=["RELIANCE", "TATAMOTORS"])
    assert updated is not None
    assert updated["symbols"] == ["RELIANCE", "TATAMOTORS"]

    wm2 = watchlist_manager.WatchlistManager(db_path=db_file)
    reloaded = wm2.get_watchlist_by_id("default")
    assert reloaded is not None
    assert reloaded["symbols"] == ["RELIANCE", "TATAMOTORS"]


def test_watchlist_endpoints_require_auth_and_persist(tmp_path, monkeypatch):
    db_file = str(tmp_path / "api_watchlist.db")

    class _PatchedWM(watchlist_manager.WatchlistManager):
        def __init__(self, db_path=db_file):
            super().__init__(db_path=db_file)

    monkeypatch.setattr(watchlist_manager, "WatchlistManager", _PatchedWM)

    # Unauthenticated request must fail with 401
    try:
        asyncio.run(get_watchlists(request=_make_request("GET")))
        raise AssertionError("Expected HTTPException 401")
    except HTTPException as exc:
        assert exc.status_code == 401

    # Direct endpoint call (request=None bypasses HTTP header check like unit tests)
    res = asyncio.run(get_watchlists(request=None))
    assert res["status"] == "ok"
    assert res["count"] >= 1

    put_req = _make_request("PUT", body=b'{"symbols": ["INFY", "SBIN"]}')
    monkeypatch.setattr("api.main._validate_trading_token", lambda req: None)
    put_res = asyncio.run(update_watchlist("default", put_req))
    assert put_res["status"] == "ok"
    assert put_res["watchlist"]["symbols"] == ["INFY", "SBIN"]

    res2 = asyncio.run(get_watchlists(request=None))
    default_wl = next(w for w in res2["watchlists"] if w["id"] == "default")
    assert default_wl["symbols"] == ["INFY", "SBIN"]

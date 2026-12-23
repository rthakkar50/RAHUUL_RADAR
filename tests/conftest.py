"""
Root pytest configuration for RAHUUL_RADAR.
Ensures every test runs with an isolated temporary Yahoo Finance disk cache
directory so ~/.cache/rahuul_radar/yahoo_cache.pkl is never read or overwritten.
"""

import os
import shutil
import sys
import tempfile
import pytest


_SESSION_YAHOO_CACHE_DIR: str = ""
_SESSION_HOME_DIR: str = ""
_PREV_HOME: str | None = None


def pytest_configure(config):
    """Establish isolated session-level home and cache directories before any test imports."""
    global _SESSION_YAHOO_CACHE_DIR, _SESSION_HOME_DIR, _PREV_HOME
    _PREV_HOME = os.environ.get("HOME")
    _SESSION_HOME_DIR = tempfile.mkdtemp(prefix="rahuul_pytest_home_")
    os.environ["HOME"] = _SESSION_HOME_DIR

    if not os.environ.get("RAHUUL_YAHOO_CACHE_DIR"):
        _SESSION_YAHOO_CACHE_DIR = tempfile.mkdtemp(prefix="rahuul_pytest_yahoo_session_")
        os.environ["RAHUUL_YAHOO_CACHE_DIR"] = _SESSION_YAHOO_CACHE_DIR


def pytest_unconfigure(config):
    """Clean up temporary session-level directories after pytest exits."""
    if _SESSION_YAHOO_CACHE_DIR and os.path.isdir(_SESSION_YAHOO_CACHE_DIR):
        shutil.rmtree(_SESSION_YAHOO_CACHE_DIR, ignore_errors=True)
    if _SESSION_HOME_DIR and os.path.isdir(_SESSION_HOME_DIR):
        shutil.rmtree(_SESSION_HOME_DIR, ignore_errors=True)
    if _PREV_HOME is not None:
        os.environ["HOME"] = _PREV_HOME


@pytest.fixture(autouse=True)
def _isolate_yahoo_disk_cache(tmp_path, monkeypatch):
    """Give every individual test its own isolated Yahoo disk cache directory."""
    cache_dir = tmp_path / "yahoo_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("RAHUUL_YAHOO_CACHE_DIR", str(cache_dir))
    yield


@pytest.fixture(scope="module", autouse=True)
def _reset_module_singletons():
    """Prevent singleton and API cache state from leaking across test modules."""
    yield
    if "core.live_risk_engine" in sys.modules:
        lre_mod = sys.modules["core.live_risk_engine"]
        lre_mod.LiveRiskEngine._instance = None
        lre_mod.DailyRiskTracker._instance = None
    if "broker.broker_manager" in sys.modules:
        sys.modules["broker.broker_manager"].BrokerManager._instance = None
    if "market.paytm_auth_manager" in sys.modules:
        sys.modules["market.paytm_auth_manager"].PaytmAuthManager._instance = None
    if "application.paper_trading_service" in sys.modules:
        sys.modules["application.paper_trading_service"].PaperTradingEngine._instance = None
    if "api.main" in sys.modules:
        api_main = sys.modules["api.main"]
        api_main._ORCHESTRATION_IS_RUNNING = False
        api_main._freshness_telemetry_worker = None
        api_main._telemetry_watcher_task = None
        api_main._telemetry_startup_lock = None
        api_main._telemetry_startup_lock_loop = None
        with api_main._CACHE_LOCK:
            for attr in ("_SCANNER_CACHE", "_INTRADAY_CACHE"):
                cache = getattr(api_main, attr, None)
                if isinstance(cache, dict):
                    cache["data"] = None
                    cache["last_updated"] = 0.0
                    cache["is_scanning"] = False
            for map_attr, default_key_attr in (
                ("_SWING_CACHE_BY_UNIVERSE", "_DEFAULT_SWING_CACHE_KEY"),
                ("_INTRADAY_CACHE_BY_UNIVERSE", "_DEFAULT_INTRADAY_CACHE_KEY"),
            ):
                cmap = getattr(api_main, map_attr, None)
                dkey = getattr(api_main, default_key_attr, None)
                if isinstance(cmap, dict):
                    for k in list(cmap.keys()):
                        if k != dkey:
                            cmap.pop(k, None)

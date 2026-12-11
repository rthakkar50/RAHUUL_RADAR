"""
Root pytest configuration for RAHUUL_RADAR.
Ensures every test runs with an isolated temporary Yahoo Finance disk cache
directory so ~/.cache/rahuul_radar/yahoo_cache.pkl is never read or overwritten.
"""

import os
import shutil
import tempfile
import pytest


_SESSION_YAHOO_CACHE_DIR: str = ""


def pytest_configure(config):
    """Establish an isolated session-level cache directory before any test imports."""
    global _SESSION_YAHOO_CACHE_DIR
    if not os.environ.get("RAHUUL_YAHOO_CACHE_DIR"):
        _SESSION_YAHOO_CACHE_DIR = tempfile.mkdtemp(prefix="rahuul_pytest_yahoo_session_")
        os.environ["RAHUUL_YAHOO_CACHE_DIR"] = _SESSION_YAHOO_CACHE_DIR


def pytest_unconfigure(config):
    """Clean up the temporary session-level cache directory after pytest exits."""
    if _SESSION_YAHOO_CACHE_DIR and os.path.isdir(_SESSION_YAHOO_CACHE_DIR):
        shutil.rmtree(_SESSION_YAHOO_CACHE_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def _isolate_yahoo_disk_cache(tmp_path, monkeypatch):
    """Give every individual test its own isolated Yahoo disk cache directory."""
    cache_dir = tmp_path / "yahoo_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("RAHUUL_YAHOO_CACHE_DIR", str(cache_dir))
    yield

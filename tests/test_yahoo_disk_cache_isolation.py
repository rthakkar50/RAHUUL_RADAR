"""
Regression tests for YahooFinanceProvider disk cache isolation via RAHUUL_YAHOO_CACHE_DIR.

Covers:
  A. Environment override selects the configured directory.
  B. Unset environment preserves the existing production default (~/.cache/rahuul_radar).
  C. Two test contexts use isolated cache directories.
  D. pre_cache() writes only to the configured test directory.
  E. Empty batch responses cannot overwrite production cache.
  F. Existing valid disk-cache loading and saving remain functional.
  G. Existing cache schema remains compatible.
"""

import os
import pickle
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
import pandas as pd

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.yahoo_provider import YahooFinanceProvider


def _make_weekly_df(symbol: str, rows: int = 25) -> pd.DataFrame:
    dates = pd.date_range("2026-01-01", periods=rows, freq="W")
    tuples = [(symbol, col) for col in ("Open", "High", "Low", "Close", "Volume")]
    cols = pd.MultiIndex.from_tuples(tuples)
    data = {
        (symbol, "Open"): [100.0 + i for i in range(rows)],
        (symbol, "High"): [105.0 + i for i in range(rows)],
        (symbol, "Low"): [95.0 + i for i in range(rows)],
        (symbol, "Close"): [102.0 + i for i in range(rows)],
        (symbol, "Volume"): [10000 + i * 100 for i in range(rows)],
    }
    return pd.DataFrame(data, index=dates, columns=cols)


class TestYahooDiskCacheIsolation(unittest.TestCase):

    def test_a_env_override_selects_configured_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"RAHUUL_YAHOO_CACHE_DIR": tmpdir}):
                provider = YahooFinanceProvider()
                self.assertEqual(provider._disk_cache_dir, tmpdir)
                self.assertEqual(provider._disk_cache_file, os.path.join(tmpdir, "yahoo_cache.pkl"))

    def test_b_unset_env_preserves_production_default_without_writing(self):
        expected_dir = os.path.expanduser("~/.cache/rahuul_radar")
        expected_file = os.path.join(expected_dir, "yahoo_cache.pkl")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RAHUUL_YAHOO_CACHE_DIR", None)
            with patch.object(YahooFinanceProvider, "_save_disk_cache") as mock_save:
                provider = YahooFinanceProvider()
                self.assertEqual(provider._disk_cache_dir, expected_dir)
                self.assertEqual(provider._disk_cache_file, expected_file)
                mock_save.assert_not_called()

    def test_c_two_test_contexts_remain_isolated(self):
        with tempfile.TemporaryDirectory() as dir1, tempfile.TemporaryDirectory() as dir2:
            with patch.dict(os.environ, {"RAHUUL_YAHOO_CACHE_DIR": dir1}):
                p1 = YahooFinanceProvider()
                p1.connect()
                df = _make_weekly_df("RELIANCE.NS", 25)
                with patch("yfinance.download", return_value=df):
                    p1.pre_cache(["RELIANCE"], interval="1wk", period="1y")
                time.sleep(0.15)
                self.assertTrue(os.path.exists(os.path.join(dir1, "yahoo_cache.pkl")))

            with patch.dict(os.environ, {"RAHUUL_YAHOO_CACHE_DIR": dir2}):
                p2 = YahooFinanceProvider()
                self.assertNotIn("RELIANCE.NS_1wk_1y", p2._cache)
                self.assertEqual(p2._disk_cache_dir, dir2)

    def test_d_e_precache_and_empty_batch_write_only_to_configured_dir(self):
        prod_file = os.path.expanduser("~/.cache/rahuul_radar/yahoo_cache.pkl")
        prod_exists_before = os.path.exists(prod_file)
        prod_mtime_before = os.path.getmtime(prod_file) if prod_exists_before else None
        prod_size_before = os.path.getsize(prod_file) if prod_exists_before else None

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"RAHUUL_YAHOO_CACHE_DIR": tmpdir}):
                p = YahooFinanceProvider()
                p.connect()
                with patch("yfinance.download", return_value=pd.DataFrame()):
                    p.pre_cache(["GHOST"], interval="1wk", period="1y")
                time.sleep(0.15)
                self.assertTrue(os.path.exists(os.path.join(tmpdir, "yahoo_cache.pkl")))

        if prod_exists_before:
            self.assertEqual(os.path.getmtime(prod_file), prod_mtime_before)
            self.assertEqual(os.path.getsize(prod_file), prod_size_before)

    def test_f_g_disk_cache_save_load_and_schema_compatible(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"RAHUUL_YAHOO_CACHE_DIR": tmpdir}):
                p1 = YahooFinanceProvider()
                p1.connect()
                df = _make_weekly_df("TCS.NS", 25)
                with patch("yfinance.download", return_value=df):
                    p1.pre_cache(["TCS"], interval="1wk", period="1y")
                time.sleep(0.15)

                cache_path = os.path.join(tmpdir, "yahoo_cache.pkl")
                with open(cache_path, "rb") as f:
                    raw = pickle.load(f)
                self.assertIsInstance(raw, dict)
                self.assertIn("TCS.NS_1wk_1y", raw)
                entry = raw["TCS.NS_1wk_1y"]
                self.assertIn("timestamp", entry)
                self.assertIn("data", entry)
                self.assertEqual(entry.get("interval"), "1wk")
                self.assertEqual(entry.get("period"), "1y")
                self.assertEqual(len(entry["data"]), 25)

                p2 = YahooFinanceProvider()
                self.assertIn("TCS.NS_1wk_1y", p2._cache)
                self.assertEqual(len(p2._cache["TCS.NS_1wk_1y"]["data"]), 25)


if __name__ == "__main__":
    unittest.main()

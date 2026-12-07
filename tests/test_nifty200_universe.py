"""
tests/test_nifty200_universe.py
===============================
Permanent regression tests for NIFTY 200 universe constituent integrity,
symbol corrections, deduplication, and historical compatibility aliases.
"""

import os
import sys
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.universe import (
    get_nifty200_symbols,
    get_fno_symbols,
    get_all_symbols,
    HISTORICAL_SYMBOL_ALIASES,
)


class TestNifty200Universe(unittest.TestCase):
    """Validates current NIFTY 200 universe membership and symbol formatting."""

    def test_exact_count_and_no_duplicates(self):
        universe = get_nifty200_symbols()
        symbols = [item["symbol"] for item in universe]
        self.assertEqual(len(universe), 200, "NIFTY 200 universe must contain exactly 200 entries.")
        self.assertEqual(len(set(symbols)), 200, "NIFTY 200 universe must have zero duplicate symbols.")
        self.assertEqual(len(get_all_symbols()), 200)

    def test_symbol_format_for_market_data_manager_and_yahoo(self):
        for item in get_nifty200_symbols():
            sym = item.get("symbol", "")
            self.assertTrue(sym.endswith(".NS"), f"Symbol {sym!r} must end with '.NS'.")
            self.assertTrue(bool(item.get("sector")), f"Symbol {sym!r} missing sector.")
            self.assertTrue(bool(item.get("mcap")), f"Symbol {sym!r} missing mcap.")

    def test_corrected_and_confirmed_constituents_present(self):
        symbols = {item["symbol"] for item in get_nifty200_symbols()}
        for expected in ("ETERNAL.NS", "TMPV.NS", "TMCV.NS", "LTM.NS"):
            self.assertIn(expected, symbols, f"Confirmed constituent {expected} must be in NIFTY 200.")

    def test_obsolete_and_non_constituent_symbols_absent(self):
        symbols = {item["symbol"] for item in get_nifty200_symbols()}
        for obsolete in (
            "ZOMATO.NS",
            "TATAMOTORS.NS",
            "LTIM.NS",
            "GUJGASLTD.NS",
            "GUJENERGY.NS",
            "PEL.NS",
        ):
            self.assertNotIn(obsolete, symbols, f"Obsolete/non-constituent {obsolete} must not be in NIFTY 200.")

    def test_historical_aliases_kept_separate_from_active_universe(self):
        active_symbols = {item["symbol"] for item in get_nifty200_symbols()}
        self.assertEqual(HISTORICAL_SYMBOL_ALIASES.get("ZOMATO.NS"), "ETERNAL.NS")
        self.assertEqual(HISTORICAL_SYMBOL_ALIASES.get("TATAMOTORS.NS"), "TMPV.NS")
        self.assertEqual(HISTORICAL_SYMBOL_ALIASES.get("LTIM.NS"), "LTM.NS")
        for old_sym in HISTORICAL_SYMBOL_ALIASES:
            self.assertNotIn(old_sym, active_symbols)

    def test_fno_universe_preserved(self):
        fno = get_fno_symbols()
        self.assertEqual(len(fno), 218)
        self.assertEqual(len({item["symbol"] for item in fno}), 218)


if __name__ == "__main__":
    unittest.main()

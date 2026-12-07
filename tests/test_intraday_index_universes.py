"""
Permanent regression tests for official NIFTY 50 and NIFTY Bank universes.

Frozen Official Snapshot Sources (Retrieved: 26-Nov-2026):
- NIFTY 50 (50 constituents):
  https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv
- NIFTY Bank (14 constituents):
  https://www.niftyindices.com/IndexConstituent/ind_niftybanklist.csv
"""

import os
import sys
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.universe import (
    BSE_SENSEX_UNIVERSE,
    FNO_UNIVERSE,
    HISTORICAL_SYMBOL_ALIASES,
    NIFTY200_UNIVERSE,
    NIFTY50_UNIVERSE,
    NIFTY_BANK_UNIVERSE,
    _normalize_universe_entries,
    get_bse_symbols,
    get_fno_symbols,
    get_nifty200_symbols,
    get_nifty50_symbols,
    get_nifty_bank_symbols,
)

# Frozen 26-Nov-2026 official NIFTY 50 constituents (50 symbols)
OFFICIAL_NIFTY50_2026_11_26 = [
    "ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK",
    "BSE", "BAJAJ-AUTO", "BAJFINANCE", "BAJAJFINSV", "BEL",
    "BHARTIARTL", "CIPLA", "COALINDIA", "DRREDDY", "EICHERMOT",
    "ETERNAL", "GRASIM", "HCLTECH", "HDFCBANK", "HDFCLIFE",
    "HINDALCO", "HINDUNILVR", "ICICIBANK", "ITC", "INFY",
    "INDIGO", "JSWSTEEL", "JIOFIN", "KOTAKBANK", "LT",
    "M&M", "MARUTI", "MAXHEALTH", "NTPC", "NESTLEIND",
    "ONGC", "POWERGRID", "RELIANCE", "SBILIFE", "SHRIRAMFIN",
    "SBIN", "SUNPHARMA", "TCS", "TATACONSUM", "TMPV",
    "TATASTEEL", "TECHM", "TITAN", "TRENT", "ULTRACEMCO",
]

# Frozen 26-Nov-2026 official NIFTY Bank constituents (14 symbols)
OFFICIAL_NIFTY_BANK_2026_11_26 = [
    "AUBANK", "AXISBANK", "BANKBARODA", "CANBK", "FEDERALBNK",
    "HDFCBANK", "ICICIBANK", "IDFCFIRSTB", "INDUSINDBK", "KOTAKBANK",
    "PNB", "SBIN", "UNIONBANK", "YESBANK",
]


class TestIntradayIndexUniverses(unittest.TestCase):
    """Validates official NIFTY 50 & NIFTY Bank universes and existing universe preservation."""

    def test_nifty50_exact_membership_count_and_schema(self):
        items = get_nifty50_symbols()
        self.assertEqual(len(NIFTY50_UNIVERSE), 50)
        self.assertEqual(len(items), 50)

        symbols = [item["symbol"] for item in items]
        self.assertEqual(len(set(symbols)), 50)
        self.assertEqual(set(symbols), {f"{s}.NS" for s in OFFICIAL_NIFTY50_2026_11_26})

        for item in items:
            self.assertEqual(set(item.keys()), {"symbol", "sector", "mcap"})
            self.assertTrue(item["symbol"].endswith(".NS"))
            self.assertFalse(item["symbol"].endswith(".BO"))
            self.assertTrue(bool(item["sector"]))
            self.assertTrue(bool(item["mcap"]))

    def test_nifty_bank_exact_membership_count_and_schema(self):
        items = get_nifty_bank_symbols()
        self.assertEqual(len(NIFTY_BANK_UNIVERSE), 14)
        self.assertEqual(len(items), 14)

        symbols = [item["symbol"] for item in items]
        self.assertEqual(len(set(symbols)), 14)
        self.assertEqual(set(symbols), {f"{s}.NS" for s in OFFICIAL_NIFTY_BANK_2026_11_26})

        for item in items:
            self.assertEqual(set(item.keys()), {"symbol", "sector", "mcap"})
            self.assertTrue(item["symbol"].endswith(".NS"))
            self.assertFalse(item["symbol"].endswith(".BO"))
            self.assertTrue(bool(item["sector"]))
            self.assertTrue(bool(item["mcap"]))

    def test_symbol_identity_and_no_historical_aliases(self):
        nifty50_syms = {item["symbol"] for item in get_nifty50_symbols()}
        bank_syms = {item["symbol"] for item in get_nifty_bank_symbols()}

        self.assertIn("ETERNAL.NS", nifty50_syms)
        self.assertIn("TMPV.NS", nifty50_syms)

        for old_alias in HISTORICAL_SYMBOL_ALIASES:
            self.assertNotIn(old_alias, nifty50_syms)
            self.assertNotIn(old_alias, bank_syms)

        for legacy in ("ZOMATO.NS", "TATAMOTORS.NS", "LTIM.NS", "ICICIPRULI.NS"):
            self.assertNotIn(legacy, nifty50_syms)
            self.assertNotIn(legacy, bank_syms)

    def test_sector_and_mcap_safe_fallback_and_dedup(self):
        normalized = _normalize_universe_entries(
            [
                {"symbol": "TEST1.NS"},
                {"symbol": "TEST1.NS", "sector": "IT", "mcap": "Large Cap"},
                {"symbol": "TEST2.NS", "sector": "", "mcap": None},
            ]
        )
        self.assertEqual(
            normalized,
            [
                {"symbol": "TEST1.NS", "sector": "General", "mcap": "Unknown"},
                {"symbol": "TEST2.NS", "sector": "General", "mcap": "Unknown"},
            ],
        )

    def test_existing_universes_preserved(self):
        self.assertEqual(len(FNO_UNIVERSE), 218)
        self.assertEqual(len(get_fno_symbols()), 218)
        self.assertEqual(len(NIFTY200_UNIVERSE), 200)
        self.assertEqual(len(get_nifty200_symbols()), 200)
        self.assertEqual(len(BSE_SENSEX_UNIVERSE), 30)
        self.assertEqual(len(get_bse_symbols()), 30)


if __name__ == "__main__":
    unittest.main()

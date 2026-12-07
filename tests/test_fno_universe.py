"""
Permanent regression tests for the official 218-constituent NSE F&O Universe.

Frozen Official Snapshot Source:
  URL: https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv
  Reference Date: 25-Nov-2026
  Scope: Individual equity derivatives (excluding 6 index derivatives)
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
    FNO_UNIVERSE_UNIQUE,
    HISTORICAL_SYMBOL_ALIASES,
    NIFTY200_UNIVERSE,
    get_fno_symbols,
    get_nifty200_symbols,
)

# Frozen 25-Nov-2026 official NSE individual equity F&O underlyings (218 symbols)
# Source: https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv
OFFICIAL_FNO_2026_11_25 = [
    "360ONE", "ABB", "ABCAPITAL", "ACUTAAS", "ADANIENSOL", "ADANIENT", "ADANIGREEN",
    "ADANIPORTS", "ADANIPOWER", "ALKEM", "AMBER", "AMBUJACEM", "ANANDRATHI", "ANGELONE",
    "APARINDS", "APLAPOLLO", "APOLLOHOSP", "ASHOKLEY", "ASIANPAINT", "ASTRAL", "ATHERENERG",
    "AUBANK", "AUROPHARMA", "AXISBANK", "BAJAJ-AUTO", "BAJAJFINSV", "BAJFINANCE", "BANDHANBNK",
    "BANKBARODA", "BANKINDIA", "BDL", "BEL", "BHARATFORG", "BHARTIARTL", "BHEL",
    "BIOCON", "BLUESTARCO", "BOSCHLTD", "BPCL", "BRITANNIA", "BSE", "CAMS",
    "CANBK", "CDSL", "CGPOWER", "CHOLAFIN", "CIPLA", "COALINDIA", "COCHINSHIP",
    "COFORGE", "COLPAL", "CONCOR", "COROMANDEL", "CROMPTON", "CUB", "CUMMINSIND",
    "DABUR", "DATAPATTNS", "DELHIVERY", "DIVISLAB", "DIXON", "DLF", "DMART",
    "DRREDDY", "EICHERMOT", "ENRIN", "ETERNAL", "FEDERALBNK", "FORCEMOT", "FORTIS",
    "GAIL", "GLENMARK", "GMRAIRPORT", "GODFRYPHLP", "GODREJCP", "GODREJPROP", "GRASIM",
    "GVT&D", "HAL", "HAVELLS", "HCLTECH", "HDFCAMC", "HDFCBANK", "HDFCLIFE",
    "HEROMOTOCO", "HINDALCO", "HINDPETRO", "HINDUNILVR", "HINDZINC", "HYUNDAI", "ICICIBANK",
    "ICICIGI", "ICICILIFE", "IDEA", "IDFCFIRSTB", "INDHOTEL", "INDIANB", "INDIGO",
    "INDUSINDBK", "INDUSTOWER", "INFY", "INOXWIND", "IOC", "IRFC", "ITC",
    "JINDALSTEL", "JIOFIN", "JSWENERGY", "JSWSTEEL", "JUBLFOOD", "KALYANKJIL", "KARURVYSYA",
    "KAYNES", "KEI", "KFINTECH", "KOTAKBANK", "KPITTECH", "LAURUSLABS", "LICHSGFIN",
    "LICI", "LODHA", "LT", "LTF", "LTM", "LUPIN", "M&M",
    "MAHABANK", "MANAPPURAM", "MANKIND", "MARICO", "MARUTI", "MAXHEALTH", "MAZDOCK",
    "MCX", "MFSL", "MOTHERSON", "MOTILALOFS", "MPHASIS", "MUTHOOTFIN", "NAM-INDIA",
    "NATIONALUM", "NAUKRI", "NAVINFLUOR", "NBCC", "NESTLEIND", "NHPC", "NMDC",
    "NTPC", "NYKAA", "OBEROIRLTY", "OFSS", "OIL", "ONGC", "PAGEIND",
    "PATANJALI", "PAYTM", "PERSISTENT", "PETRONET", "PFC", "PGEL", "PHOENIXLTD",
    "PIDILITIND", "PIIND", "PNB", "PNBHOUSING", "POLICYBZR", "POLYCAB", "POWERGRID",
    "POWERINDIA", "PREMIERENE", "PRESTIGE", "RADICO", "RBLBANK", "RECLTD", "RELIANCE",
    "RVNL", "SAGILITY", "SAIL", "SBICARD", "SBILIFE", "SBIN", "SHREECEM",
    "SHRIRAMFIN", "SIEMENS", "SOLARINDS", "SONACOMS", "SRF", "SUNPHARMA", "SUPREMEIND",
    "SUZLON", "SWIGGY", "SYRMA", "TATACONSUM", "TATAELXSI", "TATAPOWER", "TATASTEEL",
    "TCS", "TECHM", "TIINDIA", "TITAN", "TMPV", "TORNTPHARM", "TRENT",
    "TVSMOTOR", "UJJIVANSFB", "ULTRACEMCO", "UNIONBANK", "UNITDSPR", "UNOMINDA", "UPL",
    "VBL", "VEDL", "VMM", "VOLTAS", "WAAREEENER", "WIPRO", "YESBANK",
    "ZYDUSLIFE",
]


class TestFnoUniverse218(unittest.TestCase):
    """Regression suite verifying official 218-constituent NSE F&O universe."""

    def test_a_b_exact_218_unique_symbols(self):
        self.assertEqual(len(FNO_UNIVERSE), 218)
        symbols = [item["symbol"] for item in FNO_UNIVERSE]
        self.assertEqual(len(set(symbols)), 218)
        for item in FNO_UNIVERSE:
            self.assertTrue(item["symbol"].endswith(".NS"))
            self.assertIn("sector", item)
            self.assertIn("mcap", item)

    def test_c_exact_set_equality_with_official_snapshot(self):
        expected = {f"{s}.NS" for s in OFFICIAL_FNO_2026_11_25}
        actual = {item["symbol"] for item in FNO_UNIVERSE}
        self.assertEqual(actual, expected)

    def test_d_e_f_required_active_and_absent_symbols(self):
        active = {item["symbol"] for item in get_fno_symbols()}

        # E. Confirmed active symbols present
        for sym in ("ACUTAAS.NS", "APARINDS.NS", "ETERNAL.NS", "ICICILIFE.NS", "LTM.NS", "TMPV.NS"):
            self.assertIn(sym, active)

        # D & F. Excluded, obsolete, and non-F&O symbols absent
        for obsolete in (
            "TMCV.NS", "GUJGASLTD.NS", "PEL.NS", "ICICIPRULI.NS",
            "LTIM.NS", "TATAMOTORS.NS", "ZOMATO.NS", "IEX.NS", "IREDA.NS",
        ):
            self.assertNotIn(obsolete, active)

    def test_g_h_historical_aliases_isolated_and_mapped(self):
        active = {item["symbol"] for item in get_fno_symbols()}
        self.assertEqual(HISTORICAL_SYMBOL_ALIASES.get("ZOMATO.NS"), "ETERNAL.NS")
        self.assertEqual(HISTORICAL_SYMBOL_ALIASES.get("TATAMOTORS.NS"), "TMPV.NS")
        self.assertEqual(HISTORICAL_SYMBOL_ALIASES.get("LTIM.NS"), "LTM.NS")
        self.assertEqual(HISTORICAL_SYMBOL_ALIASES.get("ICICIPRULI.NS"), "ICICILIFE.NS")
        for old_sym in HISTORICAL_SYMBOL_ALIASES:
            self.assertNotIn(old_sym, active)

    def test_i_j_get_fno_symbols_returns_all_218_without_184_cap(self):
        fno = get_fno_symbols()
        self.assertEqual(len(fno), 218)
        self.assertEqual(len(FNO_UNIVERSE_UNIQUE), 218)
        active = {item["symbol"] for item in fno}
        for sym in ("TORNTPHARM.NS", "TRENT.NS", "TVSMOTOR.NS", "ULTRACEMCO.NS", "WIPRO.NS", "ZYDUSLIFE.NS"):
            self.assertIn(sym, active)

    def test_k_l_other_universes_unchanged(self):
        self.assertEqual(len(NIFTY200_UNIVERSE), 200)
        self.assertEqual(len(get_nifty200_symbols()), 200)
        self.assertEqual(len(BSE_SENSEX_UNIVERSE), 30)


if __name__ == "__main__":
    unittest.main()

"""
RAHUUL RADAR — STEP 234-B Automated Regression Tests
===================================================
Comprehensive regression coverage for STEP 234-A Dhan BSE Cash Equity
instrument metadata ingestion and abstract interface fallbacks.

Strict Isolation Rules:
- No real network requests.
- No instrument master download or live broker connections.
- Fully isolated in-memory/synthetic CSV fixtures matching real CSV integer schema.
- Resets DhanProvider class-level caches between tests.
"""

import os
import io
import time
import tempfile
import urllib.request
from typing import Dict, Any, List
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from market.dhan_provider import DhanProvider
from market.data_provider import MarketDataProvider, OHLCV, MarketStatus
from market.paytm_provider import PaytmMoneyProvider


# ─────────────────────────────────────────────────────────────────────────────
# Synthetic Fixture Rows (Matches Real Dhan Scrip Master CSV int64 Schema)
# ─────────────────────────────────────────────────────────────────────────────

SAMPLE_FIXTURE_ROWS = [
    # 1. NSE Cash Equity
    {
        "SEM_EXM_EXCH_ID": "NSE",
        "SEM_SEGMENT": "E",
        "SEM_SMST_SECURITY_ID": 2885,
        "SEM_INSTRUMENT_NAME": "EQUITY",
        "SEM_EXPIRY_CODE": "",
        "SEM_TRADING_SYMBOL": "RELIANCE",
        "SEM_LOT_UNITS": 1,
        "SEM_CUSTOM_SYMBOL": "Reliance Industries",
        "SEM_EXPIRY_DATE": "",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "EQ",
        "SM_SYMBOL_NAME": "RELIANCE INDUSTRIES LTD",
    },
    {
        "SEM_EXM_EXCH_ID": "NSE",
        "SEM_SEGMENT": "E",
        "SEM_SMST_SECURITY_ID": 11536,
        "SEM_INSTRUMENT_NAME": "EQUITY",
        "SEM_EXPIRY_CODE": "",
        "SEM_TRADING_SYMBOL": "TCS",
        "SEM_LOT_UNITS": 1,
        "SEM_CUSTOM_SYMBOL": "Tata Consultancy Services",
        "SEM_EXPIRY_DATE": "",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "EQ",
        "SM_SYMBOL_NAME": "TATA CONSULTANCY SERVICES LTD",
    },
    # 2. NSE Index
    {
        "SEM_EXM_EXCH_ID": "NSE",
        "SEM_SEGMENT": "I",
        "SEM_SMST_SECURITY_ID": 13,
        "SEM_INSTRUMENT_NAME": "INDEX",
        "SEM_EXPIRY_CODE": "",
        "SEM_TRADING_SYMBOL": "NIFTY",
        "SEM_LOT_UNITS": 50,
        "SEM_CUSTOM_SYMBOL": "Nifty 50",
        "SEM_EXPIRY_DATE": "",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "",
        "SM_SYMBOL_NAME": "NIFTY 50",
    },
    {
        "SEM_EXM_EXCH_ID": "NSE",
        "SEM_SEGMENT": "I",
        "SEM_SMST_SECURITY_ID": 25,
        "SEM_INSTRUMENT_NAME": "INDEX",
        "SEM_EXPIRY_CODE": "",
        "SEM_TRADING_SYMBOL": "BANKNIFTY",
        "SEM_LOT_UNITS": 15,
        "SEM_CUSTOM_SYMBOL": "Nifty Bank",
        "SEM_EXPIRY_DATE": "",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "",
        "SM_SYMBOL_NAME": "NIFTY BANK",
    },
    # 3. BSE Cash Equity
    {
        "SEM_EXM_EXCH_ID": "BSE",
        "SEM_SEGMENT": "E",
        "SEM_SMST_SECURITY_ID": 500325,
        "SEM_INSTRUMENT_NAME": "EQUITY",
        "SEM_EXPIRY_CODE": "",
        "SEM_TRADING_SYMBOL": "RELIANCE",
        "SEM_LOT_UNITS": 1,
        "SEM_CUSTOM_SYMBOL": "Reliance Industries",
        "SEM_EXPIRY_DATE": "",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "A",
        "SM_SYMBOL_NAME": "RELIANCE INDUSTRIES LTD.",
    },
    {
        "SEM_EXM_EXCH_ID": "BSE",
        "SEM_SEGMENT": "E",
        "SEM_SMST_SECURITY_ID": 532540,
        "SEM_INSTRUMENT_NAME": "EQUITY",
        "SEM_EXPIRY_CODE": "",
        "SEM_TRADING_SYMBOL": "TCS",
        "SEM_LOT_UNITS": 1,
        "SEM_CUSTOM_SYMBOL": "Tata Consultancy Services",
        "SEM_EXPIRY_DATE": "",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "A",
        "SM_SYMBOL_NAME": "TATA CONSULTANCY SERVICES",
    },
    {
        "SEM_EXM_EXCH_ID": "BSE",
        "SEM_SEGMENT": "E",
        "SEM_SMST_SECURITY_ID": 500209,
        "SEM_INSTRUMENT_NAME": "EQUITY",
        "SEM_EXPIRY_CODE": "",
        "SEM_TRADING_SYMBOL": "INFY",
        "SEM_LOT_UNITS": 1,
        "SEM_CUSTOM_SYMBOL": "Infosys",
        "SEM_EXPIRY_DATE": "",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "A",
        "SM_SYMBOL_NAME": "INFOSYS LTD.",
    },
    {
        "SEM_EXM_EXCH_ID": "BSE",
        "SEM_SEGMENT": "E",
        "SEM_SMST_SECURITY_ID": 500180,
        "SEM_INSTRUMENT_NAME": "EQUITY",
        "SEM_EXPIRY_CODE": "",
        "SEM_TRADING_SYMBOL": "HDFCBANK",
        "SEM_LOT_UNITS": 1,
        "SEM_CUSTOM_SYMBOL": "HDFC Bank",
        "SEM_EXPIRY_DATE": "",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "A",
        "SM_SYMBOL_NAME": "HDFC BANK LTD.",
    },
    # 4. NSE Futures (Must be dropped from BSE & NSE cash mappings)
    {
        "SEM_EXM_EXCH_ID": "NSE",
        "SEM_SEGMENT": "D",
        "SEM_SMST_SECURITY_ID": 89001,
        "SEM_INSTRUMENT_NAME": "FUTIDX",
        "SEM_EXPIRY_CODE": "26AUG",
        "SEM_TRADING_SYMBOL": "NIFTY-FUT",
        "SEM_LOT_UNITS": 50,
        "SEM_CUSTOM_SYMBOL": "NIFTY FUT 26AUG",
        "SEM_EXPIRY_DATE": "2026-08-27",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "",
        "SM_SYMBOL_NAME": "",
    },
    # 5. NSE Options (Must be dropped)
    {
        "SEM_EXM_EXCH_ID": "NSE",
        "SEM_SEGMENT": "D",
        "SEM_SMST_SECURITY_ID": 89002,
        "SEM_INSTRUMENT_NAME": "OPTIDX",
        "SEM_EXPIRY_CODE": "26AUG",
        "SEM_TRADING_SYMBOL": "NIFTY26AUG24250CE",
        "SEM_LOT_UNITS": 50,
        "SEM_CUSTOM_SYMBOL": "NIFTY 24250 CE",
        "SEM_EXPIRY_DATE": "2026-08-27",
        "SEM_STRIKE_PRICE": 24250.0,
        "SEM_OPTION_TYPE": "CE",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "",
        "SM_SYMBOL_NAME": "",
    },
    # 6. BSE Index (Must be dropped from BSE Cash mappings)
    {
        "SEM_EXM_EXCH_ID": "BSE",
        "SEM_SEGMENT": "I",
        "SEM_SMST_SECURITY_ID": 2,
        "SEM_INSTRUMENT_NAME": "INDEX",
        "SEM_EXPIRY_CODE": "",
        "SEM_TRADING_SYMBOL": "SENSEX",
        "SEM_LOT_UNITS": 10,
        "SEM_CUSTOM_SYMBOL": "BSE Sensex",
        "SEM_EXPIRY_DATE": "",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "",
        "SM_SYMBOL_NAME": "S&P BSE SENSEX",
    },
    # 7. BSE Derivatives (Must be dropped from BSE Cash mappings)
    {
        "SEM_EXM_EXCH_ID": "BSE",
        "SEM_SEGMENT": "D",
        "SEM_SMST_SECURITY_ID": 79001,
        "SEM_INSTRUMENT_NAME": "FUTIDX",
        "SEM_EXPIRY_CODE": "26AUG",
        "SEM_TRADING_SYMBOL": "SENSEX-FUT",
        "SEM_LOT_UNITS": 10,
        "SEM_CUSTOM_SYMBOL": "SENSEX FUT 26AUG",
        "SEM_EXPIRY_DATE": "2026-08-27",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "",
        "SM_SYMBOL_NAME": "",
    },
    # 8. Deterministic duplicate entry for RELIANCE with higher security ID
    {
        "SEM_EXM_EXCH_ID": "BSE",
        "SEM_SEGMENT": "E",
        "SEM_SMST_SECURITY_ID": 500326,
        "SEM_INSTRUMENT_NAME": "EQUITY",
        "SEM_EXPIRY_CODE": "",
        "SEM_TRADING_SYMBOL": "RELIANCE",
        "SEM_LOT_UNITS": 1,
        "SEM_CUSTOM_SYMBOL": "Reliance Industries Secondary",
        "SEM_EXPIRY_DATE": "",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "B",
        "SM_SYMBOL_NAME": "RELIANCE SECONDARY",
    },
    # 9. Empty trading symbol record (must be filtered out safely)
    {
        "SEM_EXM_EXCH_ID": "BSE",
        "SEM_SEGMENT": "E",
        "SEM_SMST_SECURITY_ID": 599999,
        "SEM_INSTRUMENT_NAME": "EQUITY",
        "SEM_EXPIRY_CODE": "",
        "SEM_TRADING_SYMBOL": "",
        "SEM_LOT_UNITS": 1,
        "SEM_CUSTOM_SYMBOL": "",
        "SEM_EXPIRY_DATE": "",
        "SEM_STRIKE_PRICE": "",
        "SEM_OPTION_TYPE": "",
        "SEM_TICK_SIZE": 0.05,
        "SEM_EXPIRY_FLAG": "",
        "SEM_EXCH_INSTRUMENT_TYPE": "",
        "SEM_SERIES": "A",
        "SM_SYMBOL_NAME": "",
    },
]


@pytest.fixture(autouse=True)
def clean_class_caches():
    """Ensure class-level caches are clean before and after each test."""
    DhanProvider._bse_symbol_to_security_id.clear()
    DhanProvider._bse_symbol_to_metadata.clear()
    DhanProvider._bse_security_id_to_metadata.clear()
    yield
    DhanProvider._bse_symbol_to_security_id.clear()
    DhanProvider._bse_symbol_to_metadata.clear()
    DhanProvider._bse_security_id_to_metadata.clear()


@pytest.fixture
def isolated_dhan_env(tmp_path):
    """
    Creates an isolated temporary directory containing a deterministic fixture CSV.
    Patches tempfile.gettempdir() to return tmp_path, preventing access to the real 28MB file.
    """
    csv_path = os.path.join(str(tmp_path), "api-scrip-master.csv")
    df = pd.DataFrame(SAMPLE_FIXTURE_ROWS)
    df.to_csv(csv_path, index=False)

    with patch("tempfile.gettempdir", return_value=str(tmp_path)), \
         patch("urllib.request.urlretrieve", side_effect=RuntimeError("Network access forbidden in tests")):
        provider = DhanProvider("mock_client_id", "mock_access_token")
        provider._load_instruments()
        yield provider, str(tmp_path)


# ─────────────────────────────────────────────────────────────────────────────
# PART B — BSE Ingestion Tests
# ─────────────────────────────────────────────────────────────────────────────

class TestStep234BSEIngestion:

    def test_01_bse_cash_equity_identified_and_filtered(self, isolated_dhan_env):
        """Verify BSE Cash Equity is identified while derivatives, indices, and empty records are filtered out."""
        provider, _ = isolated_dhan_env

        # 4 valid unique BSE equities in fixture: RELIANCE (500325), TCS (532540), INFY (500209), HDFCBANK (500180)
        # Plus the duplicate RELIANCE row 500326 is recorded in security_id_to_metadata
        assert "500325" in provider.bse_security_id_to_metadata
        assert "532540" in provider.bse_security_id_to_metadata
        assert "500209" in provider.bse_security_id_to_metadata
        assert "500180" in provider.bse_security_id_to_metadata

        # Empty symbol row (599999) must NOT be ingested into symbol mapping
        assert "" not in provider.bse_symbol_to_security_id
        assert "" not in provider.bse_security_id_to_metadata

    def test_02_bse_records_loaded_into_dedicated_bse_mappings(self, isolated_dhan_env):
        """Verify BSE records reside strictly in dedicated BSE mappings."""
        provider, _ = isolated_dhan_env

        assert hasattr(provider, "bse_symbol_to_security_id")
        assert hasattr(provider, "bse_symbol_to_metadata")
        assert hasattr(provider, "bse_security_id_to_metadata")

        assert "RELIANCE.BO" in provider.bse_symbol_to_security_id
        assert "RELIANCE.BO" in provider.bse_symbol_to_metadata
        assert "500325" in provider.bse_security_id_to_metadata

    def test_03_nse_records_remain_exclusively_in_nse_mappings(self, isolated_dhan_env):
        """Verify NSE records remain exclusively in symbol_to_security_id and never contain BSE entries."""
        provider, _ = isolated_dhan_env

        # NSE equity present
        assert provider.symbol_to_security_id.get("RELIANCE") == "2885"
        assert provider.symbol_to_security_id.get("TCS") == "11536"

        # BSE symbols and security codes must NEVER appear in the NSE map
        assert "RELIANCE.BO" not in provider.symbol_to_security_id
        assert "TCS.BO" not in provider.symbol_to_security_id
        assert "500325" not in provider.symbol_to_security_id
        assert "532540" not in provider.symbol_to_security_id

    def test_04_reliance_bo_resolves_to_bse_dhan_identifier(self, isolated_dhan_env):
        """Verify RELIANCE.BO resolves to BSE Dhan identifier 500325."""
        provider, _ = isolated_dhan_env
        assert provider.get_bse_security_id("RELIANCE.BO") == "500325"
        assert provider.get_bse_security_id("reliance.bo") == "500325"

    def test_05_plain_reliance_continues_resolving_to_nse_identifier(self, isolated_dhan_env):
        """Verify plain RELIANCE continues resolving to NSE identifier 2885 through NSE mapping."""
        provider, _ = isolated_dhan_env
        assert provider.symbol_to_security_id.get("RELIANCE") == "2885"
        # And BSE accessor explicitly returns BSE identifier
        assert provider.get_bse_security_id("RELIANCE") == "500325"

    def test_06_tcs_infy_hdfcbank_bo_resolve_through_bse_mappings(self, isolated_dhan_env):
        """Verify TCS.BO, INFY.BO, and HDFCBANK.BO resolve correctly through BSE mappings."""
        provider, _ = isolated_dhan_env
        assert provider.get_bse_security_id("TCS.BO") == "532540"
        assert provider.get_bse_security_id("INFY.BO") == "500209"
        assert provider.get_bse_security_id("HDFCBANK.BO") == "500180"

    def test_07_numeric_bse_identifier_works_through_dedicated_accessors(self, isolated_dhan_env):
        """Verify numeric BSE identifier 500325 works through get_bse_metadata and get_bse_security_id."""
        provider, _ = isolated_dhan_env
        meta = provider.get_bse_metadata("500325")
        assert meta is not None
        assert meta["trading_symbol"] == "RELIANCE"
        assert meta["security_id"] == "500325"
        assert provider.get_bse_security_id("500325") == "500325"

    def test_08_duplicate_csv_records_resolve_deterministically(self, isolated_dhan_env):
        """Verify duplicate CSV entries (500325 vs 500326 for RELIANCE) resolve deterministically to lower ID."""
        provider, _ = isolated_dhan_env
        # Sorting by security_id ascending ensures 500325 is loaded first and retained as primary
        assert provider.get_bse_security_id("RELIANCE.BO") == "500325"
        assert provider.get_bse_security_id("RELIANCE") == "500325"
        # Secondary entry remains indexed by its distinct security_id in security_id_to_metadata
        assert "500326" in provider.bse_security_id_to_metadata

    def test_09_missing_and_malformed_identifiers_fail_safely(self, isolated_dhan_env):
        """Verify missing and malformed identifiers fail safely with None."""
        provider, _ = isolated_dhan_env
        assert provider.get_bse_metadata("NONEXISTENT_XYZ") is None
        assert provider.get_bse_security_id("NONEXISTENT_XYZ") is None
        assert provider.get_bse_metadata("") is None
        assert provider.get_bse_security_id("") is None
        assert provider.get_bse_metadata(None) is None
        assert provider.get_bse_security_id(None) is None
        assert provider.get_bse_metadata("   ") is None
        assert provider.get_bse_security_id("   ") is None

    def test_10_bse_index_and_derivatives_not_ingested_into_bse_cash_mappings(self, isolated_dhan_env):
        """Verify BSE Index (SENSEX) and Derivatives (SENSEX-FUT, NIFTY-FUT) are excluded from BSE Cash mappings."""
        provider, _ = isolated_dhan_env
        assert provider.get_bse_security_id("SENSEX") is None
        assert provider.get_bse_security_id("SENSEX.BO") is None
        assert provider.get_bse_security_id("SENSEX-FUT") is None
        assert provider.get_bse_security_id("NIFTY-FUT") is None
        assert "2" not in provider.bse_security_id_to_metadata
        assert "79001" not in provider.bse_security_id_to_metadata
        assert "89001" not in provider.bse_security_id_to_metadata


# ─────────────────────────────────────────────────────────────────────────────
# PART C — Metadata Completeness
# ─────────────────────────────────────────────────────────────────────────────

class TestStep234MetadataCompleteness:

    def test_11_metadata_fields_preserved_completely(self, isolated_dhan_env):
        """Verify all available metadata fields are preserved with correct types and keys."""
        provider, _ = isolated_dhan_env
        meta = provider.get_bse_metadata("RELIANCE.BO")
        assert meta is not None

        assert meta["exchange"] == "BSE"
        assert meta["segment"] == "E"
        assert meta["series"] == "A"
        assert meta["instrument_type"] == "EQUITY"
        assert meta["security_id"] == "500325"
        assert meta["dhan_security_id"] == "500325"
        assert meta["trading_symbol"] == "RELIANCE"
        assert meta["custom_symbol"] == "Reliance Industries"
        assert meta["symbol_name"] == "RELIANCE INDUSTRIES LTD."
        assert meta["lot_size"] == 1
        assert meta["tick_size"] == 0.05

    def test_12_default_and_missing_optional_fields_handled_consistently(self, tmp_path):
        """Verify missing optional fields (lot units, tick size, custom symbol) get safe defaults."""
        custom_rows = [
            {
                "SEM_EXM_EXCH_ID": "BSE",
                "SEM_SEGMENT": "E",
                "SEM_SMST_SECURITY_ID": 511111,
                "SEM_INSTRUMENT_NAME": "EQUITY",
                "SEM_TRADING_SYMBOL": "MINIMAL",
                "SEM_SERIES": "",
                "SEM_LOT_UNITS": "",
                "SEM_TICK_SIZE": "",
                "SEM_CUSTOM_SYMBOL": "",
                "SM_SYMBOL_NAME": "",
            }
        ]
        csv_path = os.path.join(str(tmp_path), "api-scrip-master.csv")
        pd.DataFrame(custom_rows).to_csv(csv_path, index=False)

        with patch("tempfile.gettempdir", return_value=str(tmp_path)), \
             patch("urllib.request.urlretrieve", side_effect=RuntimeError("No network")):
            provider = DhanProvider("client", "token")
            provider._load_instruments()

        meta = provider.get_bse_metadata("MINIMAL.BO")
        assert meta is not None
        assert meta["lot_size"] == 1
        assert meta["tick_size"] == 0.05
        assert meta["custom_symbol"] in ("", "nan")
        assert meta["symbol_name"] in ("", "nan")
        assert meta["security_id"] == "511111"


# ─────────────────────────────────────────────────────────────────────────────
# PART D — Strict NSE/BSE ID Separation
# ─────────────────────────────────────────────────────────────────────────────

class TestStep234StrictIDSeparation:

    def test_13_bse_ids_never_inserted_into_nse_symbol_mapping(self, isolated_dhan_env):
        """Verify zero BSE identifiers are inserted into provider.symbol_to_security_id."""
        provider, _ = isolated_dhan_env
        for bse_sec_id in provider.bse_security_id_to_metadata.keys():
            assert bse_sec_id not in provider.symbol_to_security_id.values()

    def test_14_nse_ids_remain_unchanged(self, isolated_dhan_env):
        """Verify NSE scrip and index mappings are identical to expected NSE tokens."""
        provider, _ = isolated_dhan_env
        assert provider.symbol_to_security_id["RELIANCE"] == "2885"
        assert provider.symbol_to_security_id["TCS"] == "11536"
        assert provider.symbol_to_security_id["^NSEI"] == "13"
        assert provider.symbol_to_security_id["^NSEBANK"] == "25"

    def test_15_dhan_bse_ids_tagged_as_dhan_security_id(self, isolated_dhan_env):
        """Verify metadata explicitly retains dhan_security_id to prevent confusion with Paytm tokens."""
        provider, _ = isolated_dhan_env
        meta = provider.get_bse_metadata("RELIANCE.BO")
        assert "dhan_security_id" in meta
        assert meta["dhan_security_id"] == "500325"

    def test_16_paytm_provider_get_security_id_continues_returning_nse(self, isolated_dhan_env):
        """Verify PaytmMoneyProvider._get_security_id('RELIANCE') continues returning the NSE mapping."""
        pp = PaytmMoneyProvider()
        PaytmMoneyProvider._instruments_loaded = False
        PaytmMoneyProvider._symbol_to_security_id.clear()

        pp._load_instruments()
        assert pp._get_security_id("RELIANCE") == "2885"
        assert pp._get_security_id("NIFTY") == "13"
        assert pp._get_security_id("TCS") == "11536"

    def test_17_bse_lookup_does_not_return_nse_id_for_bo(self, isolated_dhan_env):
        """Verify looking up a .BO symbol never yields an NSE ID."""
        provider, _ = isolated_dhan_env
        assert provider.symbol_to_security_id.get("RELIANCE.BO") is None
        bse_id = provider.get_bse_security_id("RELIANCE.BO")
        assert bse_id == "500325"
        assert bse_id != "2885"


# ─────────────────────────────────────────────────────────────────────────────
# PART E — Cache and Offline Behavior
# ─────────────────────────────────────────────────────────────────────────────

class TestStep234CacheAndOfflineBehavior:

    def test_18_valid_local_cached_csv_loaded_without_network_request(self, tmp_path):
        """Verify that a fresh local cache (< 86400s) does not trigger urlretrieve."""
        csv_path = os.path.join(str(tmp_path), "api-scrip-master.csv")
        pd.DataFrame(SAMPLE_FIXTURE_ROWS).to_csv(csv_path, index=False)

        mock_urlretrieve = MagicMock()
        with patch("tempfile.gettempdir", return_value=str(tmp_path)), \
             patch("urllib.request.urlretrieve", mock_urlretrieve):
            provider = DhanProvider("client", "token")
            provider._load_instruments()

        mock_urlretrieve.assert_not_called()
        assert len(provider.bse_security_id_to_metadata) > 0

    def test_19_offline_download_failure_falls_back_to_existing_cache(self, tmp_path):
        """Verify that when cache is older than 86400s and network fails, fallback to local cache succeeds."""
        csv_path = os.path.join(str(tmp_path), "api-scrip-master.csv")
        pd.DataFrame(SAMPLE_FIXTURE_ROWS).to_csv(csv_path, index=False)

        # Set mtime to 2 days ago
        old_time = time.time() - 172800
        os.utime(csv_path, (old_time, old_time))

        with patch("tempfile.gettempdir", return_value=str(tmp_path)), \
             patch("urllib.request.urlretrieve", side_effect=urllib.error.URLError("No route to host")):
            provider = DhanProvider("client", "token")
            provider._load_instruments()

        # Should log warning but successfully load from existing local cache
        assert provider.get_bse_security_id("RELIANCE.BO") == "500325"

    def test_20_missing_cache_and_download_failure_fails_safely(self, tmp_path):
        """Verify that when no cache exists and download fails, it logs error and leaves empty map."""
        nonexistent_dir = os.path.join(str(tmp_path), "empty_dir")
        os.makedirs(nonexistent_dir, exist_ok=True)

        with patch("tempfile.gettempdir", return_value=nonexistent_dir), \
             patch("urllib.request.urlretrieve", side_effect=urllib.error.URLError("Connection refused")):
            provider = DhanProvider("client", "token")
            provider._load_instruments()

        assert len(provider.symbol_to_security_id) == 0
        assert len(provider.bse_symbol_to_security_id) == 0
        assert provider.get_bse_metadata("RELIANCE.BO") is None

    def test_21_parsing_exception_leaves_mappings_unaffected(self, tmp_path):
        """Verify that an exception during CSV reading fails safely without partial state."""
        corrupted_csv_path = os.path.join(str(tmp_path), "api-scrip-master.csv")
        with open(corrupted_csv_path, "wb") as f:
            f.write(b"\x00\x01\x02\xff\xfe")

        with patch("tempfile.gettempdir", return_value=str(tmp_path)), \
             patch("pandas.read_csv", side_effect=pd.errors.ParserError("Corrupted CSV")):
            provider = DhanProvider("client", "token")
            provider._load_instruments()

        assert len(provider.symbol_to_security_id) == 0
        assert len(provider.bse_symbol_to_security_id) == 0

    def test_22_class_and_instance_state_isolation(self, isolated_dhan_env):
        """Verify separate provider instances maintain isolated instance dictionaries."""
        provider1, _ = isolated_dhan_env
        provider2 = DhanProvider("client2", "token2")

        # Before provider2 calls _load_instruments(), its instance dictionaries are empty
        assert len(provider2.symbol_to_security_id) == 0
        assert len(provider2.bse_symbol_to_security_id) == 0

        # But fallback to DhanProvider class-level cache works in accessors
        assert provider2.get_bse_security_id("RELIANCE.BO") == "500325"


# ─────────────────────────────────────────────────────────────────────────────
# PART F — Fallback API Delegation Tests (STEP 234-A Abstract Methods)
# ─────────────────────────────────────────────────────────────────────────────

class TestStep234FallbackAPIRegression:

    def test_23_get_historical_delegates_to_yahoo_fallback(self):
        """Verify get_historical delegates interval and period to yahoo_fallback."""
        provider = DhanProvider("client", "token")
        mock_fallback = MagicMock()
        mock_fallback.get_historical.return_value = [{"open": 100, "close": 105}]
        provider.yahoo_fallback = mock_fallback

        res = provider.get_historical("RELIANCE.NS", interval="1d", period="1mo")
        assert res == [{"open": 100, "close": 105}]
        mock_fallback.get_historical.assert_called_once_with("RELIANCE.NS", "1d", "1mo")

    def test_24_get_intraday_delegates_to_yahoo_fallback(self):
        """Verify get_intraday delegates to yahoo_fallback."""
        provider = DhanProvider("client", "token")
        mock_fallback = MagicMock()
        mock_fallback.get_intraday.return_value = [{"ltp": 2500}]
        provider.yahoo_fallback = mock_fallback

        res = provider.get_intraday("TCS.NS", interval="5m", period="1d")
        assert res == [{"ltp": 2500}]
        mock_fallback.get_intraday.assert_called_once_with("TCS.NS", "5m", "1d")

    def test_25_get_quote_delegates_to_yahoo_fallback(self):
        """Verify get_quote delegates to yahoo_fallback."""
        provider = DhanProvider("client", "token")
        mock_fallback = MagicMock()
        mock_fallback.get_quote.return_value = {"price": 2885.0, "volume": 1000000}
        provider.yahoo_fallback = mock_fallback

        res = provider.get_quote("RELIANCE.NS")
        assert res == {"price": 2885.0, "volume": 1000000}
        mock_fallback.get_quote.assert_called_once_with("RELIANCE.NS")

    def test_26_get_option_chain_delegates_to_yahoo_fallback(self):
        """Verify get_option_chain delegates to yahoo_fallback."""
        provider = DhanProvider("client", "token")
        mock_fallback = MagicMock()
        mock_fallback.get_option_chain.return_value = {"strikes": [24000, 24100]}
        provider.yahoo_fallback = mock_fallback

        res = provider.get_option_chain("NIFTY", expiry="2026-08-27")
        assert res == {"strikes": [24000, 24100]}
        mock_fallback.get_option_chain.assert_called_once_with("NIFTY", "2026-08-27")

    def test_27_health_reports_provider_status_and_instrument_counts(self):
        """Verify health() returns status, provider name, and loaded instrument counts."""
        provider = DhanProvider("client", "token")
        provider._is_connected = True
        provider.symbol_to_security_id = {"RELIANCE": "2885", "TCS": "11536"}
        provider.bse_security_id_to_metadata = {"500325": {}, "532540": {}}

        h = provider.health()
        assert h["status"] == "connected"
        assert h["provider"] == "DhanProvider"
        assert h["instruments_loaded"] == 2
        assert h["bse_instruments_loaded"] == 2

    def test_28_latency_returns_numeric_latency(self):
        """Verify latency() returns float value."""
        provider = DhanProvider("client", "token")
        lat = provider.latency()
        assert isinstance(lat, float)
        assert lat >= 0.0
